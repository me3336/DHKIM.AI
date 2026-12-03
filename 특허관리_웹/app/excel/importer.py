"""원본 엑셀 → staging → DB (최초 이관) — 담당: 가져오기 WP.

parse_workbook 은 DB 를 건드리지 않는 순수 파서다. 결과 Staging 은 diff.build_diff 와
apply_initial 이 공유한다. 각 dict 의 키는 DB 컬럼명 + 메타키('_row', '_sheet', '_id', '_ver').

추가 메타키
- patent: '_inventors' [(이름, 'REAL'|'NOMINAL', 원문토큰)], '_family_no' (원천특허 NO, 같은 구분), 'rewards'
- ledger: '_sheet' (실제 시트명)
- issue : '_key' (DB id 연결용: ('agent', 이름) | ('person', 이름)) — patent/ledger 이슈는 (sheet, row) 로 연결
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import openpyxl
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.excel import cleaning as C
from app.excel.common import find_sheet, is_blank, is_formula
from app.excel.layout import (
    AGENT_GIRO, AGENT_MARKPRO, AGENTS_FIRST_DATA_ROW, LEDGER_FIRST_DATA_ROW, LEDGER_HEADER_ROW,
    MASTER_FIRST_DATA_ROW, MASTER_HEADER_ROW, MASTER_SUM_LABEL, SHEET_AGENTS, SHEET_APP_LEDGER_PREFIX,
    SHEET_MASTER, SHEET_RECONCILE, SHEET_REG_LEDGER_PREFIX, SHEET_SETTINGS,
)

log = logging.getLogger(__name__)

MASTER_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXY"
LEDGER_LETTERS = "ABCDEFGHIJKLMNO"
OVERRIDE_NOTE = "엑셀 S열 직접입력값(수식 아님)"
REWARD_UNIT = 10_000


@dataclass
class Staging:
    """파싱 결과 (DB 반영 전)."""
    patents: list[dict[str, Any]] = field(default_factory=list)
    # patent 컬럼 + 'rewards': [{'type','status','amount','paid_date','paid_raw'}], '_row', '_id', '_ver'
    ledger: list[dict[str, Any]] = field(default_factory=list)
    # ledger_entry 컬럼(ledger='APP'|'REG') + '_row', '_sheet', '_id', '_ver'
    agents: list[dict[str, Any]] = field(default_factory=list)
    # agent 컬럼
    settings: list[dict[str, Any]] = field(default_factory=list)
    # {'list': 'kinds'|'statuses'|'countries'|'agents'|'business_units'|'annuity_rule', 'value'| 규칙 dict}
    reconcile: list[dict[str, Any]] = field(default_factory=list)
    # {'kind','scope','book_amount','system_amount'(검증용)}
    issues: list[dict[str, Any]] = field(default_factory=list)
    # data_issue 컬럼 (entity, sheet, row, col, rule_code, severity, raw_value, suggested)
    meta: dict[str, Any] = field(default_factory=dict)
    # {'filename', 'sha256', 'export_id'(재업로드 _meta), 'sheet_names', 'checksums': {'app_total','reg_total',...}}


class ImportRefused(RuntimeError):
    """가져오기를 진행할 수 없는 상태 (예: DB 에 이미 데이터가 있음)."""


# ═══════════════════════════════ 파싱 ═══════════════════════════════
def file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _rows(ws, min_row: int, max_col: int | None = None) -> list[tuple]:
    return list(ws.iter_rows(min_row=min_row, max_col=max_col, values_only=True))


def _cell(row: tuple, idx: int) -> Any:
    return row[idx] if row is not None and idx < len(row) else None


def _extra_cols(header: tuple) -> dict[str, int]:
    """헤더행에서 '_id', '_ver' 숨김 열 위치 (재업로드 파일)."""
    out = {}
    for i, h in enumerate(header or ()):
        if isinstance(h, str) and h.strip() in ("_id", "_ver"):
            out[h.strip()] = i
    return out


def _parse_inventors(raw: str | None) -> list[tuple[str, str, str]]:
    """WP5 parse_inventors 우선, 미구현이면 cleaning.simple_split_inventors."""
    if not raw:
        return []
    try:
        from app.services.inventors import parse_inventors
        return [(t.name, t.role, t.raw) for t in parse_inventors(raw)]
    except NotImplementedError:
        return C.simple_split_inventors(raw)


def parse_workbook(path: str | Path) -> Staging:
    """엑셀(xlsm/xlsx)을 읽어 Staging 으로. 수식 판별을 위해 data_only=False 와 True 를 모두 읽는다.

    - 구분은 C열 값 기준(섹션 위치 무시), '합계' 행·빈 예비행 처리, (kind,no) 중복 → dup_seq
    - 정리한 값은 issues 에 auto_fixed, 사람이 볼 값은 review 로 기록
    """
    path = Path(path)
    st = Staging()
    sink = C.IssueSink()
    wbv = openpyxl.load_workbook(path, data_only=True, read_only=True)
    wbf = openpyxl.load_workbook(path, data_only=False, read_only=True)
    try:
        st.meta = {
            "filename": path.name,
            "sha256": file_sha256(path),
            "sheet_names": [ws.title for ws in wbv.worksheets],
            "export_id": _read_export_id(wbv),
        }
        agents = C.AgentNames()
        known = _parse_settings(wbv, st, agents)
        _parse_master(wbv, wbf, st, sink, agents, known)
        _parse_ledgers(wbv, wbf, st, sink, agents)
        _parse_agents(wbv, st, sink, agents)
        _parse_reconcile(wbv, st, sink)
        _post_checks(st, sink)
    finally:
        wbv.close()
        wbf.close()
    st.issues = sink.items
    st.meta["checksums"].update(_checksums(st))
    return st


def _read_export_id(wb) -> Any:
    """재업로드 파일의 숨김 시트 _meta 에서 export_id (없으면 None)."""
    for ws in wb.worksheets:
        if ws.title.strip() == "_meta":
            for row in ws.iter_rows(max_col=2, values_only=True):
                if row and isinstance(row[0], str) and row[0].strip() == "export_id":
                    return row[1]
    return None


# ───────────────────────── 설정 ─────────────────────────
def _parse_settings(wb, st: Staging, agents: C.AgentNames) -> dict[str, tuple[str, ...]]:
    """설정 시트: A~E 목록, G~J 연차료 규칙. 반환: 정규화에 쓸 known 목록."""
    known = {"statuses": tuple(C.STATUSES), "countries": tuple(C.COUNTRIES)}
    try:
        ws = find_sheet(wb, SHEET_SETTINGS)
    except KeyError:
        return known
    lists = {0: "kinds", 1: "statuses", 2: "countries", 3: "agents", 4: "business_units"}
    seen: dict[str, list[str]] = defaultdict(list)
    for row in _rows(ws, 2, max_col=10):
        for idx, name in lists.items():
            v = C.clean_str(_cell(row, idx))
            if v and v not in seen[name]:
                seen[name].append(v)
                st.settings.append({"list": name, "value": v})
        country = C.clean_str(_cell(row, 6))
        if country:
            st.settings.append({"list": "annuity_rule", "country": country,
                                "base": C.clean_str(_cell(row, 7)), "rule": C.clean_str(_cell(row, 8)),
                                "accuracy": C.clean_str(_cell(row, 9))})
    for a in seen["agents"]:
        agents.register(a)
    if seen["statuses"]:
        known["statuses"] = tuple(dict.fromkeys(list(C.STATUSES) + seen["statuses"]))
    if seen["countries"]:
        known["countries"] = tuple(dict.fromkeys(list(C.COUNTRIES) + seen["countries"]))
    return known


# ───────────────────────── 특허현황 ─────────────────────────
def _is_sum_row(row: tuple) -> bool:
    return any(isinstance(c, str) and c.strip() == MASTER_SUM_LABEL for c in row[:25])


def _parse_master(wbv, wbf, st: Staging, sink: C.IssueSink, agents: C.AgentNames,
                  known: dict[str, tuple[str, ...]]) -> None:
    wsv = find_sheet(wbv, SHEET_MASTER)
    wsf = find_sheet(wbf, SHEET_MASTER)
    sheet = wsv.title
    vals = _rows(wsv, 1)
    forms = _rows(wsf, 1)
    header = vals[MASTER_HEADER_ROW - 1] if len(vals) >= MASTER_HEADER_ROW else ()
    extra = _extra_cols(header)
    seq: Counter = Counter()
    placeholders: list[dict[str, Any]] = []
    r_total = s_total = 0
    r_cached = s_cached = 0
    order = 0

    for i in range(MASTER_FIRST_DATA_ROW - 1, len(vals)):
        rown = i + 1
        rv = tuple(vals[i]) + (None,) * 30
        rf = (tuple(forms[i]) if i < len(forms) else ()) + (None,) * 30
        cells = {L: rv[j] for j, L in enumerate(MASTER_LETTERS)}
        if all(is_blank(cells[L]) for L in MASTER_LETTERS):
            continue
        if _is_sum_row(rv):
            continue
        loc = sink.at("patent", sheet, rown)
        if is_blank(cells["A"]) and is_blank(cells["C"]):
            loc.auto("SKIPPED_ROW", None, " / ".join(C.display(cells[L]) for L in MASTER_LETTERS
                                                     if not is_blank(cells[L])), None)
            continue
        for L in ("R", "S"):
            if isinstance(cells[L], (int, float)) and not isinstance(cells[L], bool):
                if L == "R":
                    r_total += cells[L]
                    r_cached += 1
                else:
                    s_total += cells[L]
                    s_cached += 1

        no_raw, no_marker = C.strip_markers(cells["A"])
        no = C.parse_int(no_raw)
        kind = C.normalize_kind(cells["C"], loc, "C")
        title = C.clean_str(cells["M"], loc, "M")
        app_no = C.code_text(cells["F"], loc, "F")
        status_raw = C.clean_str(cells["D"])

        if title is None and app_no is None and status_raw is None:
            loc.review("PLACEHOLDER_ROW", "A", f"{kind or '구분 없음'} NO {C.display(cells['A'])}",
                       "필요하면 특허 화면에서 새로 등록하세요")
            placeholders.append({"kind": kind, "no": no, "_row": rown})
            continue
        if no is None:
            loc.review("BAD_NUMBER", "A", cells["A"], "NO 를 입력하세요")
            continue
        if kind is None:
            loc.review("UNKNOWN_KIND", "C", None, "특허")
            kind = "특허"

        dup_seq = seq[(kind, no)]
        seq[(kind, no)] += 1
        if dup_seq:
            loc.review("DUP_NO", "A", f"{kind} NO {no}", f"{kind} #{no}-{dup_seq}")

        order += 1
        status = C.normalize_status(status_raw, loc, "D", known["statuses"])
        filed_date, filed_raw = C.parse_date(cells["E"], loc, "E")
        reg_date, reg_raw = C.parse_date(cells["G"], loc, "G")
        abandon_date, _ = C.parse_date(cells["Y"], loc, "Y")
        applicants = C.unify_company(C.clean_str(cells["I"], loc, "I"), loc, "I")
        agent_name = agents.normalize(cells["J"], loc, "J")
        p: dict[str, Any] = {
            "kind": kind, "no": no, "dup_seq": dup_seq,
            "mgmt_no": C.clean_str(cells["B"], loc, "B"),
            "status": status,
            "filed_date": filed_date,
            "app_no": app_no,
            "reg_date": reg_date,
            "reg_date_raw": reg_raw,
            "reg_no": C.code_text(cells["H"], loc, "H"),
            "applicants": applicants,
            "agent_name": agent_name,
            "country": C.normalize_country(cells["K"], loc, "K", known["countries"]),
            "inventors_raw": C.clean_str(cells["L"], loc, "L"),
            "title": title,
            "family_raw": C.clean_str(cells["N"], loc, "N"),
            "equipment": C.clean_str(cells["O"], loc, "O"),
            "remark": C.clean_str(cells["P"], loc, "P"),
            "business_unit": C.clean_str(cells["Q"], loc, "Q"),
            "reg_cost_override": None,
            "override_note": None,
            "abandon_date": abandon_date,
            "sheet_order": order,
            "source_row": rown,
            "_row": rown,
            "_sheet": sheet,
            "_id": C.parse_int(_cell(rv, extra["_id"])) if "_id" in extra else None,
            "_ver": C.parse_int(_cell(rv, extra["_ver"])) if "_ver" in extra else None,
        }
        if filed_raw:
            p["remark"] = (p["remark"] + " / " if p["remark"] else "") + f"출원일 원문: {filed_raw}"
        if no_marker:
            loc.auto("MARKER", "A", no_marker, no)

        # S 열: 수식이 아닌 값만 override
        s_formula = rf[18]
        if s_formula is not None and not is_formula(s_formula) and not is_blank(s_formula):
            p["reg_cost_override"] = C.money(cells["S"] if cells["S"] is not None else s_formula, loc, "S")
            p["override_note"] = OVERRIDE_NOTE

        # 포상
        rewards = []
        for rtype, ca, cp in (("APP", "T", "U"), ("REG", "V", "W")):
            rec = C.parse_reward(cells[ca], cells[cp], rtype, loc, ca, cp, REWARD_UNIT)
            if rec is not None:
                rewards.append(rec)
        p["rewards"] = rewards

        # 발명자
        inv = _parse_inventors(p["inventors_raw"])
        p["_inventors"] = inv
        for name, _role, tok in inv:
            if C.suspicious_inventor(name):
                loc.review("INVENTOR_TOKEN", "L", tok, "구분자(쉼표)를 넣어 이름을 나누세요")

        # 원천특허 '292번'
        if p["family_raw"]:
            p["_family_no"] = C.parse_int(p["family_raw"])

        raw = {L: C.json_value(cells[L]) for L in MASTER_LETTERS if cells[L] is not None}
        if is_formula(s_formula):
            raw["S_formula"] = s_formula
        p["raw_json"] = json.dumps(raw, ensure_ascii=False)
        st.patents.append(p)

    # 수식 계산값이 저장되지 않은 파일(openpyxl 로 만든 파일 등)은 None
    st.meta.setdefault("checksums", {}).update({
        "master_r_total": int(round(r_total)) if r_cached else None,
        "master_s_total": int(round(s_total)) if s_cached else None,
    })
    st.meta["placeholders"] = placeholders


# ───────────────────────── 결제현황 원장 ─────────────────────────
def _parse_ledgers(wbv, wbf, st: Staging, sink: C.IssueSink, agents: C.AgentNames) -> None:
    for code, prefix in (("APP", SHEET_APP_LEDGER_PREFIX), ("REG", SHEET_REG_LEDGER_PREFIX)):
        try:
            wsv = find_sheet(wbv, prefix)
            wsf = find_sheet(wbf, prefix)
        except KeyError:
            sink.add("SKIPPED_ROW", C.REVIEW, entity="ledger_entry", sheet=prefix, raw=f"'{prefix}…' 시트 없음")
            continue
        _parse_ledger_sheet(code, wsv, wsf, st, sink, agents)


def _parse_ledger_sheet(code: str, wsv, wsf, st: Staging, sink: C.IssueSink, agents: C.AgentNames) -> None:
    sheet = wsv.title
    vals = _rows(wsv, 1)
    forms = _rows(wsf, 1)
    header = vals[LEDGER_HEADER_ROW - 1] if vals else ()
    extra = _extra_cols(header)
    skipped: list[int] = []
    for i in range(LEDGER_FIRST_DATA_ROW - 1, len(vals)):
        rown = i + 1
        rv = tuple(vals[i]) + (None,) * 20
        rf = (tuple(forms[i]) if i < len(forms) else ()) + (None,) * 20
        cells = {L: rv[j] for j, L in enumerate(LEDGER_LETTERS)}
        fcells = {L: rf[j] for j, L in enumerate(LEDGER_LETTERS)}
        if all(is_blank(cells[L]) and (fcells[L] is None or is_blank(fcells[L])) for L in LEDGER_LETTERS):
            continue
        # 합계(K)·부가세(H) 수식만 있고 나머지가 빈 행 (예: K='=SUM(G,I,J)'=0) → 가져오지 않음
        if all(is_blank(cells[L]) for L in LEDGER_LETTERS if L not in "HK") and \
                all(cells[L] in (None, 0) or is_blank(cells[L]) for L in "HK"):
            skipped.append(rown)
            continue
        loc = sink.at("ledger_entry", sheet, rown)
        markers = []
        mcells = {}
        for L in ("B", "C", "D", "E"):
            v, m = C.strip_markers(cells[L])
            mcells[L] = v
            if m:
                markers.append(f"{L}:{m}")
                loc.auto("MARKER", L, m, v)

        def amount(L: str) -> int | None:
            v = cells[L]
            if v is None and is_formula(fcells[L]):
                return None
            return C.money(v, loc, L)

        fee = amount("G")
        vat = amount("H")
        off = amount("I")
        remit = amount("J")
        if vat is None and is_formula(fcells["H"]) and fee is not None:
            vat = int(round(fee * 0.1))
            loc.auto("VAT_COMPUTED", "H", fcells["H"], vat)
        parts = [x for x in (fee, off, remit) if x is not None]
        total = amount("K")
        if total is None and is_formula(fcells["K"]):
            total = sum(parts) if parts else None
            if total is not None:
                loc.auto("TOTAL_COMPUTED", "K", fcells["K"], total)
        total_only = not parts and total is not None
        if parts and total is not None and total != sum(parts):
            loc.review("TOTAL_MISMATCH", "K", total, f"G+I+J = {sum(parts):,}")
        if total is None and not parts:
            loc.auto("LEDGER_EMPTY", "K", None, 0)

        written, w_raw = C.parse_date(cells["A"], loc, "A")
        paid, _ = C.parse_date(cells["L"], loc, "L")
        inv_d, _ = C.parse_date(cells["M"], loc, "M")
        rcpt, _ = C.parse_date(cells["N"], loc, "N")
        note = C.clean_str(cells["O"], loc, "O")
        if w_raw:
            note = (note + " / " if note else "") + f"작성일 원문: {w_raw}"
        no = C.parse_int(mcells["B"])
        if no is None and not is_blank(mcells["B"]):
            loc.review("BAD_NUMBER", "B", mcells["B"])
        e: dict[str, Any] = {
            "ledger": code,
            "written_date": written,
            "no": no,
            "kind": C.normalize_kind(mcells["D"], loc, "D"),
            "agent_text": agents.normalize(mcells["C"], loc, "C"),
            "status_at": C.normalize_status(mcells["E"], loc, "E"),
            "content": C.clean_str(cells["F"], loc, "F"),
            "fee": fee, "vat": vat, "official_fee": off, "remit_fee": remit,
            "total": total, "total_only": total_only,
            "paid_date": paid, "invoice_date": inv_d, "receipt_date": rcpt,
            "note": note,
            "markers": ", ".join(markers) or None,
            "source_row": rown,
            "_row": rown, "_sheet": sheet,
            "_id": C.parse_int(_cell(rv, extra["_id"])) if "_id" in extra else None,
            "_ver": C.parse_int(_cell(rv, extra["_ver"])) if "_ver" in extra else None,
        }
        raw = {L: C.json_value(cells[L]) for L in LEDGER_LETTERS if cells[L] is not None}
        for L in ("H", "K"):
            if is_formula(fcells[L]):
                raw[f"{L}_formula"] = fcells[L]
        e["raw_json"] = json.dumps(raw, ensure_ascii=False)
        st.ledger.append(e)
    if skipped:
        sink.add("SKIPPED_ROW", C.AUTO, entity="ledger_entry", sheet=sheet, row=skipped[0], col="K",
                 raw=f"수식만 있는 빈 행 {len(skipped)}개 (행 {skipped[0]}~{skipped[-1]})", suggested="가져오지 않음")


# ───────────────────────── 업체연락처 ─────────────────────────
AGENT_FIELDS = ("phone", "fax", "homepage", "contact_name", "contact_title", "contact_dept",
                "direct_phone", "mobile", "email", "address", "note")


def _parse_agents(wb, st: Staging, sink: C.IssueSink, agents: C.AgentNames) -> None:
    """업체연락처 + 마스터/원장/설정에 나온 대리인 이름 → agent 목록.

    원본은 A열이 일련번호이고 사무소명이 G열(부서)에 있다. 합성 픽스처처럼 A열이 이름이면 A열을 쓴다.
    한 사무소에 담당자가 여러 명이면 첫 담당자만 넣고 나머지는 AGENT_MULTI_CONTACT 로 남긴다.
    """
    for name in (AGENT_GIRO, AGENT_MARKPRO):
        agents.register(name)
    by_key: dict[str, dict[str, Any]] = {}
    for key, name in agents.canonical.items():
        by_key[key] = {"name": name, "aliases": []}

    try:
        ws = find_sheet(wb, SHEET_AGENTS)
        rows = _rows(ws, AGENTS_FIRST_DATA_ROW, max_col=12)
    except KeyError:
        ws, rows = None, []
    sheet = ws.title if ws is not None else SHEET_AGENTS
    core_index = {C.office_core(v["name"]): k for k, v in by_key.items()}
    filled: set[str] = set()
    for off, row in enumerate(rows):
        rown = AGENTS_FIRST_DATA_ROW + off
        row = tuple(row) + (None,) * 12
        if all(is_blank(c) for c in row):
            continue
        loc = sink.at("agent", sheet, rown)
        a_val = row[0]
        office_from_g = isinstance(a_val, (int, float)) or C.parse_int(a_val) is not None or is_blank(a_val)
        office = C.clean_str(row[6] if office_from_g else a_val, loc, "G" if office_from_g else "A")
        if not office:
            continue
        vals = {f: C.clean_str(row[j + 1], loc, "BCDEFGHIJKL"[j]) for j, f in enumerate(AGENT_FIELDS)}
        if office_from_g:
            vals["contact_dept"] = None
        k = C.agent_key(office)
        if k not in by_key:
            k2 = core_index.get(C.office_core(office))
            if k2 is not None:
                k = k2
            else:
                by_key[k] = {"name": office, "aliases": []}
                core_index[C.office_core(office)] = k
        rec = by_key[k]
        if office != rec["name"] and office not in rec["aliases"]:
            rec["aliases"].append(office)
        if k in filled:
            extra = " ".join(x for x in (vals.get("contact_name"), vals.get("contact_title")) if x)
            r = sink.add("AGENT_MULTI_CONTACT", C.REVIEW, entity="agent", sheet=sheet, row=rown, col="E",
                         raw=f"{rec['name']}: {extra or '(이름 없음)'}" + (f" — {vals['note']}" if vals.get("note") else ""),
                         suggested=f"업체연락처 {rown}행 참고")
            r["_key"] = ("agent", rec["name"])
            continue
        filled.add(k)
        for f, v in vals.items():
            if v is not None:
                rec[f] = v
        rec["_row"] = rown
    for rec in by_key.values():
        rec["aliases"] = rec["aliases"] or None
        st.agents.append(rec)


# ───────────────────────── 대사 ─────────────────────────
def _parse_reconcile(wb, st: Staging, sink: C.IssueSink) -> None:
    """대사 시트 B(장부) → reconcile_book. 'X권'/'X권(등록)' → (X,'등록'), '출원중'/'X 출원중' → (X,'출원중')."""
    try:
        ws = find_sheet(wb, SHEET_RECONCILE)
    except KeyError:
        return
    last_kind = None
    seen: set[tuple[str, str]] = set()
    for off, row in enumerate(_rows(ws, 1, max_col=4)):
        rown = off + 1
        label = C.clean_str(_cell(row, 0))
        if not label:
            continue
        compact = label.replace(" ", "")
        kind = next((k for k in C.KINDS if compact.startswith(k)), None)
        scope = None
        if "출원중" in compact:
            scope = "출원중"
            kind = kind or last_kind
        elif kind and ("권" in compact or "등록" in compact):
            scope = "등록"
        if kind and scope is None:
            continue
        if scope is None:
            continue
        if kind is None:
            sink.add("RECONCILE_UNKNOWN", C.REVIEW, entity="reconcile_book", sheet=ws.title, row=rown, col="A",
                     raw=label)
            continue
        last_kind = kind
        if (kind, scope) in seen:
            continue
        seen.add((kind, scope))
        book = _cell(row, 1)
        sysv = _cell(row, 2)
        st.reconcile.append({
            "kind": kind, "scope": scope,
            "book_amount": C.money(book),
            "system_amount": C.money(sysv) if isinstance(sysv, (int, float)) else None,
            "_row": rown,
        })


# ───────────────────────── 교차 점검 ─────────────────────────
def _post_checks(st: Staging, sink: C.IssueSink) -> None:
    master_sheet = st.patents[0]["_sheet"] if st.patents else SHEET_MASTER
    keys = {(p["kind"], p["no"]) for p in st.patents}
    primary = {(p["kind"], p["no"]): p for p in st.patents if p["dup_seq"] == 0}

    # 관리번호 중복
    mg: dict[str, list[dict]] = defaultdict(list)
    for p in st.patents:
        if p["mgmt_no"]:
            mg[p["mgmt_no"]].append(p)
    for m, ps in mg.items():
        if len(ps) > 1:
            for p in ps[1:]:
                sink.at("patent", p["_sheet"], p["_row"]).review(
                    "DUP_MGMT_NO", "B", m, "같은 관리번호: " + ", ".join(f"{q['kind']} #{q['no']}" for q in ps))

    # 원천특허 · 기준일
    for p in st.patents:
        loc = sink.at("patent", p["_sheet"], p["_row"])
        fam = p.get("_family_no")
        if p["family_raw"] and (fam is None or (p["kind"], fam) not in keys):
            loc.review("FAMILY_NOT_FOUND", "N", p["family_raw"])
        if p["status"] == "등록":
            if p["reg_date"] is None:
                raw = "등록일 누락" + (f" (원문: {p['reg_date_raw']})" if p["reg_date_raw"] else "")
                loc.review("MISSING_BASE_DATE", "G", raw)
            if p["filed_date"] is None:
                loc.review("MISSING_BASE_DATE", "E", "출원일 누락")

    # 원장 연결 · 상태 불일치
    mismatch: dict[tuple, list[dict]] = defaultdict(list)
    for e in st.ledger:
        k = (e["kind"], e["no"])
        if e["kind"] is None or e["no"] is None or k not in keys:
            sink.at("ledger_entry", e["_sheet"], e["_row"]).review(
                "LEDGER_ORPHAN", "B", f"{e['kind'] or '권리 없음'} NO {e['no'] if e['no'] is not None else '없음'}",
                "NO·권리를 확인하세요")
            continue
        if e["ledger"] == "REG":
            p = primary.get(k)
            if p is not None and p["reg_cost_override"] is None and e["status_at"] != p["status"]:
                mismatch[k].append(e)
    for k, es in mismatch.items():
        p = primary[k]
        by_status = Counter(e["status_at"] or "(빈칸)" for e in es)
        amt = sum(e["total"] or 0 for e in es)
        loc = sink.at("patent", master_sheet, p["_row"])
        # 금액 0원(빈 원장 행)뿐이면 비용에 영향이 없으므로 검토 목록에 올리지 않고 기록만 남긴다
        record = loc.review if amt else loc.auto
        record(
            "LEDGER_STATUS_MISMATCH", "S",
            f"등록 원장 {len(es)}건(" + ", ".join(f"{s} {n}" for s, n in by_status.items()) + f") {amt:,}원",
            f"현재 상태 '{p['status'] or '빈칸'}' → 등록비용 합계에서 제외")

    # 발명자 비슷한 이름
    names = {name for p in st.patents for name, _r, _t in p.get("_inventors", [])}
    groups: dict[str, set[str]] = defaultdict(set)
    for n in names:
        groups[C.person_key(n)].add(n)
    for g in groups.values():
        if len(g) > 1:
            ordered = sorted(g)
            r = sink.add("NEAR_DUP_PERSON", C.REVIEW, entity="person", raw=" / ".join(ordered),
                         suggested=f"'{ordered[0]}'(으)로 병합")
            r["_key"] = ("person", ordered[0])


def _checksums(st: Staging) -> dict[str, Any]:
    app = [e for e in st.ledger if e["ledger"] == "APP"]
    reg = [e for e in st.ledger if e["ledger"] == "REG"]
    return {
        "patent_count": len(st.patents),
        "placeholder_count": len(st.meta.get("placeholders", [])),
        "app_rows": len(app),
        "reg_rows": len(reg),
        "app_total": sum(e["total"] or 0 for e in app),
        "reg_total": sum(e["total"] or 0 for e in reg),
        "total_only": {"APP": sum(1 for e in app if e["total_only"]), "REG": sum(1 for e in reg if e["total_only"])},
        "override_count": sum(1 for p in st.patents if p["reg_cost_override"] is not None),
        "override_total": sum(p["reg_cost_override"] or 0 for p in st.patents),
        "status_counts": dict(Counter(p["status"] or "(빈칸)" for p in st.patents)),
        "country_counts": dict(Counter(p["country"] or "(빈칸)" for p in st.patents)),
        "kind_counts": dict(Counter(p["kind"] for p in st.patents)),
        "agent_count": len(st.agents),
    }


def preview_summary(st: Staging) -> dict[str, Any]:
    """미리보기 화면용 요약 (JSON 직렬화 가능)."""
    by_rule: dict[tuple[str, str], int] = Counter((i["rule_code"], i["severity"]) for i in st.issues)
    rules = [{"rule_code": r, "severity": s, "count": n,
              "label": C.RULE_LABELS.get(r, (r, ""))[0], "help": C.RULE_LABELS.get(r, ("", ""))[1]}
             for (r, s), n in sorted(by_rule.items(), key=lambda x: (x[0][1] != C.REVIEW, -x[1]))]
    return {
        "filename": st.meta.get("filename"),
        "sha256": st.meta.get("sha256"),
        "sheet_names": st.meta.get("sheet_names"),
        "checksums": st.meta.get("checksums", {}),
        "counts": {
            "patents": len(st.patents),
            "placeholders": len(st.meta.get("placeholders", [])),
            "ledger_app": sum(1 for e in st.ledger if e["ledger"] == "APP"),
            "ledger_reg": sum(1 for e in st.ledger if e["ledger"] == "REG"),
            "agents": len(st.agents),
            "rewards": sum(len(p["rewards"]) for p in st.patents),
            "persons": len({n for p in st.patents for n, _r, _t in p.get("_inventors", [])}),
            "reconcile": len(st.reconcile),
            "settings": len(st.settings),
        },
        "issues": {
            "auto_fixed": sum(1 for i in st.issues if i["severity"] == C.AUTO),
            "review": sum(1 for i in st.issues if i["severity"] == C.REVIEW),
            "by_rule": rules,
        },
    }


# ═══════════════════════════════ DB 반영 ═══════════════════════════════
# 교체(replace) 시 지우는 데이터 테이블 (자식 → 부모 순)
DATA_TABLES = ("patent_inventor", "reward", "attachment", "deadline_ack", "ledger_entry", "data_issue",
               "patent", "person", "agent", "reconcile_book")

_RULE_BASE = {"등록일": "REG", "출원일": "FILE"}


def has_data(session: Session) -> bool:
    from app.models import Patent
    return (session.scalar(select(func.count()).select_from(Patent)) or 0) > 0


def apply_initial(session: Session, staging: Staging, batch_id: int, *, replace: bool = False,
                  backup: bool = True) -> dict[str, Any]:
    """빈 DB 에 최초 이관 (patent/ledger/agent/reward/inventor/issue/reconcile_book/설정 목록).

    단일 트랜잭션(커밋은 호출자), audit batch_id 기록. 반환: {'patents': n, 'ledger': n, ...} 건수.

    - DB 에 특허가 있으면 ImportRefused. replace=True 면 자동 백업(pre_import) 후 데이터 테이블을 비운다.
    """
    from app.models import (
        Agent, AnnuityRule, CodeBusinessUnit, CodeStatus, Country, DataIssue, ImportBatch, LedgerEntry, Patent,
        PatentInventor, Person, ReconcileBook, Reward,
    )
    from app.services import audit

    pre_backup_path = None
    replaced = False
    if has_data(session):
        if not replace:
            raise ImportRefused("이미 특허 데이터가 있습니다. 전체를 교체하려면 '기존 데이터 교체'를 선택하세요.")
        if backup:
            pre_backup_path = _pre_import_backup()
        for t in DATA_TABLES:
            session.execute(text(f"DELETE FROM {t}"))
        session.flush()
        replaced = True

    # ── 설정 목록 (중복 없이 추가) ──
    added_codes = 0
    for s in staging.settings:
        lst, val = s["list"], s.get("value")
        if lst == "statuses" and session.get(CodeStatus, val) is None:
            mx = session.scalar(select(func.max(CodeStatus.sort))) or 0
            session.add(CodeStatus(name=val, color="#6b7280", sort=mx + 1))
            added_codes += 1
        elif lst == "countries" and session.get(Country, val) is None:
            mx = session.scalar(select(func.max(Country.sort))) or 0
            session.add(Country(code=val, sort=mx + 1))
            added_codes += 1
        elif lst == "business_units" and session.get(CodeBusinessUnit, val) is None:
            mx = session.scalar(select(func.max(CodeBusinessUnit.sort))) or 0
            session.add(CodeBusinessUnit(name=val, sort=mx + 1))
            added_codes += 1
        session.flush()
    added_rules = 0
    for s in staging.settings:
        if s["list"] != "annuity_rule":
            continue
        country = s["country"]
        if country.startswith("상표") or country == "국가":
            continue   # 상표 갱신 규칙은 시드에 있음
        if session.scalar(select(func.count()).select_from(AnnuityRule).where(AnnuityRule.country == country)):
            continue
        rule_txt = s.get("rule") or ""
        base = _RULE_BASE.get(s.get("base") or "", "REG")
        if "해당없음" in rule_txt or s.get("base") in (None, "-"):
            rule, start, months = "NONE", None, None
        elif "3.5" in rule_txt:
            rule, start, months = "US_MAINT", None, "[42, 90, 138]"
        else:
            m = re.search(r"(\d+)\s*년차", rule_txt)
            rule, start, months = "YEARLY", int(m.group(1)) if m else None, None
        session.add(AnnuityRule(country=country, kind=None, base=base, rule=rule, start_year=start,
                                months_json=months, accuracy_note=f"엑셀 설정: {rule_txt} ({s.get('accuracy') or '-'})",
                                active=True))
        added_rules += 1

    # ── 대리인 ──
    agent_ids: dict[str, int] = {}
    existing = {C.agent_key(a.name): a for a in session.scalars(select(Agent))}
    for rec in staging.agents:
        k = C.agent_key(rec["name"])
        a = existing.get(k)
        if a is None:
            a = Agent(name=rec["name"])
            session.add(a)
            existing[k] = a
        for f in AGENT_FIELDS:
            if rec.get(f) is not None and getattr(a, f) in (None, ""):
                setattr(a, f, rec[f])
        if rec.get("aliases"):
            a.aliases = sorted(set((a.aliases or []) + rec["aliases"]))
    session.flush()
    for k, a in existing.items():
        agent_ids[k] = a.id

    def agent_id(name: str | None) -> int | None:
        return agent_ids.get(C.agent_key(name)) if name else None

    # ── 특허 ──
    patent_cols = {c.key for c in Patent.__table__.columns} - {"id", "version", "created_at", "updated_at",
                                                               "deleted_at", "agent_id", "family_parent_id"}
    by_key: dict[tuple, Patent] = {}
    by_row: dict[tuple[str, int], int] = {}
    pobjs: list[tuple[dict, Patent]] = []
    for p in staging.patents:
        obj = Patent(**{c: p.get(c) for c in patent_cols}, agent_id=agent_id(p.get("agent_name")))
        session.add(obj)
        pobjs.append((p, obj))
    session.flush()
    for p, obj in pobjs:
        by_key[(obj.kind, obj.no, obj.dup_seq)] = obj
        by_row[(p["_sheet"], p["_row"])] = obj.id
    for p, obj in pobjs:
        fam = p.get("_family_no")
        if fam is not None:
            parent = by_key.get((obj.kind, fam, 0))
            if parent is not None and parent.id != obj.id:
                obj.family_parent_id = parent.id

    # ── 발명자·포상 ──
    persons: dict[str, Person] = {}
    n_links = n_rewards = 0
    for p, _obj in pobjs:
        for name, _role, _tok in p.get("_inventors", []):
            if name not in persons:
                persons[name] = Person(name=name)
                session.add(persons[name])
    session.flush()
    for p, obj in pobjs:
        seen_pid: set[int] = set()
        for ordn, (name, role, tok) in enumerate(p.get("_inventors", [])):
            per = persons[name]
            if per.id in seen_pid:
                continue
            seen_pid.add(per.id)
            session.add(PatentInventor(patent_id=obj.id, person_id=per.id, role=role, ord=ordn, raw_token=tok))
            n_links += 1
        for r in p.get("rewards", []):
            session.add(Reward(patent_id=obj.id, type=r["type"], person_id=None, status=r["status"],
                               amount=r["amount"], paid_date=r["paid_date"], paid_raw=r["paid_raw"], note=r.get("note")))
            n_rewards += 1
    session.flush()

    # ── 원장 ──
    ledger_cols = {c.key for c in LedgerEntry.__table__.columns} - {"id", "version", "created_at", "updated_at",
                                                                    "deleted_at", "agent_id", "patent_id"}
    lrow: dict[tuple[str, int], LedgerEntry] = {}
    for e in staging.ledger:
        pat = by_key.get((e["kind"], e["no"], 0)) if e["no"] is not None else None
        obj = LedgerEntry(**{c: e.get(c) for c in ledger_cols}, agent_id=agent_id(e.get("agent_text")),
                          patent_id=pat.id if pat is not None else None)
        session.add(obj)
        lrow[(e["_sheet"], e["_row"])] = obj
    session.flush()

    # ── 대사 장부 ──
    for r in staging.reconcile:
        row = session.get(ReconcileBook, (r["kind"], r["scope"]))
        if row is None:
            session.add(ReconcileBook(kind=r["kind"], scope=r["scope"], book_amount=r["book_amount"]))
        else:
            row.book_amount = r["book_amount"]

    # ── 점검 이슈 ──
    person_ids = {n: per.id for n, per in persons.items()}
    n_auto = n_review = 0
    for i in staging.issues:
        eid = None
        key = i.get("_key")
        if i["entity"] == "patent":
            eid = by_row.get((i["sheet"], i["row"]))
        elif i["entity"] == "ledger_entry":
            le = lrow.get((i["sheet"], i["row"]))
            eid = le.id if le is not None else None
        elif key and key[0] == "agent":
            eid = agent_id(key[1])
        elif key and key[0] == "person":
            eid = person_ids.get(key[1])
        session.add(DataIssue(batch_id=batch_id, entity=i["entity"], entity_id=eid, sheet=i["sheet"], row=i["row"],
                              col=i["col"], rule_code=i["rule_code"], severity=i["severity"],
                              raw_value=i["raw_value"], suggested=i["suggested"]))
        if i["severity"] == C.AUTO:
            n_auto += 1
        else:
            n_review += 1
    session.flush()

    summary: dict[str, Any] = {
        "patents": len(pobjs),
        "placeholders": len(staging.meta.get("placeholders", [])),
        "ledger": len(lrow),
        "ledger_app": sum(1 for e in staging.ledger if e["ledger"] == "APP"),
        "ledger_reg": sum(1 for e in staging.ledger if e["ledger"] == "REG"),
        "agents": len(staging.agents),
        "persons": len(persons),
        "patent_inventors": n_links,
        "rewards": n_rewards,
        "reconcile_book": len(staging.reconcile),
        "codes_added": added_codes,
        "annuity_rules_added": added_rules,
        "issues_auto_fixed": n_auto,
        "issues_review": n_review,
        "replaced": replaced,
    }
    if pre_backup_path:
        summary["pre_backup_path"] = pre_backup_path
    batch = session.get(ImportBatch, batch_id)
    if batch is not None and pre_backup_path:
        batch.pre_backup_path = pre_backup_path
    audit.log(session, "import_batch", batch_id, "import", new=summary, batch_id=batch_id)
    session.flush()
    return summary


def _pre_import_backup() -> str | None:
    """교체 전 자동 백업. 백업 기능이 아직 없으면(NotImplementedError) 경고만 남기고 진행."""
    from app.services.backup import run_backup
    try:
        res = run_backup("pre_import")
    except NotImplementedError:
        log.warning("백업 기능 미구현 — 교체 전 백업 없이 진행")
        return None
    if res.get("status") != "ok":
        raise ImportRefused(f"교체 전 자동 백업에 실패해 중단했습니다: {res.get('message') or ''}")
    return res.get("path")
