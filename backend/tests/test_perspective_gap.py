"""Perspective-aware summary and notice (plan follow-up: 질문 관점에 맞춘 요약·안내)."""
from datetime import date, datetime, timezone
from uuid import uuid4

import pytest

from app.analysis_service import (DISCLAIMER, INSUFFICIENT_NOTE, PERSPECTIVE_GAP_PHRASE, _generated_result,
    _requested_perspective)
from app.schemas import AnalysisCitation, AnalysisItem, AnalysisRequest, DocumentType, GeneratedAnalysis

NOW = datetime(2026, 11, 30, tzinfo=timezone.utc)


class _Provider:
    provider_name = "ollama"; model = "gemma3:4b"


def _item(title: str) -> AnalysisItem:
    return AnalysisItem(title=title, reason=f"보고서는 {title} 내용을 제시합니다.", evidence_chunk_ids=[uuid4()],
        interpretation_label="증권사 리포트 해석")


def _citation() -> AnalysisCitation:
    return AnalysisCitation(chunk_id=uuid4(), filename="005930.pdf", company_name="삼성전자",
        published_at=date(2026, 8, 23), issuer="테스트 발행기관", document_type=DocumentType.broker_report,
        page_number=1, quote="원문")


def _result(question: str, positives: list, negatives: list):
    generated = GeneratedAnalysis(summary="모델 요약", positives=[], negatives=[])
    request = AnalysisRequest(document_id=uuid4(), question=question)
    return _generated_result(generated, positives, negatives, [_citation()], request, _Provider(), NOW, {})


@pytest.mark.parametrize("question,expected", [
    ("메모리 반도체 공급 병목이 실적에 주는 긍정 요인을 설명해줘.", "positive"),
    ("이 보고서의 호재를 알려줘.", "positive"),
    ("파운드리 사업의 투자 부담과 적자 위험을 설명해줘.", "negative"),
    ("이 보고서의 악재는 무엇이야?", "negative"),
    ("부정적인 요인을 정리해줘.", "negative"),
    ("수출 리스크를 설명해줘.", "negative"),
])
def test_requested_perspective_from_generic_question_terms(question, expected) -> None:
    assert _requested_perspective(question) == expected


@pytest.mark.parametrize("question", [
    "이 보고서를 읽고 주식 초보자 관점에서 호재와 악재를 각각 최대 3개까지 요약해줘.",
    "위험이 줄어든 긍정 요인을 설명해줘.",
    "삼성전자의 2분기 잠정 실적이 시장 기대를 밑돈 근거와 이유를 설명해줘.",
    "HBM 전망",
])
def test_requested_perspective_is_none_when_absent_or_ambiguous(question) -> None:
    assert _requested_perspective(question) is None


def test_negative_question_with_only_positive_items_discloses_gap_first() -> None:
    result = _result("2분기 영업이익이 예상을 밑도는 이유와 연간 실적 부담을 설명해줘.", [_item("HBM 수요 증가")], [])

    assert result.summary.startswith(PERSPECTIVE_GAP_PHRASE)
    assert "참고로 보고서는 HBM 수요 증가를 긍정 요인으로 언급합니다." in result.summary
    assert result.insufficient_evidence_note == f"{PERSPECTIVE_GAP_PHRASE} 아래 호재 항목은 참고용입니다."
    assert result.analysis_status == "completed" and len(result.positives) == 1 and result.negatives == []


def test_positive_question_with_only_negative_items_discloses_gap_first() -> None:
    result = _result("제조 경쟁력은 어떤 긍정 요인으로 설명돼?", [], [_item("Foundry 적자")])

    assert result.summary.startswith(PERSPECTIVE_GAP_PHRASE)
    assert result.insufficient_evidence_note == f"{PERSPECTIVE_GAP_PHRASE} 아래 악재 항목은 참고용입니다."
    assert result.disclaimer == DISCLAIMER


@pytest.mark.parametrize("question,positives,negatives", [
    ("파운드리 적자 위험을 설명해줘.", [], ["Foundry 적자"]),
    ("파운드리 적자 위험을 설명해줘.", ["HBM 수요 증가"], ["Foundry 적자"]),
    ("HBM 전망", ["HBM 수요 증가"], []),
    ("이 보고서를 읽고 주식 초보자 관점에서 호재와 악재를 각각 최대 3개까지 요약해줘.", ["HBM 수요 증가"], []),
])
def test_no_gap_phrase_when_requested_perspective_has_items_or_is_unknown(question, positives, negatives) -> None:
    result = _result(question, [_item(t) for t in positives], [_item(t) for t in negatives])

    assert PERSPECTIVE_GAP_PHRASE not in result.summary
    assert result.insufficient_evidence_note == INSUFFICIENT_NOTE
