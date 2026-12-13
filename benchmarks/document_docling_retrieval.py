"""Section/table retrieval over an existing Docling cache; no model dependencies."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import re

from benchmarks import run_document_eval_v2 as v2
from benchmarks import document_evidence_v3 as rules


@dataclass(frozen=True)
class Passage:
    page: int
    first: int
    last: int
    kind: str
    context: str
    hints: tuple[tuple[int, str], ...] = ()


def normalized(text):
    return " ".join(rules.norm(text).split())


def markdown_tables(markdown):
    """Recognize ordinary Markdown pipe tables; skip irregular/escaped layouts."""
    lines = markdown.splitlines()
    i = 0
    while i + 1 < len(lines):
        def cells(line):
            return [x.strip() for x in line.strip().strip("|").split("|")]
        if not lines[i].strip().startswith("|") or not lines[i+1].strip().startswith("|"):
            i += 1
            continue
        header, divider = cells(lines[i]), cells(lines[i+1])
        if len(header) < 2 or len(header) != len(divider) or not all(
            re.fullmatch(r":?-{3,}:?", x) for x in divider
        ):
            i += 1
            continue
        i += 2
        rows = []
        while i < len(lines) and lines[i].strip().startswith("|"):
            row = cells(lines[i])
            if len(row) == len(header):
                rows.append(row)
            i += 1
        if rows:
            yield header, rows


def map_row(cells, lines):
    """Unique exact ordered cell text on one original line; never fuzzy-match."""
    parts = [normalized(c) for c in cells if c.strip()]
    if len(parts) < 2 or not any(re.search(r"[a-z]", c) for c in parts):
        return None
    target = " ".join(parts)
    matches = [i for i, line in enumerate(lines, 1) if normalized(line) == target]
    return matches[0] if len(matches) == 1 else None


def build_index(db, markdown, pages):
    db.execute("CREATE VIRTUAL TABLE passages USING fts5(id UNINDEXED, text, context)")
    passages = []
    section = ""
    def add(passage, text):
        pid = len(passages)
        passages.append(passage)
        db.execute("INSERT INTO passages VALUES (?,?,?)", (pid, text, passage.context))
    for p, (md, lines) in enumerate(zip(markdown, pages, strict=True), 1):
        # Carry section headings forward, but never fabricate line citations.
        starts = [i for i, line in enumerate(lines, 1) if rules.SECTION.match(line)]
        for a, b in zip(sorted(set([1, *starts])), sorted(set([1, *starts]))[1:] + [len(lines)+1]):
            if a > len(lines):
                continue
            if a in starts:
                section = lines[a-1].strip()
            for first in range(a, b, 16):
                last = min(b-1, first+19)
                add(Passage(p, first, last, "section", section),
                    "\n".join(lines[first-1:last]))
        for header, rows in markdown_tables(md):
            mapped = [(n, " | ".join(row)) for row in rows
                      if (n := map_row(row, lines)) is not None]
            if not mapped:
                # Original text is still indexed; unaligned Markdown cannot
                # create citable row candidates.
                continue
            # Split distant matches instead of admitting an entire long page.
            ordered = sorted(mapped)
            group = []
            for pair in ordered:
                if group and (pair[0]-group[-1][0] > 3 or pair[0]-group[0][0] > 24):
                    add_table(p, group, header, lines, add)
                    group = []
                group.append(pair)
            if group:
                add_table(p, group, header, lines, add)
    return passages


def add_table(page, mapped, header, lines, add):
    first, last = mapped[0][0], mapped[-1][0]
    context = " | ".join(header)
    for i in range(first-1, max(0, first-25), -1):
        line = lines[i-1]
        if rules.CAPTION.match(line) or rules.SECTION.match(line) or rules.ABSOLUTE.search(line) or rules.OPERATING.search(line):
            context = line.strip() + "\n" + context
            break
    add(Passage(page, first, last, "table", context, tuple(mapped)),
        "\n".join(text for _, text in mapped))


def retrieve(db, passages, pages, questions, contract, max_bytes, max_pages, previous=()):
    """Field-fair BM25 over section windows and aligned table blocks."""
    traces, ranked = [], []
    prior = {(s.page, i) for s in previous for i in range(s.first, s.last+1)}
    for q in questions:
        fid = q["field_id"]
        scores = defaultdict(float)
        for term in dict.fromkeys([q["question"], *contract["fields"][fid]["search_terms"]]):
            query = v2.query_for(term)
            hits = db.execute(
                "SELECT id FROM passages WHERE passages MATCH ? ORDER BY bm25(passages,0,1,2),id LIMIT 40",
                (query,)).fetchall() if query else []
            for rank, (pid,) in enumerate(hits, 1):
                scores[pid] += (1.15 if passages[pid].kind == "table" else 1.0)/(10+rank)
            traces.append({"field_id": fid, "query": query, "ranked_passages": [
                {"page": passages[pid].page, "first_line": passages[pid].first,
                 "last_line": passages[pid].last, "kind": passages[pid].kind}
                for (pid,) in hits]})
        order = sorted(scores, key=lambda pid: (-scores[pid], pid))
        if prior:
            order.sort(key=lambda pid: all((passages[pid].page, i) in prior
                                           for i in range(passages[pid].first, passages[pid].last+1)))
        ranked.append(order)
    selected = []
    hints = set()
    def render(spans, row_hints):
        blocks = [s.render() for s in sorted(spans, key=lambda s: (s.page,s.first))]
        # Keep row annotation beside its source ID; do not repeat entire pages.
        for p, n, label, row in sorted(row_hints):
            if any(s.page == p and s.first <= n <= s.last for s in spans):
                blocks.append(f"Table interpretation of p{p}l{n} (not independent evidence): {label} => {row}")
        return "\n\n".join(blocks)
    def admit(p, a, b, new_hints=()):
        nonlocal selected, hints
        if a > b or p < 1 or p > len(pages):
            return False
        if p not in {s.page for s in selected} and len({s.page for s in selected}) >= max_pages:
            return False
        overlap = [s for s in selected if s.page == p and s.first <= b+1 and a <= s.last+1]
        a = min([a] + [s.first for s in overlap])
        b = max([b] + [s.last for s in overlap])
        trial = [s for s in selected if s not in overlap] + [v2.render_span(p,a,b,pages)]
        candidate = hints | set(new_hints)
        if len(render(trial,candidate).encode()) > max_bytes:
            # Layout hints are optional; keep original evidence first.
            candidate = hints
            if len(render(trial,candidate).encode()) > max_bytes:
                return False
        selected, hints = trial, candidate
        return True
    seen = set()
    for rank in range(max(map(len, ranked), default=0)):
        for order in ranked:
            if rank >= len(order) or (pid := order[rank]) in seen:
                continue
            seen.add(pid)
            item = passages[pid]
            p = item.page
            lines = pages[p-1]
            a,b = max(1,item.first-4),min(len(lines),item.last+4)
            for i in range(item.first-1, max(0,item.first-25), -1):
                line = lines[i-1]
                if rules.SECTION.match(line):
                    break
                if rules.heading(line) or rules.CAPTION.match(line) or rules.OPERATING.search(line) or rules.ABSOLUTE.search(line):
                    a = min(a,i)
            row_hints = [(p,n,item.context.replace("\n"," "),row) for n,row in item.hints]
            if admit(p,a,b,row_hints) and rank < 2:
                # Only adjacent boundary windows, not arbitrary entire neighbors.
                if a <= 5 and p > 1:
                    admit(p-1,max(1,len(pages[p-2])-15),len(pages[p-2]))
                if b >= len(lines)-4 and p < len(pages):
                    admit(p+1,1,min(16,len(pages[p])))
    return sorted(selected,key=lambda s:(s.page,s.first)), render(selected,hints), traces


def deterministic_supply(questions, contract, spans, pages, source, discovered_domains=()):
    """Narrow T0 candidates: explicit Symbol/Minimum/Maximum/Units columns.
    Skip comments, footnotes, ambiguous columns, conflicting duplicate rows.
    These are proposals screened by exactly the same validator, not approved facts.
    """
    raw = {q["field_id"]: dict.fromkeys(contract["fields"][q["field_id"]]["members"])
           for q in questions}
    known = {rules.norm(domain) for domain in discovered_domains}
    for field, member in (("operating_supply","ranges"), ("absolute_supply","limits")):
        if field not in raw:
            continue
        candidates, conflicts = {}, set()
        for span in spans:
            p = span.page
            for n in range(span.first,span.last+1):
                line = pages[p-1][n-1]
                local = rules.nearby_context(pages,p,n,spans)
                if not rules.rating_matches(field,local):
                    continue
                headers = [h for _,h in local if rules.heading(h)]
                if len(headers) != 1:
                    continue
                header = headers[0]
                cols = rules.columns(header)
                symbols = [x for x,label in cols if label.casefold() == "symbol"]
                if len(symbols) != 1:
                    continue
                mapped = {}
                for pos,val in rules.columns(line):
                    distances = sorted((abs(pos-x),x,label) for x,label in cols)
                    if distances[0][0] > 12 or (len(distances)>1 and distances[0][0] == distances[1][0]):
                        mapped = {}
                        break
                    _,x,label = distances[0]
                    if x in mapped:
                        mapped = {}
                        break
                    mapped[x] = (label.casefold(),val)
                domain = mapped.get(symbols[0], ("",""))[1]
                if not re.fullmatch(r"[A-Z][A-Z0-9_]*",domain):
                    continue
                parameter = " ".join(val for label,val in mapped.values() if label == "parameter")
                if rules.norm(domain) not in known and not re.search(r"\bsupply\s+voltage\b|\bpower\s+supply\b",parameter,re.I):
                    continue
                if any(label not in {"parameter","symbol","minimum","min","maximum","max","units","typical","typ"}
                       for label,_ in mapped.values()):
                    continue
                values = rules.table_values(line,header,"v")
                if not {"min","max"} <= values.keys():
                    continue
                row = {"domain":domain,"minimum_v":float(values["min"]),
                       "maximum_v":float(values["max"]),"conditions":[],"evidence":[f"p{p}l{n}"]}
                if field == "operating_supply":
                    row["nominal_v"] = None  # Typical is not necessarily nominal.
                try:
                    rules.evidence_cell(row,contract["fields"][field]["members"][member]["rows"],
                                        field,member,spans,pages,source)
                except ValueError:
                    continue
                key = domain.casefold()
                if key in candidates and any(candidates[key][k] != row[k] for k in ("minimum_v","maximum_v")):
                    conflicts.add(key)
                candidates.setdefault(key,row)
        raw[field][member] = [row for key,row in candidates.items() if key not in conflicts][:32] or None
    model = v2.response_model(questions,contract)
    return rules.reconstruct(model.model_validate(raw),questions,contract,spans,pages,source)
