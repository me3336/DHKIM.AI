r"""WP1 — 실제 원본 엑셀 골든 검증 (로컬 전용).

환경변수 PATENT_XLSM 이 실제 파일을 가리킬 때만 실행한다. 파일은 읽기 전용으로 열고
복사·수정하지 않는다. 결과물을 저장하지 않는다.

    set PATENT_XLSM=D:\특허\...\최신지식재산권현황(26.11).xlsm
    .venv\Scripts\python.exe -m pytest tests\test_wp1_golden.py -q
"""
from __future__ import annotations

import os
from collections import Counter
from pathlib import Path

import pytest

XLSM = os.environ.get("PATENT_XLSM")
pytestmark = pytest.mark.skipif(not XLSM or not Path(XLSM).is_file(),
                                reason="PATENT_XLSM 이 설정되지 않았거나 파일이 없음 (로컬 전용 테스트)")


@pytest.fixture(scope="module")
def st():
    from app.excel.importer import parse_workbook
    return parse_workbook(XLSM)


def test_row_counts(st):
    n = len(st.patents) + len(st.meta["placeholders"])
    assert abs(n - 357) <= 2, n


def test_status_counts(st):
    got = Counter(p["status"] for p in st.patents if p["status"])
    assert got == Counter({"등록": 140, "포기": 117, "출원": 40, "이전": 33, "취소": 9, "거절": 8, "소멸": 2})


def test_country_counts(st):
    got = Counter(p["country"] for p in st.patents if p["country"])
    assert got == Counter({"한국": 205, "미국": 51, "일본": 32, "대만": 24, "중국": 18, "PCT": 11, "독일": 7, "유럽": 1})


def test_ledger_totals(st):
    assert sum(e["total"] or 0 for e in st.ledger if e["ledger"] == "APP") == 1_577_295_277
    assert sum(e["total"] or 0 for e in st.ledger if e["ledger"] == "REG") == 709_202_184
    # 마스터 R 열 합(원본 수식 결과)과도 일치해야 한다
    assert st.meta["checksums"]["master_r_total"] == 1_577_295_277


def test_reg_cost_override(st):
    over = [p for p in st.patents if p["reg_cost_override"] is not None]
    assert len(over) == 20
    assert Counter(p["status"] for p in over) == Counter({"포기": 14, "이전": 6})


def test_apply_into_empty_db(tmp_path, st):
    """실제 데이터로 apply_initial 이 한 트랜잭션에 들어가는지 (임시 DB, 저장 안 함)."""
    from sqlalchemy import func, select

    from app import create_app
    from app.db import session_scope
    from app.excel.importer import apply_initial
    from app.models import ImportBatch, LedgerEntry, Patent

    app = create_app({"data_dir": str(tmp_path / "data"), "instance_dir": str(tmp_path / "inst"), "SECRET_KEY": "t"})
    try:
        with app.app_context(), session_scope(app) as s:
            b = ImportBatch(filename="golden", status="preview")
            s.add(b)
            s.flush()
            res = apply_initial(s, st, b.id)
            assert res["patents"] == len(st.patents)
            assert s.scalar(select(func.count()).select_from(Patent)) == len(st.patents)
            assert s.scalar(select(func.sum(LedgerEntry.total)).where(LedgerEntry.ledger == "REG")) == 709_202_184
    finally:
        app.extensions["db_engine"].dispose()


# ───────────────────────── WP9 — 실제 파일 행 단위 패리티 ─────────────────────────
# 원본 시트의 캐시된 수식 결과(openpyxl data_only=True)와 웹 계산을 비교한다.
# 차이는 아래 "의도된 차이"로 명시한 것만 허용한다.

@pytest.fixture(scope="module")
def real_app(tmp_path_factory, st):
    """실제 파일을 임시 DB 에 가져온 앱 (모듈당 1회)."""
    from app import create_app
    from app.db import session_scope
    from app.excel.importer import apply_initial
    from app.models import ImportBatch

    tmp = tmp_path_factory.mktemp("golden_real")
    app = create_app({"data_dir": str(tmp / "data"), "instance_dir": str(tmp / "inst"), "SECRET_KEY": "t"})
    with session_scope(app) as s:
        b = ImportBatch(filename="golden", status="preview")
        s.add(b)
        s.flush()
        apply_initial(s, st, b.id)
    yield app
    app.extensions["db_engine"].dispose()


@pytest.fixture(scope="module")
def xl_values():
    """시트명 → {행번호: 값 튜플} (캐시된 수식 결과)."""
    import openpyxl
    wb = openpyxl.load_workbook(XLSM, data_only=True, read_only=True)
    try:
        out = {}
        for name in ("특허현황", "대사", "특허리스트", "기한관리"):
            out[name] = {i: tuple(r) for i, r in enumerate(wb[name].iter_rows(min_row=1, values_only=True), 1)}
        return out
    finally:
        wb.close()


def _num(v) -> int:
    return int(round(v)) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def test_per_row_costs_match_excel(real_app, xl_values):
    """마스터 모든 행: 웹 출원비용/등록비용 == 원본 R/S 캐시값 (0원 차이)."""
    from app.db import session_scope
    from app.models import Patent
    from app.services import costs

    master = xl_values["특허현황"]
    bad = []
    with session_scope(real_app) as s:
        pc = costs.patent_costs(s)
        patents = list(s.query(Patent).filter(Patent.deleted_at.is_(None)))
        assert len(patents) == 349
        for p in patents:
            row = master[p.source_row]
            want_r, want_s = _num(row[17]), _num(row[18])
            bulk = pc[(p.kind, p.no)]
            one = costs.costs_for(s, p)
            if (bulk.app, bulk.reg, one.app, one.reg) != (want_r, want_s, want_r, want_s):
                bad.append((p.source_row, p.kind, p.no, want_r, want_s, bulk.app, bulk.reg, one.app, one.reg))
        # 합계행(R/S 합)도 일치
        tot_r = sum(_num(master[p.source_row][17]) for p in patents)
        assert tot_r == sum(costs.costs_for(s, p).app for p in patents) == 1_577_295_277
    assert bad == [], bad[:10]


def test_reconcile_matches_daesa_sheet(real_app, xl_values):
    """대사 시트: 상태별 건수(B4:B12), 경영지원 C열, 장부 B열.

    의도된 차이: 원본은 실용신안·상표·디자인의 '출원중' 행에 C 수식이 없어 빈칸이지만,
    웹은 같은 규칙(Σ출원비용, 상태='출원')으로 계산해 보여 준다.
    """
    from app.db import session_scope
    from app.services import costs

    dae = xl_values["대사"]
    with session_scope(real_app) as s:
        full = costs.reconcile_full(s)
    web_status = {r["status"]: r["count"] for r in full["status_rows"]}
    for i in range(4, 12):
        assert web_status[dae[i][0]] == dae[i][1], dae[i]
    assert full["status_total"] == dae[12][1] == 349

    rowmap = {("특허", "등록"): 15, ("특허", "출원중"): 16, ("실용신안", "등록"): 18, ("실용신안", "출원중"): 19,
              ("상표", "등록"): 21, ("상표", "출원중"): 22, ("디자인", "등록"): 24, ("디자인", "출원중"): 25}
    no_formula_in_excel = {}
    for r in full["rows"]:
        x = dae[rowmap[(r["kind"], r["scope"])]]
        if x[2] is None:  # 원본에 수식 없음 → 웹 값만 기록
            no_formula_in_excel[(r["kind"], r["scope"])] = r["mgmt_amount"]
            assert r["book_amount"] == x[1]
            continue
        assert r["mgmt_amount"] == _num(x[2]), (r, x)
        assert r["book_amount"] == x[1], (r, x)
        assert r["diff"] == _num(x[3]), (r, x)
    assert set(no_formula_in_excel) == {("실용신안", "출원중"), ("상표", "출원중"), ("디자인", "출원중")}
    assert full["rows"][0]["mgmt_amount"] == 681_794_377


def test_count_table_matches_list_sheet(real_app, xl_values):
    """특허리스트 1~12행 건수표. 국가 행은 셀 단위로 일치해야 한다.

    의도된 차이(버그 수정): 총계 행 G~N 은 원본이 SUM(x4:x9) 로 PCT·유럽 행을 빠뜨린다.
    실용신안 열(G/H) 버그·상표등록 '한국' 고정 버그는 현재 데이터에서 값이 모두 0 이라 셀 값은 같다.
    """
    from app.db import session_scope
    from app.services import stats

    lst = xl_values["특허리스트"]
    kinds = ("특허", "실용신안", "디자인", "상표")
    with session_scope(real_app) as s:
        ct = stats.count_table(s)
    for i in range(4, 12):
        c = lst[i][2]
        web = [ct["cells"][(c, k, sc)] for k in kinds for sc in ("출원", "등록")]
        assert web == [_num(v) for v in lst[i][4:12]], (c, web, lst[i][4:12])
        assert [ct["row_totals"][c]["출원"], ct["row_totals"][c]["등록"]] == [_num(v) for v in lst[i][12:14]]
    xl_tot = [_num(v) for v in lst[12][4:14]]
    web_tot = [ct["col_totals"][(k, sc)] for k in kinds for sc in ("출원", "등록")]
    assert web_tot[:2] == xl_tot[:2]                       # 특허 열 합계(E/F)는 원본도 전체 합산
    assert web_tot == [36, 140, 0, 0, 1, 0, 3, 0]
    # 총계 소계(M12) 원본 35 = PCT(4)·유럽(1) 누락 → 웹은 40
    assert xl_tot[8] == 35 and ct["grand_total"]["출원"] == 40
    assert xl_tot[9] == ct["grand_total"]["등록"] == 140


def test_deadlines_match_kigan_sheet(real_app, xl_values):
    """기한관리 시트(기준일 2026-11-30 캐시)와 compute_all 비교.

    의도된 차이: 미국 NO 293 — 원본 등록일 셀이 텍스트('2026.04.14')라 VBA 가 '등록일 누락' 처리,
    웹은 가져오기 정리 단계에서 날짜로 변환하므로 다음 납기(42개월)를 계산한다.
    """
    import datetime as dt

    from app.db import session_scope
    from app.models import Patent
    from app.services import deadlines

    kigan = xl_values["기한관리"]
    asof = kigan[2][1]
    asof = asof.date() if isinstance(asof, dt.datetime) else asof
    assert asof == dt.date(2026, 11, 30)

    def d(v):
        return v.date() if isinstance(v, dt.datetime) else v

    us_label = {"3.5년": 1, "7.5년": 2, "11.5년": 3}
    with session_scope(real_app) as s:
        infos = deadlines.compute_all(s, today=asof)
        pmap = {p.id: p for p in s.query(Patent)}
        web = {(pmap[i.patent_id].kind, pmap[i.patent_id].no): i for i in infos}
        xl_rows = [kigan[i] for i in range(11, 1501) if i in kigan and kigan[i][0] is not None]
        assert len(xl_rows) == len(infos) == 140
        diffs = []
        for r in xl_rows:
            no, kind, country, yr, due, exp, note = r[0], r[2], r[3], r[7], d(r[8]), d(r[10]), r[11]
            i = web[(kind, no)]
            if yr and str(yr).endswith("년차"):
                want_year = int(str(yr)[:-2])
            elif yr:
                want_year = us_label[str(yr)]
            else:
                want_year = None
            got = (i.next_due, i.expiry_date, i.year_no)
            if got != (due, exp, want_year):
                diffs.append((kind, no, country, (due, exp, want_year, note), got, i.note))
            elif due is None:
                assert i.note == note, (kind, no, note, i.note)
        assert [(k, n) for k, n, *_ in diffs] == [("특허", 293)], diffs
        assert diffs[0][3][3] == "등록일 누락" and diffs[0][4][0] == dt.date(2029, 10, 14)
        # 요약칸: 30일 내 / 90일 내 / 경과 / 월별 (293 은 2029 년이라 영향 없음)
        bc = deadlines.band_counts(infos)
        assert bc["d30"] == _num(kigan[5][3])
        assert bc["d30"] + bc["d90"] == _num(kigan[5][6])
        assert bc["overdue"] == _num(kigan[5][9])
        assert deadlines.monthly_counts(infos, asof.year) == [_num(v) for v in kigan[8][:12]]


def test_review_issue_list_is_actionable(st):
    """검토 목록에는 금액 영향이 있는 항목만: 0원짜리 원장 상태 불일치는 auto(기록만)로 내린다."""
    from collections import Counter

    review = Counter(i["rule_code"] for i in st.issues if i["severity"] == "review")
    auto = Counter(i["rule_code"] for i in st.issues if i["severity"] == "auto_fixed")
    assert sum(review.values()) == 103, review
    assert review["LEDGER_STATUS_MISMATCH"] == 56 and auto["LEDGER_STATUS_MISMATCH"] == 74
    assert all("0원" != i["raw_value"].split(") ")[-1] for i in st.issues
               if i["rule_code"] == "LEDGER_STATUS_MISMATCH" and i["severity"] == "review")


def test_unpaid_suspects_plausible(real_app):
    """'납부 확인 필요' 후보가 등록 건의 소수여야 한다(원장의 지로·마크프로 연차료 행으로 대부분 확인됨)."""
    import datetime as dt

    from app.db import session_scope
    from app.services import payments

    with session_scope(real_app) as s:
        rows = payments.unpaid_suspects(s, today=dt.date(2026, 11, 30))
    assert len(rows) <= 10, [(r["kind"], r["no"], r["due_date"]) for r in rows]
