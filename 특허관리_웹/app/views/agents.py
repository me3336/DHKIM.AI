"""대리인 화면 (WP4).

- /agents/            목록(검색) + 대리인별 특허 건수(상태별), finance+ 는 연도별 원장 합계
- /agents/<id>        상세
- /agents/new, /agents/<id>/edit, /agents/<id>/delete   (admin)
- 별칭(aliases JSON) 은 원장 agent_text 매칭에 쓴다 ('jm' → 'JM').  → ``match_agent()``

권한: viewer 는 사무소명·전화·FAX·홈페이지·주소·비고만 본다.
담당자 정보(이름·직급·부서)와 개인연락처(직통·휴대폰·이메일)는 finance+ 만 — 서버에서 제거한다.
"""
from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.roles import current_role, has_role, mask_fields, require_role
from app.db import get_session
from app.models import STATUSES, Agent, LedgerEntry, Patent, model_to_dict
from app.services import audit

bp = Blueprint("agents", __name__, url_prefix="/agents")

# viewer 에게 추가로 숨기는 담당자 키 (mask_fields 가 direct_phone/mobile/email 을 제거)
CONTACT_FIELDS: frozenset[str] = frozenset({"contact_name", "contact_title", "contact_dept"})
EDIT_FIELDS: tuple[str, ...] = (
    "name", "phone", "fax", "homepage", "contact_name", "contact_title", "contact_dept",
    "direct_phone", "mobile", "email", "address", "note",
)


# ───────────────────────── 헬퍼 ─────────────────────────
def _norm(s: str | None) -> str:
    return "".join((s or "").split()).lower()


def agent_keys(agent: Agent) -> set[str]:
    """이름 + 별칭의 정규화 키 집합 (공백 제거, 소문자)."""
    keys = {_norm(agent.name)}
    for a in agent.aliases or []:
        if isinstance(a, str) and a.strip():
            keys.add(_norm(a))
    keys.discard("")
    return keys


def agent_index(session: Session) -> dict[str, Agent]:
    """정규화 키 → Agent."""
    idx: dict[str, Agent] = {}
    for a in session.scalars(select(Agent).order_by(Agent.id)):
        for k in agent_keys(a):
            idx.setdefault(k, a)
    return idx


def match_agent(session: Session, text: str | None) -> Agent | None:
    """원장/특허의 대리인 문자열을 대리인 레코드로 (이름·별칭, 대소문자·공백 무시)."""
    key = _norm(text)
    if not key:
        return None
    return agent_index(session).get(key)


def agent_dict(agent: Agent, role: str | None = None) -> dict[str, Any]:
    """역할별로 걸러진 대리인 dict (서버 강제)."""
    role = role or current_role()
    d = model_to_dict(agent)
    d["aliases"] = list(agent.aliases or [])
    if not has_role("finance", role):
        d = {k: v for k, v in d.items() if k not in CONTACT_FIELDS}
    return mask_fields(role, d)


def _patent_status_counts(session: Session) -> dict[int, dict[str, int]]:
    """agent.id → {상태: 건수}. agent_id 우선, 없으면 agent_name 을 이름·별칭으로 매칭."""
    idx = agent_index(session)
    out: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    rows = session.execute(
        select(Patent.agent_id, Patent.agent_name, Patent.status).where(Patent.deleted_at.is_(None))
    )
    for agent_id, agent_name, status in rows:
        aid = agent_id
        if aid is None:
            a = idx.get(_norm(agent_name))
            aid = a.id if a else None
        if aid is not None:
            out[aid][status or "미정"] += 1
    return {k: dict(v) for k, v in out.items()}


def _ledger_year_totals(session: Session) -> dict[int, dict[str, dict[str, int]]]:
    """agent.id → {"APP": {연도: 합계}, "REG": {연도: 합계}}. agent_id 우선, 없으면 agent_text 매칭.

    출원(투자·자산)과 등록(지급수수료·비용)은 계정이 달라 원장별로 따로 집계한다 (합산 없음).
    """
    idx = agent_index(session)
    out: dict[int, dict[str, dict[str, int]]] = defaultdict(lambda: {"APP": defaultdict(int), "REG": defaultdict(int)})
    year = func.strftime("%Y", LedgerEntry.written_date)
    rows = session.execute(
        select(LedgerEntry.agent_id, LedgerEntry.agent_text, LedgerEntry.ledger, year, func.sum(LedgerEntry.total))
        .where(LedgerEntry.deleted_at.is_(None))
        .group_by(LedgerEntry.agent_id, LedgerEntry.agent_text, LedgerEntry.ledger, year)
    )
    for agent_id, agent_text, ledger, y, total in rows:
        aid = agent_id
        if aid is None:
            a = idx.get(_norm(agent_text))
            aid = a.id if a else None
        if aid is not None and ledger in ("APP", "REG"):
            out[aid][ledger][y or "연도없음"] += int(total or 0)
    return {k: {led: dict(sorted(v[led].items(), reverse=True)) for led in ("APP", "REG")}
            for k, v in out.items()}


def _parse_aliases(raw: str | None) -> list[str]:
    seen: list[str] = []
    for tok in (raw or "").replace("\n", ",").replace(";", ",").split(","):
        t = tok.strip()
        if t and t not in seen:
            seen.append(t)
    return seen


def _form_values() -> dict[str, Any]:
    vals: dict[str, Any] = {}
    for f in EDIT_FIELDS:
        v = (request.form.get(f) or "").strip()
        vals[f] = v or None
    vals["aliases"] = _parse_aliases(request.form.get("aliases"))
    return vals


# ───────────────────────── 화면 ─────────────────────────
@bp.get("/")
@require_role("viewer")
def index():
    """대리인 목록 (카드). ?q= 검색(이름·별칭·전화·주소·비고)."""
    s = get_session()
    role = current_role()
    q = (request.args.get("q") or "").strip()
    agents = list(s.scalars(select(Agent).order_by(Agent.name)))
    if q:
        nq = _norm(q)
        def hit(a: Agent) -> bool:
            hay = [a.name, a.phone, a.fax, a.homepage, a.address, a.note, *(a.aliases or [])]
            if has_role("finance", role):
                hay += [a.contact_name, a.email, a.mobile, a.direct_phone]
            return any(nq in _norm(h) for h in hay if h)
        agents = [a for a in agents if hit(a)]
    counts = _patent_status_counts(s)
    totals = _ledger_year_totals(s) if has_role("finance", role) else {}
    items = []
    for a in agents:
        c = counts.get(a.id, {})
        items.append({
            "agent": agent_dict(a, role),
            "status_counts": c,
            "patent_total": sum(c.values()),
            "year_totals": totals.get(a.id, {"APP": {}, "REG": {}}),
        })
    if request.accept_mimetypes.best == "application/json" or request.args.get("format") == "json":
        return jsonify(items=items)
    return render_template("agents/index.html", title="대리인", items=items, q=q, statuses=STATUSES)


@bp.get("/<int:agent_id>")
@require_role("viewer")
def detail(agent_id: int):
    """대리인 상세: 연락처, 상태별 건수, 담당 특허 목록, (finance+) 연도별 원장 합계(출원 투자 / 등록 지급수수료 별도)."""
    s = get_session()
    role = current_role()
    a = s.get(Agent, agent_id)
    if a is None:
        abort(404)
    keys = agent_keys(a)
    patents = [
        p for p in s.scalars(
            select(Patent).where(Patent.deleted_at.is_(None)).order_by(Patent.kind, Patent.no, Patent.dup_seq)
        )
        if p.agent_id == a.id or (p.agent_id is None and _norm(p.agent_name) in keys)
    ]
    counts = _patent_status_counts(s).get(a.id, {})
    year_totals = (_ledger_year_totals(s).get(a.id, {"APP": {}, "REG": {}})
                   if has_role("finance", role) else {})
    data = agent_dict(a, role)
    if request.args.get("format") == "json":
        return jsonify(agent=data, status_counts=counts, year_totals=year_totals,
                       patents=[{"id": p.id, "kind": p.kind, "no": p.no, "title": p.title, "status": p.status}
                                for p in patents])
    return render_template("agents/detail.html", title=a.name, agent=data, status_counts=counts,
                           year_totals=year_totals, patents=patents, statuses=STATUSES)


@bp.route("/new", methods=["GET", "POST"])
@require_role("admin")
def create():
    s = get_session()
    if request.method == "POST":
        vals = _form_values()
        err = _validate(s, vals, None)
        if err:
            flash(err, "error")
            return render_template("agents/form.html", title="대리인 추가", agent=vals, is_new=True), 400
        a = Agent(**vals)
        s.add(a)
        s.flush()
        audit.diff_and_log(s, "agent", None, model_to_dict(a))
        s.commit()
        flash(f"'{a.name}' 대리인을 추가했습니다.", "success")
        return redirect(url_for("agents.detail", agent_id=a.id))
    return render_template("agents/form.html", title="대리인 추가", agent={"aliases": []}, is_new=True)


@bp.route("/<int:agent_id>/edit", methods=["GET", "POST"])
@require_role("admin")
def edit(agent_id: int):
    s = get_session()
    a = s.get(Agent, agent_id)
    if a is None:
        abort(404)
    if request.method == "POST":
        vals = _form_values()
        err = _validate(s, vals, a.id)
        if err:
            flash(err, "error")
            vals["id"] = a.id
            return render_template("agents/form.html", title="대리인 수정", agent=vals, is_new=False), 400
        before = model_to_dict(a)
        for k, v in vals.items():
            setattr(a, k, v)
        s.flush()
        audit.diff_and_log(s, "agent", before, model_to_dict(a))
        s.commit()
        flash("저장했습니다.", "success")
        return redirect(url_for("agents.detail", agent_id=a.id))
    d = model_to_dict(a)
    d["aliases"] = list(a.aliases or [])
    return render_template("agents/form.html", title="대리인 수정", agent=d, is_new=False)


@bp.post("/<int:agent_id>/delete")
@require_role("admin")
def delete(agent_id: int):
    """대리인 삭제. 연결된 특허·원장의 agent_id 는 NULL 이 된다(문자열은 유지)."""
    s = get_session()
    a = s.get(Agent, agent_id)
    if a is None:
        abort(404)
    before = model_to_dict(a)
    name = a.name
    s.query(Patent).filter(Patent.agent_id == a.id).update({Patent.agent_id: None}, synchronize_session=False)
    s.query(LedgerEntry).filter(LedgerEntry.agent_id == a.id).update({LedgerEntry.agent_id: None},
                                                                      synchronize_session=False)
    s.delete(a)
    audit.diff_and_log(s, "agent", before, None)
    s.commit()
    flash(f"'{name}' 대리인을 삭제했습니다.", "success")
    return redirect(url_for("agents.index"))


def _validate(s: Session, vals: dict[str, Any], self_id: int | None) -> str | None:
    if not vals.get("name"):
        return "사무소명을 입력하세요."
    dup = s.scalar(select(Agent).where(Agent.name == vals["name"], Agent.id != (self_id or -1)))
    if dup:
        return f"같은 이름의 대리인이 이미 있습니다: {vals['name']}"
    # 별칭이 다른 대리인의 이름·별칭과 겹치면 매칭이 모호해진다
    mine = {_norm(vals["name"]), *(_norm(x) for x in vals.get("aliases") or [])}
    for other in s.scalars(select(Agent).where(Agent.id != (self_id or -1))):
        clash = mine & agent_keys(other)
        if clash:
            return f"이름/별칭 '{sorted(clash)[0]}' 이(가) '{other.name}' 와 겹칩니다."
    return None


@bp.app_template_filter("aliases_text")
def _aliases_text(v: Any) -> str:
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return v
    return ", ".join(v or [])
