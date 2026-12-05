"""WP1 — /imports 업로드·미리보기·적용, /issues 점검 화면."""
from __future__ import annotations

import io
import json
from pathlib import Path

from sqlalchemy import func, select

from tests.conftest import set_role


def _upload(client, path: Path, name: str = "현황.xlsx"):
    data = {"file": (io.BytesIO(path.read_bytes()), name)}
    return client.post("/imports/upload", data=data, content_type="multipart/form-data")


def _batch_id(resp) -> int:
    return int(resp.headers["Location"].rstrip("/").split("/")[-1])


def test_imports_requires_admin(client):
    set_role(client, "finance")
    assert client.get("/imports/").status_code == 403
    assert client.get("/issues/").status_code == 403


def test_index_renders_with_placeholders(client):
    set_role(client, "admin")
    r = client.get("/imports/")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "최초 가져오기" in html and "다시 올리기(변경 비교)" in html and "내보내기" in html


def test_upload_rejects_non_excel(client):
    set_role(client, "admin")
    r = client.post("/imports/upload", data={"file": (io.BytesIO(b"x"), "a.csv")},
                    content_type="multipart/form-data")
    assert r.status_code == 302 and r.headers["Location"].endswith("/imports/")


def test_full_flow_upload_preview_apply(app, client, mini_xlsx):
    from app.models import AuditLog, DataIssue, ImportBatch, Patent
    set_role(client, "admin", "테스터")
    r = _upload(client, mini_xlsx)
    assert r.status_code == 302 and "/imports/preview/" in r.headers["Location"]
    bid = _batch_id(r)
    r = client.get(f"/imports/preview/{bid}")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "가져오기 미리보기" in html and "점검 요약" in html and "PLACEHOLDER_ROW" in html

    r = client.post(f"/imports/apply/{bid}")
    assert r.status_code == 302 and f"/imports/result/{bid}" in r.headers["Location"]
    assert client.get(f"/imports/result/{bid}").status_code == 200
    with app.app_context():
        s = app.extensions["db_session_factory"]()
        b = s.get(ImportBatch, bid)
        assert b.status == "applied" and b.actor == "테스터"
        info = json.loads(b.summary_json)
        assert info["result"]["patents"] == 21 and info["upload"] is None
        assert s.scalar(select(func.count()).select_from(Patent)) == 21
        assert s.scalar(select(func.count()).select_from(DataIssue).where(DataIssue.batch_id == bid)) > 0
        assert s.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "import")) == 1
        s.close()
    # 업로드 임시파일 삭제 확인
    assert not any((Path(app.config["DATA_DIR"]) / "uploads").glob("*"))
    # 두 번째 업로드 → 미리보기에 교체 경고, 확인 문구 없이 교체 요청하면 거부
    bid2 = _batch_id(_upload(client, mini_xlsx))
    html = client.get(f"/imports/preview/{bid2}").get_data(as_text=True)
    assert "기존 데이터 교체" in html
    r = client.post(f"/imports/apply/{bid2}")   # replace 없이 → ImportRefused
    assert r.status_code == 302 and "/preview/" in r.headers["Location"]
    r = client.post(f"/imports/apply/{bid2}", data={"replace": "1", "confirm_text": "아니"})
    assert "/preview/" in r.headers["Location"]


def test_replace_via_view(app, client, mini_xlsx, monkeypatch):
    from app.services import backup
    monkeypatch.setattr(backup, "run_backup", lambda reason, app=None: {"status": "ok", "path": "B:/x.db"})
    set_role(client, "admin")
    client.post(f"/imports/apply/{_batch_id(_upload(client, mini_xlsx))}")
    bid = _batch_id(_upload(client, mini_xlsx))
    r = client.post(f"/imports/apply/{bid}", data={"replace": "1", "confirm_text": "교체"})
    assert f"/imports/result/{bid}" in r.headers["Location"]
    html = client.get(f"/imports/result/{bid}").get_data(as_text=True)
    assert "B:/x.db" in html


def test_discard(app, client, mini_xlsx):
    from app.models import ImportBatch
    set_role(client, "admin")
    bid = _batch_id(_upload(client, mini_xlsx))
    r = client.post(f"/imports/discard/{bid}")
    assert r.status_code == 302
    with app.app_context():
        s = app.extensions["db_session_factory"]()
        assert s.get(ImportBatch, bid) is None
        s.close()


def _imported(client, mini_xlsx):
    set_role(client, "admin", "점검자")
    client.post(f"/imports/apply/{_batch_id(_upload(client, mini_xlsx))}")


def test_issues_page_groups_and_filters(client, mini_xlsx):
    set_role(client, "admin")
    html = client.get("/issues/").get_data(as_text=True)
    assert "검토할 항목이 없습니다" in html
    _imported(client, mini_xlsx)
    r = client.get("/issues/")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "NO 중복" in html and "빈 예비행" in html
    html = client.get("/issues/?severity=auto_fixed&rule=MARKER").get_data(as_text=True)
    assert "*13*" in html
    assert client.get("/issues/?severity=all&state=all&page=99").status_code == 200


def test_issue_apply_value_and_audit(app, client, mini_xlsx):
    from app.models import AuditLog, DataIssue, Patent
    _imported(client, mini_xlsx)
    with app.app_context():
        s = app.extensions["db_session_factory"]()
        iss = s.scalar(select(DataIssue).where(DataIssue.rule_code == "BAD_DATE"))
        iid, pid = iss.id, iss.entity_id
        s.close()
    r = client.post(f"/issues/{iid}/apply", data={"value": "abc"})
    assert r.status_code == 302
    r = client.post(f"/issues/{iid}/apply", data={"value": "2016.06.17"})
    assert r.status_code == 302
    with app.app_context():
        s = app.extensions["db_session_factory"]()
        p = s.get(Patent, pid)
        assert p.reg_date.isoformat() == "2016-06-17" and p.reg_date_raw is None and p.version == 2
        iss = s.get(DataIssue, iid)
        assert iss.resolution == "applied" and iss.resolved_by == "점검자" and iss.resolved_at
        assert s.scalar(select(func.count()).select_from(AuditLog).where(
            AuditLog.entity == "patent", AuditLog.entity_id == str(pid), AuditLog.field == "reg_date")) == 1
        assert s.scalar(select(func.count()).select_from(AuditLog).where(
            AuditLog.entity == "data_issue", AuditLog.action == "resolve")) == 1
        s.close()
    # 다시 열기
    client.post(f"/issues/{iid}/reopen")
    with app.app_context():
        s = app.extensions["db_session_factory"]()
        assert s.get(DataIssue, iid).resolved_at is None
        s.close()


def test_issue_ignore_and_bulk(app, client, mini_xlsx):
    from app.models import DataIssue
    _imported(client, mini_xlsx)
    with app.app_context():
        s = app.extensions["db_session_factory"]()
        ids = [i.id for i in s.scalars(select(DataIssue).where(DataIssue.severity == "review"))]
        auto_n = s.scalar(select(func.count()).select_from(DataIssue).where(
            DataIssue.severity == "auto_fixed", DataIssue.rule_code == "TOTAL_COMPUTED"))
        s.close()
    client.post(f"/issues/{ids[0]}/ignore")
    client.post("/issues/bulk", data={"ids": [str(x) for x in ids[1:3]], "severity": "review"})
    client.post("/issues/bulk", data={"scope": "rule", "rule": "TOTAL_COMPUTED", "severity": "auto_fixed"})
    with app.app_context():
        s = app.extensions["db_session_factory"]()
        assert s.get(DataIssue, ids[0]).resolution == "ignored"
        assert all(s.get(DataIssue, i).resolution == "ignored" for i in ids[1:3])
        done = s.scalar(select(func.count()).select_from(DataIssue).where(
            DataIssue.rule_code == "TOTAL_COMPUTED", DataIssue.resolution == "acknowledged"))
        assert done == auto_n > 0
        s.close()
