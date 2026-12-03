"""WP6 — 백업·복원·보존·스케줄러 테스트."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from app.db import session_scope
from app.models import BackupLog, Setting, get_setting, set_setting
from app.services import backup


def _seed(app, n=5):
    with session_scope(app) as s:
        for i in range(n):
            s.add(Setting(key=f"seed_{i}", value=str(i)))


def test_backup_creates_valid_db_and_manifest(app):
    _seed(app)
    att = Path(app.config["ATTACH_DIR"]) / "1" / "등록증.pdf"
    att.parent.mkdir(parents=True)
    att.write_bytes(b"%PDF-1.4 test")

    r = backup.run_backup("manual", app)
    assert r["status"] == "ok", r
    db = Path(r["path"])
    assert db.is_file() and db.name.startswith("patent_") and db.suffix == ".db"
    assert backup.integrity_ok(db)[0]
    folder = db.parent
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["reason"] == "manual"
    assert manifest["db_sha256"] == backup.sha256_file(db)
    assert manifest["counts"]["setting"] == 5
    assert manifest["schema_version"] >= 1
    # exporter 미구현이어도 성공 + 생략 기록 (구현되면 포함)
    if manifest["xlsx_included"]:
        assert (folder / manifest["xlsx_file"]).is_file()
    else:
        assert "생략" in manifest["xlsx_note"]
    # 첨부 증분 미러
    mirrored = Path(app.config["LOCAL_BACKUP_DIR"]) / "attachments" / "1" / "등록증.pdf"
    assert mirrored.read_bytes() == b"%PDF-1.4 test"
    assert manifest["attachments"]["copied"] == 1
    r2 = backup.run_backup("manual", app, now=datetime.now() + timedelta(seconds=5))
    assert r2["manifest"]["attachments"] == {"files": 1, "copied": 0, "skipped": 1}

    with session_scope(app) as s:
        logs = s.query(BackupLog).all()
        assert len(logs) == 2 and all(lg.status == "ok" for lg in logs)
        st = backup.last_backup_status(s)
        assert st["status"] == "ok" and not st["stale"]
        assert backup.backup_banner(s) is None


def test_backup_extra_dir_and_partial(app, tmp_path):
    extra = tmp_path / "nas" / "특허백업"
    with session_scope(app) as s:
        set_setting(s, "backup_dir", str(extra))
    r = backup.run_backup("manual", app)
    assert r["status"] == "ok", r
    assert len(r["paths"]) == 2
    copied = list(extra.glob("*/patent_*.db"))
    assert len(copied) == 1 and backup.integrity_ok(copied[0])[0]

    blocker = tmp_path / "file_not_dir"
    blocker.write_text("x")
    with session_scope(app) as s:
        set_setting(s, "backup_dir", str(blocker / "sub"))
    r = backup.run_backup("manual", app, now=datetime.now() + timedelta(seconds=3))
    assert r["status"] == "partial" and "추가 경로 저장 실패" in r["message"]
    assert Path(r["path"]).is_file()   # 로컬은 성공


def test_backup_failure_logged_and_banner(app, monkeypatch):
    def boom(*a, **k):
        raise OSError("디스크 가득")
    monkeypatch.setattr(backup, "_online_backup", boom)
    r = backup.run_backup("scheduled", app)
    assert r["status"] == "failed" and "디스크 가득" in r["message"]
    with session_scope(app) as s:
        assert s.query(BackupLog).one().status == "failed"
        b = backup.backup_banner(s)
        assert b["level"] == "danger"


def test_banner_when_stale(app):
    with session_scope(app) as s:
        assert backup.backup_banner(s)["level"] == "warn"            # 기록 없음
        s.add(BackupLog(ts=datetime.now() - timedelta(hours=40), reason="scheduled", status="ok"))
    with session_scope(app) as s:
        assert "40시간" in backup.backup_banner(s)["message"]
        s.add(BackupLog(ts=datetime.now() - timedelta(hours=2), reason="scheduled", status="ok"))
    with session_scope(app) as s:
        assert backup.backup_banner(s) is None


def test_select_to_keep_policy():
    base = datetime(2026, 12, 3, 12, 30)
    stamps = []
    for d in range(400):                       # 400일, 하루 2회
        day = base - timedelta(days=d)
        stamps += [day, day.replace(hour=18)]
    keep = backup.select_to_keep(stamps, 30, 12)
    days = {s.date() for s in keep if s >= base - timedelta(days=29)}
    assert len(days) == 30
    assert sum(1 for s in keep if s.date() >= (base - timedelta(days=29)).date()) == 60
    old = [s for s in keep if s.date() < (base - timedelta(days=29)).date()]
    # 최근 12개월 각 달의 마지막 백업 (12월·11월은 이미 일일 보존에 포함될 수 있음)
    months = {(s.year, s.month) for s in keep}
    assert len(months) == 12
    for s in old:
        same_month = [x for x in stamps if (x.year, x.month) == (s.year, s.month)]
        assert s == max(same_month)


def test_retention_pruning_with_fake_dates(app):
    with session_scope(app) as s:
        set_setting(s, "retention_daily", "3")
        set_setting(s, "retention_monthly", "2")
    start = datetime(2026, 9, 25, 12, 30)
    for d in range(0, 50, 4):                  # 9/25 ~ 11/12, 4일 간격
        backup.run_backup("scheduled", app, now=start + timedelta(days=d))
    root = Path(app.config["LOCAL_BACKUP_DIR"])
    names = sorted(p.name for p in root.iterdir() if p.is_dir() and p.name[0].isdigit())
    stamps = [datetime.strptime(n, "%Y%m%d_%H%M%S") for n in names]
    # 최근 3개 날짜 + 최근 2개월(11월, 10월)의 마지막 백업
    assert [s.strftime("%m%d") for s in stamps] == ["1031", "1104", "1108", "1112"]
    assert all((root / n / f"patent_{n}.db").is_file() for n in names)
    assert (root / "attachments").is_dir()     # 미러 폴더는 정리 대상 아님


def test_restore_round_trip(app):
    _seed(app, 7)
    r = backup.run_backup("manual", app)
    counts_at_backup = r["manifest"]["counts"]
    with session_scope(app) as s:
        for row in s.query(Setting).filter(Setting.key.like("seed_%")).limit(4):
            s.delete(row)
        s.add(Setting(key="after_backup", value="x"))
    with session_scope(app) as s:
        assert s.query(Setting).filter(Setting.key.like("seed_%")).count() == 3

    res = backup.restore_backup(r["path"], app)
    assert res["status"] == "ok", res
    assert Path(res["pre_backup_path"]).is_file()
    with session_scope(app) as s:
        assert s.query(Setting).filter(Setting.key.like("seed_%")).count() == 7
        assert get_setting(s, "after_backup") is None
    now_counts = backup.table_counts(app.config["DB_PATH"])
    for table, n in counts_at_backup.items():
        if table in ("audit_log", "backup_log"):
            continue                          # 복원 기록이 추가됨
        assert now_counts[table] == n, table
    # 복원 전 DB 에는 변경분이 남아 있다
    conn = sqlite3.connect(res["pre_backup_path"])
    try:
        assert conn.execute("SELECT value FROM setting WHERE key='after_backup'").fetchone()[0] == "x"
    finally:
        conn.close()
    with session_scope(app) as s:
        from app.models import AuditLog
        assert s.query(AuditLog).filter_by(action="restore").count() == 1


def test_restore_rejects_bad_file(app, tmp_path):
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a database" * 100)
    res = backup.restore_backup(str(bad), app)
    assert res["status"] == "failed"
    res = backup.restore_backup(str(tmp_path / "missing.db"), app)
    assert res["status"] == "failed"


def test_check_backup_path(tmp_path):
    ok = backup.check_backup_path(tmp_path / "새폴더")
    assert ok["ok"] and not list((tmp_path / "새폴더").iterdir())
    f = tmp_path / "f"
    f.write_text("x")
    assert not backup.check_backup_path(f / "sub")["ok"]
    assert not backup.check_backup_path("")["ok"]
    assert backup.test_backup_path is backup.check_backup_path


def test_scheduler_not_started_in_tests(app):
    assert "backup_scheduler" not in app.extensions
    assert backup.start_scheduler(app) is None
    with session_scope(app) as s:
        set_setting(s, "backup_times", "07:05,23:59")
    sched = backup.start_scheduler(app, force=True)
    try:
        ids = sorted(j.id for j in sched.get_jobs())
        assert ids == ["backup_cron_0705", "backup_cron_2359"]   # TESTING 이면 catch-up 없음
        with session_scope(app) as s:
            set_setting(s, "backup_times", "12:30")
        assert backup.reschedule(app) == ["12:30"]
        assert [j.id for j in sched.get_jobs()] == ["backup_cron_1230"]
    finally:
        sched.shutdown(wait=False)
        app.extensions.pop("backup_scheduler", None)


def test_parse_times():
    assert backup.parse_times("18:30, 9:05;bad 25:00") == ["09:05", "18:30"]
    assert backup.parse_times(["12:30"]) == ["12:30"]


def test_manage_backup_command(app, monkeypatch, capsys):
    import manage
    monkeypatch.setattr(manage, "create_app", lambda: app)
    assert manage.main(["backup"]) == 0
    out = capsys.readouterr().out
    assert '"status": "ok"' in out


def test_count_sql_whitelist():
    assert backup.count_sql("patent") == 'SELECT COUNT(*) FROM "patent"'
    for bad in ('patent"; DROP TABLE x; --', "unknown_table", "1abc", "", None, "pat ent"):
        assert backup.count_sql(bad) is None
