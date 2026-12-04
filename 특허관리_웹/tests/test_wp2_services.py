"""WP2 — 비용·대사·집계·통계·예측·알림 서비스 테스트 (모델로 직접 데이터 구성)."""
from __future__ import annotations

from datetime import date, datetime

import pytest

from app.models import (
    Agent, BackupLog, DataIssue, LedgerEntry, Patent, ReconcileBook,
)
from app.services import alerts, costs, forecast, stats

NOW = datetime(2026, 12, 1, 9, 0)


def L(ledger, kind, no, total, status_at=None, content=None, written=None, paid=None, deleted=False, agent=None,
      agent_id=None):
    return LedgerEntry(ledger=ledger, kind=kind, no=no, total=total, status_at=status_at or
                       ("출원" if ledger == "APP" else "등록"), content=content, written_date=written,
                       paid_date=paid, deleted_at=NOW if deleted else None, agent_text=agent, agent_id=agent_id)


@pytest.fixture()
def data(db):
    """소규모 합성 데이터."""
    ag = Agent(name="가나특허")
    db.add(ag)
    db.flush()
    pats = [
        Patent(kind="특허", no=1, status="등록", country="한국", business_unit="반도체",
               filed_date=date(2018, 6, 11), reg_date=date(2018, 12, 3), title="A"),
        Patent(kind="특허", no=2, status="출원", country="미국", business_unit="GE", filed_date=date(2025, 1, 1)),
        Patent(kind="특허", no=3, status="포기", country="한국", business_unit="반도체", reg_cost_override=777),
        Patent(kind="특허", no=4, status="등록", country="한국", business_unit="GE",
               filed_date=date(2015, 1, 1), reg_date=date(2016, 7, 1)),
        # (특허, 4) dup 행 — 같은 비용을 받는다
        Patent(kind="특허", no=4, dup_seq=1, status="등록", country="한국", business_unit="GE"),
        Patent(kind="상표", no=1, status="등록", country="한국", business_unit="GE",
               filed_date=date(2016, 1, 1), reg_date=date(2017, 3, 1)),
        Patent(kind="실용신안", no=1, status="출원", country="중국", filed_date=date(2026, 1, 1)),
        Patent(kind="디자인", no=1, status="공개", country="한국"),
        Patent(kind="특허", no=9, status="등록", country="한국", deleted_at=NOW),   # 삭제
        Patent(kind="특허", no=10, status=None, country="독일"),
    ]
    db.add_all(pats)
    db.add_all([
        L("APP", "특허", 1, 100, written=date(2018, 3, 1), paid=date(2018, 4, 1), agent="가나특허", agent_id=ag.id),
        L("APP", "특허", 1, 50, written=date(2019, 1, 1), agent="가나특허 "),
        L("APP", "특허", 1, 999, written=date(2019, 1, 1), deleted=True),
        L("APP", "특허", 2, 70, written=date(2025, 2, 1)),
        L("APP", "특허", 4, 30, written=date(2015, 2, 1)),
        L("APP", "상표", 1, 5, written=date(2016, 2, 1)),
        L("APP", "실용신안", 1, 11, written=date(2026, 2, 1)),
        L("APP", "특허", 99, 3, written=None),                      # 마스터 없음
        L("REG", "특허", 1, 200, "등록", "등록료", date(2018, 12, 10)),
        L("REG", "특허", 1, 40, "등록", "4년차 연차료", date(2021, 11, 1)),
        L("REG", "특허", 1, 60, "등록", "5년차 연차료", date(2022, 11, 20)),
        L("REG", "특허", 1, 15, "출원", "기타", date(2018, 5, 1)),     # 상태 불일치 → 제외
        L("REG", "특허", 3, 500, "포기", "등록료", date(2019, 1, 1)),  # override 로 무시
        L("REG", "특허", 4, 80, "등록", "유지료 납부", date(2020, 7, 1)),
        L("REG", "상표", 1, 300, "등록", "상표 갱신", date(2017, 3, 5)),
        L("REG", "특허", 1, 9999, "등록", "연차료", date(2023, 1, 1), deleted=True),
    ])
    db.flush()
    return {p.kind + str(p.no) + "-" + str(p.dup_seq): p for p in pats}


# ───────────────────────── costs ─────────────────────────
def test_patent_costs(db, data):
    c = costs.patent_costs(db)
    assert c[("특허", 1)] == costs.CostPair(app=150, reg=300, reg_overridden=False)  # 15 (출원 상태) 제외, 삭제 제외
    assert c[("특허", 3)] == costs.CostPair(app=0, reg=777, reg_overridden=True)
    assert c[("특허", 4)].app == 30 and c[("특허", 4)].reg == 80
    assert c[("특허", 2)].reg == 0 and c[("특허", 2)].app == 70
    assert ("특허", 9) not in c and ("특허", 99) not in c
    assert not hasattr(c[("특허", 1)], "total")      # 출원·등록 합산 속성 없음


def test_costs_for_matches_and_status_change(db, data):
    p1 = data["특허1-0"]
    assert costs.costs_for(db, p1) == costs.CostPair(150, 300, False)
    p1.status = "출원"   # 상태가 바뀌면 그 상태의 REG 행만
    db.flush()
    assert costs.costs_for(db, p1).reg == 15
    assert costs.costs_for(db, data["특허3-0"]) == costs.CostPair(0, 777, True)
    assert costs.costs_for(db, data["특허4-1"]).app == 30   # dup 행도 같은 값
    p10 = data["특허10-0"]
    assert costs.costs_for(db, p10) == costs.CostPair(0, 0, False)


def test_cost_breakdown_explains_exclusions(db, data):
    flat = costs.cost_breakdown(db, data["특허1-0"])
    assert [r["ledger"] for r in flat] == ["APP"] * 2 + ["REG"] * 4
    assert sum(r["total"] for r in flat if r["included"]) == 450
    b = costs.cost_breakdown_summary(db, data["특허1-0"])
    assert b["app_cost"] == 150 and b["reg_cost"] == 300 and not b["reg_overridden"]
    assert len(b["app_rows"]) == 2   # 삭제 행 제외
    excl = [r for r in b["reg_rows"] if not r["included"]]
    assert len(excl) == 1 and "상태 불일치" in excl[0]["reason"] and excl[0]["total"] == 15
    assert b["reg_excluded_sum"] == 15
    b3 = costs.cost_breakdown_summary(db, data["특허3-0"])
    assert b3["reg_cost"] == 777 and b3["reg_overridden"] and b3["reg_ledger_sum"] == 500
    assert all(not r["included"] and "override" in r["reason"] for r in b3["reg_rows"])


def test_ledger_totals(db, data):
    t = costs.ledger_totals(db)
    assert t["APP"] == 100 + 50 + 70 + 30 + 5 + 11 + 3
    assert t["REG"] == 200 + 40 + 60 + 15 + 500 + 80 + 300
    assert "ALL" not in t and t["counts"] == {"APP": 7, "REG": 7}   # 두 원장은 합산하지 않는다


def test_reconcile_table(db, data):
    db.add_all([ReconcileBook(kind="특허", scope="등록", book_amount=200),
                ReconcileBook(kind="특허", scope="출원중", book_amount=70)])
    db.flush()
    r = costs.reconcile_full(db)
    assert costs.reconcile_table(db) == r["rows"]
    rows = {(x["kind"], x["scope"]): x for x in r["rows"]}
    assert [(x["kind"], x["scope"]) for x in r["rows"]][:4] == [("특허", "등록"), ("특허", "출원중"),
                                                                 ("실용신안", "등록"), ("실용신안", "출원중")]
    # 특허 등록: 1(150) + 4(30) + 4 dup(30) — 출원비용만, 삭제(9) 제외
    assert rows[("특허", "등록")]["mgmt_amount"] == 210 and rows[("특허", "등록")]["count"] == 3
    assert rows[("특허", "등록")]["diff"] == 200 - 210
    assert rows[("특허", "출원중")]["mgmt_amount"] == 70 and rows[("특허", "출원중")]["diff"] == 0
    assert rows[("실용신안", "출원중")]["mgmt_amount"] == 11 and rows[("실용신안", "출원중")]["book_amount"] is None
    assert rows[("실용신안", "출원중")]["diff"] is None
    assert rows[("상표", "등록")]["mgmt_amount"] == 5 and rows[("상표", "등록")]["label"] == "상표권"
    st = {x["status"]: x for x in r["status_rows"]}
    assert [x["status"] for x in r["status_rows"]][:8] == list(costs.RECONCILE_STATUSES)
    assert st["등록"]["count"] == 4 and st["공개"]["count"] == 1 and st["(빈칸)"]["extra"]
    assert r["status_total"] == 9


# ───────────────────────── stats ─────────────────────────
def test_count_table(db, data):
    t = stats.count_table(db)
    assert t["countries"] == ["한국", "독일", "미국", "중국", "일본", "대만", "PCT", "유럽"]
    assert t["kinds"] == ["특허", "실용신안", "디자인", "상표"]
    c = t["cells"]
    assert c[("한국", "특허", "등록")] == 3          # 1, 4, 4dup (삭제 9 제외)
    assert c[("미국", "특허", "출원")] == 1
    assert c[("중국", "실용신안", "출원")] == 1      # 원본 버그 수정: 실용신안 실제 집계
    assert c[("한국", "상표", "등록")] == 1 and c[("미국", "상표", "등록")] == 0   # 한국 하드코딩 수정
    assert c[("한국", "디자인", "출원")] == 0        # '공개'는 출원으로 세지 않음(원본 COUNTIFS)
    assert t["row_totals"]["한국"] == {"출원": 0, "등록": 4}
    assert t["col_totals"][("특허", "등록")] == 3
    assert t["grand_total"] == {"출원": 2, "등록": 4}
    assert t["rows"][0]["cells"]["특허"]["등록"] == 3
    assert len(t["footnotes"]) >= 3


def test_count_table_other_countries(db, data):
    db.add(Patent(kind="특허", no=50, status="등록", country="브라질"))
    db.flush()
    t = stats.count_table(db)
    assert t["other_countries"] == {"브라질": {"출원": 0, "등록": 1}}
    assert t["grand_total"]["등록"] == 4


def test_status_counts(db, data):
    s = stats.status_counts(db)
    assert s["total"] == 9
    assert s["by_status"]["등록"] == 4 and s["by_status"]["(빈칸)"] == 1
    assert list(s["by_status"])[0] == "출원"
    assert s["by_kind"] == {"특허": 6, "실용신안": 1, "디자인": 1, "상표": 1}
    assert list(s["by_country"])[:2] == ["한국", "독일"]


def test_cost_pivot_year_written_and_paid(db, data):
    p = stats.cost_pivot(db, "year", "APP", "written")
    keys = [r["key"] for r in p["rows"]]
    assert keys == sorted(k for k in keys if k != "(미상)") + ["(미상)"]
    y2018 = next(r for r in p["rows"] if r["key"] == "2018")
    assert y2018["APP"] == 100 and y2018["REG"] == 0 and y2018["total"] == 100   # 등록 원장은 섞이지 않는다
    assert p["totals"]["total"] == costs.ledger_totals(db)["APP"]
    assert [c["key"] for c in p["columns"]] == ["APP"]
    assert p["chart"]["labels"] == keys and len(p["chart"]["datasets"]) == 1
    r = stats.cost_pivot(db, "year", "REG", "written")
    y2018r = next(x for x in r["rows"] if x["key"] == "2018")
    assert y2018r["REG"] == 215 and y2018r["APP"] == 0 and y2018r["total"] == 215
    assert r["totals"]["total"] == costs.ledger_totals(db)["REG"]
    assert [c["key"] for c in r["columns"]] == ["REG"]
    with pytest.raises(ValueError):
        stats.cost_pivot(db, "year", "ALL")                    # 출원+등록 합산 조회는 지원하지 않는다
    pp = stats.cost_pivot(db, "year", "APP", "paid")
    assert [c["key"] for c in pp["columns"]] == ["APP"]
    assert next(r for r in pp["rows"] if r["key"] == "2018")["APP"] == 100
    assert next(r for r in pp["rows"] if r["key"] == "(미상)")["count"] == 6


def test_cost_pivot_year_range_and_axes(db, data):
    p = stats.cost_pivot(db, "year", "REG", "written", year_from=2019, year_to=2021)
    assert [r["key"] for r in p["rows"]] == ["2019", "2020", "2021"]
    k = stats.cost_pivot(db, "kind", "APP")
    assert [r["key"] for r in k["rows"]] == ["특허", "실용신안", "상표"]
    c = stats.cost_pivot(db, "country", "APP")
    ck = {r["key"]: r["APP"] for r in c["rows"]}
    assert ck["한국"] == 150 + 30 + 5 and ck["미국"] == 70 and ck["(미연결)"] == 3
    s = stats.cost_pivot(db, "status", "REG")
    assert {r["key"]: r["REG"] for r in s["rows"]}["포기"] == 500
    a = stats.cost_pivot(db, "agent", "APP")
    assert {r["key"]: r["APP"] for r in a["rows"]}["가나특허"] == 150   # agent_id 이름 + 공백 정리
    bu = stats.cost_pivot(db, "business_unit", "APP")
    assert {r["key"] for r in bu["rows"]} >= {"반도체", "GE"}
    m = stats.cost_pivot(db, "month", "APP")
    assert m["rows"][0]["key"] == "2015-02"
    with pytest.raises(ValueError):
        stats.cost_pivot(db, "bogus")


# ───────────────────────── forecast ─────────────────────────
def test_forecast_next_year(db, data):
    db.add(Patent(kind="특허", no=20, status="등록", country="한국", business_unit="반도체",
                  filed_date=date(2016, 1, 1), reg_date=date(2017, 5, 5)))
    db.add(Patent(kind="특허", no=21, status="등록", country="일본", filed_date=date(2016, 1, 1),
                  reg_date=date(2017, 6, 6)))
    db.flush()
    rows = forecast.forecast_next_year(db, 2027, today=date(2026, 12, 3))
    by = {(r["kind"], r["no"]): r for r in rows}
    r1 = by[("특허", 1)]
    assert r1["due_date"] == date(2027, 12, 3) and r1["year_no"] == 10
    assert r1["est_amount"] == 60 and r1["basis"] == "same_patent" and r1["basis_label"] == "동일건 최근"
    # 한국 평균: (40 + 60 + 80 + 상표갱신 300) / 4 = 120  (삭제 행·'등록료' 제외)
    r20 = by[("특허", 20)]
    assert r20["basis"] == "country_avg" and r20["est_amount"] == 120 and r20["basis_label"] == "국가 평균"
    r21 = by[("특허", 21)]
    assert r21["est_amount"] is None and r21["basis"] == "unknown" and r21["basis_label"] == "미상"
    # 상표 1: 등록 2017-03-01 → 다음 갱신 2027-03-01, '갱신' 행 300
    assert by[("상표", 1)]["est_amount"] == 300 and by[("상표", 1)]["year_no"] == 1
    assert ("특허", 2) not in by     # 출원 상태 제외
    assert [r["due_date"] for r in rows] == sorted(r["due_date"] for r in rows)

    s = forecast.forecast_summary(rows)
    assert s["total"]["count"] == len(rows) and s["total"]["unknown_count"] == 1
    assert s["total"]["est_amount"] == sum(r["est_amount"] or 0 for r in rows)
    assert len(s["by_month"]) == 12
    jp = next(x for x in s["by_country"] if x["key"] == "일본")
    assert jp["unknown_count"] == 1 and jp["est_amount"] == 0
    assert {x["key"] for x in s["by_business_unit"]} >= {"반도체", "GE"}


def test_quarterly_budget_separates_ledgers(db):
    """분기별 예산: 예상(납기)과 실적(REG 작성일)을 분기로 나누고, APP·삭제 행은 제외한다."""
    def add(**kw):
        db.add(LedgerEntry(no=999, kind="특허", **kw))
    add(ledger="REG", written_date=date(2030, 2, 10), content="연차료 납부", total=90)
    add(ledger="REG", written_date=date(2030, 2, 20), content="등록료", total=500)
    add(ledger="REG", written_date=date(2030, 8, 5), content="유지료", total=40)
    add(ledger="APP", written_date=date(2030, 2, 11), content="출원 수수료", total=777)      # 출원 투자: 제외
    add(ledger="REG", written_date=date(2030, 3, 1), content="연차료", total=999, deleted_at=datetime(2030, 3, 2))
    add(ledger="REG", written_date=date(2029, 12, 31), content="연차료", total=55)          # 다른 해
    db.flush()
    rows = [{"due_date": date(2030, 2, 1), "est_amount": 100},
            {"due_date": date(2030, 8, 1), "est_amount": None},
            {"due_date": date(2030, 11, 1), "est_amount": 60}]
    b = forecast.quarterly_budget(db, 2030, rows, today=date(2030, 8, 15))
    q = b["quarters"]
    assert [x["state"] for x in q] == ["past", "past", "current", "future"]
    assert q[0]["est_amount"] == 100 and q[0]["act_annuity"] == 90 and q[0]["act_other"] == 500
    assert q[0]["act_total"] == 590 and q[0]["diff"] == 10 and q[0]["rate"] == 90
    assert q[2]["est_amount"] == 0 and q[2]["unknown_count"] == 1 and q[2]["act_annuity"] == 40
    assert q[3]["est_amount"] == 60 and q[3]["act_total"] == 0 and q[3]["rate"] == 0
    t = b["total"]
    assert t["est_amount"] == 160 and t["act_annuity"] == 130 and t["act_other"] == 500
    assert t["act_total"] == 630            # 출원 투자 777 은 어디에도 합산되지 않는다
    assert q[3]["cum_est"] == 160 and q[3]["cum_act"] == 130
    assert q[0]["app_actual"] == 777 and t["app_actual"] == 777           # 출원 투자는 별도 열에만


def test_yearly_trend_keeps_ledgers_apart_with_yoy(db):
    """연도별 추이: 출원 투자와 등록 지급수수료는 각각 집계·전년 대비하고 합산하지 않는다."""
    def add(**kw):
        db.add(LedgerEntry(no=998, kind="특허", **kw))
    add(ledger="APP", written_date=date(2038, 5, 1), content="출원", total=1000)
    add(ledger="APP", written_date=date(2039, 5, 1), content="출원", total=1500)
    add(ledger="APP", written_date=date(2040, 5, 1), content="출원", total=1200)
    add(ledger="REG", written_date=date(2039, 6, 1), content="연차료", total=200)
    add(ledger="REG", written_date=date(2040, 6, 1), content="연차료", total=300)
    add(ledger="REG", written_date=date(2040, 7, 1), content="등록료", total=100)
    add(ledger="REG", written_date=date(2040, 8, 1), content="연차료", total=999, deleted_at=datetime(2040, 8, 2))
    db.flush()
    tr = forecast.yearly_trend(db, 2040, span=3, today=date(2040, 9, 1))
    ys = {y["year"]: y for y in tr["years"]}
    assert tr["first"] == 2038 and [y["year"] for y in tr["years"]] == [2038, 2039, 2040]
    assert ys[2039]["app"] == 1500 and ys[2039]["app_diff"] == 500 and ys[2039]["app_pct"] == 50
    assert ys[2040]["app_diff"] == -300 and ys[2040]["app_pct"] == -20
    assert ys[2040]["reg"] == 400 and ys[2040]["reg_annuity"] == 300 and ys[2040]["reg_other"] == 100
    assert ys[2040]["reg_diff"] == 200 and ys[2040]["reg_pct"] == 100       # 200 → 400
    assert ys[2038]["reg"] == 0 and ys[2038]["app_diff"] is None            # 한 해 앞(2037) 자료 없음
    assert ys[2039]["reg_pct"] is None                                       # 전년 실적 0 → 증감률 없음
    assert ys[2038]["est"] is None and ys[2040]["est"] is not None            # 예상은 올해 이후만
    assert "total" not in ys[2040] and ys[2040]["app"] + ys[2040]["reg"] != ys[2040]["reg"]  # 합산 키 없음


def test_forecast_default_year(db, data):
    rows = forecast.forecast_next_year(db, today=date(2026, 12, 3))
    assert all(r["due_date"].year == 2027 for r in rows)


# ───────────────────────── alerts ─────────────────────────
def test_alert_counts_by_role(db, data):
    today = date(2026, 11, 20)   # 특허1 납기 2026-12-03 (D-13), 특허4 2027-07-01
    v = alerts.alert_counts(db, "viewer", today)
    assert v == {"overdue": 0, "d30": 0, "d90": 0, "issues": 0, "backup_failed": False, "total": 0}
    db.add(DataIssue(rule_code="X", severity="review"))
    db.add(DataIssue(rule_code="Y", severity="review", resolved_at=NOW))
    db.add(DataIssue(rule_code="Z", severity="auto_fixed"))
    db.add(BackupLog(ts=datetime(2026, 11, 1), status="ok"))
    db.add(BackupLog(ts=datetime(2026, 11, 2), status="failed"))
    db.flush()
    f = alerts.alert_counts(db, "finance", today)
    assert f["d30"] == 1 and f["issues"] == 0 and f["backup_failed"] is False and f["total"] == 1
    a = alerts.alert_counts(db, "admin", today)
    assert a["issues"] == 1 and a["backup_failed"] is True and a["total"] == 1 + 1 + 1
    db.add(BackupLog(ts=datetime(2026, 11, 3), status="ok"))
    db.flush()
    assert alerts.alert_counts(db, "admin", today)["backup_failed"] is False


def test_alerts_api_endpoint(app, as_role):
    c = as_role("admin")
    r = c.get("/api/alerts")
    assert r.status_code == 200
    j = r.get_json()
    assert set(j) >= {"overdue", "d30", "d90", "issues", "backup_failed", "total"}


def test_alert_backup_partial_is_not_failure(db, data):
    """WP9: 'partial'(로컬 성공) 은 알림 종의 백업 실패로 세지 않고 배너(warn)로만 알린다."""
    from app.services import backup

    today = date(2026, 11, 20)
    db.add(BackupLog(ts=datetime.now(), status="partial", message="추가 경로 쓰기 실패"))
    db.flush()
    assert alerts.alert_counts(db, "admin", today)["backup_failed"] is False
    banner = backup.backup_banner(db)
    assert banner is not None and banner["level"] == "warn" and "일부 실패" in banner["message"]
    db.add(BackupLog(ts=datetime.now(), status="failed", message="디스크"))
    db.flush()
    assert alerts.alert_counts(db, "admin", today)["backup_failed"] is True
