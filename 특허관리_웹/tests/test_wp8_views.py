"""WP8 — 홈 대시보드 · 기한 관리 · 비용 통계/예산 · 현황 집계표 화면 테스트."""
from __future__ import annotations

import io
from datetime import date, timedelta

import pytest
from openpyxl import load_workbook

from app.models import AuditLog, BackupLog, DataIssue, DeadlineAck, LedgerEntry, Patent
from app.services import deadlines as dl
from app.views import dashboard

TODAY = date.today()
BIG = 987654321   # 화면에 금액이 노출되는지 확인할 표식 금액


def _years_ago(d: date, n: int) -> date:
    return dl.add_years(d, -n)


@pytest.fixture()
def data(db):
    """오늘 기준 상대 날짜로 만든 합성 데이터."""
    pats = {
        # 한국 등록: 다음 납기 = 오늘+10일 (6년차) → d30
        "d30": Patent(kind="특허", no=1, status="등록", country="한국", business_unit="반도체",
                      filed_date=_years_ago(TODAY, 6), reg_date=_years_ago(TODAY + timedelta(days=10), 5),
                      reg_no="10-0000001", title="=HYPERLINK(\"http://x\")"),
        # 한국 등록: 다음 납기 = 오늘+60일 → d90
        "d90": Patent(kind="특허", no=2, status="등록", country="한국", business_unit="GE",
                      filed_date=_years_ago(TODAY, 7), reg_date=_years_ago(TODAY + timedelta(days=60), 6),
                      title="반도체 장비"),
        # 한국 등록: 다음 납기 = 오늘+200일 → later, 직전 회차(오늘-165일) 원장 없음 → 납부 확인 필요
        "later": Patent(kind="특허", no=3, status="등록", country="한국", business_unit="GE",
                        filed_date=_years_ago(TODAY, 8), reg_date=_years_ago(TODAY + timedelta(days=200), 6),
                        title="세정 장치"),
        # PCT 등록 → 해당없음
        "none": Patent(kind="특허", no=4, status="등록", country="PCT", filed_date=_years_ago(TODAY, 2),
                       reg_date=_years_ago(TODAY, 1), title="국제"),
        "app": Patent(kind="특허", no=5, status="출원", country="미국", filed_date=_years_ago(TODAY, 1), title="출원건"),
        "tm": Patent(kind="상표", no=1, status="출원", country="한국", title="상표"),
        "ab": Patent(kind="특허", no=6, status="포기", country="한국", title="포기건"),
        "blank": Patent(kind="실용신안", no=1, status=None, country="중국", title="미정"),
    }
    db.add_all(pats.values())
    db.add_all([
        LedgerEntry(ledger="APP", kind="특허", no=1, total=BIG, written_date=TODAY, content="출원비용"),
        LedgerEntry(ledger="REG", kind="특허", no=1, total=1000, written_date=TODAY, content="6년차 연차료"),
        LedgerEntry(ledger="REG", kind="특허", no=2, total=500, written_date=TODAY.replace(year=TODAY.year - 1),
                    content="연차료"),
        LedgerEntry(ledger="APP", kind="특허", no=5, total=7, written_date=date(TODAY.year - 20, 1, 1)),
    ])
    db.commit()
    return pats


# ───────────────────────── 권한 ─────────────────────────
@pytest.mark.parametrize("path,need", [
    ("/", "viewer"), ("/summary/", "viewer"), ("/deadlines/", "finance"), ("/stats/", "finance"),
    ("/stats/?tab=budget", "finance"), ("/stats/?tab=agents", "finance"), ("/deadlines/?tab=unpaid", "finance"),
    ("/deadlines/export.xlsx", "finance"), ("/stats/export.xlsx", "finance"),
])
def test_role_access(as_role, data, path, need):
    c = as_role("viewer")
    assert c.get(path).status_code == (200 if need == "viewer" else 403)
    for role in ("finance", "admin"):
        c = as_role(role)
        assert c.get(path).status_code == 200, (role, path)


def test_empty_db_pages_render(as_role):
    for role in ("viewer", "finance", "admin"):
        c = as_role(role)
        for path in ("/", "/summary/"):
            assert c.get(path).status_code == 200
    c = as_role("admin")
    for path in ("/deadlines/", "/deadlines/?tab=unpaid", "/stats/", "/stats/?tab=budget", "/stats/?tab=agents"):
        r = c.get(path)
        assert r.status_code == 200, path
        assert "empty" in r.get_data(as_text=True)


# ───────────────────────── 홈 ─────────────────────────
def test_viewer_dashboard_has_no_amounts(as_role, data):
    html = as_role("viewer").get("/").get_data(as_text=True)
    assert "산업재산권 현황" in html and "최근 등록" in html
    assert f"{BIG:,}" not in html and str(BIG) not in html
    for word in ("지출", "예상 연차료", "납부 확인 필요", "다가오는 기한", "D-"):
        assert word not in html, word
    assert 'name="q"' in html                        # 빠른 검색
    assert "/summary/" in html                       # 집계표 링크


def test_finance_dashboard_kpis(as_role, data, app, db):
    c = as_role("finance")
    html = c.get("/").get_data(as_text=True)
    assert "등록 유지 건수" in html and "다가오는 기한" in html and "추정" in html
    assert f"{BIG:,}" in html and "1,000" in html    # 올해 출원 투자 / 올해 등록 지급수수료를 각각 표시
    assert f"{BIG + 1000:,}" not in html             # 출원(투자·자산)+등록(지급수수료) 합산 금액은 어디에도 없다
    assert "최근 변경" not in html                   # admin 전용

    with app.test_request_context():
        ctx = dashboard.finance_context(db, TODAY, "finance")
    k = ctx["kpi"]
    assert k["registered"] == 4
    assert k["d30"] == 1 and k["d90"] == 1 and k["within90"] == 2
    assert k["suspects"] == 1                        # '세정 장치' 직전 회차
    assert k["spend_app_this_year"] == BIG and k["spend_reg_this_year"] == 1000
    assert "spend_this_year" not in k
    assert k["forecast_year"] == TODAY.year + 1
    assert [t["p"].no for t in ctx["top"]][:3] == [1, 2, 3]
    assert len(ctx["monthly"]["counts"]) == 12
    assert ctx["trend"]["labels"][-1] == str(TODAY.year) and len(ctx["trend"]["labels"]) == 10
    assert ctx["trend"]["APP"][-1] == BIG and ctx["trend"]["REG"][-1] == 1000
    assert "audits" not in ctx


def test_admin_dashboard_audit_issues_banner(as_role, data, db):
    db.add_all([
        AuditLog(entity="patent", entity_id="1", action="update", field="title", actor_name="홍길동"),
        DataIssue(rule_code="X", severity="review"), DataIssue(rule_code="Y", severity="review"),
        DataIssue(rule_code="Z", severity="auto_fixed"),
        BackupLog(status="failed", message="디스크 없음", reason="manual"),
    ])
    db.commit()
    html = as_role("admin").get("/").get_data(as_text=True)
    assert "최근 변경" in html and "홍길동" in html
    assert "미해결 데이터 점검" in html and "/issues/" in html
    assert "백업 상태" in html and "디스크 없음" in html


# ───────────────────────── 기한 관리 ─────────────────────────
def test_deadlines_list_and_filters(as_role, data):
    c = as_role("finance")
    html = c.get("/deadlines/").get_data(as_text=True)
    assert "반도체 장비" in html and "세정 장치" in html
    assert "월별 다음 납기 건수" in html and "is-current" in html
    html = c.get("/deadlines/?band=d30").get_data(as_text=True)
    assert "10-0000001" in html and "반도체 장비" not in html
    html = c.get("/deadlines/?q=세정").get_data(as_text=True)
    assert "세정 장치" in html and "반도체 장비" not in html
    due = data["d90"].reg_date
    month = dl.add_years(due, 6).strftime("%Y-%m")
    html = c.get(f"/deadlines/?month={month}").get_data(as_text=True)
    assert "반도체 장비" in html
    html = c.get("/deadlines/?country=PCT").get_data(as_text=True)
    assert "국제" in html and "해당없음" in html


def test_deadlines_unpaid_tab(as_role, data):
    html = as_role("finance").get("/deadlines/?tab=unpaid").get_data(as_text=True)
    assert "세정 장치" in html and "일 지남" in html
    assert "반도체 장비" not in html                 # 직전 회차가 1년 가까이 지나 lookback 밖 + 원장 있음


def _ack(c, pid, due, state, **kw):
    return c.post("/deadlines/ack", json={"patent_id": pid, "due_date": due.isoformat(), "state": state, **kw})


def test_ack_post_audit_and_clear(as_role, data, db):
    p = data["d30"]
    due = dl.add_years(p.reg_date, 5)
    c = as_role("finance", "김재경")
    r = _ack(c, p.id, due, "검토중", note="확인중")
    assert r.status_code == 200 and r.get_json()["state"] == "검토중"
    db.expire_all()
    acks = db.query(DeadlineAck).filter_by(patent_id=p.id).all()
    assert [(a.due_date, a.state, a.note, a.actor) for a in acks] == [(due, "검토중", "확인중", "김재경")]
    html = c.get("/deadlines/?band=d30").get_data(as_text=True)
    assert "검토중" in html

    r = _ack(c, p.id, due, "납부완료")
    assert r.get_json()["moved"] is True
    db.expire_all()
    assert [a.state for a in db.query(DeadlineAck).filter_by(patent_id=p.id)] == ["납부완료"]
    # 납부완료 → 다음 회차로 넘어가 30일 이내에서 빠진다
    assert "10-0000001" not in c.get("/deadlines/?band=d30").get_data(as_text=True)

    r = _ack(c, p.id, due, "해제")
    assert r.status_code == 200 and r.get_json()["state"] is None
    db.expire_all()
    assert db.query(DeadlineAck).filter_by(patent_id=p.id).count() == 0
    logs = db.query(AuditLog).filter_by(entity="patent", entity_id=str(p.id)).order_by(AuditLog.id).all()
    assert [(a.action, a.old, a.new) for a in logs] == [
        ("deadline_ack", None, "검토중 (확인중)"),
        ("deadline_ack", "검토중", "납부완료"),
        ("deadline_ack_cancel", "납부완료", None),
    ]
    assert all(a.field == due.isoformat() and a.role == "finance" for a in logs)


def test_ack_form_post_redirect_and_validation(as_role, data, db):
    p = data["later"]
    c = as_role("finance")
    due = dl.add_years(p.reg_date, 5)      # 오늘-165일 무렵의 직전 회차
    r = c.post("/deadlines/ack", data={"patent_id": p.id, "due_date": due.isoformat(), "state": "납부완료",
                                       "next": "/deadlines/?tab=unpaid"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/deadlines/?tab=unpaid")
    # 납부완료 기록 → 납부 확인 필요에서 빠진다
    assert "세정 장치" not in c.get("/deadlines/?tab=unpaid").get_data(as_text=True)
    # 외부 next 는 무시
    r = c.post("/deadlines/ack", data={"patent_id": p.id, "due_date": due.isoformat(), "state": "검토중",
                                       "next": "https://evil.example/"})
    assert r.status_code == 302 and "evil" not in r.headers["Location"]
    assert _ack(c, p.id, due, "아무거나").status_code == 400
    assert c.post("/deadlines/ack", json={"patent_id": p.id, "due_date": "x", "state": "검토중"}).status_code == 400
    assert _ack(c, 99999, due, "검토중").status_code == 404
    assert _ack(as_role("viewer"), p.id, due, "검토중").status_code == 403


# ───────────────────────── 내보내기 ─────────────────────────
def _wb(resp):
    assert resp.status_code == 200
    assert resp.mimetype.endswith("spreadsheetml.sheet")
    return load_workbook(io.BytesIO(resp.data))


def test_deadlines_export_neutralizes_and_filters(as_role, data):
    c = as_role("finance")
    ws = _wb(c.get("/deadlines/export.xlsx?band=d30")).active
    values = [[cell.value for cell in row] for row in ws.iter_rows(min_row=4)]
    assert len(values) == 1
    assert values[0][5] == "'=HYPERLINK(\"http://x\")"     # 명칭: 수식 무력화
    assert values[0][1] == "특허"
    ws = _wb(c.get("/deadlines/export.xlsx?tab=unpaid")).active
    rows = [[cell.value for cell in row] for row in ws.iter_rows(min_row=4)]
    assert [r[5] for r in rows] == ["세정 장치"]


def test_stats_exports(as_role, data):
    c = as_role("finance")
    ws = _wb(c.get("/stats/export.xlsx?tab=pivot&axis=year")).active
    rows = [[cell.value for cell in row] for row in ws.iter_rows(min_row=4)]
    assert rows[-1][0] == "합계" and rows[-1][1] == BIG + 7        # 기본 = 출원 원장만 (등록 합산 없음)
    ws = _wb(c.get("/stats/export.xlsx?tab=pivot&axis=year&ledger=REG")).active
    rows = [[cell.value for cell in row] for row in ws.iter_rows(min_row=4)]
    assert rows[-1][0] == "합계" and rows[-1][1] == 1000 + 500
    ws = _wb(c.get(f"/stats/export.xlsx?tab=pivot&axis=kind&ledger=REG&year_from={TODAY.year}&year_to={TODAY.year}")).active
    rows = [[cell.value for cell in row] for row in ws.iter_rows(min_row=4)]
    assert rows[0][:2] == ["특허", 1000]
    wb = _wb(c.get("/stats/export.xlsx?tab=budget"))
    assert wb.sheetnames[1] == "합계"
    assert "연도별 추이" in wb.sheetnames and "분기별 예산" in wb.sheetnames
    wb = _wb(c.get("/stats/export.xlsx?tab=agents"))
    assert wb.active.title == "대리인별"


# ───────────────────────── 통계 화면 ─────────────────────────
def test_stats_pages(as_role, data):
    c = as_role("finance")
    html = c.get("/stats/?axis=country&ledger=APP").get_data(as_text=True)
    assert "국가별 비용" in html and f"{BIG:,}" in html and "pivot-data" in html
    assert 'value="ALL"' not in html and "출원 투자(특허취득·자산)" in html and "등록 지급수수료" in html
    html = c.get("/stats/?axis=year&year_from=2200&year_to=2200").get_data(as_text=True)
    assert "조건에 맞는 원장 행이 없습니다" in html
    html = c.get("/stats/?tab=budget").get_data(as_text=True)
    assert f"{TODAY.year + 1}년 예상 연차료" in html and "추정" in html
    assert "yearly-chart" in html and "연도별 추이" in html and "전년 대비" in html
    assert f"{TODAY.year + 1}년 분기별 예산" in html and "quarter-chart" in html and "출원 투자(자산)는 오른쪽 별도 열" in html
    html = c.get("/stats/?tab=agents").get_data(as_text=True)
    assert "대리인별 비용" in html
    # 잘못된 축/값은 기본값으로
    assert c.get("/stats/?axis=hack&ledger=X&basis=Y&year_from=abc").status_code == 200


# ───────────────────────── 현황 집계표 ─────────────────────────
def test_summary(as_role, data):
    html = as_role("viewer").get("/summary/").get_data(as_text=True)
    assert f"◈ 산업재산권 현황 - {TODAY:%Y.%m.%d}" in html
    assert "원본 대비 수정" in html                                    # 각주
    # 한국·특허·등록 = 3건 (d30, d90, later) → 목록 링크
    assert "/patents/?country=%ED%95%9C%EA%B5%AD&amp;kind=%ED%8A%B9%ED%97%88&amp;status=%EB%93%B1%EB%A1%9D\">3<" in html
    assert "포기건" not in html and f"{BIG:,}" not in html
    assert "상태별 건수" in html and "권리별 건수" in html
