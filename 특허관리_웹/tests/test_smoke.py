"""WP0 기반 스모크 테스트: 앱 기동, 블루프린트, 마이그레이션, 모델-SQL 일치, 권한, 감사로그, 엑셀 헬퍼."""
from __future__ import annotations

import inspect
import time
from datetime import date, datetime

import openpyxl
import pytest
from flask import render_template_string
from sqlalchemy import inspect as sa_inspect

from app import BLUEPRINTS, create_app
from app.auth import roles
from app.db import Base, get_engine, run_migrations
from app.nav import NAV_ITEMS
from tests.conftest import PASSCODES, set_passcodes, set_role


# ───────────────────────── 기동·마이그레이션 ─────────────────────────
def test_app_boots_and_migrates(app):
    assert app.extensions["migrations_applied"] == ["001_init.sql"]
    assert app.config["DB_PATH"].exists()
    with get_engine(app).connect() as c:
        assert c.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
        assert c.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1


def test_migrations_idempotent(app, tmp_path):
    assert run_migrations(get_engine(app), app.config["migrations_dir"]) == []
    # 같은 data_dir 로 앱을 다시 만들어도 재적용하지 않는다
    app2 = create_app({"data_dir": str(tmp_path / "data"), "instance_dir": str(tmp_path / "instance")})
    try:
        assert app2.extensions["migrations_applied"] == []
    finally:
        app2.extensions["db_engine"].dispose()


def test_seed_data(db):
    from app.models import AnnuityRule, CodeBusinessUnit, CodeStatus, Country, TermRule

    assert {c.name for c in db.query(CodeStatus)} == {"출원", "공개", "등록", "거절", "포기", "취소", "이전", "소멸", "말소"}
    assert db.get(CodeStatus, "등록").color == "#16a34a"
    assert [c.code for c in db.query(Country).order_by(Country.sort)] == ["한국", "독일", "미국", "중국", "일본", "대만", "PCT", "유럽"]
    assert {b.name for b in db.query(CodeBusinessUnit)} == {"반도체", "GE(PSC)", "GE"}
    assert {(t.kind, t.base, t.years) for t in db.query(TermRule)} == {
        ("특허", "FILE", 20), ("디자인", "FILE", 20), ("실용신안", "FILE", 10), ("상표", "REG", 10)}
    rules = {(r.country, r.kind): r for r in db.query(AnnuityRule)}
    assert rules[("한국", None)].rule == "YEARLY" and rules[("한국", None)].start_year == 4
    assert rules[("일본", None)].base == "REG" and rules[("대만", None)].start_year == 4
    assert rules[("미국", None)].rule == "US_MAINT" and rules[("미국", None)].months == [42, 90, 138]
    assert rules[("중국", None)].base == "FILE" and rules[("중국", None)].rule == "YEARLY"
    assert rules[("독일", None)].start_year == 3 and rules[("유럽", None)].start_year == 3
    assert rules[("PCT", None)].rule == "NONE"
    assert rules[(None, "상표")].rule == "TM_RENEW"


def test_models_match_sql_schema(app):
    """SQLAlchemy 모델 컬럼 == 001_init.sql 테이블 컬럼 (이름·PK·NOT NULL)."""
    insp = sa_inspect(get_engine(app))
    db_tables = set(insp.get_table_names()) - {"schema_version", "sqlite_sequence"}
    model_tables = set(Base.metadata.tables)
    assert db_tables == model_tables, (db_tables ^ model_tables)
    for name, table in Base.metadata.tables.items():
        db_cols = {c["name"]: c for c in insp.get_columns(name)}
        assert set(db_cols) == {c.name for c in table.columns}, name
        db_pk = set(insp.get_pk_constraint(name)["constrained_columns"])
        assert db_pk == {c.name for c in table.primary_key.columns}, name
        for col in table.columns:
            if col.primary_key:
                continue
            assert db_cols[col.name]["nullable"] == col.nullable, f"{name}.{col.name} nullable"


def test_model_roundtrip(db):
    from app.models import LedgerEntry, Patent, model_to_dict

    p = Patent(kind="특허", no=1, status="등록", filed_date=date(2020, 1, 2), title="테스트")
    db.add(p)
    db.flush()
    assert p.version == 1 and p.dup_seq == 0 and isinstance(p.created_at, datetime)
    le = LedgerEntry(ledger="APP", no=1, kind="특허", fee=100000, official_fee=46000, remit_fee=0)
    le.recompute_total()
    db.add(le)
    db.flush()
    assert le.vat == 10000 and le.total == 146000
    d = model_to_dict(p, iso=True)
    assert d["filed_date"] == "2020-01-02" and d["kind"] == "특허"
    assert p.label == "특허 #1"


# ───────────────────────── 블루프린트·화면 ─────────────────────────
def test_all_blueprints_registered(app):
    names = set(app.blueprints)
    expected = {m.rsplit(".", 1)[-1] for m in BLUEPRINTS} - {"views"} | {"auth"}
    assert expected <= names
    for bp_name in names:
        assert f"{bp_name}.index" in app.view_functions, bp_name


@pytest.mark.parametrize("item", NAV_ITEMS, ids=lambda i: i.endpoint)
def test_index_pages_as_viewer(client, item):
    resp = client.get(item.url_prefix if item.url_prefix == "/" else item.url_prefix + "/")
    if item.min_role == "viewer":
        assert resp.status_code == 200, item.endpoint
        assert "준비 중".encode() in resp.data or b"<main" in resp.data
    else:
        assert resp.status_code == 403, item.endpoint
        assert "권한이 필요합니다".encode() in resp.data


@pytest.mark.parametrize("item", NAV_ITEMS, ids=lambda i: i.endpoint)
def test_index_pages_as_admin(client, item):
    set_role(client, "admin", "관리자테스트")
    resp = client.get(item.url_prefix if item.url_prefix == "/" else item.url_prefix + "/")
    assert resp.status_code == 200, item.endpoint
    html = resp.data.decode()
    assert "관리자테스트" in html and "status-colors" in html and ".chip.st-등록" in html


def test_finance_role_access(client):
    set_role(client, "finance")
    assert client.get("/ledger/").status_code == 200
    assert client.get("/admin/").status_code == 403


def test_sidebar_hides_menu_by_role(client):
    html = client.get("/").data.decode()
    assert "특허 목록" in html and "관리자 설정" not in html and "비용 원장" not in html
    set_role(client, "finance")
    html = client.get("/").data.decode()
    assert "비용 원장" in html and "관리자 설정" not in html
    set_role(client, "admin")
    html = client.get("/").data.decode()
    assert "관리자 설정" in html and "데이터 점검" in html


def test_auth_and_api_index(client):
    assert client.get("/auth/").status_code == 200
    r = client.get("/api/")
    assert r.status_code == 200 and r.get_json()["role"] == "viewer"


def test_alerts_endpoint(client):
    r = client.get("/api/alerts")
    assert r.status_code == 200
    data = r.get_json()
    for k in ("overdue", "d30", "d90", "issues", "backup_failed", "total"):
        assert k in data
    r = client.get("/api/alerts", headers={"HX-Request": "true"})
    assert r.status_code == 200 and "알림".encode() in r.data


def test_require_role_json_for_api(tmp_path):
    app = create_app({"data_dir": str(tmp_path / "d"), "instance_dir": str(tmp_path / "i"), "SECRET_KEY": "x"})
    try:
        @app.get("/api/_fin_only")
        @roles.require_role("finance")
        def _fin_only():
            return {"ok": True}

        c = app.test_client()
        r = c.get("/api/_fin_only")
        assert r.status_code == 403 and r.get_json()["error"] == "forbidden"
        assert r.get_json()["required_role"] == "finance"
        set_role(c, "finance")
        assert c.get("/api/_fin_only").status_code == 200
    finally:
        app.extensions["db_engine"].dispose()


def test_404_page(client):
    r = client.get("/no-such-page")
    assert r.status_code == 404 and "찾을 수 없습니다".encode() in r.data


# ───────────────────────── 마스킹 ─────────────────────────
def test_mask_fields():
    data = {
        "id": 1, "title": "x", "app_cost": 10, "reg_cost": 20, "reg_cost_override": 5, "override_note": "n",
        "fee": 1, "vat": 2, "official_fee": 3, "remit_fee": 4, "total": 5, "amount": 6,
        "direct_phone": "p", "mobile": "m", "email": "e", "budget_cost": 7, "book_amount": 8,
        "rewards": [{"status": "지급", "amount": 300000}],
        "agent": {"name": "가나특허", "phone": "02", "email": "a@example.com"},
    }
    masked = roles.mask_fields("viewer", data)
    assert set(masked) == {"id", "title", "rewards", "agent"}
    assert masked["rewards"] == [{"status": "지급"}]
    assert masked["agent"] == {"name": "가나특허", "phone": "02"}
    assert data["fee"] == 1  # 원본 불변
    assert roles.mask_fields("finance", data) is data
    assert roles.mask_fields("admin", data) is data
    assert roles.visible_columns("viewer", ["no", "app_cost", "title", "fee"]) == ["no", "title"]


def test_role_helpers():
    assert roles.has_role("viewer", "viewer")
    assert not roles.has_role("finance", "viewer")
    assert roles.has_role("finance", "admin")
    assert not roles.has_role("admin", "finance")


# ───────────────────────── 권한 전환·잠금 ─────────────────────────
def test_unlock_without_passcode_set(client):
    r = client.post("/auth/unlock", json={"role": "admin", "passcode": "whatever"})
    assert r.status_code == 400 and "set-passcode" in r.get_json()["message"]


def test_unlock_success_and_lock(app, client):
    set_passcodes(app)
    r = client.post("/auth/unlock", json={"role": "finance", "passcode": PASSCODES["finance"], "actor_name": "김재경"})
    assert r.status_code == 200 and r.get_json()["ok"] and r.get_json()["role"] == "finance"
    assert client.get("/ledger/").status_code == 200
    html = client.get("/").data.decode()
    assert "김재경" in html and "재경" in html
    r = client.post("/auth/lock", json={})
    assert r.get_json()["role"] == "viewer"
    assert client.get("/ledger/").status_code == 403


def test_unlock_form_post_redirects(app, client):
    set_passcodes(app)
    r = client.post("/auth/unlock", data={"role": "admin", "passcode": PASSCODES["admin"]})
    assert r.status_code == 302
    assert client.get("/admin/").status_code == 200


def test_unlock_wrong_passcode_and_lockout(app, client):
    from app.db import session_scope
    from app.models import AuditLog

    set_passcodes(app)
    for i in range(1, roles.MAX_FAILS):
        r = client.post("/auth/unlock", json={"role": "admin", "passcode": "wrong"})
        assert r.status_code == 401 and r.get_json()["fails"] == i
    r = client.post("/auth/unlock", json={"role": "admin", "passcode": "wrong"})
    assert r.status_code == 429 and "잠겼" in r.get_json()["message"]
    # 잠금 중에는 올바른 암호도 거부
    r = client.post("/auth/unlock", json={"role": "admin", "passcode": PASSCODES["admin"]})
    assert r.status_code == 429
    assert client.get("/admin/").status_code == 403
    with session_scope(app) as s:
        actions = [a.action for a in s.query(AuditLog).filter_by(entity="auth").order_by(AuditLog.id)]
    assert actions == ["login_fail"] * (roles.MAX_FAILS - 1) + ["lockout"]
    # 잠금 해제 후에는 성공
    roles.reset_lockouts()
    r = client.post("/auth/unlock", json={"role": "admin", "passcode": PASSCODES["admin"]})
    assert r.status_code == 200


def test_idle_timeout_reverts_to_viewer(app, client):
    set_role(client, "admin")
    assert client.get("/admin/").status_code == 200
    with client.session_transaction() as sess:
        sess[roles.SESSION_LAST_SEEN] = time.time() - (app.config["session_idle_minutes"] * 60 + 5)
    r = client.get("/admin/")
    assert r.status_code == 403
    with client.session_transaction() as sess:
        assert sess[roles.SESSION_ROLE] == "viewer"


def test_passcode_hash_is_scrypt(db):
    from app.models import get_setting
    roles.set_passcode(db, "finance", "abcd1234")
    assert get_setting(db, "passcode_finance").startswith("scrypt:")
    assert roles.check_passcode(db, "finance", "abcd1234")
    assert not roles.check_passcode(db, "finance", "nope")
    assert not roles.check_passcode(db, "admin", "abcd1234")
    with pytest.raises(ValueError):
        roles.set_passcode(db, "viewer", "abcd1234")


# ───────────────────────── 감사로그 ─────────────────────────
def test_audit_diff_and_log(db):
    from app.models import AuditLog
    from app.services import audit

    before = {"id": 7, "status": "출원", "title": "A", "reg_date": None, "updated_at": 1, "remark": ""}
    after = {"id": 7, "status": "등록", "title": "A", "reg_date": date(2024, 5, 1), "updated_at": 2, "remark": None}
    fields = audit.diff_and_log(db, "patent", before, after, batch_id=3)
    assert fields == ["status", "reg_date"]
    rows = db.query(AuditLog).order_by(AuditLog.id).all()
    assert [(r.field, r.old, r.new) for r in rows] == [("status", "출원", "등록"), ("reg_date", None, "2024-05-01")]
    assert rows[0].entity_id == "7" and rows[0].batch_id == "3" and rows[0].role == "admin"
    audit.diff_and_log(db, "patent", None, {"id": 8, "title": "새 특허"})
    assert db.query(AuditLog).filter_by(entity_id="8").one().action == "create"


def test_audit_captures_request_context(app, client):
    from app.db import get_session
    from app.models import AuditLog
    from app.services import audit

    set_role(client, "finance", "홍길동")
    with client:
        client.get("/")
        s = get_session()
        audit.log(s, "ledger_entry", 5, "update", "fee", 1, 2)
        s.commit()
        row = s.query(AuditLog).one()
    assert (row.role, row.actor_name, row.client_ip, row.old, row.new) == ("finance", "홍길동", "127.0.0.1", "1", "2")


# ───────────────────────── 템플릿 매크로 ─────────────────────────
def test_component_macros_render(app):
    tpl = """{% from "components/macros.html" import status_chip, kpi_card, dday_badge, pagination, empty_state, modal, money %}
    {{ status_chip('등록') }}|{{ status_chip(None) }}|{{ kpi_card('등록', 140, sub='건', tone='good') }}
    |{{ dday_badge(-3) }}|{{ dday_badge(0) }}|{{ dday_badge(45) }}|{{ dday_badge(None, note='해당없음') }}
    |{{ money(1234567) }}|{{ empty_state('없음') }}|{{ pagination(2, 5) }}
    {% call modal('t', '제목') %}본문{% endcall %}"""
    with app.test_request_context("/patents/?q=x&page=2"):
        html = render_template_string(tpl)
    assert 'chip st-등록' in html and "미정" in html and "kpi-good" in html
    assert "band-overdue" in html and "D+3" in html and "D-DAY" in html and "band-d90" in html
    assert "1,234,567" in html and "page=3" in html and "q=x" in html and "본문" in html


# ───────────────────────── 엑셀 헬퍼 ─────────────────────────
def test_excel_common_helpers():
    from app.excel.common import blank_to_none, int_str, is_formula, looks_like_date_serial, nz, num, to_date, to_int

    assert nz(None) == "" and nz("  가나 　") == "가나" and nz(5) == 5
    assert blank_to_none("  ") is None
    assert num("1,234원") == 1234.0 and num("abc") is None and num(True) is None and num("=A1") is None
    assert to_int("1,500.6") == 1501
    assert int_str(1020150029876.0) == "1020150029876" and int_str("15/123,456") == "15/123,456"
    assert to_date(datetime(2020, 1, 2, 3, 4)) == date(2020, 1, 2)
    assert to_date("2020.1.2") == date(2020, 1, 2)
    assert to_date("2020-01-02 00:00:00") == date(2020, 1, 2)
    assert to_date("20200102") == date(2020, 1, 2)
    assert to_date("20.01.02") == date(2020, 1, 2)
    assert to_date("2020년 1월 2일") == date(2020, 1, 2)
    assert to_date(45224) == date(2023, 10, 25)
    assert to_date(45224, allow_serial=False) is None
    assert to_date("6,17 메일") is None and to_date("2020-13-45") is None
    assert looks_like_date_serial(45224) and not looks_like_date_serial(300)
    assert is_formula("=SUM(A1)") and not is_formula("합계")


def test_mini_fixture_structure(mini_xlsx):
    import sys
    sys.path.insert(0, str(mini_xlsx.parent))
    import make_mini
    from app.excel import layout
    from app.excel.common import find_sheet, read_table

    exp = make_mini.expected()
    wb = openpyxl.load_workbook(mini_xlsx)  # 수식 그대로
    assert wb.sheetnames == exp["sheet_names"]
    assert {ws.title for ws in wb.worksheets if ws.sheet_state == "hidden"} == {"스케줄러", "특허리스트 송부", "설정"}
    reg = find_sheet(wb, layout.SHEET_REG_LEDGER_PREFIX)
    assert reg.title == layout.REG_LEDGER_SHEET_NAME and reg.title.endswith(" ")
    master = find_sheet(wb, layout.SHEET_MASTER)
    headers = [master.cell(row=layout.MASTER_HEADER_ROW, column=i).value for i in range(1, 26)]
    assert headers == [h for h, _ in layout.MASTER_COLUMNS.values()]
    assert master["S9"].value == 1250000 and str(master["S10"].value) == "880000"   # 하드코딩 S
    assert str(master["R4"].value).startswith("=SUMIFS(")
    wb.close()

    header, rows = read_table(mini_xlsx, "작성일", sheet=layout.SHEET_APP_LEDGER_PREFIX, data_only=False)
    assert header[:15] == [h for h, _ in layout.LEDGER_COLUMNS.values()]
    assert len(rows) == exp["app_ledger_rows"] and rows[0]["_row"] == 2
    assert exp["patent_rows"] == 23 and exp["placeholder_rows"] == 2
    assert exp["reg_cost"][("특허", 6)] == 1250000


# ───────────────────────── 계약(시그니처) ─────────────────────────
CONTRACTS = {
    "app.services.costs": {"patent_costs": ["session"], "costs_for": ["session", "patent"], "reconcile_table": ["session"]},
    "app.services.deadlines": {"compute": ["patent", "rules", "today", "acks"], "compute_all": ["session", "today"]},
    "app.services.stats": {"count_table": ["session"], "status_counts": ["session"],
                           "cost_pivot": ["session", "axis", "ledger", "year_basis"]},
    "app.services.forecast": {"forecast_next_year": ["session", "year"]},
    "app.services.alerts": {"alert_counts": ["session", "role"]},
    "app.services.inventors": {"parse_inventors": ["raw"], "sync_patent_inventors": ["session", "patent"]},
    "app.services.backup": {"run_backup": ["reason", "app"], "start_scheduler": ["app"],
                            "last_backup_status": ["session"], "restore_backup": ["db_path", "app"]},
    "app.services.audit": {"log": ["session", "entity", "entity_id", "action", "field", "old", "new", "batch_id"],
                           "diff_and_log": ["session", "entity", "obj_before_dict", "obj_after_dict"]},
    "app.excel.importer": {"parse_workbook": ["path"], "apply_initial": ["session", "staging", "batch_id"]},
    "app.excel.exporter": {"export_full": ["session", "path", "role"], "export_send_list": ["session", "path"]},
    "app.excel.diff": {"build_diff": ["session", "staging"], "apply_diff": ["session", "diff", "choices", "actor"]},
}


@pytest.mark.parametrize("module", sorted(CONTRACTS))
def test_contract_signatures(module):
    import importlib
    mod = importlib.import_module(module)
    for fn_name, params in CONTRACTS[module].items():
        fn = getattr(mod, fn_name)
        names = list(inspect.signature(fn).parameters)
        assert names[: len(params)] == params, f"{module}.{fn_name}{names}"


def test_contract_dataclasses():
    from app.excel.diff import DiffResult
    from app.excel.importer import Staging
    from app.services.costs import CostPair
    from app.services.deadlines import DeadlineInfo, band_for
    from app.services.inventors import InventorToken

    assert not hasattr(CostPair(app=1, reg=2), "total")   # 출원(투자)/등록(지급수수료)은 합산하지 않는다
    assert CostPair().reg_overridden is False
    assert set(DeadlineInfo.__dataclass_fields__) == {"patent_id", "expiry_date", "next_due", "year_no", "dday", "note", "band"}
    assert [band_for(x) for x in (None, -1, 0, 30, 31, 90, 91)] == ["none", "overdue", "d30", "d30", "d90", "d90", "later"]
    assert InventorToken("홍길동", "REAL", "홍길동(실)").role == "REAL"
    assert set(Staging().__dict__) >= {"patents", "ledger", "agents", "settings", "reconcile", "issues"}
    assert DiffResult().items == []


# ───────────────────────── manage.py ─────────────────────────
def test_manage_set_passcode_and_stub(app, monkeypatch, capsys):
    import manage
    from app.db import session_scope

    monkeypatch.setattr(manage, "create_app", lambda: app)
    assert manage.main(["init-db"]) == 0
    assert manage.main(["set-passcode", "finance", "--value", "fin-9999"]) == 0
    with session_scope(app) as s:
        assert roles.check_passcode(s, "finance", "fin-9999")
    assert manage.main(["set-passcode", "admin", "--value", "1"]) == 1   # 너무 짧음
    # 아직 구현 전인 기능은 2 반환 (구현되면 0/1)
    rc = manage.main(["backup"])
    assert rc in (0, 1, 2)
