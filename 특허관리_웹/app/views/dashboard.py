"""홈 대시보드 (WP8) — 역할별.

- viewer        : 권리 요약(구분별·상태 분포), 국가×권리 건수표 요약, 최근 등록 10건, 빠른 검색. 금액 없음.
- finance/admin : KPI(등록 유지·30/90일 납기·납부 확인 필요·올해 출원 투자/등록 지급수수료(별도)·내년 예상 연차료), 백업 배너,
                  다가오는 기한 Top 15, 월별 납기 차트, 연도별 비용 추이, (admin) 최근 변경·미해결 점검.
"""
from __future__ import annotations

from datetime import date
from typing import Any

from flask import Blueprint, render_template
from sqlalchemy import func, select

from app.auth.roles import ROLE_ADMIN, ROLE_FINANCE, current_role, has_role, require_role
from app.db import get_session
from app.models import KINDS, AuditLog, DataIssue, Patent
from app.services import backup, forecast, payments, stats
from app.services import deadlines as dl

bp = Blueprint("dashboard", __name__, url_prefix=None)  # 루트(/)

TOP_N = 15
TREND_YEARS = 10


def _kind_tiles(s) -> list[dict]:
    total: dict[str, int] = {k: 0 for k in KINDS}
    reg: dict[str, int] = {k: 0 for k in KINDS}
    for kind, status in s.execute(select(Patent.kind, Patent.status).where(Patent.deleted_at.is_(None))):
        if kind not in total:
            total[kind] = 0
            reg[kind] = 0
        total[kind] += 1
        if status == "등록":
            reg[kind] += 1
    return [{"kind": k, "total": total[k], "reg": reg[k],
             "pct": round(reg[k] * 100 / total[k]) if total[k] else 0} for k in total]


def _recent_registrations(s, limit: int = 10) -> list[Patent]:
    return list(s.scalars(
        select(Patent).where(Patent.deleted_at.is_(None), Patent.reg_date.is_not(None))
        .order_by(Patent.reg_date.desc(), Patent.id.desc()).limit(limit)
    ))


def viewer_context(s) -> dict[str, Any]:
    """조회 권한에서도 보이는 요약 (금액 없음)."""
    sc = stats.status_counts(s)
    return {
        "sc": sc,
        "kind_tiles": _kind_tiles(s),
        "count_table": stats.count_table(s),
        "recent_regs": _recent_registrations(s),
    }


def finance_context(s, today: date, role: str) -> dict[str, Any]:
    infos = dl.compute_all(s, today)
    bands = dl.band_counts(infos)
    upcoming = [i for i in infos if i.next_due is not None][:TOP_N]
    pmap = {p.id: p for p in s.scalars(select(Patent).where(Patent.id.in_([i.patent_id for i in upcoming])))} \
        if upcoming else {}
    top = [{"info": i, "p": pmap[i.patent_id]} for i in upcoming if i.patent_id in pmap]

    suspects = payments.unpaid_suspects(s, today)
    fc_rows = forecast.forecast_next_year(s, today=today)
    fc = forecast.forecast_summary(fc_rows)

    y = today.year
    # 출원 투자(자산)와 등록 지급수수료(비용)는 계정이 달라 각각 따로 집계한다 (합계 없음).
    trend_app = stats.cost_pivot(s, "year", "APP", "written", y - TREND_YEARS + 1, y)
    trend_reg = stats.cost_pivot(s, "year", "REG", "written", y - TREND_YEARS + 1, y)
    app_by_year = {r["key"]: r for r in trend_app["rows"]}
    reg_by_year = {r["key"]: r for r in trend_reg["rows"]}
    years = [str(v) for v in range(y - TREND_YEARS + 1, y + 1)]
    trend_chart = {
        "labels": years,
        "APP": [app_by_year.get(k, {}).get("APP", 0) for k in years],
        "REG": [reg_by_year.get(k, {}).get("REG", 0) for k in years],
    }
    this_app = app_by_year.get(str(y), {})
    this_reg = reg_by_year.get(str(y), {})
    reg_count = int(s.scalar(select(func.count(Patent.id)).where(
        Patent.deleted_at.is_(None), Patent.status == "등록")) or 0)

    ctx: dict[str, Any] = {
        "kpi": {
            "registered": reg_count,
            "overdue": bands["overdue"],
            "d30": bands["d30"],
            "d90": bands["d90"],
            "within90": bands["overdue"] + bands["d30"] + bands["d90"],
            "suspects": len(suspects),
            "spend_app_this_year": int(this_app.get("total", 0)),
            "spend_app_this_year_count": int(this_app.get("count", 0)),
            "spend_reg_this_year": int(this_reg.get("total", 0)),
            "spend_reg_this_year_count": int(this_reg.get("count", 0)),
            "forecast_year": y + 1,
            "forecast_amount": fc["total"]["est_amount"],
            "forecast_count": fc["total"]["count"],
            "forecast_unknown": fc["total"]["unknown_count"],
        },
        "banner": backup.backup_banner(s),
        "top": top,
        "monthly": {"year": y, "counts": dl.monthly_counts(infos, y),
                    "next_counts": dl.monthly_counts(infos, y + 1), "cur_month": today.month},
        "trend": trend_chart,
        "suspects_preview": suspects[:5],
    }
    if has_role(ROLE_ADMIN, role):
        ctx["audits"] = list(s.scalars(select(AuditLog).order_by(AuditLog.ts.desc(), AuditLog.id.desc()).limit(10)))
        ctx["issue_count"] = int(s.scalar(select(func.count(DataIssue.id)).where(
            DataIssue.severity == "review", DataIssue.resolved_at.is_(None))) or 0)
    return ctx


@bp.get("/")
@require_role("viewer")
def index():
    """홈 첫 화면."""
    s = get_session()
    role = current_role()
    today = date.today()
    ctx = viewer_context(s)
    is_fin = has_role(ROLE_FINANCE, role)
    if is_fin:
        ctx.update(finance_context(s, today, role))
    return render_template("dashboard/index.html", title="홈", is_fin=is_fin,
                           band_labels=dl.BAND_LABELS, **ctx)
