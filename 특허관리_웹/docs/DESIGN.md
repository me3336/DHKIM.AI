# 특허관리 웹 — 상세 설계 (모든 작업 에이전트 공통 참조)

> 실행 환경: `patent_web/.venv` (Python 3.12, Flask 3.1, SQLAlchemy 2.0, openpyxl 3.1.5, waitress 3, APScheduler 3.11, pytest 8)
> 실행: `patent_web\.venv\Scripts\python.exe ...` (PATH의 `python`은 다른 프로젝트 venv이므로 사용 금지)
> vendor 자산(이미 있음): `app/static/vendor/{htmx.min.js, alpine.min.js, tabulator.min.js, tabulator.min.css, chart.umd.min.js}` — CDN 사용 금지
> 원본 엑셀: 환경변수 `PATENT_XLSM` (기본값 `D:\특허\특허관련\지식재산권 현황\26년 지식재산권현황\최신지식재산권현황(26.11).xlsm`). **원본·DB·내보낸 파일은 절대 커밋 금지** (`data/`는 gitignore). 테스트는 합성 데이터 `tests/fixtures/mini.xlsx` 사용.
> UI·주석·커밋 메시지는 한국어.

## 1. 원본 엑셀 구조 요약

시트: 대사 / 스케줄러(숨김·고장·무시) / 기한관리(파생) / 특허리스트(검색화면+1~12행 국가×구분 건수표) / **특허현황(마스터)** / `결제현황(출원 투자-특허취득)` / `결제현황(등록 지급수수-특허) `(끝에 공백) / 업체연락처 / 특허리스트 송부(숨김) / 설정(숨김).

### 특허현황 (헤더 3행, 데이터 4행~, 1행 장식, 2행 그룹제목)
세로 4섹션, 각 섹션 끝에 A열 또는 어딘가에 `합계` 행: 특허 4~345(합계 346), 실용신안 347~352(353), 상표 354~361(362), 디자인 363~364(365). NO는 섹션마다 1부터 → **자연키 (구분, NO)**. 일부 상표/디자인 행이 특허 섹션에 잘못 들어있음 → **구분은 C열 값으로 판단**. NO 400 중복, NO 200~205·400/401은 빈 예비행(구분/출원인/대리인/사업부만 있음).

| 열 | 헤더 | 매핑 |
|---|---|---|
| A | NO. | no (int) |
| B | 관리번호 | mgmt_no |
| C | 구분 | kind (특허/실용신안/디자인/상표) |
| D | 상태 | status (출원/공개/등록/거절/포기/취소/이전/소멸/말소) |
| E | 출원일자 | filed_date |
| F | 출원번호 | app_no (숫자면 정수 문자열화) |
| G | 등록일자 | reg_date (텍스트 '6,17 메일' 등은 reg_date_raw + 이슈) |
| H | 등록번호 | reg_no |
| I | 출원인 | applicants |
| J | 대리인 | agent_name (agent 테이블 연결) |
| K | 국가 | country (한국/미국/일본/대만/중국/PCT/독일/유럽) |
| L | 발명자 | inventors_raw → patent_inventor ("(실)" 접미 = 실발명자 REAL, 나머지 NOMINAL; 구분자 `,` `.` `·` `/` `;` 공백 혼재) |
| M | 발명의명칭 | title |
| N | 원천특허 | family_raw ('292번' → 같은 구분의 NO 292를 family_parent_id로) |
| O | 장비 | equipment |
| P | 비고 | remark (주로 IPC) |
| Q | 사업부 | business_unit (반도체/GE(PSC)/GE) |
| R | 출원비용 | **가져오지 않음**(계산값, 검증용) |
| S | 등록비용 | 수식이 아닌 셀만 reg_cost_override (20건: 포기14·이전6) |
| T | 출원포상 | reward(APP): '무'→무, '지급'→지급(금액 NULL), 숫자→지급, 금액=숫자×10,000원 |
| U | 지급일(출원) | reward.paid_date 또는 paid_raw('무','미정리','제일','아이씨멤즈') |
| V | 등록포상 | reward(REG): 무/지급/거절/숫자(×10,000). 45224 같은 날짜시리얼 오입력 → 이슈 |
| W | 지급일(등록) | 위와 동일 |
| X | 존속기간 | 무시(재계산) |
| Y | 포기/소멸일 | abandon_date |

R 수식: `=SUMIFS(출원원장!K:K, 출원원장!B:B, A4, 출원원장!D:D, C4)`
S 수식: `=SUMIFS(등록원장!K:K, B:B, A4, D:D, C4, E:E, 특허현황!D4)` (원장 상태 = 마스터 현재상태)

### 결제현황 원장 2개 (헤더 1행, 데이터 2행~, A~O 15열, 오른쪽 Q열~ 메모계산은 무시)
A 작성일 / B NO / C 대리인('지로'=특허청 직납, '마크프로'=연차료 대행) / D 권리 / E 상태(출원·등록) / F 내용 / G 수임료 / H 부가세(=G*0.1 또는 값) / I 관납료&연차료 / J 송금수수료 / K 합계(세액제외)=SUM(G,I,J) / L 입금일 / M 계산서발행일 / N 영수증발행일 / O 비고.
출원 540행(2017년 이전 252행은 K만 있음 → total_only), 등록 1239행. '*' 표식(`*특허*`, `*13*`), 대소문자 변형(jm/JM), 공백 문자열 셀 존재 → 정리 + 이슈. 시트명은 strip 후 접두어 `결제현황(출원` / `결제현황(등록`으로 찾을 것.
검증 기준 합계: 출원 K 합 1,577,295,277원, 등록 K 합 709,202,184원. 마스터 R 합 1,577,295,277, S 합 약 450,981,825.

### 기타 시트
- 업체연락처: 헤더 2~3행. 구분(사무소명), 전화, FAX, 홈페이지, 담당자(이름/직급/부서/직통/핸드폰/이메일), 주소, 비고. 15곳. 개인정보 → 재경·관리자만.
- 설정: A 구분목록, B 상태목록, C 국가목록, D 대리인목록, E 사업부목록, G~J 국가별 연차료 규칙(국가/기준일/규칙/정확도).
- 대사: A 항목, B 장부(수기), C 경영지원(수식), D 차이. 상태별 COUNTIF + 특허권(등록)/출원중 금액. 경영지원 C = SUMIFS(특허현황!R, 구분=X, 상태='등록') / 출원중은 상태='출원'. 실용신안·상표·디자인 행도 같은 구조.
- 특허리스트 1~12행 건수표: 행=국가(한국,독일,미국,중국,일본,대만,PCT,유럽)+합계, 열=구분별(특허/실용신안/디자인/상표) × (출원/등록) — 원본 COUNTIFS를 읽어 같은 규칙으로 구현하되 **실용신안 열 버그(항상 0)** 와 상표등록 한국 하드코딩만 수정, 화면 각주로 표기.
- 현재 기준 건수: 상태 등록140 포기117 출원40 이전33 취소9 거절8 소멸2 (빈칸 8). 국가 한국205 미국51 일본32 대만24 중국18 PCT11 독일7 유럽1. 구분 특허335 상표11 실용신안6 디자인3.

## 2. DB 스키마 (SQLite, WAL, 금액 INTEGER 원, 날짜 DATE)

- **patent**: id PK; kind; no INT; dup_seq INT DEFAULT 0; UNIQUE(kind,no,dup_seq); mgmt_no; status; filed_date; app_no; reg_date; reg_date_raw; reg_no; applicants; agent_id FK NULL; agent_name; country; inventors_raw; title; family_parent_id FK self NULL; family_raw; equipment; remark; business_unit; reg_cost_override INT NULL; override_note; abandon_date; sheet_order INT; source_row INT; raw_json TEXT; version INT DEFAULT 1; created_at; updated_at; deleted_at NULL.
- **ledger_entry**: id PK; ledger ('APP'|'REG'); written_date; no INT NULL; kind; agent_text; agent_id NULL; status_at; content; fee; vat; official_fee; remit_fee; total; total_only BOOL; paid_date; invoice_date; receipt_date; note; markers; patent_id NULL(참고용, 집계는 (no,kind) 문자열키로); source_row; raw_json; version; created_at; updated_at; deleted_at.
- **agent**: id; name UNIQUE; aliases JSON; phone; fax; homepage; contact_name; contact_title; contact_dept; direct_phone*; mobile*; email*; address; note (*개인정보: finance/admin만).
- **country**: code(=한글명) PK; sort.
- **annuity_rule**: id; country; kind NULL(NULL=모든 구분, 상표는 별도); base ('REG'|'FILE'); rule ('YEARLY'|'US_MAINT'|'TM_RENEW'|'NONE'); start_year INT; months_json; accuracy_note; active.
- **term_rule**: kind PK; base; years. (특허 FILE 20 / 디자인 FILE 20 / 실용신안 FILE 10 / 상표 REG 10 갱신)
- **person**: id; name; dept; note; active. **patent_inventor**: patent_id; person_id; role ('REAL'|'NOMINAL'); share_pct NULL; ord; raw_token; PK(patent_id, person_id).
- **reward**: id; patent_id; type ('APP'|'REG'); person_id NULL(NULL=발명자 전체); status ('무'|'지급'|'미정'|'거절'); amount INT NULL; paid_date; paid_raw; note.
- **attachment**: id; patent_id; category(등록증/명세서/기타); orig_name; stored_path; sha256; size; mime; uploaded_at; uploader.
- **deadline_ack**: id; patent_id; due_date; state(납부완료/포기예정/검토중); note; ts; actor.
- **reconcile_book**: kind; scope('등록'|'출원중'); book_amount; PK(kind,scope).
- **audit_log**: id; ts; role; actor_name; client_ip; hostname; entity; entity_id; action; field; old; new; batch_id.
- **import_batch**: id; filename; sha256; ts; actor; status(preview/applied/rolled_back); summary_json; pre_backup_path. **export_log**: id; ts; role; filename; snapshot_gz BLOB.
- **data_issue**: id; batch_id; entity; entity_id; sheet; row; col; rule_code; severity('auto_fixed'|'review'); raw_value; suggested; resolution; resolved_by; resolved_at.
- **setting**: key PK; value. **saved_filter**: id; name; owner_name; is_shared; query_json. **backup_log**: id; ts; reason; status; path; message; size.
- **code_status**: name PK; color; sort. **code_business_unit**: name PK; sort.

마이그레이션: `migrations/NNN_*.sql`을 기동 시 `schema_version`과 비교해 자동 적용. SQLAlchemy 모델은 SQL과 일치하게 유지.

## 3. 업무 규칙

- **출원비용** = Σ ledger.total where ledger='APP' and no=patent.no and kind=patent.kind (deleted 제외).
- **등록비용** = reg_cost_override 있으면 그 값, 없으면 Σ total where ledger='REG' and no, kind 일치 and status_at = patent.status.
- 원장 입력: vat 기본 = round(fee*0.1)(수정 가능), total = fee+official_fee+remit_fee(total_only면 직접 입력).
- **출원/등록 비용 분리(합산 금지)**: `결제현황(출원 투자-특허취득)`은 **투자 → 특허취득(자산)**, `결제현황(등록 지급수수-특허)`는 **지급수수료(비용)** 로 계정이 다르다. 웹도 엑셀처럼 어떤 화면·API·내보내기에서도 두 금액을 더하지 않는다. 비용 통계는 원장(출원/등록) 단위로만 조회(‘전체’ 선택지·합계 열 없음), 대시보드는 올해 출원 투자/등록 지급수수료 KPI와 추이 차트를 따로, 원장 화면은 출원·등록 탭만(‘전체’ 탭 없음), 대리인 연도별 합계도 원장별, 특허 상세 비용 탭에도 ‘합계’ 카드 없음. 라벨은 `LEDGER_ACCOUNT_LABELS`(app/models/ledger.py) 한 곳에서 관리.
- **대사**: 상태별 건수(COUNTIF), 경영지원 = Σ 출원비용(kind, status='등록') / 출원중 = Σ 출원비용(kind, status='출원'), 장부(reconcile_book)와 차이.
- **존속만료일**: term_rule (특허·디자인 출원+20y, 실용신안 출원+10y, 상표 등록+10y 단위 갱신 → 무기한, 다음 갱신일 표시).
- **다음 납기** (status='등록'만):
  - 상표: 등록일+10y×k 중 오늘 이후 첫 날
  - 미국: 등록일+42/90/138개월 중 오늘 이후 첫 날, 없으면 '유지료 완납(11.5년 경과)'
  - 한국·일본·대만: 등록일 응당일, 최소 등록일+3y
  - 중국: 출원일 응당일 / 독일·유럽: 출원일 응당일 3년차부터
  - PCT·규칙 없음: '해당없음'
  - 다음 납기 > 존속만료일 → '존속기간 만료(예정) - 연차료 없음'
  - 기준일 누락 → 비고 '등록일 누락'/'출원일 누락'
  - deadline_ack(납부완료) 있는 회차는 다음 회차로 넘김
  - 연차 번호 표시, D-day = due - today. 색: 음수 빨강, 0~30 주황, 31~90 노랑.
- 상태를 포기/소멸/취소/말소로 바꾸고 abandon_date 비어 있으면 오늘로 채움.
- 신규 NO = 해당 kind의 max(no)+1 제안.
- 내년 연차료 예측: ① 같은 건 REG 원장 중 내용에 '연차|유지|갱신' 포함된 최근 금액 ② 국가 평균 ③ '미상'. '추정' 표기, 국가·사업부별 합계.

## 4. 권한 (계정 없음)

역할: `viewer`(기본) / `finance` / `admin`. 상단 '권한 전환' 모달에서 passcode 입력 → 세션 쿠키(HttpOnly, SameSite=Lax, 유휴 30분). passcode는 werkzeug scrypt 해시로 setting(`passcode_finance`, `passcode_admin`). `manage.py set-passcode admin|finance`. 같은 IP 5회 실패 → 10분 잠금, audit 기록. 이름(선택) 입력 → 세션+localStorage → audit actor_name.

| 대상 | viewer | finance | admin |
|---|---|---|---|
| 목록·건수표·상세 기본정보·발명자 이름 | ✓ | ✓ | ✓ |
| 기한·비용·원장·통계·대사·포상 금액·대리인 개인연락처·첨부 | | ✓ | ✓ |
| 원장·포상 편집 | | ✓ | ✓ |
| 특허 편집, 가져오기/내보내기, 데이터 점검, 설정, 백업·복원, 전체 이력 | | | ✓ |

서버 강제: `@require_role('finance')` 데코레이터, JSON/템플릿 직렬화 시 `mask_fields(role, dict)`로 비용·포상금액·개인연락처 키를 **응답에서 제거**. 낙관적 잠금: version 불일치 → 409.

## 5. 화면

공통: 좌측 메뉴, 상단바(전역검색, 알림 종, 권한 배지/전환), 맑은 고딕, 1366px 기준, print.css. 상태 칩 색: 등록 녹색, 출원 파랑, 공개 하늘, 포기 회색, 소멸 진회색, 취소·거절 빨강, 이전 보라, 말소 회색 취소선 (code_status.color).

1 홈 대시보드(역할별 KPI·다가오는 기한 Top15·월별 납기 차트·최근 변경·미해결 점검·백업 상태 배너) / 2 특허 목록(Tabulator: 고정헤더, NO·명칭 열 고정, 헤더필터, 빠른검색, 구분 탭, 상태 칩 필터, 열 선택, 저장 필터, 현재 보기 xlsx·인쇄, 행 클릭 → 우측 드로어) / 3 상세 탭(기본정보·발명자/포상·비용·기한·첨부·이력, 패밀리 링크) / 4 현황 집계표 / 5 기한 관리 / 6 비용 원장(출원·등록 탭) / 7 비용 통계·예산 / 8 대사 / 9 발명자·포상(사람 목록, 개인 페이지, 포상 원장, 병합) / 10 대리인 / 11 엑셀 가져오기·내보내기(업로드→diff→충돌→적용) / 12 데이터 점검 / 13 변경 이력 / 14 관리자 설정. 알림 종: HTMX 5분 폴링.

## 6. 엑셀 내보내기·재업로드
- template 없이 openpyxl로 원본과 유사한 서식 생성(헤더 색, 열너비, 섹션별 합계행). R/S는 원본과 같은 SUMIFS 수식, override 행만 값.
- 숨김 시트 `_meta`(export_id, 생성시각), 숨김 열 `_id`(각 행의 DB id)와 `_ver`.
- 재업로드: 같은 파서로 staging → 특허는 `_id` 있으면 id, 없으면 (kind,no,dup_seq) 매칭; 원장은 `_id` 또는 지문(ledger, written_date, no, kind, content, total). export_log 스냅샷 기준 3-way: 엑셀만 변경→반영, 웹만 변경→유지, 양쪽 다름→충돌(행·필드별 선택). 삭제 후보는 기본 체크 해제. 적용 전 자동 백업, 단일 트랜잭션, audit batch_id.
- 비용 없는 '송부용' 내보내기(viewer 허용 가능).

## 7. 백업
매일 12:30·18:30(설정), 기동 시 마지막 백업 24h 초과면 즉시, 가져오기·복원 전. `sqlite3.backup()` → integrity_check → `patent_YYYYMMDD_HHMM.db`, 전체 xlsx, 첨부 증분 복사, manifest.json. 로컬 `data/backups` + 설정 경로(UNC 가능) 양쪽. 일일 30 + 월말 12 보존. 실패 → backup_log + 배너. `scripts/restore.bat`, 관리자 화면 복원, xlsx로 재구축.

## 8. 폴더 구조 (patent_web/)
```
run.bat install.bat requirements.txt README_운영.md serve.py manage.py config.example.toml
instance/ (config.toml, secret.key — gitignore)
app/__init__.py db.py config.py
app/models/ (patent.py ledger.py people.py rules.py system.py __init__.py)
app/services/ (costs.py deadlines.py stats.py forecast.py inventors.py audit.py backup.py alerts.py)
app/excel/ (common.py layout.py cleaning.py importer.py diff.py exporter.py)
app/auth/ (roles.py views.py)
app/views/ (dashboard patents ledger agents deadlines stats people imports issues history admin api reconcile summary).py
app/templates/<영역>/*.html, app/templates/base.html, app/templates/components/*.html
app/static/css/app.css print.css, app/static/js/app.js grid.js, app/static/vendor/*
migrations/001_init.sql
scripts/restore.bat install_service.bat
tests/ (conftest.py, fixtures/mini.xlsx 생성 스크립트 fixtures/make_mini.py)
data/ (gitignore: patent.db attachments/ exports/ backups/)
```
