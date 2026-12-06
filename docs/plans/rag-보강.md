# RAG 면접 대비 보강 플랜

- 작성일: 2026-11-24
- 기준 커밋: `28061c6` (작업 트리에 미커밋 변경 다수 있음)
- 제약: 백엔드는 Python(FastAPI)을 유지한다. 실행하지 않은 테스트나 측정하지 않은 수치는 기록하지 않는다.
- 진행 규칙: 체크 안 된 첫 단계부터 진행한다. 단계를 끝내면 체크하고, 결정 사항과 측정 결과는 그 단계 아래 `기록:`에 적는다. `(마감 이후로 보류)` 표시가 있는 단계는 건너뛴다. 문서 순서대로 진행하며 번호 순서가 아니다.
- 목표(2026-11-25 추가): 12/6 지원 마감 전 검색 평가 신뢰도 향상과 면접 설명 정리.
- 봉인 세트 실행 규칙(2026-11-30 사용자): test-v2 등 봉인 세트는 dev 결과를 사용자에게 보고하고 사용자가 확인한 뒤에만 실행한다. 사전 등록한 완료 조건에 봉인 세트 확인이 들어 있어도 이 확인을 먼저 받는다.

---

## 0. 현재 구조 (코드 기준, 2026-11-24 확인)

전체 흐름: `POST /api/v1/documents` → 추출·청킹·저장 → `POST /api/v1/documents/{id}/embeddings` → `POST /api/v1/search` 또는 `POST /api/v1/analyses`

| 단계 | 위치 | 현재 동작 |
|---|---|---|
| 1. 문서 수집 | `backend/app/service.py:46` `ingest_document` | 확장자 `.pdf`, 크기 50MB 이하(`MAX_UPLOAD_BYTES`), `%PDF-` 서명을 검사한다. SHA-256으로 중복을 막고 원본을 `data/raw/{uuid}.pdf`에 저장한다. |
| 1-1. 텍스트 추출 | `backend/app/pdf_pipeline.py` `extract_pdf`, `fused_extraction.extract_page` | PyMuPDF native 텍스트에 Tesseract OCR(`kor+eng`, 300/200dpi, psm 6/3, 저신뢰 토큰은 psm 7로 재확인)을 결합한다. fact-fusion 결과는 `PageExtraction.provenance` / `table_facts`에 저장한다. |
| 2. 청킹 | `backend/app/chunking.py:11` `split_page`, `:41` `structured_spans` | 페이지 단위로 최대 1200자. 경계 우선순위는 `\n\n` > `\n` > `. ` > `다. ` > `요. ` > 공백이다. overlap은 없다. 원문을 바꾸지 않고 `char_start/char_end` 오프셋을 보존한다. fact-fusion 페이지는 승인된 `index_segments` 범위만 청크로 만든다. `section_title`은 항상 `None`이다. |
| 3. 임베딩 | `backend/app/embedding_service.py:20` `embed_document`, `embeddings.py` | 별도 API로 실행한다. Ollama `bge-m3`(1024차원)를 쓰며 배치는 100개다. 임베딩 입력은 `fused_index.retrieval_text`(청크 본문 + 표 fact 설명)여서 인용문과 검색 표현이 다르다. 청크마다 provider/model/dim을 기록하고, 이미 같은 설정으로 임베딩된 청크는 건너뛴다. |
| 4. 저장 | `backend/app/models.py`, `backend/alembic/versions/` (0001~0006) | PostgreSQL 16 + pgvector. 테이블은 `documents`, `pages`, `chunks`(vector 1024), `page_extractions`, `analysis_runs`이다. 테스트(SQLite)에서는 JSON으로 대체한다. 분석 경로는 `SET LOCAL enable_indexscan/bitmapscan = off`로 exact scan을 쓴다(`analysis_retrieval.py`의 주석에는 ARM HNSW 프로세스 종료 회피라고 되어 있다). |
| 5. 검색 | `backend/app/search.py:68` `hybrid_search`, `:76` `rank_rows`, `:54` `reciprocal_rank_fusion` | 필터링된 행 전체로 요청마다 메모리에서 `BM25Okapi`를 만든다. 토크나이저는 정규식(한글 연속, 영문, 숫자)이고 형태소 분석은 없다. pgvector cosine 결과 상위 `max(4k, 20)`개를 RRF(k=60)로 합친다. 그 뒤 행·지표·기간 조건이 검증된 표/수치 후보를 앞으로 올리고, 질문의 requirement가 있으면 evidence pack과 coverage를 판정한다. |
| 6. 답변 생성 | `backend/app/analysis_service.py:268` `analyze_document`, `analysis_retrieval.py:260` `collect_analysis_evidence`, `generation.py` | 질문, 질문+긍정어, 질문+부정어로 3번 검색해 후보 span을 고른다(품질 필터, 연도 일치, 중복·겹침 제거). JSON evidence packet 프롬프트(`_prompt`, :101)를 Ollama `gemma3:4b`, Gemini Flash, Fallback 중 하나로 생성한다. 생성 뒤에는 chunk_id 허용 목록, 어조·금지어, `grounded_card`, 원문 span 재검증을 거친다. 실패하면 `확인할 수 없습니다` 또는 `insufficient_evidence`로 끝난다. |
| 평가 | `backend/app/evaluation.py`, `scripts/evaluate.py`, `scripts/audit_retrieval.py`, `scripts/run_blind_evaluation.py`, `evals/*.json`, `holdout-v1/` | fixture 기반 케이스 평가(polarity·page·topic·금지 근거)와 sealed holdout 평가가 있다. |

### 이미 기록된 측정값 (출처 문서의 수치를 옮긴 것, 이 플랜에서 재측정하지 않음)

- `acceptance.md:104`: 생성 없이 고정 11질문/12근거의 recall@5가 6/12에서 7/12로 올랐다.
- `docs/sealed-holdout-v1-first-run-20261011.md`: 15문항 모두 HOLD, answerable 10개 중 충분한 근거 0개, False-complete 0, retrieval evidence recall@5 0/15. 같은 문서가 scorer 한계(value_status 필드 불일치, 다른 페이지의 scope proof)를 함께 적고 있다.

### 코드에서 보이는 면접 리스크 (측정 아님, 관찰)

- BM25를 요청마다 다시 만들어 문서 수가 늘면 비용이 선형으로 커진다. 지금은 단일 문서 범위 질의가 주 경로다.
- 한국어 토큰화에 조사 분리가 없어 `영업이익이`와 `영업이익`이 다른 토큰이 된다.
- 청크 overlap과 섹션 제목이 없다.
- 한 함수가 여러 일을 한다: `rank_rows` 약 120줄, `analyze_document` 약 200줄, `ocr_page` 약 100줄.
- 표준 retrieval 지표(hit@k, MRR)와 모드별(BM25 / vector / hybrid) 비교 결과가 한곳에 정리돼 있지 않다.
- 개발용 질문과 평가용 질문이 분리됐는지 문서로 확인되지 않는다(확인 안 됨).

---

## 1단계. 평가셋 목록화와 dev/test 분리 확정

- [x] `evals/*.json`, `evals/fixtures/`, `holdout-v1/`의 각 파일마다 용도, 질문 수, 생성 방법, 튜닝·디버깅에 쓰였는지를 표로 정리한다. 근거가 없는 항목은 "확인 안 됨"으로 적는다.
- [x] retrieval 평가용 dev셋(튜닝 허용)과 test셋(튜닝 금지)을 하나씩 지정하고 SHA-256을 기록한다.

**완료 조건**
- 이 문서 아래에 평가셋 표와 dev/test 지정, 해시가 기록되어 있다.
- test셋으로 지정한 파일이 튜닝에 쓰였다는 근거가 git 로그나 docs에 없음을 확인했거나, 쓰였다면 그 사실을 기록했다.

기록: (2026-11-24, 파일·docs·스크립트 참조만 확인했고 평가 실행은 하지 않음)

**git 추적 여부**: `evals/` 아래에서 git이 추적하는 파일은 `README.md`와 `fixtures/*.json` 5개뿐이다(커밋 `8367b65`). 나머지 평가 파일은 모두 미추적이라 git 로그로는 생성 시점과 사용 이력을 확인할 수 없다. 아래 "튜닝 사용"은 docs, acceptance, qa-rules, 스크립트 참조를 근거로 판단했다.

**질문/정답셋**

| 파일 | 문서 | 규모 | 만든 방법 | 튜닝·디버깅 사용 | 근거 |
|---|---|---|---|---|---|
| `evals/audit-cases.json` + `evals/pinned-gold.json` | 삼성전자(2025-07-09), LG, DB손해보험, POSCO홀딩스 | 11질문 / 12근거 단위 | 원본 PDF 시각 대조로 수동 작성(`audit-reviewed.json`의 method). pinned-gold의 purpose는 "prospectively fixed development-set" | **사용함** (개발셋) | `acceptance.md:104`의 recall@5 6→7/12 개선, `docs/e2e-improvement-checkpoint.md`의 "개발12/12" 회귀. 참조: `audit_retrieval.py`, `audit_rag.py`, `audit_shadow.py`, `verify_pinned_shadow.py`, `audit_unit_precision.py`, `verify_evidence_bundle.py` |
| `evals/fixtures/samsung-electronics-*.json` (5개) | 삼성전자 리포트 5개 | 17케이스(5+3+3+3+3) | 수동 작성. 생성 품질 평가용(polarity, page, topic). 작성 방법은 확인 안 됨 | 확인 안 됨. **단, 2025-07-09 fixture의 3문항(`second-quarter-miss`, `hbm-foundry-risk`, `carbon-reduction-insufficient`)은 audit-cases의 `old-miss`, `old-risk`, `old-none`과 질문 문장이 같다** | `README.md:216-250`의 `scripts/evaluate.py` 기준선 실행 기록(`README.md:227`) |
| `evals/holdout-cases.json` | 기아, SK하이닉스 | 2질문 | 확인 안 됨 | **사용함**. 이름은 holdout이지만 실패 진단에 쓰였다 | `sk-unit-association-reviewed-20261010.json`(case `holdout-sk-compound-01` 진단), `audit_bundle_holdout.py`, `audit_sk_unit_association.py` |
| `evals/primitive-graph-unseen-cases.json` | 삼성전자, 현대차 | 2질문 | 확인 안 됨 | **사용함** (회귀·테스트) | `backend/tests/test_row_association.py`, `audit_samsung_geometry.py`, `audit_unit_precision.py` |
| `evals/table-integrity-unseen-cases.json` | 확인 안 됨 | 2질문 | 확인 안 됨 | **사용함** | `audit_unseen_table.py`, `audit_unit_precision.py` |
| `evals/extraction-unseen-table-cases.json` | 확인 안 됨 | 3케이스 | 확인 안 됨 | **사용함** | `audit_unit_precision.py` |
| `evals/results/sealed-holdout-v1/` (`questions.json`, `gold.json`) | NAVER, 카카오, 셀트리온, 오리온, KT (5문서 29페이지) | 15질문(answerable 10, expected HOLD 5) / 15 fact | 저자가 원문을 검토해 봉인(2026-10-10). 독립 2차 검토는 NOT_PERFORMED | **최초 1회는 blind**(2026-10-10, 생성 없이 retrieval만). **그 뒤 실패 원인을 분석해 개발 피드백으로 썼다** | `docs/sealed-holdout-v1-failure-attribution-audit-20261011.md` 16항 "v1의 알려진 failure는 개발 피드백으로만 취급한다". 이어진 period/unit/scope binding 작업의 출발점이 이 분석이다(같은 문서 15항) |

**기록·판정 파일(질문셋이 아님)**: `audit-reviewed`, `retrieval-reviewed`, `shadow-reviewed`, `paddle-reviewed`, `pinned-*-reviewed*`, `ingestion-reviewed`, `metric-*`, `row-association-reviewed`, `shared-context-reviewed`, `unit-precision-reviewed`, `counts-reviewed-20261010`, `sk-unit-association-reviewed-20261010`, `blind-evaluation-v1-lock*`. 모두 위 질문셋을 실행한 결과를 사람이 검토한 기록이다.

**`holdout-v1/` 폴더 주의**: 폴더 이름과 달리 sealed holdout이 아니다. 들어 있는 PDF 5개(DB손해보험, POSCO홀딩스, 기아, LG, SK하이닉스) 중 3개는 `evals/audit-documents.json`에 `"blind_holdout": false`로 표시된 개발 문서다.

**dev/test 지정**

- **dev셋 (확정)**: `evals/audit-cases.json` (sha256 `50874005814a50fd48fbe0908dfadb72bfe15d356092dbe8872fbcfab36c5601`) + `evals/pinned-gold.json` (sha256 `bd6acaac1f8fb587e4e07bb38454f3aa1db5904770d34c2c205792eacfbe98e6`). 11질문 / 12근거 단위.
- **test셋 (지정 안 함, 아래 결정 참고)**: 지금 저장소에는 튜닝에 쓰이지 않았고 다시 실행해도 되는 셋이 없다.
  - sealed-holdout-v1 (manifest sha256 `e953979e5413db83d4355b205ddfacf6abdfbb8ceef4cfaa2e84d1a5f5527b57`, questions `a3f76125…`, gold `1c5ca16b…`. 오늘 다시 계산해 manifest와 일치함을 확인했다)은 두 가지 이유로 쓸 수 없다. 최초 실행 뒤 실패가 개발 피드백으로 쓰였고, `acceptance.md:211`, `:222`가 재실행과 재채점을 금지한다.
  - fixtures는 dev셋과 3문항이 겹치고 생성 평가용이라 retrieval 정답 단위가 없다.
  - `acceptance.md:152`에 "아직 보지 않은 문서 2개 이상으로 새 sealed holdout을 마련해야 한다"는 미완료 항목이 이미 있다.

**결정 (2026-11-24, 사용자)**: 당분간 dev셋만으로 진행한다. test셋은 지정하지 않는다.
- 이후 단계의 모든 수치는 "dev셋 기준"으로 표시하고, 일반화된 성능이라고 주장하지 않는다.
- 4단계와 6단계의 test셋 조건은 이 결정에 맞춰 고쳤다.
- 새 PDF로 holdout v2를 만들면 이 항목 아래에 추가하고, 그 뒤 측정부터 test 조건을 다시 적용한다.

## 2단계. 표준 retrieval 지표 측정 스크립트

- [x] 생성 없이 동작하는 읽기 전용 스크립트를 만든다(`scripts/audit_retrieval.py`를 참고). 케이스별로 정답 page/chunk 기준 hit@1/3/5, recall@5, MRR을 계산한다.
- [x] 지표 계산 함수의 pytest 단위 테스트를 먼저 작성한다(빈 결과, 정답 없음, 동순위).
- [x] 출력에 커밋, fixture 해시, 임베딩 모델, 실행 시각을 함께 남긴다.

**완료 조건**
- 지표 함수 테스트가 통과하고 `./scripts/check.sh`가 통과한다.
- dev셋으로 hybrid 모드를 실제로 한 번 실행했고, 그 수치와 실행 명령을 아래에 기록했다.

기록: (2026-11-24)

**만든 것**
- `backend/app/retrieval_metrics.py`: `unit_matches`, `first_match_rank`, `summarize`.
- `backend/tests/test_retrieval_metrics.py`: 12개 테스트. 빈 결과, 페이지 불일치, 동순위, cutoff 밖 순위, 빈 입력 0 나눗셈을 포함한다.
- `scripts/measure_retrieval.py`: 읽기 전용(`SET TRANSACTION READ ONLY`). exact scan으로 `audit_retrieval.py`와 같은 조건을 쓴다. 생성 모듈은 import하지 않는다. 출력에는 커밋, dirty 여부, cases/gold SHA-256, 임베딩 provider/model, top_k, 모드, 실행 시각을 남긴다.

**매칭 규칙**: 검색 결과가 gold 단위와 같은 페이지이고, 단위에 적힌 근거 조건을 모두 만족해야 일치로 본다.
- `literal_conditions`: 모든 문구가 quote에 있어야 한다(공백 무시).
- `table`: null이 아닌 필드가 모두 같은 table fact가 있거나, row_label과 value가 quote에 있어야 한다.
- `numeric`: 각 항목이 fact로 일치하거나 value가 quote에 있어야 한다.
- page만 보는 지표도 함께 출력한다.
- `verify_pinned_shadow.py`의 기존 판정(paddle proof와 bbox 검증 포함)과 규칙이 달라서, 기존 recall@5 7/12와 직접 비교하지 않는다.

**지표 정의**
- 대상: 답이 있는 9케이스, 12단위. 답이 없는 `old-none`, `db-none`은 제외한다.
- hit@k: 케이스의 첫 일치 순위가 k 이하인 비율.
- unit_recall@5: 단위별 일치 순위가 5 이하인 비율.
- MRR@5: 케이스별 1/순위의 평균. 5위 밖이면 0이다.

**검증**
- `pytest tests/test_retrieval_metrics.py`: 구현 전 import 오류로 실패, 구현 후 12 passed.
- `./scripts/check.sh` 통과: backend 734 passed, frontend 17 passed, lint, build.

**dev 측정 (hybrid, 1회 실행)**
- 실행 시각: 2026-11-24T14:20:39Z. 커밋 `28061c6`, 작업 트리 dirty.
- DB: 프로젝트 PostgreSQL 컨테이너 `stock-brief-ai-postgres-1`. 6주 동안 멈춰 있던 것을 `docker start`로 그대로 켰다(재생성 안 함, 볼륨 그대로). dev 문서 4개는 모두 `completed`이고 bge-m3로 임베딩되어 있었다. E2E DB(55433)에는 LG 문서만 있어서 쓰지 않았다.
- 원본 출력: `evals/results/retrieval-metrics-20261124/hybrid-dev.json`
- 실행 명령:
  ```bash
  DATABASE_URL="postgresql+psycopg://stock_brief:<docker-compose.yml 기본값>@localhost:5432/stock_brief" \
  OLLAMA_BASE_URL=http://localhost:11434 .venv/bin/python scripts/measure_retrieval.py \
    > evals/results/retrieval-metrics-20261124/hybrid-dev.json
  ```

| 지표 (dev셋 기준, 9케이스 / 12단위) | 근거 일치 | 페이지만 |
|---|---:|---:|
| hit@1 | 5/9 | 6/9 |
| hit@3 | 6/9 | 7/9 |
| hit@5 | 7/9 | 8/9 |
| unit_recall@5 | 8/12 | 11/12 |
| MRR@5 | 0.620 | 0.731 |

- 질의당 시간: 첫 질의(`old-miss`)만 2.27초이고 나머지 10개는 0.07~0.12초다. 첫 질의에는 모델 로딩이 섞였을 수 있지만 따로 확인하지 않았다.
- 11개 질의 모두 vector 검색을 사용했다(`vector_search_used=true`).

**근거 기준으로 놓친 단위 (4개)**

| 케이스 | 단위 | gold 페이지 | 관찰 |
|---|---|---|---|
| `lg-table` | CNS 지분가치 | 2 | top-5에 2페이지 결과가 아예 없다(페이지 기준으로도 실패). |
| `db-scan` | 2분기 순이익·컨센서스·상회율 | 1 | 1페이지 결과는 1위지만 quote 하나에 세 문구가 다 들어 있지 않다. |
| `lg-period` | 2026F 연간 전망 | 1 | 1페이지 결과는 5위지만 table fact나 quote가 조건을 채우지 못한다. |
| `posco-multi` | 철강 개선 이유 묶음 | 1 | 1페이지 결과는 3위지만 다섯 문구가 한 quote에 다 들어 있지 않다. |

**같이 발견한 것 (측정 아님)**: `audit-cases.json`의 `lg-fact` expected_pages는 `[1]`인데 `pinned-gold.json`의 같은 단위 page_number는 3이다. 이번 지표는 pinned-gold를 기준으로 계산했다.

**해석 한계**
- dev셋 9케이스, 12단위에서 1회 실행한 값이라 일반화된 성능이 아니다(1단계 결정).
- 매칭 규칙이 기존 `verify_pinned_shadow.py` 판정과 달라 기존 recall@5 7/12와 비교하지 않는다.
- 여러 문구를 요구하는 단위(`db-scan`, `posco-multi`)는 근거가 여러 청크에 나뉘면 이 규칙에서 실패한다. 청크 단위 매칭의 한계이며, 3단계 비교에서도 같은 규칙을 유지한다.

## 3단계. 검색 방식 비교 (ablation)

- [x] 같은 dev셋에서 BM25만, vector만, hybrid RRF, hybrid + 표/수치 후보 승격 4가지 모드를 측정한다. 모드 선택은 기존 기본 동작을 바꾸지 않는 옵션으로만 추가한다.
- [x] 모드별 지표와 질의당 지연 시간을 표로 남긴다.

**완료 조건**
- 4개 모드의 수치가 실제 실행 결과로 아래 표에 채워져 있다.
- 기본 검색 동작이 바뀌지 않았음을 기존 테스트(`test_hybrid_search.py` 등) 통과로 확인했다.

기록: (2026-11-24)

**코드 변경**
- `backend/app/search.py`: `hybrid_search`와 `rank_rows`에 `use_bm25: bool = True` 키워드를 추가했다. 평가 전용 스위치다. 기본값이 True라서 API와 분석 경로의 동작은 그대로다.
- `scripts/measure_retrieval.py`: `--mode`를 추가했다. 기본값은 2단계와 같은 `hybrid_rrf_with_promotion`이다.

| 모드 | 호출 옵션 |
|---|---|
| `bm25` | `rerank=False` + vector 비활성 provider. 기존 Ollama 불가 경로와 같고 embed를 호출하지 않는다. |
| `vector` | `rerank=False, use_bm25=False` |
| `hybrid_rrf` | `rerank=False` (BM25 + vector RRF k=60, 승격과 requirement 처리 없음) |
| `hybrid_rrf_with_promotion` | 기본값. `/api/v1/search`와 같은 경로 |

**테스트**
- `test_hybrid_search.py`에 3개를 추가했다. 기본 호출은 bm25_rank와 vector_rank가 모두 채워지고, `use_bm25=False`면 bm25_rank가 None이며, diagnostics 경로에서도 같다.
- 구현 전에는 새 테스트 2개가 `TypeError`로 실패했고 기본 동작 테스트는 통과했다. 구현 후 18 passed.
- 첫 `./scripts/check.sh`는 backend 736 passed, 1 failed였다. 실패한 `test_provider_consent.py::test_stream_all_modes_share_grounding_and_citations[EXTERNAL_WITH_CONSENT-False-gemini]`는 응답 JSON에 `'999'`가 없는지 검사하는데, 응답에 무작위 UUID가 들어 있다. 같은 파일을 6번 다시 돌려 6번 모두 통과했고 backend 전체도 737 passed였다. 원인은 UUID에 우연히 `999`가 포함된 기존 flaky 테스트로 추정하지만 재현은 하지 못했다. 이 테스트는 수정하지 않았다.
- 다시 실행한 `./scripts/check.sh`는 통과했다: backend 737 passed, frontend 17 passed, lint, build.

**측정 (dev셋 기준, 9케이스 / 12단위, 모드별 1회)**
- 실행 시각: 2026-11-24T14:22:48Z ~ 14:22:52Z. 커밋 `28061c6`, dirty. 모드를 순서대로 실행했고 check.sh는 그 뒤에 돌렸다.
- 원본 출력: `evals/results/retrieval-metrics-20261124/ablation-<mode>.json`
- 실행 명령: `.venv/bin/python scripts/measure_retrieval.py --mode <mode>` (환경변수는 2단계와 같음)

| 모드 | hit@1 | hit@3 | hit@5 | unit_recall@5 | MRR@5 | 페이지 hit@1 | 페이지 recall@5 | 페이지 MRR@5 | 질의 시간 중앙값 / 최대 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| bm25 | 6/9 | 6/9 | 6/9 | 7/12 | 0.667 | 8/9 | 11/12 | 0.889 | 0.015s / 0.148s |
| vector | 4/9 | 5/9 | 6/9 | 7/12 | 0.509 | 5/9 | 9/12 | 0.620 | 0.079s / 0.312s |
| hybrid_rrf | 4/9 | 5/9 | 6/9 | 7/12 | 0.509 | 6/9 | 11/12 | 0.731 | 0.089s / 0.158s |
| hybrid_rrf_with_promotion | 5/9 | 6/9 | 7/9 | 8/12 | 0.620 | 6/9 | 11/12 | 0.731 | 0.084s / 0.152s |

(hit@1~MRR@5의 앞 다섯 열은 근거 일치 기준이다.)

- `hybrid_rrf_with_promotion`의 결과는 2단계 측정(14:20:39Z)과 지표가 모두 같다. 같은 입력에서 2번 실행해 지표가 일치했다.
- 시간에는 질의 임베딩 호출(Ollama)이 들어 있다. bm25 모드는 임베딩을 하지 않는다.

**케이스별 차이 (근거 기준 첫 일치 순위)**

| 케이스 | bm25 | vector | hybrid_rrf | +promotion |
|---|---:|---:|---:|---:|
| `lg-period` | 1 | 4 | 3 | 3 |
| `posco-multi` | 없음 | 3 | 없음 | 1 |
| `posco-forecast` | 1 | 없음 | 4 | 4 |
| `old-miss`, `old-risk`, `lg-fact`, `db-table` | 1 | 1 | 1 | 1 |
| `lg-table`, `db-scan` | 없음 | 없음 | 없음 | 없음 |

**해석과 결정**
- 이 dev셋에서는 BM25 단독이 hit@1과 MRR@5가 가장 높았다. 차이는 `lg-period`, `posco-forecast` 두 케이스에서 나온다. vector 순위가 낮거나 없을 때 RRF가 BM25 1위를 아래로 밀어냈다.
- 표/수치 후보 승격은 `posco-multi` 한 케이스를 1위로 올려 hybrid_rrf보다 hit@5가 1 늘었다.
- 9케이스에서 한두 케이스 차이라 통계적으로 의미 있는 결론이 아니다. test셋이 없어서(1단계 결정) 일반화 여부는 확인 안 됨이다.
- **결정: 기본 검색 방식은 바꾸지 않는다.** RRF 가중치나 BM25 단독 전환 같은 조정은 dev셋 과적합 위험이 커서 test셋이 생긴 뒤에 다시 판단한다.
- 면접 설명 포인트: 한국어 금융 리포트에서는 정확한 수치와 기간 토큰(예: `2Q26`, `7,570억원`) 때문에 lexical 매칭이 강할 수 있다. vector는 의미가 비슷한 다른 기간·지표를 끌어올 수 있다. 이것은 이번 관찰에서 나온 가설이며 측정으로 확인하지 않았다.

## 4단계. 한국어 토큰화 개선 실험

- [x] BM25 토큰화 후보를 비교한다: 현재 정규식, 문자 bigram, 형태소 분석기(예: `kiwipiepy`, 순수 Python wheel 여부 확인). (형태소 분석기는 사용자 결정으로 제외, 아래 기록)
- [x] dev셋에서 좋아지고 기존 회귀 테스트가 통과할 때만 채택한다. test셋이 없으므로 일반화 효과는 "확인 안 됨"으로 기록한다(1단계 결정). 채택하지 않으면 이유를 기록한다.

**완료 조건**
- 후보별 dev 수치가 기록되어 있다. 채택한 경우 토크나이저 테스트가 추가되어 있다.
- 채택 여부와 근거가 기록되어 있다.

기록: (2026-11-24, 정규식과 문자 bigram만 측정. 형태소 분석기는 아직 측정하지 않음)

**코드 변경**
- `backend/app/search.py`: `char_bigram_tokenize`를 추가했다. 한글 연속 구간을 겹치는 2글자로 나누고, 영문과 숫자 토큰은 그대로 둔다. `hybrid_search`와 `rank_rows`에는 평가 전용 키워드 `bm25_tokenizer`를 추가했다. 기본값은 기존 `tokenize`라서 API와 분석 경로는 그대로다.
- `scripts/measure_retrieval.py`: `--tokenizer {regex,char_bigram}`를 추가했다(기본 regex).

**테스트**
- `test_hybrid_search.py`에 2개를 추가했다. 하나는 bigram 분할 결과를 확인한다. 다른 하나는 `영업이익이`가 들어간 청크를 질의 `영업이익`으로 찾는지 본다. 기본 토크나이저로는 결과가 없고 bigram으로는 bm25_rank 1이다.
- 구현 전 2개가 ImportError로 실패했고, 구현 후 20 passed.
- `./scripts/check.sh` 통과: backend 739 passed, frontend 17 passed, lint, build.

**측정 (dev셋 기준, 각 1회, 2026-11-24T14:29:15Z ~ 14:29:22Z)**
- 원본 출력: `evals/results/retrieval-metrics-20261124/tokenizer-<tokenizer>-<mode>.json`
- 실행 명령: `.venv/bin/python scripts/measure_retrieval.py --mode <mode> --tokenizer <tokenizer>`
- regex 대조군(`hybrid_rrf_with_promotion`)을 다시 측정했더니 지표가 2단계, 3단계와 같았다(같은 입력에서 3번째 일치).
- 대조군 측정의 첫 질의는 2.48초였다. Ollama 모델이 다시 로딩된 것으로 보이지만 확인하지 않았다. 중앙값은 0.082초다.
- vector 모드는 토크나이저와 관계없어 다시 측정하지 않았다.

| 모드 | 토크나이저 | hit@1 | hit@3 | hit@5 | unit_recall@5 | MRR@5 | 페이지 MRR@5 |
|---|---|---:|---:|---:|---:|---:|---:|
| bm25 | regex (3단계) | 6/9 | 6/9 | 6/9 | 7/12 | 0.667 | 0.889 |
| bm25 | char_bigram | 6/9 | 6/9 | 6/9 | 7/12 | 0.667 | 0.889 |
| hybrid_rrf | regex (3단계) | 4/9 | 5/9 | 6/9 | 7/12 | 0.509 | 0.731 |
| hybrid_rrf | char_bigram | 4/9 | 6/9 | 6/9 | 7/12 | 0.519 | 0.759 |
| hybrid_rrf_with_promotion | regex | 5/9 | 6/9 | 7/9 | 8/12 | 0.620 | 0.731 |
| hybrid_rrf_with_promotion | char_bigram | 5/9 | 7/9 | 7/9 | 8/12 | 0.630 | 0.759 |

- 근거 기준으로 바뀐 케이스는 `posco-forecast` 하나다. hybrid 두 모드에서 4위가 3위로 올랐다. bm25 단독은 케이스별 순위까지 regex와 같았다.

**결정: char_bigram은 채택하지 않는다.**
- 9케이스 중 1케이스가 한 단계 오른 것뿐이고 hit@5와 unit_recall@5는 같다. 개선이라고 볼 근거가 부족하다.
- bigram은 모든 질의의 BM25 토큰을 바꾼다. 짧은 한글 조각이 관계없는 청크와 겹쳐 오탐이 늘 수 있는데, 이 영향은 dev셋 9케이스로 확인할 수 없다. test셋도 없다(1단계 결정).
- `char_bigram_tokenize`와 `bm25_tokenizer` 옵션은 평가 전용으로 남긴다. 기본 검색에서는 쓰지 않는다.

**형태소 분석기 (`kiwipiepy`): 측정 안 함.** 현재 `.venv`(Python 3.14.2)에 설치되어 있지 않다. 설치하려면 PyPI 다운로드와 새 의존성 추가가 필요하다. backend Docker 이미지의 Python 버전과 wheel 제공 여부도 확인되지 않았다.

**결정 (2026-11-24, 사용자)**: 형태소 분석기는 측정하지 않고 4단계를 닫는다. 새 의존성은 추가하지 않는다. 형태소 분석기의 효과는 "확인 안 됨"이다. 면접에서는 조사 분리 문제가 있다는 것과 bigram 실험 결과, 형태소 분석기를 측정하지 않은 이유(의존성 추가 비용, dev셋 9케이스로는 판별력 부족)를 설명한다.

## 5단계. 청킹 파라미터 실험

- [x] `max_chars`(예: 600/1200)와 overlap 유무를 비교한다. 재처리와 재임베딩은 별도 DB나 shadow 경로에서만 하고 운영 DB 벡터는 바꾸지 않는다(AGENTS.md의 데이터 모델 계약).
- [x] 오프셋 보존(`page.final_text[char_start:char_end] == content`)이 유지되는지 테스트로 확인한다.

**완료 조건**
- 비교 수치가 기록되어 있거나, 비용 문제로 실행하지 않았다면 그 결정과 이유가 기록되어 있다.
- 기존 청크·벡터가 바뀌지 않았음을 확인했다.

기록: (2026-11-24)

**방법**
- dev 문서 4개는 모두 `page_extractions`가 없는 기존 업로드다. 그래서 저장된 `final_text`에 `split_page`만 다시 적용하면 된다(fact-fusion 페이지가 있으면 스크립트가 거부한다).
- `scripts/measure_chunking.py`는 DB를 읽기 전용으로만 연다. 메모리에서 다시 청킹하고, bge-m3로 새 청크를 임베딩한 뒤, `rank_rows(db=None)`의 exact cosine으로 순위를 매긴다. `shadow_revision.revision_rows`와 같은 SimpleNamespace 방식이다. 새 청크와 벡터는 DB에 저장하지 않는다. 별도 DB나 shadow 테이블도 만들지 않았다.
- `backend/app/chunking.py`의 `split_page`에 `overlap: int = 0`을 추가했다(평가 옵션). 다음 청크는 직전 청크의 마지막 `overlap`자 안에서 첫 공백 다음부터 시작한다. overlap은 `max_chars // 2`보다 작아야 한다. 기본값 0은 기존 출력과 같다.

**테스트 (`backend/tests/test_chunking.py`, 7개)**
- 검증 내용: overlap=0이 기존 출력과 같은지, 원문 오프셋이 보존되는지, 청크가 겹치고 단어 경계에서 시작하는지, 전체 텍스트를 덮는지, 잘못된 overlap을 거절하는지, 페이지 끝 공백, 같은 끝 위치 중복 방지.
- 처음 5개는 구현 전 실패, 구현 후 통과했다.
- **버그와 수정**: 처음 구현으로 overlap 측정을 돌렸더니 청크 수가 2,647개(1200/150)와 1,974개(600/100)였다. overlap 없이는 69개와 127개다. 페이지 끝이 공백이면 다음 시작이 한 글자씩만 전진했다. 이를 재현하는 테스트 2개를 추가했고(수정 전 실패) `_next_start`를 고쳐 통과시켰다. 잘못된 결과는 `evals/results/retrieval-metrics-20261124/invalid-overlap-bug/`로 옮겨 두었고 아래 표에는 쓰지 않았다.
- 수정 후 dev 문서 전체를 다시 청킹해 모든 span이 `final_text[char_start:char_end] == content`임을 확인했다. 청크 수는 1200/0=69, 600/0=127, 1200/150=76, 600/100=147이다.
- `./scripts/check.sh` 통과: backend 746 passed, frontend 17 passed, lint, build.

**대조군 검증**: 메모리에서 1200/0으로 다시 만든 결과가 3단계의 DB 기반 `hybrid_rrf`와 같았다. 청크 수가 같았고(10/21/11/27), 지표와 11개 질의의 순위·페이지 목록도 모두 같았다. 이 실험 경로는 DB 검색과 같은 결과를 낸다.

**측정 (dev셋 기준, 각 1회, 2026-11-24T14:34Z ~ 14:44Z)**
- 원본 출력: `evals/results/retrieval-metrics-20261124/chunking-<max_chars>-<overlap>-<mode>.json`
- 실행 명령: `.venv/bin/python scripts/measure_chunking.py --max-chars <n> --overlap <n> --mode <hybrid_rrf|hybrid_rrf_with_promotion>` (환경변수는 2단계와 같음)

| max_chars / overlap | 청크 수 | 모드 | hit@1 | hit@3 | hit@5 | unit_recall@5 | MRR@5 | 페이지 recall@5 | 페이지 MRR@5 |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 1200 / 0 (현재) | 69 | hybrid_rrf | 4/9 | 5/9 | 6/9 | 7/12 | 0.509 | 11/12 | 0.731 |
| 1200 / 0 (현재) | 69 | +promotion | 5/9 | 6/9 | 7/9 | 8/12 | 0.620 | 11/12 | 0.731 |
| 600 / 0 | 127 | hybrid_rrf | 5/9 | 6/9 | 7/9 | 8/12 | 0.639 | 11/12 | 0.833 |
| 600 / 0 | 127 | +promotion | 6/9 | 7/9 | 7/9 | 8/12 | 0.722 | 11/12 | 0.833 |
| 1200 / 150 | 76 | hybrid_rrf | 4/9 | 6/9 | 7/9 | 8/12 | 0.541 | 11/12 | 0.726 |
| 1200 / 150 | 76 | +promotion | 5/9 | 6/9 | 7/9 | 8/12 | 0.615 | 11/12 | 0.726 |
| 600 / 100 | 147 | hybrid_rrf | 4/9 | 6/9 | 7/9 | 8/12 | 0.559 | 10/12 | 0.815 |
| 600 / 100 | 147 | +promotion | 5/9 | 7/9 | 7/9 | 8/12 | 0.648 | 10/12 | 0.815 |

**케이스별 차이 (+promotion, 근거 기준 첫 일치 순위)**

| 케이스 | 1200/0 | 600/0 | 1200/150 | 600/100 |
|---|---:|---:|---:|---:|
| `lg-period` | 3 | 2 | 3 | 3 |
| `posco-forecast` | 4 | 1 | 5 | 2 |
| `posco-multi` | 1 | 1 | 1 | 1 |
| `lg-table`, `db-scan` | 없음 | 없음 | 없음 | 없음 |
| 나머지 4케이스 | 1 | 1 | 1 | 1 |

**DB 무변경 확인**
- 모든 실험 세션은 `SET TRANSACTION READ ONLY`로 열었다.
- 실험 뒤 기본 측정을 다시 돌렸다(`after-step5-hybrid_rrf_with_promotion.json`, 14:44:23Z). 지표와 11개 질의의 retrieved chunk_id·순위·페이지가 2단계 첫 측정과 모두 같았다.
- 현재 `chunks` 테이블은 231행이고 md5(id, offset, content, embedding)는 `2ba2e96d49741d561b29e18dbd2178e0`이다. 실험 전에는 이 해시를 기록하지 않았으므로, 이 값은 이후 변경을 확인하는 기준선이다.

**해석과 결정**
- 이 dev셋에서는 600/0이 가장 좋았다(+promotion 기준 MRR@5 0.620 → 0.722, hit@1 5/9 → 6/9). 개선은 `posco-forecast`(4→1)와 `lg-period`(3→2) 두 케이스에서 나왔다.
- overlap은 1200과 600 모두에서 overlap 0보다 낫지 않았다. 600/100은 페이지 recall@5가 11/12에서 10/12로 떨어졌다.
- 놓치는 단위(`lg-table`, `db-scan`, `lg-period`의 2026F 단위, `posco-multi`의 문구 묶음)는 어떤 설정에서도 해결되지 않았다. 여러 문구가 한 청크에 다 들어 있어야 하는 단위는 청크 크기만으로 풀리지 않는다.
- **결정: 기본 청킹(1200/0)은 바꾸지 않는다.**
  - 이유 1: 9케이스 중 2케이스 차이다.
  - 이유 2: 청크 크기를 바꾸려면 모든 문서를 다시 청킹하고 다시 임베딩해야 한다. 그러면 citation 길이와 표시, 표 fact의 `source_chunk_ids`, fact-fusion 페이지의 `structured_spans`, 분석 근거 선택에도 영향이 가는데, 이번 실험은 검색 순위만 쟀다.
  - 이유 3: test셋이 없다(1단계 결정).
  - 600/0은 test셋이 생기면 다시 확인할 1순위 후보로 남긴다.

## 6단계. 답변 생성 근거 충실도 평가

- [x] 기존 `evaluation.py`의 `evaluate_case`와 `classify_failure_stage`로 `evals/fixtures/` 생성 평가를 한 번 실행한다(provider와 모델을 명시). fixtures는 dev셋과 3문항이 겹치고 튜닝 사용 여부가 확인 안 됐으므로 결과는 "dev 기준"으로 표시한다(1단계 결정).
- [x] citation 유효율, `insufficient` 케이스의 올바른 거절률, 실패 단계 분포(retrieval / selection / generation / validation)를 정리한다.

**완료 조건**
- 실행 ID, provider, 모델, 수치가 기록되어 있다. provider 오류(429/503 등)는 품질 실패와 구분해 기록했다.

기록:

- 2026-11-25 사용자 결정: 12/6 마감 이후로 보류. 9·10단계를 먼저 진행한다.
- 2026-11-26 사용자 결정: 보류를 풀고 지금 진행한다. provider는 Ollama `gemma3:4b`로 한다.

**추가한 것 (검색·생성·검증 코드는 바꾸지 않음)**
- `backend/app/generation_metrics.py`와 `backend/tests/test_generation_metrics.py`(13개 테스트)를 추가했다. 테스트를 먼저 쓰고 실패를 확인했다.
- `scripts/measure_generation.py`를 추가했다. 케이스 판정은 기존 `evaluate_case`를 그대로 쓴다. citation은 DB를 읽기 전용(`SET TRANSACTION READ ONLY`)으로 조회해 검증한다. 출력 폴더가 이미 있으면 실행하지 않는다. `--rescore RUN_DIR`은 저장된 응답으로 DB 검증만 다시 계산하고 API는 호출하지 않는다.
- citation 유효 조건: `source_chunk_ids`(없으면 `source_chunk_id`, 그것도 없으면 `chunk_id`)가 모두 해당 문서의 청크여야 한다. 청크 페이지가 citation 페이지와 같아야 하고, `quote`가 `page.final_text[char_start:char_end]`와 일치하며 `evidence_integrity.span_is_covered`를 통과해야 한다. 항목의 `evidence_chunk_ids`도 모두 citation에 연결돼야 한다.
- 실패 묶음: `retrieval_candidate_excluded`와 `retrieval_wrong_perspective`는 검색, `generation_not_selected`는 생성, `output_validation_removed`는 인용, `selected`인데 다른 검사에서 실패한 경우는 `judged_mismatch`로 둔다. `request_error` 중 HTTP 429/502/503/504와 timeout은 `provider_error`, 나머지는 `request_error`로 따로 센다.

**실행 (dev 기준, 1회)**
- 실행 ID `3ab763b5-9b58-468c-b574-e93fd887cba2`. commit `28061c6`, worktree_dirty=true.
- 응답에서 확인한 provider/model은 `ollama/gemma3:4b`이다. 요청은 `LOCAL_ONLY`, fallback은 꺼져 있었다.
- 실행 시각은 2026-11-26 03:40:14 ~ 03:45:04 UTC이다. 백엔드는 `.claude/launch.json`의 `rag-eval-backend-8001`로 띄웠고, 분석 17건과 trace 17건이 모두 200이었다.
- 결과 폴더는 `evals/results/generation-faithfulness-20261126/`이다. 실행 전후로 기존 `evals/results/`와 `test-v2/` 파일 715개의 SHA-256이 같음을 확인했다.

**측정 결과 (dev 기준, ollama/gemma3:4b)**

| 항목 | 값 |
|---|---|
| 케이스 판정 (`evaluate_case`) | pass 10 / fail 7 / skip 0 |
| citation 유효율 | 16/16 (citation이 있는 8케이스 모두 유효, 연결 안 된 evidence ID 0) |
| 근거 부족 케이스 올바른 거절 | 5/5. 다섯 건 모두 citation 0이고 `확인할 수 없습니다`가 노출됐다 |
| 답변 가능 케이스 잘못된 거절 | 4/12 |
| provider 오류 / 기타 요청 오류 | 0 / 0 |
| 실패 단계 분포 (7건) | 검색 7, 생성 0, 인용 0, judged_mismatch 0 |

- 검색 실패 7건은 두 종류로 나뉜다. trace 후보를 직접 확인한 결과다.
  - 4건(`2026-08-10` full-stack-positive, foundry-loss-negative / `2026-08-14` dram-hbm-pricing-positive, foundry-loss-negative)은 분석 후보가 0개였다. `insufficient_evidence`로 끝났고 생성 모델은 호출되지 않았다(selection 0). 이 4건이 위의 잘못된 거절 4건이다.
  - 3건(`2025-07-09` summary-positive, improvement-outlook / `2026-06-29` second-quarter-cost-burden)은 기대 페이지 1의 후보가 있었다. 하지만 후보 인용문에 fixture의 `expected_topic` 키워드가 없어서 분류기가 `retrieval_candidate_excluded`로 판정했다. second-quarter-cost-burden은 후보 1개가 positive 관점이라 기대한 negative 항목이 만들어지지 않았다. 앞의 두 건은 citation이 기대 페이지에 있었지만 topic 검사에서 실패했다.
- 한계: 실패 단계는 topic 키워드 일치에 의존한다. 그래서 키워드만 다른 경우에도 검색 실패로 셀 수 있다. 분류기는 고치지 않았다.
- 정정 기록: 처음 계산한 `report.json`/`summary.md`는 citation 유효율이 0/16이었다. 원인은 citation의 `chunk_id`를 DB 청크 ID로 본 것이다. 실제로는 파생 evidence span ID(uuid5)이고, DB 청크는 `source_chunk_ids`에 있다. 이 경우를 재현하는 테스트를 추가해 실패를 확인한 뒤 고쳤다. 같은 응답을 `--rescore`로 다시 계산해 `report-rescored.json`/`summary-rescored.md`에 저장했고, 생성은 다시 호출하지 않았다. 처음 파일은 그대로 두었다. 위 수치는 rescored 결과다.
- 참고(기록되지 않았던 이전 실행, 수치를 합산하지 않음):
  - `evals/results/generation-eval-20261124/`(Ollama): 7번째 케이스부터 백엔드에 연결되지 않아 pass 3 / fail 14로 끝까지 돌지 못했다.
  - `evals/results/rag-run-20261125/`: pass 10 / fail 7이고 실패한 케이스가 이번과 같다. 그 결과 파일에는 provider와 모델이 없어 "provider 확인 안 됨"이다.

## 7단계. 설명 가능한 코드 구조로 정리 (동작 변경 없음)

- [x] `rank_rows`를 후보 생성 → 융합 → 승격 → evidence pack → 결과 조립 단계 함수로 나눈다.
- [x] `analyze_document`를 근거 수집 → 프롬프트 → 생성 → 검증 → citation 조립 → 저장으로 나눈다.
- [x] 리팩터링 전후 테스트가 모두 통과하는지 확인하고, 2단계 스크립트의 dev 수치가 같은지 확인한다.

**완료 조건**
- `./scripts/check.sh`가 통과한다. 분리한 각 함수는 50줄 이하이다.
- 리팩터링 전후 dev 지표가 같다(실행 결과로 기록).
- API·데이터 모델은 바꾸지 않는다. 바뀌면 `api-contract.md`, `acceptance.md`, `qa-rules.md`를 갱신한다.

기록:

- 2026-11-25 사용자 결정: 12/6 마감 이후로 보류. 9·10단계를 먼저 진행한다.
- 2026-11-26 진행(사용자 요청). 기준 커밋 `2e06f56`. 10단계 BM25 옵션(`use_bm25`, `bm25_tokenizer`, `bm25_weight`), 관점 변형 A, focus F1의 파라미터와 동작은 바꾸지 않았다. test-v2는 쓰지 않았다. API·데이터 모델 변경이 없어 계약 문서는 갱신하지 않았다.
- 분리 결과(ast로 데코레이터 포함 줄 수를 셈, 모두 50줄 이하):
  - `search.py`: `rank_rows` 123→31줄. 나눈 함수는 `_collect_candidates`(9), `_bm25_candidates`(10), `_vector_candidates`(15), `_pgvector_ids`(11), `_cosine_ranked`(6), `_verified_facts`(9), `_promote_fused`(8), `_query_requirements`(6), `_evidence_pack`(16), `_result_rows`(17), `_diagnostics_trace`(13)와 작은 보조 함수들이다. 후보 묶음은 frozen dataclass `_Candidates`로 넘긴다. 정확 cosine 정렬과 BM25 정렬이 비-PostgreSQL 경로와 diagnostics에 똑같이 중복돼 있어 각각 `_cosine_ranked`·`_bm25_ranked` 하나로 합쳤다. pgvector 경로는 `by_id`를 고치지 않고 새 dict를 반환한다.
  - `analysis_service.py`: `analyze_document` 200→43줄. 나눈 함수는 `_start_run`(8), `_collect_evidence`(17), `_insufficient_result`(12), `_candidate_packet`(7), `_generate`(17), `_check_supplied_ids`(5), `_validated_items`(37, 중첩 함수를 모듈로 올림), `_items_with_fallback`(29), `_citation`(23), `_citations`(9), `_summary_text`(14), `_generated_result`(13), `_with_run_metadata`(7)다. `try/except`가 감싸는 범위, `generation_event` 순서, `timings` 키 순서는 원래와 같다.
  - 분리 중 발견: `generation_items_changed`는 계산만 되고 어디서도 읽히지 않는다. 동작 변경 금지라 그대로 두었다.
- 비교 방법: `evals/results/step7-refactor-20261126/`(git 제외 폴더). 보조 스크립트는 `tools/`에 있다. 같은 조건(PostgreSQL `stock-brief-ai-postgres-1`, Ollama `bge-m3`)으로 기준 2회(`before-1`, `before-2`), `rank_rows` 분리 후(`after-rank-rows`), 두 함수 분리 후(`after`)를 실행했다. `tools/compare.py`는 실행 메타(`measured_at`, `finished_at`, `commit`, `worktree_dirty`)와 케이스별 `seconds`(실행 시간)를 빼고 JSON 전체를 비교한다.
  - 검색: `measure_retrieval.py --query-types evals/query-types-dev.json`, 4개 모드와 `hybrid_rrf_with_promotion --tokenizer char_bigram`, `--bm25-weight 0.5`. 6개 출력의 케이스별 결과까지 비교했다.
  - packet: `measure_analysis_packet.py --split dev`(report.json), 그리고 `tools/dump_packets.py`(dev 17케이스 packet 전체: chunk_id·순서·page·quote·관점·facts와 diagnostics).
  - 분석: `tools/analyze_golden.py`. dev 17케이스 × 결정적 fake 생성기 4종(`first3`, `cross`, `invalid`, `empty`) = 68회. 외부 트랜잭션 안에서 실행한 뒤 rollback해 DB에 남기지 않았다. 결과·저장 결과(run_id·시각·timings 제외)·프롬프트를 비교했다. 기준 분포는 completed 25, insufficient_evidence 31, AnalysisValidationError 12, 인용 42건이다.
- 결과: `before-1`과 `before-2`가 같았다(기준이 결정적). `before-1` 대비 `after-rank-rows`와 `after` 모두 9개 출력 파일이 같았다(지표·케이스별 결과·packet 내용·분석 결과 차이 0).

  | dev 검색 (근거 일치, 전후 동일) | hit@1 | hit@3 | hit@5 | unit_recall@5 | MRR@5 |
  |---|---:|---:|---:|---:|---:|
  | bm25 | 6/9 | 6/9 | 6/9 | 7/12 | 0.6667 |
  | vector | 4/9 | 5/9 | 6/9 | 7/12 | 0.5093 |
  | hybrid_rrf | 4/9 | 5/9 | 6/9 | 7/12 | 0.5093 |
  | hybrid_rrf_with_promotion | 5/9 | 6/9 | 7/9 | 8/12 | 0.6204 |
  | promotion + char_bigram | 5/9 | 7/9 | 7/9 | 8/12 | 0.6296 |
  | promotion + bm25_weight 0.5 | 5/9 | 6/9 | 6/9 | 7/12 | 0.5926 |

  dev packet(전후 동일): 답변 가능 12건 중 기대 페이지 포함 10/12, 기대 관점까지 포함 9/12, 빈 packet 0. 근거 부족 5건은 모두 packet 0개.
- 측정이 다루지 못한 부분: 측정은 PostgreSQL 경로만 탄다. `rank_rows`의 비-PostgreSQL 정확 cosine 경로, `diagnostics=True` trace, 임베딩 실패 경로는 backend 테스트로만 확인했다.
- `./scripts/check.sh`는 리팩터링 전후 모두 통과했다(backend 809 passed, frontend 17 passed, lint·build 통과).

## 9단계. 평가셋 확대와 dev/test 분리

- [x] **재사용 조사**: `sealed-holdout-v1`(questions/gold와 PDF 5개)과 `holdout-v1/` PDF 5개 각각에 대해 dev 겹침, 튜닝·디버깅 사용 근거, acceptance 금지 조항을 파일 경로와 줄 번호로 기록한다. 판정은 `재사용 가능`, `불가`, `확인 안 됨` 중 하나로 적는다. 사전 근거: 1단계 표, `acceptance.md`의 sealed v1 재실행·재채점 금지, `docs/sealed-holdout-v1-failure-attribution-audit-20261011.md` 16항.
- [x] **불가로 판정하면 (사용자 결정 2026-11-25)**: 사용자가 아직 수집하지 않은 실제 증권사 리포트 PDF 2개 이상을 제공한다. 가짜 PDF를 만들거나 임의로 다운로드하지 않는다. 기존 문서와 SHA-256이 겹치지 않는지 확인한다.
  - 2026-11-25 사용자 결정 변경: 사용자가 Claude에게 직접 받아 오라고 요청했다("너가 해줘"). 로그인이 필요 없는 네이버페이 증권 리서치(종목분석)에서 실제 발간 리포트 4개를 받아 `test-v2/`에 넣었다. 커밋하지 않았다.

  | 파일 | 회사(코드) | 증권사 | 발간일 | 쪽 | SHA-256 앞 16자리 |
  |---|---|---|---|---|---|
  | `20261125_CJ제일제당 (097950)_하나증권.pdf` | CJ제일제당(097950) | 하나증권 | 2026-11-25 | 4 | `2fa66cb2778841d2` |
  | `20261125_한세실업 (105630)_유진투자증권.pdf` | 한세실업(105630) | 유진투자증권 | 2026-11-25 | 6 | `827057d955459ab9` |
  | `20261125_솔브레인 (357780)_교보증권.pdf` | 솔브레인(357780) | 교보증권 | 2026-11-25 | 4 | `4dc8faad00e8156b` |
  | `20261125_이수페타시스 (007660)_DS투자증권.pdf` | 이수페타시스(007660) | DS투자증권 | 2026-11-25 | 4 | `42d377f08f587293` |

  - 확인한 것: 기존 10개 PDF(`holdout-v1/` 5개, `sealed-holdout-v1/documents/` 5개), `evals/*.json`에 적힌 SHA-256, 저장소의 다른 모든 PDF와 해시가 겹치지 않는다. 네 회사 이름은 `backend`, `scripts`, `evals`, `docs`에서 검색되지 않는다. PyMuPDF로 모든 쪽에 원문 텍스트가 있고 `find_tables()`가 표를 찾는 것을 확인했다(실적 추정표, 재무제표 포함).
- [x] **질문 유형 표시**: dev(기존 11질문)와 test 질문 모두에 `query_type`을 붙인다. 값은 `exact_numeric_period`(정확 수치·기간 질문)와 `semantic`(의미 풀이 질문) 둘이다.
  - 판정 기준: 질문이 특정 수치, 단위, 기간 토큰의 값을 요구하면 `exact_numeric_period`, 이유나 위험, 설명을 요구하면 `semantic`이다. 둘 다면 주된 요구를 기준으로 하고 그 이유를 적는다.
  - 기존 dev 파일(`audit-cases.json`)은 해시가 고정돼 있으므로 고치지 않는다. 유형은 별도 파일 `evals/query-types-dev.json`에 둔다.
- [x] **정답 근거 초안과 승인 절차**:
  1. Claude가 `evals/drafts/<set>-draft.json`에 초안을 만든다. 케이스마다 질문, 유형, 문서 SHA-256, 페이지, 근거 문구(literal_conditions / table / numeric, `pinned-gold.json` 형식), `status: "draft"`를 넣는다.
  2. 사용자가 PDF 원문 해당 페이지와 문구·수치·단위·기간을 대조한다. 케이스별로 `approved` 또는 `rejected`와 메모를 남긴다. 승인 기록에는 검토자, 날짜, 대조한 페이지가 들어간다.
  3. `approved` 케이스만 평가 파일(`evals/test-v2-cases.json`, `evals/test-v2-gold.json`)로 옮긴다. 이 파일들의 SHA-256을 계산해 이 문서에 기록하면 봉인된다. 봉인 뒤에는 수정하지 않는다. 오류를 찾으면 새 버전으로 만들고 그 사실을 기록한다.
  4. 승인 대기 중이거나 반려된 케이스는 어떤 수치에도 넣지 않는다.
- [x] **test셋 사용 규칙**: 봉인 뒤 10단계 마지막 측정 전까지 test셋으로 검색을 실행하지 않는다. test 문서의 업로드와 임베딩(측정에 필요)은 봉인 전에 해도 되며, 실행한 시각을 기록한다.

**완료 조건**
- 재사용 조사 판정과 근거(파일:줄)가 기록되어 있다.
- 모든 dev·test 질문에 유형이 있고 유형별 개수가 기록되어 있다.
- test셋은 사용자 승인 케이스만으로 봉인됐고 SHA-256이 기록되어 있다. 승인·반려 건수도 함께 적었다.
- 목표 규모는 test 2문서 이상, 답 있는 케이스 8개 이상(두 유형 모두 포함)이다. 채우지 못하면 실제 규모와 이유를 적는다.

기록: (2026-11-25, 파일·docs·코드 참조만 확인. 검색이나 평가는 실행하지 않음)

**재사용 조사: 모든 후보가 `불가`**

| 후보 | 판정 | 근거 |
|---|---|---|
| sealed-holdout-v1 questions/gold 재실행 | 불가 | `acceptance.md:211` "Sealed holdout v1 재실행·재채점 없이", `:222` "재실행·재채점·Gold 변경은 금지", `:237`, `:248`. 첫 실행 뒤 실패가 개발 피드백으로 쓰였다(`docs/sealed-holdout-v1-failure-attribution-audit-20261011.md:107`, 16항). |
| sealed-holdout-v1 PDF 5개 + 새 질문 | 불가 | 실패 귀속 감사에서 이 문서들의 페이지, 표, scope, 기간 문제를 질문별로 분석했다(같은 문서 `:16`, `:18`, `:46`, `:50`, `:70`~`:72`). 그 결과가 period/unit/scope binding 개발의 출발점이 되었다(`:97`, 15항). 같은 문서 `:107`은 새 holdout이 문서 SHA와 기업이 겹치지 않아야 한다고 적는다. 코드와 테스트에서 회사명 문자열은 찾지 못했지만(`grep -w`로 `backend/app`, `backend/tests`, `scripts` 확인), 문서 내용이 개발 판단에 쓰였으므로 불가로 본다. |
| `holdout-v1/` DB손해보험, POSCO홀딩스, LG | 불가 | SHA-256이 `evals/audit-documents.json`의 dev 문서(`blind_holdout: false`)와 일치한다(앞 16자리 `b4448fe38a9dda16`, `a21946429a6980e2`, `3489541bb393c167`). |
| `holdout-v1/` 기아, SK하이닉스 | 불가 | `evals/holdout-cases.json`의 `pdf_sha256`과 일치한다(`c0ca0d99eaea7405`, `90672edb08c701b7`). 실패 진단에 쓰였다: `scripts/audit_sk_unit_association.py`, `docs/sk-unit-association-audit-20261010.md`, `evals/sk-unit-association-reviewed-20261010.json`(1단계 표). |

**결론**: 사용자 결정(2026-11-25)에 따라 아직 수집하지 않은 실제 증권사 리포트 PDF 2개 이상이 필요하다. `acceptance.md:152`의 미완료 항목(새 sealed holdout 마련)과 같은 요구다. 사용자가 PDF를 제공하기 전까지 test셋 작업은 멈춘다.
- 새 PDF 조건: 위 10개 문서와 SHA-256이 겹치지 않을 것, 가능하면 기업도 겹치지 않을 것(`:107`), 실제 발행 리포트일 것.

**dev 질문 유형 (Claude 제안, 사용자 확인 전)**
- 파일: `evals/query-types-dev.json`. 유형 판정 기준과 케이스별 이유를 담았다. `audit-cases.json`은 수정하지 않았고 sha256 `50874005…`는 그대로다. 11개 case_id가 `audit-cases.json`과 순서까지 같은지 스크립트로 확인했다.
- 답 있는 9케이스: `exact_numeric_period` 5개(`lg-period`, `lg-table`, `db-scan`, `db-table`, `posco-forecast`), `semantic` 4개(`old-miss`, `old-risk`, `lg-fact`, `posco-multi`).
- 답 없는 2케이스(`old-none`, `db-none`)는 `exact_numeric_period`로 표시했지만 retrieval 지표에서는 제외한다.
- 판단이 갈리는 케이스: `lg-fact`(기간 토큰이 있지만 근거 설명 요구라 semantic), `posco-multi`(이유와 값을 함께 요구하는 복합 질문, 이유를 먼저 요구해서 semantic).
- 유형별 분모가 4와 5라서 10단계 유형별 비교는 한 케이스가 20~25%p를 움직인다. 해석할 때 이 한계를 함께 적는다.

**test-v2 초안 (2026-11-25, 사용자 승인 전, 검색 실행 안 함)**
- 파일: `evals/drafts/test-v2-draft.json`. 4문서 13케이스, 모두 답 있음. `semantic` 6개(`cj-bio`, `sb-growth`, `sb-tp-cut`, `isu-margin`, `isu-bottleneck`, `hs-shock`), `exact_numeric_period` 7개(`cj-domestic`, `cj-2028-op`, `sb-4q-op`, `isu-backlog`, `isu-4q-op`, `hs-3q-op`, `hs-2027-op`). 케이스마다 근거 단위는 1개다.
- 작성 방법: PyMuPDF native 텍스트를 읽고 질문과 근거 문구를 만들었다. 근거 형식은 `pinned-gold.json`과 같다(literal_conditions 또는 table).
- 자동 확인: 문서 SHA-256 4개가 일치한다. 모든 근거 문구와 표 값(15개)이 공백 제거 기준으로 지정 페이지의 native 텍스트에 있고, 다른 페이지에는 없다. 이 확인은 원문 대조 승인을 대신하지 않는다.
- 작성 원칙:
  - 여러 문구가 한 청크에 다 들어 있어야 하는 단위는 2단계에서 매칭 한계가 확인됐다. 그래서 문구를 1~2개로 줄이고, 같은 문단 안의 문구만 골랐다.
  - 같은 값이 여러 페이지에 있는 사실은 피했다. 예를 들어 CJ제일제당 2027F 영업이익은 1쪽과 3쪽에 모두 있어서 3쪽에만 있는 2028F를 골랐다.
  - 원문에서 앞뒤가 맞지 않아 보이는 곳은 질문에 쓰지 않았다: CJ제일제당 1쪽 "연결 영업이익은 7천원 내외", 솔브레인 2쪽 "26F EPS"와 비고 "2027년 추정 EPS", 한세실업 1쪽 영업이익 추정치 하향인데 표시가 ▲인 것.
- 리뷰 때 볼 점:
  - `isu-4q-op`는 1쪽 본문 "영업이익 1,111억원"을 근거로 삼았다. 2쪽 표에도 같은 값이 다른 단위(`111`, 십억원)로 있지만 gold는 1쪽만 인정한다.
  - DB 저장 텍스트(`final_text`)는 OCR 결합 결과라 native 텍스트와 다를 수 있다. 업로드 뒤 문구 존재 여부를 다시 확인해야 한다. 이 확인은 검색이 아니라 텍스트 대조만 한다.

**test-v2 승인과 봉인 (2026-11-26)**
- 승인 방법: Claude가 PDF 뷰어로 문서별 원문을 열었다. 사용자(hs98012)가 채팅 질문 카드에서 케이스별 근거 문구, 페이지, 단위, 기간을 보고 승인 또는 반려를 골랐다. 결과는 초안의 `review`에 기록했다(reviewer, reviewed_at, checked_pages, method, note).
- 결과: **승인 13, 반려 0.** 조건부 이해를 note에 남긴 케이스는 3개다.
  - `isu-bottleneck`: 원인 문구만 gold다.
  - `isu-4q-op`: 1쪽만 인정한다.
  - `hs-2027-op`: 2쪽 73.9만 인정한다.
- 규모: 4문서, 답 있는 13케이스, 13단위. `exact_numeric_period` 7개, `semantic` 6개. 완료 조건의 목표 규모(2문서 이상, 8케이스 이상, 두 유형 포함)를 채웠다.
- 봉인 파일 (2026-11-26, 이후 수정 금지):
  - `evals/test-v2-cases.json` sha256 `3ea9fbec403dcbe14eafcfe570681facf79d8a4abb4aa8f46d5c1e91f84f8138`
  - `evals/test-v2-gold.json` sha256 `78509eb676c607f2e96af147032a89dc1b3f4ba147c9e447a0855a1c4f37f1b8`
  - 승인 기록이 담긴 `evals/drafts/test-v2-draft.json` sha256 `0b8c3e5532fdc6a1183dcd06d2c9bc7b8ad0682f1eed027fda68b71b9eb8d594`
- 형식: cases는 `measure_retrieval.py`가 읽는 필드(`id`, `company_name`, `published_at`, `question`)에 `query_type`, `filename`, `pdf_sha256`, `expected_pages`를 더했다. gold는 `{"units": [...]}`이며 `pinned-gold.json`과 같은 매칭 필드를 쓴다.
- 이 시점까지 test-v2로 검색을 실행한 적이 없다. test 문서 4개는 아직 DB에 업로드하지 않았다.

**dev 유형 확정 (2026-11-26, 사용자)**: 제안한 라벨을 그대로 유지한다(답 있는 9케이스 중 `exact_numeric_period` 5개, `semantic` 4개). `evals/query-types-dev.json`의 status를 `confirmed_by_user`로 바꿨고 sha256은 `0e7658490daf76a344919b4529fb17a01522deb130ec3c1caad1fec0824905de`이다.

**9단계 완료 (2026-11-26)**: 완료 조건 4개를 모두 채웠다. test셋 사용 규칙은 10단계 마지막 측정 전까지 계속 적용한다.

## 10단계. 재측정과 개선 1개

- [x] dev셋에서 4개 모드(`bm25`, `vector`, `hybrid_rrf`, `hybrid_rrf_with_promotion`)를 다시 측정한다. 전체 수치와 `query_type`별 수치(hit@1/3/5, unit_recall@5, MRR@5)를 표로 남긴다. `scripts/measure_retrieval.py`에 `--query-types <file>` 옵션을 추가하고 `backend/app/retrieval_metrics.py`의 `summarize`를 유형별로 재사용한다. 유형별 집계 함수는 테스트를 먼저 쓴다.
- [x] **개선 후보는 하나만 고른다**: (a) RRF 가중치 옵션(`backend/app/search.py`의 `reciprocal_rank_fusion`에 BM25/vector 가중치 키워드 추가, 기본값은 현재 동작) 또는 (b) 리랭커.
  - 측정 전에 선택 기준을 이 문서에 적는다. 예: dev MRR@5가 오르고 어느 유형에서도 hit@5가 떨어지지 않을 것.
  - 리랭커가 새 의존성이나 모델 다운로드를 요구하면 4단계 선례대로 사용자 승인을 먼저 받는다.
- [x] 고른 개선은 기본값을 바꾸지 않는 옵션으로만 추가한다. 기본 동작이 그대로인지는 기존 `test_hybrid_search.py` 통과로 확인한다. dev에서 가중치 등 설정값을 몇 개 시도했는지 모두 기록한다(과적합 위험 공개).
- [x] **test셋은 마지막에 한 번만 측정**한다. 대상은 기준선(`hybrid_rrf_with_promotion`)과 고른 개선 설정 두 개뿐이다. 결과를 본 뒤에는 설정을 바꾸지 않고, test 결과로 다시 튜닝하지 않는다.
- 5단계의 600/0 청킹 후보는 이번 개선 1개에 넣지 않는다(재임베딩 비용).

**완료 조건**
- dev 4모드 × 유형별 표가 실제 실행 결과로 채워져 있다(커밋, 해시, 실행 시각, 명령 포함).
- 측정 전에 적은 선택 기준, 선택 결과, 시도한 설정 수가 기록되어 있다.
- 기준선과 개선 설정의 test 1회 측정 결과가 기록되어 있고, 채택 여부와 이유, 케이스 수가 적다는 한계가 함께 적혀 있다.
- `./scripts/check.sh`가 통과한다.

기록: (2026-11-26, 진행 중)

**코드 변경 (유형별 집계)**
- `backend/app/retrieval_metrics.py`: `summarize_by_group(case_ranks, unit_ranks, groups)`를 추가했다. 기존 `summarize`를 라벨별로 다시 쓴다. 측정한 케이스에 라벨이 없으면 `ValueError`를 낸다.
- `backend/tests/test_retrieval_metrics.py`에 3개를 추가했다(라벨별 분리, 측정하지 않은 라벨 무시, 라벨 누락 거절). 구현 전 ImportError로 실패했고 구현 후 15 passed.
- `scripts/measure_retrieval.py`: `--query-types <file>` 옵션을 추가했다. 파일의 `dev_cases_sha256`이 현재 `audit-cases.json`과 다르면 실행을 멈춘다. 출력에는 `query_types_sha256`, `metrics_by_query_type_evidence`, `metrics_by_query_type_page_only`가 추가된다. 옵션이 없으면 기존 출력과 같다.
- `./scripts/check.sh` 통과: backend 749 passed, frontend 17 passed, lint, build.

**DB 준비**: 사용자가 Docker Desktop을 켰다. 멈춰 있던 `stock-brief-ai-postgres-1`을 `docker start`로 그대로 켰다(재생성·볼륨 변경 없음). `chunks`는 231행으로 5단계와 같다.
- 5단계의 md5 기준값(`2ba2e96d…`)은 계산식이 기록되지 않아 재현하지 못했다. 대신 아래 측정에서 4개 모드 모두 11개 질의의 retrieved chunk_id·순위·페이지가 3단계 결과와 완전히 같았다. 이것으로 검색 동작이 바뀌지 않았다고 판단한다.
- 새 기준선은 계산식과 함께 남긴다: `select md5(string_agg(id::text||char_start||char_end||content||coalesce(embedding::text,''), '|' order by id)) from chunks` = `6fbdf6c48d58785c7ce283abc5168239`.

**dev 측정 (4모드 × 유형별, 각 1회)**
- 실행 시각: 2026-11-25T15:17:04Z ~ 15:17:11Z(KST 11-26 00:17). 커밋 `28061c6`, dirty. cases sha `50874005…`, gold sha `bd6acaac…`, query_types sha `0e765849…`.
- 원본 출력: `evals/results/retrieval-metrics-20261126/dev-bytype-<mode>.json`
- 실행 명령: `.venv/bin/python scripts/measure_retrieval.py --mode <mode> --query-types evals/query-types-dev.json` (환경변수는 2단계와 같음)
- 전체 지표는 4모드 모두 3단계 표와 같다(같은 입력에서 재현).

| 모드 | 유형 | hit@1 | hit@3 | hit@5 | unit_recall@5 | MRR@5 | 페이지 MRR@5 |
|---|---|---:|---:|---:|---:|---:|---:|
| bm25 | exact (5케이스/7단위) | 3/5 | 3/5 | 3/5 | 4/7 | 0.600 | 0.800 |
| bm25 | semantic (4케이스/5단위) | 3/4 | 3/4 | 3/4 | 3/5 | 0.750 | 1.000 |
| vector | exact | 1/5 | 1/5 | 2/5 | 3/7 | 0.250 | 0.317 |
| vector | semantic | 3/4 | 4/4 | 4/4 | 4/5 | 0.833 | 1.000 |
| hybrid_rrf | exact | 1/5 | 2/5 | 3/5 | 4/7 | 0.317 | 0.517 |
| hybrid_rrf | semantic | 3/4 | 3/4 | 3/4 | 3/5 | 0.750 | 1.000 |
| hybrid_rrf_with_promotion | exact | 1/5 | 2/5 | 3/5 | 4/7 | 0.317 | 0.517 |
| hybrid_rrf_with_promotion | semantic | 4/4 | 4/4 | 4/4 | 4/5 | 1.000 | 1.000 |

(hit@1~MRR@5는 근거 일치 기준이다.)

- 질의 시간 중앙값/최대: bm25 0.010s/0.068s, vector 0.078s/0.144s, hybrid_rrf 0.093s/0.146s, +promotion 0.086s/1.927s. 최대값은 처음 실행한 모드(+promotion)의 첫 질의다.

**관찰 (dev 9케이스, 일반화 아님)**
- exact 질문에서는 BM25가 가장 좋았다(MRR@5 0.600). vector는 0.250, hybrid는 0.317이다. 차이는 `lg-period`(bm25 1위, hybrid 3위)와 `posco-forecast`(bm25 1위, vector 없음, hybrid 4위)에서 나온다. vector 순위가 낮으면 RRF가 BM25 1위를 끌어내린다.
- semantic 질문에서는 vector(0.833)와 +promotion(1.000)이 BM25(0.750)보다 좋았다. `posco-multi`는 bm25가 놓치고 vector 3위, +promotion 1위다.
- 유형별 분모가 4와 5라서 한 케이스가 hit 비율을 20~25%p 움직인다.

**개선 후보 선택 (2026-11-26, 사용자 승인, 후보 측정 전에 기록)**
- 후보: (a) RRF 가중치 옵션. 리랭커는 고르지 않는다. 이유는 두 가지다.
  - 위 관찰의 문제(vector 순위가 낮을 때 RRF가 BM25 1위를 희석)를 직접 겨냥한다.
  - 리랭커는 새 의존성 또는 모델 다운로드, 지연 측정이 필요해 마감 전 비용이 크다.
- 구현 원칙: BM25 가중치를 키워드 옵션으로만 추가하고 기본값(1:1)은 바꾸지 않는다. vector 가중치는 1로 고정한다. 적용 모드는 `hybrid_rrf_with_promotion`(기본 경로)이다.
- 시도할 설정(미리 고정): BM25 가중치 1.5, 2.0, 3.0. 이 3개 외에는 dev에서 시도하지 않는다.
- 채택 기준(근거 일치 지표):
  1. dev 전체 MRR@5가 기준선 0.620보다 높아야 한다.
  2. 유형별 hit@5가 떨어지지 않아야 한다(exact 3/5 이상, semantic 4/4).
  3. 기준을 만족하는 설정이 여럿이면 MRR@5가 가장 높은 것을 고르고, 같으면 더 작은 가중치를 고른다.
  4. 만족하는 설정이 없으면 채택하지 않고, test셋은 기준선만 측정한다.
- test셋 측정은 이 선택 뒤 한 번만 한다. 대상은 기준선과 선택한 설정이다.

**코드 변경 (RRF 가중치 옵션)**
- `backend/app/search.py`: `reciprocal_rank_fusion`에 키워드 `bm25_weight`(기본 1.0)를 추가했다. BM25 항만 곱한다. 0 이하이면 `ValueError`를 낸다. `hybrid_search`와 `rank_rows`는 이 값을 그대로 전달한다. 기본값이면 기존 동작과 같다.
- `scripts/measure_retrieval.py`: `--bm25-weight`(기본 1.0)를 추가했다. 출력 provenance에 `bm25_weight`가 들어간다.
- `test_hybrid_search.py`에 5개를 추가했다(BM25 항만 스케일, 기본값 동치, 0과 음수 거절, hybrid_search 전달). 구현 전 5개 실패, 구현 후 25 passed. 모의 교체 테스트(`test_blind_evaluation_adapter.py`)도 통과했다.
- `./scripts/check.sh` 통과: backend 754 passed, frontend 17 passed, lint, build.

**dev 측정 (`hybrid_rrf_with_promotion`, 각 1회, 2026-11-25T15:20:54Z ~ 15:21:00Z)**
- 원본 출력: `evals/results/retrieval-metrics-20261126/dev-rrfw-<weight>.json`
- 실행 명령: `.venv/bin/python scripts/measure_retrieval.py --mode hybrid_rrf_with_promotion --bm25-weight <w> --query-types evals/query-types-dev.json`
- 대조군 1.0은 11개 질의의 retrieved 목록이 위 기준선 측정과 완전히 같았다.
- dev에서 시도한 설정은 미리 정한 3개(1.5, 2.0, 3.0)뿐이다. 대조군 1.0은 선택 후보가 아니다.

| BM25 가중치 | hit@1 | hit@3 | hit@5 | unit_recall@5 | MRR@5 | exact hit@5 / MRR@5 | semantic hit@5 / MRR@5 | 페이지 MRR@5 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1.0 (기준선) | 5/9 | 6/9 | 7/9 | 8/12 | 0.620 | 3/5 / 0.317 | 4/4 / 1.000 | 0.731 |
| 1.5 | 5/9 | 7/9 | 7/9 | 8/12 | 0.648 | 3/5 / 0.367 | 4/4 / 1.000 | 0.759 |
| 2.0 | 7/9 | 7/9 | 7/9 | 8/12 | 0.778 | 3/5 / 0.600 | 4/4 / 1.000 | 0.889 |
| 3.0 | 7/9 | 7/9 | 7/9 | 8/12 | 0.778 | 3/5 / 0.600 | 4/4 / 1.000 | 0.889 |

- 바뀐 케이스는 exact 두 개다. `lg-period`는 3위에서 2위(1.5), 1위(2.0, 3.0)로, `posco-forecast`는 4위에서 3위(1.5), 1위(2.0, 3.0)로 올랐다. semantic 4케이스는 모든 가중치에서 1위를 유지했다. `lg-table`, `db-scan`은 여전히 5위 안에 없다.
- 질의 시간 중앙값은 0.079~0.099초로 기준선과 비슷하다.

**선택 결과 (미리 정한 기준 적용)**
- 1.5, 2.0, 3.0 모두 기준 1(MRR@5 > 0.620)과 기준 2(exact hit@5 3/5, semantic 4/4 유지)를 만족한다.
- MRR@5가 가장 높은 것은 2.0과 3.0(0.778)이고 같으므로 기준 3에 따라 **BM25 가중치 2.0**을 고른다.
- 이 개선은 두 케이스(`lg-period`, `posco-forecast`)에서만 나왔다. dev에서 고른 값이라 test 결과 전에는 개선이라고 주장하지 않는다. 기본값은 아직 바꾸지 않았다.

**test 문서 업로드 (2026-11-25T15:26:52Z ~ 16:18:11Z, 검색 실행 안 함)**
- 방법: `scripts/ingest_test_v2.py`를 새로 만들었다. 초안의 문서 메타데이터와 SHA-256을 확인한 뒤, API와 같은 `ingest_document`, `embed_document`를 현재 작업 트리 코드로 호스트에서 호출한다. 검색은 하지 않는다.
  - backend 컨테이너 이미지는 7주 전 빌드라 현재 코드가 아니어서 쓰지 않았다.
  - Paddle 구조 분석은 프로젝트의 `stock-brief-ai-ocr-worker-1`을 `docker start`로 그대로 켜서 사용했다(재빌드 없음, health: PP-StructureV3, korean_PP-OCRv5_mobile_rec, cpu).
  - 호스트 Tesseract에는 `kor` 언어 데이터가 없다. 4문서 18쪽 모두 `text_source=native`이고 `ocr_error`는 0건이라 Tesseract는 쓰이지 않았다.
- 실행 명령: `DATABASE_URL=… OLLAMA_BASE_URL=http://localhost:11434 PADDLE_STRUCTURE_URL=http://127.0.0.1:8090 .venv/bin/python scripts/ingest_test_v2.py`
- 원본 로그: `evals/results/retrieval-metrics-20261126/ingest-test-v2.jsonl`(stderr 비어 있음)
- 결과: 4문서 모두 `status=completed`, `embedding_status=completed`, 임베딩 실패 0건.

| 문서 | document_id | 쪽 | 청크 | 처리 시간 |
|---|---|---:|---:|---|
| CJ제일제당 | `22ecac33-0065-4da1-8896-1778a8630ce0` | 4 | 308 | 약 8분 |
| 솔브레인 | `d5096a24-b53c-4964-9b21-870818b332fb` | 4 | 50 | 약 7.5분 |
| 이수페타시스 | `15497e82-ca8a-477a-8c97-741b99634c68` | 4 | 858 | 약 20분 |
| 한세실업 | `3f7a19db-9b42-4360-b7e2-3bc9d03fd3b8` | 6 | 717 | 약 16분 |

- 같은 DB에 들어갔고 평가 문서 표시 컬럼은 없다. 측정은 케이스마다 `document_id` 필터로 해당 문서만 검색하므로 dev와 섞이지 않는다. 필터 없는 전체 검색에는 test 문서가 포함된다.
- **사용자 결정 (2026-11-26)**: test 문서 4개는 삭제하지 않고 DB에 그대로 둔다.
- **dev와 다른 점**: dev 4문서는 `page_extractions`가 없는 기존 업로드라 1200자 청킹(문서당 10~27개)이다. test 문서는 현재 코드의 fact-fusion 경로를 거쳐 승인된 `index_segments`만 청크가 되므로 청크가 훨씬 많고 짧다. 따라서 dev와 test의 수치 차이에는 검색 설정뿐 아니라 추출·청킹 경로 차이가 섞인다.

**gold 텍스트 대조 (검색 아님, 읽기 전용)**: 15개 문구·값 중 11개가 저장된 `final_text`와 같은 페이지의 청크 본문에 모두 있다. 나머지 4개는 다음과 같다.
- `sb-growth`: 저장된 `final_text`에 문구가 없다. 현재 추출이 1쪽 본문에 오른쪽 사이드바 값을 끼워 넣었다(예: "웨이퍼 투입량 52주 최고가(보통주) 501,000 원 증가와"). native 텍스트에는 문구가 있었다. 추출 단계의 읽기 순서 문제다.
- `hs-shock`: 두 문구가 페이지에는 있지만 한 청크에 같이 들어 있지 않다(청크가 짧다). 단위가 한 quote에 두 문구를 모두 요구하므로 이 청킹에서는 근거 일치가 불가능하다.
- `cj-2028-op`, `sb-4q-op`: 값이 페이지에는 있지만 어떤 청크 본문에도 없다. 표 단위라 검색 결과에 붙은 table fact로는 일치할 수 있다.
- 봉인 규칙에 따라 gold는 고치지 않는다. 이 4개는 측정에서 그대로 실패할 수 있으며, 결과를 해석할 때 이 사실을 함께 적는다.

**dev 재확인 (test 업로드 뒤, 2026-11-25T16:20:08Z)**: 기본 모드의 dev 11개 질의 retrieved 목록과 지표가 업로드 전 측정과 같았다(`dev-after-test-upload.json`).

**test 측정 (사용자 결정: 봉인 gold 그대로 실행, 1회)**
- 실행 시각: 1.0은 2026-11-25T16:20:21Z, 2.0은 16:24:30Z. 커밋 `28061c6`, dirty. cases sha `3ea9fbec…`, gold sha `78509eb6…`(봉인 값과 일치). 13개 질의 모두 vector 검색을 사용했다.
- 원본 출력: `evals/results/retrieval-metrics-20261126/test-v2-rrfw-<1.0|2.0>.json`
- 실행 명령: `.venv/bin/python scripts/measure_retrieval.py --mode hybrid_rrf_with_promotion --bm25-weight <w> --cases evals/test-v2-cases.json --gold evals/test-v2-gold.json`. 유형은 cases 파일의 `query_type`을 쓴다. 측정 스크립트에 `--cases`/`--gold`를 추가했고 기본값은 dev 파일이다.
- test로 시도한 설정은 이 2개뿐이고 각 1회만 실행했다.

| BM25 가중치 | 유형 | hit@1 | hit@3 | hit@5 | unit_recall@5 | MRR@5 | 페이지 hit@5 | 페이지 MRR@5 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| 1.0 | 전체 (13) | 1/13 | 6/13 | 7/13 | 7/13 | 0.237 | 12/13 | 0.731 |
| 2.0 | 전체 (13) | 2/13 | 5/13 | 7/13 | 7/13 | 0.282 | 12/13 | 0.710 |
| 1.0 | exact (7) | 1/7 | 3/7 | 4/7 | 4/7 | 0.298 | 6/7 | 0.595 |
| 2.0 | exact (7) | 2/7 | 3/7 | 4/7 | 4/7 | 0.393 | 6/7 | 0.576 |
| 1.0 | semantic (6) | 0/6 | 3/6 | 3/6 | 3/6 | 0.167 | 6/6 | 0.889 |
| 2.0 | semantic (6) | 0/6 | 2/6 | 3/6 | 3/6 | 0.153 | 6/6 | 0.867 |

(hit@1~MRR@5는 근거 일치 기준이다.)

- 케이스별 근거 순위(1.0 → 2.0):
  - 오른 케이스: `isu-backlog` 2→1, `isu-4q-op` 3→2.
  - 내려간 케이스: `cj-bio` 3→4.
  - 같은 케이스: `cj-domestic` 4, `isu-margin` 3, `isu-bottleneck` 3, `hs-2027-op` 1.
  - 두 설정 모두 5위 안에 없는 케이스: `cj-2028-op`, `sb-growth`, `sb-tp-cut`, `sb-4q-op`, `hs-3q-op`, `hs-shock`.
  - 페이지 기준으로는 `hs-3q-op`, `hs-shock`이 3위에서 5위로 내려갔다.
- 질의 시간: 중앙값 약 24초, 최대 약 30초(두 설정 비슷). dev 문서(0.1초 안팎)보다 훨씬 느리다. test 문서의 청크가 많아 요청마다 하는 BM25 재구성과 표·수치 후보 검증 비용이 커진 것으로 추정하지만, 프로파일링은 하지 않았다.

**채택 판단 (미리 정한 기준을 test에 그대로 적용)**
- 기준 1(MRR@5 상승): 0.237 → 0.282로 만족한다.
- 기준 2(유형별 hit@5 유지): exact 4/7 → 4/7, semantic 3/6 → 3/6으로 만족한다.
- 그러나 효과는 작고 섞여 있다. 오른 케이스 2개, 내려간 케이스 1개다. 전체 hit@3(6→5), semantic MRR@5(0.167→0.153), 페이지 MRR@5(0.731→0.710)는 떨어졌다. 13케이스에서 이 정도 차이는 우연과 구별할 수 없다.
- **결정**: BM25 가중치 2.0은 test에서도 사전 기준을 통과했다. 하지만 효과가 작아 기본값(1.0)은 바꾸지 않는다. `bm25_weight` 옵션과 권장 후보값 2.0만 기록으로 남긴다. 기본값 변경은 계획에 없던 일이며, 더 큰 평가셋이 생기면 다시 판단한다.
- 면접 설명 포인트:
  - dev에서 큰 개선(MRR 0.620 → 0.778)으로 보이던 것이 test에서는 0.237 → 0.282로 작아졌다. 9케이스 dev에서 고른 설정의 과적합 위험을 test 분리로 확인한 사례다.
  - test에서 페이지 hit@5는 12/13인데 근거 hit@5는 7/13이다. 맞는 페이지는 찾지만 근거 문장이 한 청크에 온전히 들어 있지 않다. 위 gold 텍스트 대조에서 본 추출·청킹 문제(사이드바 끼어듦, 짧은 청크)와 같은 방향이다.
- 한계: test 13케이스, 1회 측정이다. dev와 test는 업로드 경로(기존 1200자 청킹과 fact-fusion)가 달라 dev↔test 수치를 직접 비교해 일반화를 주장하지 않는다. 같은 test 안에서 1.0과 2.0을 비교한 것만 공정한 비교다.

**10단계 완료 (2026-11-26)**: 완료 조건 4개를 모두 채웠다. `./scripts/check.sh` 통과(backend 754 passed, frontend 17 passed, lint, build). API와 데이터 모델은 바꾸지 않았다(평가 전용 키워드 옵션만 추가). 그래서 `api-contract.md`, `acceptance.md`, `qa-rules.md`는 갱신하지 않았다.

## 11단계. BM25 인덱스 재사용 (시간이 남을 때만) (종료: 병목 아님, 미구현)

- [x] (미구현으로 종료, 아래 기록) `hybrid_search`/`rank_rows`가 요청마다 `BM25Okapi`를 새로 만드는 부분을 문서(또는 필터 조합) 단위 캐시로 바꾼다. 무효화 기준은 청크 집합(document_id + 청크 수/해시)이다. 검색 결과는 바뀌지 않아야 한다.
- [x] (캐시 미구현이라 전후 측정 없음, 병목 프로파일만 기록) 변경 전후 질의 지연을 같은 조건에서 측정한다(중앙값/최대, 첫 질의 분리). dev 지표와 질의별 순위가 같은지 확인한다.

**완료 조건**
- 캐시 적중·무효화 테스트가 있고 `./scripts/check.sh`가 통과한다.
- 전후 지연 수치와 dev 순위 동일 여부가 실행 결과로 기록되어 있다. 실행하지 못했으면 "시간 부족으로 미실행"이라고 적는다.

기록: (2026-11-26, 시작 전 중단. 사용자 요청으로 다음 세션에 이어서 진행)

**현재 상태**
- 코드 변경 없음. 측정 결과 없음.
- 첫 작업으로 test 질의 1개(`hs-3q-op`, 한세실업 717청크)를 cProfile로 프로파일링하려 했으나, 실행 중 사용자가 중단했다. 결과를 보지 않았고 기록할 수치도 없다. 남은 프로세스가 없음을 확인했다.

**다음 세션에서 할 일 (순서대로)**
1. 병목 확인: 지연의 대부분이 BM25 재구성인지 먼저 프로파일링으로 확인한다. 10단계 test에서 질의당 약 24초가 걸렸는데 원인은 확인되지 않았다(추정 후보: BM25 재구성, 표·수치 후보 검증 `verified_table_candidates`/`verified_numeric_candidates`, 행 조회). BM25가 병목이 아니면 캐시만으로 지연이 줄지 않으므로, 그 사실을 기록하고 범위를 사용자와 다시 정한다.
2. 프로파일링 대상 문서:
   - dev 문서는 질의당 0.1초 안팎이라 병목이 드러나지 않는다. 그래서 test 문서로 지연만 잰다.
   - 이는 검색 순위 튜닝이 아니며, 순위 설정은 10단계 결정에서 바꾸지 않는다.
   - test 문서로 측정을 다시 실행한다는 점은 사용자 확인을 받고 진행한다.
3. 캐시 테스트를 먼저 쓴다(적중, 청크 집합 변경 시 무효화). 그다음 구현한다.
4. 변경 전후 지연을 같은 조건으로 측정한다(중앙값/최대, 첫 질의 분리). dev와 test의 질의별 retrieved 목록이 같은지 확인한다.
5. `./scripts/check.sh` 통과 후 기록한다.

**참고**
- 프로파일링 스크립트는 세션 scratchpad에 있었다. 2026-11-26에 `scripts/profile_one.py`로 옮겼다. 9단계의 `check_gold_text.py`는 scratchpad가 정리돼 남아 있지 않아 옮기지 못했다.
- DB(`stock-brief-ai-postgres-1`)와 OCR worker(`stock-brief-ai-ocr-worker-1`)는 켜 둔 상태다. 다음 세션에서 꺼져 있으면 사용자에게 Docker Desktop 실행을 요청하고 `docker start`로 그대로 켠다.

**재개 (2026-11-26)**
- 사용자가 Docker Desktop을 켰다. `stock-brief-ai-postgres-1`을 `docker start`로 그대로 켰다. 검색에는 OCR worker가 필요 없어 켜지 않았다.
- dev 4문서 청크 fingerprint(위 10단계 기록의 계산식)는 231행, `6fbdf6c48d58785c7ce283abc5168239`로 기준값과 같다.
- 사용자 승인: 지연 측정에 test 문서를 쓴다. 순위 설정은 바꾸지 않는다.

**병목 확인 (cProfile, 읽기 전용, `hs-3q-op` 1회, 기본 설정)**
- 스크립트: `scripts/profile_one.py`(2026-11-26 scratchpad에서 옮김, 실행: `python scripts/profile_one.py <저장소 경로> <case id>`). `hybrid_search` 한 번을 cProfile로 감싼다. 프로파일러 오버헤드 때문에 전체 시간이 10단계 측정(약 24초)보다 길다.
- 전체 49.5~50.8초 중 `table_evidence.verified_table_candidates`가 47.1~47.2초(약 95%)다. 그 아래 대부분은 `extraction_provenance.validated_stored_facts`(46.7초)다. 이 함수는 저장된 표 fact를 요청마다 provenance에서 다시 유도하고 검증한다(`structured_cells.extract_cell_facts` 30.6초, `scope_binding.enrich` 17.8초 등).
- BM25 관련 비용: `rank_bm25` 생성과 `get_scores`는 프로파일 표에서 0.001초 단위 아래였다. 토큰화 0.002초, `retrieval_text` 0.019초다. 질의 임베딩 0.081초, `verified_numeric_candidates` 0.619초다.
- 원인: `verification_cache.memoized`는 요청 단위 캐시다(`request_verified`). 그래서 같은 문서를 다시 질의해도 매번 다시 검증한다. 주석에는 "Reuse a fingerprint inside one request only"라고 되어 있어, 요청마다 다시 검증하는 것이 의도된 설계로 보인다.
- **결론**: 이 경로에서 BM25 재구성은 병목이 아니다. BM25 인덱스를 캐시해도 줄어드는 시간은 질의당 수 밀리초 수준으로 예상된다(캐시를 구현해 재지는 않았다). 원래 계획(BM25 캐시)대로는 지연 개선 효과가 없다.

**결정 (2026-11-26, 사용자)**: 11단계는 BM25 캐시를 구현하지 않고 종료한다. 실제 병목인 표 fact 재검증을 요청 사이에서 캐시하는 일은 "요청마다 재검증" 설계를 바꾸고 운영 동작에도 영향이 있다. 그래서 마감 이후 별도 설계 과제로 남긴다. 완료 조건 중 캐시 테스트와 전후 지연 수치는 미구현이라 없다. 대신 병목 프로파일을 기록했다.

## 8단계. 면접용 아키텍처 문서

9·10단계 수치가 기록된 뒤 마지막에 진행한다(11단계는 진행했으면 포함한다).

- [x] `docs/architecture.md`를 작성한다: 파이프라인 다이어그램, 설계 결정(RRF k=60, exact scan, bge-m3, 검색 표현과 인용 분리, fail-closed 거절, dev/test 분리와 사람 승인 gold, 질문 유형별 비교), 알려진 한계.
- [x] 문서에 나오는 모든 수치는 이 플랜의 `기록:` 항목이나 기존 docs의 실행 기록과 연결한다.

**완료 조건**
- 출처 없는 수치가 문서에 없다.
- README에서 `docs/architecture.md`로 링크한다.

기록: (2026-11-26)

- `docs/architecture.md`를 작성했다. 내용은 Mermaid 파이프라인 다이어그램, 단계별 위치 표, 설계 결정 9개(이유와 대가), 평가(평가셋, 모드 비교, RRF 가중치 dev/test, 지연, 채택하지 않은 실험), 알려진 한계, 마감 이후 과제다.
- 수치 출처: 문서의 모든 수치 옆에 출처 단계를 괄호로 적었다. 문서에 쓴 수치 27개를 이 플랜에서 grep으로 찾아 모두 있음을 확인했다. sealed holdout v1 수치는 이 플랜 0단계가 옮겨 적은 `docs/sealed-holdout-v1-first-run-20261011.md`에서 왔다.
- README의 `## 구성` 목록에 `docs/architecture.md` 링크를 추가했다.
- `./scripts/check.sh` 통과: backend 754 passed, frontend 17 passed, lint, build.
- Mermaid 렌더링은 확인하지 않았다(GitHub 등 Mermaid를 지원하는 뷰어에서만 그림으로 보인다).

## 12단계. 검색 실패 진단 (코드 변경 없음)

6단계에서 검색 실패로 분류된 7건의 원인을 확인한다. 진단만 하고 검색·분류기 코드는 바꾸지 않는다.

- [x] 2026-08-10/08-14 질문 4건이 분석 후보 0개가 된 원인을 찾는다. 원시 검색 결과 수, 필터 조건, 청크·임베딩 적재 여부, 필터 단계별로 남는 개수를 확인한다.
- [x] topic 키워드 때문에 검색 실패로 분류된 3건이 실제로 맞는 근거를 찾았는지 인용문과 기대 페이지를 대조한다.

기록: (2026-11-26)

- 방법: scratchpad의 읽기 전용 스크립트(`SET TRANSACTION READ ONLY`, 마지막에 rollback)로 운영 로컬 DB(`localhost:5432`)에서 `collect_analysis_evidence`의 단계를 재현했다. 질의 임베딩은 Ollama `bge-m3`. 재현한 packet은 4건 모두 0개로 6단계 trace(`candidates: []`)와 같다. 저장소 파일은 이 기록 말고는 바꾸지 않았다.
- 구조 확인: 분석 후보는 `hybrid_search` 결과가 아니라 `document_candidates`(문서 전체 페이지를 문장 단위로 나눈 것)에서 나온다. 검색 결과는 정렬 점수로만 쓰인다. `hybrid_search`에는 점수 임계값이 없고 top_k 자르기만 있으며, 재순위(표·수치 승격)는 순서만 바꾼다.

**적재 상태**

| 문서 | 페이지 | 청크 | 임베딩 | 모델 | 임베딩 오류 |
|---|---|---|---|---|---|
| 2026-08-10 (`339509a7`) | 7 (OCR 6, native 1) | 28 | 28 | ollama/bge-m3/1024 | 0 |
| 2026-08-14 (`8fcb63b3`) | 9 (OCR 9) | 35 | 35 | ollama/bge-m3/1024 | 0 |

**단계별 남은 개수 (후보 0개 4건)**

| 케이스 | requirement | 검색 결과(질의 3개) | 기대 페이지 첫 순위(질의 0) | document_candidates | 품질 valid | positive/negative | focus 통과 | packet |
|---|---|---|---|---|---|---|---|---|
| 08-10 full-stack-positive | no_factual | 20/20/20 | p1 1위 | 38 | 35 | 2 | 0 | 0 |
| 08-10 foundry-loss-negative | no_factual | 20/20/20 | p1 1위 | 38 | 35 | 2 | 0 | 0 |
| 08-14 dram-hbm-pricing-positive | no_factual | 20/20/20 | p1 2위 | 51 | 40 | 4 | 0 | 0 |
| 08-14 foundry-loss-negative | no_factual | 20/20/20 | p3 8위 | 51 | 40 | 4 | 0 | 0 |

- 연도 검사(`missing_requested_years`)는 4건 모두 통과했다. 표 구조 경로(`structured`)는 두 문서 모두 `table_evidence`가 있는 span이 0개라 0이다.
- 결론: 검색이나 적재 문제가 아니다. 기대 근거 문장은 후보에 있다. 빠지는 곳은 `analysis_retrieval.py`의 두 필터다. (1) 관점 필터는 `analysis_perspective`가 positive/negative인 것만 남긴다. (2) focus-term 필터는 질문 토큰 중 하나가 인용문에 그대로 있어야 통과시킨다.
- 케이스별 원인:
  - 08-10 full-stack-positive: 기대 문장("…풀스택 제조 역량이다.", "…메모리+로직 결합 제품…턴키로 공급…기대 요인이다.")은 valid이지만 `economic_facts`가 fact를 찾지 못해 관점이 neutral이다. 그래서 관점 필터에서 빠진다. positive/negative로 남은 2개(p1 수주잔고 문장, p4 영업이익 표 행)에는 focus 단어가 없다.
  - 08-10 foundry-loss-negative: 기대 문장("비록 파운드리 사업은 대규모 투자 금액과…적자상태를 지속하고…")이 2단 레이아웃 OCR에서 옆 칸의 숫자·라벨(`seer) 90008`, `Bea enue 750`, `52주최저가`)과 섞였다. 그래서 `ocr_noise`로 제외됐고 관점도 ambiguous다(적자 지속 negative와 점유율 확대 positive가 함께 있음).
  - 08-14 dram-hbm-pricing-positive: 기대 문장("28년까지 DRAM 수급이 타이트할 것으로 추정되며, HBM 가격 인상 효과를 주도로 DRAM ASPS 상승세를…")은 valid이다. 하지만 `가격 인상`이 ambiguous/forecast fact로 판정돼 관점이 ambiguous가 되고, 관점 필터에서 빠진다.
  - 08-14 foundry-loss-negative: 기대 근거인 p3 `Foundry/LS` 행 2개(영업이익, 영업이익률)는 valid이고 negative라서 관점 필터를 통과한다. 하지만 required focus `[lsi, 부담, 부문, 수익성, 적자, 파운드리]` 중 어느 것도 인용문에 없다(원문 표기는 `Foundry/LS`). 그래서 focus 필터에서 빠진다.
  - focus 토큰에 조사·어미가 남는 경우도 확인했다: `실적에`, `주는`, `설명돼`, `보유한`, `전망이나`.
- 보조 관찰: `analysis_service`는 `retrieval_diagnostics`(`candidate_count`, `valid_count`)를 계산하지만 `_evaluation_trace`에 저장하지 않는다. 그래서 trace에는 빈 배열만 남는다. 이번 재현에서는 4건 모두 `candidate_count` 38/38/51/51, `valid_count` 0이었다.

**topic 키워드 실패 3건 대조**

| 케이스 | 기대(페이지 / topic) | 실제 인용(페이지) | 판정 |
|---|---|---|---|
| 2025-07-09 summary-positive | p1 / `하반기 개선\|밸류 갭 축소\|악재 해소` | p1 "3Q25 컨벤셔널 디램 가격 상승으로 인한 이익 개선이 극대화될 것으로 예상…", p1 "파운드리에서도 가동률 상승에 따라 점진적 적자 축소가 진행될 것으로 판단" | 맞는 근거. fixture notes의 조건("1페이지 기업 직접 연결 긍정 요인 최소 하나")을 충족한다. 키워드만 달라서 실패했다. 원문 "악재를 해소하고"도 공백 제거 후 `악재해소`와 일치하지 않는다 |
| 2025-07-09 improvement-outlook | p1 / `하반기 개선\|실적 모멘텀\|적자 축소` | p1 "3Q25 컨벤셔널 디램 가격 상승으로 인한 이익 개선이 극대화될 것으로 예상…" | 부분적으로 맞다. 같은 페이지의 하반기 이익 개선 전망이다. 더 직접적인 문장 "하반기 개선될 실적 모멘텀…"(neutral)과 "…적자 축소가 진행될 것으로 판단"(positive, focus `개선/전망이나/하반기` 불일치)은 위의 두 필터에서 빠졌다 |
| 2026-06-29 second-quarter-cost-burden | p1 negative / `성과급 충당금\|예상을 하회\|영업이익 전망` | positive 항목 1개만 있다. p1 "Micron의 실적과 Guidance를 감안할 때 영업이익률은 80%를 상회…수익성 급상승으로 귀결" | 실제 실패. negative 항목이 없고 인용은 타사 수익성이다. 기대 문장 2개("…성과급 충당금을 2분기에 모두 반영…12.2% 하회하는 81.3조원…", "…2026년 영업이익 전망을 기존 대비 3.9% 하향")는 valid이고 focus도 통과하지만 관점이 neutral이라 관점 필터에서 빠졌다 |

- 분류기 문제: `classify_failure_stage`는 trace 후보 인용문에 topic 키워드가 없으면 단계를 `retrieval_candidate_excluded`로 둔다. summary-positive는 후보·생성·검증 선택이 모두 기대 페이지의 맞는 근거였는데도 검색 실패로 셌다. 후보가 0개인 4건도 원인이 검색이 아니라 분석 필터인데 같은 단계로 묶인다.
- 정리(케이스별 주원인): 관점 필터 3건(08-10 full-stack, 08-14 dram, 06-29 cost-burden), focus 필터 1건(08-14 foundry), OCR 레이아웃 혼입 1건(08-10 foundry), 분류기 오분류 1건(summary-positive, 근거는 맞음), 부분 성공 1건(improvement-outlook, 근거는 맞지만 더 직접적인 문장은 관점·focus 필터에서 빠짐). 7건 중 검색(hybrid_search)이나 적재가 원인인 경우는 없다.
- 수정안(미실행, 사용자 결정 필요): 아래 순서로 제안한다. 이 fixture들은 6단계 "dev 기준"이므로 규칙을 이 문장들에 맞추면 dev 과적합이 된다. 개선 효과는 test셋에서 따로 확인해야 한다.
  1. trace에 `retrieval_diagnostics`와 필터별 탈락 사유를 남긴다(평가 전용, 동작 불변).
  2. 분류기에 `analysis_filter_excluded`(perspective/focus/quality) 단계를 추가하고 topic 키워드 검사와 단계 판정을 분리한다. topic 판정은 키워드 대신 승인된 gold 페이지·문장 범위로 하는 방식을 검토한다.
  3. focus 필터를 hard filter에서 정렬 가산점으로 낮추거나, 토큰의 조사·어미 처리와 영문·한글 별칭(파운드리↔Foundry, LSI↔LS)을 보강한다.
  4. 관점 필터: neutral/ambiguous라도 focus가 일치하는 문장은 packet에 넣고, 관점은 생성 결과를 기존 evidence 검증으로 확인하게 한다. 또는 `economic_facts` 규칙(가격 인상→ASP 상승, 충당금 반영·하회, 적자상태 지속)을 테스트와 함께 보강한다.
  5. OCR 2단 레이아웃 혼입은 수집 단계(열 분리) 과제로 따로 둔다.

**수정안 1·2 실행 (2026-11-26, 사용자 결정: 진단 개선만 먼저, 필터 동작은 바꾸지 않음)**
- 테스트를 먼저 추가하고 실패를 확인했다(새 테스트 10개 실패, 기존 85개 통과). 그 뒤 구현해 통과시켰다.
- 1번 trace 보강: `collect_analysis_evidence`는 diagnostics dict를 받았을 때만 다음을 기록한다.
  - `filter_exclusions`: span마다 `page_number`, `filter`(`quality`/`perspective`/`focus`), `reason`. 인용문은 넣지 않는다.
  - `filter_counts`, `required_focus_terms`
  - `early_exit`: `requirement_unsupported`, `requirement_unmatched`, `coverage_incomplete`, `missing_years`, `compound_pack_incomplete` 중 하나
- `analysis_service`는 이 값을 JSON으로 저장할 수 있게 바꿔 `_evaluation_trace.retrieval_diagnostics`에 넣는다. 집합은 정렬된 목록으로 바꾼다. 같은 입력에서 diagnostics를 넘길 때와 넘기지 않을 때 packet이 같은지 테스트로 확인했다.
- 2번 분류기: 단계 판정에서 topic 키워드를 뺐고, 기대 페이지와 관점만 본다. topic은 `evaluate_case`의 `topic` 검사에만 남는다.
  - 기대 페이지 후보가 없고 trace에 기대 페이지의 필터 제외나 `early_exit`가 있으면 `analysis_filter_excluded`로 판정하고 `filter_reasons`를 붙인다. 결과 묶음은 `analysis_filter`이다.
  - 진단 기록이 없는 trace는 기존처럼 `retrieval_candidate_excluded`로 판정한다.
  - 참고값으로 `topic_in_expected_page_candidates`를 남긴다.
- `scripts/measure_generation.py --rescore`는 이제 저장된 응답과 trace를 현재 `evaluate_case`로 다시 판정한다. fixture SHA-256이 `run.json`과 다르면 실행하지 않는다. 출력 이름은 `--rescore-name`으로 정하며(기본 `rescored`), 기존 파일은 덮어쓰지 않는다.

**6단계 저장 응답 재채점 (API·생성 재호출 없음)**
- 실행: `--rescore evals/results/generation-faithfulness-20261126 --rescore-name reclassified`, 2026-11-26T05:19:39Z. 기준 커밋 `52fbf2b`에 작업 트리 변경이 있는 상태였다. 출력은 `report-reclassified.json`/`summary-reclassified.md`이다. 같은 폴더의 기존 파일 8개는 SHA-256이 실행 전과 같다.

| 묶음 | 6단계 (rescored) | 재채점 (reclassified) |
|---|---|---|
| passed | 10 | 10 |
| retrieval | 7 | 5 |
| judged_mismatch | 0 | 2 |
| analysis_filter | 0 | 0 |

- 바뀐 케이스: 07-09 summary-positive와 improvement-outlook이 `retrieval_candidate_excluded`에서 `selected`로 바뀌었다. 실패 항목은 `topic`만 남아 `judged_mismatch`로 묶인다.
- 06-29 second-quarter-cost-burden은 `retrieval_wrong_perspective`로 바뀌었다. 기대 페이지 후보는 positive 1개뿐이다.
- 08-10·08-14 4건은 `retrieval_candidate_excluded` 그대로다. 6단계 trace에는 `retrieval_diagnostics`가 없어서(이번 변경 전에 저장됨) 필터 원인을 trace만으로 판정할 수 없다. 이 4건을 `analysis_filter_excluded`로 보려면 분석을 다시 실행해야 한다(생성 호출 포함). 이번에는 실행하지 않았다.
- pass/fail 판정, citation 유효율 16/16, 거절 지표(5/5, 잘못된 거절 4/12)는 6단계와 같다.
- `./scripts/check.sh` 통과 (2026-11-26): backend 779 passed, frontend 17 passed, lint, build.

**새 trace로 dev 생성 평가 재실행 (2026-11-26, 6단계와 같은 조건)**
- 조건: dev `evals/fixtures/` 17케이스, `LOCAL_ONLY`, fallback 꺼짐, 관측 provider/model `ollama/gemma3:4b`. 백엔드는 `.claude/launch.json`의 `rag-eval-backend-8001`로 띄웠다. fixture SHA-256은 6단계 `run.json`과 같다.
- 커밋 `ecc060a`, 작업 트리 깨끗함. 2026-11-26 07:23:55 ~ 07:29:05 UTC. 출력은 `evals/results/generation-faithfulness-20261126-diag/`이다. 6단계 폴더는 건드리지 않았다.
- 실행 중 문제: API 17건 수집(분석·trace 모두 저장)은 끝났지만, 마지막 DB citation 채점이 스크립트 셸에 `DATABASE_URL`이 없어 sqlite로 붙어 실패했다. API를 다시 부르지 않고 저장된 `cases.jsonl`을 PostgreSQL 읽기 전용 조회로 채점했다. `run.json`의 `scoring_note`에 남겼다.

| 묶음 | 6단계 재채점 (reclassified) | 새 trace |
|---|---|---|
| passed | 10 | 10 |
| retrieval | 5 | 1 |
| analysis_filter | 0 | 4 |
| judged_mismatch | 2 | 2 |

- 바뀐 것은 08-10·08-14 4건뿐이다(`retrieval_candidate_excluded` → `analysis_filter_excluded`). 나머지 13건의 결과 묶음과 실패 항목은 같다.
- citation 16/16 유효, insufficient 거절 5/5, 답변 가능 케이스 잘못된 거절 4/12. 6단계와 같다.
- 기대 페이지에서의 필터 제외 수(trace `filter_exclusions`, 기대 페이지만):

| 케이스 | 기대 페이지 | perspective | focus | quality |
|---|---|---|---|---|
| 08-10 full-stack-positive | 1 | neutral 20 | 1 | ocr_noise 1, contact_or_metadata 1 |
| 08-10 foundry-loss-negative | 1 | neutral 20 | 1 | ocr_noise 1, contact_or_metadata 1 |
| 08-14 dram-hbm-pricing-positive | 1 | neutral 13, ambiguous 1 | 2 | ocr_noise 1, boilerplate 1, contact_or_metadata 1 |
| 08-14 foundry-loss-negative | 3 | ambiguous 10 | 2 | 0 |

- 4건 모두 `early_exit`는 없다. 진단 단계에서 찾은 원인(관점 neutral/ambiguous, OCR 혼입, focus 표기 불일치)과 trace가 일치한다.

## 13단계. 분석 필터 수정 (수정안 3·4번) — 채택 기준 사전 등록

결과를 보기 전에 기준을 적는다(2026-11-26, 사용자 요청). 아래 기준을 모두 만족해야 기본 동작으로 채택한다. 기준은 결과를 본 뒤 바꾸지 않는다.

- [x] **측정 도구 먼저**: 생성 없이 gold 근거가 분석 packet(`collect_analysis_evidence` 결과)에 들어가는지 재는 읽기 전용 스크립트를 만든다. 집계 함수는 테스트를 먼저 쓴다. 필터 수정 전 커밋에서 dev 기준선을 측정해 기록한다.

**측정 도구 (2026-11-26)**
- `backend/app/packet_metrics.py`(판정·집계 순수 함수)와 `scripts/measure_analysis_packet.py`를 추가했다. 테스트 `tests/test_packet_metrics.py` 13개를 먼저 쓰고 모듈이 없어 실패하는 것을 확인한 뒤 구현했다.
- 스크립트는 `READ ONLY` 트랜잭션 안에서 `collect_analysis_evidence`만 호출한다. 생성은 부르지 않고, Ollama는 질문 임베딩에만 쓴다. 출력 폴더가 이미 있으면 실행하지 않는다. 입력 파일 SHA-256과 커밋을 기록한다.
- `--split test-v2`는 `--confirm-final` 없이는 실행되지 않는다. 결과 라벨에 "두 번째 사용"을 넣는다. 그 밖의 split 이름은 거부한다.
- DB가 PostgreSQL이 아니면 실행 전에 중단한다(`app.database.require_postgresql`). 같은 검사를 `measure_generation.py`의 시작(`--rescore` 포함, API 호출 전)에도 넣었다. `DATABASE_URL`을 빼고 두 스크립트를 실행해 출력 폴더 없이 중단되는 것을 확인했다.

**판정 단위 차이 (dev 포함률이 실제보다 높게 나올 수 있음)**
- dev fixture에는 gold 원문 조건이 없어서 **기대 페이지 단위**로 판정한다. 기대 페이지에 packet span이 하나라도 있으면 포함으로 센다. 그 span이 질문의 근거 문장이 아니어도 포함이다.
- test-v2는 **gold 단위**로 판정한다. 같은 페이지 span이 gold의 `literal_conditions`를 모두 담아야 포함이다.
- 따라서 dev 포함률은 같은 조건의 gold 단위 수치보다 높게 나올 수 있고, 두 수치를 직접 비교하지 않는다. 보조 지표로 dev에 "기대 페이지 + 기대 관점 일치"를 함께 적는다.

**dev 기준선 (필터 수정 전)**
- 실행: `scripts/measure_analysis_packet.py --split dev`, 2026-11-26 07:36:04 ~ 07:36:18 UTC. 기준 커밋 `ecc060a`이고, 측정 도구 파일이 커밋 전이라 worktree_dirty=true였다. 필터·분석 코드는 `ecc060a`와 같다. embedding `ollama/bge-m3/1024`, top_k=10(분석 요청 기본값). 출력은 `evals/results/analysis-packet-dev-20261126/`.

| 지표 | 값 |
|---|---|
| 답변 가능 케이스 기대 페이지 포함 | 8/12 |
| 기대 페이지 + 기대 관점 일치 | 7/12 |
| packet이 빈 답변 가능 케이스 | 4 (08-10 2건, 08-14 2건) |
| insufficient 케이스 packet 크기 | 5건 모두 0 |

- 관점 불일치 1건은 06-29 second-quarter-cost-burden이다. 기대 페이지 span이 positive 1개뿐이다. 생성 평가의 `retrieval_wrong_perspective`와 일치한다.

**08-10 foundry-loss-negative는 필터 수정 대상이 아니다**
- 12단계 진단에서 이 케이스의 기대 근거는 OCR 2단 레이아웃이 섞여 `ocr_noise`로 빠졌다. 원인은 수집 단계(열 분리)이고, 관점·focus 필터를 고쳐도 올바른 근거 문장이 생기지 않는다.
- 그래서 필터 수정(3·4번)으로 기대할 수 있는 최대 개선은 packet이 빈 4건 중 **3건**(08-10 full-stack, 08-14 dram, 08-14 foundry)이다. dev 기대 페이지 포함 상한은 11/12이다. 08-10 foundry가 필터 수정 뒤 포함으로 바뀌면 OCR 잡음 문장이 통과한 것인지 먼저 확인한다(과허용 의심).
- `./scripts/check.sh` 통과 (2026-11-26): backend 792 passed, frontend 17 passed, lint, build.
- [x] **dev 개발**: 수정은 dev 생성 fixture(17건)와 dev 검색셋에서만 한다. 시도한 필터 변형 수와 각 결과를 모두 기록한다(과적합 위험 공개).

**채택 기준 (모두 충족)**
1. **packet 근거 포함률 증가**: dev 답변 가능 12케이스에서 기대 페이지 근거가 packet에 들어간 케이스 비율이 기준선보다 높다. 기준선에서 포함되던 케이스가 빠지면 안 된다.
2. **insufficient 거절 유지**: dev 생성 평가(6단계와 같은 조건)에서 insufficient 5/5를 올바르게 거절한다.
3. **citation 유효율 유지**: 같은 생성 평가에서 모든 citation이 유효하다(rate 1.0, 원문 span 검증).
4. **회귀 없음**: 6단계 통과 10건 중 실패로 바뀌는 케이스가 없다. 답변 가능 케이스 잘못된 거절 수(현재 4/12)는 늘지 않는다.
5. **test-v2 최종 확인**: dev에서 1~4를 충족한 설정 하나만 test-v2로 한 번 확인한다. 대상은 수정 전 기준선 커밋과 채택 후보 두 개이며, 지표는 gold unit의 packet 포함률이다. 기준은 "후보가 기준선보다 낮지 않다"이다. 결과를 본 뒤 설정을 바꾸지 않고, test-v2 결과로 다시 튜닝하지 않는다.

**test-v2 사용 기록 규칙**
- 이번 측정은 test-v2의 **두 번째 사용**이다. 첫 사용은 10단계 검색 지표 측정(BM25 가중치 1.0/2.0)이다. 결과 표와 문서에 이 사실을 함께 적는다.
- test-v2에는 insufficient 케이스가 없으므로, 완화로 엉뚱한 근거가 통과하는지(과허용)는 test-v2로 판정하지 않는다. 기준 2와 dev 결과로만 본다. 이 한계를 결과와 함께 공개한다.
- `sealed-holdout-v1`은 재실행·재채점하지 않는다(`acceptance.md:211`, `:222`). `holdout-v1/` 폴더 PDF는 dev와 겹쳐 사용하지 않는다(9단계 판정).

### 13단계 관점 변형 기록 (dev 전용, focus 필터·test-v2 미사용)

**수정 전 확인: 관점을 뒤 단계에서 다시 확인하는가 (2026-11-26)**
- 확인한다. 관점 필터를 그냥 완화해 neutral/ambiguous span을 packet에 넣어도 최종 출력에는 들어갈 수 없다.
  - `analysis_service.analyze_document`의 `validated_items`는 생성 결과의 evidence ID가 `perspective_ids[perspective]` 안에 있을 때만 받는다. 이 집합은 `analysis_perspective`가 positive/negative인 span으로만 만든다.
  - `evidence_facts.grounded_card`는 `candidate["analysis_perspective"] == perspective`이고, 같은 polarity의 fact가 있으며 `fact_title`이 만들어질 때만 카드를 만든다. 일반 요약 질문 fallback(`_grounded_polarity_fallback`)도 같은 함수를 쓴다.
- 08-10·08-14 기대 페이지의 neutral/ambiguous span을 읽기 전용으로 분해했다(`document_candidates`).
  - neutral은 모두 fact가 0개다.
  - ambiguous는 모두 fact 자체의 polarity가 ambiguous다. 방향이 섞인 span은 없었다.
  - 따라서 순수 완화는 packet 지표만 올리고 답변은 바꾸지 못한다. 대신 관점이 확인되지 않은 문장이 생성 프롬프트에 들어간다. 지표 부풀리기라 시도하지 않았다(변형 0, 미실행).
- 결론: 바꿀 곳은 필터가 아니라 관점 **부여**(`economic_facts`)다. 부여된 관점은 위 두 검증을 그대로 거친다.

**변형 목록**
- 변형 0 (순수 필터 완화): 위 근거로 미실행.
- 변형 A (시도): 문맥 지표 `가격`의 판매가 문맥에 `ASP`를 추가한다. 같은 절에 원재료/매입/원가가 있으면 적용하지 않는다. 대상은 08-14 dram의 "HBM 가격 인상 … DRAM ASP(S) 상승세" 문장이다.
- 변형 B (제안만, 미실행): 정성적 경쟁력 문장(08-10 full-stack "핵심 경쟁력은 … 풀스택 제조 역량이다")에 관점을 부여한다. 이 문장에는 지표·방향 표현이 없어, 보수적 fact 규칙으로는 잡을 수 없다. 새 fact 유형이 필요하다. 문장 앞부분에 OCR 잡음("MKT EPS 성장률(2685.80 …")이 섞여 있어 citation 품질 위험도 있다.
- **시도한 변형 수: 1 (A)**

**변형 A 결과**
- 테스트 먼저: `test_price_increase_with_asp_context_is_selling_price`가 `ambiguous`로 실패하는 것을 확인했다. `test_price_with_asp_and_cost_context_stays_cost`는 기존 동작을 고정하는 가드라 처음부터 통과한다. 구현 뒤 backend 794 passed.
- 관찰: 구현 전 전체 실행 1회에서 `test_provider_consent.py::test_stream_all_modes_share_grounding_and_citations[LOCAL_ONLY-False-ollama]`가 한 번 실패했다. 이후 전체 실행과 단독 3회에서는 재현되지 않았다. 원인은 확인하지 않았다.
- 과적합 공개: 실제 문장은 OCR로 `ASPS`라 `ASP` 지표 자체로는 잡히지 않는다. 변형 A의 문맥 검사는 단어 경계 없이 `ASP`를 찾기 때문에 이 문장에 적용된다. 깨끗한 문장이면 `ASP 상승`이 따로 positive fact가 된다.
- packet 측정: 커밋 `79699a8`에 변형 A가 커밋 전 상태(worktree_dirty=true)로 실행했다. 2026-11-26. 출력 `evals/results/analysis-packet-dev-20261126-varA/`.

| 지표 | 기준선 | 변형 A |
|---|---|---|
| 답변 가능 기대 페이지 포함 | 8/12 | 9/12 |
| 기대 페이지 + 관점 일치 | 7/12 | 8/12 |
| packet이 빈 답변 가능 케이스 | 4 | 3 |
| insufficient packet 크기 | 0,0,0,0,0 | 0,0,0,0,0 |

- 바뀐 케이스는 08-14 dram뿐이다(packet 0 → 1). 기준선 포함 8건은 모두 유지됐고, 다른 케이스의 packet 크기도 같다.
- 생성 평가: 6단계와 같은 조건(dev 17, `LOCAL_ONLY`, fallback 꺼짐, 관측 `ollama/gemma3:4b`, `rag-eval-backend-8001`). 커밋 `79699a8` + 변형 A(worktree_dirty=true). 2026-11-26 07:45:16 ~ 07:57:08 UTC. 출력 `evals/results/generation-faithfulness-20261126-varA/`.

| 지표 | 새 trace 기준선 (-diag) | 변형 A |
|---|---|---|
| passed | 10 | 11 |
| analysis_filter | 4 | 3 |
| retrieval / judged_mismatch | 1 / 2 | 1 / 2 |
| citation 유효 | 16/16 | 17/17 |
| insufficient 거절 | 5/5 | 5/5 |
| 답변 가능 잘못된 거절 | 4/12 | 3/12 |

- 바뀐 케이스는 08-14 dram-hbm-pricing-positive뿐이다(`analysis_filter_excluded` → passed). 출력 항목은 positive "HBM 가격 인상 전망" 1개다. citation은 p1 원문 문장이고, 전망 표시가 유지됐다. 나머지 16건은 결과와 실패 항목이 같다.
- 채택 기준 대조: 1 충족(8→9, 손실 없음), 2 충족(5/5), 3 충족(rate 1.0), 4 충족(회귀 0, 잘못된 거절 4→3). 기준 5(test-v2 최종 확인)는 아직 실행하지 않았다.
- `./scripts/check.sh` 통과 (2026-11-26, 변형 A 적용 상태): backend 794 passed, frontend 17 passed, lint, build.

**변형 A 채택과 일반화 보강 (2026-11-26, 사용자 결정: A 채택, B 미시도)**
- 일반화 테스트를 먼저 추가했다.
  - 하락 방향: "가격 인하 … ASP 하락", "가격 하락 … ASPs 약세"가 negative로 나온다. 처음부터 통과했다.
  - 복수형: "ASPs"를 판매가 문맥으로 본다. 처음부터 통과했다.
  - 다른 영문 단어 속 ASP: ASPECT, WASP, GASPED 3건이 실패했다. 단어 경계 없는 검사 때문에 판매가 문맥으로 잘못 적용되고 있었다.
- 보강: 문맥 검사를 `(?<![A-Za-z])ASPs?(?![A-Za-z])`(대소문자 무시)로 바꿨다. 복수형 `ASPs`와 OCR 표기 `ASPS`는 계속 잡히고, 다른 단어 속 ASP는 제외된다. 구현 뒤 backend 800 passed.
- 동작이 바뀌었으므로 dev packet을 다시 측정했다. 출력 `evals/results/analysis-packet-dev-20261126-varA2/`. 케이스별 포함 여부, 관점 일치, packet 크기와 페이지가 변형 A 1차 측정과 모두 같다(9/12, 8/12, insufficient 모두 0). packet이 같으므로 생성 평가는 다시 돌리지 않았다.
- [x] **dev 개발**: 관점 쪽 변형 A 채택. 시도한 변형 1개(A), 미실행 2개(0, B).

### 별도 항목: `test_provider_consent` 간헐 실패 (2026-11-26 테스트 수정)
- [x] `tests/test_provider_consent.py::test_stream_all_modes_share_grounding_and_citations[LOCAL_ONLY-False-ollama]`가 2026-11-26 전체 backend 실행 1회에서 실패했다. 변형 A 코드가 아직 적용되지 않은 시점이었다.
- 그 뒤 전체 실행 여러 번과 단독 실행 3회에서는 재현되지 않았다. 실패 출력은 저장하지 않았고 원인은 확인하지 않았다.
- 다음에 재현되면 실패 출력 전체를 저장하고, 실행 순서·타이밍 의존(공유 상태, 스트리밍 이벤트 순서) 여부부터 확인한다. 사용자 결정으로 지금은 고치지 않는다.
- `./scripts/check.sh` 통과 (2026-11-26, 경계 보강 후): backend 800 passed, frontend 17 passed, lint, build.
- 2026-11-26 원인 확인과 수정(사용자 요청):
  - 실패 지점: `assert '999' not in json.dumps({k: result[k] for k in ['summary', 'positives', 'negatives', 'citations']})`. 생성기가 근거 없는 "999억원"을 냈을 때 그 숫자가 사용자 화면 문장에 남지 않는지 보는 검사다.
  - 원인(테스트 쪽): 검사 대상 JSON에 무작위 `uuid4` chunk ID가 `evidence_chunk_ids`, `chunk_id`, `source_chunk_id`, `source_chunk_ids` 네 필드로 들어간다. ID 문자열에 `999`가 있으면 문장과 관계없이 실패한다. 이 네 필드 외에 무작위 값은 없다(문서 날짜·파일명·해시는 고정). `uuid4` 100만 개 모의 실험에서 `999` 포함 비율은 0.554%였고, 3개 parametrize를 모두 도는 check.sh 1회 기준 실패 확률은 약 1.65%다.
  - 재현(RED): chunk ID를 `00000000-0000-4000-8000-000000000999`로 고정하는 parametrize(`id-with-999`)를 추가했다. 수정 전 3개 모드 모두 이 assertion에서 실패했고 `random-id` 3개는 통과했다. 실패 시 `999`가 나온 위치는 ID 필드뿐이었다. summary("보고서는 매출 전년 대비 증가를 긍정 요인으로 언급합니다.")와 reason은 원문 근거로 다시 쓰여 "999억원"이 없었다. 따라서 제품 코드 문제는 아니다.
  - 두 건의 판단: 181행(EXTERNAL_WITH_CONSENT-gemini)은 실패 assertion이 이 검사로 기록돼 있어 같은 원인으로 확인된다. 891행·이 항목(LOCAL_ONLY-ollama)은 실패 출력을 저장하지 않아 assertion을 확인할 수 없다. 같은 검사를 같은 무작위 ID로 돌리고, 고정 ID로 LOCAL_ONLY도 똑같이 실패하므로 같은 원인일 가능성이 높다고 추정한다. 다른 원인(공유 상태·이벤트 순서)의 증거는 찾지 못했다.
  - 수정: 테스트만 바꿨다. 검사 전에 ID 필드 네 개를 빼는 `_without_ids`를 거친다. 문장 필드는 그대로 검사하므로 "999"가 문장에 남으면 계속 실패한다.
  - 확인: 수정 후 6개 parametrize 모두 통과했다. `test_provider_consent.py` 전체(25개)를 50회 연속 실행해 50/50 통과했다. 수정 전 기대 실패 수가 50회에 약 0.8회라 반복 실행만으로는 근거가 약하고, 고정 ID 테스트가 결정적 근거다. `./scripts/check.sh` 통과: backend 812 passed(추가 3), frontend 17 passed, lint, build.
  - push 전 보강(사용자 요청): ID 제외가 문장 검사를 약하게 만들지 않는지 지키는 `test_ungrounded_number_check_still_sees_visible_text`를 추가했다. ID에 999가 있는 상태에서 summary, reason, citation `display_quote` 중 하나에 "999억원"이 남도록 monkeypatch하고 검사가 이를 잡는지 확인한다(3개). 검사 식은 `_shows_ungrounded_number`로 묶어 기존 테스트와 같이 쓴다. 이 테스트가 실제로 잡는지 보려고 `ID_FIELDS`에 `summary`, `reason`, `display_quote`를 임시로 넣어 3개 모두 실패하는 것을 확인한 뒤 되돌렸다. 파일 전체(28개) 50회 연속 50/50 통과. `./scripts/check.sh` 통과: backend 815 passed, frontend 17 passed, lint, build.

### 13단계 focus 변형 기록 (dev 전용, test-v2 미사용)

**원인 확인 (2026-11-26, 읽기 전용)**
- focus 필터(`collect_analysis_evidence`)는 질문의 필수 단어 중 **하나라도** span 원문에 그대로(부분 문자열) 있으면 통과시킨다. 필수 단어는 `question_focus_terms`(조사 13개 제거, 불용어 제외)에서 회사명 토큰과 `GENERIC_FOCUS_TERMS`를 뺀 것이다.
- **조사·어미가 남은 단어**(`실적에`, `주는`, `보유한`, `설명돼`, `밑돈`, `확인되`, `전망이나`, `언급한`)가 실제로 생긴다. 원인은 다음 셋이다.
  - 조사 목록에 `에`, `한`, `돼`, `이나` 등이 없다.
  - 길이 조건(`len(token) > len(suffix) + 1`)에 걸리면 조사를 떼지 않는다(`주는`).
  - 불용어에 `설명해줘`는 있지만 `설명돼`는 없다.
  - 다만 하나만 맞아도 되는 규칙이라 이 단어들은 span을 막지 못한다. dev 17케이스의 packet span 중 이런 단어만으로 통과한 span도 없었다. 그래서 0개 후보의 원인은 아니다.
- **영문 표기 불일치**가 실제 원인이다. 08-14 foundry-loss의 기대 근거(p3 표 행)는 행 라벨이 `Foundry/LS`이다. 필수 단어는 `파운드리`, `lsi`, `부담`, `부문`, `수익성`, `적자`이고, 이 중 어느 것도 원문에 없다. `LSI`/`LS` 차이가 원문 표기인지 OCR 손실인지는 확인하지 않았다.
- 저장소에는 이미 표 라벨용 음역 표(`citation_display._label_matches_hint`의 `foundry↔파운드리`, `dram↔디램`, `nand↔낸드`)가 있다.

**변형 목록**
- 변형 F1 (시도): focus 일치에 기존 음역 표 3쌍을 양방향으로 쓴다. 영문 쪽은 글자 경계를 요구한다(Ferdinand 속 nand 제외). 표를 `citation_display.TRANSLITERATION_ALIASES` 상수로 올려 두 곳이 같이 쓴다. 새 항목은 추가하지 않았다.
- 변형 F2 (제안만, 미실행): 조사·어미 정리. dev 영향이 없을 것으로 보이며, 0개 후보를 고치지 못한다.
- 변형 F3 (제안만, 비추천): 검색 상위 순위 chunk이면 focus를 통과시키는 의미 기반 보완. `hybrid_search`에는 점수 임계값이 없어 근거 부족 질문에서도 상위 결과가 항상 생긴다. insufficient packet이 늘어날 위험이 크다.
- **시도한 focus 변형 수: 1 (F1)**

**변형 F1 결과**
- 테스트 먼저: 3개를 추가했다(한→영, 영→한, 글자 경계).
  - 처음 쓴 영→한 테스트는 질문의 `증가`가 두 span에 모두 걸려 잘못 설계돼 있었다. 질문을 `DRAM 수요를 설명해줘.`로 좁혔다.
  - 3개 모두 올바른 이유로 실패하는 것을 확인한 뒤 구현했다. backend 803 passed.
- dev packet (`evals/results/analysis-packet-dev-20261126-focusF1/`, 커밋 `71b1ecf` + F1, worktree_dirty=true):

| 지표 | 관점 A 적용 후 | F1 |
|---|---|---|
| 답변 가능 기대 페이지 포함 | 9/12 | 10/12 |
| 기대 페이지 + 관점 일치 | 8/12 | 9/12 |
| packet이 빈 답변 가능 케이스 | 3 | 0 |
| insufficient packet 크기 | 0,0,0,0,0 | 0,0,0,0,0 |

- 바뀐 케이스는 3건이다.
  - 08-14 foundry-loss: p3 `Foundry/LS` 영업이익·영업이익률 음수 행 2개가 들어왔다. 기대 근거다.
  - 08-10 foundry-loss, 08-10 full-stack: p4의 `Foundry/LS` 영업이익 음수 표 행 1개가 들어왔다. fixture 기대 페이지(p1)가 아니다. 결과를 본 뒤 fixture를 고치지 않았다.
- 생성 평가 (6단계와 같은 조건, `evals/results/generation-faithfulness-20261126-focusF1/`, 2026-11-26 08:19:50 ~ 08:26:57 UTC, 관측 `ollama/gemma3:4b`):

| 지표 | 관점 A 적용 후 | F1 |
|---|---|---|
| passed | 11 | 12 |
| analysis_filter | 3 | 2 |
| retrieval / judged_mismatch | 1 / 2 | 1 / 2 |
| citation 유효 | 17/17 | 21/21 |
| insufficient 거절 | 5/5 | 5/5 |
| 답변 가능 잘못된 거절 | 3/12 | 0/12, 단 1건(08-10 full-stack)은 질문과 관점이 다른 답변 |

- 08-14 foundry-loss: passed. negative "Foundry/LS 영업이익 음수", "Foundry/LS 영업이익률 음수", p3 citation 2개.
- 08-10 foundry-loss: 실패 항목이 4개에서 `expected_page`, `topic` 2개로 줄었다. p4 표 행으로 파운드리 영업적자를 답했다. 내용은 질문에 맞지만 fixture 기대 페이지는 p1이다.
- **주의(08-10 full-stack)**: 결과 묶음과 실패 항목은 같다(analysis_filter, polarity/citation/expected_page/topic). 하지만 이전에는 거절했고, 지금은 긍정 요인 질문에 negative 항목 하나("Foundry/LS 영업이익 음수", p4)만 답한다. 근거는 원문 검증을 통과했고 "주의할 요인"으로 표시되지만, 질문이 요청한 관점은 아니다. 잘못된 거절 0/12, 단 1건(08-10 full-stack)은 질문과 관점이 다른 답변이다. 기준 4(통과 케이스 회귀)에는 걸리지 않는다.
- 채택 기준 대조: 1 충족(9→10, 손실 없음), 2 충족(5/5), 3 충족(21/21), 4 충족(통과 11건 중 실패 전환 0, 잘못된 거절 3/12 → 0/12, 단 1건(08-10 full-stack)은 질문과 관점이 다른 답변). 위 주의 1건은 기준 밖 관찰로 남긴다. 기준 5(test-v2)는 관점·focus 최종 설정에서 한 번만 실행할 예정이며 아직 실행하지 않았다.
- `./scripts/check.sh` 통과 (2026-11-26, F1 적용 상태): backend 803 passed, frontend 17 passed, lint, build.
- [x] **dev 개발 (focus)**: F1 채택 (2026-11-26, 사용자 결정). 시도한 focus 변형 1개(F1), 미실행 2개(F2, F3).

**08-10 full-stack 검토 (2026-11-26, 코드 수정 없음)**
- 저장 응답(`generation-faithfulness-20261126-focusF1/cases.jsonl`):
  - `analysis_status=completed`, positives 0개, negatives 1개("Foundry/LS 영업이익 음수", p4 표 citation).
  - summary "보고서는 Foundry/LS 영업이익 음수를 주의할 요인으로 제시합니다."
  - `positive_empty_state` "확인된 호재 근거가 없습니다.", `insufficient_evidence_note` "근거가 부족해 추가 항목을 제시하지 않았습니다."
- 화면(`frontend/app/analysis-view.tsx`의 `AnalysisResultView` 기준, 실제 렌더 캡처는 안 함): "분석 완료 · 로컬 분석 사용" → 핵심 요약(위 summary) → 호재 칸 "확인된 호재 근거가 없습니다." → 악재 칸 카드와 표 근거 → 노란 안내 → 면책 순으로 표시된다.
- "질문한 긍정 요인은 확인되지 않았다"처럼 질문 관점을 기준으로 한 안내는 없다. 호재 칸의 문구는 질문과 무관하게 positives가 비면 항상 나오는 일반 문구다. 노란 안내는 positives나 negatives가 3개 미만이면 항상 붙는다.
- 원인: 서비스는 질문이 요구한 관점을 모른다.
  - `validated_items`는 positives/negatives를 각각 검증해 둘 다 남긴다.
  - `status`는 항목이 하나라도 있으면 completed다.
  - summary는 남은 항목 제목으로 정해진 문장을 만든다(생성 모델의 summary는 쓰지 않음).
  - `_empty_state`는 관점별 항목 유무만 본다.
- 다음 단계 지표 제안: 생성 평가에 "답변 관점 불일치 수"를 추가한다. 정의는 기대 관점이 positive/negative인 답변 가능 케이스 중, 항목이 있지만 기대 관점 항목이 0개인 케이스 수다. 잘못된 거절과 따로 보고한다. 미구현.

**답변 관점 불일치 지표 (2026-11-26 구현)**
- 정의: 기대 관점이 positive/negative인 답변 가능 케이스 중 항목은 있으나 기대 관점 항목이 0개인 케이스 수. 기대·반대 관점 항목이 함께 있는 답변(혼합)은 서비스 설계상 정상이라 불일치로 세지 않고 따로 센다. 거절(항목 0개)은 불일치가 아니라 잘못된 거절로 센다.
- `app.generation_metrics.perspective_outcome`과 `summarize_generation`의 `perspective` 블록으로 추가했다. 테스트 6개를 먼저 쓰고 import 실패를 확인한 뒤 구현했다. `measure_generation.py`는 케이스별 `perspective`와 summary.md 한 줄을 남긴다.
- 저장 응답 재계산: `--rescore <폴더> --rescore-name perspective`, 2026-11-26 08:48 UTC, API·생성 재호출 없음. 출력은 각 폴더의 `report-perspective.json`/`summary-perspective.md`이다. 세 폴더의 기존 파일은 SHA-256이 실행 전과 같다. outcome·citation·거절 지표는 원래 report와 같다.

| 실행 | passed | 잘못된 거절 | 관점 불일치 | 불일치 케이스 | 혼합 |
|---|---|---|---|---|---|
| 새 trace 기준선 (-diag) | 10 | 4/12 | 1/12 | 06-29 second-quarter-cost-burden | 4 |
| 관점 변형 A (-varA) | 11 | 3/12 | 1/12 | 06-29 second-quarter-cost-burden | 4 |
| focus F1 (-focusF1) | 12 | 0/12 | 2/12 | 06-29 second-quarter-cost-burden, 08-10 full-stack-positive | 4 |

- 정정: 위 F1 기록의 "단 1건(08-10 full-stack)은 질문과 관점이 다른 답변"은 F1이 **새로 만든** 불일치만 센 것이다. 지표로 다시 세면 F1 결과의 관점 불일치는 2/12다. 06-29 second-quarter-cost-burden(악재 질문에 호재 항목만 답함, `retrieval_wrong_perspective`)은 필터 수정 전 기준선부터 있었다.
- 혼합 4건은 세 실행에서 같다(07-09 summary-positive, second-quarter-miss, hbm-foundry-risk, 07-31 demand-price-resistance-risk).

### 후속 과제: 질문 관점에 맞춘 요약·안내 (2026-11-30 완료)
- [x] 현재 화면: 질문이 묻는 관점의 항목이 없어도 서비스는 질문 관점을 모른다. 그래서 반대 관점 항목만으로 `completed`가 되고, 요약이 그 항목을 답처럼 앞세운다.
  - 예: 08-10 full-stack은 "보고서는 Foundry/LS 영업이익 음수를 주의할 요인으로 제시합니다."
  - 호재 칸에는 질문과 무관한 일반 문구 "확인된 호재 근거가 없습니다."가 나온다. 노란 안내 "근거가 부족해 추가 항목을 제시하지 않았습니다."는 한쪽이라도 3개 미만이면 항상 붙는다.
- 검토할 방향: 질문의 요청 관점을 판정해 요청 관점 항목이 0개면 요약과 안내에서 "질문한 관점의 근거는 확인되지 않았다"를 먼저 밝힌다. 반대 관점 항목은 참고로 구분해 보여준다.
  - 판정이 모호하면 지금처럼 둔다(fail closed).
  - API 응답 필드나 상태가 바뀌면 `api-contract.md`, `acceptance.md`, `qa-rules.md`를 함께 갱신한다.
- 효과 확인 지표: 위 "관점 불일치 수"와, 그 케이스의 요약·안내 문구.
- `./scripts/check.sh` 통과 (2026-11-26, 관점 불일치 지표 추가 후): backend 809 passed, frontend 17 passed, lint, build.

**완료 조건 (2026-11-30 사전 등록, 사용자 확인. 결과를 본 뒤 바꾸지 않는다)**
- 지표 정의 결정(2026-11-30 사용자): 기존 "관점 불일치"(`perspective_outcome`, 항목 기준)는 요약·안내만 바꿔서는 줄지 않는다. 반대 관점 항목을 숨겨야만 줄어드는데, 이는 "반대 관점 항목은 참고로 구분해 보여준다"는 방향과 맞지 않고 잘못된 거절을 늘릴 수 있다. 그래서 목표 지표로 **미고지 관점 불일치**를 새로 둔다. 기존 항목 기준 지표는 그대로 계산해 함께 보고하고, 목표로 삼지 않는다.
  - 미고지 관점 불일치: 항목 기준 관점 불일치 케이스 중, 요약 또는 안내가 "질문한 관점의 근거는 확인되지 않았다"는 고지 문구를 담지 않은 케이스 수. 고지 문구는 구현 때 고정 문자열로 정하고 테스트로 고정한다. 판정은 문자열 포함 여부로 하며 모델 판단을 쓰지 않는다.
  - 서비스는 dev fixture의 `expected_polarity`를 입력으로 쓰지 않는다. 요청 관점은 질문 문장에서만 판정한다.
1. **미고지 관점 불일치 2/12 → 0/12**: dev 답변 가능 12케이스 기준. 현재 2건은 06-29 second-quarter-cost-burden, 08-10 full-stack-positive다(F1 재계산 기준).
2. **근거 부족 거절 5/5 유지**: dev insufficient 5케이스를 모두 올바르게 거절한다.
3. **인용 유효율 1.0 유지**: 같은 생성 평가의 모든 citation이 원문 span 검증을 통과한다.
4. **관점을 판단할 수 없는 질문은 기존 동작 그대로**: 요청 관점이 모호하거나 없는 질문(일반 요약 질문 포함)은 응답이 바뀌지 않는다. 기존 테스트는 수정 없이 통과해야 한다. 새 동작은 새 테스트로만 고정한다.
5. **회귀 없음(추가 조건, Claude 제안)**: dev passed 수(기준선 측정값)가 줄지 않고, 잘못된 거절(현재 0/12)이 늘지 않으며, 항목 기준 관점 불일치(현재 2/12)가 늘지 않는다.
6. **개발은 dev에서만, test-v2는 마지막에 1회**:
   - 개발·튜닝은 dev 생성 fixture 17건과 dev 검색셋에서만 한다. 시도한 변형 수와 각 결과를 모두 기록한다.
   - 구현 전에 현재 HEAD에서 6단계와 같은 조건(dev 17케이스, Ollama `gemma3:4b`, `LOCAL_ONLY`)으로 기준선을 한 번 측정해 기록한다. 위 1·5의 수치는 이 기준선과 비교한다.
   - dev에서 1~5를 충족한 설정 하나만 test-v2로 한 번 확인한다. 이것은 **test-v2 세 번째 사용**이다(첫 사용 10단계 검색 지표, 두 번째 13단계 packet 포함률). 결과 라벨과 기록에 이 사실을 적는다.
   - test-v2 판정 기준은 "기준선보다 낮지 않다"(report only)이다. 기준선은 13단계 최종 `1690d4c`의 gold unit packet 포함 4/13이다. 요약·안내만 바꾸면 packet은 바뀌지 않아야 하므로 4/13과 같아야 한다.
   - test-v2에는 insufficient 케이스가 없어 과허용은 기준 2(dev)로만 본다. 결과를 본 뒤 설정을 바꾸거나 다시 튜닝하지 않는다.
7. **API 변경 시 문서 갱신**: 응답 필드·상태·문구 계약이 바뀌면 `api-contract.md`, `acceptance.md`, `qa-rules.md`를 함께 갱신한다. 바뀌지 않으면 갱신하지 않고 그 사실을 기록한다.
8. `./scripts/check.sh`가 통과한다.
- 보류(2026-11-30 사용자): 후속 과제 "test-v2 미포함 9개 unit 원인 분석"과 표 fact 재검증 캐시는 이번에 하지 않는다.

기록 (2026-11-30):
- 환경: 11-26에 쓰던 프로젝트 PostgreSQL 컨테이너 `stock-brief-ai-postgres-1`이 없어져 있었다(이 세션에서 지운 것 아님). 사용자 승인으로 `docker compose up -d postgres`를 실행해 기존 볼륨 `stock-brief-ai_postgres_data`로 다시 만들었다. 문서 14개·청크 2164개(임베딩 2164개)가 그대로였다. 7단계 `tools/dump_packets.py`로 dev 17케이스 packet 전체를 다시 뽑아 11-26 결과(`step7-refactor-20261126/after`)와 바이트 단위로 같음을 확인한 뒤 측정했다.
- 지표(테스트 먼저): `generation_metrics.perspective_disclosure`와 summary의 `perspective_disclosure` 블록(`answerable_evaluated`, `mismatch`, `disclosed`, `undisclosed`)을 추가했다. 기존 `perspective_outcome`·`perspective` 블록은 바꾸지 않았다. 테스트 4개를 먼저 쓰고 import 실패를 확인했다. `measure_generation.py`가 케이스별 `perspective_disclosure`와 summary.md 한 줄을 남긴다.
- 서비스(테스트 먼저, `tests/test_perspective_gap.py` 16개, import 실패 확인 후 구현):
  - 요청 관점은 질문의 일반 관점어로만 판정한다. positive는 `긍정`·`호재`, negative는 `부정`·`악재`·`위험`·`부담`·`리스크`다. 양쪽이 다 있거나 없으면 판정하지 않는다(범용 요약 질문은 호재·악재가 함께 있어 판정 없음).
  - 요청 관점 항목이 0개이고 반대 관점 항목이 있으면 summary를 `질문한 관점의 근거는 확인할 수 없습니다. 참고로 <기존 요약>`으로, `insufficient_evidence_note`를 `질문한 관점의 근거는 확인할 수 없습니다. 아래 호재(악재) 항목은 참고용입니다.`로 바꾼다. 기존 요약이 `확인할 수 없습니다`면 고지 문장만 둔다. 상태·항목·인용은 바꾸지 않는다.
  - 과적합 공개: 관점어 목록은 dev 질문 12개를 보고 정했다. 문서·케이스 고유 단어는 넣지 않았다. dev에서 `밑돈`만 있는 07-09 second-quarter-miss는 판정 없음(기존 동작)이고, 이 단어는 추가하지 않았다. 시도한 변형 수: 1.
- API·문서: 응답 필드는 그대로이고 summary·안내 문구 규칙이 추가됐다. `api-contract.md`, `acceptance.md`, `qa-rules.md`에 같은 규칙을 적었다.
- dev 측정(6단계와 같은 조건: dev 17케이스, Ollama `gemma3:4b`, `LOCAL_ONLY`, `rag-eval-backend-8001`):
  - 기준선: commit `96ac84a`(플랜 초안만 미커밋, worktree_dirty=true). run `be69862d-80a7-4229-80fb-c2104b859487`, 2026-11-29 15:38:28 ~ 16:14:27 UTC. 측정 중 코드를 고쳤지만 서버는 수정 전 코드로 이미 떠 있었고 재시작하지 않았다. 미고지 지표는 저장 응답으로 `--rescore --rescore-name disclosure`로 계산했다(API 재호출 없음). 출력 `evals/results/generation-perspective-20261130-baseline/`.
  - 변경 후: 같은 commit + 미커밋 변경(서비스·지표·문서), 서버 재시작 후. run `2f2c85fd-8f0b-4cd1-9e51-61aeea2a3c02`, 2026-11-29 16:14:58 ~ 16:23:46 UTC. 출력 `evals/results/generation-perspective-20261130-gap/`.

  | 지표 (dev) | 기준선 | 변경 후 | 조건 |
  |---|---|---|---|
  | 미고지 관점 불일치 | 2/12 | 0/12 | 1 충족 |
  | 근거 부족 거절 | 5/5 | 5/5 | 2 충족 |
  | citation 유효율 | 21/21 (1.0) | 21/21 (1.0) | 3 충족 |
  | passed | 12 | 12 | 5 충족 |
  | 잘못된 거절 | 0/12 | 0/12 | 5 충족 |
  | 관점 불일치(항목 기준) | 2/12 | 2/12 | 5 충족 |

  - 17케이스 모두 결과 분류가 기준선과 같다. 불일치 2건(06-29 second-quarter-cost-burden, 08-10 full-stack-positive)은 고지 문구로 시작한다. 예: "질문한 관점의 근거는 확인할 수 없습니다. 참고로 보고서는 Foundry/LS 영업이익 음수를 주의할 요인으로 제시합니다."
  - 조건 4: 기존 테스트 파일은 고치지 않았다(`test_generation_metrics.py`는 import와 새 테스트 추가만). 범용 요약·관점어 없는 질문·양쪽 관점어 질문이 그대로인 것은 새 테스트로 고정했다.
- test-v2 확인(**test-v2 세 번째 사용**, 1회): `measure_analysis_packet.py --split test-v2 --confirm-final`. 결과 라벨을 "세 번째 사용"으로 고쳤다(스크립트 `LABELS`). 입력 SHA-256 봉인 값과 같음(cases `3ea9fbec…`, gold `78509eb6…`). gold unit packet 포함 4/13으로 13단계 최종 `1690d4c`와 같고, 케이스별 결과도 같다. 조건 6 충족("낮지 않음"). 요약·안내만 바꿨으므로 packet이 같은 것은 예상대로다. 이 확인은 생성 단계를 재지 않는다. 출력 `evals/results/analysis-packet-test-v2-20261130-perspective-gap/`.
- `./scripts/check.sh` 통과(조건 8): backend 835 passed(추가 20), frontend 17 passed, lint, build.

### 13단계 기준 5: test-v2 최종 확인 (2026-11-26, 1회)
- **test-v2 두 번째 사용**이다. 첫 사용은 10단계 검색 지표 측정이고, 이번에는 분석 packet 포함률을 쟀다. 결과 라벨(`run.label`)에도 같은 문구가 들어 있다.
- 기준선 커밋: `79699a8`. 관점 변형 A(`71b1ecf`) 직전 커밋이고, 측정 스크립트를 포함한다. 필터·분석 코드는 `ecc060a`와 같다. 최종 커밋: `1690d4c`(HEAD, 관점 A와 focus F1 포함).
- 두 커밋을 각각 임시 detached worktree에서 실행했다. 둘 다 worktree_dirty=false이고, 같은 PostgreSQL DB와 같은 embedding(`ollama/bge-m3/1024`)을 썼으며 top_k=10이다.
- 입력 SHA-256은 봉인 값과 같다(cases `3ea9fbec…`, gold `78509eb6…`). 두 커밋 사이에 test-v2 파일 변경은 없다.
- 실행 시각(UTC): 기준선 09:05:47 ~ 09:09:32, 최종 09:09:32 ~ 09:13:13. 출력 `evals/results/analysis-packet-test-v2-20261126-{baseline,final}/`. 각 1회만 실행했다.

| 지표 (gold 단위) | 기준선 `79699a8` | 최종 `1690d4c` |
|---|---|---|
| gold unit packet 포함 | 4/13 | 4/13 |
| unit이 하나라도 포함된 케이스 | 4/13 | 4/13 |

- 포함된 unit은 두 커밋에서 같다: cj-domestic, isu-margin, isu-bottleneck, hs-2027-op. 나머지 9개 unit은 두 커밋 모두 미포함이다.
- **판정: 기준 5 충족**("최종이 기준선보다 낮지 않다", 4/13 = 4/13). 다만 개선도 없다. dev에서 얻은 관점 A·focus F1 효과는 test-v2 문서에서 확인되지 않았다.
- 결과를 본 뒤 설정을 바꾸지 않았고, test-v2 결과로 다시 튜닝하지 않는다. 미포함 9개 unit의 원인은 이번에 분석하지 않았다. 분석하면 그 결과는 test-v2를 개발에 쓰는 것이므로 test-v2를 다시 봉인셋으로 쓸 수 없다.
- 한계: test-v2에는 insufficient 케이스가 없어 과허용은 dev 기준 2(5/5)로만 확인했다. gold 단위는 literal 조건을 모두 담아야 포함으로 치므로, dev의 기대 페이지 단위 포함률(10/12)과 직접 비교하지 않는다.
- [x] 13단계 채택 기준 1~5 모두 충족(기준 5는 "낮지 않음"만 충족, 개선 없음).
- `./scripts/check.sh` 통과 (2026-11-26, test-v2 측정 기록 후, HEAD `1690d4c` + 플랜 변경): backend 809 passed, frontend 17 passed, lint, build. 임시 worktree 2개는 측정 후 제거했다.

### 후속 과제: test-v2 미포함 9개 unit 원인 분석 (2026-11-30 진단 완료, 수정 미착수)
- [x] 대상: test-v2에서 분석 packet에 들어가지 않은 gold unit 9개. 보강 전후(`79699a8`, `1690d4c`) 모두 미포함이다.
  - cj-bio, cj-2028-op, sb-growth, sb-tp-cut, sb-4q-op, isu-backlog, isu-4q-op, hs-3q-op, hs-shock
- **전제**: 원인을 분석하면 test-v2를 개발에 쓰게 된다. 그 시점부터 test-v2는 개발용(dev)으로 전환하고, 일반화 확인용 결과로 더 이상 보고하지 않는다.
- **새 봉인셋이 필요하다**: 분석 결과로 수정한 효과를 확인하려면 새 봉인셋(test-v3)이 필요하다. 9단계와 같은 절차를 따른다.
  - 사용자가 제공한 미수집 실제 PDF를 쓰고, 기존 문서와 SHA-256이 겹치지 않는지 확인한다.
  - gold는 사람이 승인하고 봉인한다.
  - 이번 한계를 보완하도록 insufficient 케이스를 포함한다.
- 전환 여부와 새 봉인셋 준비는 사용자 결정 사항이다.
- **사용자 결정 (2026-11-30)**: test-v2를 dev로 전환하는 데 동의했다. 먼저 9단계 절차로 test-v3를 만든다. 원인 분석은 아직 시작하지 않았다.

**test-v3 PDF 수집 (2026-11-30, 검색·평가 실행 안 함)**
- 처음 정한 출처는 네이버페이 증권 종목분석이었다. 브라우저 도구가 `finance.naver.com`을 안전 제한으로 거부했고 robots.txt가 `User-agent: *` / `Disallow: /`였다. 그래서 받지 않았다. 사용자가 다른 출처를 요청했고, 후보 목록을 보고 4개를 받도록 승인했다.
- 출처: 로그인 없이 공개된 증권사 홈페이지 3곳(키움, DS, 상상인). 세 사이트의 robots.txt 주소에서 금지 규칙은 나오지 않았다(명시적 허용이 아니라 규칙 파일이 없음).
- PDF는 `test-v3/`에만 두고 커밋하지 않는다(`.gitignore`).

| 파일 | 업종 | 증권사 | 발간일(표지) | 쪽 | SHA-256 |
|---|---|---|---|---|---|
| `20261127_펄어비스 (263750)_키움증권.pdf` | 게임 | 키움증권 | 2026-11-27 | 6 | `0ee69e07a4e64524c50a2ebde3703bb1a287c23066e010fe3f0fa5768b5b999f` |
| `20261127_현대엘리베이터 (017800)_DS투자증권.pdf` | 기계 | DS투자증권 | 2026-11-27 | 6 | `a8070b6495b453a10169c4186753a362a36684de90f4f7cd7cff217d23143834` |
| `20261123_HMM (011200)_상상인증권.pdf` | 해운 | 상상인증권 | 2026-11-23 | 6 | `55f9ee66b56423493b0e96824cf6b06e8c4b5c52aaae6846c5ac7f174aae8513` |
| `20261130_씨젠 (096530)_상상인증권.pdf` | 진단 | 상상인증권 | 2026-11-30 | 5 | `2bd9302c3431ddbb8d77aa58b3b31e003b8590ee383ba79699a5c1da596d00cc` |

- 발간일은 PDF 표지를 따른다. HMM과 씨젠은 게시판 등록일(11-20, 11-27)과 표지(11-23, 11-30)가 다르다. 씨젠 표지 날짜는 텍스트로 추출되지 않아 렌더링한 쪽에서 눈으로 확인했다.
- 중복 확인: 저장소의 다른 PDF 27개(고유 해시 17개), `evals/`의 PDF 아닌 파일 841개에 적힌 64자리 해시 13,798개, Git 추적 파일의 해시 305개와 겹치지 않는다. 회사도 test-v2, dev, holdout-v1, sealed-holdout-v1과 겹치지 않는다.
- PyMuPDF로 모든 쪽에 원문 텍스트가 있고 문서마다 `find_tables()`가 표를 찾는 것을 확인했다.
- 한계: 증권사는 3곳이고 상상인증권이 2개다. DS투자증권은 test-v2(이수페타시스)와 겹쳐 서식이 비슷할 수 있다.

**test-v3 초안 (2026-11-30, 사용자 승인 전, 검색·평가 실행 안 함)**
- 파일: `evals/drafts/test-v3-draft.json`. 4문서 21케이스. 답 있는 16개(문서당 4개, `semantic` 8, `exact_numeric_period` 8)와 근거 부족 5개(`semantic` 1, `exact_numeric_period` 4)다. 답 있는 케이스의 근거 단위는 1개씩이다.
- 근거 부족 케이스는 `answerable: false`, `expected_pages: []`, `units: []`로 적고, 없는 표현(`absent_terms`)과 헷갈리기 쉬운 원문 내용(`near_miss`)을 남겼다.
- 자동 확인: 문서 SHA-256 4개가 일치한다. 모든 근거 문구와 표 값이 공백 제거 기준으로 지정 페이지의 native 텍스트에 있고, `absent_terms`는 문서 전체에 없다. 이 확인은 원문 대조 승인을 대신하지 않는다.
- 작성 중 제외: HMM 3쪽 "부문별 실적 전망" 표에는 단위 표기가 없어, 단위가 적힌 2쪽 표로 케이스를 바꿨다(`hmm-prev-op`).
- 리뷰 때 볼 점: `sg-4q-op`의 값 `102`는 4쪽 다른 숫자에도 들어 있지만 gold는 3쪽만 인정한다. `he-fin-2q`는 연결조정 전 부문 값이다. `pa-none-sales`의 원문 누적 판매량은 모두 가정값이다.

**test-v3 승인과 봉인 (2026-11-30)**
- 승인 방법: PDF 뷰어가 연결되지 않아, 원본 PDF 4개와 근거 위치에 빨간 상자를 그린 쪽 이미지(원본에서 렌더링)를 보냈다. 사용자(hs98012)가 채팅 질문 카드에서 케이스별로 승인 또는 반려를 골랐다. 근거 부족 케이스는 문서 전체에 답이 없다는 판정을 승인했다. 결과는 초안의 `review`에 기록했다.
- 결과: **승인 21, 반려 0.** note를 남긴 케이스는 4개다(`hmm-margin`, `he-fin-2q`, `hmm-prev-op`, `sg-4q-op`).
- 규모: 4문서 21케이스. 답 있음 16개(16단위, `semantic` 8, `exact_numeric_period` 8), 근거 부족 5개(`semantic` 1, `exact_numeric_period` 4). 9단계 목표 규모(2문서 이상, 답 있는 8케이스 이상, 두 유형 포함)를 채웠다.
- 봉인 파일 (이후 수정 금지):
  - `evals/test-v3-cases.json` sha256 `b2b00fdded8b74be00abc2a1301b5ab3430da0274b9d74b511a952b482481594`
  - `evals/test-v3-gold.json` sha256 `d0190a69b098db3b7031d0ef091c48be818d035c94b57e9b43ec9c4c970dca63`
  - 승인 기록이 담긴 `evals/drafts/test-v3-draft.json` sha256 `14431af75e987c5e52d5794d000bf14bab7fbc889abb7ccf85f4390026d5d64c`
- 형식: test-v2와 같고 cases에 `answerable`을 더했다. 근거 부족 케이스는 gold unit이 없다.
- 이 시점까지 test-v3로 검색이나 평가를 실행한 적이 없고, 문서 4개를 DB에 업로드하지 않았다. 봉인 뒤에도 dev 결과를 사용자가 확인한 다음에만 실행한다.

**test-v2 dev 전환과 분석 방법 (2026-11-30, 분석 실행 전에 적음)**
- **지금부터 test-v2는 dev다.** 이 시점 이후의 test-v2 결과는 일반화 확인으로 보고하지 않는다. 봉인 파일 자체(`evals/test-v2-*.json`)는 수정하지 않는다. 일반화 확인은 test-v3만 쓴다.
- 이번에는 진단만 한다. `backend/app`, 측정 스크립트, gold를 바꾸지 않고 test-v3를 쓰지 않는다. DB는 읽기 전용 트랜잭션으로만 조회한다. 생성 모델은 부르지 않는다(질의 임베딩만 Ollama `bge-m3`).
- 13개 unit 모두를 추적한다(미포함 9개, 대조군으로 포함 4개). 재현한 packet 포함이 기존 4/13과 unit별로 같은지 먼저 확인하고, 다르면 원인 분류를 하지 않는다.
- unit마다 아래 단계를 차례로 보고, 근거가 처음 사라지는 단계를 주원인으로 적는다. 뒤 단계에서도 막히면 추가 원인으로 적는다.
  1. 적재: gold 문구·값이 같은 페이지 `final_text`와 청크에 있는가
  2. 질문 해석: `requirement_resolution`과 `early_exit`
  3. 후보: `document_candidates`에 gold를 온전히 담은 span이 있는가(문장 분리, 표 fact)
  4. 품질 필터  5. 관점 필터  6. focus 필터  7. 중복 제거와 `top_k` 선택

**test-v2 미포함 9개 unit 원인 분석 결과 (2026-11-30, test-v2 dev 전환 후, 진단만)**
- 재현 확인: 커밋 `38c8714` + 플랜 문서 변경 상태에서 13개 unit의 포함 여부가 기존 기록(`analysis-packet-test-v2-20261130-perspective-gap`, 4/13)과 unit별로 모두 같다. test-v2 봉인 파일 SHA-256도 봉인 값과 같다. DB는 읽기 전용 트랜잭션이고, 생성 모델과 test-v3는 쓰지 않았다.
- 원본: `evals/results/test-v2-diagnosis-20261130/` (trace, 가정 실행 2개, 사용한 스크립트. Git 제외 폴더)

**처음 막히는 단계: 적재 4, 질문 해석 4, 후보 문장 분리 1.** 검색 순위나 `top_k`가 주원인인 unit은 없다.

| unit | 첫 단계 | 확인한 원인 | 뒤 단계에서 추가로 막히는 것 |
|---|---|---|---|
| cj-2028-op | 1 적재 | 값이 어떤 청크에도 없고 fact도 없다. Paddle 표의 행·열·값은 맞지만 `_column_aligned`가 거절했다(`header_value_column_geometry_unverified`). 2028F 머리글과 값 셀의 오른쪽 끝 차이가 약 3.7pt로 허용치 약 3.3pt(좁은 폭의 10%)를 조금 넘는다. 2026F·2027F는 통과했다 | 2 (맞는 fact가 없어 `coverage_incomplete`) |
| sb-4q-op | 1 적재 | 2쪽은 청크 0개, `index_segments` 0, fact 0이다. 첫 Paddle 표 머리글(`251Q`~`264Q(F)`, `FY25`~`FY27(F)`)이 모두 `PERIOD_CELL`에 맞지 않아 머리글이 하나도 잡히지 않는다 | 2 (질문 `4Q26`과 원문 `264Q(F)`도 같은 기간으로 맞춰지지 않음) |
| sb-growth | 1 적재 | `final_text`에 문구가 없다. native 흐름은 사이드바 값이 문장 중간에 끼었고(`NAND 전 주요주주 환 투자`), Paddle 흐름은 `신규 팹`을 `신규 팬`으로 읽었다 | 없음(후보 자체가 없음) |
| hs-shock | 1 적재 | 둘째 문구 "다른 원인은 원달러 환율 하락이다"가 `final_text`에는 두 번 있지만 어떤 청크에도 없다. 승인되지 않은 이유까지는 추적하지 않았다 | 2 (`원인`이 있는데 narrative 요구가 없어 `unsupported_requirement`), 3 (두 문구가 다른 문장), 5 (첫 문구 neutral) |
| isu-backlog | 2 질문 해석 | `수주잔고`가 지표 어휘(`ROOTS`)에 없어 지표가 비고, 모든 fact가 `metric_unspecified`로 탈락해 `coverage_incomplete` | 가정 실행에서는 포함됨 |
| isu-4q-op | 2 질문 해석 | 질문 기간 `4Q26`과 fact 기간 `4Q26F`를 다른 기간으로 본다(`period_mismatch`). 가장 가까운 fact들은 `연결` 범위도 확인되지 않았다 | 가정 실행에서는 포함됨 |
| hs-3q-op | 2 질문 해석 | `증감률`이 있으면 무조건 `unsupported_requirement`다 | 5 (근거 문장 neutral: `영업이익은 2억원(-99.3%yoy)`에 방향 단어가 없음) |
| sb-tp-cut | 2 질문 해석 | `목표주가`가 있으면 무조건 `unsupported_requirement`다 | 6 (focus `목표주가`, `하향한`이 근거 문장에 없음) |
| cj-bio | 3 후보 | 두 문구가 서로 다른 문장이라 둘을 다 담은 span이 없다 | 5 (두 문장 모두 fact가 없어 neutral) |

- 가정 실행(원인 확인용, 설정 후보 아님): 질문 해석 관문을 열면 4/13 → 5/13으로 `isu-4q-op`만 늘었다. `isu-backlog`는 검색 쪽 요구 판정까지 열어야 포함됐다. 나머지 7개는 관문을 열어도 packet에 들어가지 않는다.

**함께 확인한 것**
- **포함된 4개 중 2개는 의도한 경로로 들어온 것이 아니다.** `isu-margin`, `isu-bottleneck`의 gold 문장 자체는 neutral이라 빠졌다. 같은 내용을 공백 없이 이어 붙인 긴 Paddle 문단(439자, 306자)이 다른 절의 fact(`매출액 성장`, `수익성 회복`) 때문에 positive로 통과했다. `isu-backlog`, `isu-4q-op`의 가정 실행 포함도 같은 긴 문단이다.
- **관점 판정 오류 2건.** "환율 하락이 매출액 성장에 부담으로 작용"이 `매출액 성장` positive, "수익성 개선은 아쉬운 상황"이 `수익성 개선` positive로 판정됐다. 지금 packet에 쓰이는 것은 앞의 것이다.
- **gold 단위의 한계.** `cj-bio`, `hs-shock`은 한 span에 두 문구를 모두 요구해, 두 문장이 각각 packet에 들어가도 미포함으로 센다. 봉인 gold는 고치지 않는다. test-v3에도 두 문구 단위가 1개(`hmm-margin`) 있지만 봉인했으므로 그대로 둔다.
- 4/13이라는 값 하나로 관점·focus 필터 효과를 판단하면 안 된다. 13단계가 바꾼 관점·focus 필터가 첫 원인인 unit은 0개여서, 봉인셋에서 효과가 없던 결과와 맞는다.

**수정 후보 (미실행, 사용자 결정 필요)**
1. 질문 해석: 실적·추정 기간 접미사(`4Q26`↔`4Q26F`) 처리, 지표 어휘(`수주잔고`), 원인 질문의 narrative 요구. 대상 4개 중 다른 단계 수정 없이 기대할 수 있는 것은 `isu-backlog`, `isu-4q-op`이다. 완화이므로 dev 근거 부족 거절 5/5 유지가 필수 조건이다. `목표주가` 거절은 투자 판단 금지와 관련될 수 있어 따로 결정한다.
2. 적재: 기간 머리글 형식(`264Q(F)`, `FY26(F)`), 열 정렬 허용치, 사이드바 분리. 재추출·재임베딩이 필요하고 영향 범위가 가장 크다.
3. 관점: 긴 문단이 다른 절의 fact로 통과하는 문제와 부정 평가가 붙은 개선·성장 판정 오류. packet 수를 줄일 수 있어 정확도 과제로 따로 잰다.
- 이 규칙들은 test-v2(dev)에서 나왔으므로 효과는 test-v3로 확인한다. test-v3는 dev 결과를 사용자가 확인한 뒤에만 실행한다.

**정정 (2026-11-30, 추가 확인 후)**: 위 수정 후보 1의 "다른 단계 수정 없이 기대할 수 있는 것은 `isu-backlog`, `isu-4q-op`"은 틀렸다. 가정 실행은 질문 해석 관문을 통째로 연 것이라 좁은 수정의 효과를 보여주지 않는다. 저장된 fact로 다시 대조한 결과(`ext6.py`, 읽기 전용)는 다음과 같다.
- `isu-4q-op`: 기간을 `4Q26F`로 맞춰 물어도 2쪽 fact(111 십억원)는 `연결` 범위가 확인되지 않아 `metric_scope_mismatch`로 탈락한다. `연결`을 빼야 통과한다.
- `isu-backlog`: `수주잔고` fact가 문서 전체에 0개다. 어휘를 더해도 맞출 대상이 없다.
- 즉 기간 접미사와 지표 어휘만 고치면 기대 효과는 **0개**다. 두 근거는 표가 아니라 본문 문장에 있는데, test-v2 4문서의 모든 페이지에서 본문 수치 근거(`numeric_evidence`)가 0개라서 본문 문장으로는 요구를 채울 길이 없다.
- F/P/A 기간 구분은 `qa-rules.md`의 Selection 회귀 검사가 요구하는 동작이다. 접미사를 느슨하게 하지 않는다.

### 후속 과제: 관점 판정 오류와 이어 붙은 문단 (완료 2026-12-01)
- [x] 대상: 진단의 수정 후보 3. 구현 전에 조건을 확정한다.

**구현 전 확인 (2026-11-30, HEAD `72cfa8b`, 읽기 전용, 코드 변경 없음)**
- 오판정 fact 2건: 이수페타시스 "매출액 성장에 부담으로 작용"(`매출액 성장` positive, 같은 내용이 짧은 문장과 439자 문단 span에 있음), 솔브레인 "수익성 개선은 아쉬운 상황"(`수익성 개선` positive).
- 솔브레인 문장에는 "매출 성장성이 두드러지는" fact가 함께 있다. `수익성 개선` fact만 고치면 문장 관점은 `매출 성장` 때문에 positive로 남는다. 그래서 오판정은 fact 단위로 센다.
- 마침표 뒤 공백 없이 이어 붙은 positive/negative span은 DB 14문서에서 4개다(이수페타시스 439·306자, 솔브레인 378자, 한세실업 111자). 모두 test-v2 문서이고 생성 평가 dev에는 0개다. 문장 분리가 마침표 뒤 공백을 요구해서 생긴다.
- 뒤집히는 표현은 지금 호재가 아니다. "비용 부담이 완화되었다", "원가 부담 완화가 기대된다", "수요 둔화 우려 해소가 기대된다"가 모두 **negative**다. "매출 성장 부담이 해소되었다"만 positive다.
- 같은 종류의 오판정이 더 있다(합성 문장): "수익성 개선이 제한적이다", "매출 성장이 둔화됐다", "영업이익 증가에도 아쉬운 실적이다"가 positive다.
- 방향 단어가 없는 문장("영업이익은 2억원을 기록했다", "수주잔고는 7,849억원이다")은 neutral이다.

**사용자 결정 (2026-11-30)**
- 뒤집히는 표현: 호재로 고친다. 완화·해소가 부담·우려·둔화에 바로 붙어 있을 때만 positive다.
- 부정 평가가 붙은 성장·개선 fact는 ambiguous로 바꾼다. 추측으로 negative를 만들지 않는다.
- 같은 종류의 오판정(제한, 둔화, 증가에도 아쉬운)을 이번 범위에 넣는다.

**완료 조건 (2026-11-30 사용자 확정. 사용자 조건 1~7 기준이고 [제안]은 Claude가 더한 뒤 함께 확정됨. 결과를 본 뒤 바꾸지 않는다)**
1. **범위**: 부정 평가가 붙은 성장·개선 표현, 뒤집히는 표현, 이어 붙은 문단. 관점은 근거 문장·절 단위로 판정한다.
   - [제안] fact는 절 단위, span 관점과 인용문은 문장 단위로 둔다. 인용문을 절에서 자르지 않는다. 한 문장에 positive와 negative가 함께 있으면 지금처럼 ambiguous다.
   - 이어 붙은 문단은 마침표 뒤 공백이 없어도 문장으로 나눈다. 소수점, 날짜, 번호 매김(`1)`), 영문 약어는 나누지 않는다. 인용문은 원문의 연속 부분 문자열이어야 한다.
   - 범위 밖: focus 필터, 질문 해석, 추출·청킹, gold, 응답 계약.
2. **목표**: test-v2(dev) 오판정 fact 2건 → 0건(`매출액 성장`, `수익성 개선`이 positive가 아님). 이어 붙은 positive/negative span 4개 → 0개.
   - [제안] 솔브레인 문장은 `매출 성장` fact 때문에 positive로 남을 수 있다. 이것은 오판정으로 세지 않고 목록에 적는다.
   - packet 포함 수는 줄어도 된다. 예상: `isu-margin`, `isu-bottleneck`이 빠져 4/13 → 2/13이 될 수 있다(측정 아님). 줄면 unit별로 빠진 근거와 이유(관점, focus, 문장 분리)를 기록한다.
3. **부정 테스트 먼저**: 실패(RED)를 확인한 뒤 구현한다. 지금도 통과하는 경계 테스트는 그렇게 표시한다.
   - ambiguous: "매출액 성장에 부담으로 작용", "수익성 개선은 아쉬운 상황", "수익성 개선이 제한적이다", "매출 성장이 둔화됐다", "영업이익 증가에도 아쉬운 실적이다"
   - positive: "비용 부담이 완화되었다", "원가 부담 완화가 기대된다"(forecast), "수요 둔화 우려 해소가 기대된다", "매출 성장 부담이 해소되었다"
   - positive로 만들지 않음: "부담이 완화되지 않았다", "우려 해소가 어렵다", "비용 부담이 커졌다", 완화·해소가 다른 절에 있는 문장
   - neutral: "영업이익은 2억원을 기록했다", "수주잔고는 7,849억원이다"
   - 부정어가 다른 절에 있는 "매출이 증가했고 비용 부담도 커졌다"에서 `매출 증가`는 positive를 유지한다.
   - 문장 분리: 소수점, 날짜, 번호, 약어를 자르지 않고, 나눈 인용문이 원문 offset과 일치한다.
4. **회귀 없음**: dev 생성 17케이스에서 근거 부족 거절 5/5, citation 1.0, 잘못된 거절 0/12, 미고지 관점 불일치 0/12. 기존 테스트는 고치지 않고 통과한다.
   - [제안] 통과 12/17과 항목 기준 관점 불일치 2/12도 나빠지지 않는다. dev 검색 11질의 결과 목록은 같다.
   - 기준선은 구현 전 HEAD에서 같은 조건(Ollama `gemma3:4b`, `LOCAL_ONLY`, 1회)으로 새로 잰다.
5. **변경 목록 공개**: DB 14문서의 positive/negative 후보와 dev·test-v2 packet에서 관점이 바뀐 항목의 전후 목록(문서, 쪽, 문장, 전, 후, 바뀐 이유)을 보여 준다. 맞는지는 사용자가 판단한다. 사용자가 틀렸다고 한 항목이 있으면 채택하지 않거나 다음 변형으로 넘긴다.
6. **시도 제한**: 변형은 최대 2개이고 결과를 모두 기록한다. 2개 안에 2~5를 못 채우면 채택하지 않는다.
7. **test-v3**: 사용자가 dev 결과를 확인한 뒤, 기준선 `72cfa8b`(현재 HEAD의 코드)와 후보를 같은 조건으로 각 1회만 잰다. 답 있는 16 unit의 packet 포함, 근거 부족 5케이스의 packet 항목, 관점이 바뀐 항목을 보고한다.
   - [제안] packet 포함 수는 판정 기준으로 쓰지 않고 보고만 한다(줄어도 되는 수정이므로). 판정은 "근거 부족 5케이스에서 새로 들어온 packet 항목이 0개"로 한다.
   - 결과를 본 뒤 설정을 바꾸지 않는다. 먼저 측정 스크립트의 test-v3 지원과 문서 업로드가 필요하다.
8. **과적합 공개**: 어휘는 test-v2 문장 2개와 합성 문장으로 정했다. dev 생성 문서에는 이 오판정과 이어 붙은 문단이 0개라서, dev는 회귀만 확인하고 개선은 보여 주지 못한다.
9. [제안] 응답 계약이 바뀌면 `api-contract.md`, `acceptance.md`, `qa-rules.md`를 함께 갱신한다. `./scripts/check.sh`가 통과한다.

**변형 1 결과 (2026-11-30, 사용자 채택, test-v3 미사용)**
- 구현: `evidence_facts.py`(부정 평가 → ambiguous, 완화·해소 → positive), `analysis_retrieval.py`(이어 붙은 한글 문장 분리). 새 테스트 `tests/test_perspective_polarity.py` 37개. 처음 쓴 36개 중 18개가 RED, 18개는 원래 통과하는 경계 테스트였다. 구현 중 "영업이익 하회 우려가 해소됐다"가 비교 기준 없이 positive가 되는 결함을 테스트를 더해 고쳤다. 기존 테스트는 수정하지 않았다.
- 측정: 기준선과 변형 1 모두 HEAD `35fe65b`(앱 코드는 `72cfa8b`와 같음)에서 각 1회, 같은 조건(Ollama `gemma3:4b`, `LOCAL_ONLY`). 기준선 측정 중에는 앱 코드를 바꾸지 않았다.
- 원본: `evals/results/generation-persp-fix-20261130-{baseline,v1}/`, `evals/results/perspective-fix-20261130/`

| 항목 | 기준선 | 변형 1 |
|---|---:|---:|
| 오판정 fact (이수 `매출액 성장`, 솔브레인 `수익성 개선`) | 2 | 0 |
| 이어 붙은 positive/negative span | 4 | 0 |
| dev 근거 부족 거절 | 5/5 | 5/5 |
| dev citation 유효율 | 21/21 | 21/21 |
| dev 잘못된 거절 | 0/12 | 0/12 |
| dev 미고지 관점 불일치 | 0/12 | 0/12 |
| dev 통과 | 12/17 | 12/17 |
| dev 항목 기준 관점 불일치 | 2/12 | 2/12 |
| test-v2(dev) packet 포함 | 4/13 | 2/13 |

- dev 17케이스는 packet과 답변(상태, 요약, 항목, 인용)이 모두 기준선과 같다. dev 검색 11질의는 결과 목록과 지표가 같고 실행 시간만 다르다. 이 문서들에는 대상 표현이 없어 회귀만 확인한 것이다.
- packet이 준 unit과 이유:
  - `isu-margin`(5개 → 2개): gold를 담았던 439자 문단이 나뉘었고, 나뉜 gold 문장은 fact가 없어 neutral이라 관점 필터에서 빠진다. 306자 문단과 오판정 문장("성장에 부담")도 빠졌다. 남은 2개는 중국법인 문장이다.
  - `isu-bottleneck`(2개 → 0개): gold를 담았던 306자 문단이 나뉘었고, gold 문장은 neutral이다. 439자 문단도 빠졌다. packet이 비어 답변은 "확인할 수 없습니다"가 된다(코드 확인, test-v2 생성 평가는 실행하지 않음).
- 포함 수는 같지만 packet 항목이 바뀐 unit: `hs-2027-op`(5 → 4, 한세실업 111자 문단이 나뉘어 남은 문장에 질문 단어가 없어 focus에서 빠짐), `cj-domestic`(같은 문장, 다른 추출 흐름의 위치로 교체).
- 관점 변경 목록(후보 14문서, 8건)은 사용자에게 보였다. 완화·해소 표현은 14문서 원문에 없어 테스트로만 확인했다.
- `./scripts/check.sh` 통과: backend 872 passed, frontend 17 passed, lint, build.
- **채택 (2026-11-30 사용자)**: 관점 변경 8건과 dev 결과를 보고 변형 1을 채택했다. 시도한 변형은 1개다. 조건 1~6을 채웠다.
- 응답 필드·상태·안내 문구 계약은 바뀌지 않아 `api-contract.md`, `acceptance.md`, `qa-rules.md`는 갱신하지 않았다.
- 남은 한계: 솔브레인 문장은 `매출 성장` 때문에 positive로 남는다. "수익성이 +5%p 개선되었다"처럼 숫자가 끼면 fact로 잡히지 않는다. "일시적 감소, 구조적 증가"는 증가만 잡히고 전망 표시가 없어 reported가 된다. `isu-margin`에는 질문 대상(본사)과 다른 중국법인 문장만 남는다.
**test-v3 측정 준비 (2026-11-30, 검색·후보 추출·평가 실행 안 함)**
- 측정 스크립트: `measure_analysis_packet.py --split test-v3`를 추가했다(`--confirm-final` 없이는 거부). 케이스별 packet 항목을 기록하고, `packet_metrics.new_insufficient_items`로 근거 부족 케이스에 새로 들어온 항목을 센다. 테스트를 먼저 썼다. test-v2(dev)로 시험해 2/13과 packet 항목이 변형 1 스냅샷과 같음을 확인했다.
- 비교 기준(실행 전 확정): 쪽, 관점, 공백을 뺀 문장이 모두 같은 항목이 기준선에 없으면 새 항목이다. 나뉜 문장과 관점만 바뀐 문장도 새 항목으로 센다.
- 업로드: `ingest_test_v2.py --set test-v3`(커밋 `40ec7f6`의 앱 코드), 2026-11-30T08:46:54Z ~ 10:01:45Z. Paddle 컨테이너는 남은 이미지와 모델 볼륨으로 다시 만들어 썼고(빌드·다운로드 없음, 모델 이름은 test-v2 때와 같음), 업로드 뒤 정지했다.

| 문서 | document_id | 쪽 | 청크 | 임베딩 실패 | OCR 오류 | 쪽별 청크 |
|---|---|---:|---:|---:|---:|---|
| 펄어비스 | `9f47f855-87ad-4a69-99cc-7a47fbbe9cd7` | 6 | 438 | 0 | 0 | 15, 0, 385, 26, 12, 0 |
| 현대엘리베이터 | `3639f02c-9ea2-47ca-a1f9-2a923998b604` | 6 | 987 | 0 | 0 | 124, 60, 104, 126, 557, 16 |
| HMM | `03f8ad31-7f4f-4aa4-a0e4-4ea67d66dc8f` | 6 | 353 | 0 | 0 | 12, 0, 49, 0, 276, 16 |
| 씨젠 | `9fd03931-33f1-4db5-838c-bdfdb851dbd4` | 5 | 302 | 0 | 0 | 17, 31, 7, 231, 16 |

- gold 텍스트 대조(`evals/results/test-v3-prep-20261130/gold_text_check.py`, 읽기 전용): 16 unit 중 15개는 문구·값이 모두 지정 쪽 `final_text`에 있다.
  - `hmm-margin`: 둘째 문구가 `final_text`에 없고, 두 문구 모두 청크에 없다.
  - `final_text`에는 있지만 청크에 없는 것: `hmm-suez`, `hmm-prev-op`(HMM 2쪽과 4쪽은 청크가 0개), `sg-4q-op`.
  - 이 4개는 측정에서 실패할 수 있다. 봉인 gold는 고치지 않는다.
  - `pa-3q-op`, `he-fin-2q`는 행 이름과 값이 청크에 따로 있다. 표 fact로 일치할 수 있다.
- 근거 부족 5케이스의 `absent_terms`는 저장된 텍스트에도 없다.
- [x] 조건 7(test-v3 1회): 2026-12-01 실행. 아래에 기록한다.

**test-v3 결과 (2026-12-01, test-v3 첫 번째 사용, 기준선·후보 각 1회)**
- 조건: 기준선 `72cfa8b`, 후보 `f80837a`를 임시 worktree 두 개에서 실행했다. 앱 코드 차이는 `evidence_facts.py`, `analysis_retrieval.py`뿐이다. 측정 스크립트와 `packet_metrics.py`만 양쪽 모두 `64b899d`의 것으로 덮어써 `worktree_dirty`가 true다. 입력 SHA-256은 봉인 값과 같다. 같은 DB, `top_k` 10, Ollama `bge-m3`, 생성 호출 없음.
- 시각(UTC): 기준선 06:47:52 ~ 06:56:19, 후보 06:56:20 ~ 07:04:54. 측정 뒤 관점 변경 보고용으로 두 코드의 후보 문장을 한 번씩 읽기 전용으로 뽑았다. 원본: `evals/results/analysis-packet-test-v3-20261201-{baseline,candidate}/`

| 항목 | 기준선 | 후보 |
|---|---:|---:|
| 답 있는 unit의 packet 포함 (보고만) | 2/16 | 2/16 |
| 근거 부족 5케이스의 packet 항목 | 0 | 0 |
| 근거 부족 5케이스에 새로 들어온 항목 (판정) | - | 0 |
| 이어 붙은 positive/negative 후보 span | 6 | 0 |

- **판정: 기준 충족(새 항목 0개).** 다만 근거가 약하다. 5케이스 중 4개는 질문 해석 단계에서 거절돼 관점 변경의 영향을 받지 않는다. 필터까지 간 것은 `he-none-share` 1개다.
- packet 포함 수는 같지만 구성이 바뀌었다.
  - `sg-4q-margin` 미포함 → 포함: 긴 문단이 나뉘어 gold 문장이 후보가 됐다. 관점은 negative다(`마진 축소` negative, `수익성 개선` ambiguous).
  - `he-special-div` 포함 → 미포함(packet 1 → 0): 109자 문단이 나뉘었고, 나뉜 gold 문장은 positive/negative가 아니다. 남은 positive 문장은 gold가 아니고 packet에도 들어가지 않았다.
  - `sg-3q-drop`은 포함을 유지하고 packet 10개 중 5개가 바뀌었다(나뉜 문장 4개, 새 negative 1개).
- 기존 문장 중 관점만 바뀐 것은 0개다. 부정 평가 규칙은 새로 나뉜 문장 1개(`수익성 개선 폭은 제한적`)에 적용됐고, 완화·해소 규칙이 적용된 문장은 확인되지 않았다.
- 새로 생긴 후보: 씨젠 1쪽 negative 2개("마진 축소…제한적", "미래 투자 비용이 증가할 요인"), 2쪽 positive 1개(다른 추출에 이미 있던 문장).
- 결론: 과허용 증가는 보이지 않았고, 개선도 순증으로는 나타나지 않았다(+1, -1). 이어 붙은 문단은 의도대로 사라졌다. 결과를 본 뒤 설정을 바꾸지 않았고, 미포함 unit의 원인은 분석하지 않았다.
- test-v3는 한 번 사용했다. 이후 원인 분석에 쓰면 dev로 전환해야 한다.

### 후속 과제: test-v2·test-v3 실패 단계 분석 (2026-12-01 완료, 수정 미착수)
- [x] **test-v3 dev 전환 (2026-12-01)**: 실패 원인을 분석했으므로 test-v3는 개발용(dev)이 됐다. 일반화 확인용 수치로 더 이상 보고하지 않는다. 다음 수정의 효과를 확인하려면 새 봉인셋(test-v4)이 필요하다. 아래 "본문 수치 문장" 과제의 "test-v3는 봉인 상태"와 완료 조건 8(test-v3 마지막 확인)도 새 봉인셋 기준으로 다시 정해야 한다.
- [x] 분석 실행: `scripts/analyze_failure_stages.py`(읽기 전용, 생성 호출 없음), 커밋 `5a41419` 기준. 결과 문서는 `docs/failure-analysis.md`, 원본은 `evals/results/failure-analysis-20261201/`(Git 제외)에 있다.
  - 설정은 기존 packet 측정과 같다: `top_k` 10, `candidate_k` 15, 채널 한도 60, RRF k 60, rerank, Ollama `bge-m3` exact 벡터, 질의 3개. 평가셋 SHA-256은 봉인 값과 같다.
  - 재현: 포함 수 2/13, 2/16으로 기존 기록과 같다. test-v3는 21케이스 packet과 early_exit이 기존 후보 측정과 모두 같다. test-v2는 12/13이 `snap-v1.json`과 같고, `isu-margin`은 공백만 다른 같은 문장 1개가 다르다.
  - 첫 실행은 임베딩 주소 누락으로 벡터 없이 돌아 무효로 처리했다(`test-v2-INVALID-no-vector.json`).
- 결과: 실패 25개(test-v2 11, test-v3 14)의 주원인(처음 막힌 단계)

| 주원인 | test-v2 | test-v3 | 합계 |
|---|---:|---:|---:|
| 판정: 질문 해석 | 4 | 3 | 7 |
| 판정: 관점(neutral 탈락) | 3 | 5 | 8 |
| 파싱(표 5, 본문 깨짐 2) | 3 | 4 | 7 |
| 청킹(색인 승인) | 1 | 1 | 2 |
| 검색 | 0 | 0 | 0 |
| 평가셋 문제 | 0 | 1 | 1 |

- 판정에서 막힌 15개 중 13개는 정답 청크가 질문 검색 최종 순위 1~5위에 있다. 질문 해석에서 막힌 7개 중 6개는 정답 문장이 neutral이라 관문을 열어도 관점 필터에서 다시 막힌다.
- 청킹 2개(`hs-shock`, `hmm-suez`)는 색인 승인 조건(20자 이상, `다.` 등 문장 끝)에 걸렸다. 코드와 저장된 문단을 대조해 확인했다.
- 평가셋 문제 1개(`pa-3q-op`): 정답 값이 packet에 있지만 gold는 `actual`, fact는 `unspecified`(접미사 없는 `3Q26`)다. `he-fin-2q`에도 같은 문제가 뒤에 있다. 봉인 gold는 고치지 않는다.
- 결론(표본이 작아 순서는 단정하지 않음): 다음 후보는 값·이유 질문에서 neutral 근거를 어떻게 쓸지 정하는 것이고, 그다음은 표 파싱이다. neutral 근거는 지금 사용자 응답 항목이 되지 않으므로, 응답 경로를 먼저 정해야 한다(아래 "본문 수치 문장" 착수 조건 0과 같은 문제).
- 확인하지 못한 것: 생성 답변(실행하지 않음), 2026-12-01 기존 test-v3 측정의 벡터 사용 여부(기록 없음), 수정했을 때 몇 개가 살아나는지(가정 실행 안 함).


### 후속 과제: 본문 수치 문장으로 질문 요구 채우기 (마감 이후로 보류, 완료 조건은 사용자 확인 전 초안)
- 보류(2026-11-30 사용자): 중립 근거가 사용자 응답에 나오지 않아 착수 조건 0이 충족되지 않는다. test-v3는 봉인 상태로 두고 쓰지 않는다.
- [ ] 방향: 기간이 있는 수치 질문에서 검증된 표 fact가 없을 때, 본문의 **한 문장**이 질문의 기간·지표·범위와 숫자+단위를 원문 그대로 모두 담고 있으면 그 문장을 중립 수치 근거로 packet에 넣는다. 모델 판단, 계산, 기간 추론은 쓰지 않는다. 하나라도 문장에 없으면 지금처럼 거절한다(fail closed).
- 대상: `isu-backlog`(`수주 잔고는 2Q26 6,222억원에서 3Q26 7,849억원으로`), `isu-4q-op`(`4Q26 연결 기준 … 영업이익 1,111억원`). `hs-3q-op`은 근거 문장에 `3Q26`이 없어 대상이 아니다. `목표주가`·`증감률`·원인 질문의 거절은 바꾸지 않는다.
- 범위 밖: 추출·청킹·재임베딩, 관점 판정 오류, focus 필터, 표 fact 검증.

**완료 조건 (초안. 사용자가 확인하면 확정하고, 결과를 본 뒤 바꾸지 않는다)**
0. **착수 조건(구현 전 확인)**: 중립 수치 근거가 packet에 들어갔을 때 사용자 응답까지 전달되는지 확인한다. 이미 포함된 `hs-2027-op`(중립 표 fact)의 분석 응답을 dev로 한 번 실행해 본다. 응답에 나타나지 않으면 지표만 오르고 답변은 바뀌지 않으므로 구현하지 않고 보고한다.
   - 코드 확인(2026-11-30, 실행 측정 아님): **현재 구조에서는 충족되지 않는다.** `analysis_service._validated_items`는 positive/negative 후보만 항목으로 만들고, 최종 요약(`_summary_text`)은 그 항목 제목으로만 만든다. 중립 후보는 생성 프롬프트에만 들어간다. 그래서 중립 본문 근거를 packet에 넣어도 사용자 응답은 바뀌지 않는다.
   - 따라서 이 과제는 중립 수치를 답으로 보여 주는 응답 경로(API·화면·`qa-rules.md` 변경)를 만들지 여부를 먼저 정해야 한다. 정하기 전에는 구현하지 않는다.
1. **기준선**: 구현 전 HEAD에서 dev 생성 17케이스(Ollama `gemma3:4b`, `LOCAL_ONLY`, 1회)와 test-v2 packet을 잰다. 아래 수치는 이 기준선과 비교한다.
2. **목표**: test-v2(dev) packet 포함 4/13 → 6/13. 새로 들어온 2개는 gold 문구를 담은 본문 문장 span이어야 한다. 다른 절 때문에 통과한 긴 문단으로 들어온 것은 세지 않는다. 기존 4개는 그대로 포함되어야 한다.
3. **과허용 0**: dev 근거 부족 거절 5/5와 `old-none`, `db-none` 거절을 유지한다. 다만 이 7개는 수치 질문 경로를 거의 거치지 않으므로, 아래 부정 테스트를 추가하고 모두 거절되어야 한다.
   - 기간만 다른 문장, 실적/추정 접미사(A/P/F/E)가 다른 문장, 연간·분기가 다른 문장
   - 지표가 다른 문장(영업이익/영업이익률/순이익), 범위가 다른 문장(연결/별도)
   - 단위가 없는 숫자, 같은 조건의 문장이 서로 다른 값을 주는 경우
   - 한 문장에 여러 기간과 값이 있어 짝을 정할 수 없는 경우
   - 질문이 두 기간을 요구하는데 하나만 있는 경우
4. **기존 거절 유지**: `목표주가`, `증감률`, 직원 수, 시가총액, 원인 질문의 `requirement_resolution` 결과가 바뀌지 않는다.
5. **회귀 없음**: dev 생성 passed(12/17), 잘못된 거절(0/12), 항목 기준 관점 불일치(2/12), 미고지 관점 불일치(0/12)가 나빠지지 않고 citation 유효율 1.0을 유지한다. dev 검색 11질의의 결과 목록은 기준선과 같아야 한다.
6. **테스트**: 새 테스트를 먼저 쓰고 실패를 확인한 뒤 구현한다. 기존 테스트는 수정 없이 통과해야 한다.
7. **시도 제한**: 변형은 최대 2개이고 모두 기록한다. 2개 안에 2~5를 못 채우면 채택하지 않는다.
8. **test-v3 확인(마지막 1회)**: dev에서 2~6을 채운 설정 하나만, dev 결과를 사용자가 확인한 뒤 실행한다. 기준선과 후보를 같은 조건으로 잰다.
   - 답 있는 16 unit의 packet 포함 수가 기준선보다 낮지 않다.
   - 근거 부족 5케이스에서 새 경로의 근거가 packet에 들어간 케이스가 0개다.
   - 결과를 본 뒤 설정을 바꾸지 않는다. 대상 문장 2개를 보고 정한 규칙이므로 test-v3에서 효과가 0일 수 있고, 그래도 그대로 보고한다.
   - 먼저 측정 스크립트의 test-v3 지원과 문서 4개 업로드가 필요하다. 업로드 시각을 기록하고, 문구 존재만 대조하며 검색은 하지 않는다.
9. **문서와 검사**: 응답 필드·상태·문구 계약이 바뀌면 `api-contract.md`, `acceptance.md`, `qa-rules.md`를 함께 갱신한다. `./scripts/check.sh`가 통과한다.

**README 반영 (2026-11-26)**: README "RAG 보강 평가"에 "분석 필터 보강" 표와 측정 조건을 추가했다. 담은 내용은 dev 통과 10→12, 잘못된 거절 4/12→0/12, 관점 불일치 1/12→2/12, 근거 부족 거절 5/5, citation 16/16→21/21, test-v2 4/13→4/13이다. dev 개선이 특정 문서 표현(ASP, Foundry 표기)에 한정되고 봉인셋에서 효과가 없었다는 점도 함께 적었다.
- `./scripts/check.sh` 통과 (2026-11-26, README 반영 후): backend 809 passed, frontend 17 passed, lint, build.

### 후속 과제: 값·이유 질문의 중립 원문 근거 응답 (완료 조건 2026-12-06 확정)
- **사용자 결정 (2026-12-06)**: 값·이유를 묻는 질문에 중립(neutral) 원문 근거를 답으로 보여 주는 응답 경로를 만든다. 근거: `docs/failure-analysis.md`의 실패 25개 중 판정 규칙 15개(관점 8, 질문 해석 7). 지금은 `analysis_retrieval.py`의 관점 필터가 positive/negative만 통과시키고 `analysis_service._validated_items`가 positive/negative 후보만 항목으로 만들어, 필터만 열면 지표만 오르고 응답은 바뀌지 않는다.
- 이 과제는 위 "본문 수치 문장" 과제의 착수 조건 0(중립 근거의 응답 경로)을 먼저 해결한다. 그 과제는 이 과제가 끝난 뒤 다시 판단한다.
- [x] 완료 조건 사용자 확인 (2026-12-06)
- [x] 구현과 dev 측정 (2026-12-06, 변형 1개, 아래 "변형 1 dev 결과")
- [x] 일반화 확인: test-v4 기준선·후보 각 1회 (2026-12-06, 아래 "test-v4 측정")

**완료 조건 (2026-12-06 사용자 확정. [제안]은 Claude가 더한 뒤 함께 확정됨. 결과를 본 뒤 바꾸지 않는다)**
0. **기준선**: 구현 전 HEAD에서 dev 생성 17케이스(Ollama `gemma3:4b`, `LOCAL_ONLY`, 1회), dev 검색 11질의, test-v2·test-v3(둘 다 dev) packet을 잰다.
1. **범위**: (a) 질문 유형이 값·이유·계획일 때만 관점 필터에서 neutral 문장을 허용한다. (b) 응답에 중립 근거 항목 필드를 **추가**한다(기존 `positives`/`negatives`/`citations` 필드와 의미는 그대로). 호재·악재 질문은 지금 동작을 유지한다.
   - [제안] 질문 유형 판정은 규칙 기반으로 하고 기존 `requirement_resolution`·`query_type` 어휘를 재사용한다. 모델 판단은 쓰지 않는다.
   - [제안] 중립 항목은 최대 3개, citation 필수, 원문 귀속 표현(`보고서는 …라고 적었습니다`)만 쓰고 방향 판단(호재/악재)을 붙이지 않는다.
   - 범위 밖: 질문 해석 어휘 보강(`수주잔고`, `순현금`, `얼마`), `목표주가`·`증감률` 거절, 파싱, 청킹, 봉인 gold.
2. **목표 (dev, test-v2+test-v3)**: 관점이 주원인인 8개 중 두 문구 채점 문제로 해결할 수 없는 `cj-bio`를 뺀 7개가 대상이다.
   - [제안] 7개 중 4개 이상이 packet에 들어가고, 그 근거가 응답의 중립 근거 항목 citation으로 나온다(생성 실행으로 확인). 4개는 측정이 아닌 사전 목표다.
3. **과허용 0**: dev 근거 부족 거절 5/5, `old-none`·`db-none` 거절 유지, test-v3 근거 부족 5케이스에 새로 들어온 packet·응답 항목 0개.
4. **회귀 없음**: dev 생성 통과 12/17, citation 유효율 1.0, 잘못된 거절 0/12, 항목 기준 관점 불일치 2/12, 미고지 관점 불일치 0/12가 나빠지지 않는다. 호재·악재 질문 케이스는 packet과 답변이 기준선과 같다. dev 검색 11질의 결과 목록이 같다. 기존 테스트는 고치지 않고 통과한다.
5. **테스트 먼저**: 질문 유형 판정, neutral 허용 범위, 새 응답 필드, citation 검증의 부정 테스트를 먼저 쓰고 RED를 확인한다.
6. **시도 제한**: 변형은 최대 2개이고 모두 기록한다. 2개 안에 2~4를 못 채우면 채택하지 않는다.
7. **계약 문서**: 응답 필드가 늘어나므로 `api-contract.md`, `acceptance.md`, `qa-rules.md`, `product.md`(호재·악재 외 항목 추가)를 함께 갱신한다. 화면 표시 포함 여부는 사용자 확인 사항이다. `./scripts/check.sh`가 통과한다.
8. **일반화 확인**: 지금 봉인셋이 없다(test-v2, test-v3 모두 dev). 사용자가 미수집 PDF를 제공하면 9단계 절차로 test-v4를 만들고, dev 결과를 사용자가 확인한 뒤 기준선과 후보를 각 1회 잰다. 그전에는 일반화된 개선이라고 보고하지 않는다.
9. **과적합 공개**: 대상 7개는 test-v2/v3에서 보고 고른 것이다.

**사용자 결정 (2026-12-06)**
1. 위 완료 조건을 확정한다.
2. 중립 항목은 원문을 그대로 인용한다. 모델이 만든 제목·설명을 쓰지 않는다(원문 귀속 문장 + citation만).
3. 프론트 화면 표시를 이번 범위에 넣는다.
4. test-v4용 PDF는 Claude가 찾는다. test-v3 때처럼 로그인 없이 공개된 증권사 리포트에서 후보 목록을 만들고, 사용자가 목록을 승인한 것만 받는다. 기존 문서와 SHA-256·회사가 겹치지 않는지 확인하고, gold는 사람이 승인한 뒤 봉인한다.

**test-v4 PDF 수집 (2026-12-06, 검색·평가 실행 안 함)**
- 출처: 로그인 없이 공개된 증권사 홈페이지 게시판 3곳(상상인, DS, 하나증권). 후보 목록 단계에서 한화·SK증권은 PDF를 받으려면 로그인이 필요해 제외했다(후보 검토 때 확인한 내용이고, 다운로드 때 다시 확인하지 않았다). 사용자가 아래 4개 다운로드를 승인했다.
- PDF는 `test-v4/`에만 두고 커밋하지 않는다(`.gitignore`에 `test-v4/*.pdf` 추가).

| 파일 | 증권사 | 발간일(표지) | 쪽 | SHA-256 |
|---|---|---|---|---|
| `20261207_한스바이오메드 (042520)_상상인증권.pdf` | 상상인증권 | 2026-12-07 | 5 | `69b73abcaad1cf4204f99432adbe720a3be1a0c74a58ebe397e03e0e9cb28ac7` |
| `20261127_대웅제약 (069620)_DS투자증권.pdf` | DS투자증권 | 2026-11-27 | 3 | `917a8efae81caba382a51bce02eb315dbaf11b19fade974cb631924bd594775a` |
| `20261130_한국단자 (025540)_하나증권.pdf` | 하나증권 | 2026-11-30 | 5 | `30186d58473b92273ad0ec37f7d7f272f57daceae320736ae4a16a744144ebde` |
| `20261126_삼천리 (004690)_하나증권.pdf` | 하나증권 | 2026-11-26 | 4 | `192f3572693ec9c4c56419048267d031201b55a7b2922475b6a0f2ded1057398` |

- 네 파일 모두 `%PDF-`로 시작한다. PyMuPDF로 모든 쪽에 native 텍스트가 있고, 문서마다 `find_tables()`가 표를 찾는다(8, 1, 10, 6개).
- 발간일은 PDF 표지를 따른다. 한스바이오메드는 표지 날짜(2026.12.07)가 그림에만 있어 렌더링한 쪽에서 눈으로 확인했다. 종가 기준일(26.12.04)과 PDF 생성 시각(2026-12-04 17:28)은 12-04다. 5쪽 목표주가 변동 표에는 `2026-12-07`이 텍스트로 있다. 삼천리는 원래 파일명이 `CTL(261127_3Q26Re).pdf`였고, 1쪽 텍스트로 삼천리 리포트임을 확인했다. 표지는 11-26, Compliance Notice 기준일은 11-27이다. 삼천리 2~4쪽 머리글에는 종목코드가 `(100090)`으로 잘못 적혀 있다(1쪽은 004690).
- 중복 확인: 저장소의 다른 PDF 35개, `evals/` 파일에 적힌 64자리 해시 13,817개, Git 추적 파일 308개의 해시, 추적 파일에 적힌 64자리 해시 312개와 겹치지 않는다. 네 파일끼리도 다르다. 회사도 `evals/*.json`의 `company_name` 17개와 기아·SK하이닉스·현대차와 겹치지 않는다(`evals/`의 종목코드 숫자 일치는 모두 더 긴 숫자 안의 부분 문자열이었다).
- 한계: 증권사 3곳 모두 이전 평가셋에서 쓴 적이 있고(하나: test-v2·sealed-holdout-v1, 상상인: test-v3·sealed-holdout-v1, DS: test-v2·test-v3), 하나증권이 2개다. 서식이 이전 문서와 비슷할 수 있다.

**test-v4 초안 (2026-12-06, 사용자 승인 전, 검색·평가 실행 안 함)**
- 파일: `evals/drafts/test-v4-draft.json`. 4문서 22케이스. 답 있는 16개(문서당 4개, `semantic` 8, `exact_numeric_period` 8: 문구 4, 표 값 4)와 근거 부족 6개(`semantic` 2, `exact_numeric_period` 4)다. 질문은 값·이유·계획을 섞었다.
- 새 규칙: 근거 단위는 문구 1개 또는 표 값 1개만 요구한다. 원문 기간 머리글에 접미사가 없으면 gold 표의 `status`를 `unspecified`로 적는다(`kt-3q-op`). 필드 이름은 test-v3와 같은 `status`를 썼다. `retrieval_metrics._fact_equals`가 gold 표의 null 아닌 모든 키를 fact의 같은 키와 비교하므로 `period_status`라는 새 키를 쓰면 일치하는 fact가 없다. 추출기(`table_evidence.py`, `layout_tables.py`)는 접미사 없는 기간을 `unspecified`로 적는다.
- 자동 확인: 문서 SHA-256 4개가 일치한다. 모든 근거 문구와 표의 행 이름·기간·단위·값이 공백 제거 기준으로 지정 쪽의 native 텍스트에 있다. `absent_terms`는 문서 전체에 없다. 이 확인은 원문 대조 승인을 대신하지 않는다.
- 승인용 쪽 이미지: `evals/drafts/test-v4-review/` 16장(답 있는 케이스마다 근거 위치에 빨간 상자, Git 제외). 표 케이스는 행 이름·기간 머리글·값 칸에 상자를 그렸다. 근거 부족 케이스는 이미지 없이 원본 PDF 전체로 확인한다.
- 리뷰 때 볼 점: `hb-2027-op`의 `18.2`와 `dw-2027-sga`의 `597`은 같은 쪽 다른 칸에도 있다(`-18.2`, 재무상태표 `597`). `dw-3q-op`은 별도 기준 값이다. `hb-bellacell`의 2026년은 9월 결산 회계연도다. `hb-none-bounce`의 표3 실리콘 행은 바운스·벨라젤 합산이다.

**test-v4 승인과 봉인 (2026-12-06)**
- 승인 방법: 프로젝트 대화에서 케이스 표(id, 질문, 유형, 쪽, 근거 요약, 리뷰 때 볼 점)를 받은 사용자(hs98012)가 "전부 승인"으로 답했다. 케이스별로 대조한 쪽은 기록되지 않아 `checked_pages`는 비워 두었다. 결과는 초안의 `review`에 기록했다.
- 결과: **승인 22, 반려 0.**
- 규모: 4문서 22케이스. 답 있음 16개(16단위, `semantic` 8, `exact_numeric_period` 8), 근거 부족 6개(`semantic` 2, `exact_numeric_period` 4).
- 봉인 파일 (이후 수정 금지):
  - `evals/test-v4-cases.json` sha256 `c7870c3617d282ec8b16ea5ced7715df1d6db52a02a47defed16cd0d434e9346`
  - `evals/test-v4-gold.json` sha256 `8f84e51a96d088774262ddada021e39e72ae98dcebd7f974d569266f7672d2c6`
  - 승인 기록이 담긴 `evals/drafts/test-v4-draft.json` sha256 `8e60323b890ed6b18c81fd131b52095c90ba1fa41618d3f0d87c3a0f94cde1e2`
- 형식: test-v3와 같다. 근거 부족 케이스는 gold unit이 없다.
- 이 시점까지 test-v4로 검색이나 평가를 실행한 적이 없고, 문서 4개를 DB에 업로드하지 않았다. 위 "값·이유 질문의 중립 원문 근거 응답" 과제의 완료 조건 8(일반화 확인)은 test-v4로 한다. dev 결과를 사용자가 확인한 다음에만 실행한다.

**기준선 측정 (2026-12-06, 완료 조건 0, 커밋 `187dfd1`)**
- 결과 위치: `evals/results/neutral-evidence-20261206-baseline/`(Git 제외). 서버는 `187dfd1`에서 띄운 Ollama `gemma3:4b`, `LOCAL_ONLY`, 외부·fallback 끔.
- dev 검색 11질의(`scripts/measure_retrieval.py`): hit@1 5/9, hit@3 6/9, hit@5 7/9, unit_recall@5 8/12, MRR@5 0.6204.
- dev packet(`scripts/measure_analysis_packet.py --split dev`): 기대 쪽 포함 10/12, 관점까지 맞는 포함 9/12, 근거 부족 5케이스 packet 크기 모두 0.
- test-v2 packet 2/13, test-v3 packet 2/16(둘 다 dev, `--confirm-final`). test-v3 근거 부족 5케이스 packet 크기 모두 0.
- dev 생성 17케이스 1차(run `e757104f`, 07:59~08:10Z): 첫 요청 1건이 HTTP 500(DB 컨테이너 재시작 직후 `InvalidatePoolError`)으로 제외됐다. 나머지 16건은 통과 12, citation 17/17, 근거 부족 거절 5/5, 잘못된 거절 0/11, 관점 불일치 2/11, 미고지 0/11.
- dev 생성 17케이스 재실행(run `ecc9e92f`, 08:11~08:19Z, worktree 깨끗함): **통과 12/17**, citation 21/21(1.0), 근거 부족 거절 5/5, 잘못된 거절 0/12, 관점 불일치 2/12, 미고지 0/12. 분포 passed 12, judged_mismatch 2, retrieval 1, analysis_filter 2. 회귀 비교는 이 재실행을 기준으로 한다.
- 대상·근거 부족 응답(`scripts/measure_neutral_targets.py`, 08:21~08:28Z): 대상 7개 모두 중립 근거 항목 citation 0(응답에 해당 필드 없음). isu-margin·hmm-freight는 completed(호재·악재 항목 있음), 나머지 5개는 insufficient_evidence. test-v3 근거 부족 5케이스는 모두 insufficient_evidence, 항목 0개. 이 실행의 `worktree_dirty=true`는 새로 추가한 측정 스크립트(추적 안 된 파일) 때문이다. 서버 코드는 `187dfd1`에서 시작해 그대로였다.

**변형 1 구현 (2026-12-06, 커밋 `9f1ccfd` 테스트 RED → `a2f89ab` 구현)**
- RED: `backend/tests/test_neutral_evidence.py`를 먼저 커밋했고, 새 이름(`NEUTRAL_EVIDENCE_LIMIT` 등)이 없어 수집 단계에서 ImportError로 실패했다. 구현 중 테스트 두 곳을 고쳤다(기대값은 그대로). 값 질문 행의 회사명을 질문 회사로 맞췄고, top_k 테스트의 긍정 문장에 초점어(`단절`)를 넣었다. 처음 쓴 문장은 초점 필터에서 빠져 긍정 행이 0개였다.
- 질문 유형(`backend/app/question_intent.py`, 규칙만 사용): 관점어(`긍정`·`호재`·`부정`·`악재`·`위험`·`부담`·`리스크`)가 있으면 해당 없음. 그 외 값 `얼마|몇|수치|금액|단위`, 이유 `evidence_bundle.CAUSE`(`이유|원인|배경|영향|근거|왜|기여`)와 `요인|변수`, 계획 `계획|어떻게 쓰|쓰겠|활용|용도` 순서로 판정한다. 범용 호재·악재 요약 질문은 제외한다. `CAUSE`만 기존 어휘이고 나머지는 새로 정했다. [제안]의 "기존 어휘 재사용"과 다르며, `요인`·`변수`·계획 어휘는 대상 케이스(pa-doggebi, he-special-div)를 보고 정했다(과적합 공개).
- 검색(`collect_analysis_evidence`): 질문 유형이 있을 때만 품질 `valid`인 neutral 문장을 따로 모은다. 값 질문은 비일반 초점어가 모두, 이유·계획 질문은 하나 이상 문장에 있어야 한다. 초점어가 없는 질문은 허용하지 않는다. 기존 호재·악재 packet(`top_k` 포함)을 만든 뒤 겹치지 않는 neutral 문장을 최대 3개 뒤에 붙이고 `neutral_evidence=True`로 표시한다.
- 응답: `neutral_items`(최대 3, 항목마다 `evidence_chunk_ids` 1개, `보고서는 “원문”라고 적었습니다.`)를 추가했다. 표시된 행은 생성 prompt에 넣지 않는다. citation은 기존 `_citation` 검증을 통과한 것만 쓰고, 투자 권유 표현(`_unsafe_text`, 요약 금지어)이 있는 문장은 버린다. 호재·악재 후보 없이 중립 항목만 있으면 생성을 부르지 않고 `completed`, 고정 요약(`보고서 원문에서 질문과 관련된 문장을 그대로 인용합니다. 해석이나 판단은 덧붙이지 않았습니다.`)을 돌려준다.
- 프론트: `원문 근거` 영역에 문장과 출처 카드를 표시한다. 계약 문서 4개를 갱신했다. `./scripts/check.sh` 통과(백엔드 908, 프론트 19).
- 기존 dev·test 질문의 유형 분포(같은 규칙): audit dev 11문항 중 이유 3·값 4, test-v2 13문항 중 이유 6·값 6, test-v3 21문항 중 이유 8·값 11·계획 1. 대부분의 질문이 이 경로에 들어간다.

**변형 1 dev 결과 (2026-12-06, 커밋 `5de0489`, worktree 깨끗함, 결과 `evals/results/neutral-evidence-20261206-candidate1/`)**
- 조건 2 (대상 7개): **4/7** (사전 목표 4 이상, 충족). `isu-bottleneck`, `pa-gap`, `he-special-div`, `hmm-freight`의 gold 단위가 packet에 새로 들어왔고(test-v2 packet 2→3/13, test-v3 2→5/16) 응답의 중립 항목 citation으로 나왔다. 응답은 대상 7개 모두 `completed`다. 그중 5개는 중립 항목만 있다.
  - 못 맞힌 3개: `isu-margin`은 `수익성이 +5%p 개선` 문장은 나왔지만 gold 단위는 다른 문구다. `pa-doggebi`는 같은 문장이 두 번(1쪽 요약 칸과 본문) 나오고, 셋째 문장은 gold와 다른 문구다. `he-asp-cause`는 `평균 판매가격 … 하락했다` 문장이 나왔지만 gold인 배경 문구는 없다.
  - 품질 관찰: `isu-margin` 첫 항목은 제목·요약이 붙은 긴 문장이다(기존 문장 분할 한계).
- 조건 3 (과허용): dev 근거 부족 거절 5/5. test-v3 근거 부족 5케이스는 packet 0, 응답 항목 0. `old-none`·`db-none`의 질문은 유형이 없다고 판정돼 이 경로에 들어가지 않는다(규칙 확인). dev 검색 결과가 기준선과 같다. `old-none`과 같은 질문인 dev 생성 탄소 케이스 2건은 `insufficient_evidence`를 유지했다.
- 조건 4 (회귀): dev 생성 **통과 12/17**, citation 23/23(1.0, 늘어난 2개는 `second-quarter-miss`의 중립 항목), 근거 부족 거절 5/5, 잘못된 거절 0/12, 관점 불일치 2/12, 미고지 0/12. 분포 passed 12, judged_mismatch 2, retrieval 1, analysis_filter 2로 기준선과 같다. 17건의 호재·악재 항목(제목, 이유, 근거 ID), 요약, 상태를 DB 실행 기록(`analysis_runs`)에서 기준선 재실행과 비교했고 모두 같았다. 중립 항목은 `second-quarter-miss` 1건에만 2개 생겼다. dev 검색 11질의의 결과 목록이 같다(hit@5 7/9, MRR@5 0.6204). test-v2·test-v3 모든 케이스에서 기존 packet은 그대로이고 중립 행만 뒤에 붙었다(test-v2 4케이스, test-v3 8케이스). dev packet은 `second-quarter-miss` 크기만 2→4(같은 쪽)이고 나머지는 같다. 기존 테스트는 고치지 않았다.
- 조건 6: 변형 1개만 시도했고 2~4를 채웠다. 조건 8(test-v4)은 아직 실행하지 않았다. 사용자 확인 전에는 일반화된 개선이라고 보고하지 않는다.

**test-v4 측정 (2026-12-06, 완료 조건 8, 각 1회)**
- 승인: 사용자가 2026-12-06 20:25 KST 결정 카드에서 "test-v4 측정 진행"을 골랐다(dev 결과 확인). 업로드 명령은 처음에 이 기기의 자동 권한 확인에 막혔다. 사용자가 21:19 KST 프로젝트 대화에 "test-v4 업로드하고 측정 진행해"라고 직접 쓴 뒤 실행했다.
- 측정 도구(커밋 `828ccee`): `ingest_test_v2.py`, `measure_analysis_packet.py`, `measure_neutral_targets.py`가 test-v4를 받는다. `--confirm-final` 없이는 거부하며 테스트를 먼저 썼다. packet 스크립트의 test-v3 라벨을 dev 전환 후 문구로 고쳤다.
- 업로드: `ingest_test_v2.py --set test-v4`(현재 코드, 적재 코드는 `187dfd1` 이후 바뀌지 않음), 2026-12-06T12:19:18Z ~ 13:06:50Z. OCR 워커 컨테이너(`stock-brief-ai-ocr-worker-1`)를 다시 시작해 썼고 업로드 뒤 정지했다. 한스바이오메드 발간일은 표지 기준 2026-12-07이다.

| 문서 | document_id | 쪽 | 청크 | 임베딩 실패 | OCR 오류 | 쪽별 청크 |
|---|---|---:|---:|---:|---:|---|
| 한스바이오메드 | `abab85f9-a526-47ce-bbfe-e7a6a35d7490` | 5 | 308 | 0 | 0 | 19, 36, 0, 237, 16 |
| 대웅제약 | `6ae3b8c1-4375-4fef-b10b-1ccc4b3731f0` | 3 | 647 | 0 | 0 | 120, 511, 16 |
| 한국단자 | `6e7fe1ec-3755-41ff-9dc2-df055fb26cc4` | 5 | 723 | 0 | 0 | 70, 322, 0, 326, 5 |
| 삼천리 | `52691442-1985-472a-85dc-3d8bef371bf7` | 4 | 456 | 0 | 0 | 107, 29, 315, 5 |

- 조건: Ollama `gemma3:4b`, `LOCAL_ONLY`, 외부·fallback 끔. 같은 DB와 포트 8001을 썼다.
  - 기준선: `187dfd1` worktree에 측정 도구 3개(`packet_metrics.py`, `measure_analysis_packet.py`, `measure_neutral_targets.py`)만 현재 판으로 복사했다. 그래서 `worktree_dirty=true`로 기록됐다. packet 13:07Z, 응답 13:12~13:20Z.
  - 후보: `828ccee`, worktree 깨끗함. packet 13:21Z, 응답 13:26~13:34Z.
  - 결과: `evals/results/neutral-evidence-20261206-test-v4/`(Git 제외).
- **답 있는 16 unit**
  - packet 포함: 기준선 3/16 → 후보 5/16. 새로 들어온 2개는 `hb-capa`, `dw-direct`이고 빠진 unit은 없다.
  - 원문 근거 항목 citation 포함: 기준선 0/16 → 후보 2/16(`hb-capa`, `dw-direct`).
- **근거 부족 6케이스**: 새로 들어온 packet 항목 0개(기준선·후보 모두 packet 0), 응답 항목 0개(호재·악재·원문 근거 모두 0). 판정 기준 0개를 충족한다.
- **질문 유형 분포** (같은 규칙, 22케이스): 해당 없음 8, 값 7, 이유 5, 계획 2.
  - 중립 경로를 탄 케이스(packet에 중립 문장이 붙고 응답에 원문 근거 항목이 나옴)는 5개다. 이유 3(`dw-pexu`, `kt-cause`, `sc-sep-turn`), 계획 2(`hb-capa`, `dw-direct`)이고 값 질문은 0개다.
  - 이 중 `hb-capa`, `dw-pexu`, `dw-direct`는 `insufficient_evidence`에서 `completed`(원문 근거 항목만)로 바뀌었다. `kt-cause`, `sc-sep-turn`은 기존 호재·악재 항목에 원문 근거 항목이 붙었다.
- 기존 동작: 모든 케이스의 기존 packet이 그대로이고 중립 행만 뒤에 붙었다. 22케이스의 호재·악재 항목(제목, 근거 ID)도 기준선과 같다.
- 결과를 본 뒤 설정을 바꾸지 않았고 실패 원인을 분석하지 않았다. test-v4는 봉인 상태를 유지한다.
