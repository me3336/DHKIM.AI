"""기한 관리 화면 (WP8) — 연차료·유지료 다음 납기, 처리상태(ack), 납부 확인 필요, 월별 그리드, xlsx.

- GET  /deadlines/              : 목록(탭 list) / 납부 확인 필요(탭 unpaid)
- POST /deadlines/ack           : 처리상태 기록(납부완료/포기예정/검토중) 또는 해제 → deadline_ack + audit
- GET  /deadlines/export.xlsx   : 현재 보기(필터·탭 그대로) 내보내기
"""
from __future__ import annotations

import io
from datetime import date
from typing import Any

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, send_file, url_for
from sqlalchemy import select

from app.excel.common import safe_cell
from app.auth.roles import current_actor, require_role
from app.db import get_session
from app.models import KINDS, DeadlineAck, Patent
from app.services import audit
from app.services import deadlines as dl
from app.services import payments

bp = Blueprint("deadlines", __name__, url_prefix="/deadlines")

ACK_STATES: tuple[str, ...] = ("납부완료", "포기예정", "검토중")
ACK_CLEAR = "해제"
ACK_TONES = {"납부완료": "good", "포기예정": "danger", "검토중": "warn"}
TABS = {"list": "기한 목록", "unpaid": "납부 확인 필요"}
# 엑셀 수식 주입 방지 — 공통 헬퍼(app.excel.common.safe_cell). xl_safe 는 하위호환 별칭.
xl_safe = safe_cell


# ───────────────────────── 데이터 ─────────────────────────
def _ack_map(session) -> dict[tuple[int, date], DeadlineAck]:
    """{(patent_id, due_date): 가장 최근 ack}."""
    out: dict[tuple[int, date], DeadlineAck] = {}
    for a in session.scalars(select(DeadlineAck).order_by(DeadlineAck.ts, DeadlineAck.id)):
        out[(a.patent_id, a.due_date)] = a
    return out


def deadline_rows(session, today: date | None = None) -> list[dict]:
    """compute_all(등록 건) + 특허 정보 + 현재 회차의 처리상태. 정렬은 compute_all 과 같다."""
    today = today or date.today()
    infos = dl.compute_all(session, today)
    pmap = {p.id: p for p in session.scalars(select(Patent).where(Patent.id.in_([i.patent_id for i in infos])))} \
        if infos else {}
    acks = _ack_map(session)
    rows = []
    for i in infos:
        p = pmap.get(i.patent_id)
        if p is None:
            continue
        ack = acks.get((p.id, i.next_due)) if i.next_due else None
        rows.append({
            "patent_id": p.id, "kind": p.kind, "no": p.no, "dup_seq": p.dup_seq or 0,
            "no_label": f"{p.no}-{p.dup_seq}" if p.dup_seq else str(p.no),
            "country": p.country, "reg_no": p.reg_no, "reg_date": p.reg_date, "filed_date": p.filed_date,
            "title": p.title, "business_unit": p.business_unit, "agent_name": p.agent_name,
            "year_no": i.year_no, "next_due": i.next_due, "dday": i.dday, "band": i.band,
            "expiry_date": i.expiry_date, "note": i.note,
            "ack_state": ack.state if ack else None, "ack_note": ack.note if ack else None,
            "ack_actor": ack.actor if ack else None,
        })
    return rows


def parse_filters(args) -> dict[str, str]:
    f = {k: (args.get(k) or "").strip() for k in ("band", "country", "kind", "month", "q", "ack")}
    if f["band"] and f["band"] not in dl.BANDS:
        f["band"] = ""
    return f


def apply_filters(rows: list[dict], f: dict[str, str]) -> list[dict]:
    out = []
    terms = [t for t in f.get("q", "").lower().split() if t]
    for r in rows:
        if f.get("band") and r["band"] != f["band"]:
            continue
        if f.get("country") and (r["country"] or "") != f["country"]:
            continue
        if f.get("kind") and r["kind"] != f["kind"]:
            continue
        if f.get("month"):
            if not r["next_due"] or r["next_due"].strftime("%Y-%m") != f["month"]:
                continue
        if f.get("ack"):
            want = None if f["ack"] == "none" else f["ack"]
            if r["ack_state"] != want:
                continue
        if terms:
            hay = " ".join(str(r.get(k) or "") for k in
                           ("no_label", "kind", "country", "reg_no", "title", "note", "business_unit",
                            "agent_name", "ack_state")).lower()
            if not all(t in hay for t in terms):
                continue
        out.append(r)
    return out


def month_grid(rows: list[dict], years: tuple[int, ...]) -> list[dict]:
    """[{year, counts[12], total}] — 다음 납기 기준 월별 건수 (원본 기한관리 7~8행)."""
    out = []
    for y in years:
        counts = [0] * 12
        for r in rows:
            d = r["next_due"]
            if d is not None and d.year == y:
                counts[d.month - 1] += 1
        out.append({"year": y, "counts": counts, "total": sum(counts)})
    return out


def _suspect_rows(session, today: date) -> list[dict]:
    rows = payments.unpaid_suspects(session, today)
    for r in rows:
        p = r["patent"]
        r["no_label"] = f"{p.no}-{p.dup_seq}" if p.dup_seq else str(p.no)
    return rows


# ───────────────────────── 화면 ─────────────────────────
@bp.get("/")
@require_role("finance")
def index():
    """기한 관리."""
    s = get_session()
    today = date.today()
    tab = request.args.get("tab") if request.args.get("tab") in TABS else "list"
    f = parse_filters(request.args)
    all_rows = deadline_rows(s, today)
    suspects = _suspect_rows(s, today)
    counts = {b: 0 for b in dl.BANDS}
    for r in all_rows:
        counts[r["band"]] += 1
    rows = apply_filters(all_rows, f)
    s_rows = apply_filters_suspects(suspects, f) if tab == "unpaid" else suspects
    kinds = [k for k in KINDS if any(r["kind"] == k for r in all_rows)]
    countries = [c for c in _country_order(s) if any(r["country"] == c for r in all_rows)]
    countries += sorted({r["country"] for r in all_rows if r["country"] and r["country"] not in countries})
    return render_template(
        "deadlines/index.html", title="기한 관리",
        tab=tab, tabs=TABS, f=f, rows=rows, total=len(all_rows), counts=counts,
        band_labels=dl.BAND_LABELS, suspects=s_rows, suspect_total=len(suspects),
        grid=month_grid(all_rows, (today.year, today.year + 1)), cur_month=today.strftime("%Y-%m"),
        kinds=kinds, country_opts=countries, ack_states=ACK_STATES, ack_tones=ACK_TONES,
        export_url=url_for("deadlines.export_xlsx", tab=tab, **{k: v for k, v in f.items() if v}),
    )


def _country_order(s) -> list[str]:
    from app.models import Country
    return [c.code for c in s.query(Country).order_by(Country.sort)]


def apply_filters_suspects(rows: list[dict], f: dict[str, str]) -> list[dict]:
    """납부 확인 필요 탭: 국가·구분·검색어만 적용."""
    terms = [t for t in f.get("q", "").lower().split() if t]
    out = []
    for r in rows:
        if f.get("country") and (r["country"] or "") != f["country"]:
            continue
        if f.get("kind") and r["kind"] != f["kind"]:
            continue
        if terms:
            hay = " ".join(str(r.get(k) or "") for k in ("no_label", "kind", "country", "reg_no", "title")).lower()
            if not all(t in hay for t in terms):
                continue
        out.append(r)
    return out


# ───────────────────────── 처리상태 기록 ─────────────────────────
def _wants_json() -> bool:
    return request.is_json or request.headers.get("X-Requested-With") == "fetch" \
        or request.accept_mimetypes.best == "application/json"


def _safe_next(raw: str | None) -> str:
    if raw and raw.startswith("/deadlines") and "//" not in raw:
        return raw
    return url_for("deadlines.index")


@bp.post("/ack")
@require_role("finance")
def ack():
    """처리상태 기록. 입력: patent_id, due_date(YYYY-MM-DD), state(납부완료|포기예정|검토중|해제), note."""
    data = request.get_json(silent=True) if request.is_json else request.form
    data = data or {}
    s = get_session()

    def fail(msg: str, code: int = 400):
        if _wants_json():
            return jsonify(ok=False, message=msg), code
        flash(msg, "error")
        return redirect(_safe_next(data.get("next")))

    try:
        pid = int(data.get("patent_id") or 0)
        due = date.fromisoformat(str(data.get("due_date") or "").strip())
    except (TypeError, ValueError):
        return fail("특허와 납기일을 확인하세요.")
    state = (data.get("state") or "").strip()
    if state not in ACK_STATES + (ACK_CLEAR,):
        return fail("처리상태를 확인하세요.")
    p = s.get(Patent, pid)
    if p is None or p.deleted_at is not None:
        abort(404)
    note = (str(data.get("note") or "")).strip()[:200] or None
    existing = list(s.scalars(select(DeadlineAck).where(DeadlineAck.patent_id == pid, DeadlineAck.due_date == due)
                              .order_by(DeadlineAck.ts, DeadlineAck.id)))
    old_state = existing[-1].state if existing else None

    if state == ACK_CLEAR:
        if not existing:
            return fail("해제할 처리상태가 없습니다.")
        for a in existing:
            s.delete(a)
        audit.log(s, "patent", pid, "deadline_ack_cancel", due.isoformat(), old_state, None)
        msg = f"{p.label} {due.isoformat()} 납기의 처리상태를 해제했습니다."
        new_state = None
    else:
        if existing:
            keep = existing[-1]
            for a in existing[:-1]:
                s.delete(a)
            keep.state, keep.note, keep.actor = state, note, current_actor()
        else:
            s.add(DeadlineAck(patent_id=pid, due_date=due, state=state, note=note, actor=current_actor()))
        audit.log(s, "patent", pid, "deadline_ack", due.isoformat(), old_state,
                  state + (f" ({note})" if note else ""))
        msg = f"{p.label} {due.isoformat()} 납기를 '{state}'(으)로 기록했습니다."
        new_state = state
    s.commit()
    if _wants_json():
        return jsonify(ok=True, message=msg, state=new_state, patent_id=pid, due_date=due.isoformat(),
                       moved=(state == "납부완료"))
    flash(msg, "success")
    return redirect(_safe_next(data.get("next")))


# ───────────────────────── 내보내기 ─────────────────────────
LIST_COLUMNS: tuple[tuple[str, str, int], ...] = (
    ("no_label", "NO", 7), ("kind", "구분", 9), ("country", "국가", 8), ("reg_no", "등록번호", 16),
    ("reg_date", "등록일", 12), ("title", "명칭", 48), ("year_no", "연차", 7), ("next_due", "다음 납기", 12),
    ("dday", "D-day", 8), ("expiry_date", "존속만료", 12), ("note", "비고", 26), ("ack_state", "처리상태", 10),
)
UNPAID_COLUMNS: tuple[tuple[str, str, int], ...] = (
    ("no_label", "NO", 7), ("kind", "구분", 9), ("country", "국가", 8), ("reg_no", "등록번호", 16),
    ("reg_date", "등록일", 12), ("title", "명칭", 48), ("label", "회차", 10), ("due_date", "지난 납기", 12),
    ("days_since", "경과일", 8), ("ack_state", "처리상태", 10),
)


def build_xlsx(sheet_title: str, columns, rows: list[dict], heading: str) -> io.BytesIO:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title
    ws.cell(row=1, column=1, value=xl_safe(heading)).font = Font(bold=True, size=12)
    head_fill = PatternFill("solid", fgColor="DCE6F1")
    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    hr = 3
    for ci, (_k, label, width) in enumerate(columns, start=1):
        c = ws.cell(row=hr, column=ci, value=label)
        c.font = Font(bold=True)
        c.fill = head_fill
        c.alignment = Alignment(horizontal="center")
        c.border = border
        ws.column_dimensions[get_column_letter(ci)].width = width
    for ri, r in enumerate(rows, start=hr + 1):
        for ci, (k, _l, _w) in enumerate(columns, start=1):
            v = r.get(k)
            c = ws.cell(row=ri, column=ci, value=xl_safe(v))
            c.border = border
            if isinstance(v, date):
                c.number_format = "yyyy-mm-dd"
    ws.freeze_panes = ws.cell(row=hr + 1, column=1)
    if rows:
        ws.auto_filter.ref = f"A{hr}:{get_column_letter(len(columns))}{hr + len(rows)}"
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@bp.get("/export.xlsx")
@require_role("finance")
def export_xlsx():
    """현재 보기 내보내기 (tab=list|unpaid, 필터 동일)."""
    s = get_session()
    today = date.today()
    f = parse_filters(request.args)
    desc = " · ".join(f"{k}={v}" for k, v in f.items() if v) or "전체"
    if request.args.get("tab") == "unpaid":
        rows = apply_filters_suspects(_suspect_rows(s, today), f)
        buf = build_xlsx("납부확인필요", UNPAID_COLUMNS, rows,
                         f"납부 확인 필요 ({today.isoformat()} 기준, {desc}) — {len(rows)}건")
        name = f"납부확인필요_{today:%Y%m%d}.xlsx"
    else:
        rows = apply_filters(deadline_rows(s, today), f)
        buf = build_xlsx("기한관리", LIST_COLUMNS, rows,
                         f"기한 관리 ({today.isoformat()} 기준, {desc}) — {len(rows)}건")
        name = f"기한관리_{today:%Y%m%d}.xlsx"
    return send_file(buf, as_attachment=True, download_name=name, mimetype=XLSX_MIME)
