"""V3 deterministic evidence guards and bounded recovery planning.

These checks are conservative screening, not proof of semantic entailment.
They never read a gold key or modify the original document line numbering.
"""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal
import math
import re

from benchmarks import run_document_eval_v2 as v2

# Preserve the exact physical line IDs and original layout spaces. A hyphen
# inside an identifier (QFN-56) is not a unary sign. Range separators likewise
# differ from a minus sign at the beginning of a numeric token.
NUMBER = re.compile(r"(?<![\w.])(?:[-+])?(?:\d+(?:\.\d+)?|\.\d+)(?![\d.])")
UNSIGNED = re.compile(r"(?:\d+(?:\.\d+)?|\.\d+)")
COUNT_WORDS = {w:i for i,w in enumerate(v2.WORDS)}
COUNT_WORDS.update(dual=2, single=1)
UNIT_PATTERNS = {
    "v": r"(?:mv|v|volts?)",
    "mv": r"(?:mv|v|volts?)",
    "ma": r"(?:ma|a|amperes?|amps?)",
    "mhz": r"(?:ghz|mhz|khz|hz)",
    "mbps": r"(?:gbps|mbps|kbps|bps|[gmk]bit/s|bit/s|[gmk]b/s|b/s)",
    "ksps": r"(?:msps|ksps|sps|[mk]samples/s|samples/s)",
    "kb": r"(?:kib|kb|kbytes?|kilobytes?)",
    "mb": r"(?:mib|mb|mbytes?|megabytes?)",
    "mm": r"(?:mm|millimetres?|millimeters?)",
    "c": r"(?:°\s*c|deg(?:rees?)?\s*c)",
    "bits": r"(?:bits?|bit)",
    "percent": r"(?:%|percent)",
}
SCALES = {
    "v":{"mv":"0.001","v":"1","volt":"1","volts":"1"},
    "mv":{"mv":"1","v":"1000","volt":"1000","volts":"1000"},
    "ma":{"ma":"1","a":"1000","amp":"1000","amps":"1000","ampere":"1000","amperes":"1000"},
    "mhz":{"ghz":"1000","mhz":"1","khz":"0.001","hz":"0.000001"},
    "mbps":{"gbps":"1000","mbps":"1","kbps":"0.001","bps":"0.000001",
            "gbit/s":"1000","mbit/s":"1","kbit/s":"0.001","bit/s":"0.000001",
            "gb/s":"1000","mb/s":"1","kb/s":"0.001","b/s":"0.000001"},
    "ksps":{"msps":"1000","ksps":"1","sps":"0.001","msamples/s":"1000",
            "ksamples/s":"1","samples/s":"0.001"},
}
# Explicit host-defined interpretations, not expected answers.
COUNT_LABELS = {
    "core_count":r"\b(?:cores?|processors?|cortex)\b",
    "bank_count":r"\bbanks?\b",
    "pin_count":r"\b(?:pins?|qfn[- ]?\d+)\b",
    "total_gpio_count":r"\bgpios?\b",
    "user_gpio_count":r"\bgpios?\b",
    "qspi_gpio_count":r"\b(?:gpio|qspi)\b",
    "analogue_capable_count":r"\b(?:analogue|analog|adc)\b",
    "block_count":r"\b(?:pio|blocks?)\b",
    "state_machines_per_block":r"\bstate machines?\b",
    "uart_count":r"\buarts?\b",
    "spi_count":r"\bspis?\b",
    "i2c_count":r"\bi2c\b",
    "external_input_count":r"\b(?:external|inputs?|channels?)\b",
    "internal_input_count":r"\b(?:internal|temperature sensor)\b",
    "implemented_channel_count":r"\b(?:dma|channels?)\b",
}
HEADER = re.compile(r"\b(?:min(?:imum)?|typ(?:ical)?|max(?:imum)?|nom(?:inal)?|units?)\b",re.I)
CAPTION = re.compile(r"^\s*Table\s+\d+[.: ]",re.I)
SECTION = re.compile(r"^\s*\d+(?:\.\d+){1,4}\.?\s+[A-Za-z]")
COLUMN = re.compile(r"\S(?:.*?\S)?(?=\s{2,}|$)")
ABSOLUTE = re.compile(r"\babsolute\s+(?:maximum|ratings?)|\bstress ratings?\b",re.I)
OPERATING = re.compile(r"\b(?:recommended|normal)\s+operating\b|\boperating\s+(?:conditions|voltage|range|limits?)\b",re.I)
NEGATIVE_FIELDS = {"wrong_ordering_code","external_resistor_tolerance","external_flash_exact_mpn"}


def norm(text):
    # Preserve en dash as a range separator, rather than silently making it a sign.
    return v2.normalized(text.replace("–"," to ").replace("—"," to "))


def unit_for(name):
    suffix=name.rsplit("_",1)[-1]
    return suffix if suffix in UNIT_PATTERNS else None


def factor(unit, expected):
    u=norm(unit).replace(" ","")
    if expected in SCALES:
        return Decimal(SCALES[expected][u])
    return Decimal(1)


def numeric(value):
    return type(value) in (int,float) and (type(value) is int or math.isfinite(value))


def count_supported(value, text, name):
    if not numeric(value) or value<0 or value!=int(value):
        return False
    text=norm(text)
    if name=="qspi_gpio_count":
        # Dedicated flash IO may be named by function rather than bank name.
        # The count must modify those IOs, not an unrelated numeral nearby.
        for m in re.finditer(r"\b(\d+|"+ "|".join(COUNT_WORDS)+r")\s+dedicated\s+(?:i/?o|pins?)s?\s+for\s+(?:q?spi|serial)\s+flash\b",text):
            n=int(m[1]) if m[1].isdigit() else COUNT_WORDS[m[1]]
            if n==value:
                return True
    label=COUNT_LABELS.get(name)
    if label and not re.search(label,text):
        return False
    # Match an explicitly qualified package identifier, not arbitrary suffix digits.
    if name=="pin_count" and re.search(r"\bqfn[- ]"+str(int(value))+r"\b",text):
        return True
    if any(Decimal(n)==Decimal(str(value)) for n in NUMBER.findall(text)):
        return True
    return any(n==value and re.search(r"\b"+w+r"\b",text) for w,n in COUNT_WORDS.items())


def quantities(text, expected):
    """Literal number + physical unit, including a range with shared trailing unit."""
    if expected=="mbps":
        # MB/s is a byte rate, not the same physical quantity as Mb/s.
        text=re.sub(r"\b[GMK]?B(?:/s|ps)\b","BYTE_RATE_UNSUPPORTED",text)
    text=norm(text)
    u=UNIT_PATTERNS[expected]
    n=r"[-+]?(?:\d+(?:\.\d+)?|\.\d+)"
    end=r"(?![a-z0-9])"
    # A count in a register bit encoding or bare address is not a physical rate.
    for m in re.finditer(r"(?<![\w.])("+n+r")\s*(?:-\s*)?("+u+r")"+end,text):
        yield Decimal(m[1])*factor(m[2],expected)
    for m in re.finditer(r"(?<![\w.])("+n+r")\s*(?:to|[-×x])\s*("+n+r")\s*("+u+r")"+end,text):
        f=factor(m[3],expected)
        yield Decimal(m[1])*f
        yield Decimal(m[2])*f
    # A prose range can share a unit after the second endpoint.
    # Restrict "and" to an explicit between-range.
    for m in re.finditer(r"\bbetween\s+("+n+r")\s+and\s+("+n+r")\s*("+u+r")"+end,text):
        f=factor(m[3],expected)
        yield Decimal(m[1])*f
        yield Decimal(m[2])*f


def crystal_range_bound(quote, member, target):
    """Conservative bound/role guard; a design example is not a design range.

    Match both endpoints in the same oscillator-range clause, with explicit
    support/design wording. No expected frequencies or page IDs are used.
    """
    role,side,_=member.split("_")
    n=r"(\d+(?:\.\d+)?)"
    unit=UNIT_PATTERNS["mhz"]
    role_pattern=(r"\bsupports?\s+" if role=="supported" else
                  r"\bdesigned\s+for\s+(?:external\s+)?crystals?\s+")
    pattern=(role_pattern+r"(?:between\s+|from\s+)?"+n+r"\s*("+unit+r")?\s*"
             r"(?:and|to|-)\s*"+n+r"\s*("+unit+r")\b")
    text=norm(quote)
    for m in re.finditer(pattern,text):
        if role=="supported" and not re.match(r"\s*(?:external\s+)?crystals?\b",text[m.end():]):
            continue
        lo=Decimal(m[1])*factor(m[2] or m[4],"mhz")
        hi=Decimal(m[3])*factor(m[4],"mhz")
        if lo<=hi and target==(lo if side=="minimum" else hi):
            return True
    return False


def columns(line):
    return [(m.start(),m.group().strip()) for m in COLUMN.finditer(line)]


def heading(line):
    cells=columns(line)
    names=[v.casefold() for _,v in cells]
    return len(cells)>=3 and sum(bool(HEADER.fullmatch(v)) for v in names)>=2


def nearby_context(pages, page, first, spans):
    """Find nearby preceding table headings/caption in supplied source only."""
    lines=pages[page-1]
    covered=lambda i:any(s.page==page and s.first<=i<=s.last for s in spans)
    result=[]
    for i in range(first-1,max(0,first-25),-1):
        if not covered(i):
            break
        line=lines[i-1]
        if SECTION.match(line):
            result.append((i,line))
            break
        if heading(line):
            if any(heading(h) for _,h in result):
                break
            result.append((i,line))
        elif CAPTION.match(line) or ABSOLUTE.search(line) or OPERATING.search(line):
            result.append((i,line))
            # Poppler often puts the numbered caption and its title on
            # separate physical lines. Capture that title, but never cross
            # this table boundary into an unrelated rating class.
            if CAPTION.match(line) and i+1<first and covered(i+1):
                title=lines[i]
                if (title.strip() and not heading(title) and not SECTION.match(title)
                        and not CAPTION.match(title) and len(title.strip())<=200):
                    if not any(j==i+1 for j,_ in result):
                        result.insert(len(result)-1,(i+1,title))
            break
    return list(reversed(result))


def table_values(row, header, expected):
    """Map layout-preserved numeric cells to nearby column starts.

    Only recognize a unit-bearing row and explicit min/typ/max header.
    Return no value on ambiguous column alignment; not a generic PDF table parser.
    """
    cols=columns(header)
    row_cols=columns(row)
    if len(row_cols)<3:
        return {}
    unit=None
    for _,val in row_cols:
        if expected=="mbps" and re.fullmatch(r"[GMK]?B(?:/s|ps)",val):
            continue
        if re.fullmatch(UNIT_PATTERNS[expected],norm(val)):
            unit=val
    if unit is None:
        return {}
    f=factor(unit,expected)
    result={}
    for pos,val in row_cols:
        if not re.fullmatch(r"[-+]?(?:\d+(?:\.\d+)?|\.\d+)",norm(val)):
            continue
        # pdftotext aligns numeric cells with column starts or right edges.
        nearest=sorted((abs(pos-p),label) for p,label in cols)
        if nearest[0][0]>12 or (len(nearest)>1 and nearest[0][0]==nearest[1][0]):
            continue
        label=nearest[0][1].casefold()
        key=next((k for k in ("min","max","typ","nom") if label.startswith(k)),None)
        if key:
            if key in result:
                return {}
            result[key]=Decimal(norm(val))*f
    return result


def candidate_spans(db,pages,questions,contract,max_bytes,previous=(),recovery=False):
    """Use V2 rankings, enrich with complete nearby table context and diversify recovery."""
    _,traces=v2.retrieve(db,pages,questions,contract,max_bytes)
    ranked=[]
    for t in traces:
        ranked.append(list(t["ranked_spans"]))
    selected=[]
    prior={(s.page,i) for s in previous for i in range(s.first,s.last+1)}
    seen=set()
    # Fair round robin; on pass two use previously unseen spans first.
    for novel_only in ([True,False] if recovery else [False]):
        for rank in range(max((len(x) for x in ranked),default=0)):
            for hits in ranked:
                if rank>=len(hits):
                    continue
                h=hits[rank]
                p,a,b=h["page"],h["first_line"],h["last_line"]
                lines=pages[p-1]
                a,b=max(1,a-4),min(len(lines),b+6)
                # Include nearest preceding header/caption and subsequent rows,
                # bounded to this page and a small expansion.
                for i in range(a-1,max(0,a-25),-1):
                    line=lines[i-1]
                    if SECTION.match(line):
                        break
                    if heading(line) or CAPTION.match(line):
                        a=i
                        if CAPTION.match(line):
                            break
                if any(heading(x) or CAPTION.match(x) for x in lines[a-1:b]):
                    b=min(len(lines),b+12)
                if novel_only and all((p,i) in prior for i in range(a,b+1)):
                    continue
                key=(p,a,b)
                if key in seen:
                    continue
                seen.add(key)
                overlap=[j for j,s in enumerate(selected) if s.page==p and s.first<=b+1 and a<=s.last+1]
                first=min([a]+[selected[j].first for j in overlap])
                last=max([b]+[selected[j].last for j in overlap])
                new=v2.render_span(p,first,last,pages)
                trial=[s for j,s in enumerate(selected) if j not in overlap]
                trial.insert(overlap[0] if overlap else len(trial),new)
                if sum(len(s.render().encode())+2 for s in trial)<=max_bytes:
                    selected=trial
    return selected,traces


def rating_matches(field, local):
    # Classification belongs to this row, not a different citation in the cell.
    labels="\n".join(h for _,h in local)
    absolute=bool(ABSOLUTE.search(labels))
    operating=bool(OPERATING.search(labels))
    # A supply-specifications caption with explicit Min/Typ/Max columns
    # is an operating specification, not a stress table. Require both
    # local signals and reject any conflicting absolute-rating label.
    # No part number, table number, page, domain or expected value is used.
    supply_spec=bool(re.search(r"\bpower supply specifications\b",labels,re.I))
    typical_header=any(heading(h) and all(any(v.casefold().startswith(k)
                       for _,v in columns(h)) for k in ("min","typ","max"))
                       for _,h in local)
    operating=operating or (supply_spec and typical_header)
    return absolute and not operating if field=="absolute_supply" else operating and not absolute


def evidence_cell(cell, columns_spec, field, member, spans,pages,source):
    refs=v2.citations(cell["evidence"],spans,pages,source)
    text="\n".join(r["quote"] for r in refs)
    context=[]
    parsed=[]
    for r in refs:
        page=r["page"]
        for i in range(r["first_line"],r["last_line"]+1):
            line=pages[page-1][i-1]
            headings=nearby_context(pages,page,i,spans)
            # Also allow a header that is explicitly cited just before the row.
            for j,h in headings:
                if (page,j,h) not in context:
                    context.append((page,j,h))
                if heading(h):
                    parsed.append((line,h,headings))
    if "domain" in cell and not re.search(r"(?<!\w)"+re.escape(norm(cell["domain"]))+r"(?!\w)",norm(text)):
        raise ValueError("DOMAIN_NOT_IN_CITATION")
    for name,kind in columns_spec.items():
        val=cell[name]
        if val is None and kind.endswith("?"):
            continue
        if kind.rstrip("?") not in ("int","number"):
            if not isinstance(val,str) or not val.strip() or len(val)>800:
                raise ValueError("INVALID_TEXT_VALUE")
            continue
        actual_name=member if name=="value" else name
        if not numeric(val):
            raise ValueError("INVALID_NUMBER")
        unit=unit_for(actual_name)
        if not unit:
            if not count_supported(val,text,actual_name):
                raise ValueError("COUNT_NOT_SUPPORTED")
            if actual_name=="implemented_channel_count" and not re.search(r"\brp2040\b",norm(text)):
                # Scope generic IP qualifiers to the count statement,
                # rather than e.g. a preceding transfer-width sentence.
                statements=re.split(r"[.!?;]\s+",norm(text))
                relevant=[s for s in statements if re.search(r"\bchannels?\b",s)
                          and count_supported(val,s,actual_name)]
                if relevant and all(re.search(r"\b(?:configur(?:able|ed)|up to|maximum)\b",s)
                                    for s in relevant):
                    raise ValueError("GENERIC_IP_CAPACITY")
            continue
        target=Decimal(str(val))
        if field=="crystal" and actual_name in (
            "supported_minimum_mhz","supported_maximum_mhz",
            "designed_minimum_mhz","designed_maximum_mhz"):
            if not any(crystal_range_bound(ref["quote"],actual_name,target) for ref in refs):
                raise ValueError("CRYSTAL_RANGE_ROLE_OR_BOUND_NOT_SUPPORTED")
            continue
        bound=next((k for k in ("min","max","nom") if actual_name.startswith(
            {"min":"minimum_","max":"maximum_","nom":"nominal_"}[k])),None)
        if field in ("operating_supply","absolute_supply"):
            # Do not infer limits from a nominal value or regulator setpoint.
            if field=="operating_supply" and bound=="nom":
                domain_pattern=r"(?<!\w)"+re.escape(norm(cell["domain"]))+r"(?!\w)"
                prose_supported=any(re.search(domain_pattern,norm(line))
                           and re.search(r"\bnominal\b",norm(line))
                           and target in quantities(line,unit) for line in text.splitlines())
                table_supported=any(
                    re.search(domain_pattern,norm(line))
                    and rating_matches(field,local)
                    and any(table_values(line,h,unit).get(k)==target for k in ("typ","nom"))
                    for line,h,local in parsed)
                if not (prose_supported or table_supported):
                    raise ValueError("NOMINAL_VALUE_CONTEXT_REQUIRED")
                continue
            if bound in ("min","max"):
                if not any(
                    re.search(r"(?<!\w)"+re.escape(norm(cell["domain"]))+r"(?!\w)",norm(line))
                    and table_values(line,h,unit).get(bound)==target
                    and rating_matches(field, local)
                    for line,h,local in parsed
                ):
                    raise ValueError("SUPPLY_BOUND_COLUMN_NOT_SUPPORTED")
                continue
        if target not in quantities(text,unit):
            # Numeric columns in layout tables can carry a shared trailing unit.
            if not any(target in table_values(line,h,unit).values() for line,h,_ in parsed):
                raise ValueError("VALUE_UNIT_NOT_SUPPORTED")
    if "minimum_v" in cell and cell["minimum_v"] is not None and cell.get("maximum_v") is not None:
        if cell["minimum_v"]>cell["maximum_v"]:
            raise ValueError("INVERTED_RANGE")
    if any(not c.strip() or len(c)>400 for c in cell["conditions"]):
        raise ValueError("INVALID_CONDITION")
    return {**cell,"evidence":refs,"table_context":[
        {"page":p,"line":i,"quote":h} for p,i,h in context]}


def field_status(answer):
    states=[m["status"] for m in answer["members"].values()]
    answer["status"]="found" if all(x=="proposed" for x in states) else (
        "partial" if any(x in ("proposed","partial") for x in states) else "insufficient_evidence")


def reconstruct(response,questions,contract,spans,pages,source):
    raw=response.model_dump(mode="json")
    result=[]
    for q in questions:
        fid=q["field_id"]
        members={}
        for name,rule in contract["fields"][fid]["members"].items():
            cell=raw[fid][name]
            if cell is None:
                members[name]={"status":"unresolved","value":None}
                continue
            if isinstance(rule,str):
                try:
                    members[name]={"status":"proposed",**evidence_cell(
                        cell,{"value":rule},fid,name,spans,pages,source)}
                except ValueError as e:
                    members[name]={"status":"rejected","value":None,"reason":str(e),"rejected_proposal":cell}
                continue
            accepted,rejected,keys=[],[],set()
            for row in cell[:32]:
                try:
                    if rule.get("require_any") and not any(row[k] is not None for k in rule["require_any"]):
                        raise ValueError("EMPTY_ROW_VALUES")
                    key=row_key(row,rule)
                    if key in keys:
                        raise ValueError("DUPLICATE_ROW")
                    accepted.append(evidence_cell(row,rule["rows"],fid,name,spans,pages,source))
                    keys.add(key)
                except ValueError as e:
                    rejected.append({"reason":str(e),"proposal":row})
            if len(cell)>32:
                rejected.append({"reason":"TABLE_ROW_LIMIT","omitted_rows":len(cell)-32})
            status=("partial" if rejected else "proposed") if accepted else ("rejected" if rejected else "unresolved")
            members[name]={"status":status,"value":accepted or None,"rejected_rows":rejected,
                           "table_completeness":"not_independently_verified"}
        answer={"field_id":fid,"members":members}
        field_status(answer)
        result.append(answer)
    coverage(result)
    return result


def row_key(row,rule):
    return tuple(norm(str(row[k])) for k in rule["key"])


def coverage(answers):
    """Check consistency against domains actually discovered in the same batch."""
    by={a["field_id"]:a for a in answers}
    domains=by.get("supply_domains",{}).get("members",{}).get("domains",{}).get("value") or []
    required={norm(r["domain"]) for r in domains}
    for fid,name in (("operating_supply","ranges"),("absolute_supply","limits")):
        if fid not in by:
            continue
        member=by[fid]["members"].get(name)
        if not member:
            continue
        rows=member.get("value") or []
        complete=set()
        for row in rows:
            if row.get("minimum_v") is not None and row.get("maximum_v") is not None:
                complete.add(norm(row["domain"]))
        missing=sorted(required-complete)
        member["missing_discovered_domains"]=missing
        if missing and member["status"]=="proposed":
            member["status"]="partial"
        field_status(by[fid])


def recovery_plan(answers,questions,contract):
    """One host-defined follow-up per original batch, no new task IDs."""
    sub=deepcopy(contract)
    sub["fields"]={}
    qs=[]
    for answer in answers:
        fid=answer["field_id"]
        if fid in NEGATIVE_FIELDS:
            continue  # Don't turn an appropriate abstention into a forced answer.
        spec=deepcopy(contract["fields"][fid])
        pending={n:spec["members"][n] for n,m in answer["members"].items()
                 if m["status"]!="proposed" or (
                     fid=="clock_limits" and len(m.get("value") or [])==1)}
        if not pending:
            continue
        spec["members"]=pending
        spec["search_terms"] += [f"{fid.replace('_',' ')} {n.replace('_',' ')}" for n in pending]
        sub["fields"][fid]=spec
        q=deepcopy(next(q for q in questions if q["field_id"]==fid))
        q["question"]+=" Resolve only these members: "+", ".join(pending)
        qs.append(q)
    return qs,sub


def merge_recovery(first,second,contract):
    """Never overwrite a proposed scalar or silently replace conflicting table rows."""
    merged=deepcopy(first)
    by={a["field_id"]:a for a in merged}
    changes=[]
    for a in second:
        fid=a["field_id"]
        for name,new in a["members"].items():
            old=by[fid]["members"][name]
            rule=contract["fields"][fid]["members"][name]
            if isinstance(rule,str):
                if old["status"]!="proposed" and new["status"]=="proposed":
                    by[fid]["members"][name]=deepcopy(new)
                    changes.append({"field_id":fid,"member":name,"action":"recovered"})
                continue
            if not new.get("value"):
                continue
            current=deepcopy(old.get("value") or [])
            keys={row_key(r,rule):r for r in current}
            conflicts=[]
            for row in new["value"]:
                k=row_key(row,rule)
                if k not in keys:
                    current.append(deepcopy(row))
                    keys[k]=current[-1]
                    changes.append({"field_id":fid,"member":name,"action":"added_row"})
                    continue
                existing=keys[k]
                clashes=[c for c in rule["rows"] if existing[c] is not None and row[c] is not None and existing[c]!=row[c]]
                if clashes:
                    conflicts.append({"key":list(k),"columns":clashes,"proposal":row})
                    continue
                # Do not splice columns with incompatible qualifiers. Retain the
                # original row if the new evidence does not independently cover it.
                if existing["conditions"]==row["conditions"] and all(
                    existing[c] is None or existing[c]==row[c] for c in rule["rows"]
                ) and any(existing[c] is None and row[c] is not None for c in rule["rows"]):
                    i=current.index(existing)
                    current[i]=deepcopy(row)
                    keys[k]=current[i]
                    changes.append({"field_id":fid,"member":name,"action":"completed_row"})
            by[fid]["members"][name]={**old,"value":current,
                "status":"partial" if conflicts or old["status"]=="partial" or new["status"]=="partial" else "proposed",
                "recovery_conflicts":conflicts,"table_completeness":"not_independently_verified"}
        field_status(by[fid])
    coverage(merged)
    return merged,changes
