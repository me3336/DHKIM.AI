"""비용 통계·예산 화면 (WP8) — 재경 이상.

탭
- pivot  : 축(연도/월/권리/국가/대리인/사업부/상태) × 원장(출원 투자 / 등록 지급수수료 — 합산 없음) 비용 피벗 + 막대 차트
- budget : 연도별 예산(연차료 예측) — 분기별 예측 vs 진행된 비용 + forecast_next_year 표 + 국가·사업부·월별 합계
- agents : 대리인별 빠른 보기
각 표는 /stats/export.xlsx?tab=... 로 내보낸다 (현재 조건 그대로).
"""
from __future__ import annotations

import io
from datetime import date
from typing import Any

from flask import Blueprint, render_template, request, send_file, url_for

from app.auth.roles import require_role
from app.db import get_session
from app.models import LEDGER_ACCOUNT_LABELS, LEDGER_LABELS
from app.services import forecast, stats
from app.excel.common import safe_cell as xl_safe
from app.views.deadlines import XLSX_MIME

bp = Blueprint("stats", __name__, url_prefix="/stats")

TABS = {"pivot": "비용 피벗", "budget": "연도별 예산(분기 예측·실적)", "agents": "대리인별"}
# 출원(투자·자산)과 등록(지급수수료·비용)은 계정이 달라 "전체" 합산 선택지를 두지 않는다.
LEDGER_OPTS = dict(LEDGER_ACCOUNT_LABELS)
BASIS_OPTS = {"written": "작성일", "paid": "입금일"}


def _int(v: Any) -> int | None:
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        return None
    return n if 1900 <= n <= 2200 else None


def parse_params(args) -> dict[str, Any]:
    axes = [a["key"] for a in stats.pivot_axes()]
    p = {
        "axis": args.get("axis") if args.get("axis") in axes else "year",
        "ledger": args.get("ledger") if args.get("ledger") in LEDGER_OPTS else "APP",
        "basis": args.get("basis") if args.get("basis") in BASIS_OPTS else "written",
        "year_from": _int(args.get("year_from")),
        "year_to": _int(args.get("year_to")),
        "year": _int(args.get("year")),
    }
    if p["year_from"] and p["year_to"] and p["year_from"] > p["year_to"]:
        p["year_from"], p["year_to"] = p["year_to"], p["year_from"]
    return p


def _pivot(s, p: dict, axis: str | None = None) -> dict:
    return stats.cost_pivot(s, axis or p["axis"], p["ledger"], p["basis"], p["year_from"], p["year_to"])


def _budget(s, p: dict, today: date) -> tuple[int, list[dict], dict]:
    year = p["year"] or today.year + 1
    rows = forecast.forecast_next_year(s, year=year, today=today)
    for r in rows:
        r["no_label"] = str(r["no"])
    return year, rows, forecast.forecast_summary(rows)


def _quarters(s, year: int, rows: list[dict], today: date) -> dict:
    return forecast.quarterly_budget(s, year, rows, today)


def _query(p: dict, tab: str, **extra) -> dict:
    q = {k: v for k, v in {"tab": tab, "axis": p["axis"], "ledger": p["ledger"], "basis": p["basis"],
                            "year_from": p["year_from"], "year_to": p["year_to"], "year": p["year"]}.items()
         if v not in (None, "")}
    q.update(extra)
    return q


@bp.get("/")
@require_role("finance")
def index():
    """비용 통계·예산."""
    s = get_session()
    today = date.today()
    tab = request.args.get("tab") if request.args.get("tab") in TABS else "pivot"
    p = parse_params(request.args)
    ctx: dict[str, Any] = {}
    if tab == "pivot":
        ctx["pivot"] = _pivot(s, p)
    elif tab == "agents":
        ctx["pivot"] = _pivot(s, p, "agent")
    else:
        year, rows, summary = _budget(s, p, today)
        ctx.update(budget_year=year, budget_rows=rows, budget=summary, quarters=_quarters(s, year, rows, today),
                   trend=forecast.yearly_trend(s, year, 5, today))
    axis_labels = {a["key"]: a["label"] for a in stats.pivot_axes()}
    return render_template(
        "stats/index.html", title="비용 통계·예산", tab=tab, tabs=TABS, p=p,
        axes=stats.pivot_axes(), axis_labels=axis_labels, ledger_opts=LEDGER_OPTS, basis_opts=BASIS_OPTS,
        ledger_labels=LEDGER_LABELS, basis_labels=forecast.BASIS_LABELS, today=today,
        export_url=url_for("stats.export_xlsx", **_query(p, tab)),
        query=lambda **kw: _query(p, kw.pop("tab", tab), **kw),
        **ctx,
    )


# ───────────────────────── 내보내기 ─────────────────────────
def _style_header(ws, row: int, labels: list[str], widths: list[int]):
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    fill = PatternFill("solid", fgColor="DCE6F1")
    for ci, (lbl, w) in enumerate(zip(labels, widths), start=1):
        c = ws.cell(row=row, column=ci, value=lbl)
        c.font = Font(bold=True)
        c.fill = fill
        c.alignment = Alignment(horizontal="center")
        ws.column_dimensions[get_column_letter(ci)].width = w


def _write_table(ws, start_row: int, title: str, labels: list[str], widths: list[int],
                 rows: list[list[Any]], money_cols: set[int], total: list[Any] | None = None) -> int:
    from openpyxl.styles import Font
    ws.cell(row=start_row, column=1, value=xl_safe(title)).font = Font(bold=True, size=12)
    hr = start_row + 2
    _style_header(ws, hr, labels, widths)
    r = hr
    for r, vals in enumerate(rows, start=hr + 1):
        for ci, v in enumerate(vals, start=1):
            c = ws.cell(row=r, column=ci, value=xl_safe(v))
            if ci in money_cols:
                c.number_format = "#,##0"
            elif isinstance(v, date):
                c.number_format = "yyyy-mm-dd"
    if total is not None:
        r += 1
        for ci, v in enumerate(total, start=1):
            c = ws.cell(row=r, column=ci, value=v)
            c.font = Font(bold=True)
            if ci in money_cols:
                c.number_format = "#,##0"
    return r + 2


def _pivot_sheet(ws, pv: dict, title: str) -> None:
    cols = pv["columns"]
    labels = [title.split(" ")[0]] + [c["label"] for c in cols] + ["건수"]
    rows = [[r["key"]] + [r[c["key"]] for c in cols] + [r["count"]] for r in pv["rows"]]
    total = ["합계"] + [pv["totals"][c["key"]] for c in cols] + [pv["totals"]["count"]]
    _write_table(ws, 1, title, labels, [18] + [16] * len(cols) + [8], rows,
                 set(range(2, 2 + len(cols))), total)
    ws.freeze_panes = "A4"


@bp.get("/export.xlsx")
@require_role("finance")
def export_xlsx():
    """현재 탭·조건 그대로 xlsx."""
    from openpyxl import Workbook

    s = get_session()
    today = date.today()
    tab = request.args.get("tab") if request.args.get("tab") in TABS else "pivot"
    p = parse_params(request.args)
    axis_labels = {a["key"]: a["label"] for a in stats.pivot_axes()}
    wb = Workbook()
    ws = wb.active
    rng = f"{p['year_from'] or '처음'}~{p['year_to'] or '끝'}"
    cond = f"원장 {LEDGER_OPTS[p['ledger']]} · {BASIS_OPTS[p['basis']]} 기준 · {rng}"
    if tab == "budget":
        year, rows, summ = _budget(s, p, today)
        ws.title = f"{year}년 연차료 예측"
        labels = ["NO", "구분", "국가", "사업부", "대리인", "명칭", "납기", "회차", "예상금액(추정)", "근거"]
        data = [[r["no"], r["kind"], r["country"], r["business_unit"], r["agent_name"], r["title"],
                 r["due_date"], r["label"], r["est_amount"], r["basis_label"]] for r in rows]
        total = ["합계", "", "", "", "", f"{len(rows)}건 (미상 {summ['total']['unknown_count']}건)", "", "",
                 summ["total"]["est_amount"], ""]
        end = _write_table(ws, 1, f"{year}년 연차료 예측 (추정) — {today.isoformat()} 작성", labels,
                           [7, 9, 8, 10, 14, 44, 12, 10, 16, 12], data, {9}, total)
        ws.freeze_panes = "A4"
        ws2 = wb.create_sheet("합계")
        lab = ["항목", "건수", "예상금액(추정)", "미상 건수"]
        end = 1
        for key, name in (("by_country", "국가별"), ("by_business_unit", "사업부별"), ("by_month", "월별")):
            data = [[(f"{g['key']}월" if key == "by_month" else g["key"]), g["count"], g["est_amount"],
                     g["unknown_count"]] for g in summ[key]]
            end = _write_table(ws2, end, f"{year}년 {name} 합계", lab, [16, 8, 18, 10], data, {3},
                               ["합계", summ["total"]["count"], summ["total"]["est_amount"],
                                summ["total"]["unknown_count"]])
        qb = _quarters(s, year, rows, today)
        tr = forecast.yearly_trend(s, year, 5, today)
        ws4 = wb.create_sheet("연도별 추이")
        tlab = ["연도", "출원 투자(자산) 실적", "전년 대비", "증감률(%)", "등록 지급수수료 실적", "전년 대비", "증감률(%)",
                "연차료 실적", "기타 등록 지출", "예상 연차료(추정)"]
        tdata = [[t["year"], t["app"], t["app_diff"], t["app_pct"], t["reg"], t["reg_diff"], t["reg_pct"],
                  t["reg_annuity"], t["reg_other"], t["est"]] for t in tr["years"]]
        _write_table(ws4, 1, f"{tr['first']}~{tr['last']}년 추이 — 출원 투자(자산)와 등록 지급수수료(비용)는 합산하지 않음 (실적=작성일 기준)",
                     tlab, [8, 20, 14, 12, 20, 14, 12, 16, 16, 18], tdata, {2, 3, 5, 6, 8, 9, 10})
        ws3 = wb.create_sheet("분기별 예산")
        qlab = ["분기", "기간", "예상 연차료(추정)", "연차료 실적", "남은 예상", "진행률(%)", "기타 등록 지출", "등록 지출 합계", "출원 투자 실적(별도)"]
        qdata = [[q["label"], q["months"], q["est_amount"], q["act_annuity"], q["diff"], q["rate"],
                  q["act_other"], q["act_total"], q["app_actual"]] for q in qb["quarters"]]
        qt = qb["total"]
        _write_table(ws3, 1, f"{year}년 분기별 예산 — 등록 지급수수료(비용) 기준, 출원 투자는 포함하지 않음 (실적=작성일 기준)",
                     qlab, [10, 12, 18, 16, 16, 12, 16, 18, 20], qdata, {3, 4, 5, 7, 8, 9},
                     ["합계", "", qt["est_amount"], qt["act_annuity"], qt["diff"], qt["rate"], qt["act_other"], qt["act_total"], qt["app_actual"]])
        name = f"연차료예측_{year}_{today:%Y%m%d}.xlsx"
    elif tab == "agents":
        pv = _pivot(s, p, "agent")
        ws.title = "대리인별"
        _pivot_sheet(ws, pv, f"대리인별 비용 ({cond})")
        name = f"비용통계_대리인별_{today:%Y%m%d}.xlsx"
    else:
        pv = _pivot(s, p)
        ws.title = f"{axis_labels[p['axis']]}별"
        _pivot_sheet(ws, pv, f"{axis_labels[p['axis']]}별 비용 ({cond})")
        name = f"비용통계_{axis_labels[p['axis']]}별_{today:%Y%m%d}.xlsx"
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=name, mimetype=XLSX_MIME)
