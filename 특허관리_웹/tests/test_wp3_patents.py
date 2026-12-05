"""WP3 특허 목록·상세·편집·첨부·API 테스트.

다른 WP 서비스(costs, deadlines, inventors)는 monkeypatch 로 대체하거나, 미구현 상태(NotImplementedError)
에서도 화면이 깨지지 않는지 확인한다. 테스트 데이터는 모델로 직접 만든다.
"""
from __future__ import annotations

import hashlib
import io
import json
from datetime import date, timedelta
from pathlib import Path

import openpyxl
import pytest

from app.models import (
    Agent, Attachment, AuditLog, DeadlineAck, LedgerEntry, Patent, PatentInventor, Person, Reward, SavedFilter,
)
from app.services import costs as costs_svc
from app.services import deadlines as deadlines_svc
from app.services import inventors as inventors_svc
from app.services.costs import CostPair
from app.services.deadlines import DeadlineInfo
from tests.conftest import set_role

# 다른 곳에 우연히 나오지 않을 금액들
APP_COST = 1_234_567
REG_COST = 7_654_321
REWARD_AMT = 3_210_000
OVERRIDE = 880_123
LEDGER_TOTAL = 456_789

COST_KEYS = {"app_cost", "reg_cost", "reg_cost_override", "override_note", "amount", "fee", "vat",
             "official_fee", "remit_fee", "total"}
DEADLINE_KEYS = {"next_due", "dday", "band", "deadline_note", "year_no", "expiry_date", "deadline"}


def _amount_strings(*vals: int) -> list[bytes]:
    out = []
    for v in vals:
        out.append(str(v).encode())
        out.append(f"{v:,}".encode())
    return out


@pytest.fixture()
def data(app):
    """특허 5건(+삭제 1건) · 대리인 · 원장 · 발명자 · 포상."""
    from app.db import session_scope

    with session_scope(app) as s:
        ag = Agent(name="가나특허", phone="02-000-0000", email="secret@example.com")
        s.add(ag)
        s.flush()
        p1 = Patent(kind="특허", no=1, status="등록", country="한국", title="반도체 웨이퍼 세정 장치",
                    filed_date=date(2015, 3, 2), app_no="1020150012345", reg_date=date(2016, 5, 1),
                    reg_no="1012345", applicants="(주)테스트", agent_id=ag.id, agent_name="가나특허",
                    inventors_raw="홍길동(실), 김철수", equipment="세정기", business_unit="반도체", remark="H01L",
                    raw_json=json.dumps({"R": APP_COST, "T": 321}, ensure_ascii=False))
        p2 = Patent(kind="특허", no=2, status="출원", country="미국", title="플라즈마 식각 방법",
                    filed_date=date(2022, 1, 5), app_no="17/123,456", agent_name="나다국제",
                    inventors_raw="이영희", business_unit="GE", reg_cost_override=OVERRIDE, override_note="이전 계약")
        p3 = Patent(kind="상표", no=1, status="등록", country="한국", title="TESTMARK", reg_date=date(2018, 2, 2))
        p4 = Patent(kind="디자인", no=1, status="포기", country="중국", title="노즐 디자인")
        p5 = Patent(kind="실용신안", no=1, status=None, country="한국", title="고정 지그")
        pdel = Patent(kind="특허", no=3, status="출원", title="삭제된 특허", deleted_at=date(2024, 1, 1))
        s.add_all([p1, p2, p3, p4, p5, pdel])
        s.flush()
        p2.family_parent_id = p1.id
        p2.family_raw = "1번"
        hong = Person(name="홍길동")
        kim = Person(name="김철수")
        s.add_all([hong, kim])
        s.flush()
        s.add_all([
            PatentInventor(patent_id=p1.id, person_id=hong.id, role="REAL", ord=0, raw_token="홍길동(실)"),
            PatentInventor(patent_id=p1.id, person_id=kim.id, role="NOMINAL", ord=1, raw_token="김철수"),
            Reward(patent_id=p1.id, type="APP", status="지급", amount=REWARD_AMT, paid_date=date(2015, 6, 1)),
            Reward(patent_id=p1.id, type="REG", status="무"),
            LedgerEntry(ledger="APP", no=1, kind="특허", content="출원 수임료", fee=LEDGER_TOTAL, total=LEDGER_TOTAL,
                        status_at="출원", written_date=date(2015, 3, 3)),
            LedgerEntry(ledger="REG", no=1, kind="특허", content="1~3년차 연차료", total=111_000, status_at="등록"),
            LedgerEntry(ledger="REG", no=1, kind="특허", content="옛 상태 비용", total=222_000, status_at="출원"),
        ])
        ids = {"p1": p1.id, "p2": p2.id, "p3": p3.id, "p4": p4.id, "p5": p5.id, "pdel": pdel.id}
    return ids


@pytest.fixture()
def services(monkeypatch, data):
    """costs/deadlines 서비스를 고정값으로 대체."""
    p1, p2 = data["p1"], data["p2"]

    def patent_costs(session):
        return {("특허", 1): CostPair(app=APP_COST, reg=REG_COST), ("특허", 2): CostPair(app=0, reg=OVERRIDE, reg_overridden=True)}

    def costs_for(session, patent):
        return patent_costs(session).get((patent.kind, patent.no), CostPair())

    due = date.today() + timedelta(days=20)

    def info(pid):
        if pid == p1:
            return DeadlineInfo(pid, date(2035, 3, 2), due, 10, 20, "", "d30")
        return DeadlineInfo(pid, None, None, None, None, "해당없음", "none")

    monkeypatch.setattr(costs_svc, "patent_costs", patent_costs)
    monkeypatch.setattr(costs_svc, "costs_for", costs_for)
    monkeypatch.setattr(deadlines_svc, "compute_all", lambda session, today=None: [info(p1), info(p2)])
    monkeypatch.setattr(deadlines_svc, "compute", lambda patent, rules, today, acks=None: info(patent.id))
    return {"due": due}


@pytest.fixture()
def no_services(monkeypatch):
    """다른 WP 서비스가 아직 미구현인 상황을 강제로 만든다."""
    def nie(*a, **k):
        raise NotImplementedError("test")
    for mod, names in ((costs_svc, ("patent_costs", "costs_for", "cost_breakdown")),
                       (deadlines_svc, ("compute_all", "compute", "deadline_schedule")),
                       (inventors_svc, ("sync_patent_inventors",))):
        for n in names:
            monkeypatch.setattr(mod, n, nie, raising=False)


def _all_keys(obj) -> set[str]:
    keys: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.add(k)
            keys |= _all_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            keys |= _all_keys(v)
    return keys


# ───────────────────────── 목록 API · 마스킹 ─────────────────────────
def test_api_list_viewer_masked(client, data, services):
    r = client.get("/api/patents")
    assert r.status_code == 200
    body = r.get_json()
    keys = _all_keys(body["rows"])
    assert not (keys & COST_KEYS), keys & COST_KEYS
    assert not (keys & DEADLINE_KEYS)
    assert "raw_json" not in keys
    for s in _amount_strings(APP_COST, REG_COST, OVERRIDE):
        assert s not in r.data
    assert {c["field"] for c in body["columns"]}.isdisjoint({"app_cost", "reg_cost", "next_due", "band"})
    assert body["count"] == 5                     # 삭제 제외
    # 기본 정렬: 특허, 실용신안, 상표, 디자인 → NO
    assert [(x["kind"], x["no"]) for x in body["rows"]] == [
        ("특허", 1), ("특허", 2), ("실용신안", 1), ("상표", 1), ("디자인", 1)]


def test_api_list_finance_sees_costs(client, data, services):
    set_role(client, "finance")
    body = client.get("/api/patents").get_json()
    row = next(x for x in body["rows"] if x["id"] == data["p1"])
    assert row["app_cost"] == APP_COST and row["reg_cost"] == REG_COST
    assert row["next_due"] == services["due"].isoformat() and row["dday"] == 20 and row["band"] == "d30"
    row2 = next(x for x in body["rows"] if x["id"] == data["p2"])
    assert row2["reg_overridden"] is True and row2["deadline_note"] == "해당없음"
    assert "raw_json" not in _all_keys(body)
    assert {"app_cost", "reg_cost", "next_due", "band"} <= {c["field"] for c in body["columns"]}


def test_api_list_graceful_without_services(client, data, no_services):
    """costs/deadlines 가 아직 NotImplementedError 여도 목록이 떠야 한다."""
    set_role(client, "finance")
    r = client.get("/api/patents")
    assert r.status_code == 200
    row = next(x for x in r.get_json()["rows"] if x["id"] == data["p1"])
    assert row["app_cost"] is None and row["next_due"] is None


def test_api_deleted_list_admin_only(client, data):
    assert client.get("/api/patents?deleted=1").status_code == 403
    set_role(client, "admin")
    rows = client.get("/api/patents?deleted=1").get_json()["rows"]
    assert [x["id"] for x in rows] == [data["pdel"]]


def test_api_detail_masking(client, data, services):
    r = client.get(f"/api/patents/{data['p2']}")
    d = r.get_json()
    assert r.status_code == 200 and d["title"] == "플라즈마 식각 방법"
    assert not (_all_keys(d) & COST_KEYS) and not (_all_keys(d) & DEADLINE_KEYS)
    assert d["family_parent"]["id"] == data["p1"]
    d1 = client.get(f"/api/patents/{data['p1']}").get_json()
    assert "raw_json" not in d1
    assert [x["status"] for x in d1["rewards"]] == ["지급", "무"] and "amount" not in d1["rewards"][0]
    assert [i["name"] for i in d1["inventors"]] == ["홍길동", "김철수"] and d1["inventors"][0]["role"] == "REAL"
    assert d1["family_children"][0]["id"] == data["p2"]
    for s in _amount_strings(REWARD_AMT, OVERRIDE, APP_COST):
        assert s not in client.get(f"/api/patents/{data['p1']}").data
        assert s not in r.data

    set_role(client, "finance")
    d1 = client.get(f"/api/patents/{data['p1']}").get_json()
    assert d1["app_cost"] == APP_COST and d1["rewards"][0]["amount"] == REWARD_AMT
    assert d1["deadline"]["dday"] == 20 and "raw_json" not in d1
    d2 = client.get(f"/api/patents/{data['p2']}").get_json()
    assert d2["reg_cost_override"] == OVERRIDE

    set_role(client, "admin")
    assert "raw_json" in client.get(f"/api/patents/{data['p1']}").get_json()


def test_api_deleted_detail_hidden(client, data):
    assert client.get(f"/api/patents/{data['pdel']}").status_code == 404
    assert client.get(f"/patents/{data['pdel']}").status_code == 404
    set_role(client, "admin")
    assert client.get(f"/api/patents/{data['pdel']}").status_code == 200


def test_api_search(client, data):
    r = client.get("/api/patents/search?q=식각")
    items = r.get_json()["items"]
    assert [i["id"] for i in items] == [data["p2"]]
    assert set(items[0]) >= {"id", "kind", "no", "title", "label"} and items[0]["label"].startswith("특허 #2")
    assert [i["id"] for i in client.get("/api/patents/search?q=홍길동").get_json()["items"]] == [data["p1"]]
    assert {i["kind"] for i in client.get("/api/patents/search?q=1&kind=상표").get_json()["items"]} == {"상표"}
    # 여러 단어 = AND, 출원번호 부분일치
    assert [i["id"] for i in client.get("/api/patents/search?q=미국 17/123").get_json()["items"]] == [data["p2"]]
    assert client.get("/api/patents/search?q=").get_json()["items"] == []
    # 삭제된 특허는 검색되지 않는다
    assert client.get("/api/patents/search?q=삭제된").get_json()["items"] == []


# ───────────────────────── 화면 (HTML) ─────────────────────────
def test_list_page_renders(client, data):
    r = client.get("/patents/")
    html = r.data.decode()
    assert r.status_code == 200 and 'x-data="patentList"' in html and "js/grid.js" in html
    assert "app_cost" not in html and "새 특허" not in html
    set_role(client, "finance")
    assert "app_cost" in client.get("/patents/").data.decode()
    set_role(client, "admin")
    html = client.get("/patents/?q=세정").data.decode()
    assert "새 특허" in html and 'value="세정"' in html     # 상단바 검색어 유지


def test_detail_viewer_hides_costs(client, data, services):
    r = client.get(f"/patents/{data['p1']}")
    assert r.status_code == 200
    html = r.data.decode()
    assert "반도체 웨이퍼 세정 장치" in html and "홍길동" in html and "실" in html
    for s in _amount_strings(APP_COST, REG_COST, REWARD_AMT, LEDGER_TOTAL):
        assert s not in r.data
    assert "#cost" not in html and "#attach" not in html and "원본값 보기" not in html
    assert "편집" not in html
    r2 = client.get(f"/patents/{data['p2']}")
    for s in _amount_strings(OVERRIDE):
        assert s not in r2.data
    assert "이전 계약" not in r2.data.decode()


def test_detail_finance_sees_costs_and_breakdown(client, data, services):
    set_role(client, "finance")
    html = client.get(f"/patents/{data['p1']}").data.decode()
    assert f"{APP_COST:,}" in html and f"{REWARD_AMT:,}" in html
    assert "1~3년차 연차료" in html and "옛 상태 비용" in html     # 원장 내역 (서비스 없으면 로컬 규칙)
    assert services["due"].isoformat() in html and "D-20" in html
    assert "원본값 보기" not in html


def test_detail_graceful_without_services(client, data, no_services):
    set_role(client, "admin")
    r = client.get(f"/patents/{data['p1']}")
    html = r.data.decode()
    assert r.status_code == 200
    assert "원장 기준 임시 계산" in html and "현재 상태와 일치" in html
    assert f"{LEDGER_TOTAL:,}" in html and "원본값 보기" in html


def test_drawer(client, data, services):
    r = client.get(f"/patents/{data['p1']}/drawer")
    assert r.status_code == 200
    html = r.data.decode()
    assert "전체 보기" in html and "가나특허" in html
    for s in _amount_strings(APP_COST, REG_COST):
        assert s not in r.data
    set_role(client, "finance")
    html = client.get(f"/patents/{data['p1']}/drawer").data.decode()
    assert f"{APP_COST:,}" in html and "D-20" in html


def test_history_viewer_hides_cost_changes(app, client, data):
    from app.db import session_scope
    from app.services import audit
    with session_scope(app) as s:
        audit.log(s, "patent", data["p2"], "update", "reg_cost_override", 1, OVERRIDE)
        audit.log(s, "patent", data["p2"], "update", "title", "옛 명칭", "플라즈마 식각 방법")
    html = client.get(f"/patents/{data['p2']}").data.decode()
    assert "옛 명칭" in html and f"{OVERRIDE}" not in html
    set_role(client, "finance")
    assert f"{OVERRIDE}" in client.get(f"/patents/{data['p2']}").data.decode()


# ───────────────────────── 내보내기 · 인쇄 ─────────────────────────
def _xlsx(resp):
    assert resp.status_code == 200
    assert resp.mimetype.endswith("spreadsheetml.sheet")
    wb = openpyxl.load_workbook(io.BytesIO(resp.data))
    ws = wb.active
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    return rows[2], rows[3:]


def test_export_viewer_masked(client, data, services):
    header, rows = _xlsx(client.get("/patents/export.xlsx"))
    assert "출원비용" not in header and "등록비용" not in header and "D-day" not in header
    assert len(rows) == 5
    flat = {str(v) for r in rows for v in r if v is not None}
    assert not ({str(APP_COST), str(REG_COST), str(OVERRIDE)} & flat)
    # cols 로 비용 열을 요청해도 viewer 는 받지 못한다
    header, _ = _xlsx(client.get("/patents/export.xlsx?cols=no,title,app_cost,reg_cost"))
    assert header == ["NO", "명칭"]


def test_export_finance_filters(client, data, services):
    set_role(client, "finance")
    header, rows = _xlsx(client.get("/patents/export.xlsx?kind=특허"))
    assert "출원비용" in header and "D-day" in header
    assert len(rows) == 3        # 특허 2건 + 합계행
    i = header.index("출원비용")
    assert rows[0][i] == APP_COST and rows[-1][0] == "합계"
    _, rows = _xlsx(client.get("/patents/export.xlsx?status=등록,-"))
    assert {r[header.index("명칭")] for r in rows if r[0] != "합계"} == {"반도체 웨이퍼 세정 장치", "TESTMARK", "고정 지그"}
    header, rows = _xlsx(client.get("/patents/export.xlsx?q=웨이퍼&f_country=한국&cols=no,title,country"))
    assert header == ["NO", "명칭", "국가"] and rows == [["1", "반도체 웨이퍼 세정 장치", "한국"]]
    _, rows = _xlsx(client.get("/patents/export.xlsx?f_title=없는명칭"))
    assert rows == []


def test_print_view(client, data, services):
    r = client.get("/patents/print?kind=특허")
    html = r.data.decode()
    assert r.status_code == 200 and "플라즈마 식각 방법" in html and "TESTMARK" not in html
    assert f"{APP_COST:,}" not in html and "구분=특허" in html
    set_role(client, "finance")
    assert f"{APP_COST:,}" in client.get("/patents/print?kind=특허").data.decode()


# ───────────────────────── 편집 ─────────────────────────
def _form(p: Patent, **over) -> dict:
    base = {
        "version": p.version, "kind": p.kind, "no": p.no, "dup_seq": p.dup_seq, "mgmt_no": p.mgmt_no or "",
        "status": p.status or "", "filed_date": p.filed_date.isoformat() if p.filed_date else "",
        "app_no": p.app_no or "", "reg_date": p.reg_date.isoformat() if p.reg_date else "", "reg_no": p.reg_no or "",
        "applicants": p.applicants or "", "agent_name": p.agent_name or "", "country": p.country or "",
        "inventors_raw": p.inventors_raw or "", "title": p.title or "", "family_no": "", "equipment": p.equipment or "",
        "remark": p.remark or "", "business_unit": p.business_unit or "", "reg_cost_override": "",
        "override_note": "", "abandon_date": "",
    }
    base.update(over)
    return base


def test_edit_requires_admin(client, data):
    assert client.get(f"/patents/{data['p1']}/edit").status_code == 403
    set_role(client, "finance")
    assert client.post(f"/patents/{data['p1']}/edit", data={}).status_code == 403
    assert client.post(f"/patents/{data['p1']}/delete").status_code == 403


def test_admin_edit_and_audit(app, client, data, monkeypatch):
    from app.db import session_scope
    synced = []
    monkeypatch.setattr(inventors_svc, "sync_patent_inventors", lambda s, p: synced.append(p.id))
    set_role(client, "admin", "관리자A")
    assert client.get(f"/patents/{data['p1']}/edit").status_code == 200
    with session_scope(app) as s:
        p = s.get(Patent, data["p1"])
        form = _form(p, title="새 명칭", status="포기", inventors_raw="홍길동(실)", reg_cost_override="1,000")
    r = client.post(f"/patents/{data['p1']}/edit", data=form)
    assert r.status_code == 302
    with session_scope(app) as s:
        p = s.get(Patent, data["p1"])
        assert (p.title, p.status, p.version, p.reg_cost_override) == ("새 명칭", "포기", 2, 1000)
        assert p.abandon_date == date.today()          # 포기 → 포기일 자동
        assert p.agent_id is not None                  # 대리인 이름으로 연결 유지
        logs = {(a.field, a.new) for a in s.query(AuditLog).filter_by(entity="patent", entity_id=str(p.id))}
        assert ("title", "새 명칭") in logs and ("status", "포기") in logs and ("abandon_date", date.today().isoformat()) in logs
        assert all(a.actor_name == "관리자A" for a in s.query(AuditLog).filter_by(entity_id=str(p.id)))
    assert synced == [data["p1"]]


def test_edit_conflict_409(app, client, data):
    from app.db import session_scope
    set_role(client, "admin")
    with session_scope(app) as s:
        p = s.get(Patent, data["p1"])
        stale = _form(p, title="내가 고친 명칭")
        p.title = "다른 사람이 고친 명칭"
        p.version += 1
    r = client.post(f"/patents/{data['p1']}/edit", data=stale)
    assert r.status_code == 409
    html = r.data.decode()
    assert "다른 사용자가 먼저 수정했습니다" in html
    assert "내가 고친 명칭" in html and "다른 사람이 고친 명칭" in html
    with session_scope(app) as s:
        assert s.get(Patent, data["p1"]).title == "다른 사람이 고친 명칭"


def test_edit_validation_errors(app, client, data):
    from app.db import session_scope
    set_role(client, "admin")
    with session_scope(app) as s:
        p = s.get(Patent, data["p1"])
        form = _form(p, no="2", filed_date="2020-13-01", family_no="999")
    r = client.post(f"/patents/{data['p1']}/edit", data=form)
    html = r.data.decode()
    assert r.status_code == 400 and "이미 있습니다" in html and "날짜 형식" in html and "999" in html
    with session_scope(app) as s:
        p = s.get(Patent, data["p1"])
        form = _form(p, family_no="2")
    r = client.post(f"/patents/{data['p1']}/edit", data=form)
    assert r.status_code == 302
    with session_scope(app) as s:
        p = s.get(Patent, data["p1"])
        assert p.family_parent_id == data["p2"] and p.family_raw == "2번"


def test_new_patent(app, client, data):
    from app.db import session_scope
    set_role(client, "admin")
    html = client.get("/patents/new?kind=특허").data.decode()
    assert 'value="4"' in html       # 특허 max(no)=3 (삭제 포함) + 1
    r = client.post("/patents/new", data={"kind": "특허", "no": "4", "title": "신규 발명", "status": "출원",
                                           "filed_date": "2026-01-02", "country": "한국"})
    assert r.status_code == 302
    with session_scope(app) as s:
        p = s.query(Patent).filter_by(kind="특허", no=4).one()
        assert p.title == "신규 발명" and p.version == 1 and p.filed_date == date(2026, 1, 2)
        assert s.query(AuditLog).filter_by(entity="patent", entity_id=str(p.id), action="create").count() == 1
    r = client.post("/patents/new", data={"kind": "특허", "no": "3", "title": "중복"})
    assert r.status_code == 400 and "삭제된 항목" in r.data.decode()
    assert client.post("/patents/new", data={"kind": "특허", "no": "5"}).status_code == 400   # 명칭 없음


def test_delete_and_restore(app, client, data):
    from app.db import session_scope
    set_role(client, "admin")
    assert client.post(f"/patents/{data['p3']}/delete").status_code == 302
    assert data["p3"] not in [x["id"] for x in client.get("/api/patents").get_json()["rows"]]
    html = client.get(f"/patents/{data['p3']}").data.decode()
    assert "삭제되었습니다" in html and "복원" in html
    assert client.post(f"/patents/{data['p3']}/restore").status_code == 302
    assert data["p3"] in [x["id"] for x in client.get("/api/patents").get_json()["rows"]]
    with session_scope(app) as s:
        acts = [a.action for a in s.query(AuditLog).filter_by(entity_id=str(data["p3"])).order_by(AuditLog.id)]
        assert acts == ["delete", "restore"]


# ───────────────────────── 기한 처리 ─────────────────────────
def test_deadline_ack(app, client, data, services):
    from app.db import session_scope
    url = f"/patents/{data['p1']}/deadline-ack"
    assert client.post(url, data={"due_date": "2026-05-01", "state": "납부완료"}).status_code == 403
    set_role(client, "finance", "김재경")
    r = client.post(url, data={"due_date": "2026-05-01", "state": "납부완료", "note": "송금"})
    assert r.status_code == 302
    assert client.post(url, data={"due_date": "", "state": "납부완료"}).status_code == 302   # 오류 flash
    with session_scope(app) as s:
        acks = s.query(DeadlineAck).filter_by(patent_id=data["p1"]).all()
        assert [(a.due_date, a.state, a.actor) for a in acks] == [(date(2026, 5, 1), "납부완료", "김재경")]
        aid = acks[0].id
        assert s.query(AuditLog).filter_by(entity_id=str(data["p1"]), action="deadline_ack").count() == 1
    html = client.get(f"/patents/{data['p1']}").data.decode()
    assert "2026-05-01" in html and "송금" in html
    assert client.post(f"/patents/{data['p1']}/deadline-ack/{aid}/delete").status_code == 302
    with session_scope(app) as s:
        assert s.query(DeadlineAck).count() == 0


# ───────────────────────── 첨부 ─────────────────────────
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def _upload(client, pid, files, category="등록증"):
    return client.post(f"/patents/{pid}/attachments",
                       data={"category": category, "files": files},
                       content_type="multipart/form-data", headers={"Accept": "application/json"})


def test_attachment_upload_download_dedupe(app, client, data):
    pid = data["p1"]
    assert _upload(client, pid, [(io.BytesIO(PDF), "등록증.pdf")]).status_code == 403
    set_role(client, "finance")
    r = _upload(client, pid, [(io.BytesIO(PDF), "등록증.pdf"), (io.BytesIO(b"\x89PNG..."), "도면.png")])
    d = r.get_json()
    assert r.status_code == 200 and len(d["added"]) == 2 and not d["errors"]
    sha = hashlib.sha256(PDF).hexdigest()
    stored = Path(app.config["ATTACH_DIR"]) / str(pid) / f"{sha}.pdf"
    assert stored.read_bytes() == PDF
    # 같은 내용 다른 이름 → 중복으로 건너뜀
    d = _upload(client, pid, [(io.BytesIO(PDF), "사본.pdf")]).get_json()
    assert d["added"] == [] and len(d["duplicates"]) == 1
    # 허용되지 않는 형식
    r = _upload(client, pid, [(io.BytesIO(b"MZ"), "virus.exe")])
    assert r.status_code == 400 and "허용되지 않는" in r.get_json()["errors"][0]

    from app.db import session_scope
    with session_scope(app) as s:
        atts = s.query(Attachment).filter_by(patent_id=pid).order_by(Attachment.id).all()
        assert [(a.orig_name, a.category, a.mime) for a in atts] == [
            ("등록증.pdf", "등록증", "application/pdf"), ("도면.png", "등록증", "image/png")]
        aid = atts[0].id
    r = client.get(f"/patents/{pid}/attachments/{aid}")
    assert r.status_code == 200 and r.data == PDF and r.mimetype == "application/pdf"
    assert r.headers["Content-Disposition"].startswith("inline")
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    r.close()   # Windows: send_file 핸들을 닫아야 삭제 가능
    r = client.get(f"/patents/{pid}/attachments/{aid}?download=1")
    assert r.headers["Content-Disposition"].startswith("attachment")
    r.close()
    # 다른 특허 경로로는 접근 불가
    assert client.get(f"/patents/{data['p2']}/attachments/{aid}").status_code == 404
    # 목록 조각
    assert "등록증.pdf" in client.get(f"/patents/{pid}/attachments").data.decode()

    # viewer 는 내려받기 불가, finance 는 삭제 불가
    set_role(client, "viewer")
    assert client.get(f"/patents/{pid}/attachments/{aid}").status_code == 403
    set_role(client, "finance")
    assert client.post(f"/patents/{pid}/attachments/{aid}/delete").status_code == 403
    set_role(client, "admin")
    assert client.post(f"/patents/{pid}/attachments/{aid}/delete").status_code == 302
    assert not stored.exists()
    with session_scope(app) as s:
        acts = [a.action for a in s.query(AuditLog).filter_by(entity_id=str(pid)).order_by(AuditLog.id)]
        assert acts == ["attach", "attach", "detach"]


def test_attachment_size_limit(client, data, monkeypatch):
    from app.views import patents as views
    monkeypatch.setattr(views, "ATTACH_MAX_BYTES", 10)
    set_role(client, "finance")
    r = _upload(client, data["p1"], [(io.BytesIO(b"x" * 11), "big.pdf")])
    assert r.status_code == 400 and "MB" in r.get_json()["errors"][0]


def test_attachment_form_post_redirects(client, data):
    set_role(client, "finance")
    r = client.post(f"/patents/{data['p1']}/attachments", data={"files": [(io.BytesIO(PDF), "a.pdf")]},
                    content_type="multipart/form-data")
    assert r.status_code == 302 and r.headers["Location"].endswith("#attach")


# ───────────────────────── 저장 필터 ─────────────────────────
def test_saved_filters_crud(app, client, data):
    set_role(client, "viewer", "홍길동")
    r = client.post("/api/saved-filters", json={"name": "미국 출원", "qs": "?f_country=미국&status=출원", "shared": False})
    assert r.status_code == 201
    f = r.get_json()
    assert f["qs"] == "f_country=미국&status=출원" and f["mine"] and not f["shared"]
    client.post("/api/saved-filters", json={"name": "공유 필터", "qs": "kind=상표", "shared": True})
    assert client.post("/api/saved-filters", json={"name": " "}).status_code == 400
    names = [x["name"] for x in client.get("/api/saved-filters").get_json()["items"]]
    assert names == ["공유 필터", "미국 출원"]

    # 다른 사용자: 공유 필터만 보이고, 수정·삭제 불가
    set_role(client, "viewer", "김철수")
    items = client.get("/api/saved-filters").get_json()["items"]
    assert [x["name"] for x in items] == ["공유 필터"]
    shared_id = items[0]["id"]
    assert client.delete(f"/api/saved-filters/{shared_id}").status_code == 403
    assert client.get(f"/api/saved-filters/{f['id']}").status_code == 404

    set_role(client, "viewer", "홍길동")
    r = client.patch(f"/api/saved-filters/{f['id']}", json={"name": "미국 출원건", "shared": True})
    assert r.status_code == 200 and r.get_json()["name"] == "미국 출원건" and r.get_json()["shared"]
    assert client.delete(f"/api/saved-filters/{f['id']}").status_code == 200
    set_role(client, "admin")
    assert client.delete(f"/api/saved-filters/{shared_id}").status_code == 200
    from app.db import session_scope
    with session_scope(app) as s:
        assert s.query(SavedFilter).count() == 0


def test_alerts_still_work(client):
    r = client.get("/api/alerts")
    assert r.status_code == 200 and "total" in r.get_json()


# ───────────────────────── 다른 화면 링크 (WP4 대리인 → ?agent=&status=&kind=) ─────────────────────────
def test_alias_query_filters(client, data):
    from app.views import patents_lib as lib
    f = lib.parse_filters({"agent": "가나특허", "status": "등록", "kind": "특허"})
    assert f.fields == {"agent_name": "가나특허"} and f.statuses == ["등록"] and f.kind == "특허"
    header, rows = _xlsx(client.get("/patents/export.xlsx?agent=가나특허&status=등록&kind=특허"))
    assert [r[header.index("명칭")] for r in rows] == ["반도체 웨이퍼 세정 장치"]
    _, rows = _xlsx(client.get("/patents/export.xlsx?agent=나다국제"))
    assert [r[1] for r in rows] == ["플라즈마 식각 방법"]
    # /patents (슬래시 없음) 링크도 동작
    r = client.get("/patents?agent=가나특허&status=등록&kind=특허", follow_redirects=True)
    assert r.status_code == 200 and 'x-data="patentList"' in r.data.decode()


# ───────────────────────── WP2 실제 서비스와 연동 ─────────────────────────
def test_detail_with_real_wp2_services(client, data):
    """costs.cost_breakdown / deadlines.deadline_schedule 가 구현돼 있으면 그것을 쓴다."""
    if lib_service_missing("costs", "cost_breakdown") or lib_service_missing("deadlines", "deadline_schedule"):
        pytest.skip("WP2 서비스 미구현")
    set_role(client, "finance")
    r = client.get(f"/patents/{data['p1']}")
    html = r.data.decode()
    assert r.status_code == 200
    assert "상태 불일치" in html                      # WP2 cost_breakdown 의 제외 사유
    assert f"{LEDGER_TOTAL:,}" in html
    assert "pd-timeline" in html or "표시할 일정이 없습니다" in html


def lib_service_missing(mod: str, name: str) -> bool:
    from app.views import patents_lib as lib
    fn = lib.service(mod, name)
    if fn is None:
        return True
    try:
        import inspect
        src = inspect.getsource(fn)
    except (OSError, TypeError):
        return False
    return "raise NotImplementedError" in src
