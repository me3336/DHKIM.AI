"""WP5 — 발명자 동기화·병합·유사이름·집계·화면 권한 테스트."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from app.models import AuditLog, DataIssue, Patent, PatentInventor, Person, Reward
from app.services import inventors as svc


def mk_patent(s, no, raw, status="출원", kind="특허", title=None):
    p = Patent(kind=kind, no=no, status=status, inventors_raw=raw, title=title or f"발명 {no}", country="한국")
    s.add(p)
    s.flush()
    return p


def links_of(s, p):
    rows = s.execute(
        select(Person.name, PatentInventor.role, PatentInventor.ord, PatentInventor.share_pct)
        .join(Person, Person.id == PatentInventor.person_id)
        .where(PatentInventor.patent_id == p.id).order_by(PatentInventor.ord)
    ).all()
    return [tuple(r) for r in rows]


# ───────────────────────────── 동기화 ─────────────────────────────
def test_sync_creates_persons_and_links(db):
    p = mk_patent(db, 1, "정수현(실) 최미정, 이병우(실)")
    r = svc.sync_patent_inventors(db, p)
    db.commit()
    assert links_of(db, p) == [("정수현", "REAL", 0, None), ("최미정", "NOMINAL", 1, None), ("이병우", "REAL", 2, None)]
    assert len(r["created_persons"]) == 3 and len(r["added"]) == 3
    # 같은 이름은 재사용
    p2 = mk_patent(db, 2, "최미정(실)")
    r2 = svc.sync_patent_inventors(db, p2)
    assert r2["created_persons"] == []
    assert db.scalar(select(Person).where(Person.name == "최미정")) is not None
    assert len(db.scalars(select(Person)).all()) == 3
    assert db.scalars(select(AuditLog).where(AuditLog.entity == "patent_inventor")).first() is not None


def test_sync_keeps_share_and_removes_missing(db):
    p = mk_patent(db, 1, "홍길동, 김철수, 이영희")
    svc.sync_patent_inventors(db, p)
    hong = db.scalar(select(Person).where(Person.name == "홍길동"))
    link = db.get(PatentInventor, (p.id, hong.id))
    link.share_pct = 60.0
    db.commit()

    p.inventors_raw = "김철수(실)·홍길동"
    r = svc.sync_patent_inventors(db, p)
    db.commit()
    assert links_of(db, p) == [("김철수", "REAL", 0, None), ("홍길동", "NOMINAL", 1, 60.0)]
    lee = db.scalar(select(Person).where(Person.name == "이영희"))
    assert r["removed"] == [lee.id]
    # 사람 자체는 남는다
    assert lee is not None
    acts = {a.action for a in db.scalars(select(AuditLog).where(AuditLog.entity == "patent_inventor"))}
    assert {"create", "update", "delete"} <= acts


def test_sync_idempotent(db):
    p = mk_patent(db, 1, "홍길동(실), 김철수")
    svc.sync_patent_inventors(db, p)
    db.commit()
    n_audit = len(db.scalars(select(AuditLog)).all())
    r = svc.sync_patent_inventors(db, p)
    db.commit()
    assert r == {"added": [], "removed": [], "updated": [], "created_persons": [], "ambiguous": []}
    assert len(db.scalars(select(AuditLog)).all()) == n_audit


def test_sync_homonyms_prefers_linked_then_flags(db):
    a = Person(name="김민수", dept="A")
    b = Person(name="김민수", dept="B")
    db.add_all([a, b])
    db.flush()
    p = mk_patent(db, 1, "김민수")
    db.add(PatentInventor(patent_id=p.id, person_id=b.id, role="NOMINAL", ord=0, share_pct=30))
    db.flush()
    r = svc.sync_patent_inventors(db, p)
    assert r["ambiguous"] == []
    assert db.get(PatentInventor, (p.id, b.id)).share_pct == 30
    # 새 특허: 연결이 없으니 가장 오래된(활성) 사람 선택 + 점검 이슈
    p2 = mk_patent(db, 2, "김민수(실)")
    r2 = svc.sync_patent_inventors(db, p2)
    db.commit()
    assert r2["ambiguous"] and r2["ambiguous"][0]["chosen"] == a.id
    assert db.scalar(select(DataIssue).where(DataIssue.rule_code == "INVENTOR_AMBIGUOUS")) is not None


def test_sync_empty_raw_removes_all(db):
    p = mk_patent(db, 1, "홍길동")
    svc.sync_patent_inventors(db, p)
    p.inventors_raw = None
    svc.sync_patent_inventors(db, p)
    db.commit()
    assert links_of(db, p) == []


def test_sync_all(db):
    mk_patent(db, 1, "홍길동")
    mk_patent(db, 2, "홍길동(실), 김철수")
    stats = svc.sync_all(db)
    db.commit()
    assert stats["patents"] == 2 and stats["added"] == 3 and stats["created_persons"] == 2


# ───────────────────────────── 병합 ─────────────────────────────
def test_merge_persons(db):
    p1 = mk_patent(db, 1, "홍길동(실), 김철수")
    p2 = mk_patent(db, 2, None)   # 오타 인물 '홍길똥'을 직접 연결
    svc.sync_patent_inventors(db, p1)
    keep = db.scalar(select(Person).where(Person.name == "홍길동"))
    dup = Person(name="홍길똥", dept="개발팀", note="오타")
    db.add(dup)
    db.flush()
    db.add(PatentInventor(patent_id=p2.id, person_id=dup.id, role="NOMINAL", ord=0))
    db.add(PatentInventor(patent_id=p1.id, person_id=dup.id, role="NOMINAL", ord=5, share_pct=40))
    db.add(Reward(patent_id=p2.id, type="APP", person_id=dup.id, status="지급", amount=100000))
    db.commit()

    res = svc.merge_persons(db, keep.id, [dup.id])
    db.commit()
    assert res["merged"] == [dup.id] and res["links_moved"] == 1 and res["links_combined"] == 1
    assert res["rewards_moved"] == 1
    assert db.get(Person, dup.id) is None
    k = db.get(Person, keep.id)
    assert k.dept == "개발팀" and "오타" in (k.note or "")
    l1 = db.get(PatentInventor, (p1.id, keep.id))
    assert l1.role == "REAL" and l1.share_pct == 40 and l1.ord == 0
    assert db.get(PatentInventor, (p2.id, keep.id)) is not None
    assert db.scalar(select(Reward.person_id)) == keep.id
    assert db.scalars(select(AuditLog).where(AuditLog.action == "merge")).first() is not None


def test_merge_validation(db):
    a = Person(name="A")
    db.add(a)
    db.flush()
    with pytest.raises(ValueError):
        svc.merge_persons(db, a.id, [])
    with pytest.raises(ValueError):
        svc.merge_persons(db, a.id, [99999])
    with pytest.raises(ValueError):
        svc.merge_persons(db, 99999, [a.id])


def test_merge_preview(db):
    p1 = mk_patent(db, 1, "홍길동, 홍길똥")
    svc.sync_patent_inventors(db, p1)
    a = db.scalar(select(Person).where(Person.name == "홍길동"))
    b = db.scalar(select(Person).where(Person.name == "홍길똥"))
    pv = svc.merge_preview(db, a.id, [b.id])
    assert pv["result_patent_count"] == 1
    row_b = [r for r in pv["rows"] if r["id"] == b.id][0]
    assert row_b["overlap"] == 1 and not row_b["keep"]


# ───────────────────────────── 유사 이름 ─────────────────────────────
def test_near_duplicates(db):
    for n in ("홍길동", "홍길동", "홍길똥", "홍 길동x", "John Smith", "john  smith", "이준", "이진", "김철수"):
        db.add(Person(name=n))
    db.flush()
    d = svc.near_duplicates(db)
    pairs = {(x["a"]["name"], x["b"]["name"], x["reason"]) for x in d}
    assert ("홍길동", "홍길동", "같은 이름") in pairs
    assert ("John Smith", "john  smith", "공백·대소문자 차이") in pairs
    assert ("홍길동", "홍길똥", "한 글자 차이") in pairs
    assert any(set((x["a"]["name"], x["b"]["name"])) == {"홍길동", "홍 길동x"} for x in d)
    # 두 글자 이름 한 글자 차이는 제외, 무관한 이름 제외
    assert not any({x["a"]["name"], x["b"]["name"]} == {"이준", "이진"} for x in d)
    assert not any("김철수" in (x["a"]["name"], x["b"]["name"]) for x in d)
    assert d[0]["rank"] == 0


# ───────────────────────────── 집계 ─────────────────────────────
def test_person_summary_counts_and_rewards(db):
    p1 = mk_patent(db, 1, "홍길동(실), 김철수", status="등록")
    p2 = mk_patent(db, 2, "홍길동", status="출원")
    p3 = mk_patent(db, 3, "홍길동(실)", status="등록")
    for p in (p1, p2, p3):
        svc.sync_patent_inventors(db, p)
    p3.deleted_at = p3.created_at  # 삭제된 특허는 제외
    hong = db.scalar(select(Person).where(Person.name == "홍길동"))
    kim = db.scalar(select(Person).where(Person.name == "김철수"))
    db.get(PatentInventor, (p1.id, hong.id)).share_pct = 70
    db.add_all([
        Reward(patent_id=p1.id, type="APP", status="지급", amount=1_000_000, paid_date=date(2026, 1, 5)),
        Reward(patent_id=p1.id, type="REG", status="무"),
        Reward(patent_id=p2.id, type="APP", person_id=hong.id, status="지급", amount=200_000),
    ])
    db.commit()
    rows = {r["name"]: r for r in svc.person_summary(db)}
    h = rows["홍길동"]
    assert (h["real_count"], h["nominal_count"], h["patent_count"], h["reg_count"]) == (1, 1, 2, 1)
    assert h["statuses"] == {"등록": 1, "출원": 1}
    assert h["reward_amount"] == 700_000 + 200_000 and h["reward_count"] == 2
    k = rows["김철수"]
    assert k["reward_amount"] == 500_000  # share 없음 → 발명자 수(2) 균등
    assert svc.person_summary(db, q="철수")[0]["id"] == kim.id


def test_list_rewards_filters_and_cards(db):
    p1 = mk_patent(db, 1, "홍길동")
    p2 = mk_patent(db, 2, "김철수")
    today = date.today()
    db.add_all([
        Reward(patent_id=p1.id, type="APP", status="지급", amount=300_000, paid_date=today),
        Reward(patent_id=p1.id, type="REG", status="미정"),
        Reward(patent_id=p2.id, type="APP", status="지급", amount=100_000),   # 금액 있고 지급일 없음 → 미지급
        Reward(patent_id=p2.id, type="REG", status="무", paid_raw="무"),
    ])
    db.commit()
    assert len(svc.list_rewards(db)) == 4
    assert len(svc.list_rewards(db, unpaid=True)) == 2
    assert len(svc.list_rewards(db, type_="REG")) == 2
    assert len(svc.list_rewards(db, year=today.year)) == 1
    c = svc.reward_cards(db, today=today)
    assert c["paid_year_amount"] == 300_000 and c["unpaid_count"] == 2 and c["unpaid_amount"] == 100_000


def test_save_reward_validation_and_audit(db):
    p = mk_patent(db, 1, "홍길동")
    r = svc.save_reward(db, {"patent_id": p.id, "type": "APP", "status": "지급", "amount": "100만",
                             "paid_date": "2026-02-01"})
    db.commit()
    assert r.amount == 1_000_000 and r.paid_date == date(2026, 2, 1)
    svc.save_reward(db, {"patent_id": p.id, "type": "APP", "status": "지급", "amount": "1,200,000"}, r)
    db.commit()
    assert r.amount == 1_200_000 and r.paid_date is None
    fields = {a.field for a in db.scalars(select(AuditLog).where(AuditLog.entity == "reward", AuditLog.action == "update"))}
    assert {"amount", "paid_date"} <= fields
    with pytest.raises(ValueError):
        svc.save_reward(db, {"patent_id": p.id, "type": "X", "status": "지급"})
    with pytest.raises(ValueError):
        svc.save_reward(db, {"patent_id": p.id, "type": "APP", "status": "지급", "amount": "abc"})
    with pytest.raises(ValueError):
        svc.save_reward(db, {"patent_id": 9999, "type": "APP", "status": "지급"})
