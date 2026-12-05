"""WP1 — cleaning.py 순수 함수."""
from __future__ import annotations

import datetime as dt

from app.excel import cleaning as C


def _loc():
    sink = C.IssueSink()
    return sink, sink.at("patent", "특허현황", 10)


def test_clean_str_nbsp_and_blank():
    sink, loc = _loc()
    assert C.clean_str(" 홍길동　", loc, "L") == "홍길동"
    assert C.clean_str("   ", loc, "O") is None
    assert C.clean_str(1020150029876.0) == "1020150029876"
    rules = [i["rule_code"] for i in sink.items]
    assert rules == ["TRIM", "BLANK_STRING"]
    assert all(i["severity"] == C.AUTO for i in sink.items)


def test_unify_company():
    sink, loc = _loc()
    assert C.unify_company("㈜테스트전자", loc, "I") == "(주)테스트전자"
    assert C.unify_company("( 주 )테스트, ㈜홀딩스", loc, "I") == "(주)테스트, (주)홀딩스"
    assert C.unify_company("(주)그대로", loc, "I") == "(주)그대로"
    assert [i["rule_code"] for i in sink.items] == ["COMPANY_MARK", "COMPANY_MARK"]


def test_status_country_kind_alias():
    sink, loc = _loc()
    assert C.normalize_status(" 등록 ", loc, "D") == "등록"
    assert C.normalize_status("출원중", loc, "D") == "출원"
    assert C.normalize_status("보류", loc, "D") == "보류"
    assert C.normalize_country("pct", loc, "K") == "PCT"
    assert C.normalize_country("US", loc, "K") == "미국"
    assert C.normalize_kind("실용", loc, "D") == "실용신안"
    codes = [(i["rule_code"], i["severity"]) for i in sink.items]
    assert ("UNKNOWN_STATUS", C.REVIEW) in codes
    assert ("COUNTRY_ALIAS", C.AUTO) in codes and ("KIND_ALIAS", C.AUTO) in codes


def test_agent_alias_case_insensitive():
    sink, loc = _loc()
    names = C.AgentNames()
    names.register("JM")
    assert names.normalize("jm", loc, "C") == "JM"
    assert names.normalize(" JM ", loc, "C") == "JM"
    assert names.normalize("마크프로", loc, "C") == "마크프로"
    assert any(i["rule_code"] == "AGENT_ALIAS" and i["raw_value"] == "jm" for i in sink.items)
    assert C.office_core("5T특허법률사무소") == C.office_core("5T") == "5t"
    assert C.office_core("특허법인 JM") == "jm"


def test_parse_date_variants():
    sink, loc = _loc()
    assert C.parse_date(dt.datetime(2020, 1, 2), loc, "E") == (dt.date(2020, 1, 2), None)
    assert C.parse_date("2020.12.22", loc, "G") == (dt.date(2020, 12, 22), None)
    assert C.parse_date("6,17 메일", loc, "G") == (None, "6,17 메일")
    assert C.parse_date(None, loc, "G") == (None, None)
    codes = [i["rule_code"] for i in sink.items]
    assert codes == ["DATE_TEXT", "BAD_DATE"]


def test_code_text_and_money():
    sink, loc = _loc()
    assert C.code_text(1020150029876, loc, "F") == "1020150029876"
    assert C.code_text(1020150029876.0, loc, "F") == "1020150029876"
    assert C.code_text(201510811347.9, loc, "F") == "201510811347.9"
    assert C.code_text("15/123,456", loc, "F") == "15/123,456"
    assert C.money("1,500,000", loc, "G") == 1500000
    assert C.money(" ", loc, "J") is None
    assert C.money(330000.4) == 330000
    assert C.money("abc", loc, "G") is None
    codes = [i["rule_code"] for i in sink.items]
    assert codes.count("NUM_AS_TEXT") == 3
    assert "TEXT_AS_NUM" in codes and "BAD_NUMBER" in codes


def test_parse_reward_variants():
    sink, loc = _loc()
    r = C.parse_reward(100, dt.datetime(2015, 5, 30), "APP", loc, "T", "U")
    assert r["status"] == "지급" and r["amount"] == 1_000_000 and r["paid_date"] == dt.date(2015, 5, 30)
    r = C.parse_reward("무", "무", "APP", loc, "T", "U")
    assert r["status"] == "무" and r["amount"] is None and r["paid_raw"] is None
    r = C.parse_reward("지급", "미정리", "REG", loc, "V", "W")
    assert r["status"] == "지급" and r["amount"] is None and r["paid_raw"] == "미정리"
    r = C.parse_reward("거절", None, "REG", loc, "V", "W")
    assert r["status"] == "거절"
    # 날짜 시리얼 오입력 (45224 = 2023-10-25)
    r = C.parse_reward(45224, None, "REG", loc, "V", "W")
    assert r["status"] in ("지급", "미정") and r["amount"] is None
    r = C.parse_reward(dt.datetime(2023, 10, 25), None, "REG", loc, "V", "W")
    assert r["amount"] is None
    # 날짜 서식이 걸린 300 (1900-10-26)
    r = C.parse_reward(dt.datetime(1900, 10, 26), "제일", "REG", loc, "V", "W")
    assert r["status"] == "지급" and r["amount"] == 3_000_000 and r["paid_raw"] == "제일"
    assert C.parse_reward(None, None, "APP", loc, "T", "U") is None
    codes = [i["rule_code"] for i in sink.items]
    assert codes.count("REWARD_DATE_SERIAL") == 2
    assert "REWARD_SERIAL_AS_DATE" in codes


def test_simple_split_inventors():
    out = C.simple_split_inventors("최가나·정다라/오마바(실)")
    assert out == [("최가나", "NOMINAL", "최가나"), ("정다라", "NOMINAL", "정다라"), ("오마바", "REAL", "오마바(실)")]
    out = C.simple_split_inventors("김철수, 이영희 (실); 박민수 김철수")
    assert [n for n, _, _ in out] == ["김철수", "이영희", "박민수"]
    assert out[1][1] == "REAL"
    assert C.simple_split_inventors(None) == []
    assert C.suspicious_inventor("김철수이영희박") is True
    assert C.suspicious_inventor("홍길동") is False


def test_strip_markers_and_json_value():
    assert C.strip_markers("*특허*") == ("특허", "*특허*")
    assert C.strip_markers("*13*") == ("13", "*13*")
    assert C.strip_markers(13) == (13, None)
    assert C.json_value(dt.datetime(2020, 1, 1)) == "2020-01-01"
    assert C.json_value(dt.date(2020, 1, 1)) == "2020-01-01"
    assert C.datetime_to_serial(dt.datetime(2023, 10, 25)) == 45224
