"""WP6 — 관리자 설정·변경 이력 화면 테스트."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.auth import roles
from app.db import session_scope
from app.models import AnnuityRule, AuditLog, BackupLog, CodeStatus, ImportBatch, TermRule, get_setting
from tests.conftest import set_role

ADMIN_TABS = ("passcode", "backup", "codes", "rules", "alerts", "system")


@pytest.mark.parametrize("role", ["viewer", "finance"])
def test_admin_and_history_forbidden(client, role):
    set_role(client, role)
    assert client.get("/admin/").status_code == 403
    assert client.get("/history/").status_code == 403
    assert client.get("/history/export").status_code == 403
    assert client.post("/admin/backup/run").status_code == 403
    assert client.post("/admin/passcode", data={"role": "admin", "passcode": "zzzz", "confirm": "zzzz"}).status_code == 403


@pytest.mark.parametrize("tab", ADMIN_TABS)
def test_admin_tabs_render(client, tab):
    set_role(client, "admin")
    r = client.get(f"/admin/?tab={tab}")
    assert r.status_code == 200, tab
    html = r.data.decode()
    assert "관리자 설정" in html
    if tab == "system":
        assert "http://" in html and "patent.db" in html and "스키마 버전" in html
    if tab == "codes":
        assert 'type="color"' in html and "#16a34a" in html


def test_passcode_change(client, app):
    set_role(client, "admin", "관리자")
    r = client.post("/admin/passcode", data={"role": "finance", "passcode": "new-pass", "confirm": "new-pass"})
    assert r.status_code == 302
    with session_scope(app) as s:
        assert roles.check_passcode(s, "finance", "new-pass")
        a = s.query(AuditLog).filter_by(action="set_passcode").one()
        assert a.entity_id == "passcode_finance" and a.old is None and a.new is None and a.actor_name == "관리자"
    # 불일치·짧은 암호는 거부
    client.post("/admin/passcode", data={"role": "finance", "passcode": "abcd1", "confirm": "abcd2"})
    client.post("/admin/passcode", data={"role": "finance", "passcode": "ab", "confirm": "ab"})
    with session_scope(app) as s:
        assert roles.check_passcode(s, "finance", "new-pass")
    html = client.get("/admin/?tab=passcode").data.decode()
    assert "설정됨" in html


def test_code_status_color_update_refreshes_cache(client, app):
    set_role(client, "admin")
    assert ".chip.st-등록 { --chip: #16a34a; }" in client.get("/").data.decode()
    r = client.post("/admin/codes/status", data={"color__등록": "#123ABC", "sort__등록": "9",
                                                 "new_name": "심사중", "new_color": "#00ff00"})
    assert r.status_code == 302
    with session_scope(app) as s:
        assert s.get(CodeStatus, "등록").color == "#123abc"
        assert s.get(CodeStatus, "등록").sort == 9
        assert s.get(CodeStatus, "심사중").color == "#00ff00"
        assert s.query(AuditLog).filter_by(entity="code_status", entity_id="등록", field="color").count() == 1
    html = client.get("/").data.decode()
    assert ".chip.st-등록 { --chip: #123abc; }" in html and ".chip.st-심사중" in html
    # 잘못된 색은 무시
    client.post("/admin/codes/status", data={"color__등록": "red"})
    with session_scope(app) as s:
        assert s.get(CodeStatus, "등록").color == "#123abc"


def test_business_unit_and_country(client, app):
    set_role(client, "admin")
    client.post("/admin/codes/business_unit", data={"new_name": "신사업"})
    client.post("/admin/codes/country", data={"new_name": "베트남", "sort__한국": "0"})
    from app.models import CodeBusinessUnit, Country
    with session_scope(app) as s:
        assert s.get(CodeBusinessUnit, "신사업") is not None
        assert s.get(Country, "베트남") is not None and s.get(Country, "한국").sort == 0
    client.post("/admin/codes/business_unit", data={"delete__신사업": "1"})
    with session_scope(app) as s:
        assert s.get(CodeBusinessUnit, "신사업") is None


def test_annuity_and_term_rules(client, app):
    set_role(client, "admin")
    with session_scope(app) as s:
        rule = s.query(AnnuityRule).filter_by(country="미국").first()
        rid = rule.id
    p = f"r{rid}__"
    r = client.post("/admin/rules/annuity", data={
        f"{p}country": "미국", f"{p}kind": "", f"{p}base": "REG", f"{p}rule": "US_MAINT",
        f"{p}start_year": "", f"{p}months": "42, 90, 140", f"{p}accuracy_note": "수정됨",
        "new__country": "베트남", "new__base": "FILE", "new__rule": "YEARLY", "new__start_year": "2",
        "new__active": "1",
    })
    assert r.status_code == 302
    with session_scope(app) as s:
        rule = s.get(AnnuityRule, rid)
        assert rule.months == [42, 90, 140] and rule.accuracy_note == "수정됨" and rule.active is False
        vn = s.query(AnnuityRule).filter_by(country="베트남").one()
        assert vn.base == "FILE" and vn.start_year == 2 and vn.active
        assert s.query(AuditLog).filter_by(entity="annuity_rule").count() >= 3
    client.post("/admin/rules/term", data={"base__실용신안": "FILE", "years__실용신안": "12"})
    with session_scope(app) as s:
        assert s.get(TermRule, "실용신안").years == 12


def test_alert_thresholds(client, app):
    set_role(client, "admin")
    client.post("/admin/alerts", data={"alert_d30": "14", "alert_d90": "60"})
    with session_scope(app) as s:
        assert get_setting(s, "alert_d30") == "14" and get_setting(s, "alert_d90") == "60"
    client.post("/admin/alerts", data={"alert_d30": "90", "alert_d90": "30"})   # 역전 → 거부
    with session_scope(app) as s:
        assert get_setting(s, "alert_d30") == "14"


def test_backup_settings_run_and_restore_views(client, app, tmp_path):
    set_role(client, "admin")
    extra = tmp_path / "share"
    r = client.post("/admin/backup/test", json={"path": str(extra)})
    assert r.get_json()["ok"] is True
    client.post("/admin/backup/settings", data={"backup_dir": str(extra), "backup_times": "08:00, 19:15",
                                                "retention_daily": "10", "retention_monthly": "6"})
    with session_scope(app) as s:
        assert get_setting(s, "backup_times") == "08:00,19:15"
        assert get_setting(s, "retention_daily") == "10"
        assert s.query(AuditLog).filter_by(entity="setting", entity_id="backup_dir").count() == 1
    r = client.post("/admin/backup/run", headers={"Accept": "application/json"})
    data = r.get_json()
    assert data["status"] == "ok" and len(data["paths"]) == 2
    html = client.get("/admin/?tab=backup").data.decode()
    assert "성공" in html and "08:00, 19:15" in html
    name = data["paths"][0].replace("\\", "/").rsplit("/", 1)[1]

    # 확인 문구가 틀리면 복원하지 않음
    client.post("/admin/backup/restore", data={"name": name, "confirm": "ok"})
    with session_scope(app) as s:
        assert s.query(AuditLog).filter_by(action="restore").count() == 0
    r = client.post("/admin/backup/restore", data={"name": name, "confirm": "복원"})
    assert r.status_code == 302
    with session_scope(app) as s:
        assert s.query(AuditLog).filter_by(action="restore").count() == 1
    assert client.get("/admin/?tab=backup").status_code == 200


def _seed_audit(app):
    now = datetime.now()
    with session_scope(app) as s:
        batch = ImportBatch(filename="현황.xlsm", status="applied")
        s.add(batch)
        s.flush()
        rows = [
            AuditLog(ts=now - timedelta(days=10), role="admin", actor_name="박관리", entity="patent",
                     entity_id="1", action="update", field="title", old="옛 명칭", new="새 명칭"),
            AuditLog(ts=now - timedelta(days=1), role="finance", actor_name="김재경", entity="ledger_entry",
                     entity_id="5", action="update", field="fee", old="100", new="200"),
            AuditLog(ts=now, role="admin", actor_name="system", entity="patent", entity_id="2",
                     action="import", new='{"title": "가져온 특허"}', batch_id=str(batch.id)),
        ]
        s.add_all(rows)
        return batch.id


def test_history_filters_and_export(client, app):
    bid = _seed_audit(app)
    set_role(client, "admin")
    html = client.get("/history/").data.decode()
    assert "옛 명칭" in html and "김재경" in html and "현황.xlsm" in html

    html = client.get("/history/?entity=ledger_entry").data.decode()
    assert "김재경" in html and "옛 명칭" not in html
    html = client.get("/history/?actor=박관리").data.decode()
    assert "옛 명칭" in html and "김재경" not in html
    html = client.get("/history/?role=finance").data.decode()
    assert "김재경" in html and "박관리" not in html
    d = (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%d")
    html = client.get(f"/history/?date_from={d}").data.decode()
    assert "옛 명칭" not in html and "김재경" in html
    html = client.get("/history/?q=새 명칭").data.decode()
    assert "옛 명칭" in html and "김재경" not in html
    html = client.get(f"/history/?batch={bid}").data.decode()
    assert "가져온 특허" in html and "옛 명칭" not in html

    r = client.get("/history/export?format=csv&entity=patent")
    assert r.status_code == 200 and r.mimetype == "text/csv"
    text = r.data.decode("utf-8-sig")
    assert "옛 명칭" in text and "김재경" not in text
    r = client.get("/history/export?format=xlsx")
    assert r.status_code == 200 and r.data[:2] == b"PK"
    import io

    from openpyxl import load_workbook
    ws = load_workbook(io.BytesIO(r.data)).active
    assert ws.max_row >= 4 and ws["A1"].value == "id"


def test_history_pagination(client, app):
    with session_scope(app) as s:
        for i in range(120):
            s.add(AuditLog(role="admin", entity="patent", entity_id=str(i), action="update",
                           field="remark", old=str(i), new=f"v{i}"))
    set_role(client, "admin")
    html = client.get("/history/").data.decode()
    assert "다음 ›" in html and html.count('class="diff-new"') == 50
    html = client.get("/history/?page=3&entity=patent").data.decode()
    assert html.count('class="diff-new"') == 20


def test_backup_log_rendered_in_admin(client, app):
    with session_scope(app) as s:
        s.add(BackupLog(reason="scheduled", status="failed", message="공유폴더 접근 거부"))
    set_role(client, "admin")
    html = client.get("/admin/?tab=backup").data.decode()
    assert "공유폴더 접근 거부" in html and "실패" in html and "banner-danger" in html


def test_history_export_neutralizes_formulas(client, app):
    payloads = ["=HYPERLINK(\"http://evil\",\"x\")", "+1+1", "-2", "@SUM(A1)", "\tTAB", "\rCR"]
    with session_scope(app) as s:
        for i, p in enumerate(payloads):
            s.add(AuditLog(role="admin", actor_name="=cmd|' /C calc'!A0", entity="patent", entity_id=str(i),
                           action="update", field="title", old="정상 값", new=p))
    set_role(client, "admin")
    import csv
    import io

    text = client.get("/history/export?format=csv").data.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text, newline="")))[1:]
    new_vals = {r[11] for r in rows}
    assert new_vals == {"'" + p for p in payloads}
    assert all(r[3].startswith("'=") for r in rows)
    assert all(r[10] == "정상 값" for r in rows)

    from openpyxl import load_workbook
    ws = load_workbook(io.BytesIO(client.get("/history/export?format=xlsx").data)).active
    vals = [ws.cell(row=i, column=12).value for i in range(2, ws.max_row + 1)]
    # XML 저장 시 CR 은 LF 로 정규화된다
    assert sorted(vals) == sorted("'" + p.replace("\r", "\n") for p in payloads)
    for i in range(2, ws.max_row + 1):
        c = ws.cell(row=i, column=12)
        assert c.data_type == "s" and not str(c.value).startswith("=")
