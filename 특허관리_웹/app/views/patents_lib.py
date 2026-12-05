"""특허 목록·상세·API 공용 헬퍼 (WP3).

- 다른 WP 서비스(costs, deadlines, inventors)는 ``safe_call`` 로 감싸 호출한다.
  미구현(NotImplementedError)·오류 시 기본값으로 대체해 화면이 깨지지 않게 한다.
- 목록 행 직렬화(``patent_row``), 서버측 필터(``parse_filters`` / ``apply_filters``)는
  /api/patents, /patents/export.xlsx, /patents/print 가 같은 규칙을 쓰도록 한곳에 둔다.
  (JS 쪽 static/js/patents.js 의 matchRow 와 같은 의미를 유지할 것)
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Iterable, Mapping

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth.roles import ROLE_ADMIN, ROLE_FINANCE, has_role, mask_fields
from app.models import DeadlineAck, LedgerEntry, Patent

log = logging.getLogger(__name__)

# 화면 기본 정렬: 구분 순서 → NO → dup_seq
KIND_ORDER: tuple[str, ...] = ("특허", "실용신안", "상표", "디자인")
EMPTY_TOKEN = "-"   # 상태 칩 필터에서 '상태 없음'을 뜻하는 값

# ───────────────────────── 열 정의 ─────────────────────────
# (field, 제목, 필터종류 'select'|'text'|None, 최소역할)
COLUMNS: tuple[tuple[str, str, str | None, str], ...] = (
    ("no", "NO", "text", "viewer"),
    ("title", "명칭", "text", "viewer"),
    ("kind", "구분", "select", "viewer"),
    ("status", "상태", "select", "viewer"),
    ("mgmt_no", "관리번호", "text", "viewer"),
    ("filed_date", "출원일", "text", "viewer"),
    ("app_no", "출원번호", "text", "viewer"),
    ("reg_date", "등록일", "text", "viewer"),
    ("reg_no", "등록번호", "text", "viewer"),
    ("applicants", "출원인", "text", "viewer"),
    ("agent_name", "대리인", "select", "viewer"),
    ("country", "국가", "select", "viewer"),
    ("inventors", "발명자", "text", "viewer"),
    ("equipment", "장비", "text", "viewer"),
    ("business_unit", "사업부", "select", "viewer"),
    ("remark", "IPC/비고", "text", "viewer"),
    ("app_cost", "출원비용", None, "finance"),
    ("reg_cost", "등록비용", None, "finance"),
    ("next_due", "다음 납기", "text", "finance"),
    ("band", "D-day", "select", "finance"),
)
COLUMN_TITLES: dict[str, str] = {f: t for f, t, _, _ in COLUMNS}
FILTER_KIND: dict[str, str | None] = {f: k for f, _, k, _ in COLUMNS}
# 빠른 검색 대상 (부분 일치)
SEARCH_FIELDS: tuple[str, ...] = (
    "status", "applicants", "country", "equipment", "inventors", "agent_name",
    "app_no", "reg_no", "title", "mgmt_no",
)
# 다른 화면 링크용 짧은 쿼리 이름 (예: 대리인 화면 → /patents/?agent=가나특허&status=등록&kind=특허)
FIELD_ALIASES: dict[str, str] = {"agent": "agent_name", "country": "country", "bu": "business_unit",
                                 "business_unit": "business_unit"}
# 기한(finance+) 관련 키 — mask_fields 대상이 아니므로 역할로 직접 제외한다
DEADLINE_KEYS: tuple[str, ...] = ("next_due", "dday", "band", "deadline_note", "year_no", "expiry_date")
BAND_LABELS = {"overdue": "기한 경과", "d30": "30일 이내", "d90": "90일 이내", "later": "90일 이후", "none": "해당없음"}


def columns_for(role: str) -> list[tuple[str, str, str | None]]:
    """역할이 볼 수 있는 열 (field, 제목, 필터종류)."""
    return [(f, t, k) for f, t, k, r in COLUMNS if has_role(r, role)]


# ───────────────────────── 안전 호출 ─────────────────────────
def safe_call(fn: Callable | None, *args: Any, default: Any = None, session: Session | None = None, **kwargs: Any) -> Any:
    """다른 WP 서비스 호출. 미구현·오류면 default (오류는 로그만)."""
    if fn is None:
        return default
    try:
        return fn(*args, **kwargs)
    except NotImplementedError:
        return default
    except Exception:  # noqa: BLE001 — 목록 화면은 어떤 경우에도 떠야 한다
        log.exception("서비스 호출 실패: %s", getattr(fn, "__name__", fn))
        if session is not None:
            try:
                session.rollback()
            except Exception:  # pragma: no cover
                pass
        return default


def service(module: str, name: str) -> Callable | None:
    """app.services.<module>.<name> 을 찾는다 (없으면 None)."""
    import importlib
    try:
        mod = importlib.import_module(f"app.services.{module}")
    except Exception:  # pragma: no cover
        return None
    return getattr(mod, name, None)


def costs_map(session: Session) -> dict[tuple[str, int], Any] | None:
    """{(kind,no): CostPair} 또는 None(비용 서비스 미구현)."""
    return safe_call(service("costs", "patent_costs"), session, session=session)


def deadlines_map(session: Session, today: date | None = None) -> dict[int, Any] | None:
    """{patent_id: DeadlineInfo} 또는 None."""
    infos = safe_call(service("deadlines", "compute_all"), session, today or date.today(), session=session)
    if infos is None:
        return None
    return {getattr(i, "patent_id", None): i for i in infos}


def deadline_for(session: Session, patent: Patent, today: date | None = None) -> Any:
    """특허 1건 DeadlineInfo 또는 None."""
    mod_load = service("deadlines", "load_rules")
    compute = service("deadlines", "compute")
    rules = safe_call(mod_load, session, session=session)
    if rules is None:
        return None
    acks = session.query(DeadlineAck).filter_by(patent_id=patent.id).all()
    return safe_call(compute, patent, rules, today or date.today(), acks, session=session)


def deadline_schedule(session: Session, patent: Patent, acks: list | None = None, years_ahead: int = 5) -> list[dict] | None:
    """회차별 납기 목록 (deadlines.deadline_schedule) 또는 None(미구현)."""
    rules = safe_call(service("deadlines", "load_rules"), session, session=session)
    if rules is None:
        return None
    if acks is None:
        acks = session.query(DeadlineAck).filter_by(patent_id=patent.id).all()
    return safe_call(service("deadlines", "deadline_schedule"), patent, rules, date.today(),
                     years_ahead=years_ahead, acks=acks, session=session)


def sync_inventors(session: Session, patent: Patent) -> bool:
    """발명자 동기화 (미구현이면 False)."""
    fn = service("inventors", "sync_patent_inventors")
    if fn is None:
        return False
    try:
        fn(session, patent)
        return True
    except NotImplementedError:
        return False
    except Exception:  # noqa: BLE001
        log.exception("발명자 동기화 실패 (patent %s)", patent.id)
        return False


# ───────────────────────── 직렬화 ─────────────────────────
def _iso(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


def kind_ord(kind: str | None) -> int:
    try:
        return KIND_ORDER.index(kind or "")
    except ValueError:
        return len(KIND_ORDER)


def sort_key(p: Patent) -> tuple:
    return (kind_ord(p.kind), p.no or 0, p.dup_seq or 0, p.id)


def patent_row(p: Patent, role: str, costs: Mapping | None = None, deadlines: Mapping | None = None) -> dict[str, Any]:
    """목록 1행 dict (mask 적용 전). finance 미만이면 비용·기한 키를 아예 만들지 않는다."""
    row: dict[str, Any] = {
        "id": p.id,
        "kind": p.kind,
        "kind_ord": kind_ord(p.kind),
        "no": p.no,
        "dup_seq": p.dup_seq or 0,
        "no_label": f"{p.no}-{p.dup_seq}" if p.dup_seq else str(p.no),
        "status": p.status,
        "mgmt_no": p.mgmt_no,
        "filed_date": _iso(p.filed_date),
        "app_no": p.app_no,
        "reg_date": _iso(p.reg_date) or p.reg_date_raw,
        "reg_no": p.reg_no,
        "applicants": p.applicants,
        "agent_name": p.agent_name,
        "country": p.country,
        "inventors": p.inventors_raw,
        "title": p.title,
        "equipment": p.equipment,
        "business_unit": p.business_unit,
        "remark": p.remark,
        "family_raw": p.family_raw,
        "abandon_date": _iso(p.abandon_date),
        "deleted": p.deleted_at is not None,
    }
    if has_role(ROLE_FINANCE, role):
        cp = costs.get((p.kind, p.no)) if costs is not None else None
        row["app_cost"] = getattr(cp, "app", None) if cp is not None else None
        row["reg_cost"] = getattr(cp, "reg", None) if cp is not None else None
        row["reg_overridden"] = bool(getattr(cp, "reg_overridden", False)) if cp is not None else (p.reg_cost_override is not None)
        info = deadlines.get(p.id) if deadlines is not None else None
        row["next_due"] = _iso(getattr(info, "next_due", None))
        row["dday"] = getattr(info, "dday", None)
        row["band"] = getattr(info, "band", None) or ("none" if info is not None else None)
        row["year_no"] = getattr(info, "year_no", None)
        row["deadline_note"] = getattr(info, "note", None) or None
        row["expiry_date"] = _iso(getattr(info, "expiry_date", None))
    return row


def strip_for_role(role: str, data: Any) -> Any:
    """mask_fields + 기한 키 제거 (viewer). raw_json 은 admin 만."""
    data = mask_fields(role, data)
    if not has_role(ROLE_FINANCE, role):
        data = _drop_keys(data, set(DEADLINE_KEYS) | {"reg_overridden", "raw_json", "deadline"})
    elif not has_role(ROLE_ADMIN, role):
        data = _drop_keys(data, {"raw_json"})
    return data


def _drop_keys(data: Any, keys: set[str]) -> Any:
    if isinstance(data, dict):
        return {k: _drop_keys(v, keys) for k, v in data.items() if k not in keys}
    if isinstance(data, list):
        return [_drop_keys(v, keys) for v in data]
    return data


def load_patents(session: Session, include_deleted: bool = False, only_deleted: bool = False) -> list[Patent]:
    q = session.query(Patent)
    if only_deleted:
        q = q.filter(Patent.deleted_at.is_not(None))
    elif not include_deleted:
        q = q.filter(Patent.deleted_at.is_(None))
    return sorted(q.all(), key=sort_key)


def list_rows(session: Session, role: str, only_deleted: bool = False) -> list[dict[str, Any]]:
    """목록 전체 행 (역할 마스킹 완료)."""
    patents = load_patents(session, only_deleted=only_deleted)
    costs = deadlines = None
    if has_role(ROLE_FINANCE, role):
        costs = costs_map(session)
        deadlines = deadlines_map(session)
    rows = [patent_row(p, role, costs, deadlines) for p in patents]
    return strip_for_role(role, rows)


# ───────────────────────── 서버측 필터 ─────────────────────────
@dataclass
class Filters:
    kind: str = ""
    statuses: list[str] = field(default_factory=list)
    q: str = ""
    fields: dict[str, str] = field(default_factory=dict)   # 헤더 필터 f_<field>
    deleted: bool = False

    def describe(self) -> str:
        parts = []
        if self.kind:
            parts.append(f"구분={self.kind}")
        if self.statuses:
            parts.append("상태=" + ",".join("(없음)" if s == EMPTY_TOKEN else s for s in self.statuses))
        if self.q:
            parts.append(f"검색='{self.q}'")
        for k, v in self.fields.items():
            parts.append(f"{COLUMN_TITLES.get(k, k)}={v}")
        if self.deleted:
            parts.append("삭제된 항목")
        return " · ".join(parts) or "전체"


def parse_filters(args: Mapping[str, str]) -> Filters:
    f = Filters()
    f.kind = (args.get("kind") or "").strip()
    st = (args.get("status") or "").strip()
    f.statuses = [s for s in (x.strip() for x in st.split(",")) if s]
    f.q = (args.get("q") or "").strip()
    for key, val in args.items():
        if val is None or str(val).strip() == "":
            continue
        fld = key[2:] if key.startswith("f_") else FIELD_ALIASES.get(key)
        if fld in FILTER_KIND:
            f.fields[fld] = str(val).strip()
    f.deleted = args.get("deleted") in ("1", "true", "yes")
    return f


def _s(v: Any) -> str:
    return "" if v is None else str(v)


def match_row(row: Mapping[str, Any], f: Filters, ignore: Iterable[str] = ()) -> bool:
    """JS matchRow 와 같은 규칙. ignore: 'kind' / 'status' 를 건너뛸 때(탭·칩 건수 계산)."""
    ign = set(ignore)
    if f.kind and "kind" not in ign and row.get("kind") != f.kind:
        return False
    if f.statuses and "status" not in ign:
        st = row.get("status") or EMPTY_TOKEN
        if st not in f.statuses:
            return False
    if f.q:
        for term in f.q.lower().split():
            hay = [_s(row.get(k)).lower() for k in SEARCH_FIELDS]
            if not (any(term in h for h in hay) or term == _s(row.get("no")) or term == _s(row.get("no_label"))):
                return False
    for fld, val in f.fields.items():
        if fld not in row:     # 역할상 없는 열의 필터는 무시
            continue
        kind = FILTER_KIND.get(fld)
        cell = row.get(fld)
        if kind == "select":
            if _s(cell) != val:
                return False
        else:
            if val.lower() not in _s(cell).lower():
                return False
    return True


def apply_filters(rows: list[dict[str, Any]], f: Filters) -> list[dict[str, Any]]:
    return [r for r in rows if match_row(r, f)]


def search_patents(session: Session, q: str, limit: int = 20, kind: str | None = None) -> list[dict[str, Any]]:
    """자동완성 검색: id, kind, no, title, label, status."""
    q = (q or "").strip()
    if not q:
        return []
    f = Filters(q=q, kind=kind or "")
    out = []
    for p in load_patents(session):
        row = patent_row(p, "viewer")
        if match_row(row, f):
            out.append({"id": p.id, "kind": p.kind, "no": p.no, "dup_seq": p.dup_seq or 0, "title": p.title,
                        "status": p.status, "label": f"{p.label} {p.title or ''}".strip()})
            if len(out) >= limit:
                break
    return out


# ───────────────────────── 비용 내역 (상세) ─────────────────────────
def cost_breakdown(session: Session, patent: Patent) -> list[dict[str, Any]]:
    """원장 행 + 포함 여부. costs.cost_breakdown 이 있으면 그것을 쓰고, 없으면 같은 규칙으로 조회한다."""
    fn = service("costs", "cost_breakdown")
    rows = safe_call(fn, session, patent, session=session)
    if rows is not None:
        out = []
        for r in rows:
            out.append(r if isinstance(r, dict) else {k: getattr(r, k, None) for k in (
                "id", "ledger", "written_date", "content", "agent_text", "status_at", "total",
                "included", "reason", "paid_date")})
        return out
    entries = (
        session.query(LedgerEntry)
        .filter(LedgerEntry.kind == patent.kind, LedgerEntry.no == patent.no, LedgerEntry.deleted_at.is_(None))
        .order_by(LedgerEntry.ledger, LedgerEntry.written_date, LedgerEntry.id)
        .all()
    )
    out = []
    for e in entries:
        if e.ledger == "APP":
            inc, reason = True, "출원비용 합산"
        elif patent.reg_cost_override is not None:
            inc, reason = False, "등록비용 직접입력값 사용"
        elif (e.status_at or "") == (patent.status or ""):
            inc, reason = True, "현재 상태와 일치"
        else:
            inc, reason = False, f"원장 상태 '{e.status_at or '-'}' ≠ 현재 상태 '{patent.status or '-'}'"
        out.append({
            "id": e.id, "ledger": e.ledger, "written_date": e.written_date, "content": e.content,
            "agent_text": e.agent_text, "status_at": e.status_at, "total": e.total, "paid_date": e.paid_date,
            "included": inc, "reason": reason,
        })
    return out


def costs_for(session: Session, patent: Patent, breakdown: list[dict] | None = None) -> dict[str, Any] | None:
    """{'app','reg','reg_overridden','estimated'} — 서비스 미구현이면 원장 내역 합으로 대체(estimated=True)."""
    cp = safe_call(service("costs", "costs_for"), session, patent, session=session)
    if cp is not None:
        return {"app": cp.app, "reg": cp.reg, "reg_overridden": cp.reg_overridden, "estimated": False}
    if breakdown is None:
        return None
    app = sum(int(r.get("total") or 0) for r in breakdown if r.get("ledger") == "APP" and r.get("included"))
    if patent.reg_cost_override is not None:
        reg, ov = patent.reg_cost_override, True
    else:
        reg, ov = sum(int(r.get("total") or 0) for r in breakdown if r.get("ledger") == "REG" and r.get("included")), False
    return {"app": app, "reg": reg, "reg_overridden": ov, "estimated": True}


def suggest_no(session: Session, kind: str) -> int:
    v = session.query(func.max(Patent.no)).filter(Patent.kind == kind).scalar()
    return int(v or 0) + 1
