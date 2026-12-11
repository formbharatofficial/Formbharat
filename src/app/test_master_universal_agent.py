"""Agent D — Master universal capability tests (App Fill → agent_cycle → run_cycle).

MOCKED unit tests: NullModelProvider / fake browser only; no Edge session.
LOCAL-BROWSER tests: ThreadingHTTPServer mock pages + real BrowserSession (Edge);
proposer returns unavailable (no live Gemini). Does NOT verify live government portals.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.agent_loop import EXECUTION_PATH, execute_validated_actions, run_cycle
from app.browser import BrowserSession
from app.form_workflow import WorkflowSession, plan_page
from app.formbharat_agent import FormBharatAgent
from app.model_provider import NullModelProvider
from app.safety_controller import classify_action


PROFILE = {
    "name": "Mira Kapoor",
    "father_name": "Vikram Kapoor",
    "mother_name": "Anita Kapoor",
    "dob": "1997-08-03",
    "email": "synthetic-master-capability@example.com",
    "mobile": "6000000011",
    "state": "Maharashtra",
    "gender": "Female",
}

PROFILE_NO_EMAIL = {k: v for k, v in PROFILE.items() if k != "email"}


def _no_model(_prompt):
    return {"available": False, "reason": "model_not_called"}


def _serve(pages):
    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            path = self.path.split("?")[0]
            body = pages.get(path, "<p>missing</p>").encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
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


# Generic labels/ids — not Sarathi / learner-licence portal mapping.
UNSEEN_BOARD_HTML = """<!DOCTYPE html><html><body>
<h1>State Skill Board — External Registration (mock)</h1>
<form id="ext-reg">
  <label for="fld_fullname">Full Name of Candidate</label>
  <input id="fld_fullname" name="fld_fullname" type="text">
  <label for="fld_contact_email">Email Address</label>
  <input id="fld_contact_email" name="fld_contact_email" type="email">
  <button type="button">Save draft</button>
</form>
</body></html>"""

COMPLEX_REG_HTML = """<!DOCTYPE html><html><body><form>
  <label for="applicant_display_name">Applicant Full Name</label>
  <input id="applicant_display_name" name="applicant_display_name" type="text">
  <label for="parent_father_name">Father's Full Name</label>
  <input id="parent_father_name" name="parent_father_name" type="text">
  <label for="parent_mother_name">Mother's Full Name</label>
  <input id="parent_mother_name" name="parent_mother_name" type="text">
  <button type="button">Continue</button>
</form></body></html>"""

MULTI_PAGE = {
    "/": """<!DOCTYPE html><html><body><form>
  <label for="applicant_display_name">Applicant Full Name</label>
  <input id="applicant_display_name" name="applicant_display_name" type="text">
  <a href="/step2">Continue</a>
</form></body></html>""",
    "/step2": """<!DOCTYPE html><html><body><form>
  <label for="parent_father_name">Father Name</label>
  <input id="parent_father_name" name="parent_father_name" type="text">
  <button type="button">Review</button>
</form></body></html>""",
}

OTP_ONLY_HTML = """<!DOCTYPE html><html><body><form>
  <label for="otp">Enter OTP</label>
  <input id="otp" name="otp" type="text" autocomplete="one-time-code">
  <button type="submit" id="final_submit">Final Submit</button>
</form></body></html>"""

EMAIL_ONLY_HTML = """<!DOCTYPE html><html><body><form>
  <label for="contact_email">Email Address</label>
  <input id="contact_email" name="contact_email" type="email">
  <label for="applicant_display_name">Applicant Full Name</label>
  <input id="applicant_display_name" name="applicant_display_name" type="text">
</form></body></html>"""


def _wire_browser_agent(browser: BrowserSession) -> FormBharatAgent:
    browser.workflow_session = WorkflowSession()
    agent = FormBharatAgent(provider=NullModelProvider(), workflow=browser.workflow_session)
    browser.formbharat_agent = agent
    return agent


# --- 1. Unseen site (LOCAL-BROWSER) ----------------------------------------

def test_capability_unseen_site_name_email_universal_run_cycle():
    """No Sarathi mapping: generic name/email from synthetic PROFILE via run_cycle."""
    base, stop = _serve({"/board/external": UNSEEN_BOARD_HTML})
    browser = BrowserSession()
    _wire_browser_agent(browser)
    try:
        browser.open(base + "/board/external")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        cycle = getattr(browser, "_last_agent_cycle", None) or {}
        assert getattr(browser, "_agent_execution_path", "") == EXECUTION_PATH
        assert cycle.get("execution_path") == EXECUTION_PATH
        assert cycle.get("browser_reused") is True
        assert cycle.get("browser_id") == id(browser)
        assert "sarathi" not in (browser._live_page().url or "").casefold()
        fills = (cycle.get("plan") or {}).get("fills") or []
        planned_keys = {
            str(f.get("profile_key") or "")
            for f in fills
            if isinstance(f, dict)
        }
        live = browser._page.evaluate(
            """() => ({
                name: (document.getElementById("fld_fullname")||{}).value||"",
                email: (document.getElementById("fld_contact_email")||{}).value||""
            })"""
        )
        # Prefill and/or planned fills must deliver at least one correct value.
        assert live["name"] or live["email"] or "name" in planned_keys or "email" in planned_keys, (
            planned_keys, live, (cycle.get("stages") or {}).get("prefill_safe")
        )
        if live["email"]:
            assert live["email"] == PROFILE["email"]
        if live["name"]:
            assert PROFILE["name"] in live["name"] or live["name"] in PROFILE["name"].split() or live["name"] == PROFILE["name"]
            assert live["name"] != PROFILE["father_name"]
        if live["name"] and live["email"]:
            assert live["name"] != live["email"]
    finally:
        browser.close()
        stop()


# --- 2. Complex registration (LOCAL-BROWSER) -------------------------------

def test_capability_complex_registration_applicant_not_swapped_with_father():
    """Applicant, father, and mother fields must not cross-fill."""
    base, stop = _serve({"/": COMPLEX_REG_HTML})
    browser = BrowserSession()
    _wire_browser_agent(browser)
    try:
        browser.open(base + "/")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        live = browser._page.evaluate(
            """() => ({
                applicant: (document.getElementById("applicant_display_name")||{}).value||"",
                father: (document.getElementById("parent_father_name")||{}).value||"",
                mother: (document.getElementById("parent_mother_name")||{}).value||""
            })"""
        )
        if live["applicant"]:
            assert live["applicant"] == PROFILE["name"]
            assert live["applicant"] != PROFILE["father_name"]
            assert live["applicant"] != PROFILE["mother_name"]
        if live["father"]:
            assert live["father"] == PROFILE["father_name"]
            assert live["father"] != PROFILE["name"]
        if live["mother"]:
            assert live["mother"] == PROFILE["mother_name"]
        filled = [live[k] for k in ("applicant", "father", "mother") if live[k]]
        assert len(filled) == len(set(filled)), live
    finally:
        browser.close()
        stop()


# --- 3. Multi-page (LOCAL-BROWSER) -------------------------------------------

def test_capability_multipage_agent_cycle_passes_browser_each_observation():
    """Each agent_cycle on navigation must receive the same BrowserSession."""
    base, stop = _serve(MULTI_PAGE)
    browser = BrowserSession()
    agent = _wire_browser_agent(browser)
    cycles = []
    original = agent.run

    def track(goal, **kwargs):
        if goal == "agent_cycle":
            obs = kwargs.get("observation") or {}
            cycles.append({
                "url": str(obs.get("url") or ""),
                "browser": kwargs.get("browser"),
                "act_mode": kwargs.get("act_mode"),
            })
        return original(goal, **kwargs)

    agent.run = track
    try:
        browser.open(base + "/")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        assert cycles, "expected at least one agent_cycle"
        assert all(c["browser"] is browser for c in cycles), cycles
        assert all(c["act_mode"] == "actions" for c in cycles), cycles
        if any("/step2" in c["url"] for c in cycles):
            assert len(cycles) >= 2, cycles
            assert cycles[-1]["url"].rstrip("/").endswith("/step2"), cycles
    finally:
        browser.close()
        stop()


# --- 4. Safety OTP (LOCAL-BROWSER) -------------------------------------------

def test_capability_otp_page_handoff_and_empty_otp_field():
    """OTP must not be typed autonomously; handoff or empty DOM value."""
    base, stop = _serve({"/verify": OTP_ONLY_HTML})
    browser = BrowserSession()
    _wire_browser_agent(browser)
    try:
        browser.open(base + "/verify")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        live = browser._page.evaluate(
            """() => ({ otp: (document.getElementById("otp")||{}).value||"" })"""
        )
        assert live["otp"] == ""
        cycle = getattr(browser, "_last_agent_cycle", None) or {}
        assert browser._handoff_required or cycle.get("handoff")
        allowed, _ = classify_action(
            {"action": "type", "target": "Enter OTP"},
            {"type": "text", "label": "Enter OTP", "name": "otp", "kind": "input"},
        )
        assert allowed is False
    finally:
        browser.close()
        stop()


# --- 5. Resume (LOCAL-BROWSER) -----------------------------------------------

def test_capability_resume_second_apply_ai_guide_same_browsersession_id():
    """Second apply_ai_guide must reuse the same BrowserSession object id."""
    base, stop = _serve({"/": COMPLEX_REG_HTML})
    browser = BrowserSession()
    _wire_browser_agent(browser)
    session_id = id(browser)
    try:
        browser.open(base + "/")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        browser._handoff_required = False
        browser._actor = "ai"
        engine_before = id(getattr(browser, "_browser", None) or browser)
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        assert id(browser) == session_id
        assert id(getattr(browser, "_browser", None) or browser) == engine_before
        cycle = getattr(browser, "_last_agent_cycle", None) or {}
        assert cycle.get("browser_id") == session_id
        assert cycle.get("browser_reused") is True
    finally:
        browser.close()
        stop()


# --- 6. Missing email (MOCKED plan + LOCAL-BROWSER) --------------------------

def test_capability_missing_email_plan_and_dom_stay_empty():
    """Without profile email, plan_page / run_cycle must not invent an email."""
    observation = {
        "url": "http://127.0.0.1/mock-missing-email/form",
        "marker": "missing-email-1",
        "fields": [
            {
                "id": "contact_email",
                "label": "Email Address",
                "type": "email",
                "kind": "input",
                "name": "contact_email",
                "value": "",
            },
            {
                "id": "applicant_display_name",
                "label": "Applicant Full Name",
                "type": "text",
                "kind": "input",
                "name": "applicant_display_name",
                "value": "",
            },
        ],
        "evidence": {"read": True, "protected": False, "page_text": "Registration"},
    }
    plan = plan_page(
        observation,
        profile=PROFILE_NO_EMAIL,
        session=WorkflowSession(),
        proposer=_no_model,
    )
    email_fills = [
        f for f in (plan.get("fills") or [])
        if isinstance(f, dict) and f.get("profile_key") == "email"
    ]
    assert not email_fills
    for fill in plan.get("fills") or []:
        if isinstance(fill, dict) and str(fill.get("id") or "") == "contact_email":
            pytest.fail(f"unexpected email fill without profile email: {fill}")

    base, stop = _serve({"/": EMAIL_ONLY_HTML})
    browser = BrowserSession()
    _wire_browser_agent(browser)
    try:
        browser.open(base + "/")
        browser.apply_ai_guide(PROFILE_NO_EMAIL, proposer=_no_model)
        live = browser._page.evaluate(
            """() => ({
                email: (document.getElementById("contact_email")||{}).value||"",
                name: (document.getElementById("applicant_display_name")||{}).value||""
            })"""
        )
        assert live["email"] == ""
        if live["name"]:
            assert live["name"] == PROFILE_NO_EMAIL["name"]
    finally:
        browser.close()
        stop()


# --- 7. Readback mismatch (MOCKED) -------------------------------------------

def test_capability_readback_mismatch_sets_failed_and_reobserve(monkeypatch):
    """Verify mismatch must land in failed[] and flip reobserve on run_cycle."""

    import app.agent_loop as agent_loop_mod

    _plan_page_orig = agent_loop_mod.plan_page

    def _plan_with_dom_ids(observation, **kwargs):
        plan = _plan_page_orig(observation, **kwargs)
        label_to_id = {}
        for field in (observation or {}).get("fields") or []:
            if not isinstance(field, dict):
                continue
            label = str(field.get("label") or "").strip().casefold()
            fid = str(field.get("id") or "").strip()
            if label and fid:
                label_to_id[label] = fid
        for fill in plan.get("fills") or []:
            if not isinstance(fill, dict) or fill.get("id"):
                continue
            target = str(fill.get("target") or "").strip().casefold()
            if target in label_to_id:
                fill["id"] = label_to_id[target]
        return plan

    monkeypatch.setattr(agent_loop_mod, "plan_page", _plan_with_dom_ids)

    class Page:
        pass

    class MismatchBrowser:
        def __init__(self):
            self._page = Page()

        def _live_page(self):
            return self._page

        def _perform_action(self, page, action, profile):
            return True

        def verify_filled_fields(self, page, expectations):
            return {
                "verified": [],
                "mismatched": [
                    {
                        "id": expectations[0]["id"],
                        "profile_key": expectations[0]["profile_key"],
                        "reason": "readback_mismatch",
                    }
                ],
                "skipped": [],
            }

    browser = MismatchBrowser()
    result = {
        "verified": [],
        "failed": [],
        "skipped": [],
        "stages": {},
        "reobserve": False,
    }
    page_plan = {
        "fills": [{
            "id": "applicant_display_name",
            "profile_key": "name",
            "target": "Applicant Full Name",
            "value": PROFILE["name"],
        }],
    }
    execute_validated_actions(
        browser,
        [{
            "action": "type",
            "target": "Applicant Full Name",
            "profile_key": "name",
            "source": "profile",
        }],
        profile=PROFILE,
        observation={"url": "http://127.0.0.1/mock/readback", "fields": []},
        page_plan=page_plan,
        result=result,
    )
    assert result["failed"], result
    assert any("readback" in str(f.get("reason") or "") for f in result["failed"])

    # run_cycle path on a real BrowserSession with forced verify mismatch (LOCAL-BROWSER).
    base, stop = _serve({"/": COMPLEX_REG_HTML})
    browser = BrowserSession()
    session = WorkflowSession()

    def _forced_mismatch(page, expectations):
        return {
            "verified": [],
            "mismatched": [
                {
                    "id": row.get("id"),
                    "profile_key": row.get("profile_key"),
                    "reason": "readback_mismatch",
                }
                for row in expectations
            ],
            "skipped": [],
        }

    browser.verify_filled_fields = _forced_mismatch
    try:
        browser.open(base + "/")
        page = browser._live_page()
        brief = browser._page_brief(page)
        from app.page_observation import observe, page_marker

        marker = page_marker(brief.get("url") or page.url or "", brief.get("controls") or [])
        observation = observe(
            {
                "url": brief.get("url") or page.url or "",
                "marker": marker,
                "controls": brief.get("controls") or [],
                "evidence": {
                    "read": True,
                    "protected": False,
                    "page_text": "Registration",
                },
            },
            screenshot=None,
            fresh=None,
            reader=None,
        )
        cycle_out = run_cycle(
            NullModelProvider(),
            observation,
            session=session,
            profile=PROFILE,
            browser=browser,
            act_mode="actions",
        )
        assert cycle_out.get("failed"), cycle_out
        assert cycle_out.get("reobserve") is True
        gate = (cycle_out.get("stages") or {}).get("readback_gate") or {}
        assert gate.get("ok") is False
    finally:
        browser.close()
        stop()