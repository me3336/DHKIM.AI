"""권한 전환 후 리다이렉트가 외부 사이트로 나가지 않는지 확인."""
from app.auth.views import _safe_next


def test_safe_next_rejects_external():
    assert _safe_next("https://evil.example/") is None
    assert _safe_next("//evil.example/") is None
    assert _safe_next("/\\evil.example") is None
    assert _safe_next("") is None
    assert _safe_next(None) is None


def test_safe_next_allows_local_paths():
    assert _safe_next("/patents/?kind=특허") == "/patents/?kind=특허"
    assert _safe_next("/") == "/"


def test_unlock_form_redirect_stays_local(client):
    resp = client.post(
        "/auth/unlock",
        data={"role": "admin", "passcode": "wrong", "next": "https://evil.example/"},
        headers={"Referer": "https://evil.example/x"},
    )
    assert resp.status_code in (302, 303)
    loc = resp.headers["Location"]
    assert "evil.example" not in loc
