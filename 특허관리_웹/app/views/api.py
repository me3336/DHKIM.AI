"""JSON API — 알림 종(WP0) + 특허·저장필터(WP3).

규칙: 모든 응답 dict 는 ``mask_fields(current_role(), data)`` 를 거친 뒤 반환한다.
      (특허 응답은 patents_lib.strip_for_role — mask_fields + 기한·원본값 제거)
"""
from __future__ import annotations

import json

from flask import Blueprint, abort, jsonify, render_template, request

from app.auth.roles import ROLE_ADMIN, ROLE_FINANCE, current_actor, current_role, has_role, mask_fields
from app.db import get_session
from app.models import Patent, SavedFilter, model_to_dict
from app.views import patents_lib as lib

bp = Blueprint("api", __name__, url_prefix="/api")

# alerts.alert_counts 가 돌려줘야 하는 키 (미구현 시 0)
ALERT_KEYS = ("overdue", "d30", "d90", "issues", "backup_failed", "total")


@bp.get("/")
def index():
    """API 상태."""
    return jsonify(ok=True, role=current_role())


@bp.get("/alerts")
def alerts():
    """알림 종 카운트. HTMX 요청이면 HTML 조각, 아니면 JSON.

    상단바가 5분마다 폴링한다 (이 요청은 유휴시간을 연장하지 않는다).
    """
    role = current_role()
    try:
        from app.services.alerts import alert_counts
        counts = dict(alert_counts(get_session(), role))
    except NotImplementedError:
        counts = {}
    for k in ALERT_KEYS:
        counts.setdefault(k, 0)
    if not counts.get("total"):
        counts["total"] = sum(int(counts.get(k) or 0) for k in ("overdue", "d30", "issues", "backup_failed"))
    # 주의: 건수만 담기므로 mask_fields 를 적용하지 않는다('total' 키가 비용 키와 이름이 같음).
    #       역할별 제한은 alert_counts(session, role) 이 책임진다.
    if request.headers.get("HX-Request"):
        return render_template("components/alerts_bell.html", counts=counts)
    return jsonify(counts)


# ───────────────────────── 특허 ─────────────────────────
@bp.get("/patents")
def patents():
    """목록 전체 (삭제 제외). ?deleted=1 은 관리자 전용(삭제된 항목만)."""
    role = current_role()
    only_deleted = request.args.get("deleted") in ("1", "true")
    if only_deleted and not has_role(ROLE_ADMIN, role):
        abort(403, description=ROLE_ADMIN)
    s = get_session()
    rows = lib.list_rows(s, role, only_deleted=only_deleted)
    return jsonify(lib.strip_for_role(role, {
        "role": role,
        "count": len(rows),
        "columns": [{"field": f, "title": t, "filter": k} for f, t, k in lib.columns_for(role)],
        "rows": rows,
    }))


@bp.get("/patents/search")
def patents_search():
    """자동완성: ?q=&limit=&kind= → [{id, kind, no, title, label, status}]."""
    q = request.args.get("q", "")
    try:
        limit = max(1, min(int(request.args.get("limit", 20)), 100))
    except ValueError:
        limit = 20
    items = lib.search_patents(get_session(), q, limit=limit, kind=request.args.get("kind") or None)
    return jsonify(mask_fields(current_role(), {"q": q, "items": items}))


def patent_detail_dict(s, p: Patent, role: str) -> dict:
    """상세 JSON (mask 전)."""
    d = model_to_dict(p, iso=True)
    d["label"] = p.label
    d["inventors"] = [
        {"person_id": pi.person_id, "name": pi.person.name if pi.person else None, "role": pi.role,
         "share_pct": pi.share_pct, "ord": pi.ord}
        for pi in p.inventors
    ]
    d["rewards"] = [
        {"id": r.id, "type": r.type, "status": r.status, "amount": r.amount,
         "paid_date": r.paid_date.isoformat() if r.paid_date else None, "paid_raw": r.paid_raw,
         "person_id": r.person_id, "note": r.note}
        for r in p.rewards
    ]
    d["family_parent"] = (
        {"id": p.family_parent.id, "label": p.family_parent.label, "title": p.family_parent.title}
        if p.family_parent is not None else None
    )
    d["family_children"] = [
        {"id": c.id, "label": c.label, "title": c.title}
        for c in s.query(Patent).filter(Patent.family_parent_id == p.id, Patent.deleted_at.is_(None))
        .order_by(Patent.no)
    ]
    if has_role(ROLE_FINANCE, role):
        bd = lib.cost_breakdown(s, p)
        c = lib.costs_for(s, p, bd)
        d["app_cost"] = c["app"] if c else None
        d["reg_cost"] = c["reg"] if c else None
        d["reg_overridden"] = c["reg_overridden"] if c else None
        info = lib.deadline_for(s, p)
        d["deadline"] = None if info is None else {
            "expiry_date": info.expiry_date.isoformat() if info.expiry_date else None,
            "next_due": info.next_due.isoformat() if info.next_due else None,
            "year_no": info.year_no, "dday": info.dday, "note": info.note, "band": info.band,
        }
    return d


@bp.get("/patents/<int:pid>")
def patent(pid: int):
    role = current_role()
    s = get_session()
    p = s.get(Patent, pid)
    if p is None or (p.deleted_at is not None and not has_role(ROLE_ADMIN, role)):
        abort(404)
    return jsonify(lib.strip_for_role(role, patent_detail_dict(s, p, role)))


# ───────────────────────── 저장 필터 ─────────────────────────
def _filter_dict(f: SavedFilter) -> dict:
    try:
        q = json.loads(f.query_json or "{}")
    except ValueError:
        q = {}
    return {"id": f.id, "name": f.name, "owner_name": f.owner_name, "shared": bool(f.is_shared),
            "qs": q.get("qs", "") if isinstance(q, dict) else "", "mine": _is_owner(f)}


def _is_owner(f: SavedFilter) -> bool:
    actor = current_actor()
    return (f.owner_name or None) == (actor or None)


def _can_modify(f: SavedFilter) -> bool:
    return has_role(ROLE_ADMIN) or _is_owner(f)


def _clean_qs(qs: str) -> str:
    qs = (qs or "").strip().lstrip("?")
    return qs[:2000]


@bp.get("/saved-filters")
def saved_filters():
    """공유 필터 + 내 필터 (관리자는 전체)."""
    s = get_session()
    actor = current_actor()
    q = s.query(SavedFilter)
    rows = [f for f in q.order_by(SavedFilter.name).all()
            if has_role(ROLE_ADMIN) or f.is_shared or (f.owner_name or None) == (actor or None)]
    return jsonify(mask_fields(current_role(), {"items": [_filter_dict(f) for f in rows]}))


@bp.post("/saved-filters")
def saved_filter_create():
    data = request.get_json(silent=True) or request.form.to_dict()
    name = (data.get("name") or "").strip()[:60]
    if not name:
        return jsonify(error="invalid", message="필터 이름을 입력하세요."), 400
    s = get_session()
    f = SavedFilter(name=name, owner_name=current_actor(), is_shared=bool(data.get("shared")),
                    query_json=json.dumps({"qs": _clean_qs(data.get("qs", ""))}, ensure_ascii=False))
    s.add(f)
    s.commit()
    return jsonify(mask_fields(current_role(), _filter_dict(f))), 201


def _get_filter(fid: int) -> SavedFilter:
    f = get_session().get(SavedFilter, fid)
    if f is None:
        abort(404)
    actor = current_actor()
    if not (has_role(ROLE_ADMIN) or f.is_shared or (f.owner_name or None) == (actor or None)):
        abort(404)
    return f


@bp.get("/saved-filters/<int:fid>")
def saved_filter_get(fid: int):
    return jsonify(mask_fields(current_role(), _filter_dict(_get_filter(fid))))


@bp.route("/saved-filters/<int:fid>", methods=["PUT", "PATCH"])
def saved_filter_update(fid: int):
    f = _get_filter(fid)
    if not _can_modify(f):
        return jsonify(error="forbidden", message="만든 사람 또는 관리자만 수정할 수 있습니다."), 403
    data = request.get_json(silent=True) or {}
    if "name" in data:
        name = (data.get("name") or "").strip()[:60]
        if not name:
            return jsonify(error="invalid", message="필터 이름을 입력하세요."), 400
        f.name = name
    if "shared" in data:
        f.is_shared = bool(data["shared"])
    if "qs" in data:
        f.query_json = json.dumps({"qs": _clean_qs(data["qs"])}, ensure_ascii=False)
    get_session().commit()
    return jsonify(mask_fields(current_role(), _filter_dict(f)))


@bp.delete("/saved-filters/<int:fid>")
def saved_filter_delete(fid: int):
    f = _get_filter(fid)
    if not _can_modify(f):
        return jsonify(error="forbidden", message="만든 사람 또는 관리자만 삭제할 수 있습니다."), 403
    s = get_session()
    s.delete(f)
    s.commit()
    return jsonify(ok=True, id=fid)
