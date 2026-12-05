"""원본 엑셀(최신지식재산권현황.xlsm) 시트·열 배치 상수 (DESIGN §1).

importer / exporter / tests/fixtures/make_mini.py 가 공유하는 계약.
시트는 반드시 common.find_sheet(wb, 접두어) 로 찾는다 (끝 공백 시트 존재).
"""
from __future__ import annotations

# ───────── 시트 이름(접두어) ─────────
SHEET_RECONCILE = "대사"
SHEET_SCHEDULER = "스케줄러"          # 숨김·고장 — 무시
SHEET_DEADLINE = "기한관리"           # 파생 — 무시
SHEET_LIST = "특허리스트"             # 1~12행 건수표 (검증용)
SHEET_MASTER = "특허현황"
SHEET_APP_LEDGER_PREFIX = "결제현황(출원"   # 실제: '결제현황(출원 투자-특허취득)'
SHEET_REG_LEDGER_PREFIX = "결제현황(등록"   # 실제: '결제현황(등록 지급수수-특허) ' (끝 공백!)
SHEET_AGENTS = "업체연락처"
SHEET_SEND_LIST = "특허리스트 송부"   # 숨김
SHEET_SETTINGS = "설정"               # 숨김

# 원본과 같은 전체 시트명 (내보내기·합성 픽스처용)
APP_LEDGER_SHEET_NAME = "결제현황(출원 투자-특허취득)"
REG_LEDGER_SHEET_NAME = "결제현황(등록 지급수수-특허) "

# ───────── 특허현황 ─────────
MASTER_DECOR_ROW = 1      # 장식
MASTER_GROUP_ROW = 2      # 그룹 제목
MASTER_HEADER_ROW = 3
MASTER_FIRST_DATA_ROW = 4
MASTER_SUM_LABEL = "합계"  # 섹션 끝 행 (A열 또는 다른 열)

# 열 문자 → (헤더, DB 필드). None = 가져오지 않음.
MASTER_COLUMNS: dict[str, tuple[str, str | None]] = {
    "A": ("NO.", "no"),
    "B": ("관리번호", "mgmt_no"),
    "C": ("구분", "kind"),
    "D": ("상태", "status"),
    "E": ("출원일자", "filed_date"),
    "F": ("출원번호", "app_no"),
    "G": ("등록일자", "reg_date"),
    "H": ("등록번호", "reg_no"),
    "I": ("출원인", "applicants"),
    "J": ("대리인", "agent_name"),
    "K": ("국가", "country"),
    "L": ("발명자", "inventors_raw"),
    "M": ("발명의명칭", "title"),
    "N": ("원천특허", "family_raw"),
    "O": ("장비", "equipment"),
    "P": ("비고", "remark"),
    "Q": ("사업부", "business_unit"),
    "R": ("출원비용", None),            # 계산값(SUMIFS) — 검증용
    "S": ("등록비용", "reg_cost_override"),  # 수식이 아닌 셀만
    "T": ("출원포상", "reward_app"),
    "U": ("지급일(출원)", "reward_app_paid"),
    "V": ("등록포상", "reward_reg"),
    "W": ("지급일(등록)", "reward_reg_paid"),
    "X": ("존속기간", None),            # 무시(재계산)
    "Y": ("포기/소멸일", "abandon_date"),
}
MASTER_LAST_COL = "Y"

# ───────── 결제현황 원장 (출원/등록 동일) ─────────
LEDGER_HEADER_ROW = 1
LEDGER_FIRST_DATA_ROW = 2
LEDGER_COLUMNS: dict[str, tuple[str, str]] = {
    "A": ("작성일", "written_date"),
    "B": ("NO", "no"),
    "C": ("대리인", "agent_text"),
    "D": ("권리", "kind"),
    "E": ("상태", "status_at"),
    "F": ("내용", "content"),
    "G": ("수임료", "fee"),
    "H": ("부가세", "vat"),
    "I": ("관납료&연차료", "official_fee"),
    "J": ("송금수수료", "remit_fee"),
    "K": ("합계(세액제외)", "total"),
    "L": ("입금일", "paid_date"),
    "M": ("계산서발행일", "invoice_date"),
    "N": ("영수증발행일", "receipt_date"),
    "O": ("비고", "note"),
}
LEDGER_LAST_COL = "O"     # Q열~ 메모 계산은 무시
AGENT_GIRO = "지로"        # 특허청 직납
AGENT_MARKPRO = "마크프로"  # 연차료 대행

# ───────── 업체연락처 ─────────
AGENTS_HEADER_ROWS = (2, 3)   # 2행: 대분류, 3행: 담당자 하위 헤더
AGENTS_FIRST_DATA_ROW = 4
AGENTS_COLUMNS: dict[str, str] = {
    "A": "name",          # 구분(사무소명)
    "B": "phone",
    "C": "fax",
    "D": "homepage",
    "E": "contact_name",
    "F": "contact_title",
    "G": "contact_dept",
    "H": "direct_phone",
    "I": "mobile",
    "J": "email",
    "K": "address",
    "L": "note",
}

# ───────── 설정 ─────────
SETTINGS_HEADER_ROW = 1
SETTINGS_LIST_COLUMNS: dict[str, str] = {
    "A": "kinds", "B": "statuses", "C": "countries", "D": "agents", "E": "business_units",
}
SETTINGS_RULE_COLUMNS: dict[str, str] = {"G": "country", "H": "base", "I": "rule", "J": "accuracy"}

# ───────── 대사 ─────────
RECONCILE_COLUMNS: dict[str, str] = {"A": "item", "B": "book", "C": "system", "D": "diff"}

# ───────── 특허리스트 건수표 ─────────
COUNT_TABLE_ROWS = range(1, 13)
