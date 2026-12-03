"""WP1 — 합성 mini.xlsx 로 parse_workbook / apply_initial 검증 (make_mini.expected() 기준)."""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.excel import importer
from app.excel.importer import ImportRefused, apply_initial, parse_workbook

FIX = Path(__file__).resolve().parent / "fixtures"
if str(FIX) not in sys.path:
    sys.path.insert(0, str(FIX))
import make_mini  # noqa: E402


@pytest.fixture(scope="module")
def staging(mini_xlsx):
    return parse_workbook(mini_xlsx)


@pytest.fixture(scope="module")
def exp():
    return make_mini.expected()


def _codes(st, rule):
    return [i for i in st.issues if i["rule_code"] == rule]


def test_counts_and_kinds(staging, exp):
    placeholders = staging.meta["placeholders"]
    assert len(staging.patents) + len(placeholders) == exp["patent_rows"]
    assert len(placeholders) == exp["placeholder_rows"]
    kinds = Counter(p["kind"] for p in staging.patents) + Counter(p["kind"] for p in placeholders)
    assert dict(kinds) == exp["by_kind_c_column"]
    assert len(_codes(staging, "PLACEHOLDER_ROW")) == exp["placeholder_rows"]


def test_duplicate_and_misplaced(staging, exp):
    for kind, no in exp["duplicate_keys"]:
        seqs = sorted(p["dup_seq"] for p in staging.patents if (p["kind"], p["no"]) == (kind, no))
        assert seqs == [0, 1]
    assert _codes(staging, "DUP_NO")
    for _sec, kind, no in exp["misplaced"]:
        assert any(p["kind"] == kind and p["no"] == no for p in staging.patents)


def test_text_reg_date_and_family(staging, exp):
    raws = [p["reg_date_raw"] for p in staging.patents if p["reg_date_raw"]]
    assert raws == exp["text_reg_dates"]
    assert any(i["raw_value"] == "6,17 메일" for i in _codes(staging, "BAD_DATE"))
    fam = [p for p in staging.patents if p["family_raw"] == "1번"]
    assert fam and all(p["_family_no"] == 1 for p in fam)


def test_reg_cost_override(staging, exp):
    got = {(p["kind"], p["no"]): p["reg_cost_override"] for p in staging.patents if p["reg_cost_override"] is not None}
    assert got == exp["reg_cost_override"]


def test_ledgers(staging, exp):
    app = [e for e in staging.ledger if e["ledger"] == "APP"]
    reg = [e for e in staging.ledger if e["ledger"] == "REG"]
    assert len(app) == exp["app_ledger_rows"] and len(reg) == exp["reg_ledger_rows"]
    assert sum(e["total"] or 0 for e in app) == exp["app_total"]
    assert sum(e["total"] or 0 for e in reg) == exp["reg_total"]
    assert {"APP": sum(e["total_only"] for e in app), "REG": sum(e["total_only"] for e in reg)} == exp["total_only_rows"]
    # 표식
    marked = [e for e in app if e["markers"]]
    assert {e["markers"] for e in marked} == {"D:*특허*", "B:*13*"}
    assert any(e["no"] == 13 and e["kind"] == "특허" for e in marked)
    # 대리인 대소문자 통일
    agents = {e["agent_text"] for e in staging.ledger}
    assert "jm특허" not in agents and "JM특허" in agents
    # 부가세 수식 → fee*0.1
    first = next(e for e in app if e["content"] == "독일 출원")
    assert first["vat"] == 200000
    # 공백 비고 → None
    assert all(e["note"] is None or e["note"].strip() for e in staging.ledger)


def test_cost_aggregates_match_expected(staging, exp):
    app_cost = defaultdict(int)
    for e in staging.ledger:
        if e["ledger"] == "APP":
            app_cost[(e["kind"], e["no"])] += e["total"] or 0
    assert dict(app_cost) == exp["app_cost"]
    reg_by = defaultdict(int)
    for e in staging.ledger:
        if e["ledger"] == "REG":
            reg_by[(e["kind"], e["no"], e["status_at"])] += e["total"] or 0
    for p in staging.patents:
        if p["dup_seq"]:
            continue
        key = (p["kind"], p["no"])
        got = p["reg_cost_override"] if p["reg_cost_override"] is not None else reg_by.get((*key, p["status"]), 0)
        assert got == exp["reg_cost"][key], key


def test_rewards(staging):
    p1 = next(p for p in staging.patents if (p["kind"], p["no"]) == ("특허", 1))
    by = {r["type"]: r for r in p1["rewards"]}
    assert by["APP"]["amount"] == 1_000_000 and by["REG"]["amount"] == 3_000_000
    p3 = next(p for p in staging.patents if (p["kind"], p["no"]) == ("특허", 3))
    reg = next(r for r in p3["rewards"] if r["type"] == "REG")
    assert reg["amount"] is None and reg["status"] in ("지급", "미정")
    assert any(i["row"] == p3["_row"] for i in _codes(staging, "REWARD_DATE_SERIAL"))
    p2 = next(p for p in staging.patents if (p["kind"], p["no"]) == ("특허", 2))
    reg2 = next(r for r in p2["rewards"] if r["type"] == "REG")
    assert reg2["paid_raw"] == "미정리"


def test_inventors_agents_reconcile(staging, exp):
    p = next(p for p in staging.patents if (p["kind"], p["no"]) == ("특허", 1))
    assert [(n, r) for n, r, _ in p["_inventors"]] == [("홍길동", "REAL"), ("김철수", "NOMINAL")]
    names = {a["name"] for a in staging.agents}
    assert set(exp["agents"]) <= names and "지로" in names
    gana = next(a for a in staging.agents if a["name"] == "가나특허")
    assert gana["phone"] and gana["email"]
    assert {(r["kind"], r["scope"]): r["book_amount"] for r in staging.reconcile} == exp["reconcile_book"]


def test_raw_json_serializable(staging):
    for p in staging.patents:
        raw = json.loads(p["raw_json"])
        assert raw["A"] == p["no"]
    for e in staging.ledger:
        json.loads(e["raw_json"])
    json.dumps(importer.preview_summary(staging), ensure_ascii=False, default=str)


def test_issue_shape(staging):
    for i in staging.issues:
        assert i["severity"] in ("auto_fixed", "review")
        assert i["rule_code"]
    assert any(i["severity"] == "auto_fixed" for i in staging.issues)


# ───────────────────────── DB 반영 ─────────────────────────
def _new_batch(s):
    from app.models import ImportBatch
    b = ImportBatch(filename="mini.xlsx", status="preview")
    s.add(b)
    s.flush()
    return b


def test_apply_initial_inserts_everything(app, db, staging, exp):
    from app.models import (
        Agent, AuditLog, DataIssue, LedgerEntry, Patent, PatentInventor, Person, ReconcileBook, Reward,
    )
    b = _new_batch(db)
    res = apply_initial(db, staging, b.id)
    db.commit()
    assert res["patents"] == exp["patent_rows"] - exp["placeholder_rows"]
    assert db.scalar(select(func.count()).select_from(Patent)) == res["patents"]
    assert db.scalar(select(func.count()).select_from(LedgerEntry)) == exp["app_ledger_rows"] + exp["reg_ledger_rows"]
    assert db.scalar(select(func.sum(LedgerEntry.total)).where(LedgerEntry.ledger == "APP")) == exp["app_total"]
    assert db.scalar(select(func.sum(LedgerEntry.total)).where(LedgerEntry.ledger == "REG")) == exp["reg_total"]
    assert db.scalar(select(func.count()).select_from(Person)) == res["persons"] > 0
    assert db.scalar(select(func.count()).select_from(PatentInventor)) == res["patent_inventors"]
    assert db.scalar(select(func.count()).select_from(Reward)) == res["rewards"]
    assert db.scalar(select(func.count()).select_from(ReconcileBook)) == 8
    assert db.scalar(select(func.count()).select_from(DataIssue)) == res["issues_auto_fixed"] + res["issues_review"]
    # 패밀리·대리인 연결
    child = db.scalar(select(Patent).where(Patent.kind == "특허", Patent.no == 2))
    assert child.family_parent_id == db.scalar(select(Patent.id).where(Patent.kind == "특허", Patent.no == 1, Patent.dup_seq == 0))
    assert child.agent_id == db.scalar(select(Agent.id).where(Agent.name == "마바국제특허"))
    # 원장 patent_id 연결 (참고용)
    le = db.scalar(select(LedgerEntry).where(LedgerEntry.content == "독일 출원"))
    assert le.patent_id is not None
    # 이슈 entity_id 가 특허 행에 연결
    bad = db.scalar(select(DataIssue).where(DataIssue.rule_code == "BAD_DATE"))
    assert bad.entity == "patent" and db.get(Patent, bad.entity_id).no == 3
    # 감사 로그
    assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "import")) == 1


def test_apply_initial_refuses_when_data_exists(app, db, staging):
    b = _new_batch(db)
    apply_initial(db, staging, b.id)
    db.commit()
    with pytest.raises(ImportRefused):
        apply_initial(db, staging, b.id)
    db.rollback()


def test_apply_initial_replace_backs_up_and_wipes(app, db, staging, monkeypatch):
    from app.models import Patent
    from app.services import backup
    calls = []
    monkeypatch.setattr(backup, "run_backup", lambda reason, app=None: calls.append(reason) or
                        {"status": "ok", "path": "X:/backup.db"})
    b = _new_batch(db)
    first = apply_initial(db, staging, b.id)
    db.commit()
    b2 = _new_batch(db)
    res = apply_initial(db, staging, b2.id, replace=True)
    db.commit()
    assert calls == ["pre_import"]
    assert res["replaced"] is True and res["pre_backup_path"] == "X:/backup.db"
    assert db.scalar(select(func.count()).select_from(Patent)) == first["patents"]


def test_apply_initial_replace_tolerates_missing_backup(app, db, staging, monkeypatch):
    from app.services import backup

    def _ni(reason, app=None):
        raise NotImplementedError("backup.run_backup")
    monkeypatch.setattr(backup, "run_backup", _ni)
    b = _new_batch(db)
    apply_initial(db, staging, b.id)
    db.commit()
    res = apply_initial(db, staging, _new_batch(db).id, replace=True)
    db.commit()
    assert res["replaced"] is True and "pre_backup_path" not in res


def test_apply_initial_replace_aborts_on_failed_backup(app, db, staging, monkeypatch):
    from app.services import backup
    monkeypatch.setattr(backup, "run_backup", lambda reason, app=None: {"status": "failed", "message": "디스크"})
    apply_initial(db, staging, _new_batch(db).id)
    db.commit()
    with pytest.raises(ImportRefused):
        apply_initial(db, staging, _new_batch(db).id, replace=True)
    db.rollback()


def test_settings_not_duplicated(app, db, staging):
    from app.models import AnnuityRule, CodeStatus, Country
    before = (db.scalar(select(func.count()).select_from(Country)),
              db.scalar(select(func.count()).select_from(CodeStatus)),
              db.scalar(select(func.count()).select_from(AnnuityRule)))
    apply_initial(db, staging, _new_batch(db).id)
    db.commit()
    after = (db.scalar(select(func.count()).select_from(Country)),
             db.scalar(select(func.count()).select_from(CodeStatus)),
             db.scalar(select(func.count()).select_from(AnnuityRule)))
    assert before == after
