-- 001_init.sql — 특허관리 웹 초기 스키마 (DESIGN.md §2)
-- 금액: INTEGER(원), 날짜: DATE('YYYY-MM-DD'), 시각: TIMESTAMP('YYYY-MM-DD HH:MM:SS', 로컬시각)
-- 이 파일은 db.run_migrations() 가 단일 트랜잭션으로 실행한다. PRAGMA 금지.
-- SQLAlchemy 모델(app/models/*.py)과 반드시 일치시킬 것 (tests/test_smoke.py 가 검사).

-- ───────────────────────── 코드/기준 ─────────────────────────
CREATE TABLE code_status (
    name  TEXT PRIMARY KEY,
    color TEXT NOT NULL,
    sort  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE code_business_unit (
    name TEXT PRIMARY KEY,
    sort INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE country (
    code TEXT PRIMARY KEY,           -- 한글 국가명 (한국/미국/…)
    sort INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE term_rule (
    kind  TEXT PRIMARY KEY,          -- 특허/실용신안/디자인/상표
    base  TEXT NOT NULL CHECK (base IN ('REG','FILE')),
    years INTEGER NOT NULL
);

CREATE TABLE annuity_rule (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    country       TEXT,              -- NULL = 모든 국가 (상표 갱신 규칙처럼 구분 단위 규칙)
    kind          TEXT,              -- NULL = 모든 구분 (상표는 별도 행)
    base          TEXT NOT NULL CHECK (base IN ('REG','FILE')),
    rule          TEXT NOT NULL CHECK (rule IN ('YEARLY','US_MAINT','TM_RENEW','NONE')),
    start_year    INTEGER,
    months_json   TEXT,              -- US_MAINT: [42,90,138] / TM_RENEW: [120]
    accuracy_note TEXT,
    active        INTEGER NOT NULL DEFAULT 1
);

-- ───────────────────────── 대리인 ─────────────────────────
CREATE TABLE agent (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL UNIQUE,
    aliases       TEXT,              -- JSON 배열 (예: ["jm","JM특허"])
    phone         TEXT,
    fax           TEXT,
    homepage      TEXT,
    contact_name  TEXT,
    contact_title TEXT,
    contact_dept  TEXT,
    direct_phone  TEXT,              -- 개인정보: finance/admin 만
    mobile        TEXT,              -- 개인정보
    email         TEXT,              -- 개인정보
    address       TEXT,
    note          TEXT
);

-- ───────────────────────── 특허 마스터 ─────────────────────────
CREATE TABLE patent (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    kind              TEXT NOT NULL,             -- 특허/실용신안/디자인/상표 (C열 기준)
    no                INTEGER NOT NULL,          -- 섹션별 NO
    dup_seq           INTEGER NOT NULL DEFAULT 0,-- 같은 (kind,no) 중복 시 0,1,2…
    mgmt_no           TEXT,
    status            TEXT,
    filed_date        DATE,
    app_no            TEXT,
    reg_date          DATE,
    reg_date_raw      TEXT,                      -- 날짜로 해석 못 한 원문 ('6,17 메일')
    reg_no            TEXT,
    applicants        TEXT,
    agent_id          INTEGER REFERENCES agent(id) ON DELETE SET NULL,
    agent_name        TEXT,
    country           TEXT,
    inventors_raw     TEXT,
    title             TEXT,
    family_parent_id  INTEGER REFERENCES patent(id) ON DELETE SET NULL,
    family_raw        TEXT,
    equipment         TEXT,
    remark            TEXT,
    business_unit     TEXT,
    reg_cost_override INTEGER,                   -- S열이 수식이 아닌 행의 값
    override_note     TEXT,
    abandon_date      DATE,
    sheet_order       INTEGER,
    source_row        INTEGER,
    raw_json          TEXT,
    version           INTEGER NOT NULL DEFAULT 1,
    created_at        TIMESTAMP NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at        TIMESTAMP NOT NULL DEFAULT (datetime('now','localtime')),
    deleted_at        TIMESTAMP,
    UNIQUE (kind, no, dup_seq)
);
CREATE INDEX ix_patent_status  ON patent(status);
CREATE INDEX ix_patent_country ON patent(country);
CREATE INDEX ix_patent_agent   ON patent(agent_id);

-- ───────────────────────── 비용 원장 ─────────────────────────
CREATE TABLE ledger_entry (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ledger       TEXT NOT NULL CHECK (ledger IN ('APP','REG')),
    written_date DATE,
    no           INTEGER,
    kind         TEXT,
    agent_text   TEXT,
    agent_id     INTEGER REFERENCES agent(id) ON DELETE SET NULL,
    status_at    TEXT,                 -- E열 상태(출원·등록·…) — 등록비용 집계 시 patent.status 와 비교
    content      TEXT,
    fee          INTEGER,              -- 수임료
    vat          INTEGER,              -- 부가세
    official_fee INTEGER,              -- 관납료&연차료
    remit_fee    INTEGER,              -- 송금수수료
    total        INTEGER,              -- 합계(세액제외)
    total_only   INTEGER NOT NULL DEFAULT 0,  -- 1 = 합계만 있는 과거 행
    paid_date    DATE,
    invoice_date DATE,
    receipt_date DATE,
    note         TEXT,
    markers      TEXT,                 -- '*' 표식 원문 등
    patent_id    INTEGER REFERENCES patent(id) ON DELETE SET NULL,  -- 참고용 (집계는 (no,kind))
    source_row   INTEGER,
    raw_json     TEXT,
    version      INTEGER NOT NULL DEFAULT 1,
    created_at   TIMESTAMP NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at   TIMESTAMP NOT NULL DEFAULT (datetime('now','localtime')),
    deleted_at   TIMESTAMP
);
CREATE INDEX ix_ledger_key  ON ledger_entry(ledger, kind, no);
CREATE INDEX ix_ledger_date ON ledger_entry(written_date);

-- ───────────────────────── 사람·발명자·포상 ─────────────────────────
CREATE TABLE person (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    name   TEXT NOT NULL,
    dept   TEXT,
    note   TEXT,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX ix_person_name ON person(name);

CREATE TABLE patent_inventor (
    patent_id INTEGER NOT NULL REFERENCES patent(id) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES person(id) ON DELETE CASCADE,
    role      TEXT NOT NULL CHECK (role IN ('REAL','NOMINAL')),
    share_pct REAL,
    ord       INTEGER NOT NULL DEFAULT 0,
    raw_token TEXT,
    PRIMARY KEY (patent_id, person_id)
);
CREATE INDEX ix_inventor_person ON patent_inventor(person_id);

CREATE TABLE reward (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    patent_id INTEGER NOT NULL REFERENCES patent(id) ON DELETE CASCADE,
    type      TEXT NOT NULL CHECK (type IN ('APP','REG')),
    person_id INTEGER REFERENCES person(id) ON DELETE SET NULL,  -- NULL = 발명자 전체
    status    TEXT NOT NULL CHECK (status IN ('무','지급','미정','거절')),
    amount    INTEGER,
    paid_date DATE,
    paid_raw  TEXT,
    note      TEXT
);
CREATE INDEX ix_reward_patent ON reward(patent_id);

-- ───────────────────────── 첨부·기한 ─────────────────────────
CREATE TABLE attachment (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    patent_id   INTEGER NOT NULL REFERENCES patent(id) ON DELETE CASCADE,
    category    TEXT NOT NULL DEFAULT '기타',   -- 등록증/명세서/기타
    orig_name   TEXT NOT NULL,
    stored_path TEXT NOT NULL,
    sha256      TEXT,
    size        INTEGER,
    mime        TEXT,
    uploaded_at TIMESTAMP NOT NULL DEFAULT (datetime('now','localtime')),
    uploader    TEXT
);
CREATE INDEX ix_attachment_patent ON attachment(patent_id);

CREATE TABLE deadline_ack (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    patent_id INTEGER NOT NULL REFERENCES patent(id) ON DELETE CASCADE,
    due_date  DATE NOT NULL,
    state     TEXT NOT NULL CHECK (state IN ('납부완료','포기예정','검토중')),
    note      TEXT,
    ts        TIMESTAMP NOT NULL DEFAULT (datetime('now','localtime')),
    actor     TEXT
);
CREATE INDEX ix_deadline_ack_patent ON deadline_ack(patent_id, due_date);

-- ───────────────────────── 대사 ─────────────────────────
CREATE TABLE reconcile_book (
    kind        TEXT NOT NULL,
    scope       TEXT NOT NULL CHECK (scope IN ('등록','출원중')),
    book_amount INTEGER,
    PRIMARY KEY (kind, scope)
);

-- ───────────────────────── 시스템 ─────────────────────────
CREATE TABLE audit_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TIMESTAMP NOT NULL DEFAULT (datetime('now','localtime')),
    role       TEXT,
    actor_name TEXT,
    client_ip  TEXT,
    hostname   TEXT,
    entity     TEXT NOT NULL,       -- 'patent','ledger_entry','auth',…
    entity_id  TEXT,                -- 복합키도 담을 수 있도록 TEXT
    action     TEXT NOT NULL,       -- create/update/delete/import/login_fail/…
    field      TEXT,
    old        TEXT,
    new        TEXT,
    batch_id   TEXT
);
CREATE INDEX ix_audit_entity ON audit_log(entity, entity_id);
CREATE INDEX ix_audit_ts     ON audit_log(ts);
CREATE INDEX ix_audit_batch  ON audit_log(batch_id);

CREATE TABLE import_batch (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    filename        TEXT,
    sha256          TEXT,
    ts              TIMESTAMP NOT NULL DEFAULT (datetime('now','localtime')),
    actor           TEXT,
    status          TEXT NOT NULL DEFAULT 'preview' CHECK (status IN ('preview','applied','rolled_back')),
    summary_json    TEXT,
    pre_backup_path TEXT
);

CREATE TABLE export_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TIMESTAMP NOT NULL DEFAULT (datetime('now','localtime')),
    role        TEXT,
    filename    TEXT,
    snapshot_gz BLOB
);

CREATE TABLE data_issue (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id    INTEGER REFERENCES import_batch(id) ON DELETE SET NULL,
    entity      TEXT,
    entity_id   INTEGER,
    sheet       TEXT,
    row         INTEGER,
    col         TEXT,
    rule_code   TEXT NOT NULL,
    severity    TEXT NOT NULL CHECK (severity IN ('auto_fixed','review')),
    raw_value   TEXT,
    suggested   TEXT,
    resolution  TEXT,
    resolved_by TEXT,
    resolved_at TIMESTAMP
);
CREATE INDEX ix_issue_batch  ON data_issue(batch_id);
CREATE INDEX ix_issue_entity ON data_issue(entity, entity_id);

CREATE TABLE setting (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE saved_filter (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    owner_name TEXT,
    is_shared  INTEGER NOT NULL DEFAULT 0,
    query_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE backup_log (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TIMESTAMP NOT NULL DEFAULT (datetime('now','localtime')),
    reason  TEXT,                     -- scheduled/startup/pre_import/pre_restore/manual
    status  TEXT NOT NULL,            -- ok/failed
    path    TEXT,
    message TEXT,
    size    INTEGER
);

-- ───────────────────────── 기초 데이터 ─────────────────────────
-- 상태 칩 색 (DESIGN §5): 등록 녹색, 출원 파랑, 공개 하늘, 포기 회색, 소멸 진회색,
-- 취소·거절 빨강, 이전 보라, 말소 회색(취소선은 CSS)
INSERT INTO code_status(name, color, sort) VALUES
    ('출원', '#2563eb', 1),
    ('공개', '#0ea5e9', 2),
    ('등록', '#16a34a', 3),
    ('거절', '#dc2626', 4),
    ('포기', '#9ca3af', 5),
    ('취소', '#dc2626', 6),
    ('이전', '#7c3aed', 7),
    ('소멸', '#4b5563', 8),
    ('말소', '#9ca3af', 9);

INSERT INTO code_business_unit(name, sort) VALUES
    ('반도체', 1),
    ('GE(PSC)', 2),
    ('GE', 3);

-- 특허리스트 건수표 행 순서와 동일
INSERT INTO country(code, sort) VALUES
    ('한국', 1),
    ('독일', 2),
    ('미국', 3),
    ('중국', 4),
    ('일본', 5),
    ('대만', 6),
    ('PCT', 7),
    ('유럽', 8);

INSERT INTO term_rule(kind, base, years) VALUES
    ('특허',     'FILE', 20),
    ('디자인',   'FILE', 20),
    ('실용신안', 'FILE', 10),
    ('상표',     'REG',  10);   -- 10년 단위 갱신(무기한)

-- 연차료 규칙 (DESIGN §3). 조회 우선순위: (국가,구분) > (NULL,구분) > (국가,NULL)
INSERT INTO annuity_rule(country, kind, base, rule, start_year, months_json, accuracy_note, active) VALUES
    ('한국', NULL,  'REG',  'YEARLY',   4,    NULL,           '등록일 응당일, 4년차부터(설정등록 시 1~3년차 일괄납부)', 1),
    ('일본', NULL,  'REG',  'YEARLY',   4,    NULL,           '등록일 응당일, 4년차부터', 1),
    ('대만', NULL,  'REG',  'YEARLY',   4,    NULL,           '등록일 응당일, 4년차부터', 1),
    ('미국', NULL,  'REG',  'US_MAINT', NULL, '[42, 90, 138]','등록 후 3.5/7.5/11.5년 유지료', 1),
    ('중국', NULL,  'FILE', 'YEARLY',   NULL, NULL,           '출원일 응당일(등록 후 매년)', 1),
    ('독일', NULL,  'FILE', 'YEARLY',   3,    NULL,           '출원일 응당일, 3년차부터', 1),
    ('유럽', NULL,  'FILE', 'YEARLY',   3,    NULL,           '출원일 응당일, 3년차부터(EP 출원 계속 중)', 1),
    ('PCT',  NULL,  'FILE', 'NONE',     NULL, NULL,           '국제출원 — 연차료 해당없음', 1),
    (NULL,   '상표','REG',  'TM_RENEW', NULL, '[120]',        '등록일+10년 단위 존속기간 갱신', 1);
