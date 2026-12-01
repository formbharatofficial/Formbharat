import re

from flask import Flask
from waitress.proxy_headers import proxy_headers_middleware

from app import accounts, profile
from app.request_guard import install_request_guard
from app.runtime_config import trusted_local_proxy


def _wrapped(app):
    app.wsgi_app = proxy_headers_middleware(app.wsgi_app, **trusted_local_proxy())
    return app


def _proxy_result(remote_addr):
    seen = {}

    def application(environ, start_response):
        seen["scheme"] = environ.get("wsgi.url_scheme")
        seen["proto"] = environ.get("HTTP_X_FORWARDED_PROTO")
        seen["remote"] = environ.get("REMOTE_ADDR")
        start_response("200 OK", [])
        return [b"ok"]

    wrapped = proxy_headers_middleware(application, **trusted_local_proxy())
    environ = {
        "REQUEST_METHOD": "GET",
        "PATH_INFO": "/",
        "QUERY_STRING": "",
        "SERVER_NAME": "127.0.0.1",
        "SERVER_PORT": "5000",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "wsgi.version": (1, 0),
        "wsgi.url_scheme": "http",
        "wsgi.input": None,
        "wsgi.errors": None,
        "wsgi.multithread": False,
        "wsgi.multiprocess": False,
        "wsgi.run_once": False,
        "REMOTE_ADDR": remote_addr,
        "HTTP_HOST": "127.0.0.1:8443",
        "HTTP_X_FORWARDED_PROTO": "https",
        "HTTP_X_FORWARDED_FOR": "203.0.113.9",
        "HTTP_X_FORWARDED_HOST": "evil.test",
    }
    wrapped(environ, lambda status, headers: None)
    return seen


def test_only_the_loopback_proxy_can_mark_https():
    settings = trusted_local_proxy()
    assert settings["trusted_proxy"] == "127.0.0.1"
    assert settings["trusted_proxy_count"] == 1
    assert settings["trusted_proxy_headers"] == {"x-forwarded-proto"}

    trusted = _proxy_result("127.0.0.1")
    assert trusted["scheme"] == "https"
    assert trusted["proto"] == "https"
    assert trusted["remote"] == "127.0.0.1"

    outsider = _proxy_result("203.0.113.8")
    assert outsider["scheme"] == "http"
    assert outsider["proto"] is None
    assert outsider["remote"] == "203.0.113.8"


def _account_app(monkeypatch, tmp_path):
    database = tmp_path / "formbharat.db"
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(database))
    monkeypatch.delenv("FORMBHARAT_ENV", raising=False)
    monkeypatch.setattr(profile, "DB_PATH", database)
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.secret_key = "local-proxy-test-secret"

    @app.route("/")
    def home():
        return "home"

    install_request_guard(app)
    accounts.register_account_routes(app)
    accounts.set_email_sender(None)
    accounts._clear_limits()
    return _wrapped(app)


def _through_proxy(client, method, path, **kwargs):
    headers = dict(kwargs.pop("headers", {}) or {})
    headers.setdefault("X-Forwarded-Proto", "https")
    return getattr(client, method)(
        path,
        base_url="http://127.0.0.1:8443",
        headers=headers,
        **kwargs,
    )


def test_registration_through_the_local_proxy_keeps_strict_cookies(monkeypatch, tmp_path):
    app = _account_app(monkeypatch, tmp_path)
    client = app.test_client()
    page = _through_proxy(client, "get", "/account/register")
    assert page.status_code == 200
    cookie = " ".join(page.headers.getlist("Set-Cookie"))
    assert "Secure" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=Strict" in cookie
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.get_data(as_text=True)).group(1)

    created = _through_proxy(
        client,
        "post",
        "/account/register",
        data={
            "csrf_token": token,
            "full_name": "Local Check",
            "mobile": "9876543210",
            "email": "local-proxy@example.com",
            "password": "proxy-check-15",
            "confirm_password": "proxy-check-15",
            "accept_terms": "yes",
        },
        headers={"Origin": "https://127.0.0.1:8443"},
    )
    assert created.status_code == 302
    assert created.headers["Location"].endswith("/")

    rejected = _through_proxy(
        client,
        "post",
        "/account/login",
        data={
            "csrf_token": token,
            "email": "local-proxy@example.com",
            "password": "proxy-check-15",
        },
        headers={"Origin": "https://evil.test"},
    )
    assert rejected.status_code == 403
    assert rejected.get_json()["error"] == "cross-origin request was rejected"

    outsider = client.post(
        "/account/login",
        base_url="http://127.0.0.1:8443",
        data={
            "csrf_token": token,
            "email": "other@example.com",
            "password": "proxy-check-15",
        },
        headers={
            "Origin": "https://127.0.0.1:8443",
            "X-Forwarded-Proto": "https",
        },
        environ_base={"REMOTE_ADDR": "203.0.113.8"},
    )
    assert outsider.status_code == 403
    assert outsider.get_json()["error"] == "cross-origin request was rejected"

    hidden = _through_proxy(
        client,
        "post",
        "/account/login",
        data={
            "csrf_token": token,
            "email": "local-proxy@example.com",
            "password": "proxy-check-15",
        },
        headers={"Origin": "null"},
    )
    assert hidden.status_code == 403
    assert hidden.get_json()["error"] == "cross-origin request was rejected"
