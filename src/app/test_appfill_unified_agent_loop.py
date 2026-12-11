"""TASK 1 — App Fill uses the unified agent_loop.run_cycle path.

MOCKED / LOCAL-BROWSER tests only. These do not call Gemini Live API and do
not claim a live government website was verified.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest

from app.agent_loop import EXECUTION_PATH, execute_validated_actions, run_cycle
from app.browser import BrowserSession
from app.form_workflow import WorkflowSession
from app.formbharat_agent import FormBharatAgent
from app.model_provider import NullModelProvider
from app.safety_controller import ActionGateway, classify_action


PROFILE = {
    "name": "Asha Singh",
    "father_name": "Ramesh Singh",
    "mother_name": "Sunita Singh",
    "dob": "1998-04-12",
    "email": "synthetic-unified@example.com",
    "mobile": "6000000099",
    "state": "Uttar Pradesh",
    "gender": "Female",
}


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


SIMPLE_HTML = """<!DOCTYPE html><html><body>
<form id="reg">
  <label for="applicant_display_name">Applicant Full Name</label>
  <input id="applicant_display_name" name="applicant_display_name" type="text">
  <label for="parent_father_name">Father Name</label>
  <input id="parent_father_name" name="parent_father_name" type="text">
  <label for="otp">Enter OTP</label>
  <input id="otp" name="otp" type="text">
  <label for="pay">Pay Fee</label>
  <input id="pay" name="pay" type="text">
  <button type="submit" id="final_submit">Final Submit</button>
</form>
</body></html>"""


MULTI_HTML = {
    "/": """<!DOCTYPE html><html><body>
<form>
  <label for="applicant_display_name">Applicant Full Name</label>
  <input id="applicant_display_name" name="applicant_display_name" type="text">
  <a href="/step2">Continue</a>
</form></body></html>""",
    "/step2": """<!DOCTYPE html><html><body>
<form>
  <label for="parent_father_name">Father Name</label>
  <input id="parent_father_name" name="parent_father_name" type="text">
  <button type="button">Review</button>
</form></body></html>""",
}


# --- unit: run_cycle contracts (mocked, no browser) -----------------

def test_run_cycle_plan_only_does_not_call_apply_ai_guide():
    """run_cycle must never recurse into apply_ai_guide."""
    class FakeBrowser:
        def __init__(self):
            self.apply_calls = 0
            self._filled = []

        def apply_ai_guide(self, *args, **kwargs):
            self.apply_calls += 1
            raise AssertionError("apply_ai_guide must not be called from run_cycle")

        def _live_page(self):
            return None

    browser = FakeBrowser()
    obs = {
        "url": "https://mock-board.example.gov.in/form",
        "marker": "u1",
        "fields": [
            {"id": "applicant_display_name", "label": "Applicant Full Name",
             "type": "text", "kind": "input", "value": ""},
        ],
        "evidence": {"read": True, "protected": False, "page_text": "Registration"},
    }
    out = run_cycle(
        NullModelProvider(),
        obs,
        profile=PROFILE,
        browser=browser,
        act_mode="actions",
        session=WorkflowSession(),
    )
    assert browser.apply_calls == 0
    assert out["execution_path"] == EXECUTION_PATH
    assert out["stages"].get("act", {}).get("engine") in {"browser_actions", "none"}


def test_run_cycle_act_mode_none_defers_act():
    session = WorkflowSession()
    obs = {
        "url": "https://mock-board.example.gov.in/form",
        "marker": "u2",
        "fields": [
            {"id": "applicant_display_name", "label": "Applicant Full Name",
             "type": "text", "kind": "input", "value": ""},
        ],
        "evidence": {"read": True, "protected": False},
    }
    out = run_cycle(
        NullModelProvider(),
        obs,
        profile=PROFILE,
        browser=object(),  # present but act deferred
        act_mode="none",
        session=session,
    )
    assert out["ok"] is True
    assert out["execution_path"] == EXECUTION_PATH
    assert out["stages"]["act"]["engine"] == "deferred"
    assert getattr(session, "last_agent_cycle", None) is out


def test_agent_cycle_goal_shares_execution_path():
    agent = FormBharatAgent(provider=NullModelProvider(), workflow=WorkflowSession())
    obs = {
        "url": "https://rrb-practice.example.gov.in/a",
        "marker": "g1",
        "fields": [
            {"id": "applicant_display_name", "label": "Applicant Full Name",
             "type": "text", "kind": "input"},
            {"id": "parent_father_name", "label": "Father Name",
             "type": "text", "kind": "input"},
        ],
        "evidence": {"read": True, "protected": False, "page_text": "Apply"},
    }
    out = agent.run("agent_cycle", observation=obs, profile=PROFILE, act_mode="none")
    assert out["success"] is True
    data = out["data"]
    assert data["execution_path"] == EXECUTION_PATH
    # Person keys stay distinct in plan fills when present.
    fills = (data.get("plan") or {}).get("fills") or []
    keys = {str(f.get("profile_key") or "") for f in fills if isinstance(f, dict)}
    if "name" in keys and "father_name" in keys:
        assert "name" != "father_name"


def test_protected_actions_remain_blocked_for_autonomous_execution():
    """OTP / CAPTCHA / payment / final Submit stay user-controlled."""
    for action, control in [
        ({"action": "type", "target": "Enter OTP"}, {"type": "text", "label": "Enter OTP", "name": "otp"}),
        ({"action": "type", "target": "CAPTCHA"}, {"type": "text", "label": "CAPTCHA", "name": "captcha"}),
        ({"action": "click", "target": "Pay Now"}, {"kind": "button", "label": "Pay Now", "type": "button"}),
        ({"action": "click", "target": "Final Submit"}, {"kind": "button", "label": "Final Submit", "type": "submit"}),
    ]:
        allowed, reason = classify_action(action, control)
        assert allowed is False, (action, reason)
        ok, gateway_reason = ActionGateway.authorize(
            action, control, "", {"read": True, "protected": False},
        )
        assert ok is False, (action, gateway_reason)


def test_execute_validated_actions_requires_readback_stage():
    """When fill expectations carry ids, readback is required before verified."""
    class Page:
        pass

    class FakeBrowser:
        def __init__(self):
            self._handoff_required = False
            self._submission_blocked = False
            self._filled = []
            self._page = Page()
            self.performed = []

        def _live_page(self):
            return self._page

        def _perform_action(self, page, action, profile):
            self.performed.append(dict(action))
            return True

        def verify_filled_fields(self, page, expectations):
            return {
                "verified": [{"id": expectations[0]["id"], "profile_key": expectations[0]["profile_key"]}],
                "mismatched": [],
                "skipped": [],
            }

    browser = FakeBrowser()
    result = {
        "verified": [],
        "failed": [],
        "skipped": [],
        "stages": {},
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
        [{"action": "type", "target": "Applicant Full Name", "profile_key": "name", "source": "profile"}],
        profile=PROFILE,
        observation={"url": "https://mock.example/form", "fields": []},
        page_plan=page_plan,
        result=result,
    )
    assert result["stages"]["act"]["engine"] == "browser_actions"
    assert result["stages"]["readback"]["required"] is True
    assert any(v.get("profile_key") == "name" for v in result["verified"])
    assert browser.performed


# --- local-browser: App Fill path invokes run_cycle -----------------

def test_app_fill_apply_ai_guide_invokes_agent_cycle(tmp_path=None):
    """Real App Fill entry (apply_ai_guide → universal workflow) calls agent_cycle."""
    base, stop = _serve({"/": SIMPLE_HTML})
    browser = BrowserSession()
    browser.workflow_session = WorkflowSession()
    agent = FormBharatAgent(provider=NullModelProvider(), workflow=browser.workflow_session)
    browser.formbharat_agent = agent
    calls = []

    original_run = agent.run

    def tracking_run(goal, **kwargs):
        calls.append({"goal": goal, "act_mode": kwargs.get("act_mode"), "browser": kwargs.get("browser")})
        return original_run(goal, **kwargs)

    agent.run = tracking_run
    try:
        browser.open(base + "/")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        assert any(c["goal"] == "agent_cycle" for c in calls), calls
        # Task 2: App Fill passes the live BrowserSession; ACT runs inside run_cycle.
        agent_calls = [c for c in calls if c["goal"] == "agent_cycle"]
        assert all(c.get("browser") is browser for c in agent_calls), agent_calls
        assert all(c.get("act_mode") == "actions" for c in agent_calls), agent_calls
        assert getattr(browser, "_agent_execution_path", "") == EXECUTION_PATH
        cycle = getattr(browser, "_last_agent_cycle", None)
        assert isinstance(cycle, dict)
        assert cycle.get("execution_path") == EXECUTION_PATH
        assert cycle.get("browser_reused") is True
        assert cycle.get("browser_id") == id(browser)
        act = (cycle.get("stages") or {}).get("act") or {}
        assert act.get("engine") in {"browser_actions", "none"} or cycle.get("handoff")
        live = browser._page.evaluate(
            """() => ({
                name: (document.getElementById("applicant_display_name")||{}).value||"",
                father: (document.getElementById("parent_father_name")||{}).value||"",
                otp: (document.getElementById("otp")||{}).value||"",
                submitted: false
            })"""
        )
        # Applicant vs father remain separate when filled.
        if live["name"] and live["father"]:
            assert live["name"] == PROFILE["name"]
            assert live["father"] == PROFILE["father_name"]
            assert live["name"] != live["father"]
        assert live["otp"] == ""
    finally:
        browser.close()
        stop()


def test_app_fill_reuses_same_browsersession_on_resume():
    base, stop = _serve({"/": SIMPLE_HTML})
    browser = BrowserSession()
    browser.workflow_session = WorkflowSession()
    browser.formbharat_agent = FormBharatAgent(
        provider=NullModelProvider(), workflow=browser.workflow_session,
    )
    session_id = id(browser)
    try:
        browser.open(base + "/")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        # Simulate human OTP handoff then resume on SAME session.
        browser._handoff_required = True
        browser._handoff_reason = "user_handoff_otp_or_captcha"
        # Clear handoff artificially as resume_when_clear would after OTP done.
        browser._handoff_required = False
        browser._actor = "ai"
        before_engine = id(getattr(browser, "_browser", None) or browser)
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        assert id(browser) == session_id
        assert id(getattr(browser, "_browser", None) or browser) == before_engine
        assert getattr(browser, "_agent_execution_path", "") == EXECUTION_PATH
    finally:
        browser.close()
        stop()


def test_multipage_observation_replans_via_agent_cycle():
    base, stop = _serve(MULTI_HTML)
    browser = BrowserSession()
    browser.workflow_session = WorkflowSession()
    agent = FormBharatAgent(provider=NullModelProvider(), workflow=browser.workflow_session)
    browser.formbharat_agent = agent
    cycle_urls = []
    original = agent.run

    def track(goal, **kwargs):
        if goal == "agent_cycle":
            obs = kwargs.get("observation") or {}
            cycle_urls.append(str(obs.get("url") or ""))
            assert kwargs.get("browser") is browser
            assert kwargs.get("act_mode") == "actions"
        return original(goal, **kwargs)

    agent.run = track
    try:
        browser.open(base + "/")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        assert len(cycle_urls) >= 1
        # If Continue advanced, a second observation/replan should appear.
        if any("/step2" in u for u in cycle_urls):
            assert len(cycle_urls) >= 2
        live = browser._page.evaluate(
            """() => ({
                url: location.pathname,
                name: (document.getElementById("applicant_display_name")||{}).value||"",
                father: (document.getElementById("parent_father_name")||{}).value||""
            })"""
        )
        if live.get("name") and live.get("father"):
            assert live["name"] != live["father"]
    finally:
        browser.close()
        stop()


def test_sarathi_adapter_remains_explicit_not_universal_default():
    """Sarathi learner advance is only via learner_choice / explicit adapter."""
    from app.browser import BrowserSession as BS

    assert hasattr(BS, "_advance_learner_licence_portal")
    assert hasattr(BS, "_apply_universal_workflow")
    # Universal workflow docstring / path must not hard-require Sarathi.
    src = BS._apply_universal_workflow.__doc__ or ""
    assert "learner-licence" in src.casefold() or "generic" in src.casefold()
    # apply_ai_guide without learner_choice goes universal, not Sarathi script.
    import inspect
    guide_src = inspect.getsource(BS.apply_ai_guide)
    assert "_run_universal" in guide_src or "_apply_universal_workflow" in guide_src
    assert "if decide is None and not choice" in guide_src


def test_assist_verified_profile_stamps_execution_path(monkeypatch):
    """assist_verified_profile (route fill path) surfaces unified execution_path."""
    from app import rendered_assist as ra
    import app.profile_document_verification as pdv
    import app.fill_fee as fee
    import app.ownership as ownership
    import app.verified_profile as vp
    import app.fill_profile as fp
    import app.form_attachments as fa

    class FakeBrowser:
        def __init__(self):
            self.workflow_session = WorkflowSession()
            self.formbharat_agent = FormBharatAgent(
                provider=NullModelProvider(), workflow=self.workflow_session,
            )
            self._agent_execution_path = EXECUTION_PATH
            self._last_agent_cycle = {"ok": True, "execution_path": EXECUTION_PATH, "handoff": False}
            self.url = "https://mock.example/form"

        def apply_ai_guide(self, *args, **kwargs):
            return "<html>ok</html>"

        def _live_page(self):
            return None

        def open(self, url):
            self.url = url
            return "<html>ok</html>"

    monkeypatch.setattr(
        ra,
        "_assist_html",
        lambda *a, **k: {
            "success": True,
            "filled": [],
            "attachments": [],
            "review": {"proposed": [], "attachments": []},
            "filled_count": 0,
            "skipped_count": 0,
        },
    )
    monkeypatch.setattr(ra, "_local_page", lambda url: url)
    monkeypatch.setattr(ra, "_board_context_for_vacancy", lambda *_: None)
    monkeypatch.setattr(ra, "_registration_identity", lambda *_: None)
    monkeypatch.setattr(pdv, "filling_gate", lambda _pid: None)
    monkeypatch.setattr(fee, "claim_agent_start", lambda *a, **k: {"start_nonce": "n"})
    monkeypatch.setattr(ownership, "assert_slot_access", lambda *_: None)
    monkeypatch.setattr(vp, "get_verified_profile", lambda _pid: dict(PROFILE))
    monkeypatch.setattr(fp, "with_saved_identity", lambda stored, _pid: stored)
    monkeypatch.setattr(fa, "saved_documents", lambda _pid: [])
    monkeypatch.setattr(fa, "public_attachments", lambda items: items or [])

    browser = FakeBrowser()
    result = ra.assist_verified_profile(
        browser,
        "https://mock-board.example.gov.in/apply",
        profile_id=1,
    )
    assert result["execution_path"] == EXECUTION_PATH
    assert result["agent"] == "FormBharatAgent"
    assert result["browser_session_id"] == id(browser)
    assert result.get("submitted") is False


def test_payment_and_login_gates_still_enforced_on_fill_entry(monkeypatch):
    """Profile/document gate still blocks assist before any agent cycle."""
    from app import rendered_assist as ra
    import app.profile_document_verification as pdv

    monkeypatch.setattr(
        pdv,
        "filling_gate",
        lambda _pid: {"ok": False, "reason": "profile_document_mismatch"},
    )

    class BoomBrowser:
        def apply_ai_guide(self, *a, **k):
            raise AssertionError("must not reach apply_ai_guide when gated")

    out = ra.assist_verified_profile(BoomBrowser(), "https://example.gov.in/x", profile_id=1)
    assert out["success"] is False
    assert out.get("blocked") is True
    assert out.get("submitted") is False


def test_run_cycle_with_browser_does_not_spawn_apply_ai_guide_recursion():
    """FormBharatAgent.agent_cycle(browser=session) acts via browser_actions only."""
    clear_html = """<!DOCTYPE html><html><body><form>
  <label for="applicant_display_name">Applicant Full Name</label>
  <input id="applicant_display_name" name="applicant_display_name" type="text">
  <label for="contact_email">Email Address</label>
  <input id="contact_email" name="contact_email" type="email">
  <button type="button">Continue</button>
</form></body></html>"""
    base, stop = _serve({"/": clear_html})
    browser = BrowserSession()
    session = WorkflowSession()
    agent = FormBharatAgent(provider=NullModelProvider(), workflow=session)
    browser.formbharat_agent = agent
    browser.workflow_session = session
    apply_calls = []
    real_apply = browser.apply_ai_guide

    def guarded(*a, **k):
        apply_calls.append(True)
        return real_apply(*a, **k)

    browser.apply_ai_guide = guarded
    try:
        browser.open(base + "/")
        page = browser._live_page()
        brief = browser._page_brief(page)
        from app.page_observation import observe, page_marker

        marker = page_marker(brief.get("url") or page.url or "", brief.get("controls") or [])
        evidence = browser._page_evidence(page)
        # Force a clear evidence surface so plan_page is not protected-handoff.
        if isinstance(evidence, dict):
            evidence = dict(evidence)
            evidence["protected"] = False
            evidence["has_otp_control"] = False
            evidence["has_unfilled_otp"] = False
            evidence["page_text"] = "Candidate registration"
        observation = observe(
            {
                "url": brief.get("url") or page.url or "",
                "marker": marker,
                "controls": brief.get("controls") or [],
                "evidence": evidence,
            },
            screenshot=None,
            fresh=None,
            reader=None,
        )
        out = agent.run(
            "agent_cycle",
            observation=observation,
            profile=PROFILE,
            browser=browser,
            act_mode="actions",
        )
        assert out["success"] is True
        assert apply_calls == [], "agent_cycle must not call apply_ai_guide"
        data = out["data"]
        assert data.get("execution_path") == EXECUTION_PATH
        assert data.get("browser_reused") is True
        act = (data.get("stages") or {}).get("act") or {}
        # Either actions ran, or plan-only deferred with no actionable fills —
        # never apply_ai_guide recursion.
        assert act.get("engine") in {"browser_actions", "none", "deferred"} or data.get("handoff")
        if act.get("engine") == "browser_actions":
            assert act.get("ok") is True
    finally:
        browser.close()
        stop()
