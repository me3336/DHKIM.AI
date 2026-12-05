"""발명자·포상 화면 (WP5).

- /people/                  사람 목록 (viewer: 이름·건수 / finance+: 포상 합계) + 유사 이름 병합 후보(admin)
- /people/<id>              개인 페이지 '내 특허·포상 내역' (포상 금액은 finance+)
- /people/<id>/edit         (admin) 이름·부서·비고·활성 수정
- /people/<id>/link/<pid>   (admin) 특허별 역할(실·명목)·지분 수정
- /people/merge             (admin) 병합 미리보기(GET) / 실행(POST)
- /people/resync            (admin) 모든 특허 발명자 재동기화
- /people/rewards           (finance+) 포상 원장 + 추가/수정/삭제
- /people/api/persons       JSON (viewer 는 금액 키 제거)
"""
from __future__ import annotations

from datetime import date
from typing import Any

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for
from sqlalchemy import select
from werkzeug.routing import BuildError

from app.auth.roles import current_role, has_role, mask_fields, require_role
from app.db import get_session
from app.models import REWARD_STATUSES, REWARD_TYPES, Patent, PatentInventor, Person, Reward, model_to_dict
from app.services import audit
from app.services import inventors as svc

bp = Blueprint("people", __name__, url_prefix="/people")

SORT_KEYS = {
    "name": lambda r: (r["name"], r["id"]),
    "real": lambda r: (-r["real_count"], r["name"]),
    "nominal": lambda r: (-r["nominal_count"], r["name"]),
    "reg": lambda r: (-r["reg_count"], r["name"]),
    "total": lambda r: (-r["patent_count"], r["name"]),
    "reward": lambda r: (-(r.get("reward_amount") or 0), r["name"]),
}


def patent_href(patent_id: int) -> str:
    """특허 상세 링크 (특허 WP 의 엔드포인트가 없으면 목록 + 쿼리)."""
    for ep, kw in (("patents.detail", {"patent_id": patent_id}), ("patents.detail", {"id": patent_id})):
        try:
            return url_for(ep, **kw)
        except BuildError:
            continue
    return url_for("patents.index", id=patent_id)


@bp.app_template_global("people_patent_href")
def _people_patent_href(patent_id: int) -> str:
    return patent_href(patent_id)


def _int(v: Any, default: int | None = None) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _safe_next() -> str | None:
    """폼의 next — 같은 사이트 상대경로만 허용."""
    nxt = (request.form.get("next") or "").strip()
    return nxt if nxt.startswith("/") and not nxt.startswith("//") and "\\" not in nxt else None


def _wants_json() -> bool:
    return request.is_json or request.headers.get("X-Requested-With") == "fetch"


# ───────────────────────────── 사람 목록 ─────────────────────────────
@bp.get("/")
@require_role("viewer")
def index():
    s = get_session()
    q = (request.args.get("q") or "").strip()
    show = request.args.get("show", "active")   # active | all | inactive
    sort = request.args.get("sort", "total")
    role = current_role()
    rows = svc.person_summary(s, q=q or None)
    if show == "active":
        rows = [r for r in rows if r["active"]]
    elif show == "inactive":
        rows = [r for r in rows if not r["active"]]
    rows.sort(key=SORT_KEYS.get(sort if (sort != "reward" or has_role("finance")) else "total", SORT_KEYS["total"]))
    rows = mask_fields(role, rows)
    totals = {
        "persons": len(rows),
        "real": sum(r["real_count"] for r in rows),
        "nominal": sum(r["nominal_count"] for r in rows),
    }
    dups = svc.near_duplicates(s) if has_role("admin") else []
    return render_template("people/index.html", title="발명자·포상", rows=rows, q=q, show=show, sort=sort,
                           totals=totals, dups=dups)


@bp.get("/api/persons")
@require_role("viewer")
def api_persons():
    s = get_session()
    rows = svc.person_summary(s, q=(request.args.get("q") or "").strip() or None)
    return jsonify(mask_fields(current_role(), rows))


@bp.get("/api/persons/<int:person_id>")
@require_role("viewer")
def api_person(person_id: int):
    s = get_session()
    p = s.get(Person, person_id)
    if p is None:
        abort(404)
    pats = svc.person_patents(s, person_id)
    data: dict[str, Any] = {"person": model_to_dict(p), "patents": pats}
    for x in pats:
        x["filed_date"] = x["filed_date"].isoformat() if x["filed_date"] else None
        x["reg_date"] = x["reg_date"].isoformat() if x["reg_date"] else None
    if has_role("finance"):
        rws = svc.list_rewards(s, person_id=person_id, patent_ids=[x["patent_id"] for x in pats])
        for r in rws:
            r["paid_date"] = r["paid_date"].isoformat() if r["paid_date"] else None
        data["rewards"] = rws
    return jsonify(mask_fields(current_role(), data))


# ───────────────────────────── 개인 페이지 ─────────────────────────────
@bp.get("/<int:person_id>")
@require_role("viewer")
def detail(person_id: int):
    s = get_session()
    p = s.get(Person, person_id)
    if p is None:
        abort(404)
    role = current_role()
    patents = svc.person_patents(s, person_id)
    summary = next((r for r in svc.person_summary(s) if r["id"] == person_id), None)
    rewards = []
    if has_role("finance"):
        rewards = svc.list_rewards(s, person_id=person_id, patent_ids=[x["patent_id"] for x in patents])
        # 특허 단위 포상의 내 몫(배분액) 표시
        shares = {x["patent_id"]: x for x in patents}
        for r in rewards:
            r["my_amount"] = None  # 배분 불가(발명자 수 0 등)·금액 없음 → 빈칸
            if r["person_id"] is None and r["amount"]:
                link = shares.get(r["patent_id"])
                n = link["inventor_count"] if link else 0
                if link and link["share_pct"] is not None:
                    r["my_amount"] = int(round(r["amount"] * link["share_pct"] / 100.0))
                elif n:
                    r["my_amount"] = int(round(r["amount"] / n))
            elif r["amount"]:
                r["my_amount"] = r["amount"]
    others = []
    if has_role("admin"):
        others = [{"id": o.id, "name": o.name, "dept": o.dept} for o in
                  s.scalars(select(Person).where(Person.id != person_id).order_by(Person.name, Person.id))]
    return render_template(
        "people/detail.html", title=f"{p.name} — 특허·포상 내역", person=p,
        patents=patents, summary=mask_fields(role, summary) if summary else None,
        rewards=mask_fields(role, rewards), others=others,
    )


@bp.post("/<int:person_id>/edit")
@require_role("admin")
def edit(person_id: int):
    s = get_session()
    p = s.get(Person, person_id)
    if p is None:
        abort(404)
    data = request.get_json(silent=True) or request.form
    name = (data.get("name") or "").strip()
    if not name:
        return _fail("이름을 입력하세요.", url_for(".detail", person_id=person_id))
    before = model_to_dict(p)
    p.name = name[:60]
    p.dept = (data.get("dept") or "").strip() or None
    p.note = (data.get("note") or "").strip() or None
    active = data.get("active")
    p.active = active in (True, "1", "on", "true", 1)
    s.flush()
    changed = audit.diff_and_log(s, "person", before, model_to_dict(p))
    s.commit()
    msg = "저장했습니다." if changed else "바뀐 내용이 없습니다."
    if _wants_json():
        return jsonify(ok=True, changed=changed, person=model_to_dict(p))
    flash(msg, "success")
    return redirect(url_for(".detail", person_id=person_id))


@bp.post("/<int:person_id>/link/<int:patent_id>")
@require_role("admin")
def edit_link(person_id: int, patent_id: int):
    s = get_session()
    link = s.get(PatentInventor, (patent_id, person_id))
    if link is None:
        abort(404)
    data = request.get_json(silent=True) or request.form
    role_v = (data.get("role") or link.role).strip().upper()
    if role_v not in ("REAL", "NOMINAL"):
        return _fail("역할은 실발명(REAL)/명목(NOMINAL) 중 하나입니다.", url_for(".detail", person_id=person_id))
    share_raw = (str(data.get("share_pct")) if data.get("share_pct") is not None else "").strip().rstrip("%")
    try:
        share = float(share_raw) if share_raw else None
    except ValueError:
        return _fail("지분은 숫자(%)로 입력하세요.", url_for(".detail", person_id=person_id))
    if share is not None and not (0 <= share <= 100):
        return _fail("지분은 0~100 사이여야 합니다.", url_for(".detail", person_id=person_id))
    before = {"role": link.role, "share_pct": link.share_pct}
    link.role = role_v
    link.share_pct = share
    changed = audit.diff_and_log(s, "patent_inventor", before, {"role": link.role, "share_pct": link.share_pct},
                                 entity_id=f"{patent_id}/{person_id}")
    s.commit()
    if _wants_json():
        return jsonify(ok=True, changed=changed)
    flash("발명자 역할·지분을 저장했습니다." if changed else "바뀐 내용이 없습니다.", "success")
    return redirect(_safe_next() or url_for(".detail", person_id=person_id))


def _fail(msg: str, back: str, status: int = 400):
    if _wants_json():
        return jsonify(error="invalid", message=msg), status
    flash(msg, "error")
    return redirect(back)


# ───────────────────────────── 병합 ─────────────────────────────
def _ids_from(values: list[str]) -> list[int]:
    out: list[int] = []
    for v in values:
        for part in str(v).replace(" ", "").split(","):
            i = _int(part)
            if i and i not in out:
                out.append(i)
    return out


@bp.get("/merge")
@require_role("admin")
def merge_form():
    s = get_session()
    ids = _ids_from(request.args.getlist("ids"))
    keep = _int(request.args.get("keep")) or (ids[0] if ids else None)
    preview = None
    if keep and len(ids) >= 2:
        preview = svc.merge_preview(s, keep, [i for i in ids if i != keep])
    persons = [{"id": p.id, "name": p.name, "dept": p.dept, "active": p.active}
               for p in s.scalars(select(Person).order_by(Person.name, Person.id))]
    return render_template("people/merge.html", title="발명자 병합", ids=ids, keep=keep, preview=preview,
                           persons=persons)


@bp.post("/merge")
@require_role("admin")
def merge_do():
    s = get_session()
    data = request.get_json(silent=True) or request.form
    keep = _int(data.get("keep"))
    raw_ids = data.get("merge_ids") if request.is_json else request.form.getlist("merge_ids")
    if isinstance(raw_ids, (int, str)):
        raw_ids = [raw_ids]
    merge_ids = [i for i in _ids_from([str(x) for x in (raw_ids or [])]) if i != keep]
    if not keep or not merge_ids:
        return _fail("남길 사람과 병합할 사람을 선택하세요.", url_for(".merge_form"))
    try:
        result = svc.merge_persons(s, keep, merge_ids)
    except ValueError as e:
        s.rollback()
        return _fail(str(e), url_for(".merge_form"))
    s.commit()
    if _wants_json():
        return jsonify(ok=True, result=result)
    flash(f"{len(result['merged'])}명을 병합했습니다 (연결 이동 {result['links_moved']}, 합침 "
          f"{result['links_combined']}, 포상 {result['rewards_moved']}).", "success")
    return redirect(url_for(".detail", person_id=keep))


@bp.post("/resync")
@require_role("admin")
def resync():
    s = get_session()
    stats = svc.sync_all(s)
    s.commit()
    if _wants_json():
        return jsonify(ok=True, stats=stats)
    flash(f"발명자 재동기화: 특허 {stats.get('patents', 0)}건, 연결 추가 {stats.get('added', 0)}, "
          f"삭제 {stats.get('removed', 0)}, 신규 인물 {stats.get('created_persons', 0)}, "
          f"동명이인 확인 필요 {stats.get('ambiguous', 0)}", "success")
    return redirect(url_for(".index"))


# ───────────────────────────── 포상 원장 ─────────────────────────────
def _reward_filters() -> dict[str, Any]:
    a = request.args
    return {
        "unpaid": a.get("unpaid") in ("1", "on", "true"),
        "year": _int(a.get("year")),
        "type_": a.get("type") if a.get("type") in REWARD_TYPES else None,
        "status": a.get("status") if a.get("status") in REWARD_STATUSES else None,
        "q": (a.get("q") or "").strip() or None,
    }


@bp.get("/rewards")
@require_role("finance")
def rewards():
    s = get_session()
    f = _reward_filters()
    rows = svc.list_rewards(s, **f)
    cards = svc.reward_cards(s)
    patents = [{"id": p.id, "label": f"{p.kind} {p.no}{'-' + str(p.dup_seq) if p.dup_seq else ''} · "
                                     f"{(p.title or '')[:40]}"}
               for p in s.scalars(select(Patent).where(Patent.deleted_at.is_(None))
                                  .order_by(Patent.kind, Patent.no, Patent.dup_seq))]
    persons = [{"id": p.id, "name": p.name, "dept": p.dept}
               for p in s.scalars(select(Person).where(Person.active.is_(True)).order_by(Person.name))]
    total = sum(r["amount"] or 0 for r in rows)
    return render_template("people/rewards.html", title="포상 원장", rows=rows, f=f, cards=cards,
                           years=svc.reward_years(s), patents=patents, persons=persons, total=total,
                           REWARD_TYPES=REWARD_TYPES, REWARD_STATUSES=REWARD_STATUSES,
                           TYPE_LABELS=svc.REWARD_TYPE_LABELS, edit_id=_int(request.args.get("edit")),
                           new_patent=_int(request.args.get("patent_id")))


@bp.post("/rewards/new")
@require_role("finance")
def reward_new():
    s = get_session()
    data = request.get_json(silent=True) or request.form.to_dict()
    try:
        r = svc.save_reward(s, data)
    except ValueError as e:
        s.rollback()
        return _fail(str(e), url_for(".rewards"))
    s.commit()
    if _wants_json():
        return jsonify(ok=True, id=r.id)
    flash("포상을 추가했습니다.", "success")
    return redirect(_safe_next() or url_for(".rewards"))


@bp.post("/rewards/<int:reward_id>/edit")
@require_role("finance")
def reward_edit(reward_id: int):
    s = get_session()
    r = s.get(Reward, reward_id)
    if r is None:
        abort(404)
    data = request.get_json(silent=True) or request.form.to_dict()
    try:
        svc.save_reward(s, data, r)
    except ValueError as e:
        s.rollback()
        return _fail(str(e), url_for(".rewards", edit=reward_id))
    s.commit()
    if _wants_json():
        return jsonify(ok=True, id=r.id)
    flash("포상을 수정했습니다.", "success")
    return redirect(_safe_next() or url_for(".rewards"))


@bp.post("/rewards/<int:reward_id>/delete")
@require_role("finance")
def reward_delete(reward_id: int):
    s = get_session()
    r = s.get(Reward, reward_id)
    if r is None:
        abort(404)
    svc.delete_reward(s, r)
    s.commit()
    if _wants_json():
        return jsonify(ok=True)
    flash("포상을 삭제했습니다.", "success")
    return redirect(_safe_next() or url_for(".rewards"))


@bp.get("/rewards.json")
@require_role("finance")
def rewards_json():
    s = get_session()
    rows = svc.list_rewards(s, **_reward_filters())
    for r in rows:
        r["paid_date"] = r["paid_date"].isoformat() if isinstance(r["paid_date"], date) else r["paid_date"]
    return jsonify(rows=rows, cards=svc.reward_cards(s))
