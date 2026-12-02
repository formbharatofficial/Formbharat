"""Site-scoped verified knowledge: never cross-site, never store PII."""

from app.site_knowledge import (
    clear_site,
    field_fingerprint,
    known_sites,
    lookup,
    remember,
    site_key_from_url,
)


def setup_function(_fn=None):
    clear_site()


def test_site_keys_isolate_hosts_and_file_pages():
    assert site_key_from_url("https://alpha.example/form") == "alpha.example"
    assert site_key_from_url("https://beta.example/form") == "beta.example"
    assert site_key_from_url("https://alpha.example/form") != site_key_from_url(
        "https://beta.example/form"
    )
    file_a = site_key_from_url("file:///tmp/simple-reg.html")
    file_b = site_key_from_url("file:///tmp/multi-page.html")
    assert file_a.startswith("file:")
    assert file_a != file_b


def test_remember_requires_readback_and_never_stores_values():
    site = "practice.example"
    fp = field_fingerprint({"id": "applicant_display_name", "label": "Full Name", "type": "text"})
    assert remember(site, fp, "name", readback_ok=False) is False
    assert lookup(site, fp) is None
    assert remember(site, fp, "name", readback_ok=True, confidence="high") is True
    found = lookup(site, fp)
    assert found["profile_key"] == "name"
    assert found["verified"] is True
    assert "value" not in found
    assert "Asha" not in str(found)


def test_mappings_do_not_propagate_across_sites():
    fp = field_fingerprint({"id": "contact_email", "label": "Email", "type": "email"})
    remember("site-a.example", fp, "email", readback_ok=True)
    assert lookup("site-a.example", fp)["profile_key"] == "email"
    assert lookup("site-b.example", fp) is None
    assert "site-a.example" in known_sites()
    assert "site-b.example" not in known_sites()


def test_protected_keys_are_never_remembered():
    fp = field_fingerprint({"id": "otp_box", "label": "OTP", "type": "text"})
    assert remember("safe.example", fp, "otp", readback_ok=True) is False
    assert remember("safe.example", fp, "password", readback_ok=True) is False
    assert lookup("safe.example", fp) is None


def test_disk_persistence_round_trip(tmp_path, monkeypatch):
    import app.site_knowledge as sk

    clear_site()
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(tmp_path))
    sk._LOADED = False
    sk._STORE.clear()
    fp = field_fingerprint({"id": "cand_name", "label": "Applicant Name", "type": "text"})
    assert remember("persist.example", fp, "name", readback_ok=True, confidence="high")
    path = tmp_path / "site_knowledge_v1.json"
    assert path.is_file()
    # Simulate process restart.
    sk._STORE.clear()
    sk._LOADED = False
    found = lookup("persist.example", fp)
    assert found is not None
    assert found["profile_key"] == "name"
    assert "value" not in found
    clear_site()
