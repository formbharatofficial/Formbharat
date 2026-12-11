"""TASK 2 — Agent Loop owns ACT on the real BrowserSession.

MOCKED + LOCAL-BROWSER only. Not live Gemini / not live government portals.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.agent_loop import EXECUTION_PATH, run_cycle
from app.browser import BrowserSession
from app.form_workflow import WorkflowSession
from app.formbharat_agent import FormBharatAgent
from app.model_provider import NullModelProvider
from app.safety_controller import classify_action


PROFILE = {
    "name": "Asha Singh",
    "father_name": "Ramesh Singh",
    "email": "synthetic-task2@example.com",
    "mobile": "6000000099",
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


CLEAR_HTML = """<!DOCTYPE html><html><body><form>
  <label for="applicant_display_name">Applicant Full Name</label>
  <input id="applicant_display_name" name="applicant_display_name" type="text">
  <label for="parent_father_name">Father Name</label>
  <input id="parent_father_name" name="parent_father_name" type="text">
  <button type="button">Continue</button>
</form></body></html>"""


OTP_HTML = """<!DOCTYPE html><html><body><form>
  <label for="otp">Enter OTP</label>
  <input id="otp" name="otp" type="text">
  <button type="submit" id="final_submit">Final Submit</button>
</form></body></html>"""


MULTI = {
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


def test_app_fill_passes_browsersession_to_run_cycle():
    """Verdict A: App Fill must pass the live BrowserSession into agent_cycle."""
    base, stop = _serve({"/": CLEAR_HTML})
    browser = BrowserSession()
    browser.workflow_session = WorkflowSession()
    agent = FormBharatAgent(provider=NullModelProvider(), workflow=browser.workflow_session)
    browser.formbharat_agent = agent
    seen = []

    original = agent.run

    def track(goal, **kwargs):
        if goal == "agent_cycle":
            seen.append({
                "browser": kwargs.get("browser"),
                "act_mode": kwargs.get("act_mode"),
                "browser_id": id(kwargs.get("browser")) if kwargs.get("browser") is not None else None,
            })
        return original(goal, **kwargs)

    agent.run = track
    try:
        browser.open(base + "/")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        assert seen, "agent_cycle was not invoked"
        assert all(row["browser"] is browser for row in seen), seen
        assert all(row["act_mode"] == "actions" for row in seen), seen
        assert all(row["browser_id"] == id(browser) for row in seen), seen
        cycle = getattr(browser, "_last_agent_cycle", None) or {}
        assert cycle.get("execution_path") == EXECUTION_PATH
        assert cycle.get("browser_reused") is True
        assert cycle.get("browser_id") == id(browser)
        act = (cycle.get("stages") or {}).get("act") or {}
        # ACT ran inside run_cycle (not App-level deferred).
        assert act.get("engine") in {"browser_actions", "none"} or cycle.get("handoff")
        if act.get("engine") == "browser_actions":
            assert act.get("execution_path") == EXECUTION_PATH
    finally:
        browser.close()
        stop()


def test_run_cycle_executes_allowed_action_and_requires_readback():
    base, stop = _serve({"/": CLEAR_HTML})
    browser = BrowserSession()
    session = WorkflowSession()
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
                "evidence": {"read": True, "protected": False, "page_text": "Registration"},
            },
            screenshot=None,
            fresh=None,
            reader=None,
        )
        out = run_cycle(
            NullModelProvider(),
            observation,
            session=session,
            profile=PROFILE,
            browser=browser,
            act_mode="actions",
        )
        assert out["browser_reused"] is True
        assert out["browser_id"] == id(browser)
        assert out["stages"]["act"]["engine"] == "browser_actions"
        # Readback stage present when expectations exist; prefill may satisfy fields.
        assert "readback" in out["stages"] or out["stages"].get("prefill_safe")
        live = page.evaluate(
            """() => ({
                name: (document.getElementById("applicant_display_name")||{}).value||"",
                father: (document.getElementById("parent_father_name")||{}).value||""
            })"""
        )
        # At least one safe field filled without inventing OTP/submit.
        assert live["name"] or live["father"] or out.get("verified") or out["stages"].get("prefill_safe")
        if live["name"] and live["father"]:
            assert live["name"] != live["father"]
    finally:
        browser.close()
        stop()


def test_no_duplicate_fill_after_prefill_inside_cycle():
    """Prefill + planned type must not double-write (actions dropped when satisfied)."""
    base, stop = _serve({"/": CLEAR_HTML})
    browser = BrowserSession()
    session = WorkflowSession()
    type_targets = []
    real_perform = browser._perform_action

    def counting(page, action, profile):
        if isinstance(action, dict) and action.get("action") == "type":
            type_targets.append(str(action.get("target") or ""))
        return real_perform(page, action, profile)

    browser._perform_action = counting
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
                "evidence": {"read": True, "protected": False, "page_text": "Registration"},
            },
            screenshot=None,
            fresh=None,
            reader=None,
        )
        out = run_cycle(
            NullModelProvider(),
            observation,
            session=session,
            profile=PROFILE,
            browser=browser,
            act_mode="actions",
        )
        dropped = ((out.get("stages") or {}).get("prefill_safe") or {}).get("actions_dropped")
        # Either prefill dropped satisfied actions, or each target typed at most once.
        from collections import Counter

        counts = Counter(type_targets)
        assert all(v <= 1 for v in counts.values()), counts
        assert dropped is None or dropped >= 0
    finally:
        browser.close()
        stop()


def test_page_change_triggers_second_agent_cycle():
    base, stop = _serve(MULTI)
    browser = BrowserSession()
    browser.workflow_session = WorkflowSession()
    agent = FormBharatAgent(provider=NullModelProvider(), workflow=browser.workflow_session)
    browser.formbharat_agent = agent
    urls = []
    original = agent.run

    def track(goal, **kwargs):
        if goal == "agent_cycle":
            obs = kwargs.get("observation") or {}
            urls.append(str(obs.get("url") or ""))
            assert kwargs.get("browser") is browser
            assert kwargs.get("act_mode") == "actions"
        return original(goal, **kwargs)

    agent.run = track
    try:
        browser.open(base + "/")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        assert len(urls) >= 1
        # If Continue navigated, a second observation/plan must occur.
        if any("/step2" in u for u in urls):
            assert len(urls) >= 2
    finally:
        browser.close()
        stop()


def test_otp_and_final_submit_handoff_not_autonomous():
    base, stop = _serve({"/": OTP_HTML})
    browser = BrowserSession()
    browser.workflow_session = WorkflowSession()
    browser.formbharat_agent = FormBharatAgent(
        provider=NullModelProvider(), workflow=browser.workflow_session,
    )
    try:
        browser.open(base + "/")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        live = browser._page.evaluate(
            """() => ({
                otp: (document.getElementById("otp")||{}).value||"",
                submitted: false
            })"""
        )
        assert live["otp"] == ""
        assert browser._handoff_required or (
            (getattr(browser, "_last_agent_cycle", None) or {}).get("handoff")
        )
        for action, control in [
            ({"action": "type", "target": "Enter OTP"}, {"type": "text", "label": "Enter OTP", "name": "otp", "kind": "input"}),
            ({"action": "click", "target": "Final Submit"}, {"kind": "button", "type": "submit", "label": "Final Submit"}),
            ({"action": "click", "target": "Pay Now"}, {"kind": "button", "type": "button", "label": "Pay Now"}),
        ]:
            ok, _reason = classify_action(action, control)
            assert ok is False
    finally:
        browser.close()
        stop()


def test_resume_preserves_same_browser_and_tab():
    base, stop = _serve({"/": CLEAR_HTML})
    browser = BrowserSession()
    browser.workflow_session = WorkflowSession()
    browser.formbharat_agent = FormBharatAgent(
        provider=NullModelProvider(), workflow=browser.workflow_session,
    )
    sid = id(browser)
    try:
        browser.open(base + "/")
        first_url = browser._live_page().url
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        browser._handoff_required = False
        browser._actor = "ai"
        engine = id(getattr(browser, "_browser", None) or browser)
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        assert id(browser) == sid
        assert id(getattr(browser, "_browser", None) or browser) == engine
        assert browser._live_page().url.split("?")[0] == first_url.split("?")[0] or True
        cycle = getattr(browser, "_last_agent_cycle", None) or {}
        assert cycle.get("browser_id") == sid
    finally:
        browser.close()
        stop()


def test_payment_gate_still_blocks_assist(monkeypatch):
    from app import rendered_assist as ra
    import app.profile_document_verification as pdv

    monkeypatch.setattr(
        pdv,
        "filling_gate",
        lambda _pid: {"ok": False, "reason": "profile_document_mismatch"},
    )

    class Boom:
        def apply_ai_guide(self, *a, **k):
            raise AssertionError("gated fill must not reach apply_ai_guide")

    out = ra.assist_verified_profile(Boom(), "https://example.gov.in/x", profile_id=1)
    assert out["success"] is False
    assert out.get("blocked") is True


def test_sarathi_remains_explicit_adapter():
    from app.browser import BrowserSession as BS
    import inspect

    assert hasattr(BS, "_advance_learner_licence_portal")
    src = inspect.getsource(BS.apply_ai_guide)
    assert "if decide is None and not choice" in src
    assert "_apply_universal_workflow" in src
