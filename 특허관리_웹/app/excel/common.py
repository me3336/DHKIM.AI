"""엑셀 셀 값 정리 헬퍼 (단가품의_자동화/단가품의_생성.py 의 nz/num/to_date/read_table 일반화).

모든 함수는 순수 함수이며 예외 대신 None 을 돌려준다(read_table/find_sheet 제외).
"""
from __future__ import annotations

import datetime as dt
import os
import re
from pathlib import Path
from typing import Any, Iterable

import openpyxl
from openpyxl.workbook.workbook import Workbook
from openpyxl.worksheet.worksheet import Worksheet

# 셀에서 흔히 나오는 공백류: NBSP, 전각공백, 제로폭공백
_SPACE_CHARS = {"\u00a0": " ", "\u3000": " ", "\u200b": "", "\ufeff": ""}
_SPACE_RE = re.compile("|".join(map(re.escape, _SPACE_CHARS)))

# 엑셀 1900 날짜 시스템 기준일 (1900-02-29 버그 보정 포함)
_EXCEL_EPOCH = dt.datetime(1899, 12, 30)
# 날짜 시리얼로 인정할 범위: 1960-01-01 ~ 2099-12-31
SERIAL_MIN, SERIAL_MAX = 21916, 73050

_DATE_RE = re.compile(r"^\s*(\d{2}|\d{4})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})\s*[.일]?\s*$")
_DATE8_RE = re.compile(r"^\s*(\d{4})(\d{2})(\d{2})\s*$")


def nz(v: Any) -> Any:
    """None → '', 문자열은 앞뒤공백 제거(NBSP·전각공백 포함). 그 외 값은 그대로."""
    if v is None:
        return ""
    if isinstance(v, str):
        return _SPACE_RE.sub(lambda m: _SPACE_CHARS[m.group(0)], v).strip()
    return v


def is_blank(v: Any) -> bool:
    """None, 빈 문자열, 공백만 있는 문자열이면 True."""
    return nz(v) == ""


def blank_to_none(v: Any) -> Any:
    """공백 문자열 → None, 나머지 문자열은 strip."""
    v = nz(v)
    return None if v == "" else v


def is_formula(v: Any) -> bool:
    """openpyxl(data_only=False) 로 읽은 값이 수식 문자열인가."""
    return isinstance(v, str) and v.startswith("=")


def num(v: Any) -> float | None:
    """숫자로 해석 (콤마·'원'·'₩' 제거). 해석 불가/빈칸 → None. bool 은 None."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = nz(v)
    if s == "" or is_formula(s):
        return None
    s = s.replace(",", "").replace("₩", "").replace("원", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def to_int(v: Any) -> int | None:
    """num() 후 반올림 정수. 금액(원) 컬럼용."""
    f = num(v)
    return None if f is None else int(round(f))


def int_str(v: Any) -> str | None:
    """출원번호·등록번호처럼 숫자로 저장된 코드 → 문자열 ('1.02e12' 방지, 1020230001.0 → '1020230001')."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, int):
        return str(v)
    s = nz(v)
    return s or None


def serial_to_date(v: float | int) -> dt.date | None:
    """엑셀 날짜 시리얼 → date (범위 밖이면 None)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if not (SERIAL_MIN <= f <= SERIAL_MAX):
        return None
    return (_EXCEL_EPOCH + dt.timedelta(days=int(f))).date()


def looks_like_date_serial(v: Any) -> bool:
    """숫자인데 날짜 시리얼 범위에 들어가는가 (포상 금액 칸에 날짜 오입력 감지용, 예: 45224)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and SERIAL_MIN <= float(v) <= SERIAL_MAX


def to_date(v: Any, *, allow_serial: bool = True) -> dt.date | None:
    """날짜로 해석.

    지원: date/datetime, 엑셀 시리얼(allow_serial), 'YYYY-MM-DD', 'YYYY.MM.DD', 'YYYY/M/D',
          'YY.MM.DD'(2000년대), 'YYYYMMDD', 'YYYY년 M월 D일', 앞 10자리가 ISO 인 문자열.
    해석 불가('6,17 메일' 등) → None (호출자가 *_raw 로 보관하고 이슈 등록).
    """
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    if isinstance(v, (int, float)):
        return serial_to_date(v) if allow_serial else None
    s = nz(v)
    if not s:
        return None
    m = _DATE_RE.match(s) or _DATE8_RE.match(s)
    if m:
        y, mo, d = (int(x) for x in m.groups())
        if y < 100:
            y += 2000
        try:
            return dt.date(y, mo, d)
        except ValueError:
            return None
    try:
        return dt.date.fromisoformat(s[:10])
    except ValueError:
        return None


def find_sheet(wb: Workbook, name_or_prefix: str) -> Worksheet:
    """시트명을 strip 비교로 찾는다. 정확히 일치 우선, 없으면 접두어 일치(유일해야 함).

    예: find_sheet(wb, '결제현황(등록') → '결제현황(등록 지급수수-특허) ' (끝 공백 포함 시트)
    """
    key = name_or_prefix.strip()
    for ws in wb.worksheets:
        if ws.title.strip() == key:
            return ws
    hits = [ws for ws in wb.worksheets if ws.title.strip().startswith(key)]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise KeyError(f"시트를 찾을 수 없습니다: '{name_or_prefix}' (있는 시트: {[w.title for w in wb.worksheets]})")
    raise KeyError(f"시트 이름이 여러 개 일치합니다: '{name_or_prefix}' → {[w.title for w in hits]}")


def read_table(
    source: str | Path | Worksheet,
    key_header: str | None = None,
    *,
    sheet: str | None = None,
    header_row: int | None = None,
    max_scan: int = 10,
    data_only: bool = True,
    min_col: int = 1,
    max_col: int | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """표 읽기: 헤더행을 찾아 [{헤더: 값, '_row': 엑셀행번호}] 반환. 원본 순서 유지, 완전 빈 행 제외.

    source     : 파일 경로 또는 이미 연 Worksheet
    key_header : 헤더행 판별용 헤더 텍스트 (header_row 를 주면 불필요)
    sheet      : 파일 경로일 때 시트명/접두어 (생략 시 첫 시트)
    header_row : 헤더 행 번호(1부터) 고정
    max_scan   : key_header 탐색 최대 행 수
    헤더가 빈 열은 버린다. 같은 헤더가 반복되면 '헤더#2' 처럼 이름을 바꾼다.
    """
    if key_header is None and header_row is None:
        raise ValueError("key_header 또는 header_row 가 필요합니다.")
    wb = None
    if isinstance(source, (str, Path)):
        wb = openpyxl.load_workbook(source, read_only=True, data_only=data_only)
        ws = find_sheet(wb, sheet) if sheet else wb.worksheets[0]
        label = os.path.basename(str(source))
    else:
        ws = source
        label = ws.title
    try:
        header: list[str] | None = None
        out: list[dict[str, Any]] = []
        for r_idx, row in enumerate(ws.iter_rows(min_col=min_col, max_col=max_col, values_only=True), start=1):
            if header is None:
                if header_row is not None:
                    if r_idx == header_row:
                        header = _dedupe_header([nz(c) for c in row])
                    continue
                if row and key_header in [nz(c) for c in row]:
                    header = _dedupe_header([nz(c) for c in row])
                elif r_idx > max_scan:
                    break
                continue
            if row is None or all(is_blank(c) for c in row):
                continue
            rec = {h: c for h, c in zip(header, row) if h}
            rec["_row"] = r_idx
            out.append(rec)
        if header is None:
            raise ValueError(f"'{key_header or header_row}' 헤더를 찾지 못했습니다: {label}")
        return header, out
    finally:
        if wb is not None:
            wb.close()


def _dedupe_header(cells: Iterable[Any]) -> list[str]:
    seen: dict[str, int] = {}
    out: list[str] = []
    for c in cells:
        h = str(c) if c != "" else ""
        if h:
            seen[h] = seen.get(h, 0) + 1
            if seen[h] > 1:
                h = f"{h}#{seen[h]}"
        out.append(h)
    return out


# ───────────────────────── 내보내기 (WP7 추가) ─────────────────────────
FORMULA_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(v: Any) -> Any:
    """사용자 텍스트를 엑셀 셀에 쓸 때 수식 주입(CSV/Formula injection)을 막는다.

    문자열이 = + - @ 탭 CR 로 시작하면 앞에 작은따옴표(')를 붙여 텍스트로 만든다.
    숫자·날짜·None 은 그대로. 의도한 수식(SUMIFS·합계)은 이 함수를 거치지 않고 직접 쓴다.
    재업로드 시 diff 는 unsafe_cell() 로 되돌려 비교한다.
    """
    if isinstance(v, str) and v and v[0] in FORMULA_TRIGGERS:
        return "'" + v
    return v


def unsafe_cell(v: Any) -> Any:
    """safe_cell 의 역변환: "'=..." → "=..." (작은따옴표 뒤가 수식 시작 문자일 때만)."""
    if isinstance(v, str) and len(v) > 1 and v[0] == "'" and v[1] in FORMULA_TRIGGERS:
        return v[1:]
    return v
