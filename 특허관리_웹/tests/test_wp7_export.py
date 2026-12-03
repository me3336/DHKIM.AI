"""WP7 — 엑셀 내보내기: 왕복(round-trip)·수식·역할·수식 주입 방지."""
from __future__ import annotations

import gzip
import io
import json

import openpyxl
import pytest
from sqlalchemy import select

from app.excel.common import safe_cell, unsafe_cell
from app.excel.diff import build_diff
from app.excel.exporter import export_full, export_send_list, ledger_record, patent_record
from app.excel.importer import apply_initial, parse_workbook
from app.excel.layout import APP_LEDGER_SHEET_NAME, REG_LEDGER_SHEET_NAME
from tests.conftest import set_role


@pytest.fixture()
def loaded(app, db, mini_xlsx):
    """mini.xlsx 를 DB 에 최초 가져오기 한 세션."""
    from app.models import ImportBatch
    st = parse_workbook(mini_xlsx)
    b = ImportBatch(filename="mini.xlsx", status="applied")
    db.add(b)
    db.flush()
    apply_initial(db, st, b.id)
    db.commit()
    return db


def _sheet(wb, prefix):
    return next(ws for ws in wb.worksheets if ws.title.strip().startswith(prefix.strip()))


# ───────────────────────── safe_cell ─────────────────────────
@pytest.mark.parametrize("raw", ["=1+2", "+82-10", "-x", "@SUM(A1)", "\tcmd", "\rcmd"])
def test_safe_cell_neutralizes(raw):
    out = safe_cell(raw)
    assert out.startswith("'") and unsafe_cell(out) == raw


def test_safe_cell_keeps_plain_values():
    assert safe_cell("특허") == "특허" and safe_cell(12) == 12 and safe_cell(None) is None
    assert unsafe_cell("'abc") == "'abc"   # 수식 시작 문자 아니면 그대로


# ───────────────────────── 왕복 ─────────────────────────
def test_roundtrip_zero_diff(app, loaded, tmp_path, mini_xlsx):
    out = tmp_path / "exp.xlsx"
    info = export_full(loaded, out, "admin")
    loaded.commit()
    assert info["patents"] == 21 and info["ledger"] > 0 and info["export_id"]
    st2 = parse_workbook(out)
    assert st2.meta["export_id"] == info["export_id"]
    assert all(p["_id"] for p in st2.patents) and all(e["_id"] for e in st2.ledger)
    # 3-way
    d = build_diff(loaded, st2)
    assert d.mode == "3way" and d.items == []
    # 2-way (기준 무시) 도 차이 없음 = 값 자체가 같다
    st2.meta["export_id"] = None
    d2 = build_diff(loaded, st2)
    assert d2.mode == "2way" and d2.items == [], [(i.key, i.fields) for i in d2.items]
    # 원본 파싱 결과와 내보낸 파일 파싱 결과가 같은 값
    st1 = parse_workbook(mini_xlsx)
    assert sorted(map(str, map(patent_record, st1.patents))) == sorted(map(str, map(patent_record, st2.patents)))
    assert sorted(map(str, map(ledger_record, st1.ledger))) == sorted(map(str, map(ledger_record, st2.ledger)))


def test_snapshot_written(app, loaded, tmp_path):
    from app.models import ExportLog, LedgerEntry, Patent
    info = export_full(loaded, tmp_path / "e.xlsx", "admin")
    row = loaded.get(ExportLog, info["export_id"])
    snap = json.loads(gzip.decompress(row.snapshot_gz))
    n_p = len(loaded.scalars(select(Patent)).all())
    n_l = len(loaded.scalars(select(LedgerEntry)).all())
    assert len(snap["patents"]) == n_p and len(snap["ledger"]) == n_l
    any_p = next(iter(snap["patents"].values()))
    assert "title" in any_p and "reward_app_status" in any_p and "_ver" in any_p


# ───────────────────────── 수식·서식 ─────────────────────────
def test_formulas_and_layout(app, loaded, tmp_path):
    from app.models import LedgerEntry, Patent
    out = tmp_path / "f.xlsx"
    export_full(loaded, out, "admin")
    wb = openpyxl.load_workbook(out)   # 수식 그대로
    names = wb.sheetnames
    assert APP_LEDGER_SHEET_NAME in names and REG_LEDGER_SHEET_NAME in names   # 끝 공백 포함 원래 이름
    for n in ("대사", "기한관리", "특허리스트", "특허현황", "업체연락처", "설정", "_meta"):
        assert n in names
    assert wb["_meta"].sheet_state == "hidden" and wb["설정"].sheet_state == "hidden"
    assert wb["_meta"]["A1"].value == "export_id"

    ws = wb["특허현황"]
    assert ws["A3"].value == "NO." and ws["Y3"].value == "포기/소멸일"
    assert ws["Z3"].value == "_id" and ws["AA3"].value == "_ver"
    assert ws.column_dimensions["Z"].hidden and ws.column_dimensions["AA"].hidden
    assert ws.freeze_panes == "D4"
    overrides = {p.id: p.reg_cost_override for p in loaded.scalars(select(Patent)) if p.reg_cost_override is not None}
    assert overrides
    n_formula = n_value = 0
    sums = 0
    for r in range(4, ws.max_row + 1):
        if ws[f"A{r}"].value == "합계":
            sums += 1
            assert str(ws[f"R{r}"].value).startswith("=SUM(R")
            continue
        pid = ws[f"Z{r}"].value
        if pid is None:
            continue
        rv = ws[f"R{r}"].value
        assert rv == (f"=SUMIFS('{APP_LEDGER_SHEET_NAME}'!K:K,'{APP_LEDGER_SHEET_NAME}'!B:B,A{r},"
                      f"'{APP_LEDGER_SHEET_NAME}'!D:D,C{r})")
        sv = ws[f"S{r}"].value
        if pid in overrides:
            assert sv == overrides[pid]
            n_value += 1
        else:
            assert sv == (f"=SUMIFS('{REG_LEDGER_SHEET_NAME}'!K:K,'{REG_LEDGER_SHEET_NAME}'!B:B,A{r},"
                          f"'{REG_LEDGER_SHEET_NAME}'!D:D,C{r},'{REG_LEDGER_SHEET_NAME}'!E:E,특허현황!D{r})")
            n_formula += 1
        assert ws[f"R{r}"].number_format == "#,##0"
    assert sums == 4 and n_value == len(overrides) and n_formula > 0
    # 상태 칸 색
    filled = [ws[f"D{r}"].fill.fgColor.rgb for r in range(4, ws.max_row + 1) if ws[f"D{r}"].value == "등록"]
    assert filled and all(c and c != "00000000" for c in filled)

    # 원장 K: SUM 수식, total_only 는 값
    total_only = {e.id: e.total for e in loaded.scalars(select(LedgerEntry)) if e.total_only}
    assert total_only
    seen_formula = seen_value = 0
    for wsl in (wb[APP_LEDGER_SHEET_NAME], wb[REG_LEDGER_SHEET_NAME]):
        assert wsl["P1"].value == "_id" and wsl.column_dimensions["P"].hidden
        for r in range(2, wsl.max_row + 1):
            lid = wsl[f"P{r}"].value
            k = wsl[f"K{r}"].value
            if lid in total_only:
                assert k == total_only[lid]
                seen_value += 1
            elif isinstance(k, str):
                assert k == f"=SUM(G{r},I{r},J{r})"
                seen_formula += 1
            if isinstance(wsl[f"A{r}"].value, (type(None),)):
                continue
            assert wsl[f"A{r}"].number_format == "yyyy-mm-dd"
    assert seen_value == len(total_only) and seen_formula > 0
    # 특허리스트 건수표
    wl = wb["특허리스트"]
    assert wl["A1"].value == "국가" and wl["A3"].value == "한국"


def test_finance_and_viewer_masking(app, loaded, tmp_path):
    from app.models import Agent
    a = loaded.scalars(select(Agent)).first()
    a.email, a.mobile, a.direct_phone = "x@example.com", "010-0000-0000", "02-000-0000"
    loaded.commit()

    def agent_row(wb):
        ws = wb["업체연락처"]
        return next(r for r in range(4, ws.max_row + 1) if ws[f"A{r}"].value == a.name), ws

    for role, personal in (("admin", True), ("finance", False)):
        out = tmp_path / f"{role}.xlsx"
        export_full(loaded, out, role)
        wb = openpyxl.load_workbook(out)
        r, ws = agent_row(wb)
        if personal:
            assert ws[f"J{r}"].value == "x@example.com"
        else:
            assert ws[f"H{r}"].value is None and ws[f"I{r}"].value is None and ws[f"J{r}"].value is None
        assert APP_LEDGER_SHEET_NAME in wb.sheetnames

    out = tmp_path / "viewer.xlsx"
    export_full(loaded, out, "viewer")
    wb = openpyxl.load_workbook(out)
    assert APP_LEDGER_SHEET_NAME not in wb.sheetnames and REG_LEDGER_SHEET_NAME not in wb.sheetnames
    ws = wb["특허현황"]
    assert all(ws[f"R{r}"].value is None and ws[f"S{r}"].value is None for r in range(4, ws.max_row + 1))
    # 포상 금액(숫자) 없음
    assert not any(isinstance(ws[f"{c}{r}"].value, (int, float)) for c in "TV" for r in range(4, ws.max_row + 1))


def test_formula_injection_neutralized(app, loaded, tmp_path):
    from app.models import Patent
    p = loaded.scalars(select(Patent).order_by(Patent.id)).first()
    p.title, p.remark, p.equipment = "=HYPERLINK(\"http://evil\",\"x\")", "@SUM(A1)", "+cmd"
    loaded.commit()
    out = tmp_path / "inj.xlsx"
    export_full(loaded, out, "admin")
    wb = openpyxl.load_workbook(out)
    ws = wb["특허현황"]
    r = next(r for r in range(4, ws.max_row + 1) if ws[f"Z{r}"].value == p.id)
    for col in ("M", "P", "O"):
        c = ws[f"{col}{r}"]
        assert c.data_type == "s" and c.value.startswith("'")
    # 다시 올려도 차이 없음(작은따옴표는 비교 시 되돌림)
    d = build_diff(loaded, parse_workbook(out))
    assert d.items == []


def test_send_list(app, loaded, tmp_path):
    from app.models import Patent
    out = tmp_path / "send.xlsx"
    info = export_send_list(loaded, out)
    n_reg = len([p for p in loaded.scalars(select(Patent)) if p.status == "등록"])
    assert info["rows"] == n_reg > 0
    wb = openpyxl.load_workbook(out)
    ws = wb.active
    assert ws.title == "특허리스트 송부"
    headers = [c.value for c in ws[2]]
    assert "발명의명칭" in headers and not any(h and ("비용" in h or "포상" in h) for h in headers)
    assert all(ws[f"C{r}"].value == "등록" for r in range(3, ws.max_row + 1))


# ───────────────────────── 다운로드 화면 · 권한 ─────────────────────────
def test_export_routes_roles(app, client, loaded):
    set_role(client, "viewer")
    assert client.get("/imports/export").status_code == 200
    assert client.get("/imports/export/full").status_code == 403
    assert client.get("/imports/export/cost").status_code == 403
    r = client.get("/imports/export/send")
    assert r.status_code == 200 and r.mimetype.endswith("spreadsheetml.sheet")
    assert "attachment" in r.headers["Content-Disposition"]
    wb = openpyxl.load_workbook(io.BytesIO(r.data))
    assert wb.active.title == "특허리스트 송부"

    set_role(client, "finance")
    assert client.get("/imports/export/full").status_code == 403
    r = client.get("/imports/export/cost")
    assert r.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(r.data))
    assert APP_LEDGER_SHEET_NAME in wb.sheetnames

    set_role(client, "admin")
    r = client.get("/imports/export/full")
    assert r.status_code == 200
    cd = r.headers["Content-Disposition"]
    assert "filename*=UTF-8''" in cd and ".xlsx" in cd
    from urllib.parse import unquote
    assert "지식재산권현황_" in unquote(cd)
    html = client.get("/imports/export").get_data(as_text=True)
    assert "전체 엑셀 받기" in html and "최근 내보내기" in html
    # 첫 화면 카드가 켜짐
    html = client.get("/imports/").get_data(as_text=True)
    assert "/imports/diff" in html and "/imports/export" in html


def test_backup_xlsx_uses_exporter(app, loaded):
    """백업(WP6)이 전체 xlsx 를 포함한다."""
    from app.services.backup import run_backup
    with app.app_context():
        res = run_backup("manual")
    assert res["status"] == "ok" and res["xlsx"] is True
