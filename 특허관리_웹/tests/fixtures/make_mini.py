r"""합성 엑셀 픽스처 생성기 → tests/fixtures/mini.xlsx

실제 원본(최신지식재산권현황.xlsm)의 **구조만** 흉내 낸 가짜 데이터다 (DESIGN §1).
이름·연락처·번호는 모두 가공의 값이다. 실데이터를 절대 넣지 말 것.

재현하는 특이점
- 시트 10개, 순서·이름 동일 (등록 원장 시트명 끝 공백, 숨김 시트 3개)
- 특허현황: 1행 장식, 2행 그룹제목, 3행 헤더, 4행~ 데이터, 세로 4섹션 + 섹션별 '합계' 행
  (합계 라벨이 A열이 아닌 B열에 있는 섹션 포함)
- 특허 섹션 안에 잘못 들어간 상표 행(C열='상표'), (특허, NO 9) 중복, 빈 예비행(NO 11·12)
- '(실)' 발명자, 구분자 혼재(, . · / ; 공백), 등록일 텍스트 '6,17 메일', 원천특허 '1번'
- 포상 T/V: '무' / '지급' / 100 / 300 / '거절' / 45224(날짜시리얼 오입력), 지급일 '무'·'미정리'·'제일'
- R/S 열 SUMIFS 수식, S 열 하드코딩 값 2건(포기·이전)
- 원장: total_only(2017년 이전 K만), H=G*0.1 수식/값 혼재, K=SUM 수식, '*' 표식(*특허*, *13*),
  대리인 대소문자 변형(jm특허/JM특허), 공백 문자열 셀, '지로'·'마크프로', Q열~ 메모 계산(무시 대상)
- 업체연락처: 2~3행 2단 헤더, 가짜 연락처
- 설정: A~E 목록, G~J 연차료 규칙표 / 대사: 장부·경영지원(수식)·차이 / 특허리스트: 1~12행 건수표

    .venv\Scripts\python.exe tests\fixtures\make_mini.py      → mini.xlsx 생성 + 기대값 출력
    from make_mini import expected; expected()                 → 테스트용 기대값 dict
"""
from __future__ import annotations

import sys
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

OUT = Path(__file__).resolve().parent / "mini.xlsx"

APP_SHEET = "결제현황(출원 투자-특허취득)"
REG_SHEET = "결제현황(등록 지급수수-특허) "   # 끝 공백 — 원본과 동일
MASTER = "특허현황"

D = lambda y, m, d: datetime(y, m, d)  # noqa: E731

# ─────────────────────────────────────────────────────────────
# 특허현황 데이터
# 키: A..Y 중 필요한 것만. '_s' = S열 하드코딩 값(없으면 수식), '_placeholder' = 빈 예비행
# ─────────────────────────────────────────────────────────────
APPLICANT = "(주)테스트전자"

SECTIONS: list[tuple[str, str, list[dict]]] = [
    # (섹션 구분, 합계 라벨 열, 행들)
    ("특허", "A", [
        dict(A=1, B="TP-P-001", C="특허", D="등록", E=D(2015, 3, 2), F=1020150029876, G=D(2016, 8, 10), H="10-1650001",
             J="가나특허", K="한국", L="홍길동(실), 김철수", M="반도체 웨이퍼 세정 장치", O="WET-100", P="H01L 21/67",
             Q="반도체", T=100, U=D(2015, 5, 30), V=300, W=D(2016, 10, 1)),
        dict(A=2, B="TP-P-002", C="특허", D="등록", E=D(2016, 1, 15), F="15/123,456", G=D(2018, 4, 3), H="US 9,999,001",
             J="마바국제특허", K="미국", L="이영희.박민수", M="웨이퍼 세정 장치 및 방법", N="1번", Q="반도체",
             T="무", U="무", V="지급", W="미정리"),
        dict(A=3, B="TP-P-003", C="특허", D="등록", E=D(2016, 2, 1), F="2016-012345", G="6,17 메일", H="JP 6000001",
             J="마바국제특허", K="일본", L="최가나·정다라/오마바(실)", M="세정액 순환 구조", N="1번", Q="반도체",
             T="지급", U="제일", V=45224),
        dict(A=4, B="TP-P-004", C="특허", D="출원", E=D(2025, 11, 20), F=1020250170001,
             J="다라특허법인", K="한국", L="한빛 윤슬", M="가스 공급 밸브 제어 방법", Q="GE(PSC)", T=100),
        dict(A=5, B="TP-P-005", C="특허", D="공개", E=D(2023, 5, 10), F="CN202310500001.X",
             J="JM특허", K="중국", L="김철수", M="플라즈마 챔버 라이너", Q="GE"),
        dict(A=6, B="TP-P-006", C="특허", D="포기", E=D(2012, 1, 5), F=1020120001111, G=D(2013, 3, 1), H="10-1250001",
             J="가나특허", K="한국", L="홍길동", M="구형 배기 장치", Q="반도체", T="무", V="무", Y=D(2022, 3, 1),
             _s=1250000),
        dict(A=7, B="TP-P-007", C="특허", D="이전", E=D(2014, 7, 7), F="103123456", G=D(2015, 9, 9), H="I 500001",
             J="다라특허법인", K="대만", L="이영희", M="반송 로봇 핸드", P="타사 양도", Q="GE", _s=880000),
        dict(A=8, B="TP-P-008", C="특허", D="거절", E=D(2019, 9, 9), F="DE102019000001",
             J="마바국제특허", K="독일", L="박민수(실)/최가나", M="진공 펌프 소음 저감", Q="GE(PSC)", V="거절"),
        dict(A=9, B="TP-P-009", C="특허", D="등록", E=D(2017, 4, 4), F="DE102017000009", G=D(2020, 2, 2), H="DE 10 2017 000 009",
             J="마바국제특허", K="독일", L="정다라", M="정전척 냉각 구조", Q="반도체", T=100, U=D(2017, 6, 1)),
        # NO 9 중복 (원본의 NO 400 중복 재현)
        dict(A=9, B="TP-P-009E", C="특허", D="등록", E=D(2017, 4, 4), F="EP17000009", G=D(2020, 5, 5), H="EP 3 000 009",
             J="마바국제특허", K="유럽", L="정다라", M="정전척 냉각 구조", N="9번", Q="반도체"),
        # 특허 섹션에 잘못 들어간 상표 행 → 구분은 C열 기준으로 '상표'
        dict(A=10, B="TP-T-010", C="상표", D="등록", E=D(2015, 1, 10), F=4020150000010, G=D(2016, 1, 20), H="40-1100010",
             J="가나특허", K="한국", M="테스트마크 (도형)", Q="반도체"),
        # 빈 예비행 (구분/출원인/대리인/사업부만)
        dict(A=11, C="특허", I=APPLICANT, J="가나특허", Q="반도체", _placeholder=True),
        dict(A=12, C="특허", I=APPLICANT, J="가나특허", Q="반도체", _placeholder=True),
        dict(A=13, B="TP-P-013", C="특허", D="소멸", E=D(2018, 8, 8), F="PCT/KR2018/000013",
             J="가나특허", K="PCT", L="윤슬", M="배기 가스 정화 시스템", Q="GE", Y=D(2021, 2, 8)),
        dict(A=14, B="TP-P-014", C="특허", D="취소", E=D(2010, 10, 10), F=1020100010014, G=D(2012, 12, 12), H="10-1200014",
             J="다라특허법인", K="한국", L="홍길동(실)", M="웨이퍼 정렬 장치", Q="반도체", Y=D(2020, 1, 1)),
        dict(A=15, B="TP-P-015", C="특허", D="등록", E=D(2018, 3, 3), F="107100015", G=D(2019, 11, 11), H="I 650015",
             J="다라특허법인", K="대만", L="김철수, 이영희(실); 박민수", M="히터 블록 온도 균일화", Q="반도체",
             T=300, U=D(2018, 5, 1), V=100, W=D(2020, 1, 15)),
    ]),
    ("실용신안", "A", [
        dict(A=1, B="TP-U-001", C="실용신안", D="등록", E=D(2018, 6, 6), F=2020180000101, G=D(2019, 1, 1), H="20-0490001",
             J="가나특허", K="한국", L="오마바", M="공구 거치대", Q="GE", T="무"),
        dict(A=2, B="TP-U-002", C="실용신안", D="출원", E=D(2025, 1, 10), F=2020250000102,
             J="가나특허", K="한국", L="한빛", M="케이블 정리 클립", Q="GE"),
    ]),
    ("상표", "B", [   # 합계 라벨이 B열
        dict(A=1, B="TP-T-001", C="상표", D="등록", E=D(2014, 4, 4), F=4020140000001, G=D(2015, 5, 5), H="40-1000001",
             J="JM특허", K="한국", M="TESTCO", Q="반도체"),
        dict(A=2, B="TP-T-002", C="상표", D="출원", E=D(2025, 6, 1), F="98/000,002",
             J="마바국제특허", K="미국", M="TESTCO (로고)", Q="반도체"),
        dict(A=3, B="TP-T-003", C="상표", D="등록", E=D(2016, 3, 3), F="CN20160003", G=D(2017, 7, 7), H="CN 20000003",
             J="jm특허", K="중국", M="테스트코", Q="GE"),
    ]),
    ("디자인", "B", [
        dict(A=1, B="TP-D-001", C="디자인", D="등록", E=D(2019, 2, 2), F=3020190000001, G=D(2020, 3, 3), H="30-1050001",
             J="다라특허법인", K="한국", L="최가나(실)", M="반도체 장비 커버", Q="반도체"),
        dict(A=2, B="TP-D-002", C="디자인", D="포기", E=D(2019, 5, 5), F="2019-010002",
             J="마바국제특허", K="일본", L="최가나", M="반도체 장비 커버", Q="반도체", Y=D(2021, 5, 5)),
    ]),
]

MASTER_HEADERS = ["NO.", "관리번호", "구분", "상태", "출원일자", "출원번호", "등록일자", "등록번호", "출원인", "대리인",
                  "국가", "발명자", "발명의명칭", "원천특허", "장비", "비고", "사업부", "출원비용", "등록비용",
                  "출원포상", "지급일(출원)", "등록포상", "지급일(등록)", "존속기간", "포기/소멸일"]
MASTER_GROUPS = {"A": ("기본정보", "D"), "E": ("출원", "F"), "G": ("등록", "H"), "I": ("관계", "L"),
                 "M": ("내용", "Q"), "R": ("비용", "S"), "T": ("포상", "W"), "X": ("기간", "Y")}

# ─────────────────────────────────────────────────────────────
# 원장 데이터: (작성일, NO, 대리인, 권리, 상태, 내용, 수임료, 부가세, 관납료, 송금수수료, K, 입금일, 계산서, 영수증, 비고)
#   vat: 'f' = '=G*0.1' 수식, 숫자 = 값, None = 빈칸
#   K  : None = '=SUM(G,I,J)' 수식(기대값은 G+I+J), 숫자 = total_only 값(그 행은 G~J 빈칸)
# ─────────────────────────────────────────────────────────────
APP_ROWS: list[tuple] = [
    # 2017년 이전 — 합계(K)만 있는 total_only 행
    (D(2012, 1, 20), 6, "가나특허", "특허", "출원", "출원 비용 일체", None, None, None, None, 1500000, None, None, None, None),
    (D(2014, 4, 10), 10, "가나특허", "상표", "출원", "상표 출원", None, None, None, None, 420000, None, None, None, None),
    (D(2014, 8, 1), 7, "다라특허법인", "특허", "출원", "대만 출원", None, None, None, None, 2300000, None, None, None, None),
    (D(2015, 3, 10), 1, "가나특허", "특허", "출원", "출원 비용", None, None, None, None, 1850000, None, None, None, None),
    (D(2016, 2, 3), 2, "마바국제특허", "특허", "출원", "미국 출원(우선권)", None, None, None, None, 6200000, None, None, None, None),
    # 2017년 이후 — 상세 금액
    (D(2017, 4, 20), 9, "마바국제특허", "특허", "출원", "독일 출원", 2000000, "f", 450000, 25000, None, D(2017, 5, 2), D(2017, 4, 25), None, None),
    (D(2017, 4, 20), 9, "마바국제특허", "특허", "출원", "유럽 출원", 2500000, "f", 1300000, 25000, None, D(2017, 5, 2), None, None, "EP"),
    (D(2018, 3, 15), 15, "다라특허법인", "특허", "출원", "대만 출원", 1200000, 120000, 150000, 20000, None, D(2018, 4, 1), D(2018, 3, 20), None, None),
    (D(2018, 6, 20), 1, "가나특허", "실용신안", "출원", "실용신안 출원", 500000, "f", 46000, None, None, D(2018, 7, 1), None, None, None),
    (D(2018, 8, 20), 13, "가나특허", "특허", "출원", "PCT 국제출원", 1800000, "f", 1100000, None, None, D(2018, 9, 3), None, None, "  "),
    (D(2019, 2, 10), 1, "다라특허법인", "디자인", "출원", "디자인 출원", 350000, "f", 94000, None, None, D(2019, 2, 28), None, None, None),
    (D(2019, 5, 20), 2, "마바국제특허", "디자인", "출원", "일본 디자인 출원", 900000, 90000, 160000, 25000, None, None, None, None, None),
    (D(2019, 9, 20), 8, "마바국제특허", "특허", "출원", "독일 출원", 2100000, "f", 500000, 25000, None, D(2019, 10, 5), None, None, None),
    (D(2019, 12, 1), 8, "지로", "특허", "출원", "심사청구료(직납)", None, None, 143000, None, None, D(2019, 12, 1), None, None, "특허청 직납"),
    (D(2023, 5, 12), 5, "jm특허", "특허", "출원", "중국 출원", 1600000, "f", 300000, 20000, None, D(2023, 6, 1), D(2023, 5, 20), None, None),
    (D(2023, 6, 1), 5, "JM특허", "*특허*", "출원", "번역료 추가", 400000, "f", None, None, None, D(2023, 6, 20), None, None, "표식 있음"),
    (D(2025, 1, 15), 2, "가나특허", "실용신안", "출원", "실용신안 출원", 450000, "f", 46000, None, None, D(2025, 2, 1), None, None, None),
    (D(2025, 6, 5), 2, "마바국제특허", "상표", "출원", "미국 상표 출원", 700000, 70000, 350000, 25000, None, None, None, None, None),
    (D(2025, 11, 25), 4, "다라특허법인", "특허", "출원", "출원 비용", 1500000, "f", 46000, None, None, None, None, None, None),
    (D(2025, 11, 25), "*13*", "가나특허", "특허", "출원", "PCT 국내단계 검토", 300000, "f", None, None, None, None, None, None, None),
]

REG_ROWS: list[tuple] = [
    (D(2013, 3, 5), 6, "가나특허", "특허", "포기", "등록료(1~3년)", None, None, None, None, 320000, None, None, None, None),
    (D(2016, 1, 25), 10, "가나특허", "상표", "등록", "상표 등록료", None, None, None, None, 260000, None, None, None, None),
    (D(2016, 8, 20), 1, "가나특허", "특허", "등록", "등록료(1~3년)", 200000, "f", 210000, None, None, D(2016, 9, 1), None, None, None),
    (D(2019, 8, 1), 1, "마크프로", "특허", "등록", "4년차 연차료", 30000, "f", 140000, None, None, D(2019, 8, 5), None, None, "연차료 대행"),
    (D(2020, 8, 1), 1, "마크프로", "특허", "등록", "5년차 연차료", 30000, "f", 140000, None, None, D(2020, 8, 5), None, None, None),
    (D(2018, 4, 20), 2, "마바국제특허", "특허", "등록", "미국 등록(issue fee)", 800000, "f", 1200000, 25000, None, D(2018, 5, 1), None, None, None),
    (D(2021, 10, 1), 2, "마크프로", "특허", "등록", "유지료 1차(3.5년)", 50000, "f", 2100000, 25000, None, D(2021, 10, 10), None, None, None),
    (D(2019, 7, 1), 3, "마바국제특허", "특허", "등록", "일본 등록료", 600000, "f", 400000, 25000, None, D(2019, 7, 15), None, None, None),
    (D(2015, 9, 20), 7, "다라특허법인", "특허", "이전", "대만 등록료", 500000, "f", 300000, 20000, None, None, None, None, None),
    (D(2019, 3, 1), 7, "다라특허법인", "특허", "등록", "대만 연차료", 80000, "f", 90000, 20000, None, None, None, None, "이전 전 납부"),
    (D(2020, 2, 20), 9, "마바국제특허", "특허", "등록", "독일 연차료 3년차", 100000, "f", 200000, 25000, None, D(2020, 3, 1), None, None, None),
    (D(2020, 6, 1), 9, "마바국제특허", "특허", "등록", "유럽 등록·validation", 1500000, "f", 900000, 25000, None, D(2020, 6, 15), None, None, None),
    (D(2019, 11, 25), 15, "다라특허법인", "특허", "등록", "대만 등록료", 400000, 40000, 250000, 20000, None, D(2019, 12, 5), None, None, None),
    (D(2019, 1, 10), 1, "가나특허", "실용신안", "등록", "실용신안 등록료", 100000, "f", 60000, None, None, D(2019, 1, 20), None, None, None),
    (D(2015, 5, 20), 1, "JM특허", "상표", "등록", "상표 등록료", 150000, "f", 211000, None, None, D(2015, 6, 1), None, None, None),
    (D(2025, 5, 1), 1, "jm특허", "상표", "등록", "상표 존속기간 갱신", 200000, "f", 310000, None, None, D(2025, 5, 10), None, None, " "),
    (D(2017, 7, 20), 3, "JM특허", "상표", "등록", "중국 상표 등록", 300000, "f", 150000, 20000, None, None, None, None, None),
    (D(2020, 3, 10), 1, "지로", "디자인", "등록", "디자인 등록료(직납)", None, None, 75000, None, None, D(2020, 3, 10), None, None, "특허청 직납"),
]

AGENTS = [
    # 구분, 전화, FAX, 홈페이지, 이름, 직급, 부서, 직통, 핸드폰, 이메일, 주소, 비고
    ("가나특허", "02-0000-1000", "02-0000-1001", "www.example.com/gana", "가담당", "변리사", "특허팀",
     "02-0000-1010", "010-0000-0001", "gana@example.com", "서울시 가상구 테스트로 1", None),
    ("다라특허법인", "02-0000-2000", "02-0000-2001", "www.example.com/dara", "다담당", "과장", "해외팀",
     "02-0000-2010", "010-0000-0002", "dara@example.com", "서울시 가상구 테스트로 2", None),
    ("마바국제특허", "02-0000-3000", None, "www.example.com/maba", "마담당", "실장", "국제팀",
     "02-0000-3010", "010-0000-0003", "maba@example.com", "서울시 가상구 테스트로 3", "해외 출원 전담"),
    ("JM특허", "031-000-4000", "031-000-4001", None, "제담당", "대리", None,
     None, "010-0000-0004", "jm@example.com", "경기도 가상시 예시로 4", "jm특허 표기 혼용"),
    ("마크프로", "02-0000-5000", None, "www.example.com/markpro", "연담당", "주임", "연차관리팀",
     "02-0000-5010", "010-0000-0005", "markpro@example.com", None, "연차료 대행"),
]

SETTINGS_LISTS = {
    "A": ("구분", ["특허", "실용신안", "디자인", "상표"]),
    "B": ("상태", ["출원", "공개", "등록", "거절", "포기", "취소", "이전", "소멸", "말소"]),
    "C": ("국가", ["한국", "독일", "미국", "중국", "일본", "대만", "PCT", "유럽"]),
    "D": ("대리인", ["가나특허", "다라특허법인", "마바국제특허", "JM특허", "마크프로", "지로"]),
    "E": ("사업부", ["반도체", "GE(PSC)", "GE"]),
}
SETTINGS_RULES = [
    ("국가", "기준일", "규칙", "정확도"),
    ("한국", "등록일", "매년(4년차~)", "높음"),
    ("미국", "등록일", "3.5/7.5/11.5년", "높음"),
    ("일본", "등록일", "매년(4년차~)", "중간"),
    ("대만", "등록일", "매년(4년차~)", "중간"),
    ("중국", "출원일", "매년", "중간"),
    ("독일", "출원일", "매년(3년차~)", "중간"),
    ("유럽", "출원일", "매년(3년차~)", "낮음"),
    ("PCT", "-", "해당없음", "-"),
]
RECONCILE_BOOK = {  # 장부(수기) 금액 — 일부러 경영지원 값과 조금 다르게
    ("특허", "등록"): 17000000, ("특허", "출원중"): 1500000,
    ("실용신안", "등록"): 500000, ("실용신안", "출원중"): 500000,
    ("상표", "등록"): 400000, ("상표", "출원중"): 1100000,
    ("디자인", "등록"): 450000, ("디자인", "출원중"): 0,
}
COUNTRIES = ["한국", "독일", "미국", "중국", "일본", "대만", "PCT", "유럽"]
KINDS = ["특허", "실용신안", "디자인", "상표"]

# 스타일
F_HEAD = PatternFill("solid", fgColor="D9E1F2")
F_GROUP = PatternFill("solid", fgColor="B4C6E7")
F_SUM = PatternFill("solid", fgColor="FFF2CC")
F_TITLE = PatternFill("solid", fgColor="1F3864")
B_THIN = Border(*(Side(style="thin", color="999999"),) * 4)
BOLD = Font(bold=True)
DATE_FMT = "yyyy-mm-dd"
WON_FMT = "#,##0"


# ─────────────────────────────────────────────────────────────
def _row_total(r: tuple) -> int:
    """원장 행의 K 기대값."""
    if r[10] is not None:
        return int(r[10])
    return int((r[6] or 0) + (r[8] or 0) + (r[9] or 0))


def _clean_kind(v) -> str:
    return str(v).replace("*", "").strip()


def _clean_no(v):
    return int(str(v).replace("*", "").strip())


def expected() -> dict:
    """테스트용 기대값 (임포터·비용 계산 검증)."""
    patents = [(kind_sec, r) for kind_sec, _, rows in SECTIONS for r in rows]
    app_total = sum(_row_total(r) for r in APP_ROWS)
    reg_total = sum(_row_total(r) for r in REG_ROWS)
    app_by_key: dict[tuple[str, int], int] = defaultdict(int)
    for r in APP_ROWS:
        app_by_key[(_clean_kind(r[3]), _clean_no(r[1]))] += _row_total(r)
    reg_by_key_status: dict[tuple[str, int, str], int] = defaultdict(int)
    for r in REG_ROWS:
        reg_by_key_status[(_clean_kind(r[3]), _clean_no(r[1]), r[4])] += _row_total(r)
    reg_cost: dict[tuple[str, int], int] = {}
    for _, r in patents:
        if r.get("_placeholder"):
            continue
        key = (r["C"], r["A"])
        reg_cost[key] = r["_s"] if "_s" in r else reg_by_key_status.get((r["C"], r["A"], r.get("D")), 0)
    by_kind = defaultdict(int)
    for _, r in patents:
        by_kind[r["C"]] += 1
    return {
        "sheet_names": SHEET_ORDER,
        "patent_rows": len(patents),                      # 23 (예비행 포함)
        "placeholder_rows": sum(1 for _, r in patents if r.get("_placeholder")),
        "by_kind_c_column": dict(by_kind),                 # C열 기준 (상표 1건이 특허 섹션에 있음)
        "duplicate_keys": [("특허", 9)],
        "misplaced": [("특허", "상표", 10)],               # (섹션, 실제 구분, NO)
        "text_reg_dates": ["6,17 메일"],
        "reg_cost_override": {("특허", 6): 1250000, ("특허", 7): 880000},
        "app_ledger_rows": len(APP_ROWS),
        "reg_ledger_rows": len(REG_ROWS),
        "app_total": app_total,
        "reg_total": reg_total,
        "total_only_rows": {"APP": sum(1 for r in APP_ROWS if r[10] is not None),
                            "REG": sum(1 for r in REG_ROWS if r[10] is not None)},
        "app_cost": dict(app_by_key),
        "reg_cost": reg_cost,
        "agents": [a[0] for a in AGENTS],
        "reconcile_book": dict(RECONCILE_BOOK),
    }


SHEET_ORDER = ["대사", "스케줄러", "기한관리", "특허리스트", MASTER, APP_SHEET, REG_SHEET, "업체연락처", "특허리스트 송부", "설정"]


def _hdr(ws, row: int, values: list, fill=F_HEAD, start_col: int = 1) -> None:
    for i, v in enumerate(values, start=start_col):
        c = ws.cell(row=row, column=i, value=v)
        c.fill, c.font, c.border = fill, BOLD, B_THIN
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _q(name: str) -> str:
    """수식용 시트 참조 ('…'!)."""
    return "'" + name.replace("'", "''") + "'!"


def build_master(ws) -> list[int]:
    """특허현황 시트. 반환: 합계 행 번호 목록."""
    ws["A1"] = "지식재산권 현황 (합성 테스트 데이터 — 실데이터 아님)"
    ws["A1"].font = Font(bold=True, size=14, color="FFFFFF")
    ws["A1"].fill = F_TITLE
    ws.merge_cells("A1:Y1")
    for col, (label, end) in MASTER_GROUPS.items():
        ws[f"{col}2"] = label
        ws.merge_cells(f"{col}2:{end}2")
        ws[f"{col}2"].fill, ws[f"{col}2"].font = F_GROUP, BOLD
        ws[f"{col}2"].alignment = Alignment(horizontal="center")
    _hdr(ws, 3, MASTER_HEADERS)
    ws.freeze_panes = "C4"

    app_q, reg_q = _q(APP_SHEET), _q(REG_SHEET)
    row = 4
    sum_rows: list[int] = []
    for _kind, sum_col, rows in SECTIONS:
        first = row
        for r in rows:
            for col, v in r.items():
                if col.startswith("_"):
                    continue
                c = ws[f"{col}{row}"]
                c.value = v
                if isinstance(v, datetime):
                    c.number_format = DATE_FMT
            if "I" not in r:   # 출원인 기본값
                ws[f"I{row}"] = APPLICANT if r["C"] != "상표" or r.get("K") == "한국" else f"{APPLICANT}, 테스트홀딩스"
            # R: 출원비용 SUMIFS / S: 등록비용 SUMIFS (또는 하드코딩)
            ws[f"R{row}"] = f"=SUMIFS({app_q}K:K,{app_q}B:B,A{row},{app_q}D:D,C{row})"
            if "_s" in r:
                ws[f"S{row}"] = r["_s"]
            else:
                ws[f"S{row}"] = f"=SUMIFS({reg_q}K:K,{reg_q}B:B,A{row},{reg_q}D:D,C{row},{reg_q}E:E,{MASTER}!D{row})"
            ws[f"R{row}"].number_format = ws[f"S{row}"].number_format = WON_FMT
            # X: 존속기간(무시 대상) — 원본처럼 수식
            if not r.get("_placeholder") and r.get("E"):
                ws[f"X{row}"] = f'=IF(E{row}="","",EDATE(E{row},240))'
            row += 1
        # 합계 행
        ws[f"{sum_col}{row}"] = "합계"
        ws[f"R{row}"] = f"=SUM(R{first}:R{row - 1})"
        ws[f"S{row}"] = f"=SUM(S{first}:S{row - 1})"
        for col in ("A", "B", "R", "S"):
            ws[f"{col}{row}"].fill, ws[f"{col}{row}"].font = F_SUM, BOLD
        sum_rows.append(row)
        row += 1

    widths = {"A": 6, "B": 11, "C": 8, "D": 7, "E": 11, "F": 18, "G": 11, "H": 16, "I": 14, "J": 13, "K": 7,
              "L": 24, "M": 28, "N": 8, "O": 9, "P": 12, "Q": 9, "R": 12, "S": 12, "T": 8, "U": 11, "V": 8,
              "W": 11, "X": 11, "Y": 11}
    for col, w in widths.items():
        ws.column_dimensions[col].width = w
    return sum_rows


def build_ledger(ws, rows: list[tuple]) -> None:
    headers = ["작성일", "NO", "대리인", "권리", "상태", "내용", "수임료", "부가세", "관납료&연차료", "송금수수료",
               "합계(세액제외)", "입금일", "계산서발행일", "영수증발행일", "비고"]
    _hdr(ws, 1, headers)
    ws.freeze_panes = "A2"
    for i, r in enumerate(rows, start=2):
        (wd, no, agent, kind, status, content, fee, vat, off, remit, k, paid, inv, rcpt, note) = r
        vals = [wd, no, agent, kind, status, content, fee, None, off, remit, None, paid, inv, rcpt, note]
        for col, v in enumerate(vals, start=1):
            c = ws.cell(row=i, column=col, value=v)
            if isinstance(v, datetime):
                c.number_format = DATE_FMT
        ws.cell(row=i, column=8, value=(f"=G{i}*0.1" if vat == "f" else vat))
        ws.cell(row=i, column=11, value=(k if k is not None else f"=SUM(G{i},I{i},J{i})"))
        for col in (7, 8, 9, 10, 11):
            ws.cell(row=i, column=col).number_format = WON_FMT
    # Q열~ : 담당자 메모 계산 (가져오기에서 무시해야 함)
    ws["Q1"] = "메모(분기합)"
    ws["Q2"] = "=SUM(K2:K10)"
    ws["R1"] = "확인"
    ws["R2"] = "OK"
    ws["Q4"] = "※ 3월분 재확인"
    for col, w in zip("ABCDEFGHIJKLMNO", (11, 6, 13, 8, 6, 24, 11, 10, 12, 10, 13, 11, 11, 11, 12)):
        ws.column_dimensions[col].width = w


def build_agents(ws) -> None:
    ws["A1"] = "업체 연락처"
    ws["A1"].font = Font(bold=True, size=13)
    _hdr(ws, 2, ["구분", "전화", "FAX", "홈페이지", "담당자", None, None, None, None, None, "주소", "비고"])
    ws.merge_cells("E2:J2")
    for col in ("A", "B", "C", "D", "K", "L"):
        ws.merge_cells(f"{col}2:{col}3")
    _hdr(ws, 3, ["이름", "직급", "부서", "직통", "핸드폰", "이메일"], start_col=5)
    for i, a in enumerate(AGENTS, start=4):
        for col, v in enumerate(a, start=1):
            ws.cell(row=i, column=col, value=v)


def build_settings(ws) -> None:
    for col, (head, values) in SETTINGS_LISTS.items():
        ws[f"{col}1"] = head
        ws[f"{col}1"].font = BOLD
        for i, v in enumerate(values, start=2):
            ws[f"{col}{i}"] = v
    for i, rule in enumerate(SETTINGS_RULES, start=1):
        for j, v in enumerate(rule):
            c = ws.cell(row=i, column=7 + j, value=v)
            if i == 1:
                c.font = BOLD


def build_reconcile(ws) -> None:
    _hdr(ws, 1, ["항목", "장부", "경영지원", "차이"])
    row = 2
    for st in ("등록", "출원", "포기", "이전", "취소", "거절", "소멸"):
        ws[f"A{row}"] = f"{st} 건수"
        ws[f"C{row}"] = f'=COUNTIF({MASTER}!D:D,"{st}")'
        row += 1
    row += 1
    label = {"특허": ("특허권(등록)", "특허 출원중"), "실용신안": ("실용신안권(등록)", "실용신안 출원중"),
             "상표": ("상표권(등록)", "상표 출원중"), "디자인": ("디자인권(등록)", "디자인 출원중")}
    for kind in ("특허", "실용신안", "상표", "디자인"):
        for scope, lab, st in (("등록", label[kind][0], "등록"), ("출원중", label[kind][1], "출원")):
            ws[f"A{row}"] = lab
            ws[f"B{row}"] = RECONCILE_BOOK[(kind, scope)]
            ws[f"C{row}"] = f'=SUMIFS({MASTER}!R:R,{MASTER}!C:C,"{kind}",{MASTER}!D:D,"{st}")'
            ws[f"D{row}"] = f"=B{row}-C{row}"
            for col in "BCD":
                ws[f"{col}{row}"].number_format = WON_FMT
            row += 1
    ws.column_dimensions["A"].width = 18
    for col in "BCD":
        ws.column_dimensions[col].width = 14


def build_count_table(ws) -> None:
    """특허리스트 1~12행 건수표 (원본 버그 재현: 실용신안 열 항상 0, 상표 등록 한국 하드코딩)."""
    ws["A1"] = "국가"
    ws.merge_cells("A1:A2")
    col = 2
    for kind in KINDS + ["합계"]:
        ws.cell(row=1, column=col, value=kind)
        ws.merge_cells(start_row=1, start_column=col, end_row=1, end_column=col + 1)
        ws.cell(row=2, column=col, value="출원")
        ws.cell(row=2, column=col + 1, value="등록")
        col += 2
    for r in (1, 2):
        for c in range(1, col):
            ws.cell(row=r, column=c).fill = F_HEAD
            ws.cell(row=r, column=c).font = BOLD
    m = MASTER
    for i, country in enumerate(COUNTRIES, start=3):
        ws.cell(row=i, column=1, value=country)
        c = 2
        for kind in KINDS:
            for st in ("출원", "등록"):
                if kind == "실용신안":
                    # 원본 버그: 구분 조건이 '실용' 으로 되어 항상 0
                    f = f'=COUNTIFS({m}!$K:$K,$A{i},{m}!$C:$C,"실용",{m}!$D:$D,"{st}")'
                elif kind == "상표" and st == "등록" and country == "한국":
                    f = 2   # 원본 버그: 하드코딩
                else:
                    f = f'=COUNTIFS({m}!$K:$K,$A{i},{m}!$C:$C,"{kind}",{m}!$D:$D,"{st}")'
                ws.cell(row=i, column=c, value=f)
                c += 1
        L = get_column_letter
        ws.cell(row=i, column=c, value=f"={L(2)}{i}+{L(4)}{i}+{L(6)}{i}+{L(8)}{i}")
        ws.cell(row=i, column=c + 1, value=f"={L(3)}{i}+{L(5)}{i}+{L(7)}{i}+{L(9)}{i}")
    total_row = 3 + len(COUNTRIES)
    ws.cell(row=total_row, column=1, value="합계").font = BOLD
    for c in range(2, col):
        L = get_column_letter(c)
        ws.cell(row=total_row, column=c, value=f"=SUM({L}3:{L}{total_row - 1})")
    ws.cell(row=12, column=1, value="※ 건수는 특허현황 기준 자동 계산")
    # 14행~ 검색 화면(무시 대상)
    ws["A14"] = "검색어"
    ws["B14"] = ""
    _hdr(ws, 15, ["NO.", "구분", "상태", "국가", "발명의명칭"])


def build_send_list(ws) -> None:
    _hdr(ws, 1, ["NO.", "구분", "상태", "출원일자", "출원번호", "등록일자", "등록번호", "국가", "발명의명칭"])
    ws["A2"] = f"={MASTER}!A4"


def build_deadline(ws) -> None:
    _hdr(ws, 1, ["NO.", "구분", "국가", "등록일자", "다음 납기", "D-day"])
    ws["A2"] = f"={MASTER}!A4"
    ws["E2"] = f"=EDATE({MASTER}!G4,36)"
    ws["F2"] = "=E2-TODAY()"


def build(path: str | Path = OUT) -> dict:
    """mini.xlsx 생성. 반환: expected()."""
    wb = Workbook()
    wb.remove(wb.active)
    sheets = {name: wb.create_sheet(name) for name in SHEET_ORDER}

    build_reconcile(sheets["대사"])
    sch = sheets["스케줄러"]
    sch["A1"] = "스케줄러 (사용 안 함)"
    sch["A2"] = "#REF!"
    sch.sheet_state = "hidden"
    build_deadline(sheets["기한관리"])
    build_count_table(sheets["특허리스트"])
    build_master(sheets[MASTER])
    build_ledger(sheets[APP_SHEET], APP_ROWS)
    build_ledger(sheets[REG_SHEET], REG_ROWS)
    build_agents(sheets["업체연락처"])
    build_send_list(sheets["특허리스트 송부"])
    sheets["특허리스트 송부"].sheet_state = "hidden"
    build_settings(sheets["설정"])
    sheets["설정"].sheet_state = "hidden"
    wb.active = SHEET_ORDER.index(MASTER)

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return expected()


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else OUT
    exp = build(out)
    print(f"생성: {out}")
    for k in ("patent_rows", "placeholder_rows", "by_kind_c_column", "app_ledger_rows", "reg_ledger_rows",
              "app_total", "reg_total", "total_only_rows"):
        print(f"  {k}: {exp[k]}")
