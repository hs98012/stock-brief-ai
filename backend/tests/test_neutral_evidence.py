"""Neutral source evidence for value/reason/plan questions (plan: 값·이유 질문의 중립 원문 근거 응답)."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.analysis_retrieval import NEUTRAL_EVIDENCE_LIMIT, collect_analysis_evidence
from app.analysis_service import (NEUTRAL_ONLY_SUMMARY, _candidate_packet, _generated_result, _neutral_items,
    neutral_statement)
from app.question_intent import neutral_question_kind
from app.schemas import AnalysisRequest, AnalysisResult, GeneratedAnalysis, NeutralEvidenceItem
from app.search import SearchExecution
from tests.test_analysis import FakeGenerationProvider, ready_document, set_providers

REASON_QUESTION = "펄어비스가 내년에 실적 단절 구간에 놓일 수 있다고 본 이유를 설명해줘."
PLAN_QUESTION = "현대엘리베이터가 투자 회수금을 어떻게 쓰겠다고 했는지 설명해줘."
VALUE_QUESTION = "현대엘리베이터의 국내 승강기 시장 점유율은 몇 %야?"
POSITIVE_QUESTION = "메모리 반도체 공급 병목이 실적에 주는 긍정 요인을 설명해줘."
NEUTRAL_REASON = "신작 출시 공백기로 내년 실적 단절 구간이 생길 수 있다."


@pytest.mark.parametrize("question,expected", [
    (REASON_QUESTION, "reason"),
    ("현대엘리베이터 제조 부문의 내수 판매가격이 하락한 배경을 설명해줘.", "reason"),
    ("펄어비스 도깨비 추정치와 관련해 보고서가 고려해야 한다고 본 변수를 설명해줘.", "reason"),
    (PLAN_QUESTION, "plan"),
    ("회사가 밝힌 배당 재원 사용 계획을 알려줘.", "plan"),
    (VALUE_QUESTION, "value"),
    ("씨젠의 2026년 9월 말 연결 기준 순현금은 얼마야?", "value"),
])
def test_value_reason_plan_questions_are_classified_by_rule(question, expected) -> None:
    assert neutral_question_kind(question) == expected


@pytest.mark.parametrize("question", [
    POSITIVE_QUESTION,
    "파운드리 사업의 투자 부담과 적자 위험을 설명해줘.",
    "2분기 영업이익이 기존 예상을 밑도는 이유와 연간 실적 부담을 설명해줘.",
    "이 보고서를 읽고 주식 초보자 관점에서 호재와 악재를 각각 최대 3개까지 요약해줘.",
    "이 보고서에서 삼성전자의 2030년 탄소배출 감축 목표와 달성률을 설명해줘.",
    "이 보고서에서 삼성전자의 임직원 여성 비율과 다양성 목표를 설명해줘.",
    "HBM 전망",
])
def test_perspective_summary_and_topic_questions_are_not_neutral_questions(question) -> None:
    assert neutral_question_kind(question) is None


def _row(quote: str, *, page: int = 1, company: str = "펄어비스") -> dict:
    return {"rank": 1, "rrf_score": 0.03, "bm25_rank": 1, "vector_rank": 1, "chunk_id": uuid4(),
        "document_id": uuid4(), "document_name": "report.pdf", "company_name": company, "ticker": "263750",
        "publisher": "기관", "published_at": None, "document_type": "broker_report", "page_number": page,
        "section_title": None, "quote": quote}


def _collect(monkeypatch, rows: list[dict], question: str, top_k: int = 10) -> list[dict]:
    monkeypatch.setattr("app.analysis_retrieval.hybrid_search",
        lambda *args, **kwargs: SearchExecution(rows, True, None))
    return collect_analysis_evidence(object(), uuid4(), question, top_k, object())


def test_reason_question_admits_focused_neutral_sentence_marked_as_neutral_evidence(monkeypatch) -> None:
    result = _collect(monkeypatch, [_row(NEUTRAL_REASON)], REASON_QUESTION)

    assert [row["quote"] for row in result] == [NEUTRAL_REASON]
    assert result[0]["analysis_perspective"] == "neutral" and result[0]["neutral_evidence"] is True


def test_perspective_question_still_excludes_neutral_sentence(monkeypatch) -> None:
    result = _collect(monkeypatch, [_row("메모리 반도체 공급 병목은 2027년까지 이어질 수 있다.")], POSITIVE_QUESTION)

    assert result == []


def test_neutral_sentence_without_question_focus_term_is_excluded(monkeypatch) -> None:
    assert _collect(monkeypatch, [_row("회사는 본사를 판교로 옮겼다.")], REASON_QUESTION) == []


def test_value_question_requires_every_focus_term_in_the_neutral_sentence(monkeypatch) -> None:
    partial = "국내 승강기 설치 대수는 연간 4만대 수준이다."
    complete = "국내 승강기 시장 점유율은 44% 수준이다."

    company = "현대엘리베이터"
    assert _collect(monkeypatch, [_row(partial, company=company)], VALUE_QUESTION) == []
    assert [row["quote"] for row in _collect(monkeypatch, [_row(complete, company=company)], VALUE_QUESTION)] == [complete]


def test_neutral_evidence_is_limited_and_appended_after_polarity_rows(monkeypatch) -> None:
    neutral = [_row(f"내년 실적 단절 구간 요인 {index}번은 신작 공백기다.", page=index + 2) for index in range(5)]
    positive = _row("실적 단절 이후 내년 실적은 신작 출시로 매출이 증가할 전망이다.")
    result = _collect(monkeypatch, [positive, *neutral], REASON_QUESTION)

    flags = [bool(row.get("neutral_evidence")) for row in result]
    assert flags[0] is False and flags == sorted(flags)  # polarity rows first, neutral evidence last
    assert sum(flags) == NEUTRAL_EVIDENCE_LIMIT


def test_neutral_evidence_does_not_take_polarity_slots(monkeypatch) -> None:
    positives = [_row(f"실적 단절 이후 내년 실적은 신작 {index}번 출시로 매출이 증가할 전망이다.", page=index + 1) for index in range(3)]
    result = _collect(monkeypatch, [*positives, _row(NEUTRAL_REASON, page=9)], REASON_QUESTION, top_k=3)

    assert len([row for row in result if not row.get("neutral_evidence")]) == 3
    assert [row["quote"] for row in result if row.get("neutral_evidence")] == [NEUTRAL_REASON]


def test_neutral_rows_are_not_sent_to_generation() -> None:
    rows = [{"chunk_id": uuid4(), "page_number": 1, "section_title": None, "quote": NEUTRAL_REASON,
             "analysis_perspective": "neutral", "neutral_evidence": True},
            {"chunk_id": uuid4(), "page_number": 2, "section_title": None, "quote": "표 원문",
             "analysis_perspective": "neutral"}]

    packet = _candidate_packet(rows)

    assert [row["text"] for row in packet["neutral_candidates"]] == ["표 원문"]


def test_neutral_statement_quotes_source_verbatim_with_attribution() -> None:
    assert neutral_statement("공백기가\n 발생할 수 있다.") == "보고서는 “공백기가 발생할 수 있다.”라고 적었습니다."


def test_neutral_item_requires_exactly_one_evidence_id() -> None:
    with pytest.raises(ValidationError):
        NeutralEvidenceItem(statement="보고서는 “원문”라고 적었습니다.", evidence_chunk_ids=[])
    with pytest.raises(ValidationError):
        NeutralEvidenceItem(statement="보고서는 “원문”라고 적었습니다.", evidence_chunk_ids=[uuid4(), uuid4()])


def test_existing_response_shape_defaults_to_no_neutral_items() -> None:
    result = AnalysisResult(analysis_status="insufficient_evidence", generation_model=None,
        generated_at=datetime(2026, 12, 6, tzinfo=timezone.utc), summary="확인할 수 없습니다",
        positives=[], negatives=[], citations=[], insufficient_evidence_note=None, disclaimer="면책")

    assert result.neutral_items == []


def _service_row(chunk, document, quote: str) -> dict:
    return {"chunk_id": chunk.id, "source_chunk_id": chunk.id, "source_chunk_ids": [chunk.id],
        "document_name": document.filename, "company_name": document.company_name,
        "published_at": document.published_at, "publisher": document.issuer,
        "document_type": document.document_type, "page_number": 1, "section_title": None,
        "quote": quote, "char_start": 0, "char_end": len(quote),
        "analysis_perspective": "neutral", "neutral_evidence": True}


def test_neutral_item_without_valid_citation_is_dropped(db) -> None:
    document, chunk = ready_document(db, NEUTRAL_REASON)
    valid = _service_row(chunk, document, NEUTRAL_REASON)
    broken = {**valid, "chunk_id": uuid4(), "source_chunk_ids": [uuid4()], "quote": "원문에 없는 문장이다."}

    items, citations = _neutral_items(db, document, [broken, valid])

    assert [item.evidence_chunk_ids for item in items] == [[chunk.id]]
    assert [citation.chunk_id for citation in citations] == [chunk.id]


@pytest.mark.parametrize("quote", ["목표주가를 기존 5.3만원에서 3.3만원으로 하향한다.", "매수 추천을 유지한다."])
def test_investment_wording_is_never_surfaced_as_neutral_item(db, quote) -> None:
    document, chunk = ready_document(db, quote)

    items, citations = _neutral_items(db, document, [_service_row(chunk, document, quote)])

    assert items == [] and citations == []


def test_neutral_only_result_is_completed_without_judgement_summary() -> None:
    item = NeutralEvidenceItem(statement=neutral_statement(NEUTRAL_REASON), evidence_chunk_ids=[uuid4()])
    request = AnalysisRequest(document_id=uuid4(), question=REASON_QUESTION)

    result = _generated_result(None, [], [], [], request, FakeGenerationProvider(None),
        datetime(2026, 12, 6, tzinfo=timezone.utc), {}, neutral_items=[item])

    assert result.analysis_status == "completed" and result.summary == NEUTRAL_ONLY_SUMMARY
    assert "호재" not in result.summary and "악재" not in result.summary


def test_reason_question_with_only_neutral_evidence_skips_generation(client, db) -> None:
    document, _ = ready_document(db, NEUTRAL_REASON)
    provider = FakeGenerationProvider(GeneratedAnalysis(summary="호출되면 안 됨", positives=[], negatives=[]))
    set_providers(provider)

    payload = client.post("/api/v1/analyses", json={"document_id": str(document.id), "question": REASON_QUESTION}).json()

    assert provider.calls == 0
    assert payload["analysis_status"] == "completed" and payload["positives"] == [] and payload["negatives"] == []
    assert [item["statement"] for item in payload["neutral_items"]] == [neutral_statement(NEUTRAL_REASON)]
    cited = {citation["chunk_id"] for citation in payload["citations"]}
    assert all(chunk_id in cited for item in payload["neutral_items"] for chunk_id in item["evidence_chunk_ids"])


def test_positive_question_never_returns_neutral_items(client, db) -> None:
    document, _ = ready_document(db, "메모리 반도체 공급 병목은 2027년까지 이어질 수 있다.")
    set_providers(FakeGenerationProvider(GeneratedAnalysis(summary="요약", positives=[], negatives=[])))

    payload = client.post("/api/v1/analyses", json={"document_id": str(document.id), "question": POSITIVE_QUESTION}).json()

    assert payload["neutral_items"] == [] and payload["analysis_status"] == "insufficient_evidence"
