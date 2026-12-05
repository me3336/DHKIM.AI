"""WP5 — /people 화면·권한 테스트 (viewer 에게 포상 금액이 보이지 않는지)."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Patent, PatentInventor, Person, Reward
from app.services import inventors as svc
from tests.conftest import set_role

SECRET_AMOUNT = 7_654_321


@pytest.fixture()
def seeded(app):
    with session_scope(app) as s:
        p1 = Patent(kind="특허", no=1, status="등록", inventors_raw="홍길동(실), 김철수", title="반도체 장치")
        p2 = Patent(kind="특허", no=2, status="출원", inventors_raw="홍길똥", title="세정 방법")
        s.add_all([p1, p2])
        s.flush()
        svc.sync_patent_inventors(s, p1)
        svc.sync_patent_inventors(s, p2)
        s.add(Reward(patent_id=p1.id, type="APP", status="지급", amount=SECRET_AMOUNT, paid_date=date(2026, 3, 1)))
        s.add(Reward(patent_id=p2.id, type="APP", status="미정"))
        ids = {
            "p1": p1.id, "p2": p2.id,
            "hong": s.scalar(select(Person.id).where(Person.name == "홍길동")),
            "dup": s.scalar(select(Person.id).where(Person.name == "홍길똥")),
            "kim": s.scalar(select(Person.id).where(Person.name == "김철수")),
        }
    return ids


def _txt(resp):
    return resp.get_data(as_text=True)


def test_viewer_list_and_detail_hide_amounts(client, seeded):
    r = client.get("/people/")
    assert r.status_code == 200
    t = _txt(r)
    assert "홍길동" in t and "김철수" in t
    assert "7,654,321" not in t and "포상 합계" not in t
    # 병합 후보는 admin 만
    assert "병합 후보" not in t

    r = client.get(f"/people/{seeded['hong']}")
    assert r.status_code == 200
    t = _txt(r)
    assert "반도체 장치" in t and "실" in t
    assert "7,654,321" not in t and "3,827,160" not in t
    assert "재경 이상 권한" in t


def test_viewer_json_masks_amounts(client, seeded):
    r = client.get("/people/api/persons")
    assert r.status_code == 200
    data = r.get_json()
    assert data and all("reward_amount" not in x and "reward_group_amount" not in x for x in data)
    assert any(x["name"] == "홍길동" and x["real_count"] == 1 for x in data)
    r = client.get(f"/people/api/persons/{seeded['hong']}")
    d = r.get_json()
    assert "rewards" not in d and d["patents"][0]["role"] == "REAL"


def test_viewer_blocked_from_rewards_and_edits(client, seeded):
    assert client.get("/people/rewards").status_code == 403
    assert client.get("/people/rewards.json").status_code == 403
    assert client.post("/people/rewards/new", data={}).status_code == 403
    assert client.post(f"/people/{seeded['hong']}/edit", data={"name": "x"}).status_code == 403
    assert client.post("/people/merge", data={"keep": seeded["hong"], "merge_ids": seeded["dup"]}).status_code == 403
    set_role(client, "finance")
    assert client.post(f"/people/{seeded['hong']}/edit", data={"name": "x"}).status_code == 403
    assert client.get("/people/merge").status_code == 403


def test_finance_sees_amounts_and_ledger(client, seeded):
    set_role(client, "finance")
    t = _txt(client.get("/people/"))
    assert "포상 합계" in t and "3,827,160" in t   # 7,654,321 / 2 (지분 없음 → 균등 배분)
    t = _txt(client.get("/people/rewards"))
    assert "7,654,321" in t and "반도체 장치" in t and "미지급" in t
    t = _txt(client.get("/people/rewards?unpaid=1"))
    assert "세정 방법" in t and "7,654,321" not in t.split("<tbody>")[1]
    d = client.get("/people/rewards.json?type=APP").get_json()
    assert len(d["rows"]) == 2 and d["cards"]["unpaid_count"] == 1
    t = _txt(client.get(f"/people/{seeded['hong']}"))
    assert "7,654,321" in t


def test_finance_add_edit_delete_reward(client, app, seeded):
    set_role(client, "finance", "재경담당")
    r = client.post("/people/rewards/new", data={"patent_id": seeded["p2"], "type": "REG", "status": "지급",
                                                  "amount": "50만", "paid_date": "2026-04-01"})
    assert r.status_code == 302
    with session_scope(app) as s:
        rw = s.scalar(select(Reward).where(Reward.type == "REG"))
        rid = rw.id
        assert rw.amount == 500_000
    r = client.post(f"/people/rewards/{rid}/edit", data={"patent_id": seeded["p2"], "type": "REG", "status": "지급",
                                                         "amount": "600000", "paid_date": "", "person_id": seeded["dup"]})
    assert r.status_code == 302
    with session_scope(app) as s:
        rw = s.get(Reward, rid)
        assert rw.amount == 600_000 and rw.person_id == seeded["dup"] and rw.paid_date is None
    # 잘못된 값 → flash + redirect, 변경 없음
    r = client.post(f"/people/rewards/{rid}/edit", data={"patent_id": seeded["p2"], "type": "REG", "status": "??"})
    assert r.status_code == 302
    # JSON 오류
    r = client.post("/people/rewards/new", json={"patent_id": seeded["p2"], "type": "APP", "status": "지급", "amount": "x"})
    assert r.status_code == 400 and r.get_json()["error"] == "invalid"
    assert client.post(f"/people/rewards/{rid}/delete").status_code == 302
    with session_scope(app) as s:
        assert s.get(Reward, rid) is None


def test_admin_edit_person_link_and_merge(client, app, seeded):
    set_role(client, "admin")
    t = _txt(client.get("/people/"))
    assert "병합 후보" in t and "홍길똥" in t
    r = client.post(f"/people/{seeded['hong']}/edit", data={"name": "홍길동", "dept": "연구소", "note": "", "active": "1"})
    assert r.status_code == 302
    r = client.post(f"/people/{seeded['kim']}/link/{seeded['p1']}", data={"role": "REAL", "share_pct": "30"})
    assert r.status_code == 302
    r = client.post(f"/people/{seeded['kim']}/link/{seeded['p1']}", data={"role": "REAL", "share_pct": "130"})
    assert r.status_code == 302   # 오류 flash
    with session_scope(app) as s:
        assert s.get(Person, seeded["hong"]).dept == "연구소"
        l = s.get(PatentInventor, (seeded["p1"], seeded["kim"]))
        assert l.role == "REAL" and l.share_pct == 30

    t = _txt(client.get(f"/people/merge?ids={seeded['hong']},{seeded['dup']}&keep={seeded['hong']}"))
    assert "미리보기" in t and "병합 실행" in t
    r = client.post("/people/merge", data={"keep": seeded["hong"], "merge_ids": [seeded["dup"]]})
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/people/{seeded['hong']}")
    with session_scope(app) as s:
        assert s.get(Person, seeded["dup"]) is None
        assert s.get(PatentInventor, (seeded["p2"], seeded["hong"])) is not None


def test_admin_resync(client, app, seeded):
    set_role(client, "admin")
    with session_scope(app) as s:
        s.get(Patent, seeded["p2"]).inventors_raw = "홍길동, 박새로이(실)"
    r = client.post("/people/resync")
    assert r.status_code == 302
    with session_scope(app) as s:
        assert s.scalar(select(Person).where(Person.name == "박새로이")) is not None


def test_detail_404(client):
    assert client.get("/people/99999").status_code == 404
