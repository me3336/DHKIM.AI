"""재업로드 3-way diff (DESIGN §6) — 담당: WP7.

기준(base) = export_log 스냅샷(엑셀의 _meta.export_id), ours = 현재 DB(웹), theirs = 업로드 엑셀(staging).
- 엑셀만 변경 → 반영 / 웹만 변경 → 유지 / 양쪽 다르게 변경 → 충돌(행·필드별 선택: web|excel|직접 입력)
- 기준 없음(원본 xlsm 등) → 2-way: 다른 값은 '엑셀 변경 제안'(기본 반영), 추가 기본 반영, 삭제 후보 기본 해제
- 매칭: 특허는 _id → (kind,no,dup_seq), 원장은 _id → 지문(ledger, written_date, no, kind, content, total)
- 삭제 후보: 3-way 에서는 기준에 있었는데 엑셀에서 사라진 행만(웹에서 새로 만든 행은 유지), 2-way 는 DB 에만 있는 행.
  항상 기본 체크 해제. 적용 시 소프트 삭제(deleted_at).
- 포상(T~W)·발명자(L)도 특허 필드로 비교·반영한다.

DiffResult 는 JSON 으로 저장(to_json/from_json)해 서버 쪽에 배치 id 로 보관한다.
"""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.excel import cleaning as C
from app.excel.common import to_date, unsafe_cell
from app.excel.exporter import (
    BOOL_FIELDS, DATE_FIELDS, FIELD_LABELS, INT_FIELDS, LEDGER_FIELDS, PATENT_ALL_FIELDS, REWARD_PARTS,
    ledger_record, load_snapshot, norm_value, patent_record, reward_summary,
)
from app.excel.importer import Staging

ChangeType = Literal["add", "update", "conflict", "delete"]
CHOICE_WEB, CHOICE_EXCEL, CHOICE_CUSTOM = "web", "excel", "custom"


class DiffApplyError(RuntimeError):
    """적용할 수 없는 상태 (예: 자동 백업 실패)."""


@dataclass
class DiffItem:
    """행 단위 변경 1건."""
    entity: str                       # 'patent' | 'ledger_entry'
    change: ChangeType
    key: str                          # 화면 표시용 키 ('특허 #12', '출원 2023-01-05 특허 #12 …')
    entity_id: int | None = None      # DB id (add 는 None)
    fields: dict[str, dict[str, Any]] = field(default_factory=dict)
    # 필드별 {'base': v, 'ours': v, 'theirs': v, 'conflict': bool, 'label': str}
    new_values: dict[str, Any] | None = None   # add 일 때 전체 값 / delete 일 때 현재 값
    default_selected: bool = True              # delete 는 False
    version: int | None = None                 # 비교 시점의 DB version (적용 시 동시수정 감지)
    row: int | None = None                     # 엑셀 행 번호
    sheet: str | None = None
    note: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)   # add 특허: {'inventors': [...]} 등


@dataclass
class DiffResult:
    """build_diff 결과."""
    items: list[DiffItem] = field(default_factory=list)
    base_export_id: int | None = None
    mode: str = "2way"                                      # '3way' | '2way'
    summary: dict[str, int] = field(default_factory=dict)   # {'add','update','conflict','delete','unchanged','issues'}
    issues: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)       # filename, export_id(엑셀), ledger_included …

    # ── 직렬화 ──
    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, default=_json_default)

    @classmethod
    def from_json(cls, s: str) -> "DiffResult":
        d = json.loads(s)
        items = [DiffItem(**it) for it in d.pop("items", [])]
        return cls(items=items, **d)


def _json_default(v: Any) -> Any:
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, (set, tuple)):
        return list(v)
    return str(v)


# ═══════════════════════════════ 비교 ═══════════════════════════════
def _theirs_norm(rec: dict[str, Any]) -> dict[str, Any]:
    """엑셀 값: 수식 주입 방지용 작은따옴표 제거 후 정규화."""
    return {k: norm_value(unsafe_cell(v)) if isinstance(v, str) else v for k, v in rec.items()}


def _patent_key(kind: Any, no: Any, dup: Any = 0) -> str:
    return f"{kind} #{no}" + (f"-{dup}" if dup else "")


def _ledger_key(e: dict[str, Any] | Any) -> str:
    g = (lambda k: e.get(k)) if isinstance(e, dict) else (lambda k: getattr(e, k, None))
    led = {"APP": "출원", "REG": "등록"}.get(g("ledger"), g("ledger"))
    wd = g("written_date")
    wd = wd.isoformat() if isinstance(wd, (date, datetime)) else (wd or "날짜없음")
    content = (g("content") or "")[:24]
    return f"{led} 원장 {wd} · {g('kind') or '?'} #{g('no') if g('no') is not None else '?'} {content}".strip()


def _fingerprint(rec: dict[str, Any]) -> tuple:
    return tuple(rec.get(k) for k in ("ledger", "written_date", "no", "kind", "content", "total"))


def _compare(fields: tuple[str, ...], base: dict | None, ours: dict, theirs: dict,
             skip: set[str] | None = None) -> tuple[dict[str, dict[str, Any]], bool]:
    """필드별 3-way(또는 base 없으면 2-way) 비교. 반환: (변경 필드 dict, 충돌 여부)."""
    out: dict[str, dict[str, Any]] = {}
    any_conflict = False
    for f in fields:
        if skip and f in skip:
            continue
        o, t = ours.get(f), theirs.get(f)
        if base is not None:
            b = base.get(f)
            if t == b or t == o:
                continue              # 엑셀 미변경(웹 변경은 유지) 또는 양쪽 같은 값
            conflict = o != b
            out[f] = {"base": b, "ours": o, "theirs": t, "conflict": conflict, "label": FIELD_LABELS.get(f, f)}
            any_conflict = any_conflict or conflict
        elif o != t:
            out[f] = {"base": None, "ours": o, "theirs": t, "conflict": False, "label": FIELD_LABELS.get(f, f)}
    return out, any_conflict


def _multi_reward_fields(p) -> set[str]:
    """사람별 포상이 여러 행인 type 의 포상 필드 (엑셀 1칸으로 되돌릴 수 없어 비교 제외)."""
    skip: set[str] = set()
    for t, code in (("app", "APP"), ("reg", "REG")):
        _s, n = reward_summary(p.rewards, code)
        if n > 1:
            skip |= {f"reward_{t}_{part}" for part in REWARD_PARTS}
    return skip


def build_diff(session: Session, staging: Staging) -> DiffResult:
    """staging 과 DB(및 기준 스냅샷)를 비교한다. DB 변경 없음."""
    from app.models import LedgerEntry, Patent

    export_id = staging.meta.get("export_id")
    snap = load_snapshot(session, export_id) if export_id is not None else None
    res = DiffResult(base_export_id=int(export_id) if snap is not None else None,
                     mode="3way" if snap is not None else "2way")
    res.meta = {"filename": staging.meta.get("filename"), "excel_export_id": export_id,
                "snapshot_missing": export_id is not None and snap is None}
    base_p: dict[str, dict] = (snap or {}).get("patents") or {}
    base_l: dict[str, dict] | None = (snap or {}).get("ledger") if snap is not None else None
    counts = defaultdict(int)

    # ───────── 특허 ─────────
    db_pats = list(session.scalars(select(Patent).options(selectinload(Patent.rewards))))
    live = {p.id: p for p in db_pats if p.deleted_at is None}
    deleted_ids = {p.id for p in db_pats if p.deleted_at is not None}
    by_nat = {(p.kind, p.no, p.dup_seq): p for p in live.values()}
    matched: set[int] = set()
    for sp in staging.patents:
        theirs = _theirs_norm(patent_record(sp))
        pid = sp.get("_id")
        p = live.get(pid) if pid is not None else None
        if p is not None and p.id in matched:
            p = None
        if p is None and pid is not None and pid in deleted_ids and str(pid) in base_p:
            # 웹에서 삭제한 행: 엑셀에서도 안 고쳤으면 삭제 유지, 고쳤으면 되살리기 제안(기본 해제)
            b = base_p[str(pid)]
            if all(b.get(f) == theirs.get(f) for f in PATENT_ALL_FIELDS):
                counts["unchanged"] += 1
                continue
            res.items.append(_add_item_patent(sp, theirs, selected=False,
                                              note="웹에서 삭제한 행입니다. 체크하면 새 행으로 다시 만듭니다."))
            continue
        if p is None:
            cand = by_nat.get((sp["kind"], sp["no"], sp.get("dup_seq", 0)))
            if cand is not None and cand.id not in matched and (pid is None or pid not in live):
                p = cand
        if p is None:
            res.items.append(_add_item_patent(sp, theirs, selected=True))
            continue
        matched.add(p.id)
        ours = patent_record(p)
        base = base_p.get(str(p.id)) if snap is not None else None
        skip = _multi_reward_fields(p)
        fields, conflict = _compare(PATENT_ALL_FIELDS, base, ours, theirs, skip)
        if not fields:
            counts["unchanged"] += 1
            continue
        res.items.append(DiffItem(
            entity="patent", change="conflict" if conflict else "update",
            key=_patent_key(p.kind, p.no, p.dup_seq), entity_id=p.id, fields=fields, version=p.version,
            row=sp.get("_row"), sheet=sp.get("_sheet"), default_selected=True,
            note=_update_note(snap is not None, base is not None),
        ))
    for p in live.values():
        if p.id in matched:
            continue
        if snap is not None and str(p.id) not in base_p:
            continue          # 내보낸 뒤 웹에서 추가한 행 → 유지
        ours = patent_record(p)
        res.items.append(DiffItem(
            entity="patent", change="delete", key=_patent_key(p.kind, p.no, p.dup_seq), entity_id=p.id,
            new_values=ours, default_selected=False, version=p.version,
            note="엑셀에 없는 행입니다. 체크하면 삭제(휴지통)합니다.",
        ))

    # ───────── 원장 ─────────
    ledger_included = bool(staging.ledger) or base_l is not None
    res.meta["ledger_included"] = ledger_included
    if snap is not None and base_l is None:
        # 원장 없는 파일(재경 권한 미만 내보내기) — 원장 비교 생략
        ledger_included = False
        res.meta["ledger_included"] = False
    if ledger_included:
        db_led = list(session.scalars(select(LedgerEntry)))
        llive = {e.id: e for e in db_led if e.deleted_at is None}
        ldeleted = {e.id for e in db_led if e.deleted_at is not None}
        fp_index: dict[tuple, list[LedgerEntry]] = defaultdict(list)
        for e in llive.values():
            fp_index[_fingerprint(ledger_record(e))].append(e)
        lmatched: set[int] = set()
        for se in staging.ledger:
            theirs = _theirs_norm(ledger_record(se))
            lid = se.get("_id")
            e = llive.get(lid) if lid is not None else None
            if e is not None and e.id in lmatched:
                e = None
            if e is None and lid is not None and lid in ldeleted and base_l and str(lid) in base_l:
                b = base_l[str(lid)]
                if all(b.get(f) == theirs.get(f) for f in LEDGER_FIELDS):
                    counts["unchanged"] += 1
                    continue
                res.items.append(_add_item_ledger(se, theirs, selected=False,
                                                  note="웹에서 삭제한 행입니다. 체크하면 다시 만듭니다."))
                continue
            if e is None and (lid is None or lid not in llive):
                for cand in fp_index.get(_fingerprint(theirs), []):
                    if cand.id not in lmatched:
                        e = cand
                        break
            if e is None:
                res.items.append(_add_item_ledger(se, theirs, selected=True))
                continue
            lmatched.add(e.id)
            ours = ledger_record(e)
            base = base_l.get(str(e.id)) if base_l is not None else None
            fields, conflict = _compare(LEDGER_FIELDS, base, ours, theirs)
            if not fields:
                counts["unchanged"] += 1
                continue
            res.items.append(DiffItem(
                entity="ledger_entry", change="conflict" if conflict else "update", key=_ledger_key(e),
                entity_id=e.id, fields=fields, version=e.version, row=se.get("_row"), sheet=se.get("_sheet"),
                note=_update_note(base_l is not None, base is not None),
            ))
        for e in llive.values():
            if e.id in lmatched:
                continue
            if base_l is not None and str(e.id) not in base_l:
                continue
            res.items.append(DiffItem(
                entity="ledger_entry", change="delete", key=_ledger_key(e), entity_id=e.id,
                new_values=ledger_record(e), default_selected=False, version=e.version,
                note="엑셀에 없는 원장 행입니다. 체크하면 삭제(휴지통)합니다.",
            ))

    # ───────── 점검 이슈 ─────────
    res.issues = [
        {k: (v.isoformat() if isinstance(v, (date, datetime)) else v) for k, v in i.items() if not k.startswith("_")}
        | {"label": C.RULE_LABELS.get(i["rule_code"], (i["rule_code"], ""))[0]}
        for i in staging.issues if i.get("severity") == C.REVIEW
    ]
    for it in res.items:
        counts[it.change] += 1
    counts["issues"] = len(res.issues)
    counts["auto_fixed"] = sum(1 for i in staging.issues if i.get("severity") == C.AUTO)
    res.summary = {k: counts.get(k, 0) for k in ("add", "update", "conflict", "delete", "unchanged", "issues",
                                                 "auto_fixed")}
    return res


def _update_note(has_snapshot: bool, has_base: bool) -> str | None:
    if has_base:
        return None
    if has_snapshot:
        return "내보낸 뒤 웹에서 만든 행 — 엑셀과 다른 값을 제안으로 표시"
    return "기준 파일 없음 — 엑셀 값으로 바꾸자는 제안"


def _add_item_patent(sp: dict[str, Any], theirs: dict[str, Any], *, selected: bool, note: str | None = None) -> DiffItem:
    return DiffItem(
        entity="patent", change="add", key=_patent_key(sp.get("kind"), sp.get("no"), sp.get("dup_seq", 0)),
        new_values=theirs, default_selected=selected, row=sp.get("_row"), sheet=sp.get("_sheet"), note=note,
        extra={"override_note": sp.get("override_note"), "family_no": sp.get("_family_no")},
    )


def _add_item_ledger(se: dict[str, Any], theirs: dict[str, Any], *, selected: bool, note: str | None = None) -> DiffItem:
    return DiffItem(
        entity="ledger_entry", change="add", key=_ledger_key(theirs), new_values=theirs, default_selected=selected,
        row=se.get("_row"), sheet=se.get("_sheet"), note=note, extra={"markers": se.get("markers")},
    )


# ═══════════════════════════════ 적용 ═══════════════════════════════
def coerce(field_name: str, v: Any) -> Any:
    """JSON/화면 입력값 → DB 값 (날짜·정수·불리언). 해석 불가면 ValueError."""
    if isinstance(v, str):
        v = unsafe_cell(v).strip()
        if v == "":
            v = None
    if v is None:
        return False if field_name in BOOL_FIELDS else None
    if field_name in DATE_FIELDS:
        d = v if isinstance(v, date) else to_date(v)
        if d is None:
            raise ValueError(f"{FIELD_LABELS.get(field_name, field_name)}: 날짜로 해석할 수 없습니다 ({v})")
        return d
    if field_name in INT_FIELDS:
        n = C.money(v) if field_name != "no" else C.parse_int(v)
        if n is None:
            raise ValueError(f"{FIELD_LABELS.get(field_name, field_name)}: 숫자가 아닙니다 ({v})")
        return n
    if field_name in BOOL_FIELDS:
        return v in (True, 1, "1", "true", "True", "Y", "y")
    if field_name.endswith("_status") and field_name.startswith("reward_"):
        from app.models import REWARD_STATUSES
        if v not in REWARD_STATUSES:
            raise ValueError(f"{FIELD_LABELS.get(field_name, field_name)}: {', '.join(REWARD_STATUSES)} 중 하나 ({v})")
        return v
    return str(v)


def _resolve_value(fname: str, fd: dict[str, Any], choice: dict[str, Any]) -> tuple[bool, Any]:
    """필드 선택 → (적용 여부, 값). 충돌 필드 기본은 웹 유지."""
    pick = (choice.get("fields") or {}).get(fname)
    if pick is None:
        pick = CHOICE_WEB if fd.get("conflict") else CHOICE_EXCEL
    if pick == CHOICE_WEB:
        return False, None
    if pick == CHOICE_CUSTOM:
        return True, coerce(fname, (choice.get("custom") or {}).get(fname))
    return True, coerce(fname, fd.get("theirs"))


def _agent_lookup(session: Session):
    from app.models import Agent
    agents = {C.agent_key(a.name): a.id for a in session.scalars(select(Agent))}
    for a in session.scalars(select(Agent)):
        for al in a.aliases or []:
            agents.setdefault(C.agent_key(al), a.id)
    return lambda name: agents.get(C.agent_key(name)) if name else None


def _set_reward(session: Session, p, rtype: str, vals: dict[str, Any], batch_id: str) -> None:
    """특허의 공용 포상(type) 1행을 vals 로 맞춘다 (모두 None 이면 삭제)."""
    from app.models import Reward, model_to_dict
    from app.services import audit
    rows = [r for r in p.rewards if r.type == rtype]
    target = next((r for r in rows if r.person_id is None), rows[0] if rows else None)
    empty = all(vals.get(k) is None for k in REWARD_PARTS)
    if target is None:
        if empty:
            return
        r = Reward(patent_id=p.id, type=rtype, person_id=None, status=vals.get("status") or "미정",
                   amount=vals.get("amount"), paid_date=vals.get("paid_date"), paid_raw=vals.get("paid_raw"))
        session.add(r)
        session.flush()
        audit.diff_and_log(session, "reward", None, model_to_dict(r), batch_id=batch_id, action="import")
        p.rewards.append(r)
        return
    before = model_to_dict(target)
    if empty:
        audit.diff_and_log(session, "reward", before, None, batch_id=batch_id)
        p.rewards.remove(target)
        session.delete(target)
        return
    target.status = vals.get("status") or "미정"
    for k in ("amount", "paid_date", "paid_raw"):
        setattr(target, k, vals.get(k))
    audit.diff_and_log(session, "reward", before, model_to_dict(target), batch_id=batch_id)


def _patent_family(session: Session, p, family_raw: str | None) -> None:
    from app.models import Patent
    fam = C.parse_int(family_raw) if family_raw else None
    p.family_parent_id = None
    if fam is not None:
        parent = session.scalar(select(Patent).where(Patent.kind == p.kind, Patent.no == fam, Patent.dup_seq == 0,
                                                     Patent.deleted_at.is_(None)))
        if parent is not None and parent.id != p.id:
            p.family_parent_id = parent.id


def _free_dup_seq(session: Session, kind: str, no: int, exclude_id: int | None = None) -> int:
    from app.models import Patent
    q = select(Patent.dup_seq).where(Patent.kind == kind, Patent.no == no)
    if exclude_id is not None:
        q = q.where(Patent.id != exclude_id)
    used = set(session.scalars(q))
    seq = 0
    while seq in used:
        seq += 1
    return seq


def _apply_patent_values(session: Session, p, vals: dict[str, Any], batch_id: str, agent_id, *,
                         override_note: str | None = None) -> None:
    """특허 필드·포상·발명자 반영 (vals: 적용할 필드만)."""
    from app.models import CLOSED_STATUSES
    from app.services.inventors import sync_patent_inventors
    plain = {k: v for k, v in vals.items() if not k.startswith("reward_")}
    if ("kind" in plain or "no" in plain) and p.id is not None:
        kind = plain.get("kind", p.kind)
        no = plain.get("no", p.no)
        p.dup_seq = _free_dup_seq(session, kind, no, exclude_id=p.id) if (kind, no) != (p.kind, p.no) else p.dup_seq
    for k, v in plain.items():
        setattr(p, k, v)
    if "agent_name" in plain:
        p.agent_id = agent_id(plain["agent_name"])
    if "reg_cost_override" in plain:
        p.override_note = (override_note or "엑셀 재업로드 S열 직접입력값") if plain["reg_cost_override"] is not None else None
    if "reg_date" in plain and plain["reg_date"] is not None and "reg_date_raw" not in plain:
        p.reg_date_raw = None
    if "status" in plain and p.status in CLOSED_STATUSES and p.abandon_date is None:
        p.abandon_date = date.today()
    if "family_raw" in plain:
        _patent_family(session, p, plain["family_raw"])
    session.flush()
    for t, code in (("app", "APP"), ("reg", "REG")):
        keys = [f"reward_{t}_{part}" for part in REWARD_PARTS]
        if any(k in vals for k in keys):
            summ, _n = reward_summary(p.rewards, code)
            cur = {part: summ[part] for part in REWARD_PARTS}
            for part in REWARD_PARTS:
                if f"reward_{t}_{part}" in vals:
                    cur[part] = vals[f"reward_{t}_{part}"]
            _set_reward(session, p, code, cur, batch_id)
    if "inventors_raw" in plain:
        sync_patent_inventors(session, p, batch_id=batch_id)


def apply_diff(session: Session, diff: DiffResult, choices: dict[str, Any], actor: str | None, *,
               batch_id: int | str | None = None, backup: bool = True) -> dict[str, Any]:
    """사용자 선택을 반영해 적용.

    choices: {'<item index>': {'apply': bool, 'fields': {field: 'web'|'excel'|'custom'}, 'custom': {field: 값}}}
             항목이 없으면 기본값(default_selected, 충돌 필드는 웹 유지).
    - 먼저 자동 백업 backup.run_backup('pre_import') (실패하면 DiffApplyError, DB 변경 없음)
    - 단일 트랜잭션(커밋은 호출자), version +1, audit batch_id, import_batch 상태 applied
    - 비교 이후 웹에서 다시 바뀐 행(version 불일치)은 건너뛰고 'stale' 로 보고
    반환: {'added','updated','deleted','skipped','stale','errors': [...], 'pre_backup_path'}
    """
    from app.models import ImportBatch
    from app.services import audit

    pre_backup = None
    if backup:
        from app.services.backup import run_backup
        res = run_backup("pre_import")
        if res.get("status") == "failed":
            raise DiffApplyError(f"적용 전 자동 백업에 실패해 중단했습니다: {res.get('message') or ''}")
        pre_backup = res.get("path")

    bid = str(batch_id) if batch_id is not None else f"diff-{datetime.now():%Y%m%d%H%M%S}"
    agent_id = _agent_lookup(session)
    out: dict[str, Any] = {"added": 0, "updated": 0, "deleted": 0, "skipped": 0, "stale": 0, "errors": [],
                           "pre_backup_path": pre_backup, "patents": 0, "ledger": 0}
    now = datetime.now().replace(microsecond=0)
    added_patents: list[tuple[Any, DiffItem]] = []

    for idx, it in enumerate(diff.items):
        ch = choices.get(str(idx)) or {}
        do = ch.get("apply", it.default_selected)
        if not do:
            out["skipped"] += 1
            continue
        # 값 검증(coerce)·동시수정 확인은 각 항목을 바꾸기 전에 끝낸다 → 오류 항목은 아무것도 바꾸지 않음
        try:
            if it.entity == "patent":
                _apply_patent_item(session, it, ch, bid, agent_id, now, out, added_patents)
            else:
                _apply_ledger_item(session, it, ch, bid, agent_id, now, out)
        except _Stale:
            out["stale"] += 1
        except ValueError as e:
            out["errors"].append(f"{it.key}: {e}")
    session.flush()

    # 새 특허의 원천특허 연결 (같은 배치에서 함께 추가된 부모 포함)
    for p, _it in added_patents:
        if p.family_raw:
            _patent_family(session, p, p.family_raw)

    if batch_id is not None:
        try:
            b = session.get(ImportBatch, int(batch_id))
        except (TypeError, ValueError):
            b = None
        if b is not None:
            b.status = "applied"
            if pre_backup:
                b.pre_backup_path = pre_backup
            if actor and not b.actor:
                b.actor = actor
    audit.log(session, "import_batch", bid, "import_diff",
              new={k: v for k, v in out.items() if k != "errors"} | {"errors": len(out["errors"]),
                                                                       "base_export_id": diff.base_export_id},
              batch_id=bid)
    session.flush()
    return out


class _Stale(Exception):
    pass


def _apply_patent_item(session: Session, it: DiffItem, ch: dict, bid: str, agent_id, now: datetime,
                       out: dict, added: list) -> None:
    from app.models import Patent, model_to_dict
    from app.services import audit
    if it.change == "add":
        nv = dict(it.new_values or {})
        vals = {}
        for f in PATENT_ALL_FIELDS:
            v = nv.get(f)
            if v is not None:
                vals[f] = coerce(f, v)
        kind, no = vals.pop("kind", None), vals.pop("no", None)
        if not kind or no is None:
            raise ValueError("구분·NO 가 없어 추가할 수 없습니다")
        p = Patent(kind=kind, no=no, dup_seq=_free_dup_seq(session, kind, no))
        session.add(p)
        session.flush()
        _apply_patent_values(session, p, vals, bid, agent_id, override_note=(it.extra or {}).get("override_note"))
        session.flush()
        audit.diff_and_log(session, "patent", None, model_to_dict(p), batch_id=bid, action="import")
        added.append((p, it))
        out["added"] += 1
        out["patents"] += 1
        return
    p = session.get(Patent, it.entity_id)
    if p is None or (it.version is not None and p.version != it.version) or \
            (p.deleted_at is not None):
        raise _Stale()
    if it.change == "delete":
        before = model_to_dict(p)
        p.deleted_at = now
        p.version += 1
        audit.diff_and_log(session, "patent", before, None, entity_id=p.id, batch_id=bid)
        out["deleted"] += 1
        out["patents"] += 1
        return
    vals = {}
    for fname, fd in it.fields.items():
        ok, v = _resolve_value(fname, fd, ch)
        if ok:
            vals[fname] = v
    if not vals:
        out["skipped"] += 1
        return
    before = model_to_dict(p)
    _apply_patent_values(session, p, vals, bid, agent_id)
    p.version += 1
    session.flush()
    audit.diff_and_log(session, "patent", before, model_to_dict(p), batch_id=bid)
    out["updated"] += 1
    out["patents"] += 1


def _apply_ledger_item(session: Session, it: DiffItem, ch: dict, bid: str, agent_id, now: datetime,
                       out: dict) -> None:
    from app.models import LedgerEntry, Patent, model_to_dict
    from app.services import audit

    def link(e: LedgerEntry) -> None:
        e.agent_id = agent_id(e.agent_text)
        pid = None
        if e.no is not None and e.kind:
            pid = session.scalar(select(Patent.id).where(Patent.kind == e.kind, Patent.no == e.no,
                                                         Patent.deleted_at.is_(None))
                                 .order_by(Patent.dup_seq).limit(1))
        e.patent_id = pid

    if it.change == "add":
        nv = dict(it.new_values or {})
        vals = {f: coerce(f, nv.get(f)) for f in LEDGER_FIELDS}
        if vals.get("ledger") not in ("APP", "REG"):
            raise ValueError("원장 구분(APP/REG)이 없습니다")
        e = LedgerEntry(**vals, markers=(it.extra or {}).get("markers"))
        link(e)
        session.add(e)
        session.flush()
        audit.diff_and_log(session, "ledger_entry", None, model_to_dict(e), batch_id=bid, action="import")
        out["added"] += 1
        out["ledger"] += 1
        return
    e = session.get(LedgerEntry, it.entity_id)
    if e is None or e.deleted_at is not None or (it.version is not None and e.version != it.version):
        raise _Stale()
    before = model_to_dict(e)
    if it.change == "delete":
        e.deleted_at = now
        e.version += 1
        audit.diff_and_log(session, "ledger_entry", before, None, entity_id=e.id, batch_id=bid)
        out["deleted"] += 1
        out["ledger"] += 1
        return
    vals = {}
    for fname, fd in it.fields.items():
        ok, v = _resolve_value(fname, fd, ch)
        if ok:
            vals[fname] = v
    if not vals:
        out["skipped"] += 1
        return
    for k, v in vals.items():
        setattr(e, k, v)
    if "agent_text" in vals or "no" in vals or "kind" in vals:
        link(e)
    e.version += 1
    session.flush()
    audit.diff_and_log(session, "ledger_entry", before, model_to_dict(e), batch_id=bid)
    out["updated"] += 1
    out["ledger"] += 1

