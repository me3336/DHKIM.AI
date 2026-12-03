"""DB → 엑셀 내보내기 (DESIGN §6) — 담당: WP7.

- 원본과 유사한 서식(헤더 색, 열너비, 틀 고정, 섹션별 합계행, 상태 색), 원본 시트명 그대로
  (등록 원장 시트는 끝 공백 포함).
- 특허현황 R/S 는 원본과 같은 SUMIFS 수식, reg_cost_override 행만 S 에 값. 원장 K 는 =SUM(G,I,J)
  (total_only 행이나 합계가 G+I+J 와 다른 행은 값).
- 숨김 시트 `_meta`(export_id, 생성시각, 역할, 스키마 버전), 숨김 열 `_id`, `_ver`(특허현황·원장).
- export_log 에 스냅샷(gzip JSON: 특허·원장 비교 필드값, id 키) 저장 → 재업로드 3-way diff 기준.
- 사용자 텍스트 셀은 모두 common.safe_cell 로 수식 주입을 막는다(의도한 수식만 직접 기록).
- 역할: admin = 전체 / finance = 업체연락처 개인연락처(직통·핸드폰·이메일) 제외 /
  viewer = 원장 시트·비용·포상금액·개인연락처·대사 금액 제외.

importer.parse_workbook(export_full(...)) 은 DB 와 같은 값을 돌려줘야 한다(왕복 보장, tests/test_wp7_*).
"""
from __future__ import annotations

import gzip
import io
import json
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import IO, Any, Iterable

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.utils.cell import coordinate_to_tuple
from sqlalchemy import select, text
from sqlalchemy.orm import Session, selectinload

from app.excel import cleaning as C
from app.excel.common import safe_cell
from app.excel.layout import (
    APP_LEDGER_SHEET_NAME, LEDGER_COLUMNS, MASTER_COLUMNS, REG_LEDGER_SHEET_NAME, SHEET_AGENTS,
    SHEET_DEADLINE, SHEET_LIST, SHEET_MASTER, SHEET_RECONCILE, SHEET_SEND_LIST, SHEET_SETTINGS,
)

SNAPSHOT_VERSION = 1
META_SHEET = "_meta"
REWARD_UNIT = 10_000
SECTION_KINDS = ("특허", "실용신안", "상표", "디자인")   # 원본 섹션 순서

# ───────── 비교(diff)·스냅샷 대상 필드 ─────────
PATENT_FIELDS: tuple[str, ...] = (
    "kind", "no", "mgmt_no", "status", "filed_date", "app_no", "reg_date", "reg_date_raw", "reg_no",
    "applicants", "agent_name", "country", "inventors_raw", "title", "family_raw", "equipment", "remark",
    "business_unit", "reg_cost_override", "abandon_date",
)
REWARD_PARTS = ("status", "amount", "paid_date", "paid_raw")
REWARD_FIELDS: tuple[str, ...] = tuple(f"reward_{t}_{p}" for t in ("app", "reg") for p in REWARD_PARTS)
PATENT_ALL_FIELDS = PATENT_FIELDS + REWARD_FIELDS
LEDGER_FIELDS: tuple[str, ...] = (
    "ledger", "written_date", "no", "kind", "agent_text", "status_at", "content", "fee", "vat",
    "official_fee", "remit_fee", "total", "total_only", "paid_date", "invoice_date", "receipt_date", "note",
)
DATE_FIELDS = frozenset({"filed_date", "reg_date", "abandon_date", "written_date", "paid_date", "invoice_date",
                         "receipt_date", "reward_app_paid_date", "reward_reg_paid_date"})
INT_FIELDS = frozenset({"no", "reg_cost_override", "fee", "vat", "official_fee", "remit_fee", "total",
                        "reward_app_amount", "reward_reg_amount"})
BOOL_FIELDS = frozenset({"total_only"})

FIELD_LABELS: dict[str, str] = {
    **{f: h for _L, (h, f) in MASTER_COLUMNS.items() if f},
    **{f: h for _L, (h, f) in LEDGER_COLUMNS.items()},
    "reg_date_raw": "등록일자(원문)", "reg_cost_override": "등록비용(직접입력)", "ledger": "원장",
    "total_only": "합계만", "kind": "구분", "no": "NO", "status": "상태", "note": "비고",
    "reward_app_status": "출원포상", "reward_app_amount": "출원포상 금액(원)",
    "reward_app_paid_date": "지급일(출원)", "reward_app_paid_raw": "지급일(출원) 원문",
    "reward_reg_status": "등록포상", "reward_reg_amount": "등록포상 금액(원)",
    "reward_reg_paid_date": "지급일(등록)", "reward_reg_paid_raw": "지급일(등록) 원문",
}

# ───────── 서식 ─────────
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
F_HEAD = PatternFill("solid", fgColor="DDEBF7")
F_GROUP = PatternFill("solid", fgColor="BDD7EE")
F_TITLE = PatternFill("solid", fgColor="1F4E78")
F_SUM = PatternFill("solid", fgColor="FFF2CC")
BOLD = Font(bold=True)
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
DATE_FMT = "yyyy-mm-dd"
WON_FMT = "#,##0"

MASTER_GROUPS = {"A": ("기본정보", "D"), "E": ("출원", "F"), "G": ("등록", "H"), "I": ("관계", "L"),
                 "M": ("내용", "Q"), "R": ("비용", "S"), "T": ("포상", "W"), "X": ("기간", "Y")}
MASTER_WIDTHS = {"A": 6, "B": 11, "C": 8, "D": 7, "E": 11, "F": 18, "G": 11, "H": 16, "I": 14, "J": 13, "K": 7,
                 "L": 24, "M": 32, "N": 8, "O": 9, "P": 12, "Q": 9, "R": 13, "S": 13, "T": 8, "U": 11, "V": 8,
                 "W": 11, "X": 11, "Y": 11}
LEDGER_WIDTHS = (11, 6, 13, 8, 6, 28, 11, 10, 12, 10, 13, 11, 11, 11, 16)
MASTER_ID_COL, MASTER_VER_COL = "Z", "AA"
LEDGER_ID_COL, LEDGER_VER_COL = "P", "Q"
AGENT_PERSONAL = ("direct_phone", "mobile", "email")


# ═══════════════════════════════ 값 정규화 (diff 와 공유) ═══════════════════════════════
def norm_value(v: Any) -> Any:
    """비교·스냅샷용 정규화: 빈 문자열→None, 날짜→ISO, 정수형 float→int, 문자열은 공백 정리."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float):
        return int(v) if v.is_integer() else v
    if isinstance(v, str):
        return C.clean_str(v)
    return v


def _get(obj: Any, key: str) -> Any:
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


def reward_summary(rewards: Iterable[Any], rtype: str) -> tuple[dict[str, Any], int]:
    """특허 1건의 포상(Reward 객체 또는 staging dict) 중 rtype('APP'|'REG') 을 엑셀 1칸 값으로 요약.

    반환: ({status, amount, paid_date, paid_raw}, 해당 type 행 수). 여러 행(사람별 포상)이면
    status 는 '지급' 우선, amount 는 합계, 지급일은 가장 늦은 날짜.
    """
    rows = [r for r in rewards if _get(r, "type") == rtype]
    out: dict[str, Any] = {"status": None, "amount": None, "paid_date": None, "paid_raw": None}
    if not rows:
        return out, 0
    if len(rows) == 1:
        r = rows[0]
        return {p: _get(r, p) for p in REWARD_PARTS}, 1
    statuses = [_get(r, "status") for r in rows]
    for s in ("지급", "미정", "거절", "무"):
        if s in statuses:
            out["status"] = s
            break
    amounts = [_get(r, "amount") for r in rows if _get(r, "amount") is not None]
    out["amount"] = sum(amounts) if amounts else None
    dates = [_get(r, "paid_date") for r in rows if _get(r, "paid_date") is not None]
    out["paid_date"] = max(dates) if dates else None
    raws = [_get(r, "paid_raw") for r in rows if _get(r, "paid_raw")]
    out["paid_raw"] = raws[0] if raws else None
    return out, len(rows)


def patent_record(p: Any, rewards: Iterable[Any] | None = None) -> dict[str, Any]:
    """특허(Patent 또는 staging dict) → 비교 필드 dict (정규화 값)."""
    rec = {f: norm_value(_get(p, f)) for f in PATENT_FIELDS}
    rws = list(rewards if rewards is not None else (_get(p, "rewards") or []))
    for t, code in (("app", "APP"), ("reg", "REG")):
        summ, _n = reward_summary(rws, code)
        for part in REWARD_PARTS:
            rec[f"reward_{t}_{part}"] = norm_value(summ[part])
    return rec


def ledger_record(e: Any) -> dict[str, Any]:
    """원장(LedgerEntry 또는 staging dict) → 비교 필드 dict."""
    rec = {f: norm_value(_get(e, f)) for f in LEDGER_FIELDS}
    rec["total_only"] = bool(rec["total_only"])
    return rec


# ═══════════════════════════════ 셀 헬퍼 ═══════════════════════════════
def _q(name: str) -> str:
    """수식용 시트 참조 ('…'!)."""
    return "'" + name.replace("'", "''") + "'!"


def _put(ws, ref: str, v: Any, fmt: str | None = None):
    """값 쓰기 — 문자열은 safe_cell 처리, 날짜·금액 서식."""
    c = ws.cell(*coordinate_to_tuple(ref))  # ws[ref] 보다 빠름(범위 해석 생략)
    if isinstance(v, str):
        c.value = safe_cell(v)
        c.data_type = "s"
    else:
        c.value = v
    if isinstance(v, (date, datetime)):
        c.number_format = DATE_FMT
    elif fmt:
        c.number_format = fmt
    return c


def _header(ws, row: int, values: list[Any], start_col: int = 1, fill: PatternFill = F_HEAD) -> None:
    for i, v in enumerate(values, start=start_col):
        c = ws.cell(row=row, column=i, value=v)
        c.fill, c.font, c.border, c.alignment = fill, BOLD, BORDER, CENTER


def _tint(hex_color: str | None, ratio: float = 0.78) -> str | None:
    """#RRGGBB → 흰색과 섞은 옅은 색 (상태 칸 배경)."""
    if not hex_color or not isinstance(hex_color, str):
        return None
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return None
    try:
        r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return None
    mix = [round(x + (255 - x) * ratio) for x in (r, g, b)]
    return "".join(f"{x:02X}" for x in mix)


def _reward_cells(summ: dict[str, Any], show_amount: bool) -> tuple[Any, Any]:
    """포상 요약 → (T/V 값, U/W 값). 금액은 만원 단위 숫자(원본 형식)."""
    status, amount = summ.get("status"), summ.get("amount")
    if status is None and amount is None and summ.get("paid_date") is None and not summ.get("paid_raw"):
        return None, None
    if status == "지급" and amount is not None and show_amount:
        q = amount / REWARD_UNIT
        main: Any = int(q) if float(q).is_integer() else q
    else:
        main = status or "미정"
    paid = summ.get("paid_date") or summ.get("paid_raw")
    return main, paid


def _schema_version(session: Session) -> int:
    try:
        return int(session.execute(text("SELECT MAX(version) FROM schema_version")).scalar() or 0)
    except Exception:  # noqa: BLE001
        return 0


def _live_patents(session: Session):
    from app.models import Patent
    return list(session.scalars(
        select(Patent).where(Patent.deleted_at.is_(None))
        .options(selectinload(Patent.rewards))
        .order_by(Patent.kind, Patent.no, Patent.dup_seq, Patent.id)
    ))


def _live_ledger(session: Session, ledger: str):
    from app.models import LedgerEntry
    return list(session.scalars(
        select(LedgerEntry).where(LedgerEntry.deleted_at.is_(None), LedgerEntry.ledger == ledger)
        .order_by(LedgerEntry.source_row.is_(None), LedgerEntry.source_row, LedgerEntry.written_date, LedgerEntry.id)
    ))


def _save(wb: Workbook, path: str | Path | IO[bytes]) -> str | None:
    if isinstance(path, (str, Path)):
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        wb.save(p)
        return str(p)
    wb.save(path)
    return None


# ═══════════════════════════════ 시트 작성 ═══════════════════════════════
def _write_master(ws, patents, *, show_cost: bool, status_colors: dict[str, str], expiry: dict[int, date | None]) -> int:
    ws.title = SHEET_MASTER
    ws["A1"] = "지식재산권 현황"
    ws["A1"].font = Font(bold=True, size=14, color="FFFFFF")
    ws["A1"].fill = F_TITLE
    ws.merge_cells("A1:Y1")
    for col, (label, end) in MASTER_GROUPS.items():
        ws[f"{col}2"] = label
        ws.merge_cells(f"{col}2:{end}2")
        ws[f"{col}2"].fill, ws[f"{col}2"].font, ws[f"{col}2"].alignment = F_GROUP, BOLD, CENTER
    headers = [h for _L, (h, _f) in MASTER_COLUMNS.items()]
    _header(ws, 3, headers)
    _header(ws, 3, ["_id", "_ver"], start_col=26)
    ws.freeze_panes = "D4"

    app_q, reg_q = _q(APP_LEDGER_SHEET_NAME), _q(REG_LEDGER_SHEET_NAME)
    by_kind: dict[str, list] = defaultdict(list)
    for p in patents:
        by_kind[p.kind if p.kind in SECTION_KINDS else "특허"].append(p)
    fills: dict[str, PatternFill] = {}
    row = 4
    for kind in SECTION_KINDS:
        first = row
        for p in by_kind.get(kind, []):
            r = str(row)
            _put(ws, "A" + r, p.no)
            _put(ws, "B" + r, p.mgmt_no)
            _put(ws, "C" + r, p.kind)
            c = _put(ws, "D" + r, p.status)
            color = status_colors.get(p.status or "")
            if color:
                tint = _tint(color)
                if tint:
                    fills.setdefault(tint, PatternFill("solid", fgColor=tint))
                    c.fill = fills[tint]
                    c.font = Font(bold=True, color=color.lstrip("#").upper())
            _put(ws, "E" + r, p.filed_date)
            _put(ws, "F" + r, p.app_no)
            _put(ws, "G" + r, p.reg_date if p.reg_date is not None else p.reg_date_raw)
            _put(ws, "H" + r, p.reg_no)
            _put(ws, "I" + r, p.applicants)
            _put(ws, "J" + r, p.agent_name)
            _put(ws, "K" + r, p.country)
            _put(ws, "L" + r, p.inventors_raw)
            _put(ws, "M" + r, p.title)
            _put(ws, "N" + r, p.family_raw)
            _put(ws, "O" + r, p.equipment)
            _put(ws, "P" + r, p.remark)
            _put(ws, "Q" + r, p.business_unit)
            if show_cost:
                ws["R" + r] = f"=SUMIFS({app_q}K:K,{app_q}B:B,A{row},{app_q}D:D,C{row})"
                if p.reg_cost_override is not None:
                    ws["S" + r] = p.reg_cost_override
                else:
                    ws["S" + r] = (f"=SUMIFS({reg_q}K:K,{reg_q}B:B,A{row},{reg_q}D:D,C{row},"
                                   f"{reg_q}E:E,{SHEET_MASTER}!D{row})")
                ws["R" + r].number_format = ws["S" + r].number_format = WON_FMT
            for t, ca, cp in (("APP", "T", "U"), ("REG", "V", "W")):
                summ, _n = reward_summary(p.rewards, t)
                main, paid = _reward_cells(summ, show_cost)
                _put(ws, ca + r, main)
                _put(ws, cp + r, paid)
            _put(ws, "X" + r, expiry.get(p.id))
            _put(ws, "Y" + r, p.abandon_date)
            ws[MASTER_ID_COL + r] = p.id
            ws[MASTER_VER_COL + r] = p.version
            row += 1
        # 합계 행
        ws[f"A{row}"] = "합계"
        if show_cost:
            for L in ("R", "S"):
                ws[f"{L}{row}"] = f"=SUM({L}{first}:{L}{row - 1})" if row > first else 0
                ws[f"{L}{row}"].number_format = WON_FMT
        for L in "ABCDEFGHIJKLMNOPQRSTUVWXY":
            ws[f"{L}{row}"].fill = F_SUM
            ws[f"{L}{row}"].font = BOLD
        row += 1
    for col, w in MASTER_WIDTHS.items():
        ws.column_dimensions[col].width = w
    for col in (MASTER_ID_COL, MASTER_VER_COL):
        ws.column_dimensions[col].hidden = True
    ws.auto_filter.ref = f"A3:Y{max(row - 1, 3)}"
    return len(patents)


def _write_ledger(ws, entries) -> int:
    headers = [h for _L, (h, _f) in LEDGER_COLUMNS.items()]
    _header(ws, 1, headers)
    _header(ws, 1, ["_id", "_ver"], start_col=16)
    ws.freeze_panes = "A2"
    for i, e in enumerate(entries, start=2):
        r = str(i)
        _put(ws, "A" + r, e.written_date)
        _put(ws, "B" + r, e.no)
        _put(ws, "C" + r, e.agent_text)
        _put(ws, "D" + r, e.kind)
        _put(ws, "E" + r, e.status_at)
        _put(ws, "F" + r, e.content)
        _put(ws, "G" + r, e.fee, WON_FMT)
        _put(ws, "H" + r, e.vat, WON_FMT)
        _put(ws, "I" + r, e.official_fee, WON_FMT)
        _put(ws, "J" + r, e.remit_fee, WON_FMT)
        parts = [x for x in (e.fee, e.official_fee, e.remit_fee) if x is not None]
        if not e.total_only and parts and e.total == sum(parts):
            ws["K" + r] = f"=SUM(G{i},I{i},J{i})"
        else:
            ws["K" + r] = e.total
        ws["K" + r].number_format = WON_FMT
        _put(ws, "L" + r, e.paid_date)
        _put(ws, "M" + r, e.invoice_date)
        _put(ws, "N" + r, e.receipt_date)
        _put(ws, "O" + r, e.note)
        ws[LEDGER_ID_COL + r] = e.id
        ws[LEDGER_VER_COL + r] = e.version
    for col, w in zip("ABCDEFGHIJKLMNO", LEDGER_WIDTHS):
        ws.column_dimensions[col].width = w
    for col in (LEDGER_ID_COL, LEDGER_VER_COL):
        ws.column_dimensions[col].hidden = True
    ws.auto_filter.ref = f"A1:O{max(len(entries) + 1, 1)}"
    return len(entries)


def _write_deadlines(ws, session: Session, by_id: dict[int, Any]) -> None:
    from app.services.deadlines import compute_all
    _header(ws, 1, ["NO.", "구분", "국가", "상태", "출원일자", "등록일자", "발명의명칭", "다음 납기", "연차", "D-day",
                    "비고", "존속만료일"])
    ws.freeze_panes = "A2"
    row = 2
    for info in compute_all(session):
        p = by_id.get(info.patent_id)
        if p is None:
            continue
        r = str(row)
        _put(ws, "A" + r, p.no)
        _put(ws, "B" + r, p.kind)
        _put(ws, "C" + r, p.country)
        _put(ws, "D" + r, p.status)
        _put(ws, "E" + r, p.filed_date)
        _put(ws, "F" + r, p.reg_date)
        _put(ws, "G" + r, p.title)
        _put(ws, "H" + r, info.next_due)
        _put(ws, "I" + r, info.year_no)
        _put(ws, "J" + r, info.dday)
        _put(ws, "K" + r, info.note or None)
        _put(ws, "L" + r, info.expiry_date)
        if info.dday is not None:
            color = "C00000" if info.dday < 0 else "C65911" if info.dday <= 30 else "7F6000" if info.dday <= 90 else None
            if color:
                ws["J" + r].font = Font(bold=True, color=color)
        row += 1
    for col, w in zip("ABCDEFGHIJKL", (6, 8, 7, 7, 11, 11, 32, 11, 6, 8, 26, 11)):
        ws.column_dimensions[col].width = w


def _write_list(ws, session: Session, patents) -> None:
    """특허리스트: 1~12행 건수표(stats.count_table) + 14행~ 간단 목록."""
    from app.services.stats import count_table
    ct = count_table(session)
    ws["A1"] = "국가"
    ws.merge_cells("A1:A2")
    col = 2
    for kind in ct["kinds"] + ["합계"]:
        ws.cell(row=1, column=col, value=kind)
        ws.merge_cells(start_row=1, start_column=col, end_row=1, end_column=col + 1)
        ws.cell(row=2, column=col, value="출원")
        ws.cell(row=2, column=col + 1, value="등록")
        col += 2
    for r in (1, 2):
        for c in range(1, col):
            cell = ws.cell(row=r, column=c)
            cell.fill, cell.font, cell.border, cell.alignment = F_HEAD, BOLD, BORDER, CENTER
    row = 3
    for rec in ct["rows"]:
        ws.cell(row=row, column=1, value=safe_cell(rec["country"]))
        c = 2
        for kind in ct["kinds"]:
            for sc in ct["scopes"]:
                ws.cell(row=row, column=c, value=rec["cells"][kind][sc])
                c += 1
        ws.cell(row=row, column=c, value=rec["출원"])
        ws.cell(row=row, column=c + 1, value=rec["등록"])
        row += 1
    ws.cell(row=row, column=1, value="합계").font = BOLD
    c = 2
    for kind in ct["kinds"]:
        for sc in ct["scopes"]:
            ws.cell(row=row, column=c, value=ct["col_totals"][(kind, sc)]).font = BOLD
            c += 1
    ws.cell(row=row, column=c, value=ct["grand_total"]["출원"]).font = BOLD
    ws.cell(row=row, column=c + 1, value=ct["grand_total"]["등록"]).font = BOLD
    row += 1
    for note in ct.get("footnotes", []):
        ws.cell(row=row, column=1, value=safe_cell("※ " + note)).font = Font(size=9, color="595959")
        row += 1
    row += 1
    _header(ws, row, ["NO.", "구분", "상태", "국가", "출원일자", "출원번호", "등록일자", "등록번호", "발명의명칭"])
    row += 1
    for p in patents:
        r = str(row)
        for L, v in zip("ABCDEFGHI", (p.no, p.kind, p.status, p.country, p.filed_date, p.app_no, p.reg_date,
                                       p.reg_no, p.title)):
            _put(ws, L + r, v)
        row += 1
    ws.column_dimensions["A"].width = 8
    for col_l in "BCDEFGHIJK":
        ws.column_dimensions[col_l].width = 10
    ws.column_dimensions["I"].width = 32


def _write_reconcile(ws, session: Session, show_cost: bool) -> None:
    from app.services.costs import reconcile_full
    rec = reconcile_full(session)
    _header(ws, 1, ["항목", "장부", "경영지원", "차이"])
    row = 2
    for sr in rec["status_rows"]:
        _put(ws, f"A{row}", f"{sr['status']} 건수")
        ws[f"C{row}"] = sr["count"]
        row += 1
    row += 1
    label = {"특허": "특허", "실용신안": "실용신안", "상표": "상표", "디자인": "디자인"}
    for r in rec["rows"]:
        kind = r["kind"]
        text_label = f"{label.get(kind, kind)}권(등록)" if r["scope"] == "등록" else f"{label.get(kind, kind)} 출원중"
        _put(ws, f"A{row}", text_label)
        if show_cost:
            ws[f"B{row}"] = r["book_amount"]
            ws[f"C{row}"] = r["mgmt_amount"]
            ws[f"D{row}"] = f"=IF(B{row}=\"\",\"\",B{row}-C{row})"
            for L in "BCD":
                ws[f"{L}{row}"].number_format = WON_FMT
        else:
            ws[f"C{row}"] = r["count"]
        row += 1
    if not show_cost:
        ws[f"A{row + 1}"] = "※ 조회 권한 파일 — 금액은 제외했습니다(C열은 건수)."
    ws.column_dimensions["A"].width = 18
    for L in "BCD":
        ws.column_dimensions[L].width = 15


def _write_agents(ws, session: Session, *, personal: bool) -> None:
    from app.models import Agent
    ws["A1"] = "업체 연락처"
    ws["A1"].font = Font(bold=True, size=13)
    _header(ws, 2, ["구분", "전화", "FAX", "홈페이지", "담당자", None, None, None, None, None, "주소", "비고"])
    ws.merge_cells("E2:J2")
    for col in ("A", "B", "C", "D", "K", "L"):
        ws.merge_cells(f"{col}2:{col}3")
    _header(ws, 3, ["이름", "직급", "부서", "직통", "핸드폰", "이메일"], start_col=5)
    fields = ("name", "phone", "fax", "homepage", "contact_name", "contact_title", "contact_dept", "direct_phone",
              "mobile", "email", "address", "note")
    for i, a in enumerate(session.scalars(select(Agent).order_by(Agent.name)), start=4):
        for j, f in enumerate(fields):
            v = getattr(a, f)
            if f in AGENT_PERSONAL and not personal:
                v = None
            _put(ws, f"{get_column_letter(j + 1)}{i}", v)
    if not personal:
        ws["H1"] = "※ 개인연락처(직통·핸드폰·이메일)는 관리자 파일에만 포함됩니다."
        ws["H1"].font = Font(size=9, color="595959")
    for col, w in zip("ABCDEFGHIJKL", (18, 14, 14, 20, 10, 8, 10, 14, 14, 22, 30, 20)):
        ws.column_dimensions[col].width = w


def _write_settings(ws, session: Session) -> None:
    from app.models import Agent, AnnuityRule, CodeBusinessUnit, CodeStatus, Country
    lists = {
        "A": ("구분", list(SECTION_KINDS)),
        "B": ("상태", [r.name for r in session.scalars(select(CodeStatus).order_by(CodeStatus.sort, CodeStatus.name))]),
        "C": ("국가", [r.code for r in session.scalars(select(Country).order_by(Country.sort, Country.code))]),
        "D": ("대리인", [r.name for r in session.scalars(select(Agent).order_by(Agent.name))]),
        "E": ("사업부", [r.name for r in session.scalars(select(CodeBusinessUnit).order_by(CodeBusinessUnit.sort))]),
    }
    for col, (head, values) in lists.items():
        ws[f"{col}1"] = head
        ws[f"{col}1"].font = BOLD
        for i, v in enumerate(values, start=2):
            _put(ws, f"{col}{i}", v)
    _header(ws, 1, ["국가", "기준일", "규칙", "정확도", "구분", "시작연차", "개월(JSON)", "사용"], start_col=7)
    base_label = {"REG": "등록일", "FILE": "출원일"}
    rule_label = {"YEARLY": "매년 응당일", "US_MAINT": "3.5/7.5/11.5년 유지료", "TM_RENEW": "10년 단위 갱신",
                  "NONE": "해당없음"}
    rules = session.scalars(select(AnnuityRule).order_by(AnnuityRule.id))
    for i, r in enumerate(rules, start=2):
        country = r.country or (f"{r.kind}(전체)" if r.kind else "(전체)")
        rule_txt = rule_label.get(r.rule, r.rule)
        if r.rule == "YEARLY" and r.start_year:
            rule_txt += f", {r.start_year}년차부터"
        for j, v in enumerate((country, base_label.get(r.base, r.base), rule_txt, r.accuracy_note, r.kind,
                               r.start_year, r.months_json, "Y" if r.active else "N")):
            _put(ws, f"{get_column_letter(7 + j)}{i}", v)
    for col, w in zip("ABCDEFGHIJKLMN", (8, 8, 8, 16, 10, 2, 12, 8, 22, 36, 8, 8, 12, 6)):
        ws.column_dimensions[col].width = w


def _write_meta(ws, export_id: int, role: str, session: Session, kind: str) -> None:
    ws.title = META_SHEET
    rows = [("export_id", export_id), ("created", datetime.now().replace(microsecond=0).isoformat(sep=" ")),
            ("role", role), ("schema_version", _schema_version(session)), ("export_type", kind),
            ("snapshot_version", SNAPSHOT_VERSION), ("note", "이 시트와 _id/_ver 열은 재업로드 비교용입니다. 수정하지 마세요.")]
    for i, (k, v) in enumerate(rows, start=1):
        ws.cell(row=i, column=1, value=k)
        ws.cell(row=i, column=2, value=v)
    ws.sheet_state = "hidden"


# ═══════════════════════════════ 공개 API ═══════════════════════════════
def export_full(session: Session, path: str | Path | IO[bytes], role: str) -> dict:
    """전체 통합문서 내보내기. path 는 파일 경로 또는 바이너리 스트림(BytesIO).

    반환: {'path': str|None, 'export_id': int, 'patents': n, 'ledger': n, 'filename': str}.
    export_log 1행(스냅샷 포함)을 flush 한다 — 커밋은 호출자.
    """
    from app.auth.roles import ROLE_LEVEL, ROLE_FINANCE, ROLE_ADMIN
    from app.models import CodeStatus, ExportLog
    from app.services.deadlines import load_rules, term_expiry

    level = ROLE_LEVEL.get(role, 0)
    show_cost = level >= ROLE_LEVEL[ROLE_FINANCE]
    personal = level >= ROLE_LEVEL[ROLE_ADMIN]
    filename = Path(path).name if isinstance(path, (str, Path)) else None

    log_row = ExportLog(role=role, filename=filename)
    session.add(log_row)
    session.flush()
    export_id = log_row.id

    patents = _live_patents(session)
    by_id = {p.id: p for p in patents}
    status_colors = {r.name: r.color for r in session.scalars(select(CodeStatus))}
    rules = load_rules(session)
    today = date.today()
    expiry = {p.id: term_expiry(p, rules, today) for p in patents}

    wb = Workbook()
    wb.remove(wb.active)
    ws_rec = wb.create_sheet(SHEET_RECONCILE)
    ws_dead = wb.create_sheet(SHEET_DEADLINE)
    ws_list = wb.create_sheet(SHEET_LIST)
    ws_master = wb.create_sheet(SHEET_MASTER)
    app_entries = reg_entries = []
    if show_cost:
        ws_app = wb.create_sheet(APP_LEDGER_SHEET_NAME)
        ws_reg = wb.create_sheet(REG_LEDGER_SHEET_NAME)
        app_entries = _live_ledger(session, "APP")
        reg_entries = _live_ledger(session, "REG")
        _write_ledger(ws_app, app_entries)
        _write_ledger(ws_reg, reg_entries)
    ws_agents = wb.create_sheet(SHEET_AGENTS)
    ws_set = wb.create_sheet(SHEET_SETTINGS)
    ws_meta = wb.create_sheet(META_SHEET)

    n_pat = _write_master(ws_master, patents, show_cost=show_cost, status_colors=status_colors, expiry=expiry)
    _write_reconcile(ws_rec, session, show_cost)
    _write_deadlines(ws_dead, session, by_id)
    _write_list(ws_list, session, patents)
    _write_agents(ws_agents, session, personal=personal)
    _write_settings(ws_set, session)
    ws_set.sheet_state = "hidden"
    _write_meta(ws_meta, export_id, role, session, "full")
    wb.active = wb.sheetnames.index(SHEET_MASTER)
    try:
        wb.calculation.fullCalcOnLoad = True   # 엑셀이 열 때 SUMIFS 를 다시 계산
    except Exception:  # noqa: BLE001
        pass
    saved = _save(wb, path)

    snapshot = {
        "version": SNAPSHOT_VERSION,
        "export_id": export_id,
        "role": role,
        "patents": {str(p.id): {**patent_record(p), "_ver": p.version} for p in patents},
        "ledger": ({str(e.id): {**ledger_record(e), "_ver": e.version} for e in app_entries + reg_entries}
                   if show_cost else None),
    }
    log_row.snapshot_gz = gzip.compress(json.dumps(snapshot, ensure_ascii=False, default=str).encode("utf-8"))
    session.flush()
    return {"path": saved, "export_id": export_id, "patents": n_pat, "ledger": len(app_entries) + len(reg_entries),
            "filename": filename}


SEND_HEADERS = ["NO.", "구분", "상태", "출원일자", "출원번호", "등록일자", "등록번호", "국가", "발명의명칭", "출원인"]


def export_send_list(session: Session, path: str | Path | IO[bytes]) -> dict:
    """비용·포상 없는 '특허리스트 송부' 내보내기 (등록 건만, viewer 허용). 반환: {'path', 'rows'}."""
    from app.models import ExportLog
    patents = [p for p in _live_patents(session) if p.status == "등록"]
    patents.sort(key=lambda p: (SECTION_KINDS.index(p.kind) if p.kind in SECTION_KINDS else 9, p.no, p.dup_seq))
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_SEND_LIST
    ws["A1"] = f"지식재산권 등록 현황 ({date.today().isoformat()} 기준, 등록 {len(patents)}건)"
    ws["A1"].font = Font(bold=True, size=13)
    ws.merge_cells("A1:J1")
    _header(ws, 2, SEND_HEADERS)
    ws.freeze_panes = "A3"
    for i, p in enumerate(patents, start=3):
        for j, v in enumerate((p.no, p.kind, p.status, p.filed_date, p.app_no, p.reg_date, p.reg_no, p.country,
                               p.title, p.applicants)):
            _put(ws, f"{get_column_letter(j + 1)}{i}", v)
    for col, w in zip("ABCDEFGHIJ", (6, 8, 7, 11, 18, 11, 18, 7, 40, 18)):
        ws.column_dimensions[col].width = w
    ws.auto_filter.ref = f"A2:J{max(len(patents) + 2, 2)}"
    filename = Path(path).name if isinstance(path, (str, Path)) else None
    saved = _save(wb, path)
    session.add(ExportLog(role="viewer", filename=filename or "특허리스트 송부"))
    session.flush()
    return {"path": saved, "rows": len(patents)}


def load_snapshot(session: Session, export_id: Any) -> dict | None:
    """export_log 스냅샷(dict) — 없거나 손상이면 None."""
    from app.models import ExportLog
    try:
        eid = int(export_id)
    except (TypeError, ValueError):
        return None
    row = session.get(ExportLog, eid)
    if row is None or not row.snapshot_gz:
        return None
    try:
        return json.loads(gzip.decompress(row.snapshot_gz).decode("utf-8"))
    except (OSError, ValueError):
        return None


def export_bytes(session: Session, role: str, kind: str = "full") -> tuple[bytes, dict]:
    """메모리에서 생성 (다운로드용). kind: 'full' | 'send'."""
    buf = io.BytesIO()
    info = export_send_list(session, buf) if kind == "send" else export_full(session, buf, role)
    return buf.getvalue(), info
