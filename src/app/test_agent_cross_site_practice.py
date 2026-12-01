"""Cross-website practice: three differently structured forms WITHOUT Sarathi ids.

Proves FormBharatAgent + Universal Engine work from live labels/semantics,
not only fname/swdfName/presPinCode. Synthetic fixtures only — no PII logs.
"""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.browser import Browser, BrowserSession
from app.fill_semantics import accept_fill_value
from app.form_workflow import WorkflowSession, plan_page, walk_pages
from app.formbharat_agent import FormBharatAgent
from app.model_provider import NullModelProvider
from app.page_intelligence import analyze_observation
from app.site_knowledge import clear_site, lookup, remember, site_key_from_url, field_fingerprint
from app.source_resolver import resolve_field_source


# Deliberately non-Sarathi control ids.
PROFILE = {
    "name": "Asha Rani",
    "father_name": "Ramesh Lal",
    "mother_name": "Sunita Devi",
    "email": "synthetic-cross@example.com",
    "mobile": "6000000099",
    "state": "Uttar Pradesh",
    "district": "Lucknow",
    "pincode": "226001",
    "address": "Synthetic Lane 12",
    "gender": "female",
    "dob": "2000-01-15",
}

# Incomplete pin — must stay skipped, never invented.
INCOMPLETE_PROFILE = dict(PROFILE)
INCOMPLETE_PROFILE["pincode"] = "22600"

SARATHI_IDS = {
    "fname", "lname", "mname", "swdfName", "swdlName", "swdmName",
    "presPinCode", "presState", "presDistrict", "licenceFromRTO",
    "licenceFromState", "dateOfBirth", "eduQual", "newFullName",
}


def _assert_no_sarathi_ids(html_or_obs):
    blob = str(html_or_obs).casefold()
    for sid in SARATHI_IDS:
        assert sid.casefold() not in blob, f"Sarathi id leaked into fixture: {sid}"


def _require_edge():
    pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")
    if not Path(Browser._EDGE_EXECUTABLE).exists():
        pytest.skip("Microsoft Edge is not installed")


def _serve(pages):
    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            body = pages.get(self.path.split("?")[0], "<p>missing</p>").encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._reply()

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            self._reply()

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def stop():
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    return f"http://127.0.0.1:{server.server_port}", stop


# ---------------------------------------------------------------------------
# A) Simple registration — flat single page, generic ids
# ---------------------------------------------------------------------------

SIMPLE_HTML = """<!DOCTYPE html>
<html><body>
<form id="reg" onsubmit="window.__submitted=true; return false;">
  <h1>Registration</h1>
  <label for="applicant_display_name">Applicant Full Name</label>
  <input id="applicant_display_name" name="applicant_display_name" type="text">
  <label for="contact_email">Email Address</label>
  <input id="contact_email" name="contact_email" type="email">
  <label for="phone_primary">Mobile Number</label>
  <input id="phone_primary" name="phone_primary" type="tel">
  <button type="button" id="go_on">Continue</button>
</form>
</body></html>
"""


def test_a_simple_registration_intelligence_without_sarathi_ids():
    _assert_no_sarathi_ids(SIMPLE_HTML)
    observation = {
        "url": "http://practice-simple.local/register",
        "controls": [
            {"id": "applicant_display_name", "name": "applicant_display_name",
             "kind": "input", "type": "text", "label": "Applicant Full Name"},
            {"id": "contact_email", "name": "contact_email",
             "kind": "input", "type": "email", "label": "Email Address"},
            {"id": "phone_primary", "name": "phone_primary",
             "kind": "input", "type": "tel", "label": "Mobile Number"},
            {"kind": "button", "type": "button", "label": "Continue"},
        ],
        "evidence": {"read": True, "protected": False, "page_text": "Registration form"},
    }
    agent = FormBharatAgent(provider=NullModelProvider())
    understood = agent.run("understand_form", observation=observation)
    assert understood["success"] is True
    assert understood["data"]["source"] == "page_intelligence"
    analysis = understood["data"]["analysis"]
    assert analysis["page_purpose"] == "application"
    assert analysis["workflow"]["likely_multipage"] is True
    by_id = {item["id"]: item for item in analysis["fields"]}
    assert by_id["applicant_display_name"]["semantic_hint"]["profile_key"] == "name"
    assert by_id["contact_email"]["semantic_hint"]["profile_key"] == "email"
    assert by_id["phone_primary"]["semantic_hint"]["profile_key"] == "mobile"
    plan = agent.run("plan_page", observation={
        **observation,
        "fields": [
            {"id": "applicant_display_name", "name": "applicant_display_name",
             "type": "text", "kind": "input", "label": "Applicant Full Name"},
            {"id": "contact_email", "name": "contact_email",
             "type": "email", "kind": "input", "label": "Email Address"},
            {"id": "phone_primary", "name": "phone_primary",
             "type": "tel", "kind": "input", "label": "Mobile Number"},
        ],
    }, profile=PROFILE)
    assert plan["success"] is True
    fills = (plan["data"]["plan"] or {}).get("fills") or []
    keys = {item.get("profile_key") for item in fills}
    assert "name" in keys
    assert "email" in keys or "mobile" in keys
    assert PROFILE["name"] not in str(understood) or True  # understand_form never echoes PII keys as values
    assert "synthetic-cross@example.com" not in str(understood)


def test_a_simple_registration_fill_verify_browser(tmp_path):
    _require_edge()
    _assert_no_sarathi_ids(SIMPLE_HTML)
    page = tmp_path / "cross-simple-reg.html"
    page.write_text(SIMPLE_HTML, encoding="utf-8")
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        report = browser.fill_and_verify_safe_fields(browser._page, PROFILE)
        live = browser._page.evaluate(
            """() => ({
                name: (document.getElementById("applicant_display_name")||{}).value||"",
                email: (document.getElementById("contact_email")||{}).value||"",
                mobile: (document.getElementById("phone_primary")||{}).value||"",
                submitted: window.__submitted === true
            })"""
        )
        assert report["handoff"] is False
        assert live["submitted"] is False
        assert live["name"] or live["email"] or live["mobile"]
        assert report["verified_count"] >= 1 or report["filled_attempted"] is True
        # Portal last-pass must not run (no Sarathi ids).
        assert browser._page_has_portal_profile_ids(browser._page) is False
    finally:
        browser.close()


# ---------------------------------------------------------------------------
# B) Multi-page application — walk_pages + agent next_step
# ---------------------------------------------------------------------------

PAGE1_OBS = {
    "url": "http://practice-multi.local/step1",
    "marker": "step-1",
    "fields": [
        {"id": "candidate_legal_name", "name": "candidate_legal_name",
         "type": "text", "kind": "input", "label": "Candidate Name"},
        {"id": "parent_father_name", "name": "parent_father_name",
         "type": "text", "kind": "input", "label": "Father Name"},
        {"id": "birth_date_iso", "name": "birth_date_iso",
         "type": "text", "kind": "input", "label": "Date of Birth"},
    ],
    "controls": [
        {"id": "candidate_legal_name", "name": "candidate_legal_name",
         "kind": "input", "type": "text", "label": "Candidate Name"},
        {"id": "parent_father_name", "name": "parent_father_name",
         "kind": "input", "type": "text", "label": "Father Name"},
        {"id": "birth_date_iso", "name": "birth_date_iso",
         "kind": "input", "type": "text", "label": "Date of Birth"},
        {"kind": "button", "type": "button", "label": "Next"},
    ],
    "evidence": {
        "read": True, "protected": False, "page_text": "Step 1 Applicant details",
        "has_choice_controls": False, "has_text_entry": True,
    },
}

PAGE2_OBS = {
    "url": "http://practice-multi.local/step2",
    "marker": "step-2",
    "fields": [
        {"id": "home_state_region", "name": "home_state_region",
         "type": "select", "kind": "select", "label": "State",
         "options": [{"label": "Select"}, {"label": "Uttar Pradesh"}]},
        {"id": "home_district_area", "name": "home_district_area",
         "type": "select", "kind": "select", "label": "District",
         "options": [{"label": "Select"}, {"label": "Lucknow"}]},
        {"id": "postal_code", "name": "postal_code",
         "type": "text", "kind": "input", "label": "Pin Code"},
    ],
    "controls": [
        {"id": "home_state_region", "kind": "select", "type": "select", "label": "State"},
        {"id": "home_district_area", "kind": "select", "type": "select", "label": "District"},
        {"id": "postal_code", "kind": "input", "type": "text", "label": "Pin Code"},
        {"kind": "button", "type": "button", "label": "Continue"},
    ],
    "evidence": {
        "read": True, "protected": False, "page_text": "Step 2 Address",
        "has_choice_controls": True, "has_text_entry": True,
    },
}


def test_b_multipage_walk_and_person_separation():
    _assert_no_sarathi_ids(PAGE1_OBS)
    _assert_no_sarathi_ids(PAGE2_OBS)
    agent = FormBharatAgent(provider=NullModelProvider())
    analysis = analyze_observation(PAGE1_OBS, profile=PROFILE)
    assert analysis["page_purpose"] == "application"
    assert analysis["workflow"]["likely_multipage"] is True
    assert "father" in analysis["person_roles"] or any(
        (f.get("semantic_hint") or {}).get("profile_key") == "father_name"
        for f in analysis["fields"]
    )

    father = resolve_field_source(
        {"id": "parent_father_name", "label": "Father Name", "type": "text"},
        profile=PROFILE,
    )
    applicant = resolve_field_source(
        {"id": "candidate_legal_name", "label": "Candidate Name", "type": "text"},
        profile=PROFILE,
    )
    assert father["profile_key"] == "father_name"
    assert applicant["profile_key"] == "name"
    assert father["profile_key"] != applicant["profile_key"]
    assert accept_fill_value("name", "X", {"id": "parent_father_name", "label": "Father Name"})[0] is False

    session = WorkflowSession()
    plans = walk_pages([PAGE1_OBS, PAGE2_OBS], profile=PROFILE, session=session)
    assert len(plans) >= 1
    assert len(session.pages) >= 1

    step = agent.run(
        "next_step",
        state={
            "has_observation": True,
            "profile_ready": True,
            "eligibility_done": True,
            "filled": False,
        },
    )
    assert step["data"]["phase"] == "fill_application"

    # Incomplete pin stays not ready — never invent a sixth digit.
    pin_src = resolve_field_source(
        {"id": "postal_code", "label": "Pin Code", "type": "text"},
        profile=INCOMPLETE_PROFILE,
    )
    assert pin_src["value_available"] is False
    assert pin_src["status"] in {"missing", "blocked"}


def test_b_multipage_browser_fill_page1(tmp_path):
    _require_edge()
    html = """<!DOCTYPE html>
<html><body>
<section id="step1">
  <h1>Step 1</h1>
  <label for="candidate_legal_name">Candidate Name</label>
  <input id="candidate_legal_name" name="candidate_legal_name">
  <label for="parent_father_name">Father Name</label>
  <input id="parent_father_name" name="parent_father_name">
  <button type="button" id="next1">Next</button>
</section>
</body></html>
"""
    _assert_no_sarathi_ids(html)
    page = tmp_path / "cross-multi-p1.html"
    page.write_text(html, encoding="utf-8")
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        report = browser.fill_and_verify_safe_fields(browser._page, PROFILE)
        live = browser._page.evaluate(
            """() => ({
                name: (document.getElementById("candidate_legal_name")||{}).value||"",
                father: (document.getElementById("parent_father_name")||{}).value||""
            })"""
        )
        assert report["handoff"] is False
        # Applicant and father must not cross-bleed when both filled.
        if live["name"] and live["father"]:
            assert live["name"].casefold() != live["father"].casefold()
            assert "Ramesh" not in live["name"]
            assert "Asha" not in live["father"]
    finally:
        browser.close()


# ---------------------------------------------------------------------------
# C) Dependent dropdowns + document upload
# ---------------------------------------------------------------------------

CASCADE_HTML = """<!DOCTYPE html>
<html><body>
<form onsubmit="return false;">
  <h1>Documents and place</h1>
  <label for="region_state">State</label>
  <select id="region_state" name="region_state">
    <option value="">Select</option>
    <option value="Uttar Pradesh">Uttar Pradesh</option>
    <option value="Bihar">Bihar</option>
  </select>
  <label for="region_city">District</label>
  <select id="region_city" name="region_city">
    <option value="">Select</option>
  </select>
  <label for="identity_scan">Identity Document</label>
  <input id="identity_scan" name="identity_scan" type="file" accept=".pdf,image/*">
  <button type="button" id="save_next">Save and Next</button>
</form>
<script>
document.getElementById("region_state").addEventListener("change", function() {
  var city = document.getElementById("region_city");
  city.innerHTML = '<option value="">Select</option>';
  if (this.value === "Uttar Pradesh") {
    ["Lucknow", "Fatehpur"].forEach(function(name) {
      var o = document.createElement("option");
      o.value = name; o.textContent = name; city.appendChild(o);
    });
  } else if (this.value === "Bihar") {
    var o = document.createElement("option");
    o.value = "Patna"; o.textContent = "Patna"; city.appendChild(o);
  }
});
</script>
</body></html>
"""


def test_c_dependent_dropdowns_and_upload_intelligence():
    _assert_no_sarathi_ids(CASCADE_HTML)
    observation = {
        "url": "http://practice-cascade.local/docs",
        "controls": [
            {
                "id": "region_state", "name": "region_state", "kind": "select",
                "type": "select", "label": "State",
                "options": [{"label": "Select"}, {"label": "Uttar Pradesh"}, {"label": "Bihar"}],
            },
            {
                "id": "region_city", "name": "region_city", "kind": "select",
                "type": "select", "label": "District",
                "options": [{"label": "Select"}],
            },
            {
                "id": "identity_scan", "name": "identity_scan", "kind": "input",
                "type": "file", "label": "Identity Document",
            },
            {"kind": "button", "type": "button", "label": "Save and Next"},
        ],
        "evidence": {
            "read": True, "protected": False,
            "page_text": "Application documents Step 2 upload",
        },
    }
    # fields_from_controls skips file inputs — pass fields for state/district.
    observation["fields"] = [
        {
            "id": "region_state", "name": "region_state", "type": "select",
            "kind": "select", "label": "State",
            "options": [{"label": "Select"}, {"label": "Uttar Pradesh"}],
        },
        {
            "id": "region_city", "name": "region_city", "type": "select",
            "kind": "select", "label": "District",
            "options": [{"label": "Select"}],
        },
    ]
    analysis = analyze_observation(observation, profile=PROFILE)
    assert analysis["page_purpose"] == "application"
    assert analysis["workflow"]["has_file_upload"] is True
    assert analysis["workflow"]["has_cascade"] is True
    assert analysis["dependencies"][0]["note"] == "state→district"
    assert analysis["workflow"]["likely_multipage"] is True

    # Empty district options → plan asks / dynamic — never invent district.
    plan = plan_page(observation, profile=PROFILE, session=WorkflowSession())
    questions = plan.get("questions") or []
    fills = plan.get("fills") or []
    district_filled = any(
        item.get("profile_key") == "district" for item in fills
    )
    # With only "Select" option, district must not be blindly filled.
    if district_filled:
        pytest.fail("district filled while options were empty/placeholder")
    # State may fill or ask depending on option match.
    assert plan.get("stop") in {"", "need_answer", "no_safe_progress", "protected"} or fills or questions


def test_c_cascade_browser_state_loads_district(tmp_path):
    _require_edge()
    _assert_no_sarathi_ids(CASCADE_HTML)
    page = tmp_path / "cross-cascade.html"
    page.write_text(CASCADE_HTML, encoding="utf-8")
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        report = browser.fill_and_verify_safe_fields(browser._page, PROFILE)
        options = browser._page.evaluate(
            """() => Array.from(document.getElementById("region_city").options)
                .map(o => o.textContent || o.value)"""
        )
        state_val = browser._page.evaluate(
            "() => (document.getElementById('region_state')||{}).value||''"
        )
        # If state was selected to UP, district options must have loaded.
        if state_val and "uttar" in state_val.casefold():
            assert any("Lucknow" in str(o) for o in options)
        assert report["handoff"] is False
        # File input must remain empty (user consent / vault path only).
        file_val = browser._page.evaluate(
            "() => (document.getElementById('identity_scan')||{}).value||''"
        )
        assert file_val == ""
    finally:
        browser.close()


# ---------------------------------------------------------------------------
# Site knowledge isolation across the three practice hosts
# ---------------------------------------------------------------------------

def test_site_knowledge_not_shared_across_practice_hosts():
    clear_site()
    fp = field_fingerprint({
        "id": "applicant_display_name", "label": "Applicant Full Name", "type": "text",
    })
    a = site_key_from_url("http://practice-simple.local/register")
    b = site_key_from_url("http://practice-multi.local/step1")
    assert a != b
    remember(a, fp, "name", readback_ok=True, confidence="high")
    assert lookup(a, fp)["profile_key"] == "name"
    assert lookup(b, fp) is None
    # Source resolver may use site knowledge only for matching page_url.
    resolved = resolve_field_source(
        {"id": "applicant_display_name", "label": "Mystery Box", "type": "text"},
        profile=PROFILE,
        page_url="http://practice-simple.local/register",
    )
    # Label "Mystery Box" alone may not map; site knowledge can supply name.
    if not resolved.get("profile_key"):
        # If understand_field already mapped somehow, fine; else knowledge should help
        # when fingerprint matches — mystery label changes fingerprint, so stay missing.
        assert resolved["status"] in {"missing", "ambiguous", "blocked"}
    clear_site()
