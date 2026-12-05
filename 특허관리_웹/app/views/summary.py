"""현황 집계표 (WP8) — 원본 '특허리스트' 1~12행 건수표 + 상태별·구분별 건수. 조회 권한.

각 숫자는 특허 목록(/patents/?country=&kind=&status=)으로 연결된다. A4 가로 인쇄용.
"""
from __future__ import annotations

from datetime import date

from flask import Blueprint, render_template

from app.auth.roles import require_role
from app.db import get_session
from app.services import stats

bp = Blueprint("summary", __name__, url_prefix="/summary")


@bp.get("/")
@require_role("viewer")
def index():
    """현황 집계표."""
    s = get_session()
    today = date.today()
    table = stats.count_table(s)
    sc = stats.status_counts(s)
    return render_template(
        "summary/index.html",
        title=f"◈ 산업재산권 현황 - {today:%Y.%m.%d}",
        table=table, sc=sc, asof=today,
    )
