"""Navigation choices are generic, cached after the page moves, and never protected."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

from app.generic_filler import public_task
from app.safety_controller import network_decision
from app.site_knowledge import clear_site, lookup_navigation


_PROFILE = {
    "name": "Asha Devi",
    "dob": "1990-01-15",
    "address": "12, Civil Lines",
    "email": "asha@example.test",
    "mobile": "9990001112",
}

_TASK = "Apply for a driving permit"


class _Chooser:
    def __init__(self):
        self.calls = 0
        self.prompts = []

    def available(self):
        return True

    def complete(self, prompt, model=None, timeout=20):
        self.calls += 1
        self.prompts.append(prompt)
        task = ""
        if "Task:\n" in prompt and "\nControls:\n" in prompt:
            task = prompt.split("Task:\n", 1)[1].split("\nControls:\n", 1)[0]
        raw = prompt.split("Controls:\n", 1)[-1]
        cards = json.loads(raw)
        words = [word for word in task.casefold().split() if len(word) > 3]
        best = ""
        score = 0
        for card in cards:
            label = str(card.get("label") or "").casefold()
            got = sum(1 for word in words if word in label)
            if got > score:
                score = got
                best = str(card.get("ref") or "")
        return json.dumps({"ref": best})


def _menu_html():
    return """<!doctype html><html><body>
    <div role="dialog" id="menu">
      <h1>Choose a service</h1>
      <a id="permit" href="permit.html">Driving permit</a>
      <a id="tax" href="tax.html?token=secret-token">Vehicle tax</a>
      <div role="button" id="address" onclick="location.href='address.html'">Address change</div>
      <button type="submit" id="send">Submit</button>
      <button type="button" id="pay">Pay now</button>
    </div>
    </body></html>"""


def _landed(title):
    return f"<!doctype html><html><body><h1 id='landed'>{title}</h1></body></html>"


def _prepare(tmp_path, monkeypatch):
    monkeypatch.setenv("FORMBHARAT_DIAGNOSTICS_DIR", str(tmp_path / "diag"))
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(tmp_path / "store"))
    clear_site()
    folder = tmp_path / "site"
    folder.mkdir()
    (folder / "menu.html").write_text(_menu_html(), encoding="utf-8")
    (folder / "permit.html").write_text(_landed("Permit application"), encoding="utf-8")
    (folder / "tax.html").write_text(_landed("Vehicle tax"), encoding="utf-8")
    (folder / "address.html").write_text(_landed("Address change"), encoding="utf-8")
    return folder / "menu.html"


def _guide(browser, model, menu):
    from app.browser import BrowserSession

    assert isinstance(browser, BrowserSession)
    browser.open(menu.resolve().as_uri())
    agent = browser._ensure_formbharat_agent()
    agent.provider = model
    browser.apply_ai_guide(_PROFILE, learner_choice={"service": _TASK, "state": "Asha Devi"})


def _assert_private(prompt):
    for secret in ("Asha", "Devi", "1990", "Civil", "asha@example.test", "9990001112", "secret-token"):
        assert secret not in prompt
    assert "Pay now" not in prompt


def test_popup_choice_is_cached_and_the_second_visit_asks_nothing(tmp_path, monkeypatch):
    from app.browser import BrowserSession
    import app.site_knowledge as sk

    menu = _prepare(tmp_path, monkeypatch)
    model = _Chooser()
    browser = BrowserSession()
    try:
        _guide(browser, model, menu)
        assert browser._page.locator("#landed").inner_text() == "Permit application"
        assert model.calls == 1
        assert model.prompts
        for prompt in model.prompts:
            _assert_private(prompt)
            assert _TASK in prompt
            assert "Driving permit" in prompt
            assert "Vehicle tax" in prompt
    finally:
        browser.close()

    stored = (tmp_path / "store" / "site_knowledge_v1.json").read_text(encoding="utf-8")
    assert "Driving permit" in stored
    assert "Asha" not in stored
    assert "secret-token" not in stored
    sk._STORE.clear()
    sk._LOADED = False

    browser = BrowserSession()
    try:
        _guide(browser, model, menu)
        assert browser._page.locator("#landed").inner_text() == "Permit application"
        assert model.calls == 1
    finally:
        browser.close()
        clear_site()


def test_a_choice_that_does_not_advance_is_not_remembered(tmp_path, monkeypatch):
    from app.browser import BrowserSession
    from app.agent_loop import run_cycle
    from app.site_knowledge import site_key_from_url

    monkeypatch.setenv("FORMBHARAT_DIAGNOSTICS_DIR", str(tmp_path / "diag"))
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(tmp_path / "store"))
    clear_site()
    page_file = tmp_path / "stuck.html"
    page_file.write_text(
        """<!doctype html><html><body>
        <h1>Choose a service</h1>
        <button type="button" id="permit">Driving permit</button>
        <button type="button" id="tax">Vehicle tax</button>
        <script>window.__clicks = 0;
        document.getElementById("permit").addEventListener("click", () => { window.__clicks += 1; });
        </script>
        </body></html>""",
        encoding="utf-8",
    )
    model = _Chooser()
    browser = BrowserSession()
    try:
        browser.open(page_file.resolve().as_uri())
        from app.page_observation import observe, page_marker

        brief = browser._page_brief(browser._page)
        url = brief.get("url") or browser._page.url
        observation = observe({
            "url": url,
            "marker": page_marker(url, brief.get("controls") or []),
            "controls": brief.get("controls") or [],
            "evidence": {"read": True},
        })
        out = run_cycle(
            model, observation, profile=_PROFILE, browser=browser,
            act_mode="actions", user_intent=_TASK,
        )
        assert browser._page.evaluate("() => window.__clicks") == 1
        assert out["handoff"] is True
        assert out["handoff_reason"] == "user_handoff_no_safe_progress"
        assert lookup_navigation(site_key_from_url(url), "missing") is None
        stored = tmp_path / "store" / "site_knowledge_v1.json"
        if stored.is_file():
            assert "Driving permit" not in stored.read_text(encoding="utf-8")
        before = model.calls
        run_cycle(
            model, observation, profile=_PROFILE, browser=browser,
            act_mode="actions", user_intent=_TASK,
        )
        assert model.calls == before + 1
    finally:
        browser.close()
        clear_site()


def test_only_a_protected_button_is_not_clicked_and_the_page_is_handed_off(tmp_path, monkeypatch):
    from app.browser import BrowserSession

    monkeypatch.setenv("FORMBHARAT_DIAGNOSTICS_DIR", str(tmp_path / "diag"))
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(tmp_path / "store"))
    clear_site()
    page_file = tmp_path / "submit-only.html"
    page_file.write_text(
        """<!doctype html><html><body>
        <h1>Review</h1>
        <button type="submit" id="go">Final Submit</button>
        <script>window.__clicks = 0;
        document.getElementById("go").addEventListener("click", () => { window.__clicks += 1; });
        </script>
        </body></html>""",
        encoding="utf-8",
    )
    model = _Chooser()
    browser = BrowserSession()
    try:
        browser.open(page_file.resolve().as_uri())
        agent = browser._ensure_formbharat_agent()
        agent.provider = model
        browser.apply_ai_guide(_PROFILE, learner_choice={"service": _TASK})
        assert browser._page.evaluate("() => window.__clicks") == 0
        assert model.calls == 0
        assert browser._handoff_required is True
        assert browser._actor == "human"
        assert browser._pause_reason == "user_handoff_no_safe_progress"
    finally:
        browser.close()

    pay = tmp_path / "pay-only.html"
    pay.write_text(
        """<!doctype html><html><body>
        <a id="next" href="/payment/start">Continue</a>
        <button type="button" id="pay">Pay now</button>
        <script>window.__clicks = 0;
        document.getElementById("pay").addEventListener("click", () => { window.__clicks += 1; });
        </script>
        </body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(pay.resolve().as_uri())
        agent = browser._ensure_formbharat_agent()
        agent.provider = model
        browser.apply_ai_guide(_PROFILE, learner_choice={"service": _TASK})
        assert browser._page.evaluate("() => window.__clicks") == 0
        assert browser._handoff_required is True
        assert model.calls == 0
    finally:
        browser.close()
        clear_site()


def test_public_task_keeps_the_goal_and_drops_profile_values():
    text = public_task(
        "app_fill",
        {"service": _TASK, "state": "Asha Devi", "email": "asha@example.test"},
        _PROFILE,
    )
    assert _TASK in text
    assert "Asha" not in text
    assert "asha@example.test" not in text


def test_idle_same_origin_navigation_is_allowed_and_protected_endpoints_stay_blocked():
    origin = "https://permits.example"
    page = origin + "/menu"
    assert network_decision("GET", "document", origin + "/detail.do") == (
        False,
        "network_navigation_blocked",
    )
    assert network_decision(
        "GET", "document", origin + "/detail.do", ai_idle=True, page_origin=page,
    ) == (True, "allowed_idle_navigation")
    assert network_decision(
        "POST", "document", origin + "/detail.do", ai_idle=True, page_origin=page,
    ) == (True, "allowed_idle_navigation")
    for path in ("/payment/pay", "/sendOtp", "/captcha/refresh", "/finalsubmit", "/password/change"):
        allowed, reason = network_decision(
            "POST", "document", origin + path, ai_idle=True, page_origin=page,
        )
        assert allowed is False
        assert reason == "network_protected_endpoint"
        allowed, reason = network_decision(
            "GET", "document", origin + path, ai_idle=True, page_origin=page,
        )
        assert allowed is False
        assert reason == "network_protected_endpoint"
    assert network_decision(
        "GET", "document", "https://other.example/detail.do", ai_idle=True, page_origin=page,
    )[0] is False
    assert network_decision(
        "POST", "xhr", origin + "/detail.do", ai_idle=True, page_origin=page,
    )[0] is False
    assert network_decision(
        "GET", "document", origin + "/detail.do", human_handoff=True, handoff_origin=origin,
    )[0] is True
    assert network_decision(
        "POST", "document", origin + "/payment/pay", human_handoff=True, handoff_origin=origin,
    )[0] is False


def test_a_human_same_origin_click_is_allowed_only_while_the_ai_is_idle():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(("GET", self.path))
            body = b"<p id='here'>detail</p>" if self.path.startswith("/detail") else b"<p>menu</p><a href='/detail'>Next</a>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            requests.append(("POST", self.path))
            body = b"<p>posted</p>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    from app.browser import BrowserSession

    browser = BrowserSession()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        browser.open(base + "/")
        try:
            browser._page.evaluate("window.location = '/detail'")
        except Exception:
            pass
        browser._page.wait_for_timeout(400)
        assert not [path for method, path in requests if path.startswith("/detail")]

        browser.open(base + "/")
        requests.clear()
        browser._navigation_idle = True
        browser._handoff_required = False
        browser._actor = "ai"
        browser._network_permit = None
        browser._page.evaluate("window.location = '/detail'")
        browser._page.wait_for_timeout(500)
        assert any(path.startswith("/detail") for method, path in requests if method == "GET")

        browser.open(base + "/")
        requests.clear()
        browser._set_navigation_idle(True)
        browser._handoff_required = False
        browser._actor = "ai"
        browser._network_permit = None
        browser._page.evaluate(
            """() => {
              const form = document.createElement("form");
              form.method = "POST";
              form.action = "/detail";
              document.body.append(form);
              form.submit();
            }"""
        )
        browser._page.wait_for_timeout(500)
        assert ("POST", "/detail") in requests

        browser.open(base + "/")
        requests.clear()
        browser._set_navigation_idle(True)
        browser._page.evaluate("window.location = '/payment/pay'")
        browser._page.wait_for_timeout(400)
        assert not [path for method, path in requests if "payment" in path]
    finally:
        browser.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
