#!/usr/bin/env python3
"""Neutral evidence target check (plan: 값·이유 질문의 중립 원문 근거 응답, conditions 2-3).

Calls the running analysis API (LOCAL_ONLY default) once for each pre-registered target case of
test-v2/test-v3 (both dev since 2026-11-30/12-01) and for the five test-v3 insufficient cases.
With --split test-v4 (sealed; needs --confirm-final) it calls every test-v4 case instead.
Records, per case, every response item and citation, and whether each gold unit is matched by a
citation of a neutral evidence item (page + literal/table condition, app.retrieval_metrics).
Never edits gold. Refuses to reuse an output folder.
"""
import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))
from app.retrieval_metrics import unit_matches  # noqa: E402
from evaluate import request_json  # noqa: E402

TARGETS = {"test-v2": ("isu-margin", "isu-bottleneck"),
    "test-v3": ("pa-doggebi", "pa-gap", "he-asp-cause", "he-special-div", "hmm-freight")}
INSUFFICIENT_SPLIT = "test-v3"


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load(split: str) -> tuple[list[dict], list[dict], dict]:
    cases_path, gold_path = ROOT / "evals" / f"{split}-cases.json", ROOT / "evals" / f"{split}-gold.json"
    cases = json.loads(cases_path.read_text(encoding="utf-8"))
    gold = json.loads(gold_path.read_text(encoding="utf-8"))["units"]
    return cases, gold, {"cases_sha256": _sha256(cases_path), "gold_sha256": _sha256(gold_path)}


def selected_cases(split: str, cases: list[dict]) -> list[dict]:
    if split == "test-v4":
        return list(cases)
    targets = set(TARGETS.get(split, ()))
    return [case for case in cases if case["id"] in targets
            or (split == INSUFFICIENT_SPLIT and case.get("answerable") is False)]


def response_items(response: dict | None) -> dict[str, list]:
    response = response or {}
    return {kind: response.get(kind) or [] for kind in ("positives", "negatives", "neutral_items")}


def neutral_citations(response: dict | None) -> list[dict]:
    response = response or {}
    ids = {str(chunk_id) for item in response.get("neutral_items") or [] for chunk_id in item["evidence_chunk_ids"]}
    return [citation for citation in response.get("citations") or [] if str(citation["chunk_id"]) in ids]


def unit_in_neutral(unit: dict, response: dict | None) -> bool:
    return any(unit_matches({"page_number": citation["page_number"], "quote": citation["quote"]}, unit)
               for citation in neutral_citations(response))


def case_row(split: str, case: dict, units: list[dict], response: dict | None, error: str | None) -> dict:
    items = response_items(response)
    return {"split": split, "case": case["id"], "answerable": case.get("answerable", True),
        "question": case["question"], "error": error,
        "analysis_status": (response or {}).get("analysis_status"),
        "item_counts": {kind: len(rows) for kind, rows in items.items()},
        "units": [{"unit": unit["unit"], "page_number": unit["page_number"],
                   "in_neutral_citation": unit_in_neutral(unit, response)} for unit in units],
        "response": response}


def _document_id(documents: list[dict], case: dict) -> str:
    matches = [doc["id"] for doc in documents if doc["filename"] == case["filename"]]
    if len(matches) != 1:
        raise SystemExit(f"{case['id']}: 업로드 문서가 {len(matches)}개입니다. 중단합니다.")
    return matches[0]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-base-url", default="http://localhost:8001")
    parser.add_argument("--timeout", type=float, default=630)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--split", choices=("targets", "test-v4"), default="targets")
    parser.add_argument("--confirm-final", action="store_true", help="test-v4 봉인셋 확인 실행에 필요")
    args = parser.parse_args()
    if args.split == "test-v4" and not args.confirm_final:
        raise SystemExit("test-v4는 봉인셋입니다. --confirm-final 없이 실행하지 않습니다.")
    splits = ("test-v4",) if args.split == "test-v4" else ("test-v2", "test-v3")
    if args.output_dir.exists():
        raise SystemExit(f"{args.output_dir} 가 이미 있습니다. 기존 결과를 덮어쓰지 않습니다.")
    api = args.api_base_url.rstrip("/")
    documents = request_json("GET", f"{api}/api/v1/documents", None, args.timeout)["items"]
    run = {"started_at": datetime.now(timezone.utc).isoformat(), "commit": _git("rev-parse", "HEAD"),
        "worktree_dirty": bool(_git("status", "--porcelain")), "api_base_url": api, "inputs": {}}
    rows = []
    for split in splits:
        cases, gold, hashes = _load(split)
        run["inputs"][split] = hashes
        for case in selected_cases(split, cases):
            payload = {"document_id": _document_id(documents, case), "question": case["question"]}
            response, error = None, None
            try:
                response = request_json("POST", f"{api}/api/v1/analyses", payload, args.timeout)
            except Exception as exc:  # recorded per case
                error = str(exc)
            row = case_row(split, case, [u for u in gold if u["case"] == case["id"]], response, error)
            rows.append(row)
            print(f"{split}/{case['id']} status={row['analysis_status']} items={row['item_counts']} "
                f"units={[u['in_neutral_citation'] for u in row['units']]} {error or ''}", flush=True)
    run["finished_at"] = datetime.now(timezone.utc).isoformat()
    args.output_dir.mkdir(parents=True)
    (args.output_dir / "report.json").write_text(
        json.dumps({"run": run, "cases": rows}, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"결과 저장: {args.output_dir}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
