import os
import sqlite3
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]


def repository_database():
    """The database file stored in the repository checkout."""
    return REPO_ROOT / "formbharat.db"


def is_repository_database(path):
    """True when a path is the repository database. This does not open it."""
    return os.path.normcase(os.path.abspath(str(path))) == os.path.normcase(
        os.path.abspath(str(repository_database()))
    )


def install_test_database_guard():
    """Stop a pytest process from opening the repository database.

    Production runs do not set PYTEST_CURRENT_TEST, so this guard stays idle.
    The check happens when a connection is requested.
    """
    if getattr(sqlite3, "_formbharat_database_guard", False):
        return
    original = sqlite3.connect

    def guarded(database, *args, **kwargs):
        if os.environ.get("PYTEST_CURRENT_TEST") and is_repository_database(database):
            raise RuntimeError("tests cannot open the repository database")
        return original(database, *args, **kwargs)

    sqlite3.connect = guarded
    sqlite3._formbharat_database_guard = True


def database_path():
    """Return the SQLite file used by the application.

    Unset configuration keeps the existing repository database.
    """
    configured = os.environ.get("FORMBHARAT_DATABASE_PATH", "").strip()
    if configured:
        return Path(configured).expanduser()
    return REPO_ROOT / "formbharat.db"


class ConfiguredDatabase:
    """Database location read when a connection is opened.

    Importing a module does not freeze the repository file. A later
    FORMBHARAT_DATABASE_PATH override is used. Tests may still replace a
    module DB_PATH with an explicit temporary file.
    """

    def __fspath__(self):
        return os.fspath(database_path())

    def __str__(self):
        return os.fspath(database_path())

    def __repr__(self):
        return f"ConfiguredDatabase({database_path()!r})"


def storage_dir():
    """Return the document storage directory.

    Unset configuration keeps the existing documents directory.
    """
    configured = os.environ.get("FORMBHARAT_STORAGE_DIR", "").strip()
    if configured:
        return Path(configured).expanduser()
    return REPO_ROOT / "documents"


def apply_document_vault_paths(vault):
    """Point the document vault at configured paths when they are set."""
    if os.environ.get("FORMBHARAT_DATABASE_PATH", "").strip():
        vault.DB_PATH = str(database_path())
    if os.environ.get("FORMBHARAT_STORAGE_DIR", "").strip():
        vault.STORAGE_DIR = str(storage_dir())


def load_env_file(path=None):
    """Load KEY=value lines from the repo .env. Existing variables stay as they are.

    Pytest does not read the repository .env. A test that needs a file passes
    that path explicitly. Production and development still load the default file.
    """
    file = Path(path) if path else REPO_ROOT / ".env"
    if path is None and os.environ.get("FORMBHARAT_PYTEST") == "1":
        return
    if not file.is_file():
        return
    for raw in file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        value = value.strip().strip('"').strip("'")
        if name and name not in os.environ:
            os.environ[name] = value


def gemini_api_key():
    """Return the Gemini key from the environment or .env. Never invent one."""
    load_env_file()
    for name in ("FORMBHARAT_GEMINI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


PAN_APPLICATION_URL = "https://www.pan.utiitsl.com/PAN/newA.html"


def pan_application_url():
    """Indian-citizen Form 93 entry. An environment value overrides the default.

    Loading the FormBharat page does not open this address.
    """
    configured = os.environ.get("FORMBHARAT_PAN_APPLICATION_URL", "").strip()
    return configured or PAN_APPLICATION_URL


class ProductionConfigurationError(RuntimeError):
    """Production startup is missing a required setting.

    The message names the setting. It never includes secret values.
    """


def _inside_repository(path):
    candidate = Path(path).expanduser().resolve()
    root = REPO_ROOT.resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return False
    return True


def production_configuration_errors():
    """Safe production problems. Development returns an empty list."""
    if os.environ.get("FORMBHARAT_ENV", "").strip().lower() != "production":
        return []
    errors = []
    if not os.environ.get("FORMBHARAT_DATABASE_PATH", "").strip():
        errors.append("FORMBHARAT_DATABASE_PATH is required in production.")
    elif is_repository_database(database_path()) or _inside_repository(database_path()):
        errors.append("The production database must be outside the repository checkout.")
    if not os.environ.get("FORMBHARAT_STORAGE_DIR", "").strip():
        errors.append("FORMBHARAT_STORAGE_DIR is required in production.")
    elif _inside_repository(storage_dir()):
        errors.append("Production document storage must be outside the repository checkout.")
    secret = os.environ.get("FORMBHARAT_SECRET_KEY", "").strip()
    if len(secret) < 32:
        errors.append("FORMBHARAT_SECRET_KEY must contain at least 32 characters in production.")
    from app.document_encryption import encryption_status

    if encryption_status().get("new_uploads") != "encrypted":
        errors.append(
            "Production requires FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION=1 "
            "and a valid 32-byte FORMBHARAT_DOCUMENT_KEY."
        )
    if os.environ.get("FORMBHARAT_RAZORPAY_KEY_ID", "").strip().startswith("rzp_live"):
        errors.append("Razorpay live keys are refused. Live mode is not enabled.")
    if os.environ.get("FORMBHARAT_BYPASS_FILL_FEE", "").strip() == "1":
        errors.append("FORMBHARAT_BYPASS_FILL_FEE is not allowed in production.")
    return errors


def require_production_configuration():
    """Stop production startup before it opens the repository database."""
    errors = production_configuration_errors()
    if errors:
        raise ProductionConfigurationError(" ".join(errors))


def trusted_local_proxy():
    """Trust one loopback hop for the forwarded scheme only.

    Waitress 3 otherwise removes X-Forwarded-Proto before Flask sees it.
    The client address and forwarded host stay untrusted.
    """
    return {
        "trusted_proxy": "127.0.0.1",
        "trusted_proxy_count": 1,
        "trusted_proxy_headers": {"x-forwarded-proto"},
    }


def load_settings():
    """Read deployment settings. Production never enables the debugger."""
    environment = os.environ.get("FORMBHARAT_ENV", "development").strip().lower()
    production = environment == "production"
    host = os.environ.get("HOST", "0.0.0.0").strip() or "0.0.0.0"
    port_text = os.environ.get("PORT", "5000").strip() or "5000"
    if not port_text.isdigit():
        raise ValueError("PORT must be an integer between 1 and 65535")
    port = int(port_text)
    if not 1 <= port <= 65535:
        raise ValueError("PORT must be an integer between 1 and 65535")
    return {
        "environment": "production" if production else "development",
        "production": production,
        "debug": False if production else True,
        "host": host,
        "port": port,
        "database_path": database_path(),
        "storage_dir": storage_dir(),
    }
