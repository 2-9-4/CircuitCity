#!/usr/bin/env python3
"""Docling/BM25 fixed questionnaire ablation; local, public fixture, unqualified."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter, deque
from contextlib import closing
from importlib.metadata import version
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from uuid import NAMESPACE_URL, uuid5

from benchmarks import run_document_eval_v3 as v3
from benchmarks import run_document_eval_v2 as v2
from benchmarks import document_evidence_v3 as rules
from benchmarks import run_document_eval_v4 as v4
from circuitcity.agents.isolation import verify_local
from circuitcity.contracts.profiles import Capabilities, ExecutionProfile
from circuitcity.parts.evidence import extract_pdf_text
from circuitcity.providers.base import BackendError, ChatRequest
from circuitcity.providers.ollama import OllamaBackend

v1 = v2.v1
ORIGIN = "http://127.0.0.1:11434"
SYSTEM = v4.FINAL_SYSTEM + """
Each selected page has Docling reconstructed Markdown for layout and table context
and original Poppler numbered lines for citations. Only the numbered lines are
citable. Markdown is a parser interpretation, not independent evidence. Do not
invent line IDs or cite Markdown headings as line IDs. If a table or figure
cannot be corroborated in the numbered lines, leave the affected value null.
Use [] for no conditions, never [""] or ["[]"].
"""


def atomic_json(path, value):
    """Publish complete files only; one preparer per cache directory."""
    tmp = path.with_name(path.name + ".tmp")
    v1.write_json(tmp, value)
    tmp.replace(path)


def page_ranges(total, size):
    if min(total, size) < 1:
        raise ValueError("Page count and chunk size must be positive")
    return [(first, min(first + size - 1, total))
            for first in range(1, total + 1, size)]


def read_chunk(path, recipe_id, first, last):
    envelope = json.loads(path.read_text())
    data = envelope["data"]
    if (envelope["sha256"] != v1.digest(v1.stable(data))
            or data["recipe_id"] != recipe_id
            or data["range"] != [first, last]
            or len(data["markdown"]) != last - first + 1
            or not all(isinstance(x, str) for x in data["markdown"])
            or set(map(int, data["document"]["pages"])) != set(range(first, last + 1))):
        raise ValueError(f"Invalid Docling checkpoint: {path}")
    return data


def prepare(pdf, cache, artifacts, device, source, *, chunk_pages=32,
            threads=8, parser_threads=0, layout_batch_size=None,
            table_batch_size=4, table_mode="accurate", chunk_limit=None):
    """Bounded page ranges, reusable model pipeline and resumable local cache."""
    import logging
    from docling.datamodel.base_models import InputFormat, ConversionStatus
    from docling.datamodel.pipeline_options import ThreadedPdfPipelineOptions, TableFormerMode
    from docling.datamodel.accelerator_options import AcceleratorOptions, AcceleratorDevice
    from docling.document_converter import DocumentConverter, PdfFormatOption

    if not artifacts or not artifacts.is_dir() or not any(artifacts.iterdir()):
        raise ValueError("Provide downloaded --artifacts directory")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    cache.mkdir(parents=True, exist_ok=True)
    if (cache / "manifest.json").exists():
        raise ValueError("Cache already exists; reuse it or select a new directory")
    layout_batch_size = layout_batch_size if layout_batch_size is not None else (16 if device == "cuda" else 4)
    if min(chunk_pages, threads, layout_batch_size, table_batch_size) < 1 or parser_threads < 0:
        raise ValueError("Invalid Docling preparation settings")
    if chunk_limit is not None and chunk_limit < 1:
        raise ValueError("Chunk limit must be positive")
    logging.basicConfig(level=logging.INFO)
    start = time.monotonic()
    if device == "cuda":
        import torch
        if not torch.cuda.is_available():
            raise ValueError("CUDA requested but PyTorch cannot access CUDA")
        print(f"CUDA: {torch.cuda.get_device_name(0)}", flush=True)
    expected = source["physical_pages"]
    recipe = {
        "cache_format": 2, "source": source,
        "docling": version("docling"), "docling_core": version("docling-core"),
        "docling_parse": version("docling-parse"), "torch": version("torch"),
        "device": device, "ocr": False, "table_mode": table_mode,
        "chunk_pages": chunk_pages, "threads": threads,
        "parser_threads": parser_threads, "layout_batch_size": layout_batch_size,
        "table_batch_size": table_batch_size, "physical_pages": expected,
        "artifact_files": {str(p.relative_to(artifacts)): v1.digest(p.read_bytes())
                           for p in sorted(artifacts.rglob("*")) if p.is_file()},
        "preparer_sha256": v1.digest(Path(__file__).read_bytes()),
    }
    recipe_id = v1.digest(v1.stable(recipe))
    recipe_path = cache / "prepare-recipe.json"
    if recipe_path.exists():
        if json.loads(recipe_path.read_text()) != recipe:
            raise ValueError("Preparation recipe changed; use a new cache directory")
    else:
        if any(cache.iterdir()):
            raise ValueError("Nonempty cache without a preparation recipe; use a new directory")
        atomic_json(recipe_path, recipe)
    options = ThreadedPdfPipelineOptions(
        artifacts_path=artifacts.resolve(), do_ocr=False,
        do_table_structure=True, enable_remote_services=False,
        layout_batch_size=layout_batch_size, table_batch_size=table_batch_size,
        accelerator_options=AcceleratorOptions(
            num_threads=threads, device=AcceleratorDevice.CPU if device == "cpu" else AcceleratorDevice.CUDA),
    )
    options.table_structure_options.mode = (TableFormerMode.ACCURATE
                                            if table_mode == "accurate" else TableFormerMode.FAST)
    backend_kwargs = {}
    if parser_threads:
        try:
            from docling.datamodel.backend_options import ThreadedDoclingParseBackendOptions
        except ImportError as exc:
            raise ValueError("Installed Docling lacks threaded parser options; upgrade or omit --parser-threads") from exc
        if "backend_options" not in PdfFormatOption.model_fields:
            raise ValueError("Installed Docling lacks PdfFormatOption.backend_options")
        backend_kwargs["backend_options"] = ThreadedDoclingParseBackendOptions(
            parser_threads=parser_threads)
    converter = None
    markdown, chunks = [], []
    tables = pictures = new_chunks = 0
    total_conversion_ms = total_export_ms = 0
    for first, last in page_ranges(expected, chunk_pages):
        path = cache / f"chunk-{first:04d}-{last:04d}.json"
        if path.exists():
            data = read_chunk(path, recipe_id, first, last)
            print(f"Pages {first}-{last}/{expected}: checkpoint reused", flush=True)
        else:
            if chunk_limit is not None and new_chunks >= chunk_limit:
                print(f"Paused after {new_chunks} new chunks; rerun the same command to resume", flush=True)
                return None
            if converter is None:
                converter = DocumentConverter(format_options={
                    InputFormat.PDF: PdfFormatOption(pipeline_options=options, **backend_kwargs)})
            print(f"Pages {first}-{last}/{expected}: converting", flush=True)
            t = time.monotonic()
            conversion = converter.convert(pdf.resolve(), page_range=(first, last), raises_on_error=True)
            if conversion.status != ConversionStatus.SUCCESS:
                raise ValueError("Docling did not complete successfully: " + str(conversion.status))
            doc = conversion.document
            if set(doc.pages) != set(range(first, last + 1)):
                raise ValueError(f"Docling physical page numbering/count mismatch for {first}-{last}")
            conversion_ms = round((time.monotonic() - t) * 1000)
            print(f"Pages {first}-{last}: conversion {conversion_ms/1000:.2f}s; exporting Markdown", flush=True)
            t = time.monotonic()
            md = [doc.export_to_markdown(page_no=n, escape_underscores=False)
                  for n in range(first, last + 1)]
            export_ms = round((time.monotonic() - t) * 1000)
            data = {"recipe_id": recipe_id, "range": [first, last],
                    "document": json.loads(json.dumps(doc.export_to_dict())), "markdown": md,
                    "tables": len(doc.tables), "pictures": len(doc.pictures),
                    "conversion_ms": conversion_ms, "export_ms": export_ms}
            atomic_json(path, {"data": data, "sha256": v1.digest(v1.stable(data))})
            new_chunks += 1
            print(f"Pages {first}-{last}: Markdown {export_ms/1000:.2f}s; checkpoint saved", flush=True)
            del conversion, doc
        markdown.extend(data["markdown"])
        tables += data["tables"]
        pictures += data["pictures"]
        total_conversion_ms += data["conversion_ms"]
        total_export_ms += data["export_ms"]
        chunks.append({"file": path.name, "range": [first, last],
                       "sha256": v1.digest(path.read_bytes()),
                       "conversion_ms": data["conversion_ms"], "export_ms": data["export_ms"]})
        del data
    # Retain absolute provenance in independent DoclingDocuments.
    atomic_json(cache / "document.json", {"cache_format": 2, "recipe_id": recipe_id, "chunks": chunks})
    atomic_json(cache / "pages.json", markdown)
    manifest = {
        **recipe, "recipe_id": recipe_id, "empty_markdown_pages": [
            n for n, page in enumerate(markdown, 1) if not page.strip()],
        "tables": tables, "pictures": pictures,
        "markdown_sha256": v1.digest(v1.stable(markdown)),
        "document_sha256": v1.digest((cache / "document.json").read_bytes()),
        "conversion_ms": total_conversion_ms, "export_ms": total_export_ms,
        "elapsed_ms": round((time.monotonic() - start) * 1000),
    }
    atomic_json(cache / "manifest.json", manifest)
    return manifest


def load_cache(cache, source):
    manifest = json.loads((cache / "manifest.json").read_text())
    markdown = json.loads((cache / "pages.json").read_text())
    if (manifest["source"] != source or len(markdown) != source["physical_pages"]
            or not all(isinstance(x, str) for x in markdown)
            or v1.digest(v1.stable(markdown)) != manifest["markdown_sha256"]
            or v1.digest((cache / "document.json").read_bytes()) != manifest["document_sha256"]):
        raise ValueError("Docling cache source/content mismatch")
    if manifest.get("cache_format") == 2:
        chunk_index = json.loads((cache / "document.json").read_text())
        ranges = page_ranges(source["physical_pages"], manifest["chunk_pages"])
        if (chunk_index["cache_format"] != 2 or chunk_index["recipe_id"] != manifest["recipe_id"]
                or len(chunk_index["chunks"]) != len(ranges)):
            raise ValueError("Invalid Docling chunk index")
        for entry, (first, last) in zip(chunk_index["chunks"], ranges):
            name = f"chunk-{first:04d}-{last:04d}.json"
            if (entry["file"] != name or entry["range"] != [first, last]
                    or v1.digest((cache / name).read_bytes()) != entry["sha256"]):
                raise ValueError("Docling chunk content mismatch")
    return manifest, markdown


def index(db, markdown):
    db.execute("CREATE VIRTUAL TABLE pages USING fts5(page UNINDEXED, text)")
    db.executemany("INSERT INTO pages VALUES (?,?)", enumerate(markdown, 1))


def retrieve(db, markdown, pages, questions, contract, max_bytes, max_pages):
    """Rank every page for fixed question-derived queries, diversify round-robin.
    Whole page bundles are admitted atomically; no chopped tables or fake IDs.
    """
    queues, traces = [], []
    for q in questions:
        fid = q["field_id"]
        for term in dict.fromkeys([q["question"], *contract["fields"][fid]["search_terms"]]):
            query = v2.query_for(term)
            hits = [p for (p,) in db.execute(
                "SELECT page FROM pages WHERE pages MATCH ? ORDER BY bm25(pages),page LIMIT 30",
                (query,))] if query else []
            queues.append(deque(hits))
            traces.append({"field_id": fid, "query": query, "ranked_pages": hits})
    selected, seen, spans, blocks = [], set(), [], []
    used = 0
    while any(queues) and len(selected) < max_pages:
        for queue in queues:
            if not queue:
                continue
            page = queue.popleft()
            if page in seen:
                continue
            seen.add(page)
            if not pages[page-1] or not markdown[page-1].strip():
                continue
            span = v2.render_span(page, 1, len(pages[page-1]), pages)
            block = (f"## Docling layout of physical page {page} (not citation IDs)\n"
                     + markdown[page-1] + "\n\nOriginal numbered source lines:\n"
                     + span.render())
            size = len(block.encode()) + 2
            if used + size > max_bytes:
                continue
            selected.append(page)
            spans.append(span)
            blocks.append(block)
            used += size
            if len(selected) == max_pages:
                break
    return spans, "\n\n".join(blocks), traces


def graph_worker(request_path):
    """Explicit local Docling Graph pipeline, isolated from ambient API credentials.
    Third-party runtime is not an OS network sandbox. Public fixture only.
    """
    from docling_graph import PipelineConfig, run_pipeline
    request = json.loads(request_path.read_text())
    model = v2.response_model(request["questions"], request["contract"])
    model.__doc__ = SYSTEM
    config = PipelineConfig(
        source=str(request_path.parent / "evidence.md"), template=model,
        backend="llm", inference="local", provider_override="ollama",
        model_override=request["model"], processing_mode="many-to-one",
        extraction_contract="direct", use_chunking=False, gleaning_enabled=False,
        dump_to_disk=False, structured_output=True, structured_sparse_check=False,
        llm_overrides={
            "generation": {"temperature": 0.0, "max_tokens": request["output_tokens"]},
            "reliability": {"timeout_s": request["seconds"], "max_retries": 0},
            "context_limit": request["context"], "max_output_tokens": request["output_tokens"],
        },
    )
    result = run_pipeline(config)
    models = result.extracted_models or []
    if len(models) != 1:
        raise ValueError("Expected exactly one questionnaire instance")
    v1.write_json(request_path.parent / "graph-result.json", models[0].model_dump(mode="json"))


def graph_call(args, profile, attempt, user, questions, contract):
    deadline = time.time() + args.seconds
    verify_local(profile, ORIGIN, deadline)
    request = attempt / "graph-request.json"
    (attempt / "evidence.md").write_text(SYSTEM + "\n\n" + user)
    v1.write_json(request, {
        "questions": questions, "contract": contract, "model": args.model,
        "output_tokens": args.output_tokens, "context": args.context, "seconds": args.seconds,
    })
    home = attempt / "home"
    home.mkdir()
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home),
        "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        "OLLAMA_BASE_URL": ORIGIN, "OLLAMA_HOST": ORIGIN, "OLLAMA_API_BASE": ORIGIN,
        "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1", "LITELLM_TELEMETRY": "False",
        "LITELLM_LOCAL_MODEL_COST_MAP": "True", "DO_NOT_TRACK": "1",
    }
    with (attempt / "graph.log").open("w") as log:
        proc = subprocess.run(
            [sys.executable, "-m", "benchmarks.run_document_eval_docling",
             "--graph-worker", str(request.resolve())],
            cwd=attempt, env=env, stdout=log, stderr=subprocess.STDOUT,
            timeout=max(0.1, deadline - time.time()), check=False)
    if proc.returncode:
        raise ValueError("DOCLING_GRAPH_FAILED (see graph.log)")
    verify_local(profile, ORIGIN, deadline)
    return (attempt / "graph-result.json").read_text()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--artifacts", type=Path)
    p.add_argument("--prepare-only", action="store_true")
    p.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    p.add_argument("--chunk-pages", type=int, default=32)
    p.add_argument("--threads", type=int, default=8)
    p.add_argument("--parser-threads", type=int, default=0, help="0 uses Docling default")
    p.add_argument("--layout-batch-size", type=int, help="default 16 CUDA / 4 CPU")
    p.add_argument("--table-batch-size", type=int, default=4)
    p.add_argument("--table-mode", choices=("accurate", "fast"), default="accurate")
    p.add_argument("--prepare-chunk-limit", type=int, help="stop after N new checkpoints")
    p.add_argument("--pdf", type=Path, default=v1.ROOT / "pdfs/rp2040-datasheet.pdf")
    p.add_argument("--work", type=Path)
    p.add_argument("--model")
    p.add_argument("--digest")
    p.add_argument("--version")
    p.add_argument("--confirm-cloud-disabled", action="store_true")
    p.add_argument("--engine", choices=("native", "graph"), default="native")
    p.add_argument("--think", choices=("off", "on"), default="off")
    p.add_argument("--context", type=int, default=16384)
    p.add_argument("--input-tokens", type=int, default=12288)
    p.add_argument("--output-tokens", type=int, default=4096)
    p.add_argument("--evidence-bytes", type=int, default=30000)
    p.add_argument("--max-pages", type=int, default=8)
    p.add_argument("--seconds", type=int, default=180)
    p.add_argument("--batch-id", action="append", default=[])
    args = p.parse_args()
    fixture = json.loads(v1.FIXTURE.read_text())
    contract = json.loads(v2.CONTRACT.read_text())
    source = fixture["source"]
    raw = args.pdf.read_bytes()
    if v1.digest(raw) != source["sha256"]:
        p.error("Exact pinned public RP2040 PDF required")
    if args.prepare_only:
        manifest = prepare(args.pdf, args.cache, args.artifacts, args.device, source,
                           chunk_pages=args.chunk_pages, threads=args.threads,
                           parser_threads=args.parser_threads, layout_batch_size=args.layout_batch_size,
                           table_batch_size=args.table_batch_size, table_mode=args.table_mode,
                           chunk_limit=args.prepare_chunk_limit)
        if manifest is not None:
            print(json.dumps(manifest, indent=2), flush=True)
        return 0
    if not (args.work and args.model and args.digest and args.version and args.confirm_cloud_disabled):
        p.error("Inference requires work/model/digest/version/--confirm-cloud-disabled")
    if min(args.context,args.input_tokens,args.output_tokens,args.evidence_bytes,
           args.max_pages,args.seconds) < 1 or args.input_tokens + args.output_tokens > args.context:
        p.error("Invalid budgets")
    if args.engine == "graph" and args.think != "off":
        p.error("Graph uses provider-default thinking, not an enforced thinking setting")
    manifest, markdown = load_cache(args.cache, source)
    pages = [x.splitlines() for x in extract_pdf_text(raw)]
    if len(pages) != len(markdown):
        p.error("Poppler and Docling page count mismatch")
    jobs = list(v1.batches(fixture, 3))
    if set(args.batch_id) - {bid for bid, _ in jobs}:
        p.error("Unknown batch ID")
    config = {
        "fixture": fixture, "contract": contract, "docling_cache": manifest,
        "page_text_sha256": v1.digest(v1.stable(pages)),
        "script_hashes": {Path(m.__file__).name: v1.digest(Path(m.__file__).read_bytes())
                          for m in (v1,v2,v3,v4,rules,sys.modules[__name__])},
        "model": args.model, "digest": args.digest, "version": args.version,
        "engine": args.engine, "docling_graph": version("docling-graph") if args.engine=="graph" else None,
        "thinking": args.think if args.engine=="native" else "provider_default_unverified",
        "context": args.context, "input_tokens": args.input_tokens, "output_tokens": args.output_tokens,
        "evidence_bytes": args.evidence_bytes, "max_pages": args.max_pages, "seconds": args.seconds,
        "retrieval": "docling_page_bm25_round_robin_v1", "system": SYSTEM,
    }
    run_id = v1.digest(v1.stable(config))
    run = args.work.resolve() / run_id
    run.mkdir(parents=True, exist_ok=True)
    profile = ExecutionProfile(profile_id=uuid5(NAMESPACE_URL, run_id),
        engine="direct", engine_version="1", backend="ollama_local", backend_version=args.version,
        model=args.model, model_revision=args.digest, auth="none", billing="local_compute",
        network="loopback", tier="T1",
        capabilities=Capabilities(structured_output=True,context_tokens=args.context))
    diagnostics = []
    backend = OllamaBackend(profile, cloud_disabled=True, thinking=args.think, diagnostic=diagnostics.append)
    verify_local(profile, ORIGIN, time.time()+30)
    v1.write_json(run/"config.json", config)
    report_path = run/"report.json"
    rows = json.loads(report_path.read_text())["batches"] if report_path.exists() else []
    done = {row["batch_id"] for row in rows}

    def save():
        members = Counter(m["status"] for row in rows for a in row["answers"] for m in a["members"].values())
        fields = Counter(a["status"] for row in rows for a in row["answers"])
        v1.write_json(report_path, {
            "schema_version": 1, "benchmark": "docling", "run_id": run_id,
            "status": "development_unscored", "qualification": False,
            "engine": args.engine, "model": args.model, "full_document_pages": len(pages),
            "docling_tables": manifest["tables"], "docling_pictures": manifest["pictures"],
            "expected_fields": sum(len(qs) for _,qs in jobs),
            "expected_members": sum(len(f["members"]) for f in contract["fields"].values()),
            "expected_batches": len(jobs), "attempted_batches": len(rows),
            "structurally_valid_batches": sum(r["status"]=="structurally_valid" for r in rows),
            "field_status_counts": dict(fields), "member_status_counts": dict(members),
            "complete": len(rows)==len(jobs), "batches": rows,
        })

    print(f"Report: {report_path}", flush=True)
    with closing(sqlite3.connect(":memory:")) as db:
        index(db, markdown)
        for bid, questions in jobs:
            if bid in done or (args.batch_id and bid not in args.batch_id):
                continue
            attempt = run/"attempts"/bid
            attempt.mkdir(parents=True, exist_ok=False)
            start = time.monotonic()
            spans, evidence, traces = retrieve(db, markdown, pages, questions, contract,
                                             args.evidence_bytes, args.max_pages)
            model = v2.response_model(questions, contract)
            user = json.dumps({"part":source["mpn"],"questions":questions,
                "requested_members":{q["field_id"]:contract["fields"][q["field_id"]]["members"]
                                     for q in questions}}, ensure_ascii=False) + "\n\n" + evidence
            schema = v4.final_schema(model)
            row = {"batch_id":bid,"field_ids":[q["field_id"] for q in questions],
                "status":"failed","answers":[],"usage":None,"retrieval":traces,
                "supplied_spans":[{"page":s.page,"first_line":s.first,"last_line":s.last} for s in spans],
                "prompt_bytes":len(user.encode())+len(SYSTEM.encode()),
                "evidence_sha256":v1.digest(evidence.encode()),
                "schema_bytes":len(v1.stable(schema)),
                "retrieval_elapsed_ms":round((time.monotonic()-start)*1000)}
            diagnostics.clear()
            try:
                if not spans:
                    raise ValueError("NO_RETRIEVED_EVIDENCE")
                if args.engine == "native":
                    async def call():
                        return await asyncio.wait_for(backend.chat(ChatRequest(
                            system=SYSTEM,user=user,schema=schema,context_tokens=args.context,
                            input_tokens=args.input_tokens,output_tokens=args.output_tokens)),
                            timeout=args.seconds)
                    reply = asyncio.run(call())
                    row["usage"] = reply.usage.model_dump(mode="json")
                    i,o = reply.usage.input_tokens,reply.usage.output_tokens
                    if i is None or o is None or i>args.input_tokens or o>args.output_tokens:
                        raise ValueError("MISSING_OR_OVER_BUDGET_USAGE")
                    content = reply.content
                else:
                    content = graph_call(args,profile,attempt,user,questions,contract)
                response = v2.parse_response(content,model)
                row["answers"] = rules.reconstruct(response,questions,contract,spans,pages,source)
                row["status"] = "structurally_valid"
            except (asyncio.TimeoutError, subprocess.TimeoutExpired):
                row["failure_code"] = "TIMEOUT"
            except BackendError as exc:
                row["failure_code"] = str(exc)
            except ValueError as exc:
                # Never write Pydantic error content or arbitrary upstream response.
                row["failure_code"] = str(exc) if type(exc) is ValueError else "INVALID_RESPONSE_SCHEMA"
            row["elapsed_ms"] = round((time.monotonic()-start)*1000)
            row["diagnostics"] = list(diagnostics)
            rows.append(row)
            save()
            print(f"{bid}: {row['status']} {row.get('failure_code','')} "
                  f"({len(spans)} pages, {row['elapsed_ms']} ms)", flush=True)
    save()
    print(report_path)
    return 0 if len(rows)==len(jobs) and all(r["status"]=="structurally_valid" for r in rows) else 1


if __name__ == "__main__":
    if len(sys.argv)==3 and sys.argv[1]=="--graph-worker":
        graph_worker(Path(sys.argv[2]))
    else:
        raise SystemExit(main())
