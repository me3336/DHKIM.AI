"""WP5 — 발명자 문자열 파서·포상 셀 파서 단위 테스트."""
from __future__ import annotations

from datetime import date, datetime

import pytest

from app.services.inventors import InventorToken, parse_inventors, parse_reward_cell


def names(raw):
    return [(t.name, t.role) for t in parse_inventors(raw)]


R, N = "REAL", "NOMINAL"


@pytest.mark.parametrize("raw, expected", [
    # 기본 예시
    ("정수현(실) 최미정(실) 이병우(실)", [("정수현", R), ("최미정", R), ("이병우", R)]),
    ("김종현,이상식,박OO", [("김종현", N), ("이상식", N), ("박OO", N)]),
    ("홍길동(실), 김철수", [("홍길동", R), ("김철수", N)]),
    ("이영희.박민수", [("이영희", N), ("박민수", N)]),
    ("최가나·정다라/오마바(실)", [("최가나", N), ("정다라", N), ("오마바", R)]),
    ("한빛 윤슬", [("한빛", N), ("윤슬", N)]),
    ("홍길동;김철수 ; 이영희", [("홍길동", N), ("김철수", N), ("이영희", N)]),
    # 줄바꿈·여러 공백·앞뒤 구분자
    ("\n이영희\n박민수\n", [("이영희", N), ("박민수", N)]),
    ("  홍길동 ,, 김철수 ,  ", [("홍길동", N), ("김철수", N)]),
    ("홍길동,\r\n김철수", [("홍길동", N), ("김철수", N)]),
    # (실) 앞 공백 / 전각 괄호 / 대괄호
    ("홍길동 (실), 김철수", [("홍길동", R), ("김철수", N)]),
    ("홍길동（실）、김철수", [("홍길동", R), ("김철수", N)]),
    ("홍길동[실] 김철수", [("홍길동", R), ("김철수", N)]),
    ("홍길동(실발명자)", [("홍길동", R)]),
    # 전각 구분자
    ("홍길동，김철수；이영희／박민수", [("홍길동", N), ("김철수", N), ("이영희", N), ("박민수", N)]),
    ("홍길동ㆍ김철수", [("홍길동", N), ("김철수", N)]),
    # 외 N명 / 등
    ("김종현,이상식 외 2명", [("김종현", N), ("이상식", N)]),
    ("김종현 외2인", [("김종현", N)]),
    ("김철수 등", [("김철수", N)]),
    ("외 3명", []),
    # 직함 제거
    ("홍길동 책임, 김철수부장", [("홍길동", N), ("김철수", N)]),
    ("이영희 박사(실)", [("이영희", R)]),
    # 띄어 쓴 성
    ("홍 길동, 김철수", [("홍길동", N), ("김철수", N)]),
    # 중복 제거 (한 번이라도 실이면 실, 첫 위치 유지)
    ("홍길동, 김철수, 홍길동(실)", [("홍길동", R), ("김철수", N)]),
    ("김철수 김철수", [("김철수", N)]),
    # 라틴 이름
    ("John Smith, 김철수", [("John Smith", N), ("김철수", N)]),
    ("John Smith 홍길동(실)", [("John Smith", N), ("홍길동", R)]),
    ("J. Smith; Mary Ann Lee", [("J. Smith", N), ("Mary Ann Lee", N)]),
    ("Smith John(실)/Kim", [("Smith John", R), ("Kim", N)]),
    # 빈 값
    (None, []),
    ("", []),
    ("   ", []),
    (" , ; / ", []),
    ("-", []),
])
def test_parse_samples(raw, expected):
    assert names(raw) == expected


def test_note_parenthesis_kept():
    toks = parse_inventors("박영수(퇴사), 김철수(실,퇴사)")
    assert [(t.name, t.role, t.note) for t in toks] == [("박영수", N, "퇴사"), ("김철수", R, "퇴사")]
    assert toks[0].raw == "박영수(퇴사)"


def test_raw_token_preserved_and_dataclass():
    toks = parse_inventors("홍길동(실), 김철수")
    assert toks[0] == InventorToken("홍길동", "REAL", "홍길동(실)")
    assert toks[1].raw == "김철수"


def test_non_string_input():
    assert names(12345) == []  # 숫자만 → 이름 아님


@pytest.mark.parametrize("val, paid, exp", [
    ("무", None, {"status": "무", "amount": None}),
    ("지급", date(2024, 3, 5), {"status": "지급", "amount": None, "paid_date": date(2024, 3, 5)}),
    (50, datetime(2023, 1, 2, 0, 0), {"status": "지급", "amount": 500_000, "paid_date": date(2023, 1, 2)}),
    (12.5, None, {"status": "지급", "amount": 125_000}),
    ("30만원", "미정리", {"status": "지급", "amount": 300_000, "paid_raw": "미정리"}),
    ("거절", None, {"status": "거절"}),
    (45224, None, {"status": "미정", "amount": None, "issue": "REWARD_DATE_SERIAL"}),
    ("이상한값", None, {"status": "미정", "issue": "REWARD_TEXT"}),
    (None, "무", {"status": "무", "paid_raw": "무"}),
    (None, None, {"status": None}),
    ("", "2024.05.01", {"status": "지급", "paid_date": date(2024, 5, 1)}),
])
def test_parse_reward_cell(val, paid, exp):
    got = parse_reward_cell(val, paid)
    for k, v in exp.items():
        assert got[k] == v, (k, got)
