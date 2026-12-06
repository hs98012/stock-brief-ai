#!/usr/bin/env python3
"""Read-only stage trace of test-v2/test-v3 gold units (docs/failure-analysis.md). Never calls generation.

For every answerable case it re-runs collect_analysis_evidence with the measured settings (top_k 10) and
records where the gold evidence is lost: PDF text -> final_text -> chunk -> BM25/vector/RRF rank ->
question gate -> document candidates -> quality/perspective/focus filters -> packet. It only observes:
cause labels are assigned by hand in the report. The DB transaction is READ ONLY; Ollama is used for
query embeddings only. Output holds report text, so it stays under the git-ignored evals/results/.
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
import fitz  # noqa: E402
from sqlalchemy import text  # noqa: E402

import app.document_candidates as candidate_module  # noqa: E402
from app.analysis_retrieval import (  # noqa: E402
    GENERIC_FOCUS_TERMS, NEGATIVE_QUERY, POSITIVE_QUERY, _focus_term_in, collect_analysis_evidence,
    question_focus_terms)
from app.database import SessionLocal, engine, require_postgresql  # noqa: E402
from app.embeddings import get_embedding_provider  # noqa: E402
from app.evidence_facts import matching_text  # noqa: E402
from app.extraction_provenance import validated_stored_facts  # noqa: E402
from app.fused_index import searchable  # noqa: E402
from app.models import Chunk, Document, Page  # noqa: E402
from app.retrieval_metrics import compact, unit_matches  # noqa: E402
from app.search import RRF_K, SearchFilters, _candidate_limit, hybrid_search, tokenize  # noqa: E402

TOP_K = 10  # measure_analysis_packet.DEFAULT_TOP_K
CANDIDATE_K = min(20, max(15, TOP_K))  # collect_analysis_evidence
FACT_KEYS = ("row_label", "metric", "period", "column_name", "unit", "value", "status", "verification")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def _phrases(unit: dict) -> list[str]:
    return unit.get("literal_conditions") or [unit["table"]["row_label"], unit["table"]["value"]]


def _occurrences(source: str, phrase: str) -> list[tuple[int, int]]:
    """Whitespace-insensitive occurrences of phrase as [start, end) in source."""
    kept = [index for index, char in enumerate(source) if not char.isspace()]
    packed, needle, found, cursor = compact(source), compact(phrase), [], 0
    while (at := packed.find(needle, cursor)) >= 0:
        found.append((kept[at], kept[at + len(needle) - 1] + 1))
        cursor = at + 1
    return found


def _closest(source: str, phrase: str) -> dict:
    """Most similar same-length window, only to describe a missing phrase."""
    packed, needle = compact(source), compact(phrase)
    if len(packed) < len(needle):
        return {"ratio": 0.0, "window": packed}
    best = max((SequenceMatcher(None, needle, packed[i:i + len(needle)], autojunk=False).ratio(), -i)
        for i in range(0, len(packed) - len(needle) + 1))
    return {"ratio": round(best[0], 3), "window": packed[-best[1]:-best[1] + len(needle)]}


def _overlaps(rows, start: int, end: int) -> list[dict]:
    return [row for row in rows if row["char_start"] < end and row["char_end"] > start]


def _locate(phrase: str, page, chunks, pdf_text: str) -> dict:
    provenance = page.extraction.provenance if page.extraction is not None else {}
    places = []
    for start, end in _occurrences(page.final_text, phrase)[:8]:
        touching = [chunk for chunk in chunks if chunk.char_start < end and chunk.char_end > start]
        places.append({"char_start": start, "char_end": end,
            "sources": sorted({w["source"] for w in _overlaps(provenance.get("selected_words", []), start, end)}),
            "unsafe": len(_overlaps(provenance.get("unsafe_spans", []), start, end)),
            "index_kinds": sorted({s["kind"] for s in _overlaps(provenance.get("index_segments", []), start, end)}),
            "whole_chunks": [str(c.id) for c in touching if c.char_start <= start and c.char_end >= end],
            "touching_chunks": [str(c.id) for c in touching]})
    words = " ".join(w["text"] for w in provenance.get("ocr_words", []))
    return {"phrase": phrase, "in_pdf_text": bool(_occurrences(pdf_text, phrase)),
        "in_paddle_words": bool(_occurrences(words, phrase)), "in_final_text": bool(places), "places": places,
        "closest_final_text": None if places else _closest(page.final_text, phrase),
        "closest_paddle": None if places else _closest(words, phrase)}


def _tables_with(page, value: str) -> list[dict]:
    provenance = page.extraction.provenance if page.extraction is not None else {}
    found = []
    for kind in ("native_tables", "paddle_tables"):
        for table in provenance.get(kind, []):
            cells = table.get("cells", [])
            for cell in cells:
                if compact(cell.get("text", "")) != compact(value):
                    continue
                found.append({"kind": kind, "cell": [cell["row"], cell["column"]],
                    "row": [c["text"] for c in cells if c["row"] == cell["row"]],
                    "header_rows": [[c["text"] for c in cells if c["row"] == row] for row in range(3)],
                    "column_cells": [c["text"] for c in cells if c["column"] == cell["column"]][:6]})
    return found


def _table_trace(unit: dict, page) -> dict | None:
    if not unit.get("table"):
        return None
    value = compact(unit["table"]["value"])
    provenance = page.extraction.provenance if page.extraction is not None else {}
    brief = lambda fact: {key: fact.get(key) for key in FACT_KEYS}
    pick = lambda rows: [brief(row) for row in rows if compact(row.get("value")) == value]
    return {"page_table_facts": len(page.extraction.table_facts), "stored": pick(page.extraction.table_facts),
        "validated": pick(validated_stored_facts(page)), "primitive_cells": pick(provenance.get("primitive_cells", [])),
        "rejected": [row for key in ("rejected_candidates", "unresolved_cell_observations")
            for row in provenance.get(key, []) if value in compact(json.dumps(row, ensure_ascii=False))][:6],
        "tables": _tables_with(page, unit["table"]["value"])[:4]}


def _ranks(execution, chunk_ids: set[str]) -> dict:
    trace = [row for row in execution.diagnostics["chunks"] if str(row["chunk_id"]) in chunk_ids]
    best = lambda key: min((row[key] for row in trace if row[key] is not None), default=None)
    final = [row["rank"] for row in execution.results if str(row["chunk_id"]) in chunk_ids]
    return {"bm25": best("bm25_rank"), "vector": best("vector_rank"), "rrf": best("rrf_rank"),
        "final": min(final, default=None)}


def _searches(db, document_id, question: str, provider, strict: bool) -> list:
    queries = (question, f"{question} {POSITIVE_QUERY}", f"{question} {NEGATIVE_QUERY}")
    return [hybrid_search(db, query, CANDIDATE_K, SearchFilters(document_id=document_id), provider, diagnostics=True,
        **({"strict_requirements": True} if strict and index == 0 else {})) for index, query in enumerate(queries)]


def _selection(execution) -> list[dict]:
    """Facts the question gate considered, closest to acceptance first, with the failed checks."""
    rows = [{**{key: row.get(key) for key in ("page", "metric", "period", "unit", "value", "reason")},
        "failed": [c["component"] + ":" + c["reason"] for c in row.get("checks", []) if c["required"] and not c["matched"]]}
        for row in (execution.diagnostics.get("selection") or {}).get("candidates", [])]
    return sorted(rows, key=lambda row: len(row["failed"]))[:6]


def _span(span: dict, focus: set[str]) -> dict:
    value = matching_text(span["quote"]).casefold()
    return {**{key: span.get(key) for key in ("page_number", "span_kind", "quality_status", "exclusion_reason",
        "analysis_perspective", "char_start", "char_end")}, "quote": span["quote"][:400], "length": len(span["quote"]),
        "facts": [[f.get("metric"), f.get("direction"), f.get("polarity"), f.get("source_phrase")] for f in span.get("facts") or []],
        "focus_hits": sorted(t for t in focus if _focus_term_in(t.casefold(), value))}


def _unit_trace(unit: dict, page, chunks, pdf_text: str, candidates, packet, searches, focus: set[str]) -> dict:
    phrases = [_locate(phrase, page, chunks, pdf_text) for phrase in _phrases(unit)]
    whole = {c for p in phrases for place in p["places"] for c in place["whole_chunks"]}
    touching = {c for p in phrases for place in p["places"] for c in place["touching_chunks"]}
    full_chunks = {str(c.id) for c in chunks if unit_matches({"page_number": c.page_number, "quote": c.content}, unit)}
    full = [span for span in candidates if unit_matches(span, unit)]
    needles = [compact(p) for p in (unit.get("literal_conditions") or [unit["table"]["value"]])]
    partial = [span for span in candidates if span["page_number"] == unit["page_number"] and span not in full
        and any(needle in compact(span["quote"]) for needle in needles)]
    # A sentence can cover part of a literal phrase; list candidates overlapping the gold position too.
    places = [(p["char_start"], p["char_end"]) for row in phrases for p in row["places"]] if not unit.get("table") else []
    overlapping = [span for span in candidates if span["page_number"] == unit["page_number"] and span not in full
        and span not in partial and any(span["char_start"] < end and span["char_end"] > start for start, end in places)]
    return {"unit": unit["unit"], "gold": {k: unit[k] for k in ("page_number", "literal_conditions", "table") if k in unit},
        "in_packet": any(unit_matches(span, unit) for span in packet), "phrases": phrases,
        "chunks_with_full_unit": sorted(full_chunks), "searchable_full": sum(
            searchable(c, page) for c in chunks if str(c.id) in full_chunks),
        "chunk_previews": {str(c.id): {"content": c.content[:300], "len": len(c.content), "searchable": searchable(c, page)}
            for c in chunks if str(c.id) in (full_chunks or whole or touching)},
        "ranks": [{"full_unit": _ranks(s, full_chunks), "any_phrase": _ranks(s, whole), "touching": _ranks(s, touching)}
            for s in searches],
        "table": _table_trace(unit, page), "full_spans": [_span(s, focus) for s in full][:10],
        "partial_spans": [_span(s, focus) for s in partial][:10],
        "overlapping_spans": [_span(s, focus) for s in overlapping][:10]}


def _case_trace(db, case: dict, units: list[dict], provider, pdf_dir: Path, captured: dict) -> dict:
    document = db.query(Document).filter(Document.file_hash == case["pdf_sha256"]).one()
    captured.clear()
    diagnostics: dict[str, Any] = {}
    packet = collect_analysis_evidence(db, document.id, case["question"], TOP_K, provider, diagnostics)
    candidates = captured.get("rows") or candidate_module.document_candidates(db, document.id)
    resolution = diagnostics.get("requirement_resolution") or {}
    searches = _searches(db, document.id, case["question"], provider, bool(resolution.get("requirements")))
    if not all(search.vector_search_used for search in searches):
        raise SystemExit(f"{case['id']}: vector 검색을 쓰지 못했습니다: {searches[0].vector_search_unavailable_reason}")
    focus = question_focus_terms(case["question"]) - set(tokenize(document.company_name)) - GENERIC_FOCUS_TERMS
    pdf_path = pdf_dir / case["filename"]
    if _sha256(pdf_path) != case["pdf_sha256"]:
        raise SystemExit(f"{case['id']}: PDF SHA-256 불일치")
    rows = []
    with fitz.open(pdf_path) as pdf:
        for unit in units:
            page = db.query(Page).filter(Page.document_id == document.id, Page.page_number == unit["page_number"]).one()
            chunks = db.query(Chunk).filter(Chunk.document_id == document.id, Chunk.page_id == page.id).all()
            rows.append(_unit_trace(unit, page, chunks, pdf[unit["page_number"] - 1].get_text(), candidates, packet,
                searches, focus))
    return {"case": case["id"], "question": case["question"], "query_type": case["query_type"],
        "answerable": case.get("answerable", True), "early_exit": diagnostics.get("early_exit"),
        "resolution": resolution, "filter_counts": diagnostics.get("filter_counts"), "focus_terms": sorted(focus),
        "missing_years": diagnostics.get("missing_requested_years"), "selection": _selection(searches[0]),
        "document_chunks": db.query(Chunk).filter(Chunk.document_id == document.id).count(),
        "vector_used": [s.vector_search_used for s in searches], "candidate_count": len(candidates),
        "packet": [{k: s[k] for k in ("page_number", "analysis_perspective", "quote")} for s in packet],
        "top_results": [[{k: r[k] for k in ("rank", "page_number", "bm25_rank", "vector_rank")} |
            {"quote": re.sub(r"\s+", " ", r["quote"])[:160]} for r in s.results[:5]] for s in searches[:1]],
        "units": rows}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("test-v2", "test-v3"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--case", action="append", help="이 케이스만 추적 (여러 번 지정 가능)")
    args = parser.parse_args()
    if args.output.exists():
        raise SystemExit(f"{args.output} 가 이미 있습니다. 기존 결과를 덮어쓰지 않습니다.")
    require_postgresql(engine)
    cases_path, gold_path = (ROOT / "evals" / f"{args.split}-{kind}.json" for kind in ("cases", "gold"))
    cases = json.loads(cases_path.read_text(encoding="utf-8"))
    if args.case:
        cases = [case for case in cases if case["id"] in args.case]
    units = json.loads(gold_path.read_text(encoding="utf-8"))["units"]
    provider = get_embedding_provider()
    if not provider.available:  # BM25-only ranks would not reproduce the measured settings
        raise SystemExit(provider.unavailable_reason)
    original, captured = candidate_module.document_candidates, {}

    def capture(db, document_id):  # observe the candidate list the packet builder uses
        captured["rows"] = original(db, document_id)
        return captured["rows"]

    candidate_module.document_candidates = capture
    run = {"split": args.split, "started_at": datetime.now(timezone.utc).isoformat(), "commit": _git("rev-parse", "HEAD"),
        "worktree_status": _git("status", "--porcelain"), "cases_sha256": _sha256(cases_path), "gold_sha256": _sha256(gold_path),
        "embedding": f"{provider.provider_name}/{provider.model}/{provider.dimensions}", "top_k": TOP_K,
        "candidate_k": CANDIDATE_K, "channel_limit": _candidate_limit(CANDIDATE_K), "rrf_k": RRF_K, "bm25_weight": 1.0,
        "tokenizer": "regex", "rerank": True, "vector_scan": "exact", "queries": 3, "generation_called": False}
    rows = []
    with SessionLocal() as db:
        db.execute(text("SET TRANSACTION READ ONLY"))
        # collect_analysis_evidence sets these too, but not when the question gate exits first.
        db.execute(text("SET LOCAL enable_indexscan = off"))
        db.execute(text("SET LOCAL enable_bitmapscan = off"))
        for case in cases:
            row = _case_trace(db, case, [u for u in units if u["case"] == case["id"]], provider, ROOT / args.split, captured)
            rows.append(row)
            print(case["id"], [u["in_packet"] for u in row["units"]], row["early_exit"], len(row["packet"]), flush=True)
        db.rollback()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({"run": run, "cases": rows}, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
