import importlib.util
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from app.runtime_config import (
    ProductionConfigurationError,
    database_path,
    gemini_api_key,
    load_env_file,
    load_settings,
    production_configuration_errors,
    require_production_configuration,
    storage_dir,
)


REPO = Path(__file__).resolve().parents[2]


def test_env_file_supplies_gemini_key_without_replacing_existing(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "FORMBHARAT_GEMINI_API_KEY=from-file\n"
        "FORMBHARAT_GEMINI_PLANNER=gemini-3.8-flash\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("FORMBHARAT_GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("FORMBHARAT_GEMINI_PLANNER", "already-set")

    load_env_file(env_file)

    assert os.environ["FORMBHARAT_GEMINI_API_KEY"] == "from-file"
    assert os.environ["FORMBHARAT_GEMINI_PLANNER"] == "already-set"
    monkeypatch.delenv("FORMBHARAT_GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setattr("app.runtime_config.load_env_file", lambda path=None: None)
    assert gemini_api_key() == ""


def test_development_settings_keep_local_defaults(monkeypatch):
    monkeypatch.delenv("FORMBHARAT_ENV", raising=False)
    monkeypatch.delenv("HOST", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.delenv("FORMBHARAT_DATABASE_PATH", raising=False)
    monkeypatch.delenv("FORMBHARAT_STORAGE_DIR", raising=False)

    settings = load_settings()

    assert settings["environment"] == "development"
    assert settings["production"] is False
    assert settings["debug"] is True
    assert settings["host"] == "0.0.0.0"
    assert settings["port"] == 5000
    assert database_path() == REPO / "formbharat.db"
    assert storage_dir() == REPO / "documents"


def test_production_settings_disable_debug_and_read_host_port(monkeypatch, tmp_path):
    monkeypatch.setenv("FORMBHARAT_ENV", "production")
    monkeypatch.setenv("HOST", "127.0.0.1")
    monkeypatch.setenv("PORT", "8123")
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(tmp_path / "app.db"))
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(tmp_path / "files"))

    settings = load_settings()

    assert settings["environment"] == "production"
    assert settings["debug"] is False
    assert settings["host"] == "127.0.0.1"
    assert settings["port"] == 8123
    assert settings["database_path"] == tmp_path / "app.db"
    assert settings["storage_dir"] == tmp_path / "files"


def test_port_must_be_an_integer(monkeypatch):
    monkeypatch.setenv("PORT", "abc")
    with pytest.raises(ValueError, match="PORT"):
        load_settings()


def _load_main(module_name):
    spec = importlib.util.spec_from_file_location(
        module_name,
        REPO / "src" / "main.py",
    )
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


def _ready_production(monkeypatch, tmp_path):
    monkeypatch.setenv("FORMBHARAT_ENV", "production")
    monkeypatch.setenv("HOST", "127.0.0.1")
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(tmp_path / "app.db"))
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(tmp_path / "files"))
    monkeypatch.setenv("FORMBHARAT_SECRET_KEY", "production-test-secret-key-32chars")
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", "11" * 32)
    monkeypatch.setenv("FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION", "1")
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_ID", "")
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", "")


def test_development_does_not_require_production_settings(monkeypatch):
    monkeypatch.delenv("FORMBHARAT_ENV", raising=False)
    monkeypatch.delenv("FORMBHARAT_SECRET_KEY", raising=False)
    monkeypatch.delenv("FORMBHARAT_DOCUMENT_KEY", raising=False)
    monkeypatch.delenv("FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION", raising=False)

    assert production_configuration_errors() == []


def test_production_refuses_the_repository_and_a_missing_secret(monkeypatch, tmp_path):
    monkeypatch.setenv("FORMBHARAT_ENV", "production")
    monkeypatch.delenv("FORMBHARAT_DATABASE_PATH", raising=False)
    monkeypatch.delenv("FORMBHARAT_STORAGE_DIR", raising=False)
    monkeypatch.delenv("FORMBHARAT_SECRET_KEY", raising=False)
    monkeypatch.delenv("FORMBHARAT_DOCUMENT_KEY", raising=False)
    monkeypatch.delenv("FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION", raising=False)

    with pytest.raises(ProductionConfigurationError, match="FORMBHARAT_DATABASE_PATH"):
        require_production_configuration()

    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(REPO / "formbharat.db"))
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(tmp_path / "files"))
    monkeypatch.setenv("FORMBHARAT_SECRET_KEY", "production-test-secret-key-32chars")
    monkeypatch.setenv("FORMBHARAT_DOCUMENT_KEY", "11" * 32)
    monkeypatch.setenv("FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION", "1")
    with pytest.raises(ProductionConfigurationError, match="outside the repository"):
        require_production_configuration()


def test_production_refuses_live_razorpay_keys(monkeypatch, tmp_path):
    _ready_production(monkeypatch, tmp_path)
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_ID", "rzp_live_example")
    monkeypatch.setenv("FORMBHARAT_RAZORPAY_KEY_SECRET", "live-secret-is-not-used")

    with pytest.raises(ProductionConfigurationError, match="Live mode is not enabled"):
        require_production_configuration()


def test_complete_production_configuration_is_accepted(monkeypatch, tmp_path):
    _ready_production(monkeypatch, tmp_path)

    require_production_configuration()
    assert production_configuration_errors() == []


def test_production_serve_uses_waitress_without_debug(monkeypatch, tmp_path):
    from app import application_tracker
    from app import document_vault
    from app import profile
    from app import vacancy
    from app import verified_profile

    database = tmp_path / "formbharat.db"
    _ready_production(monkeypatch, tmp_path)
    monkeypatch.setenv("PORT", "8124")
    monkeypatch.setenv("FORMBHARAT_DATABASE_PATH", str(database))
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(tmp_path / "documents"))
    monkeypatch.setattr(profile, "DB_PATH", database)
    monkeypatch.setattr(vacancy, "DB_PATH", database)
    monkeypatch.setattr(application_tracker, "DB_PATH", database)
    monkeypatch.setattr(verified_profile, "DB_PATH", database)
    monkeypatch.setattr(document_vault, "DB_PATH", str(database))
    monkeypatch.setattr(document_vault, "STORAGE_DIR", str(tmp_path / "documents"))

    loaded = _load_main("formbharat_production_main")
    calls = {}

    def fake_serve(application, host, port, **proxy):
        calls["debug"] = application.debug
        calls["propagate"] = application.config["PROPAGATE_EXCEPTIONS"]
        calls["host"] = host
        calls["port"] = port
        calls["proxy"] = proxy

    import waitress

    monkeypatch.setattr(waitress, "serve", fake_serve)
    loaded.serve()
    from app.accounts import set_email_sender
    set_email_sender(None)
    response = loaded.app.test_client().get("/health")

    assert calls == {
        "debug": False,
        "propagate": False,
        "host": "127.0.0.1",
        "port": 8124,
        "proxy": {
            "trusted_proxy": "127.0.0.1",
            "trusted_proxy_count": 1,
            "trusted_proxy_headers": {"x-forwarded-proto"},
        },
    }
    assert response.status_code == 200
    body = response.get_json()
    assert body["status"] == "ok"
    assert body["document_uploads"] == "encrypted"
    assert body["password_reset"] == "disabled"
    assert body["checkout"] == "missing"
    assert "gemini_api_key" not in body
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "same-origin"
    assert loaded.app.config["SESSION_COOKIE_SECURE"] is True


def test_production_process_serves_health(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    env = os.environ.copy()
    env["FORMBHARAT_ENV"] = "production"
    env["HOST"] = "127.0.0.1"
    env["PORT"] = str(port)
    env["FORMBHARAT_DATABASE_PATH"] = str(tmp_path / "formbharat.db")
    env["FORMBHARAT_STORAGE_DIR"] = str(tmp_path / "documents")
    env["FORMBHARAT_SECRET_KEY"] = "production-test-secret-key-32chars"
    env["FORMBHARAT_DOCUMENT_KEY"] = "11" * 32
    env["FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION"] = "1"
    env["FORMBHARAT_RAZORPAY_KEY_ID"] = ""
    env["FORMBHARAT_RAZORPAY_KEY_SECRET"] = ""
    process = subprocess.Popen(
        [sys.executable, str(REPO / "src" / "main.py")],
        cwd=REPO,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        body = ""
        for _ in range(40):
            if process.poll() is not None:
                break
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/health",
                    timeout=1,
                ) as response:
                    body = response.read().decode("utf-8")
                    status = response.status
                break
            except Exception:
                time.sleep(0.25)
        else:
            status = 0
        output = ""
        if process.poll() is not None:
            output = process.stdout.read()
        assert status == 200
        assert '"status":"ok"' in body.replace(" ", "") or '"status": "ok"' in body
        assert "Debugger is active" not in output
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
