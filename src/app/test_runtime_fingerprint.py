"""The loaded browser.py hash is fixed at import and compared with disk."""

from app.browser import runtime_fingerprint


def test_fresh_import_matches_the_file_on_disk():
    report = runtime_fingerprint()
    assert report["pid"] > 0
    assert report["loaded_source"].endswith("browser.py")
    assert len(report["loaded_sha256"]) == 64
    assert report["loaded_sha256"] == report["disk_sha256"]
    assert report["match"] is True
