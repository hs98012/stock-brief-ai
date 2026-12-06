"""Perspective of negatively evaluated growth, relieved burdens and glued sentences."""
from uuid import uuid4

import pytest

from app.analysis_retrieval import evidence_spans
from app.evidence_facts import economic_facts, fact_title


def _fact(quote: str, metric: str) -> dict:
    return next(fact for fact in economic_facts(quote) if fact['metric'] == metric)


def _valid_spans(quote: str, start: int = 0) -> list[dict]:
    row = {'chunk_id': uuid4(), 'quote': quote, 'page_number': 1, 'chunk_char_start': start}
    return [span for span in evidence_spans(row, '') if span['quality_status'] == 'valid']


@pytest.mark.parametrize('quote,metric', [
    ('원달러 환율 하락이 매출액 성장에 부담으로 작용했으나 수익성은 견조했다.', '매출액'),
    ('자회사 연결 영향 등으로 수익성 개선은 아쉬운 상황.', '수익성'),
    ('수익성 개선이 제한적이다.', '수익성'),
    ('수익성 개선 폭은 제한적일 전망이다.', '수익성'),
    ('매출 성장이 둔화됐다.', '매출'),
    ('매출 성장세가 둔화됐다.', '매출'),
    ('영업이익 증가에도 아쉬운 실적이다.', '영업이익'),
])
def test_negatively_evaluated_growth_is_ambiguous(quote, metric):
    assert _fact(quote, metric)['polarity'] == 'ambiguous'
    assert [span['analysis_perspective'] for span in _valid_spans(quote)] == ['ambiguous']


def test_only_the_evaluated_fact_changes_in_a_mixed_sentence():
    quote = '매출 성장성이 두드러지는 가운데, 자회사 연결 영향 등으로 수익성 개선은 아쉬운 상황.'

    assert _fact(quote, '매출')['polarity'] == 'positive'
    assert _fact(quote, '수익성')['polarity'] == 'ambiguous'


@pytest.mark.parametrize('quote,metric', [
    ('비용 부담이 완화되었다.', '비용'),
    ('원가 부담 완화가 기대된다.', '원가'),
    ('수요 둔화 우려 해소가 기대된다.', '수요'),
    ('수요 둔화 우려가 완화됐다.', '수요'),
    ('수요 둔화가 완화됐다.', '수요'),
])
def test_relieved_burden_is_positive(quote, metric):
    fact = _fact(quote, metric)

    assert fact['polarity'] == 'positive'
    assert [span['analysis_perspective'] for span in _valid_spans(quote)] == ['positive']


def test_relieved_burden_title_names_the_relief():
    # A positive card must never be titled with the bare burden ("비용 부담").
    assert fact_title(_fact('비용 부담이 완화되었다.', '비용')) == '비용 부담 완화'
    assert fact_title(_fact('수요 둔화 우려 해소가 기대된다.', '수요')) == '수요 둔화 우려 해소 전망'


def test_relieved_burden_keeps_forecast_certainty():
    assert _fact('원가 부담 완화가 기대된다.', '원가')['certainty'] == 'forecast'


def test_relieved_growth_burden_stays_positive():
    assert _fact('매출 성장 부담이 해소되었다.', '매출')['polarity'] == 'positive'


@pytest.mark.parametrize('quote', [
    '비용 부담이 완화되지 않았다.',
    '수요 둔화 우려 해소가 어렵다.',
    '원가 부담 완화 여부가 불확실하다.',
    '원가 부담 완화가 지연될 전망이다.',
    '비용 부담이 커졌다.',
    '비용 부담이 커졌으나 규제 우려는 해소됐다.',
    '비용 부담, 규제 완화가 함께 언급된다.',
    '영업이익 하회 우려가 해소됐다.',  # no benchmark named
])
def test_unrelieved_burden_is_never_positive(quote):
    assert not any(fact['polarity'] == 'positive' for fact in economic_facts(quote))
    assert all(span['analysis_perspective'] != 'positive' for span in _valid_spans(quote))


@pytest.mark.parametrize('quote', ['영업이익은 2억원을 기록했다.', '수주잔고는 7,849억원이다.'])
def test_sentence_without_direction_stays_neutral(quote):
    assert [span['analysis_perspective'] for span in _valid_spans(quote)] == ['neutral']


def test_burden_in_another_clause_does_not_change_growth():
    quote = '매출이 증가했고 비용 부담도 커졌다.'

    assert _fact(quote, '매출')['polarity'] == 'positive'
    assert _fact(quote, '비용')['polarity'] == 'negative'
    assert [span['analysis_perspective'] for span in _valid_spans(quote)] == ['ambiguous']


@pytest.mark.parametrize('quote,expected', [
    ('컨센서스에 부합했다.원가 부담이 커졌다.수요가 증가했다.',
     ['컨센서스에 부합했다.', '원가 부담이 커졌다.', '수요가 증가했다.']),
    ('영업이익을 전망한다.1)중국법인은 수익성이 회복된다.',
     ['영업이익을 전망한다.', '1)중국법인은 수익성이 회복된다.']),
    ('투입량이 증가한다는 의미.동사가 공급하는 소재는 영향이 크다.',
     ['투입량이 증가한다는 의미.', '동사가 공급하는 소재는 영향이 크다.']),
])
def test_glued_sentences_are_split(quote, expected):
    assert [span['quote'] for span in _valid_spans(quote)] == expected


def test_glued_sentence_does_not_borrow_perspective():
    spans = _valid_spans('원가 구조를 설명했다.다중적층 비중이 복합적으로 작용했다.수익성이 회복됐다.')

    assert [span['analysis_perspective'] for span in spans] == ['neutral', 'neutral', 'positive']


def test_glued_sentence_offsets_match_the_source():
    quote = '매출이 증가했다.원가 부담이 커졌다.'

    for span in _valid_spans(quote, start=50):
        assert quote[span['char_start'] - 50:span['char_end'] - 50] == span['quote']


@pytest.mark.parametrize('quote', [
    '영업이익률은 12.5%로 상승했다.',
    '발간일은 2026.11.30이며 매출이 증가했다.',
    '1.매출이 증가했고 2.비용이 감소했다.',
    '미국 U.S.시장 매출이 증가했다.',
    '표.1 기준 매출이 증가했다.',
])
def test_decimals_dates_numbering_and_abbreviations_are_not_split(quote):
    assert [span['quote'] for span in _valid_spans(quote)] == [quote]
