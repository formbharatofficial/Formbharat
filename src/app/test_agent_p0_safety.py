import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.browser import BrowserSession
from app.form_reader import FormReader
from app.profile_matcher import match_profile_to_fields
from app.safety_controller import (
    ActionGateway,
    assess_progression,
    network_decision,
    new_network_permit,
)


_CLEAR_PAGE = {"read": True, "page_text": "Step 1 of 3. Choose your service.", "sensitive_inputs": False}


def _serve(pages):
    """Serve fixed local pages; record every request as (method, path)."""
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            body = pages.get(self.path.split("?")[0], b"ok")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            requests.append(("GET", self.path))
            self._reply()

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            requests.append(("POST", self.path))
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

    return f"http://127.0.0.1:{server.server_port}", requests, stop


def _fields(html):
    return {field["id"]: field for field in FormReader().read(html)}


# 1. A preselected correct value is verified, kept, and the rest continue.

def test_preselected_correct_field_is_kept_and_other_fields_continue(tmp_path):
    page = tmp_path / "preselected.html"
    page.write_text(
        "<label for='state'>State</label><select id='state' onchange='window.changed=true'>"
        "<option>Select</option><option selected>Uttar Pradesh</option><option>Bihar</option></select>"
        "<label for='city'>City</label><input id='city'>",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser.apply_filled([
            {"field": "state", "value": "Uttar Pradesh"},
            {"field": "city", "value": "Fatehpur"},
        ])
        assert browser._handoff_required is False
        assert "state" in browser.field_report()["satisfied"]
        assert browser._page.evaluate("window.changed || false") is False
        assert browser._page.evaluate("document.getElementById('city').value") == "Fatehpur"
    finally:
        browser.close()


def test_preselected_state_does_not_hand_off_before_the_planner(tmp_path):
    page = tmp_path / "state.html"
    page.write_text(
        "<label for='st'>State</label><select id='st'><option>Select</option>"
        "<option selected>Uttar Pradesh</option></select><a href='#next'>Next</a>",
        encoding="utf-8",
    )
    browser = BrowserSession()
    calls = []
    try:
        browser.open(page.as_uri())
        browser.apply_ai_guide(
            profile={},
            learner_choice={"state": "Uttar Pradesh"},
            decide=lambda *_: calls.append(True) or {"action": "stop", "reason": "done"},
        )
        assert calls, "the planner must run after a preselected state is verified"
        assert "Uttar Pradesh" in browser.field_report()["satisfied"]
    finally:
        browser.close()


# 2. One blocked field does not abort the others.

def test_one_blocked_field_is_skipped_and_safe_fields_are_still_written(tmp_path):
    page = tmp_path / "mixed.html"
    page.write_text(
        "<label for='full'>Full Name</label><input id='full'>"
        "<label for='pw'>Password</label><input id='pw' type='password'>"
        "<label for='otp'>OTP</label><input id='otp'>"
        "<label for='town'>Town</label><input id='town'>",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser.apply_filled([
            {"field": "full", "value": "Asha Singh"},
            {"field": "pw", "value": "secret"},
            {"field": "otp", "value": "123456"},
            {"field": "missing", "value": "x"},
            {"field": "town", "value": "Fatehpur"},
        ])
        values = browser._page.evaluate(
            "['full','pw','otp','town'].map((id) => document.getElementById(id).value)"
        )
        assert values == ["Asha Singh", "", "", "Fatehpur"]
        assert browser._handoff_required is False
        skipped = {item["field"]: item["reason"] for item in browser.field_report()["skipped"]}
        assert set(skipped) == {"pw", "otp", "missing"}
        assert all(reason for reason in skipped.values())
    finally:
        browser.close()


# 3. Safe GET fetch/XHR is permitted.

def test_safe_get_fetch_and_xhr_are_permitted():
    assert network_decision("GET", "xhr", "https://site.example/api/districts?state=9") == (True, "allowed_read")
    assert network_decision("GET", "fetch", "https://site.example/verify/page")[0] is True
    assert network_decision("HEAD", "fetch", "https://site.example/x")[0] is True


def test_get_fetch_and_xhr_reach_a_local_server():
    base, requests, stop = _serve({
        "/": b"""<p>Districts</p><script>
            fetch('/api/districts?state=9');
            const x=new XMLHttpRequest();x.open('GET','/api/tehsils?d=1');x.send();
        </script>""",
    })
    browser = BrowserSession()
    try:
        browser.open(base + "/")
        browser._page.wait_for_timeout(400)
        paths = [path for method, path in requests if method == "GET"]
        assert "/api/districts?state=9" in paths
        assert "/api/tehsils?d=1" in paths
        assert browser._network_blocked is False
    finally:
        browser.close()
        stop()


# 4. Unsafe POST stays blocked.

def test_post_without_a_live_same_origin_permit_is_blocked():
    url = "https://site.example/step2"
    assert network_decision("POST", "fetch", url)[0] is False
    permit = new_network_permit("https://site.example/step1", now=100.0, post_path="/step2")
    assert network_decision("POST", "document", url, permit, now=100.5) == (True, "allowed_post")
    assert network_decision("POST", "document", "https://site.example/apply", permit, now=100.5)[0] is False
    assert network_decision("POST", "document", url, permit, now=200.0)[0] is False
    assert network_decision("POST", "document", "https://other.example/step2", permit, now=100.5)[0] is False
    assert network_decision("PUT", "fetch", url, permit, now=100.5)[0] is False
    assert network_decision("POST", "ping", url, permit, now=100.5)[0] is False
    assert network_decision("POST", "fetch", url, dict(permit, post_remaining=0), now=100.5)[0] is False
    payment = new_network_permit("https://site.example/step1", now=100.0, post_path="/payment/start")
    assert network_decision("POST", "xhr", "https://site.example/payment/start", payment, now=100.5)[0] is False


def test_background_post_is_blocked_on_a_local_server_without_stopping_fields():
    base, requests, stop = _serve({
        "/": b"<label for='n'>Town</label><input id='n'><script>fetch('/collect',{method:'POST',body:'x'})</script>",
    })
    browser = BrowserSession()
    try:
        browser.open(base + "/")
        browser._page.wait_for_timeout(300)
        assert not [item for item in requests if item[0] == "POST"]
        assert browser._network_blocked is True
        browser.apply_filled([{"field": "n", "value": "Fatehpur"}])
        assert browser._page.evaluate("document.getElementById('n').value") == "Fatehpur"
    finally:
        browser.close()
        stop()


# 5. OTP, CAPTCHA, password, payment, and final submit stay blocked.

def test_otp_captcha_password_payment_and_final_submit_stay_blocked():
    for label, kind, input_type in (
        ("OTP", "input", "text"),
        ("Captcha", "input", "text"),
        ("Password", "input", "password"),
        ("Pay now", "button", "button"),
        ("Submit", "button", "submit"),
        ("Final Submit", "button", "submit"),
    ):
        action = "type" if kind == "input" else "click"
        control = {"label": label, "kind": kind, "type": input_type}
        assert ActionGateway.authorize({"action": action, "target": label}, control, "", _CLEAR_PAGE)[0] is False
    permit = new_network_permit("https://site.example/a", now=1.0)
    for path in ("/payment/start", "/sendOtp", "/captcha/check", "/final/submit"):
        assert network_decision("POST", "xhr", "https://site.example" + path, permit, now=1.5)[0] is False
    assert network_decision("GET", "xhr", "https://site.example/sendOtp?m=1")[0] is False
    origin = "https://site.example"
    # Document navigations while paused are human page changes (CAPTCHA Submit included).
    assert network_decision(
        "POST", "document", origin + "/verify-otp", human_handoff=True, handoff_origin=origin
    ) == (True, "allowed_human_navigation")
    assert network_decision(
        "POST", "xhr", origin + "/verify-otp", human_handoff=True, handoff_origin=origin
    ) == (True, "allowed_human_challenge")
    for path in ("/sink", "/payment/pay", "/finalsubmit", "/password/change", "/register"):
        assert network_decision(
            "POST", "fetch", origin + path, human_handoff=True, handoff_origin=origin
        )[0] is False
    assert network_decision(
        "POST", "document", "https://captcha.example/verify-otp", human_handoff=True, handoff_origin=origin
    )[0] is False
    assert network_decision(
        "POST", "document", origin + "/verify-otp", human_handoff=False, handoff_origin=origin
    )[0] is False
    assert network_decision(
        "GET", "document", origin + "/sarathiservice/newLL_execute.do",
        human_handoff=True, handoff_origin=origin,
    ) == (True, "allowed_human_navigation")
    assert network_decision(
        "POST", "document", origin + "/sarathiservice/newLL_execute.do",
        human_handoff=True, handoff_origin=origin,
    ) == (True, "allowed_human_navigation")
    assert network_decision(
        "POST", "document", origin + "/payment/pay",
        human_handoff=True, handoff_origin=origin,
    )[0] is False
    assert network_decision(
        "POST", "xhr", origin + "/sarathiservice/llStepContinue.do",
        human_handoff=True, handoff_origin=origin,
    ) == (True, "allowed_human_ajax")
    assert network_decision(
        "POST", "xhr", origin + "/sink",
        human_handoff=True, handoff_origin=origin,
    )[0] is False


def test_final_submit_click_on_local_server_sends_nothing():
    base, requests, stop = _serve({
        "/": b"<form method='post' action='/apply'><p>Personal details</p><button type='submit'>Submit</button></form>",
    })
    browser = BrowserSession()
    try:
        browser.open(base + "/")
        assert browser._click_named(browser._page, "Submit") is False
        browser._page.wait_for_timeout(200)
        assert not [item for item in requests if item[0] == "POST"]
        assert browser._handoff_required is True
    finally:
        browser.close()
        stop()


# 6. Safe intermediate progression is distinguishable from final submission.

def test_intermediate_next_needs_page_evidence():
    control = {"label": "Next", "kind": "input", "type": "submit"}
    assert ActionGateway.authorize({"action": "click", "target": "Next"}, control)[0] is False
    assert ActionGateway.authorize({"action": "click", "target": "Next"}, control, "", _CLEAR_PAGE) == (True, "allowed_intermediate")
    final_page = dict(_CLEAR_PAGE, page_text="Declaration: I hereby declare the details are true.")
    assert ActionGateway.authorize({"action": "click", "target": "Next"}, control, "", final_page)[0] is False


def test_intermediate_next_posts_once_on_local_server_and_final_page_does_not():
    base, requests, stop = _serve({
        "/": b"<form method='post' action='/step2'><p>Step 1: choose service</p><input type='submit' value='Next'></form>",
        "/step2": b"<p>Step 2</p>",
        "/last": b"<form method='post' action='/done'><p>Preview your application before final submission</p><input type='submit' value='Next'></form>",
    })
    browser = BrowserSession()
    try:
        browser.open(base + "/")
        with browser._page.expect_navigation(timeout=5000):
            assert browser._click_named(browser._page, "Next") is True
        assert ("POST", "/step2") in requests
        assert browser._submission_blocked is False

        browser.open(base + "/last")
        assert browser._click_named(browser._page, "Next") is False
        browser._page.wait_for_timeout(200)
        assert ("POST", "/done") not in requests
        assert browser._handoff_required is True
    finally:
        browser.close()
        stop()


# 7. An ambiguous intermediate action stops.

def test_ambiguous_progression_stops():
    go = {"label": "Go", "kind": "button", "type": "submit"}
    assert assess_progression(go, _CLEAR_PAGE) == (False, "user_handoff_ambiguous_progression")
    nxt = {"label": "Next", "kind": "button", "type": "submit"}
    assert assess_progression(nxt, {"read": False})[0] is False
    assert assess_progression(nxt, dict(_CLEAR_PAGE, sensitive_inputs=True))[0] is False
    assert ActionGateway.authorize({"action": "click", "target": "Submit"}, {"label": "Submit", "kind": "button", "type": "submit"}, "", _CLEAR_PAGE)[0] is False


# 8. Father maps only with confirming context.

_PROFILE = {
    "name": "Asha Kumari Singh",
    "father_name": "Ajit Kumar Singh",
    "mother_name": "Sunita Devi",
    "guardian_name": "Ramesh Lal",
}


def _relation_row(chosen):
    options = "".join(
        f"<option{' selected' if text == chosen else ''}>{text}</option>"
        for text in ("--Select--", "Father", "Mother", "Guardian", "Husband")
    )
    return f"""<table><tr><td>Relation</td><td><select id="rel">{options}</select></td>
        <td><input id="rel_first" placeholder="FIRST NAME"></td>
        <td><input id="rel_last" placeholder="LAST NAME"></td></tr></table>"""


def _matched(html):
    return {item["id"]: item for item in match_profile_to_fields(list(_fields(html).values()), _PROFILE)}


def test_father_maps_only_with_confirming_context():
    chosen = _matched(_relation_row("Father"))
    assert chosen["rel_first"]["profile_value"] == "Ajit"
    assert chosen["rel_last"]["profile_value"] == "Singh"
    labelled = _matched("<label for='f'>Father Name</label><input id='f'>")
    assert labelled["f"]["profile_key"] == "father_name"
    unchosen = _matched(_relation_row("--Select--"))
    assert unchosen["rel_first"]["matched"] is False
    mixed = _matched("<label for='fh'>Father/Husband Name</label><input id='fh'>")
    assert mixed["fh"]["matched"] is False


def test_relation_chosen_on_the_live_page_reaches_the_reader(tmp_path):
    page = tmp_path / "relation.html"
    page.write_text(_relation_row("--Select--"), encoding="utf-8")
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser._page.select_option("#rel", label="Father")
        fields = _fields(browser.read_current())
        assert fields["rel_first"]["relation"] == "Father"
    finally:
        browser.close()


# 9. Mother and guardian map only with confirming context.

def test_mother_and_guardian_map_only_with_confirming_context():
    assert _matched(_relation_row("Mother"))["rel_first"]["profile_value"] == "Sunita"
    assert _matched(_relation_row("Guardian"))["rel_first"]["profile_value"] == "Ramesh"
    assert _matched("<label for='m'>Mother Name</label><input id='m'>")["m"]["profile_key"] == "mother_name"
    assert _matched("<label for='g'>Guardian Name</label><input id='g'>")["g"]["profile_key"] == "guardian_name"
    caption = _matched("<table><tr><td>Mother's Name</td><td><input id='mf' placeholder='FIRST NAME'></td></tr></table>")
    assert caption["mf"]["profile_value"] == "Sunita"


# 10. A generic Relation or Spouse field is not guessed.

def test_get_document_navigation_requires_the_authorized_target():
    page = "https://site.example/step1"
    assert network_decision("GET", "document", page) == (False, "network_navigation_blocked")
    assert network_decision("GET", "document", "https://site.example/", opening=True)[0] is True
    assert network_decision("GET", "xhr", "https://site.example/api/districts?state=9")[0] is True
    post_permit = new_network_permit(page, now=100.0, post_path="/step2")
    assert network_decision(
        "GET", "document", "https://site.example/save-application?name=Asha", post_permit, now=100.5
    )[0] is False
    link_permit = new_network_permit(page, now=100.0, document_path="/step2", document_query="", query_exact=True)
    assert network_decision("GET", "document", "https://site.example/step2", link_permit, now=100.5) == (True, "allowed_navigation")
    assert network_decision("GET", "document", "https://site.example/step2?name=Asha", link_permit, now=100.5)[0] is False
    form_permit = new_network_permit(page, now=100.0, document_path="/save-application", query_exact=False)
    assert network_decision(
        "GET", "document", "https://site.example/save-application?name=Asha", form_permit, now=100.5
    )[0] is True
    assert network_decision("GET", "document", "https://site.example/apply", form_permit, now=100.5)[0] is False


def test_scripted_page_change_is_one_same_context_load_and_not_a_protected_endpoint():
    permit = new_network_permit("https://site.example/step1", now=10, document_any=True)
    assert network_decision("GET", "document", "https://site.example/rto.html", permit, now=10.2)[0] is True
    assert network_decision("GET", "document", "https://site.example/payment/start", permit, now=10.2)[0] is False
    assert network_decision("GET", "document", "https://other.example/rto.html", permit, now=10.2)[0] is False
    local = new_network_permit(
        "file:///C:/forms/step-one.html", now=10, document_directory="/C:/forms"
    )
    assert network_decision("GET", "document", "file:///C:/forms/step-three.html", local, now=10.2)[0] is True
    assert network_decision("GET", "document", "file:///C:/secret/notes.html", local, now=10.2)[0] is False


def test_unapproved_get_navigation_does_not_reach_a_local_server():
    base, requests, stop = _serve({
        "/": b"<p>Step 1. Choose a service.</p><a href='/step2'>Next</a>",
        "/step2": b"<p>Step 2</p>",
        "/save-application": b"<p>Saved</p>",
    })
    browser = BrowserSession()
    try:
        browser.open(base + "/")
        try:
            browser._page.evaluate("window.location = '/save-application?name=Asha'")
        except Exception:
            pass
        browser._page.wait_for_timeout(300)
        assert not [path for method, path in requests if path.startswith("/save-application")]
        assert browser._submission_blocked is True

        browser.open(base + "/")
        assert browser._click_exact_link(browser._page, "Next") is True
        browser._page.wait_for_timeout(300)
        assert ("GET", "/step2") in requests
    finally:
        browser.close()
        stop()


def test_protected_indicator_past_the_first_4000_characters_stops_the_page():
    padding = "Ordinary step text. " * 400
    marker = "Payment confirmation is required before the licence is issued."
    page = (
        "<p>Choose a service.</p>"
        f"<iframe srcdoc='<p>{padding}{marker}</p>'></iframe>"
        "<form method='post' action='/done'><input type='submit' value='Next'></form>"
    )
    base, requests, stop = _serve({"/": page.encode("utf-8"), "/done": b"<p>Done</p>"})
    browser = BrowserSession()
    try:
        browser.open(base + "/")
        browser._page.wait_for_timeout(300)
        evidence = browser._page_evidence(browser._page)
        assert evidence["read"] is True
        assert evidence["scanned_chars"] > 4000
        assert evidence["protected"] is True
        assert browser._click_named(browser._page, "Next") is False
        browser._page.wait_for_timeout(200)
        assert ("POST", "/done") not in requests
        assert browser._handoff_required is True
    finally:
        browser.close()
        stop()


def test_generic_relation_and_spouse_are_not_guessed():
    unchosen = _matched(_relation_row("--Select--"))
    assert unchosen["rel"]["matched"] is False
    assert unchosen["rel_first"]["matched"] is False
    husband = _matched(_relation_row("Husband"))
    assert husband["rel_first"]["matched"] is False
    spouse = _matched("<label for='s'>Spouse Name</label><input id='s'>")
    assert spouse["s"]["matched"] is False
