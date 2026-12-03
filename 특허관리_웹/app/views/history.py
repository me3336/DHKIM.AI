"""변경 이력 화면 (WP6) — /history  (admin)

audit_log 를 필터(대상·작업·작성자·역할·기간·검색어·배치)로 조회하고 서버측 페이지네이션,
가져오기 배치별 묶음, old→new 표시, CSV/xlsx 내보내기를 제공한다.
"""
from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta
from typing import Any

from flask import Blueprint, Response, render_template, request
from sqlalchemy import func, or_

from app.excel.common import safe_cell
from app.auth.roles import ROLE_LABELS, require_role
from app.db import get_session
from app.models import AuditLog, ImportBatch

bp = Blueprint("history", __name__, url_prefix="/history")

PER_PAGE = 50
EXPORT_LIMIT = 100_000

ENTITY_LABELS: dict[str, str] = {
    "patent": "특허", "ledger_entry": "비용 원장", "reward": "포상", "agent": "대리인", "person": "발명자",
    "patent_inventor": "발명자 연결", "attachment": "첨부", "deadline_ack": "기한 처리", "setting": "설정",
    "auth": "권한", "backup": "백업", "import_batch": "가져오기", "code_status": "상태 코드",
    "code_business_unit": "사업부 코드", "country": "국가", "annuity_rule": "연차료 규칙", "term_rule": "존속기간 규칙",
    "data_issue": "데이터 점검", "reconcile_book": "대사 장부", "saved_filter": "저장 필터",
}
ACTION_LABELS: dict[str, str] = {
    "create": "추가", "update": "수정", "delete": "삭제", "restore": "복원", "import": "가져오기",
    "unlock": "권한 전환", "login_fail": "암호 실패", "lockout": "잠금", "set_passcode": "암호 변경",
    "backup": "백업", "rollback": "되돌리기", "merge": "병합",
}


def _parse_date(v: str | None) -> date | None:
    if not v:
        return None
    try:
        return datetime.strptime(v.strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def filters_from_request() -> dict[str, Any]:
    a = request.args
    return {
        "entity": (a.get("entity") or "").strip(),
        "entity_id": (a.get("entity_id") or "").strip(),
        "action": (a.get("action") or "").strip(),
        "actor": (a.get("actor") or "").strip(),
        "role": (a.get("role") or "").strip(),
        "date_from": _parse_date(a.get("date_from")),
        "date_to": _parse_date(a.get("date_to")),
        "q": (a.get("q") or "").strip(),
        "batch": (a.get("batch") or "").strip(),
    }


def build_query(s, f: dict[str, Any]):
    q = s.query(AuditLog)
    if f.get("entity"):
        q = q.filter(AuditLog.entity == f["entity"])
    if f.get("entity_id"):
        q = q.filter(AuditLog.entity_id == f["entity_id"])
    if f.get("action"):
        q = q.filter(AuditLog.action == f["action"])
    if f.get("role"):
        q = q.filter(AuditLog.role == f["role"])
    if f.get("actor"):
        like = f"%{f['actor']}%"
        q = q.filter(or_(AuditLog.actor_name.like(like), AuditLog.client_ip.like(like), AuditLog.hostname.like(like)))
    if f.get("date_from"):
        q = q.filter(AuditLog.ts >= datetime.combine(f["date_from"], datetime.min.time()))
    if f.get("date_to"):
        q = q.filter(AuditLog.ts < datetime.combine(f["date_to"] + timedelta(days=1), datetime.min.time()))
    if f.get("batch"):
        q = q.filter(AuditLog.batch_id == f["batch"])
    if f.get("q"):
        like = f"%{f['q']}%"
        q = q.filter(or_(AuditLog.entity_id.like(like), AuditLog.field.like(like),
                         AuditLog.old.like(like), AuditLog.new.like(like)))
    return q.order_by(AuditLog.ts.desc(), AuditLog.id.desc())


def recent_batches(s, limit: int = 15) -> list[dict]:
    """batch_id 로 묶인 변경(가져오기 등) 요약 — 최신순."""
    rows = (s.query(AuditLog.batch_id, func.count(AuditLog.id), func.min(AuditLog.ts), func.max(AuditLog.ts),
                    func.max(AuditLog.actor_name))
            .filter(AuditLog.batch_id.isnot(None)).group_by(AuditLog.batch_id)
            .order_by(func.max(AuditLog.ts).desc()).limit(limit).all())
    ids = [int(r[0]) for r in rows if str(r[0]).isdigit()]
    batches = {b.id: b for b in s.query(ImportBatch).filter(ImportBatch.id.in_(ids))} if ids else {}
    out = []
    for bid, n, t0, t1, actor in rows:
        b = batches.get(int(bid)) if str(bid).isdigit() else None
        out.append({"batch_id": bid, "count": n, "first": t0, "last": t1, "actor": actor,
                    "filename": b.filename if b else None, "status": b.status if b else None})
    return out


@bp.get("/")
@require_role("admin")
def index():
    """변경 이력 첫 화면."""
    s = get_session()
    f = filters_from_request()
    page = max(1, request.args.get("page", 1, type=int))
    q = build_query(s, f)
    total = q.order_by(None).count()
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    page = min(page, pages)
    rows = q.offset((page - 1) * PER_PAGE).limit(PER_PAGE).all()
    entities = [r[0] for r in s.query(AuditLog.entity).distinct().order_by(AuditLog.entity)]
    actions = [r[0] for r in s.query(AuditLog.action).distinct().order_by(AuditLog.action)]
    batch_info = None
    if f["batch"] and f["batch"].isdigit():
        batch_info = s.get(ImportBatch, int(f["batch"]))
    args = {k: v for k, v in request.args.items() if k != "page" and v}
    return render_template(
        "history/index.html", title="변경 이력", rows=rows, total=total, page=page, pages=pages,
        f=f, entities=entities, actions=actions, batches=recent_batches(s), batch_info=batch_info,
        entity_labels=ENTITY_LABELS, action_labels=ACTION_LABELS, role_labels=ROLE_LABELS, export_args=args,
        no_batch_args={k: v for k, v in args.items() if k != "batch"},
    )


EXPORT_HEADER = ["id", "시각", "역할", "작성자", "IP", "호스트", "대상", "대상ID", "작업", "필드", "이전 값", "새 값", "배치"]


# 스프레드시트 수식 주입 방지 — 공통 헬퍼(app.excel.common.safe_cell). CSV·xlsx 모두 적용.
neutralize = safe_cell


def _export_rows(rows) -> list[list[Any]]:
    """내보내기 행 (모든 문자열 셀은 neutralize 처리)."""
    return [[neutralize(v) for v in row] for row in _raw_export_rows(rows)]


def _raw_export_rows(rows) -> list[list[Any]]:
    return [[r.id, r.ts.strftime("%Y-%m-%d %H:%M:%S") if r.ts else "", ROLE_LABELS.get(r.role or "", r.role),
             r.actor_name, r.client_ip, r.hostname, ENTITY_LABELS.get(r.entity, r.entity), r.entity_id,
             ACTION_LABELS.get(r.action, r.action), r.field, r.old, r.new, r.batch_id] for r in rows]


@bp.get("/export")
@require_role("admin")
def export():
    """현재 필터의 이력을 CSV(기본) 또는 xlsx 로 내려받는다."""
    s = get_session()
    f = filters_from_request()
    rows = build_query(s, f).limit(EXPORT_LIMIT).all()
    data = _export_rows(rows)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    fmt = request.args.get("format", "csv")
    if fmt == "xlsx":
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill

        wb = Workbook()
        ws = wb.active
        ws.title = "변경이력"
        ws.append(EXPORT_HEADER)
        for c in ws[1]:
            c.font = Font(bold=True)
            c.fill = PatternFill("solid", fgColor="DDE7F5")
        for row in data:
            ws.append(["" if v is None else v for v in row])
            for c in ws[ws.max_row]:
                if isinstance(c.value, str):
                    c.data_type = "s"   # 이중 안전장치: 문자열은 항상 텍스트 셀
        widths = [8, 19, 8, 12, 14, 16, 12, 10, 10, 16, 40, 40, 10]
        for i, w in enumerate(widths):
            ws.column_dimensions[chr(65 + i)].width = w
        ws.freeze_panes = "A2"
        buf = io.BytesIO()
        wb.save(buf)
        return Response(buf.getvalue(),
                        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": _disposition(f"변경이력_{stamp}.xlsx")})
    sio = io.StringIO()
    w = csv.writer(sio)
    w.writerow(EXPORT_HEADER)
    w.writerows(["" if v is None else v for v in row] for row in data)
    body = "﻿" + sio.getvalue()   # 엑셀에서 한글이 깨지지 않도록 BOM
    return Response(body.encode("utf-8"), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": _disposition(f"변경이력_{stamp}.csv")})


def _disposition(filename: str) -> str:
    from urllib.parse import quote
    ascii_name = filename.encode("ascii", "ignore").decode() or "history"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"
