"""Rule-based question intent shared by retrieval and the analysis service."""
import re

from .evidence_bundle import CAUSE

# Generic perspective words only (no document- or case-specific terms). A question with
# words from both sides, or from neither, has no requested perspective.
POSITIVE_QUESTION_TERMS = ("긍정", "호재")
NEGATIVE_QUESTION_TERMS = ("부정", "악재", "위험", "부담", "리스크")

# Questions that ask what the report states (a value, a reason, a plan) rather than a
# 호재/악재 judgement. Outlook (전망) and targets (목표) are deliberately not included.
VALUE_QUESTION = re.compile(r"얼마|몇|수치|금액|단위")
REASON_QUESTION = re.compile(r"요인|변수")
PLAN_QUESTION = re.compile(r"계획|어떻게\s*쓰|쓰겠|활용|용도")


def neutral_question_kind(question: str) -> str | None:
    """'value', 'reason' or 'plan' for a question without perspective words, else None."""
    if any(term in question for term in POSITIVE_QUESTION_TERMS + NEGATIVE_QUESTION_TERMS):
        return None
    if VALUE_QUESTION.search(question):
        return "value"
    if CAUSE.search(question) or REASON_QUESTION.search(question):
        return "reason"
    if PLAN_QUESTION.search(question):
        return "plan"
    return None
