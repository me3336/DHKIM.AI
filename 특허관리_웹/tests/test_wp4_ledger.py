"""WP4 — 비용 원장·대리인·대사 테스트."""
from __future__ import annotations

import io
from datetime import date

import openpyxl
import pytest

from app.db import session_scope
from app.models import Agent, AuditLog, LedgerEntry, Patent, ReconcileBook
from app.views.ledger import annuity_content, annuity_year, calc_vat


@pytest.fixture()
def seeded(app):
    """특허 2건 + 대리인 1곳(별칭 jm) + 원장 2행."""
    with session_scope(app) as s:
        jm = Agent(name="JM", aliases=["jm", "제이엠"], phone="02-111-2222", contact_name="김담당",
                   contact_title="과장", mobile="010-1234-5678", direct_phone="02-333-4444", email="kim@jm.test",
                   address="서울", note="주거래")
        s.add(jm)
        s.flush()
        s.add_all([
            Patent(kind="특허", no=1, status="등록", title="반도체 장치", agent_name="jm",
                   filed_date=date(2015, 3, 10), country="한국"),
            Patent(kind="특허", no=2, status="출원", title="세정 방법", agent_id=jm.id, agent_name="JM"),
            Patent(kind="상표", no=1, status="등록", title="상표A"),
        ])
        s.add_all([
            LedgerEntry(ledger="APP", written_date=date(2024, 1, 5), no=1, kind="특허", agent_text="jm",
                        content="출원", fee=1000, vat=100, official_fee=500, remit_fee=0, total=1500,
                        paid_date=date(2024, 1, 20)),
            LedgerEntry(ledger="REG", written_date=date(2025, 2, 1), no=1, kind="특허", agent_text="지로",
                        content="연차료", official_fee=300, total=300),
        ])
    return app


# ───────────────────────── 권한 ─────────────────────────
@pytest.mark.parametrize("path", ["/ledger/", "/ledger/data", "/ledger/export.xlsx", "/reconcile/",
                                  "/ledger/patents/search?q=1"])
def test_viewer_forbidden(client, seeded, path):
    assert client.get(path).status_code == 403


def test_viewer_cannot_write(client, seeded):
    r = client.post("/ledger/entries", json={"ledger": "APP", "fee": 1})
    assert r.status_code == 403
    r = client.post("/reconcile/book", json={"kind": "특허", "scope": "등록", "book_amount": 1})
    assert r.status_code == 403


def test_pages_render_for_finance(as_role, seeded, monkeypatch):
    from app.services import costs
    monkeypatch.setattr(costs, "reconcile_table", lambda s: [])
    c = as_role("finance")
    for path in ("/ledger/", "/ledger/?tab=REG", "/reconcile/", "/agents/", "/agents/1"):
        r = c.get(path)
        assert r.status_code == 200, path


def test_agents_masked_for_viewer(client, seeded):
    r = client.get("/agents/?format=json")
    assert r.status_code == 200
    a = r.get_json()["items"][0]["agent"]
    assert a["name"] == "JM" and a["phone"] == "02-111-2222" and a["address"] == "서울"
    for k in ("mobile", "direct_phone", "email", "contact_name", "contact_title"):
        assert k not in a
    html = client.get("/agents/").get_data(as_text=True)
    assert "010-1234-5678" not in html and "kim@jm.test" not in html and "김담당" not in html
    html = client.get("/agents/1").get_data(as_text=True)
    assert "010-1234-5678" not in html and "kim@jm.test" not in html
    d = client.get("/agents/1?format=json").get_json()
    assert "mobile" not in d["agent"] and d["year_totals"] == {}


def test_agents_full_for_finance(as_role, seeded):
    c = as_role("finance")
    it = c.get("/agents/?format=json").get_json()["items"][0]
    assert it["agent"]["mobile"] == "010-1234-5678" and it["agent"]["contact_name"] == "김담당"
    # 특허 #1 은 agent_name 'jm'(별칭) → 매칭, #2 는 agent_id
    assert it["status_counts"] == {"등록": 1, "출원": 1}
    assert it["year_totals"] == {"APP": {"2024": 1500}, "REG": {}}   # 출원/등록 원장은 따로 집계


def test_agent_admin_crud(as_role, seeded, app):
    c = as_role("finance")
    assert c.post("/agents/new", data={"name": "X"}).status_code == 403
    c = as_role("admin")
    r = c.post("/agents/new", data={"name": "마크프로", "aliases": "mark, 마크"})
    assert r.status_code == 302
    # 별칭 충돌
    r = c.post("/agents/new", data={"name": "기타", "aliases": "JM"})
    assert r.status_code == 400
    with session_scope(app) as s:
        a = s.query(Agent).filter_by(name="마크프로").one()
        assert a.aliases == ["mark", "마크"]
        aid = a.id
    r = c.post(f"/agents/{aid}/edit", data={"name": "마크프로", "aliases": "mark", "phone": "02"})
    assert r.status_code == 302
    r = c.post(f"/agents/{aid}/delete")
    assert r.status_code == 302
    with session_scope(app) as s:
        assert s.get(Agent, aid) is None
        acts = [x.action for x in s.query(AuditLog).filter_by(entity="agent")]
        assert acts.count("create") == 1 and "update" in acts and "delete" in acts


def test_user_input_is_escaped(as_role, seeded, app):
    """XSS: 대리인 비고·별칭, 원장 내용의 HTML 은 이스케이프되어 출력된다."""
    payload = '<script>alert(1)</script>'
    with session_scope(app) as s:
        a = s.query(Agent).filter_by(name="JM").one()
        a.note = payload
        a.aliases = ["jm", '<img src=x onerror=alert(1)>']
    c = as_role("admin")
    for path in ("/agents/", "/agents/1", "/agents/1/edit"):
        html = c.get(path).get_data(as_text=True)
        assert payload not in html and "<img src=x" not in html, path
        assert "&lt;script&gt;" in html, path
    r = c.post("/ledger/entries", json={"ledger": "APP", "content": payload, "note": payload, "fee": 1})
    e = r.get_json()["entry"]
    assert e["content"] == payload          # JSON 은 원문 그대로 → 화면(ledger.js)은 textContent 로만 출력
    html = c.get("/ledger/").get_data(as_text=True)
    assert payload not in html


# ───────────────────────── 원장 CRUD ─────────────────────────
def test_calc_helpers():
    assert calc_vat(12345) == 1235          # 사사오입 (은행가 반올림 아님)
    assert calc_vat(None) is None
    assert annuity_year(date(2015, 3, 10), date(2025, 3, 9)) == 10
    assert annuity_year(date(2015, 3, 10), date(2025, 3, 10)) == 11
    assert annuity_content(292, 7) == "292번 특허 연차료(7년차)"


def test_ledger_data_filters(as_role, seeded):
    c = as_role("finance")
    d = c.get("/ledger/data?ledger=APP").get_json()
    assert d["count"] == 1 and d["rows"][0]["title"] == "반도체 장치"
    assert d["totals"]["total"] == 1500
    assert c.get("/ledger/data").get_json()["count"] == 2
    assert c.get("/ledger/data?year=2025").get_json()["count"] == 1
    assert c.get("/ledger/data?unpaid=1").get_json()["rows"][0]["agent_text"] == "지로"
    assert c.get("/ledger/data?agent=JM").get_json()["count"] == 1      # 'jm' 별칭 매칭
    assert c.get("/ledger/data?q=연차").get_json()["count"] == 1
    assert c.get("/ledger/data?kind=상표").get_json()["count"] == 0


def test_ledger_create_auto_vat_total(as_role, seeded, app):
    c = as_role("finance", "홍길동")
    r = c.post("/ledger/entries", json={
        "ledger": "APP", "written_date": "2025-05-01", "no": 2, "kind": "특허", "agent_text": "jm",
        "content": "출원비용", "fee": "1,234,567", "official_fee": 50000, "remit_fee": 3000, "total": 1,
    })
    assert r.status_code == 201, r.get_json()
    e = r.get_json()["entry"]
    assert e["vat"] == 123457 and e["total"] == 1234567 + 50000 + 3000
    assert e["title"] == "세정 방법" and e["version"] == 1
    with session_scope(app) as s:
        row = s.get(LedgerEntry, e["id"])
        assert row.agent_id is not None and row.patent_id is not None
        log = s.query(AuditLog).filter_by(entity="ledger_entry", entity_id=str(e["id"])).one()
        assert log.action == "create" and log.actor_name == "홍길동" and log.role == "finance"

    # vat 직접 입력은 그대로
    r = c.post("/ledger/entries", json={"ledger": "REG", "fee": 1000, "vat": 0})
    assert r.get_json()["entry"]["vat"] == 0
    # total_only: 합계 직접
    r = c.post("/ledger/entries", json={"ledger": "APP", "total_only": True, "total": "777"})
    assert r.get_json()["entry"]["total"] == 777
    r = c.post("/ledger/entries", json={"ledger": "APP", "total_only": True})
    assert r.status_code == 400
    # 검증 오류
    assert c.post("/ledger/entries", json={"ledger": "X"}).status_code == 400
    assert c.post("/ledger/entries", json={"ledger": "APP", "fee": "abc"}).status_code == 400
    assert c.post("/ledger/entries", json={"ledger": "APP", "paid_date": "2025-13-40"}).status_code == 400


def test_ledger_update_and_conflict(as_role, seeded, app):
    c = as_role("finance")
    with session_scope(app) as s:
        eid = s.query(LedgerEntry).filter_by(ledger="APP").one().id
    r = c.put(f"/ledger/entries/{eid}", json={"version": 1, "fee": 2000, "paid_date": ""})
    assert r.status_code == 200, r.get_json()
    e = r.get_json()["entry"]
    assert e["vat"] == 200 and e["total"] == 2500 and e["version"] == 2 and e["paid_date"] is None
    assert set(r.get_json()["changed"]) >= {"fee", "vat", "total", "paid_date"}
    # 오래된 version → 409
    r = c.put(f"/ledger/entries/{eid}", json={"version": 1, "fee": 1})
    assert r.status_code == 409 and r.get_json()["error"] == "conflict"
    with session_scope(app) as s:
        assert s.get(LedgerEntry, eid).fee == 2000
        fields = {x.field for x in s.query(AuditLog).filter_by(entity="ledger_entry", action="update")}
        assert {"fee", "vat", "total", "paid_date"} <= fields
    # 변경 없음 → version 유지
    r = c.put(f"/ledger/entries/{eid}", json={"version": 2, "fee": 2000})
    assert r.get_json()["entry"]["version"] == 2 and r.get_json()["changed"] == []


def test_ledger_soft_delete(as_role, seeded, app):
    c = as_role("finance")
    with session_scope(app) as s:
        eid = s.query(LedgerEntry).filter_by(ledger="REG").one().id
    assert c.delete(f"/ledger/entries/{eid}", json={"version": 99}).status_code == 409
    assert c.delete(f"/ledger/entries/{eid}", json={"version": 1}).status_code == 200
    assert c.get(f"/ledger/entries/{eid}").status_code == 404
    assert c.get("/ledger/data").get_json()["count"] == 1
    with session_scope(app) as s:
        assert s.get(LedgerEntry, eid).deleted_at is not None
        assert s.query(AuditLog).filter_by(entity="ledger_entry", action="delete").count() == 1


def test_patent_search_and_export(as_role, seeded):
    c = as_role("finance")
    items = c.get("/ledger/patents/search?q=1").get_json()["items"]
    assert {(i["kind"], i["no"]) for i in items} >= {("특허", 1), ("상표", 1)}
    assert c.get("/ledger/patents/search?q=세정").get_json()["items"][0]["no"] == 2
    p1 = next(i for i in items if i["kind"] == "특허")
    assert p1["annuity_year"] and p1["annuity_year"] >= 11

    r = c.get("/ledger/export.xlsx?ledger=APP")
    assert r.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(r.data))
    ws = wb.active
    assert ws.cell(1, 2).value == "작성일" and ws.cell(2, 5).value == "반도체 장치"
    assert ws.cell(2, 13).value == 1500 and ws.cell(3, 1).value == "합계"


# ───────────────────────── 대사 ─────────────────────────
def test_reconcile_save_and_diff(as_role, seeded, app, monkeypatch):
    from app.services import costs
    monkeypatch.setattr(costs, "reconcile_table", lambda s: [
        {"kind": "특허", "scope": "등록", "count": 1, "system_amount": 1500},
        {"kind": "특허", "scope": "출원중", "count": 1, "system_amount": 0},
    ])
    c = as_role("finance", "재경담당")
    r = c.post("/reconcile/book", json={"kind": "특허", "scope": "등록", "book_amount": "2,000"})
    assert r.status_code == 200
    assert r.get_json() == {"ok": True, "kind": "특허", "scope": "등록", "book_amount": 2000,
                            "system_amount": 1500, "diff": 500}
    r = c.post("/reconcile/book", json={"kind": "특허", "scope": "등록", "book_amount": 1500})
    assert r.get_json()["diff"] == 0
    assert c.post("/reconcile/book", json={"kind": "X", "scope": "등록"}).status_code == 400

    d = c.get("/reconcile/?format=json").get_json()
    row = next(x for x in d["rows"] if x["kind"] == "특허" and x["scope"] == "등록")
    assert row["count"] == 1 and row["book_amount"] == 1500 and row["diff"] == 0 and row["label"] == "특허권(등록)"
    assert d["counts"]["특허"] == {"등록": 1, "출원": 1}

    with session_scope(app) as s:
        assert s.get(ReconcileBook, ("특허", "등록")).book_amount == 1500
        logs = s.query(AuditLog).filter_by(entity="reconcile_book").order_by(AuditLog.id).all()
        assert [(x.action, x.old, x.new) for x in logs] == [("create", None, "2000"), ("update", "2000", "1500")]

    html = c.get("/reconcile/").get_data(as_text=True)
    assert "◈ 산업재산권 - " in html and "엑셀 대사 시트와 동일 기준" in html
    assert "/patents/?kind=" in html or "/patents?kind=" in html


def test_reconcile_with_real_costs_service(as_role, seeded):
    """WP2 의 costs.reconcile_table 이 구현돼 있으면 실제 값으로 연동 (미구현이면 건너뜀)."""
    from app.services import costs
    from app.db import get_session  # noqa: F401
    c = as_role("finance")
    with seeded.app_context():
        s = seeded.extensions["db_session_factory"]()
        try:
            costs.reconcile_table(s)
        except NotImplementedError:
            pytest.skip("costs.reconcile_table 미구현")
        finally:
            s.close()
    c.post("/reconcile/book", json={"kind": "특허", "scope": "등록", "book_amount": 1000})
    d = c.get("/reconcile/?format=json").get_json()
    row = next(x for x in d["rows"] if x["kind"] == "특허" and x["scope"] == "등록")
    assert row["system_amount"] == 1500 and row["diff"] == -500   # 특허#1(등록) 출원원장 1,500
    assert [x["kind"] for x in d["rows"][::2]] == ["특허", "실용신안", "상표", "디자인"]


def test_reconcile_without_costs_service(as_role, seeded, monkeypatch):
    from app.services import costs

    def boom(s):
        raise NotImplementedError("costs.reconcile_table")
    monkeypatch.setattr(costs, "reconcile_table", boom)
    c = as_role("finance")
    r = c.get("/reconcile/")
    assert r.status_code == 200 and "비용 계산 서비스가 아직 준비되지 않아" in r.get_data(as_text=True)
    r = c.post("/reconcile/book", json={"kind": "상표", "scope": "출원중", "book_amount": 10})
    assert r.status_code == 200 and r.get_json()["diff"] is None
