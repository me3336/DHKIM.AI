"""WP7 — 재업로드 3-way diff·적용·화면."""
from __future__ import annotations

import io
import json
from datetime import date
from pathlib import Path

import openpyxl
import pytest
from sqlalchemy import func, select

from app.excel.diff import DiffApplyError, DiffResult, apply_diff, build_diff
from app.excel.exporter import export_full
from app.excel.importer import apply_initial, parse_workbook
from app.excel.layout import APP_LEDGER_SHEET_NAME
from tests.conftest import set_role


@pytest.fixture()
def loaded(app, db, mini_xlsx):
    from app.models import ImportBatch
    st = parse_workbook(mini_xlsx)
    b = ImportBatch(filename="mini.xlsx", status="applied")
    db.add(b)
    db.flush()
    apply_initial(db, st, b.id)
    db.commit()
    return db


@pytest.fixture()
def fake_backup(monkeypatch):
    from app.services import backup
    calls: list[str] = []

    def _fake(reason, app=None, **kw):
        calls.append(reason)
        return {"status": "ok", "path": "B:/pre.db"}
    monkeypatch.setattr(backup, "run_backup", _fake)
    return calls


def _row_of(ws, id_col: str, eid: int, start: int) -> int:
    return next(r for r in range(start, ws.max_row + 1) if ws[f"{id_col}{r}"].value == eid)


def _patents(s):
    from app.models import Patent
    return s.scalars(select(Patent).where(Patent.deleted_at.is_(None)).order_by(Patent.id)).all()


@pytest.fixture()
def scenario(app, loaded, tmp_path):
    """내보낸 뒤: 엑셀만/웹만/양쪽 변경, 엑셀 추가·삭제, 원장 엑셀 변경."""
    from app.models import LedgerEntry
    s = loaded
    out = tmp_path / "exp.xlsx"
    export_full(s, out, "admin")
    s.commit()
    ps = [p for p in _patents(s) if p.title]
    a, b, c, dl = ps[0], ps[1], ps[2], ps[3]
    led = s.scalars(select(LedgerEntry).where(LedgerEntry.ledger == "APP", LedgerEntry.total_only.is_(False),
                                              LedgerEntry.fee.is_not(None)).order_by(LedgerEntry.id)).first()

    wb = openpyxl.load_workbook(out)
    ws = wb["특허현황"]
    ws[f"M{_row_of(ws, 'Z', a.id, 4)}"] = "엑셀에서 고친 명칭"
    ws[f"M{_row_of(ws, 'Z', c.id, 4)}"] = "엑셀 쪽 명칭"
    ra = _row_of(ws, "Z", a.id, 4)
    ws[f"T{ra}"] = 50          # 출원포상 50만원
    rd = _row_of(ws, "Z", dl.id, 4)
    for col in range(1, 28):
        ws.cell(row=rd, column=col).value = None
    new = ws.max_row + 2
    ws[f"A{new}"], ws[f"C{new}"], ws[f"D{new}"], ws[f"K{new}"] = 99, "특허", "출원", "한국"
    ws[f"M{new}"], ws[f"L{new}"] = "엑셀에서 추가한 발명", "새사람(실), 홍길동"
    wl = wb[APP_LEDGER_SHEET_NAME]
    rl = _row_of(wl, "P", led.id, 2)
    wl[f"G{rl}"] = (led.fee or 0) + 1000
    wb.save(out)

    # 웹 쪽 변경 (내보낸 뒤)
    b.title, b.version = "웹에서 고친 명칭", b.version + 1
    c.title, c.version = "웹 쪽 명칭", c.version + 1
    s.commit()
    return {"path": out, "a": a.id, "b": b.id, "c": c.id, "del": dl.id, "led": led.id, "led_fee": led.fee,
            "b_title": "웹에서 고친 명칭"}


def test_three_way_classification(app, loaded, scenario):
    d = build_diff(loaded, parse_workbook(scenario["path"]))
    assert d.mode == "3way" and d.base_export_id
    by = {(it.entity, it.entity_id): it for it in d.items if it.entity_id}
    # 엑셀만 변경 → update, 기본 반영
    ia = by[("patent", scenario["a"])]
    assert ia.change == "update" and ia.default_selected
    assert ia.fields["title"]["theirs"] == "엑셀에서 고친 명칭" and not ia.fields["title"]["conflict"]
    assert ia.fields["reward_app_amount"]["theirs"] == 500_000
    # 웹만 변경 → 항목 없음(웹 유지)
    assert ("patent", scenario["b"]) not in by
    # 양쪽 변경 → 충돌
    ic = by[("patent", scenario["c"])]
    assert ic.change == "conflict" and ic.fields["title"]["conflict"]
    assert ic.fields["title"]["ours"] == "웹 쪽 명칭" and ic.fields["title"]["theirs"] == "엑셀 쪽 명칭"
    # 삭제 후보는 기본 체크 해제
    idl = by[("patent", scenario["del"])]
    assert idl.change == "delete" and idl.default_selected is False
    # 추가
    adds = [it for it in d.items if it.change == "add"]
    assert len(adds) == 1 and adds[0].new_values["title"] == "엑셀에서 추가한 발명" and adds[0].default_selected
    # 원장 엑셀 변경 (K 는 수식 → 합계도 바뀜)
    il = by[("ledger_entry", scenario["led"])]
    assert il.change == "update" and il.fields["fee"]["theirs"] == scenario["led_fee"] + 1000
    assert "total" in il.fields
    assert d.summary["conflict"] == 1 and d.summary["delete"] == 1 and d.summary["add"] == 1
    # JSON 직렬화 왕복
    d2 = DiffResult.from_json(d.to_json())
    assert len(d2.items) == len(d.items) and d2.items[0].fields == json.loads(d.to_json())["items"][0]["fields"]


def test_apply_defaults(app, loaded, scenario, fake_backup):
    from app.models import AuditLog, ImportBatch, LedgerEntry, Patent, PatentInventor, Person, Reward
    s = loaded
    d = build_diff(s, parse_workbook(scenario["path"]))
    batch = ImportBatch(filename="exp.xlsx", status="preview", summary_json="{}")
    s.add(batch)
    s.commit()
    v_before = s.get(Patent, scenario["a"]).version
    res = apply_diff(s, d, {}, "테스터", batch_id=batch.id)
    s.commit()
    assert fake_backup == ["pre_import"]
    assert res["pre_backup_path"] == "B:/pre.db"
    assert res["added"] == 1 and res["deleted"] == 0 and res["errors"] == []
    s.expire_all()
    a = s.get(Patent, scenario["a"])
    assert a.title == "엑셀에서 고친 명칭" and a.version == v_before + 1
    rw = s.scalars(select(Reward).where(Reward.patent_id == a.id, Reward.type == "APP")).all()
    assert len(rw) == 1 and rw[0].amount == 500_000 and rw[0].status == "지급"
    assert s.get(Patent, scenario["b"]).title == scenario["b_title"]          # 웹만 변경 → 유지
    assert s.get(Patent, scenario["c"]).title == "웹 쪽 명칭"                  # 충돌 기본 = 웹 유지
    assert s.get(Patent, scenario["del"]).deleted_at is None                   # 삭제 후보 기본 해제
    new = s.scalar(select(Patent).where(Patent.no == 99, Patent.kind == "특허"))
    assert new is not None and new.title == "엑셀에서 추가한 발명"
    names = {pi.person.name: pi.role for pi in s.scalars(select(PatentInventor).where(PatentInventor.patent_id == new.id))}
    assert names == {"새사람": "REAL", "홍길동": "NOMINAL"}
    assert s.scalar(select(func.count()).select_from(Person).where(Person.name == "홍길동")) == 1
    e = s.get(LedgerEntry, scenario["led"])
    assert e.fee == scenario["led_fee"] + 1000 and e.total == (e.fee or 0) + (e.official_fee or 0) + (e.remit_fee or 0)
    # audit batch_id, 배치 상태
    rows = s.scalars(select(AuditLog).where(AuditLog.batch_id == str(batch.id))).all()
    assert {r.entity for r in rows} >= {"patent", "ledger_entry", "reward", "import_batch"}
    assert any(r.entity == "patent" and r.field == "title" and r.new == "엑셀에서 고친 명칭" for r in rows)
    b = s.get(ImportBatch, batch.id)
    assert b.status == "applied" and b.pre_backup_path == "B:/pre.db"


def test_apply_choices_conflict_custom_and_delete(app, loaded, scenario, fake_backup):
    from app.models import Patent
    s = loaded
    d = build_diff(s, parse_workbook(scenario["path"]))
    idx = {(it.entity, it.entity_id): i for i, it in enumerate(d.items)}
    add_idx = next(i for i, it in enumerate(d.items) if it.change == "add")
    choices = {
        str(idx[("patent", scenario["c"])]): {"apply": True, "fields": {"title": "custom"},
                                              "custom": {"title": "직접 정한 명칭"}},
        str(idx[("patent", scenario["del"])]): {"apply": True},
        str(idx[("patent", scenario["a"])]): {"apply": False},
        str(add_idx): {"apply": False},
    }
    res = apply_diff(s, d, choices, None)
    s.commit()
    s.expire_all()
    assert s.get(Patent, scenario["c"]).title == "직접 정한 명칭"
    assert s.get(Patent, scenario["del"]).deleted_at is not None
    assert s.get(Patent, scenario["a"]).title != "엑셀에서 고친 명칭"
    assert s.scalar(select(Patent).where(Patent.no == 99)) is None
    assert res["deleted"] == 1 and res["skipped"] >= 2


def test_apply_conflict_excel_and_stale(app, loaded, scenario, fake_backup):
    from app.models import Patent
    s = loaded
    d = build_diff(s, parse_workbook(scenario["path"]))
    idx = {(it.entity, it.entity_id): i for i, it in enumerate(d.items)}
    # 비교 후 웹에서 A 를 또 고침 → 적용 시 건너뜀(stale)
    a = s.get(Patent, scenario["a"])
    a.remark, a.version = "비교 후 수정", a.version + 1
    s.commit()
    res = apply_diff(s, d, {str(idx[("patent", scenario["c"])]): {"apply": True, "fields": {"title": "excel"}}}, None)
    s.commit()
    s.expire_all()
    assert s.get(Patent, scenario["c"]).title == "엑셀 쪽 명칭"
    assert res["stale"] == 1 and s.get(Patent, scenario["a"]).title != "엑셀에서 고친 명칭"


def test_apply_custom_invalid_value_reports_error(app, loaded, scenario, fake_backup):
    s = loaded
    d = build_diff(s, parse_workbook(scenario["path"]))
    i = next(i for i, it in enumerate(d.items) if it.entity == "ledger_entry")
    res = apply_diff(s, d, {str(i): {"apply": True, "fields": {"fee": "custom"}, "custom": {"fee": "abc"}}}, None)
    assert res["errors"] and "숫자" in res["errors"][0]


def test_backup_failure_aborts(app, loaded, scenario, monkeypatch):
    from app.services import backup
    monkeypatch.setattr(backup, "run_backup", lambda reason, app=None, **kw: {"status": "failed", "message": "디스크"})
    d = build_diff(loaded, parse_workbook(scenario["path"]))
    with pytest.raises(DiffApplyError):
        apply_diff(loaded, d, {}, None)


def test_two_way_original_file(app, loaded, mini_xlsx, tmp_path):
    """기준 없는 원본 엑셀: 다른 값은 제안(기본 반영), DB 에만 있는 행은 삭제 후보(기본 해제)."""
    from app.models import Patent
    s = loaded
    p = _patents(s)[0]
    p.title = "웹에서만 다른 명칭"
    extra = Patent(kind="특허", no=500, title="웹에서만 있는 특허", status="출원")
    s.add(extra)
    s.commit()
    d = build_diff(s, parse_workbook(mini_xlsx))
    assert d.mode == "2way" and d.base_export_id is None
    by = {(it.entity, it.entity_id): it for it in d.items if it.entity_id}
    it = by[("patent", p.id)]
    assert it.change == "update" and it.default_selected and it.fields["title"]["theirs"] != "웹에서만 다른 명칭"
    dl = by[("patent", extra.id)]
    assert dl.change == "delete" and not dl.default_selected


def test_web_added_row_not_delete_candidate(app, loaded, tmp_path):
    """3-way: 내보낸 뒤 웹에서 추가한 행은 엑셀에 없어도 삭제 후보가 아니다."""
    from app.models import Patent
    s = loaded
    out = tmp_path / "e.xlsx"
    export_full(s, out, "admin")
    s.add(Patent(kind="특허", no=777, title="웹 신규", status="출원"))
    s.commit()
    d = build_diff(s, parse_workbook(out))
    assert d.items == []


# ───────────────────────── 화면 ─────────────────────────
def _upload(client, path: Path, name="수정본.xlsx"):
    return client.post("/imports/diff", data={"file": (io.BytesIO(path.read_bytes()), name)},
                       content_type="multipart/form-data")


def test_diff_views_flow(app, client, loaded, scenario, fake_backup):
    from app.models import ImportBatch, Patent
    set_role(client, "finance")
    assert client.get("/imports/diff").status_code == 403
    set_role(client, "admin", "관리자")
    r = client.get("/imports/diff")
    assert r.status_code == 200 and "엑셀 올리기" in r.get_data(as_text=True)
    r = _upload(client, scenario["path"])
    assert r.status_code == 302 and "/imports/diff/" in r.headers["Location"]
    bid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    html = client.get(f"/imports/diff/{bid}").get_data(as_text=True)
    for word in ("추가", "수정", "삭제 후보", "충돌", "점검", "엑셀에서 고친 명칭", "웹 쪽 명칭", "pick_"):
        assert word in html
    with app.app_context():
        s2 = app.extensions["db_session_factory"]()
        info = json.loads(s2.get(ImportBatch, bid).summary_json)
        assert info["mode"] == "diff" and Path(info["diff_file"]).exists()
        s2.close()
    # 캐시 없이 파일에서 다시 읽기
    from app.views import imports as V
    V._diff_cache.clear()
    d = V.DiffResult.from_json(Path(info["diff_file"]).read_text(encoding="utf-8"))
    form = {}
    for i, it in enumerate(d.items):
        if it.default_selected:
            form[f"apply_{i}"] = "1"
        if it.change == "conflict":
            form[f"apply_{i}"] = "1"
            form[f"pick_{i}_title"] = "excel"
    r = client.post(f"/imports/diff/{bid}/apply", data=form)
    assert r.status_code == 302 and f"/imports/diff/{bid}/result" in r.headers["Location"]
    html = client.get(f"/imports/diff/{bid}/result").get_data(as_text=True)
    assert "반영했습니다" in html
    assert fake_backup == ["pre_import"]
    with app.app_context():
        s2 = app.extensions["db_session_factory"]()
        assert s2.get(Patent, scenario["c"]).title == "엑셀 쪽 명칭"
        b = s2.get(ImportBatch, bid)
        assert b.status == "applied" and b.actor == "관리자"
        assert not Path(info["diff_file"]).exists() and not Path(info["upload"]).exists()
        s2.close()
    # 다시 적용 시도 → 결과로
    r = client.post(f"/imports/diff/{bid}/apply", data={})
    assert "/result" in r.headers["Location"]


def test_diff_discard_and_bad_upload(app, client, loaded, scenario):
    set_role(client, "admin")
    r = client.post("/imports/diff", data={"file": (io.BytesIO(b"x"), "a.csv")}, content_type="multipart/form-data")
    assert r.status_code == 302 and r.headers["Location"].endswith("/imports/diff")
    bid = int(_upload(client, scenario["path"]).headers["Location"].rstrip("/").split("/")[-1])
    r = client.post(f"/imports/diff/{bid}/discard")
    assert r.status_code == 302
    assert client.get(f"/imports/diff/{bid}").status_code == 404
