"""Keep pytest away from the repository database and the developer .env."""

import os

os.environ["FORMBHARAT_PYTEST"] = "1"
for _name in (
    "FORMBHARAT_ENV",
    "FORMBHARAT_DATABASE_PATH",
    "FORMBHARAT_STORAGE_DIR",
    "FORMBHARAT_DOCUMENT_KEY",
    "FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION",
    "FORMBHARAT_SECRET_KEY",
    "FORMBHARAT_RAZORPAY_KEY_ID",
    "FORMBHARAT_RAZORPAY_KEY_SECRET",
    "FORMBHARAT_BYPASS_FILL_FEE",
    "FORMBHARAT_SEMANTIC_PROVIDER",
    "FORMBHARAT_GEMINI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
):
    os.environ.pop(_name, None)

from app.runtime_config import install_test_database_guard

install_test_database_guard()
