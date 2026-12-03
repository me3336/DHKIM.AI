"""엑셀 셀 값 정리 규칙 (가져오기 WP).

순수 함수 모음. 값을 정리하면서 바뀐 점을 ``IssueSink`` 에 기록한다.
- 자동으로 고친 것  → severity='auto_fixed'
- 사람이 판단할 것  → severity='review'

이슈 dict 는 data_issue 컬럼과 같은 키를 쓴다:
    entity, sheet, row, col, rule_code, severity, raw_value, suggested
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from app.excel.common import blank_to_none, int_str, looks_like_date_serial, nz, to_date

AUTO = "auto_fixed"
REVIEW = "review"

# 규칙 코드 → (화면 이름, 설명)
RULE_LABELS: dict[str, tuple[str, str]] = {
    "TRIM": ("공백 정리", "앞뒤 공백·NBSP·전각공백을 제거했습니다."),
    "COMPANY_MARK": ("(주) 표기 통일", "㈜ 등 회사 표기를 '(주)'로 통일했습니다."),
    "STATUS_ALIAS": ("상태 표기 정리", "상태 값의 표기를 표준값으로 바꿨습니다."),
    "COUNTRY_ALIAS": ("국가 표기 정리", "국가 값의 표기를 표준값으로 바꿨습니다."),
    "KIND_ALIAS": ("구분 표기 정리", "구분(권리) 값의 표기를 표준값으로 바꿨습니다 (예: 실용 → 실용신안)."),
    "AGENT_ALIAS": ("대리인 표기 정리", "대소문자·공백만 다른 대리인 이름을 하나로 합쳤습니다 (예: jm → JM)."),
    "DATE_TEXT": ("문자 날짜 변환", "문자로 입력된 날짜(YYYY.MM.DD 등)를 날짜로 바꿨습니다."),
    "NUM_AS_TEXT": ("숫자 → 문자 코드", "숫자로 저장된 출원번호 등을 문자로 바꿨습니다."),
    "TEXT_AS_NUM": ("문자 → 숫자", "문자로 저장된 금액을 숫자로 바꿨습니다."),
    "BLANK_STRING": ("공백 셀", "공백만 있는 셀을 빈칸으로 처리했습니다."),
    "MARKER": ("'*' 표식", "'*' 표식을 떼고 표식 정보는 따로 보관했습니다."),
    "REWARD_SERIAL_AS_DATE": ("포상 숫자 날짜서식", "날짜 서식이 걸린 포상 숫자(예: 1900-10-26 → 300)를 숫자로 복원했습니다."),
    "SKIPPED_ROW": ("무시한 행", "특허현황 범위 밖의 메모성 행을 가져오지 않았습니다."),
    "LEDGER_EMPTY": ("금액 없는 원장 행", "NO·권리만 있고 금액이 없는 원장 행입니다 (0원으로 집계)."),
    "VAT_COMPUTED": ("부가세 계산", "부가세 수식의 계산값이 없어 수임료×10%로 채웠습니다."),
    "TOTAL_COMPUTED": ("합계 계산", "합계(K) 수식의 계산값이 없어 G+I+J 로 채웠습니다."),
    # ── 검토 필요 ──
    "DUP_NO": ("NO 중복", "같은 구분에 같은 NO 가 두 번 이상 있습니다. 두 번째부터 '-1' 같은 일련번호를 붙였습니다."),
    "PLACEHOLDER_ROW": ("빈 예비행", "구분·출원인·대리인·사업부만 있는 예비행이라 가져오지 않았습니다."),
    "DUP_MGMT_NO": ("관리번호 중복", "같은 관리번호를 쓰는 행이 여러 개 있습니다."),
    "BAD_DATE": ("날짜 해석 불가", "날짜로 읽을 수 없는 값입니다. 원문을 보관했습니다."),
    "MISSING_BASE_DATE": ("기준일 누락", "기한 계산에 필요한 출원일/등록일이 없습니다."),
    "UNKNOWN_STATUS": ("알 수 없는 상태", "상태 목록에 없는 값입니다."),
    "UNKNOWN_COUNTRY": ("알 수 없는 국가", "국가 목록에 없는 값입니다."),
    "UNKNOWN_KIND": ("알 수 없는 구분", "구분 목록에 없는 값입니다."),
    "REWARD_DATE_SERIAL": ("포상 칸 날짜 오입력", "포상 금액 칸에 날짜(시리얼)가 들어 있습니다. 금액을 비워 두었습니다."),
    "REWARD_UNKNOWN": ("포상 값 해석 불가", "포상 칸 값을 무/지급/거절/숫자로 읽을 수 없습니다."),
    "NEAR_DUP_PERSON": ("비슷한 발명자 이름", "공백·기호만 다른 발명자 이름이 있습니다. 같은 사람이면 병합하세요."),
    "INVENTOR_TOKEN": ("발명자 이름 확인", "발명자 이름으로 보기 어려운 토큰입니다 (구분자 누락 가능)."),
    "FAMILY_NOT_FOUND": ("원천특허 없음", "원천특허(예: '292번')가 가리키는 행을 찾지 못했습니다."),
    "LEDGER_ORPHAN": ("원장-특허 연결 없음", "원장 행의 (권리, NO)에 해당하는 특허가 없습니다."),
    "LEDGER_STATUS_MISMATCH": ("원장 상태 ≠ 현재 상태",
                               "등록 원장의 상태가 특허의 현재 상태와 달라 등록비용(S) 합계에서 제외됩니다 (원본 SUMIFS 와 동일)."),
    "TOTAL_MISMATCH": ("합계 불일치", "합계(K) 값이 수임료+관납료+송금수수료와 다릅니다. K 값을 그대로 썼습니다."),
    "BAD_NUMBER": ("숫자 해석 불가", "금액 칸 값을 숫자로 읽을 수 없습니다."),
    "AGENT_MULTI_CONTACT": ("추가 담당자", "한 사무소에 담당자가 여러 명이라 첫 담당자만 대리인 정보에 넣었습니다."),
    "RECONCILE_UNKNOWN": ("대사 항목 해석 불가", "대사 시트의 항목을 구분/범위로 읽지 못했습니다."),
}

# 표준 코드값
KINDS = ("특허", "실용신안", "디자인", "상표")
STATUSES = ("출원", "공개", "등록", "거절", "포기", "취소", "이전", "소멸", "말소")
COUNTRIES = ("한국", "독일", "미국", "중국", "일본", "대만", "PCT", "유럽")

KIND_ALIASES = {"실용": "실용신안", "실용신안권": "실용신안", "특허권": "특허", "디자인권": "디자인",
                "상표권": "상표", "의장": "디자인"}
STATUS_ALIASES = {"출원중": "출원", "등록완료": "등록", "공개중": "공개", "권리이전": "이전", "양도": "이전",
                  "소멸됨": "소멸", "포기함": "포기"}
COUNTRY_ALIASES = {
    "대한민국": "한국", "kr": "한국", "kor": "한국", "korea": "한국",
    "us": "미국", "usa": "미국", "미합중국": "미국",
    "jp": "일본", "japan": "일본",
    "cn": "중국", "china": "중국",
    "tw": "대만", "taiwan": "대만",
    "de": "독일", "germany": "독일",
    "ep": "유럽", "epo": "유럽", "유럽특허": "유럽", "eu": "유럽",
    "pct": "PCT", "wo": "PCT", "국제출원": "PCT",
}
COMPANY_MARKS = ("㈜", "(주)", "( 주 )", "(주 )", "( 주)", "（주）")

_MULTISPACE = re.compile(r"[ \t]+")
_SERIAL_EPOCH = dt.datetime(1899, 12, 30)


# ───────────────────────── 이슈 기록 ─────────────────────────
@dataclass
class IssueSink:
    """정리 중 발견한 이슈를 모은다. ``at(...)`` 으로 위치(시트·행·열)를 묶어 쓴다."""
    items: list[dict[str, Any]] = field(default_factory=list)

    def add(self, rule_code: str, severity: str, *, entity: str | None = None, sheet: str | None = None,
            row: int | None = None, col: str | None = None, raw: Any = None, suggested: Any = None) -> dict:
        rec = {
            "entity": entity, "sheet": sheet, "row": row, "col": col,
            "rule_code": rule_code, "severity": severity,
            "raw_value": display(raw), "suggested": display(suggested),
        }
        self.items.append(rec)
        return rec

    def at(self, entity: str | None, sheet: str | None, row: int | None) -> "Loc":
        return Loc(self, entity, sheet, row)


@dataclass
class Loc:
    """특정 행의 이슈 기록기."""
    sink: IssueSink
    entity: str | None
    sheet: str | None
    row: int | None

    def auto(self, rule: str, col: str | None, raw: Any, fixed: Any) -> None:
        self.sink.add(rule, AUTO, entity=self.entity, sheet=self.sheet, row=self.row, col=col, raw=raw, suggested=fixed)

    def review(self, rule: str, col: str | None, raw: Any, suggested: Any = None) -> None:
        self.sink.add(rule, REVIEW, entity=self.entity, sheet=self.sheet, row=self.row, col=col, raw=raw,
                      suggested=suggested)


def display(v: Any) -> str | None:
    """이슈 표시용 문자열."""
    if v is None:
        return None
    if isinstance(v, dt.datetime):
        return v.strftime("%Y-%m-%d") if v.time() == dt.time() else v.isoformat(sep=" ")
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def json_value(v: Any) -> Any:
    """raw_json 저장용 (JSON 직렬화 가능한 값)."""
    if isinstance(v, dt.datetime):
        return v.isoformat(sep=" ") if v.time() != dt.time() else v.date().isoformat()
    if isinstance(v, (dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    return str(v)


# ───────────────────────── 문자열 ─────────────────────────
def clean_str(v: Any, loc: Loc | None = None, col: str | None = None) -> str | None:
    """문자열 정리: NBSP·전각공백·앞뒤공백 제거, 연속 공백 1칸. 공백뿐이면 None.

    숫자 등 비문자열은 str() 로 바꾼다(정수형 float 은 '.0' 제거).
    """
    if v is None:
        return None
    if not isinstance(v, str):
        if isinstance(v, float) and v.is_integer():
            return str(int(v))
        if isinstance(v, (dt.datetime, dt.date)):
            return display(v)
        return str(v)
    s = _MULTISPACE.sub(" ", nz(v))
    if s == "":
        if loc is not None and v != "":
            loc.auto("BLANK_STRING", col, repr(v), None)
        return None
    if loc is not None and s != v:
        loc.auto("TRIM", col, repr(v), s)
    return s


def unify_company(s: str | None, loc: Loc | None = None, col: str | None = None) -> str | None:
    """'㈜테스트' → '(주)테스트'. 다른 변형 '( 주 )' 도 통일."""
    if not s:
        return s
    out = s
    for mark in COMPANY_MARKS:
        if mark != "(주)":
            out = out.replace(mark, "(주)")
    if out != s and loc is not None:
        loc.auto("COMPANY_MARK", col, s, out)
    return out


def strip_markers(v: Any) -> tuple[Any, str | None]:
    """'*특허*' → ('특허', '*특허*'). 표식이 없으면 (v, None)."""
    if isinstance(v, str) and "*" in v:
        cleaned = v.replace("*", "").strip()
        return cleaned, v
    return v, None


# ───────────────────────── 코드값 ─────────────────────────
def _alias_key(s: str) -> str:
    return re.sub(r"\s+", "", s).lower()


def normalize_kind(v: Any, loc: Loc | None = None, col: str | None = None) -> str | None:
    """구분(권리) 정규화. 목록에 없으면 원문 유지 + review."""
    s = clean_str(v)
    if s is None:
        return None
    if s in KINDS:
        return s
    key = _alias_key(s)
    for k in KINDS:
        if key == k:
            return k
    if key in KIND_ALIASES:
        out = KIND_ALIASES[key]
        if loc is not None:
            loc.auto("KIND_ALIAS", col, s, out)
        return out
    if loc is not None:
        loc.review("UNKNOWN_KIND", col, s)
    return s


def normalize_status(v: Any, loc: Loc | None = None, col: str | None = None,
                     known: Iterable[str] = STATUSES) -> str | None:
    """상태 정규화 (공백 제거, 별칭). 목록에 없으면 원문 유지 + UNKNOWN_STATUS."""
    s = clean_str(v)
    if s is None:
        return None
    known = tuple(known)
    if s in known:
        return s
    key = _alias_key(s)
    for k in known:
        if key == _alias_key(k):
            if loc is not None:
                loc.auto("STATUS_ALIAS", col, s, k)
            return k
    if key in STATUS_ALIASES:
        out = STATUS_ALIASES[key]
        if loc is not None:
            loc.auto("STATUS_ALIAS", col, s, out)
        return out
    if loc is not None:
        loc.review("UNKNOWN_STATUS", col, s)
    return s


def normalize_country(v: Any, loc: Loc | None = None, col: str | None = None,
                      known: Iterable[str] = COUNTRIES) -> str | None:
    """국가 정규화 (대소문자 무시: pct → PCT, US → 미국)."""
    s = clean_str(v)
    if s is None:
        return None
    known = tuple(known)
    if s in known:
        return s
    key = _alias_key(s)
    for k in known:
        if key == _alias_key(k):
            if loc is not None:
                loc.auto("COUNTRY_ALIAS", col, s, k)
            return k
    if key in COUNTRY_ALIASES:
        out = COUNTRY_ALIASES[key]
        if loc is not None:
            loc.auto("COUNTRY_ALIAS", col, s, out)
        return out
    if loc is not None:
        loc.review("UNKNOWN_COUNTRY", col, s)
    return s


def agent_key(name: str) -> str:
    """대리인 비교 키: 공백 제거 + 소문자 ('jm특허' == 'JM특허')."""
    return _alias_key(name)


_OFFICE_AFFIXES = ("특허법률사무소", "법률사무소", "특허사무소", "특허법인", "국제특허법인")


def office_core(name: str) -> str:
    """사무소명 핵심어: '5T특허법률사무소' → '5t', '특허법인 JM' → 'jm'."""
    key = agent_key(name)
    for a in sorted(_OFFICE_AFFIXES, key=len, reverse=True):
        key = key.replace(a, "")
    return key


class AgentNames:
    """대리인 표기 통일기. 먼저 등록한 표기가 표준(canonical)이 된다."""

    def __init__(self) -> None:
        self.canonical: dict[str, str] = {}

    def register(self, name: str | None) -> str | None:
        if not name:
            return None
        return self.canonical.setdefault(agent_key(name), name)

    def normalize(self, v: Any, loc: Loc | None = None, col: str | None = None) -> str | None:
        s = clean_str(v, loc, col)
        if s is None:
            return None
        canon = self.register(s)
        if canon != s and loc is not None:
            loc.auto("AGENT_ALIAS", col, s, canon)
        return canon


# ───────────────────────── 날짜·숫자 ─────────────────────────
def parse_date(v: Any, loc: Loc | None = None, col: str | None = None) -> tuple[dt.date | None, str | None]:
    """날짜 셀 → (date, raw_text). 해석 실패한 문자열은 (None, 원문) + BAD_DATE.

    - datetime/date → 그대로
    - 'YYYY.MM.DD' 등 문자 날짜 → 날짜 + DATE_TEXT(auto_fixed)
    - 숫자(시리얼) → 날짜 (범위 밖이면 BAD_DATE)
    """
    if v is None:
        return None, None
    if isinstance(v, dt.datetime):
        return v.date(), None
    if isinstance(v, dt.date):
        return v, None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        d = to_date(v)
        if d is None:
            if loc is not None:
                loc.review("BAD_DATE", col, v)
            return None, display(v)
        if loc is not None:
            loc.auto("DATE_TEXT", col, v, d)
        return d, None
    s = clean_str(v)
    if s is None:
        return None, None
    d = to_date(s, allow_serial=False)
    if d is None:
        if loc is not None:
            loc.review("BAD_DATE", col, s)
        return None, s
    if loc is not None:
        loc.auto("DATE_TEXT", col, s, d)
    return d, None


def code_text(v: Any, loc: Loc | None = None, col: str | None = None) -> str | None:
    """출원번호·등록번호 → 문자열 (1020150029876 → '1020150029876', 201510811347.9 → '201510811347.9')."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        out = int_str(v) if (isinstance(v, int) or v.is_integer()) else repr(v)
        if loc is not None:
            loc.auto("NUM_AS_TEXT", col, v, out)
        return out
    return clean_str(v)


def money(v: Any, loc: Loc | None = None, col: str | None = None) -> int | None:
    """금액 셀 → 정수 원. 공백 문자열은 None, 문자 숫자는 변환(+TEXT_AS_NUM), 해석 불가 → BAD_NUMBER."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(round(v))
    s = clean_str(v, loc, col)
    if s is None:
        return None
    t = s.replace(",", "").replace("원", "").replace("₩", "").strip()
    try:
        out = int(round(float(t)))
    except ValueError:
        if loc is not None:
            loc.review("BAD_NUMBER", col, s)
        return None
    if loc is not None:
        loc.auto("TEXT_AS_NUM", col, s, out)
    return out


def datetime_to_serial(v: dt.datetime | dt.date) -> int:
    """날짜 → 엑셀 시리얼 (1900 체계)."""
    if not isinstance(v, dt.datetime):
        v = dt.datetime(v.year, v.month, v.day)
    return (v - _SERIAL_EPOCH).days


def parse_int(v: Any) -> int | None:
    """NO 같은 정수 칸. '*13*' 같은 표식은 호출자가 먼저 strip_markers."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v) if v.is_integer() else None
    s = clean_str(v)
    if not s:
        return None
    s = s.replace("번", "").replace(",", "")
    try:
        f = float(s)
    except ValueError:
        return None
    return int(f) if f.is_integer() else None


# ───────────────────────── 포상 ─────────────────────────
REWARD_WORDS = {"무": "무", "없음": "무", "지급": "지급", "거절": "거절", "미정": "미정", "보류": "미정"}


def parse_reward(kind_cell: Any, paid_cell: Any, rtype: str, loc: Loc | None,
                 col_amount: str, col_paid: str, unit: int = 10_000) -> dict[str, Any] | None:
    """포상 T/U(출원) 또는 V/W(등록) → reward dict. 둘 다 비면 None.

    - '무' → 무, '지급' → 지급(금액 NULL), '거절' → 거절, 숫자 n → 지급 n×unit 원
    - 날짜서식이 걸린 작은 숫자(1900년대) → 숫자로 복원(REWARD_SERIAL_AS_DATE)
    - 날짜 시리얼 범위 숫자(45224 등) → 지급, 금액 NULL + REWARD_DATE_SERIAL(review)
    - 지급일: 날짜면 paid_date, 문자('무','미정리','제일',…)면 paid_raw
    """
    if (kind_cell is None or (isinstance(kind_cell, str) and not kind_cell.strip())) and \
            (paid_cell is None or (isinstance(paid_cell, str) and not paid_cell.strip())):
        return None
    # 날짜 서식이 걸린 작은 숫자(1900년대 날짜로 보이는 300 등)는 숫자로 복원
    v = kind_cell
    if isinstance(v, (dt.datetime, dt.date)) and v.year < 1960:
        serial = datetime_to_serial(v)
        if loc is not None:
            loc.auto("REWARD_SERIAL_AS_DATE", col_amount, v, serial)
        v = serial
    shared = _shared_reward(v, paid_cell, rtype)
    if shared is not None:
        rec = {"type": rtype, "status": shared["status"] or "미정", "amount": shared["amount"],
               "paid_date": shared["paid_date"], "paid_raw": shared["paid_raw"], "note": shared["note"]}
        if shared.get("issue") and loc is not None:
            if shared["issue"] == "REWARD_DATE_SERIAL":
                serial = datetime_to_serial(v) if isinstance(v, (dt.datetime, dt.date)) else v
                d = to_date(serial)
                loc.review("REWARD_DATE_SERIAL", col_amount, serial, f"지급일 {d.isoformat()}?" if d else None)
            else:
                loc.review("REWARD_UNKNOWN", col_amount, v)
        if rec["status"] == "무" and rec["paid_raw"] == "무":
            rec["paid_raw"] = None
        return rec

    # ── 대체 구현 (services.inventors.parse_reward_cell 이 없을 때) ──
    rec = {"type": rtype, "status": "미정", "amount": None, "paid_date": None, "paid_raw": None, "note": None}
    if isinstance(v, (dt.datetime, dt.date)):
        serial = datetime_to_serial(v)
        if v.year < 1960:
            if loc is not None:
                loc.auto("REWARD_SERIAL_AS_DATE", col_amount, v, serial)
            v = serial
        else:
            v = serial  # 날짜 시리얼 오입력 → 아래에서 처리
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if looks_like_date_serial(v):
            rec["status"] = "지급"
            rec["note"] = f"포상 칸 날짜 오입력({display(v)})"
            if loc is not None:
                d = to_date(v)
                loc.review("REWARD_DATE_SERIAL", col_amount, v, f"지급일 {d.isoformat()}?" if d else None)
        else:
            rec["status"] = "지급"
            rec["amount"] = int(round(float(v) * unit))
    else:
        s = clean_str(v)
        if s is None:
            rec["status"] = "미정"
        elif s in REWARD_WORDS:
            rec["status"] = REWARD_WORDS[s]
        else:
            n = parse_int(s)
            if n is not None:
                rec["status"] = "지급"
                rec["amount"] = n * unit
                if loc is not None:
                    loc.auto("TEXT_AS_NUM", col_amount, s, n)
            else:
                rec["status"] = "미정"
                rec["note"] = s
                if loc is not None:
                    loc.review("REWARD_UNKNOWN", col_amount, s)
    # 지급일
    p = paid_cell
    if isinstance(p, (dt.datetime, dt.date)):
        rec["paid_date"] = p.date() if isinstance(p, dt.datetime) else p
    elif isinstance(p, (int, float)) and not isinstance(p, bool):
        d = to_date(p)
        if d is not None:
            rec["paid_date"] = d
        else:
            rec["paid_raw"] = display(p)
    else:
        s = clean_str(p)
        if s:
            d = to_date(s, allow_serial=False)
            if d is not None:
                rec["paid_date"] = d
                if loc is not None:
                    loc.auto("DATE_TEXT", col_paid, s, d)
            else:
                rec["paid_raw"] = s
    if rec["status"] == "무" and rec["paid_raw"] == "무":
        rec["paid_raw"] = None
    return rec


def _shared_reward(value: Any, paid: Any, rtype: str) -> dict[str, Any] | None:
    """발명자/포상 WP 의 parse_reward_cell 재사용 (미구현이면 None)."""
    try:
        from app.services.inventors import parse_reward_cell
        return parse_reward_cell(value, paid, kind=rtype)
    except (ImportError, NotImplementedError):
        return None


# ───────────────────────── 발명자 ─────────────────────────
_INV_SPLIT = re.compile(r"[,.·/;\s、，]+")
_REAL_RE = re.compile(r"\(\s*실\s*\)$")


def simple_split_inventors(raw: str | None) -> list[tuple[str, str, str]]:
    """발명자 원문 → [(이름, 'REAL'|'NOMINAL', 원문토큰)] (WP5 파서가 없을 때의 대체 구현).

    '(실)' 접미는 REAL. '(실)' 앞 공백('홍길동 (실)')도 처리. 같은 이름은 첫 번째만.
    """
    if not raw:
        return []
    text = re.sub(r"\s+\(\s*실\s*\)", "(실)", nz(raw))
    out: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for tok in _INV_SPLIT.split(text):
        tok = tok.strip()
        if not tok:
            continue
        role = "REAL" if _REAL_RE.search(tok) else "NOMINAL"
        name = _REAL_RE.sub("", tok).strip()
        if not name or name in seen:
            continue
        seen.add(name)
        out.append((name, role, tok))
    return out


def suspicious_inventor(name: str) -> bool:
    """이름으로 보기 어려운 토큰: 한글 5자 이상(구분자 누락), 숫자 포함."""
    if any(ch.isdigit() for ch in name):
        return True
    hangul = sum(1 for ch in name if "가" <= ch <= "힣")
    return hangul >= 5 and hangul == len(name)


def person_key(name: str) -> str:
    """비슷한 이름 비교 키: 한글·영문만 남기고 소문자."""
    return "".join(ch for ch in name if ch.isalnum()).lower()
