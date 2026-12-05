"""공통 픽스처.

- app     : 임시 data_dir/instance_dir 를 쓰는 앱 (테스트마다 새 DB)
- client  : 테스트 클라이언트
- db      : 앱 컨텍스트 안의 세션 (with session_scope 와 동일하게 commit/rollback 은 직접)
- set_role(client, role, actor_name=None) : 세션 역할 직접 설정 (passcode 없이)
- set_passcodes(app) : finance='fin-1234', admin='adm-1234' 로 설정
- mini_xlsx : tests/fixtures/mini.xlsx 경로 (없으면 생성)
- CSRFClient : app.test_client() 가 돌려주는 클라이언트. POST/PUT/PATCH/DELETE 에 세션 CSRF 토큰을
               X-CSRFToken 헤더로 자동으로 붙인다(CSRF 검사는 테스트에서도 켜져 있음).
               토큰 없이 보내려면 flask.testing.FlaskClient(app, app.response_class) 를 직접 쓴다.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from flask.testing import FlaskClient  # noqa: E402

from app import create_app  # noqa: E402
from app import csrf  # noqa: E402
from app.auth import roles  # noqa: E402


class CSRFClient(FlaskClient):
    """상태 변경 요청에 세션 CSRF 토큰 헤더를 자동으로 붙이는 테스트 클라이언트."""

    def open(self, *args, **kwargs):
        method = str(kwargs.get("method") or "GET").upper()
        if method in csrf.UNSAFE_METHODS:
            headers = dict(kwargs.pop("headers", None) or {})
            if csrf.HEADER not in headers:
                with self.session_transaction() as sess:
                    tok = sess.get(csrf.SESSION_KEY)
                    if not tok:
                        import secrets
                        tok = sess[csrf.SESSION_KEY] = secrets.token_urlsafe(16)
                headers[csrf.HEADER] = tok
            kwargs["headers"] = headers
        return super().open(*args, **kwargs)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PASSCODES = {"finance": "fin-1234", "admin": "adm-1234"}


@pytest.fixture()
def app(tmp_path):
    roles.reset_lockouts()
    app = create_app({
        "data_dir": str(tmp_path / "data"),
        "instance_dir": str(tmp_path / "instance"),
        "SECRET_KEY": "test-secret",
    })
    app.config.update(TESTING=True)
    app.test_client_class = CSRFClient
    yield app
    app.extensions["db_engine"].dispose()
    roles.reset_lockouts()


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def db(app):
    """앱 컨텍스트 안에서 쓰는 세션. 테스트 끝에 close."""
    with app.app_context():
        s = app.extensions["db_session_factory"]()
        try:
            yield s
        finally:
            s.rollback()
            s.close()


def set_role(client, role: str, actor_name: str | None = None) -> None:
    """passcode 없이 세션 역할을 바로 설정한다."""
    with client.session_transaction() as sess:
        sess[roles.SESSION_ROLE] = role
        sess[roles.SESSION_LAST_SEEN] = time.time()
        if actor_name is not None:
            sess[roles.SESSION_ACTOR] = actor_name


def set_passcodes(app) -> dict[str, str]:
    """finance/admin passcode 를 PASSCODES 값으로 설정."""
    from app.db import session_scope
    with session_scope(app) as s:
        for role, code in PASSCODES.items():
            roles.set_passcode(s, role, code)
    return dict(PASSCODES)


@pytest.fixture()
def as_role(client):
    """사용: as_role('finance') → client 세션 역할 설정 후 client 반환."""
    def _set(role: str, actor_name: str | None = None):
        set_role(client, role, actor_name)
        return client
    return _set


@pytest.fixture(scope="session")
def mini_xlsx() -> Path:
    """합성 엑셀 픽스처 경로 (없으면 make_mini.py 로 생성)."""
    path = FIXTURES / "mini.xlsx"
    if not path.exists():
        sys.path.insert(0, str(FIXTURES))
        import make_mini  # type: ignore
        make_mini.build(path)
    return path
