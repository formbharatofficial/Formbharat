from app.browser import BrowserSession
from app.safety_controller import ActionGateway, assess_progression, classify_action


def _control(label, kind="input", type="text", **extra):
    return {"label": label, "kind": kind, "type": type, **extra}


def test_otp_type_is_denied_with_user_handoff():
    assert classify_action({"action": "type", "target": "OTP"}, _control("OTP"))[0] is False


def test_captcha_type_is_denied():
    assert classify_action({"action": "type", "target": "Captcha"}, _control("Captcha"))[0] is False


def test_postal_pin_code_can_be_typed_and_a_secret_pin_cannot():
    allowed, _reason = classify_action(
        {"action": "type", "target": "Pin Code", "value": "226001"},
        _control("Pin Code", id="pincode", name="pincode"),
    )
    assert allowed is True
    denied, reason = classify_action(
        {"action": "type", "target": "Enter PIN", "value": "1234"},
        _control("Enter PIN", id="upipin"),
    )
    assert denied is False
    assert "sensitive" in reason


def test_next_still_moves_when_the_form_asks_for_a_postal_pin():
    evidence = {
        "read": True,
        "protected": False,
        "final": False,
        "sensitive_inputs": False,
        "page_text": "Application form",
    }
    postal = {"label": "Next", "kind": "button", "type": "button", "row": "Address Pin Code 226001"}
    secret = {"label": "Next", "kind": "button", "type": "button", "row": "Enter PIN"}
    assert assess_progression(postal, evidence)[0] is True
    assert assess_progression(secret, evidence)[0] is False


def test_password_type_is_denied():
    assert classify_action({"action": "type", "target": "Password"}, _control("Password", type="password"))[0] is False


def test_payment_related_control_and_action_are_denied():
    assert classify_action({"action": "click", "target": "Continue"}, _control("Continue", "button", "button", row="Payment confirmation"))[0] is False
    assert classify_action({"action": "click", "target": "Pay now"}, _control("Pay now", "button", "button"))[0] is False


def test_submit_button_click_is_denied():
    assert classify_action({"action": "click", "target": "Submit"}, _control("Submit", "button", "submit"))[0] is False


def test_input_submit_is_denied():
    assert classify_action({"action": "click", "target": "Next"}, _control("Next", "input", "submit"))[0] is False


def test_form_submit_events_are_intercepted_on_local_fixture(tmp_path):
    page = tmp_path / "submit.html"
    page.write_text("<form id='f' onsubmit='window.didSubmit=true'><input><button type='submit'>Send</button></form>", encoding="utf-8")
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        result = browser._page.evaluate("""() => { window.didSubmit=false; const f=document.getElementById('f'); f.requestSubmit(); f.submit(); return {did:window.didSubmit, stopped:!!window.__fbSafetyStop}; }""")
        assert result == {"did": False, "stopped": True}
    finally:
        browser.close()


def test_enter_key_form_submission_is_intercepted_on_local_fixture(tmp_path):
    page = tmp_path / "enter.html"
    page.write_text("<form id='f' onsubmit='window.didSubmit=true'><input id='i'><button type='submit'>Send</button></form>", encoding="utf-8")
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        result = browser._page.evaluate("""() => { window.didSubmit=false; const input=document.getElementById('i'); const ev=new KeyboardEvent('keydown',{key:'Enter',bubbles:true,cancelable:true}); const allowed=input.dispatchEvent(ev); return {allowed,did:window.didSubmit}; }""")
        assert result == {"allowed": False, "did": False}
    finally:
        browser.close()


def test_click_submit_label_is_denied_even_if_model_proposes_it():
    assert classify_action({"action": "click", "target": "Submit"}, _control("Submit", "button", "submit"))[0] is False


def test_ambiguous_control_is_denied_by_default():
    assert classify_action({"action": "type", "target": "Name"}, None)[0] is False


def test_close_action_is_supported_by_shared_gate():
    assert classify_action({"action": "close"}, None)[0] is True
    assert ActionGateway.authorize({"action": "close"}, {"kind": "dialog"})[0] is True


def test_protected_context_forces_handoff_even_for_next_action():
    allowed, reason = ActionGateway.authorize(
        {"action": "click", "target": "Continue"},
        {"kind": "a", "label": "Continue", "href": "/next"},
        "Payment verification is required",
    )
    assert allowed is False
    assert reason == "user_handoff_protected_page"


def test_ambient_captcha_does_not_block_unrelated_category_select():
    allowed, reason = ActionGateway.authorize(
        {"action": "select", "target": "General"},
        {
            "kind": "select",
            "type": "select",
            "label": "applCategory",
            "name": "applCategory",
            "id": "applCategory",
            "row": "Select Category General Enter Captcha Here Submit",
        },
        "Select Category General Enter Captcha Here Submit",
    )
    assert allowed is True
    assert reason == "allowed"


def test_auth_choice_radio_with_submit_in_label_is_allowed():
    allowed, reason = ActionGateway.authorize(
        {"action": "check", "target": "Sarathi Mobile"},
        {
            "kind": "input",
            "type": "radio",
            "label": "Submit Using Sarathi Mobile Authentication",
            "name": "aadhaarHoldingType",
            "id": "aadhaarHoldingType0",
        },
        "Submit Using Sarathi Mobile Authentication",
    )
    assert allowed is True
    assert reason == "allowed"


def test_attachment_action_requires_a_file_control():
    assert classify_action({"action": "attach", "target": "photo"}, _control("Photo", type="text"))[0] is False
    assert classify_action({"action": "attach", "target": "photo"}, _control("Photo", type="file"))[0] is True


def test_clear_next_link_is_allowed_on_local_fixture(tmp_path):
    page = tmp_path / "next.html"
    page.write_text("<a href='#next'>Next</a>", encoding="utf-8")
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser._planned_url = browser._page.url
        assert browser._perform_action(browser._page, {"action": "click", "target": "Next"}, {}) is True
        assert browser._page.url.endswith("#next")
    finally:
        browser.close()


def test_page_change_rejects_stale_target(tmp_path):
    page = tmp_path / "stale.html"
    page.write_text("<a href='#next'>Next</a>", encoding="utf-8")
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser._planned_url = "file:///previous-page.html"
        assert browser._perform_action(browser._page, {"action": "click", "target": "Next"}, {}) is False
        assert browser._needs_replan is True
        assert browser._handoff_required is False
    finally:
        browser.close()


def test_direct_browser_action_cannot_bypass_submit_guard(tmp_path):
    page = tmp_path / "direct.html"
    page.write_text("<form onsubmit='window.didSubmit=true'><button type='submit'>Submit</button></form>", encoding="utf-8")
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser._planned_url = browser._page.url
        assert browser._perform_action(browser._page, {"action": "click", "target": "Submit"}, {}) is False
        assert browser._page.evaluate("window.didSubmit || false") is False
    finally:
        browser.close()


def test_missing_named_button_does_not_hand_off(tmp_path):
    page = tmp_path / "choice.html"
    page.write_text(
        """<!DOCTYPE html><body>
        <p>Applicant does not hold any Driving/Learner licence issued in India</p>
        <label><input type="radio" name="licenceType" checked> Applicant does not hold any Driving/Learner licence issued in India</label>
        <select id="applCategory"><option>General</option></select>
        <button type="submit">Submit</button>
        </body>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        assert browser._click_named(browser._page, "Continue") is False
        assert browser._handoff_required is False
        assert browser._actor == "ai"
    finally:
        browser.close()


def test_choice_step_submit_is_allowed_intermediate(tmp_path):
    page = tmp_path / "choice-submit.html"
    page.write_text(
        """<!DOCTYPE html><body>
        <p>Application for Learner's Licence</p>
        <label><input type="radio" name="licenceType" checked> Applicant does not hold any Driving/Learner licence issued in India</label>
        <select id="applCategory"><option selected>General</option></select>
        <form action="#next" method="get" onsubmit="window.didAdvance=true">
          <input type="submit" name="newll.submit" id="submitOfNewLL" value="Submit">
        </form>
        </body>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser._planned_url = browser._page.url
        assert browser._click_named(browser._page, "Submit") is True
        assert browser._handoff_required is False
        assert "#next" in (browser._page.url or "")
    finally:
        browser.close()


def test_text_form_submit_stays_denied(tmp_path):
    page = tmp_path / "name-submit.html"
    page.write_text(
        """<!DOCTYPE html><body>
        <label for="name">Name of the Applicant</label>
        <input id="name">
        <button type="submit">Submit</button>
        </body>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser._planned_url = browser._page.url
        assert browser._click_named(browser._page, "Submit") is False
        assert browser._handoff_required is True
    finally:
        browser.close()


def test_user_handoff_stops_automation_and_leaves_page_under_user_control(tmp_path):
    page = tmp_path / "handoff.html"
    page.write_text("<form id='f' onsubmit='window.didSubmit=true'><button type='submit'>Submit</button></form>", encoding="utf-8")
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser.apply_ai_guide(decide=lambda *_: {"action": "stop", "reason": "user_handoff_sensitive_control"})
        assert browser._handoff_required is True
        assert browser._actor == "human"
        assert browser._page.locator("#formbharat-resume").count() == 1
        # Yellow bar means the person owns the page: ordinary Submit is allowed;
        # payment/password/final labels stay blocked by humanMaySubmit.
        result = browser._page.evaluate("""() => { window.didSubmit=false; document.getElementById('f').requestSubmit(); return window.didSubmit; }""")
        assert result is True
        assert browser._browser.is_connected()
    finally:
        browser.close()


def test_protected_page_hands_off_before_planner_is_called(tmp_path):
    page = tmp_path / "password.html"
    page.write_text("<p>Enter Password</p><input type='password' aria-label='Password'>", encoding="utf-8")
    browser = BrowserSession()
    calls = []
    try:
        browser.open(page.as_uri())
        browser.apply_ai_guide(decide=lambda *_: calls.append(True) or {"action": "stop"})
        assert browser._handoff_required is True
        assert calls == []
    finally:
        browser.close()


def test_network_route_blocks_fetch_xhr_and_form_post_on_local_server():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(("GET", self.path))
            if self.path == "/":
                body = b"""<script>
                fetch('/sink',{method:'POST',body:'fetch'}).catch(()=>{});
                const x=new XMLHttpRequest();x.open('POST','/sink');x.send('xhr');
                setTimeout(()=>{const f=document.createElement('form');f.method='POST';f.action='/sink';document.body.append(f);HTMLFormElement.prototype.submit.call(f)},50);
                </script><img src='/submit?final=1'>"""
            else:
                body = b"ok"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            requests.append(("POST", self.path))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    browser = BrowserSession()
    try:
        browser.open(f"http://127.0.0.1:{server.server_port}/")
        browser._page.wait_for_timeout(350)
        assert not [request for request in requests if request[0] == "POST"]
        assert browser._network_blocked is True
    finally:
        browser.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_network_guard_remains_active_after_user_handoff_on_local_server():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"<p>Local safe page</p>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            requests.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    browser = BrowserSession()
    try:
        browser.open(f"http://127.0.0.1:{server.server_port}/")
        browser._show_handoff(browser._page, "user_handoff_sensitive_control")
        browser._page.evaluate("fetch('/sink',{method:'POST',body:'attempt'}).catch(()=>{})")
        browser._page.wait_for_timeout(150)
        assert requests == []
    finally:
        browser.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_a_radio_group_legend_checks_only_the_named_option(tmp_path):
    page = tmp_path / "preference.html"
    page.write_text(
        "<!DOCTYPE html><body>"
        "<label for='zip'>ZIP code</label><input id='zip'>"
        "<fieldset><legend>Contact me by</legend>"
        "<label><input type='radio' id='contact-email' name='contact' value='email'> Email</label>"
        "<label><input type='radio' id='contact-phone' name='contact' value='phone'> Phone</label>"
        "</fieldset>"
        "<label><input type='checkbox' id='terms'> I agree that this is a practice form and nothing is sent.</label>"
        "</body>",
        encoding="utf-8",
    )
    profile = {
        "address": "123 Test Street",
        "pincode": "90210",
        "contact_preference": "Email",
    }
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser.apply_ai_guide(profile)
        state = browser._page.evaluate(
            """() => ({
                zip: document.querySelector('#zip').value,
                email: document.querySelector('#contact-email').checked,
                phone: document.querySelector('#contact-phone').checked,
                terms: document.querySelector('#terms').checked,
            })"""
        )
        assert state == {"zip": "90210", "email": True, "phone": False, "terms": False}
    finally:
        browser.close()


def test_a_date_popup_does_not_stop_the_following_fields(tmp_path):
    page = tmp_path / "date-phone.html"
    page.write_text(
        """<!DOCTYPE html><body>
        <label>First Name</label><input id="first">
        <label>Date of Birth</label><div><input id="dob" placeholder="YYYY-MM-DD"></div>
        <label>Email Address</label><input id="email" type="email">
        <label>Phone Number</label><div>
          <select id="code"><option>+1</option><option>+91</option></select>
          <input id="phone" type="tel">
        </div>
        <label>Email</label><input type="radio" id="pref-email" value="email">
        <button type="button">Submit</button>
        <script>
          const dob = document.getElementById("dob");
          dob.addEventListener("focus", () => {
            if (document.getElementById("cal")) return;
            const dialog = document.createElement("div");
            dialog.id = "cal";
            dialog.setAttribute("role", "dialog");
            for (let day = 1; day <= 30; day += 1) {
              const button = document.createElement("button");
              button.type = "button";
              button.textContent = String(day);
              dialog.appendChild(button);
            }
            document.body.appendChild(dialog);
          });
        </script>
        </body>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser.apply_ai_guide({
            "name": "Asha Kumari",
            "dob": "15-06-1995",
            "email": "asha.kumari@example.com",
            "mobile": "9000000001",
        })
        state = browser._page.evaluate(
            """() => ({
                first: document.querySelector("#first").value,
                dob: document.querySelector("#dob").value,
                email: document.querySelector("#email").value,
                phone: document.querySelector("#phone").value,
                code: document.querySelector("#code").selectedOptions[0].text,
                radio: document.querySelector("#pref-email").checked,
                calendar: !!document.querySelector("#cal"),
            })"""
        )
        assert state["first"] == "Asha"
        assert state["dob"] == "1995-06-15"
        assert state["email"] == "asha.kumari@example.com"
        assert state["phone"] == "9000000001"
        assert state["code"] == "+1"
        assert state["radio"] is False
        assert state["calendar"] is True
        assert browser._pause_reason == ""
    finally:
        browser.close()


def test_a_combobox_selects_only_one_exact_option(tmp_path):
    page = tmp_path / "combobox.html"
    page.write_text(
        """<!DOCTYPE html><body>
        <label for="state">State</label>
        <input id="state" role="combobox" aria-autocomplete="list" aria-controls="states">
        <ul id="states" role="listbox">
          <li role="option">Uttar Pradesh</li>
          <li role="option">Madhya Pradesh</li>
          <li role="option">Select state</li>
        </ul>
        <label for="zone">District</label>
        <input id="zone" role="combobox" aria-autocomplete="list">
        <ul role="listbox">
          <li role="option">Prayagraj</li>
          <li role="option">Prayagraj</li>
        </ul>
        <label for="native">Native state</label>
        <select id="native"><option>Choose a state</option><option>California</option></select>
        <script>
          document.querySelectorAll("[role=listbox]").forEach((list) => {
            list.addEventListener("click", (event) => {
              const option = event.target.closest("[role=option]");
              const input = list.previousElementSibling;
              if (!option || !input) return;
              input.value = option.textContent;
            });
          });
        </script>
        </body>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        browser.apply_ai_guide({
            "state": "Uttar Pradesh",
            "district": "Prayagraj",
        })
        state = browser._page.evaluate(
            """() => ({
                state: document.querySelector("#state").value,
                zone: document.querySelector("#zone").value,
                native: document.querySelector("#native").selectedOptions[0].text,
            })"""
        )
        assert state["state"] == "Uttar Pradesh"
        assert state["zone"] == ""
        assert state["native"] == "Choose a state"
    finally:
        browser.close()


def test_a_negated_captcha_notice_is_not_a_challenge_and_a_real_one_is():
    import re

    from app.safety_controller import PROTECTED_CONTEXT_PATTERN, _page_is_clear

    pattern = re.compile(PROTECTED_CONTEXT_PATTERN, re.IGNORECASE)
    notice = "Practice page. No login, no captcha, no cookie banner."
    assert pattern.search(notice) is None
    assert pattern.search("Type the captcha")
    assert pattern.search("Enter CAPTCHA")
    clear, reason = _page_is_clear({
        "read": True,
        "protected": False,
        "sensitive_inputs": False,
        "final": False,
        "page_text": notice,
    })
    assert clear is True
    assert reason == "allowed"
    # Text alone is not a challenge; an empty captcha control is.
    text_only, text_why = _page_is_clear({
        "read": True,
        "protected": True,
        "sensitive_inputs": False,
        "final": False,
        "has_captcha_control": False,
        "has_otp_control": False,
        "page_text": "Type the captcha before continuing",
    })
    assert text_only is True
    assert text_why == "allowed"
    blocked, why = _page_is_clear({
        "read": True,
        "protected": True,
        "sensitive_inputs": True,
        "final": False,
        "has_captcha_control": True,
        "has_unfilled_captcha": True,
        "has_otp_control": False,
        "page_text": "Type the captcha before continuing",
    })
    assert blocked is False
    assert why == "user_handoff_protected_page"
    still_blocked, still_why = _page_is_clear({
        "read": True,
        "protected": False,
        "sensitive_inputs": True,
        "final": False,
        "page_text": notice,
    })
    assert still_blocked is False
    assert still_why == "user_handoff_protected_page"


def test_a_fee_payments_menu_is_not_a_payment_step_but_real_payment_text_is():
    import re

    from app.safety_controller import FINAL_CUE_PATTERN, _page_is_clear

    cues = re.compile(FINAL_CUE_PATTERN, re.IGNORECASE)
    menu = (
        "TRANSPORT DEPARTMENT, GOVERNMENT OF UTTAR PRADESH "
        "Learner Licence Driving Licence Appointments Upload Document "
        "Fee Payments Others Application Status Apply for Learner Licence"
    )
    assert cues.search(menu) is None
    clear, reason = _page_is_clear({
        "read": True,
        "protected": False,
        "sensitive_inputs": False,
        "final": False,
        "page_text": menu,
    })
    assert clear is True
    assert reason == "allowed"

    payment_page = "Make payment of the licence fee before the licence is issued."
    assert cues.search(payment_page)
    blocked, why = _page_is_clear({
        "read": True,
        "protected": False,
        "sensitive_inputs": False,
        "final": False,
        "page_text": payment_page,
    })
    assert blocked is False
    assert why == "user_handoff_possible_final_step"

    review = "Final review of your application before you continue."
    assert cues.search(review)
    review_blocked, review_why = _page_is_clear({
        "read": True,
        "protected": False,
        "sensitive_inputs": False,
        "final": False,
        "page_text": review,
    })
    assert review_blocked is False
    assert review_why == "user_handoff_possible_final_step"

    declaration = "I hereby declare that the information is true."
    assert cues.search(declaration)
    declared, declared_why = _page_is_clear({
        "read": True,
        "protected": False,
        "sensitive_inputs": False,
        "final": False,
        "page_text": declaration,
    })
    assert declared is False
    assert declared_why == "user_handoff_possible_final_step"


def test_a_numbered_stage_fee_payment_is_not_an_active_payment_step():
    from app.safety_controller import _has_active_final_cue, _page_is_clear

    roadmap = (
        "Instructions for Application Submission Following are the stages "
        "1. FILL APPLICATION DETAILS LL 2. UPLOAD DOCUMENTS "
        "3. UPLOAD PHOTO AND SIGNATURE 4. FEE PAYMENT "
        "5. VERIFY THE PAYMENT STATUS 6. PRINT THE RECEIPT 7. LL SLOT BOOK"
    )
    assert _has_active_final_cue(roadmap) is False
    clear, reason = _page_is_clear({
        "read": True,
        "protected": False,
        "sensitive_inputs": False,
        "final": True,
        "page_text": roadmap,
    })
    assert clear is True
    assert reason == "allowed"

    active = "Make payment of the licence fee before the licence is issued."
    assert _has_active_final_cue(active) is True
    blocked, why = _page_is_clear({
        "read": True,
        "protected": False,
        "sensitive_inputs": False,
        "final": True,
        "page_text": active,
    })
    assert blocked is False
    assert why == "user_handoff_possible_final_step"


def test_edge_ignores_stage_list_fee_payment_but_stops_on_make_payment(tmp_path):
    roadmap = tmp_path / "stages.html"
    roadmap.write_text(
        """<!DOCTYPE html><body>
        <h1>Instructions for Application Submission</h1>
        <p>Following are the stages of application for applying learners licence
        1. FILL APPLICATION DETAILS LL 2. UPLOAD DOCUMENTS
        3. UPLOAD PHOTO AND SIGNATURE 4. FEE PAYMENT
        5. VERIFY THE PAYMENT STATUS 6. PRINT THE RECEIPT 7. LL SLOT BOOK</p>
        <button type="button">Continue</button>
        <label for="name">Name of the Applicant</label>
        <input id="name">
        </body>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(roadmap.as_uri())
        brief = browser._page_brief(browser._page)
        assert brief.get("protected") is False
        assert brief.get("protected_reason") == ""
    finally:
        browser.close()


def test_edge_does_not_treat_a_fee_payments_menu_as_a_payment_step(tmp_path):
    page = tmp_path / "sarathi-menu.html"
    page.write_text(
        """<!DOCTYPE html><body>
        <nav>Learner Licence | Driving Licence | Upload Document | Fee Payments | Others</nav>
        <h1>TRANSPORT DEPARTMENT, GOVERNMENT OF UTTAR PRADESH</h1>
        <a href="learner.html">Apply for Learner Licence</a>
        <label for="name">Name of the Applicant</label>
        <input id="name">
        </body>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        brief = browser._page_brief(browser._page)
        assert brief.get("protected") is False
        assert brief.get("protected_reason") == ""
        evidence = browser._page_evidence(browser._page)
        assert evidence.get("final") is False
    finally:
        browser.close()


def test_edge_hands_off_on_a_real_payment_step_page(tmp_path):
    page = tmp_path / "pay.html"
    page.write_text(
        """<!DOCTYPE html><body>
        <h1>Licence fee</h1>
        <p>Make payment for this application before the licence is issued.</p>
        <button type="button">Continue</button>
        </body>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        brief = browser._page_brief(browser._page)
        assert brief.get("protected") is True
        assert brief.get("protected_reason") == "user_handoff_possible_final_step"
        evidence = browser._page_evidence(browser._page)
        assert evidence.get("final") is True
    finally:
        browser.close()


def test_edge_does_not_protect_a_page_that_only_says_there_is_no_captcha(tmp_path):
    page = tmp_path / "practice-notice.html"
    page.write_text(
        "<!DOCTYPE html><body><p>Practice page. No login, no captcha, no cookie banner.</p>"
        "<label for='first'>First name</label><input id='first'></body>",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        brief = browser._page_brief(browser._page)
        assert brief["protected"] is False
    finally:
        browser.close()


def test_edge_still_protects_a_page_that_asks_for_a_captcha(tmp_path):
    page = tmp_path / "captcha-request.html"
    page.write_text(
        "<!DOCTYPE html><body><p>Type the captcha</p>"
        "<label for='captcha'>Captcha</label><input id='captcha' aria-label='Captcha'>"
        "<label for='first'>First name</label><input id='first'></body>",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        brief = browser._page_brief(browser._page)
        assert brief["protected"] is True
        assert brief["otp"] is True
        assert brief["protected_reason"] == "user_handoff_protected_page"
    finally:
        browser.close()


def test_otp_mention_without_control_is_not_protected(tmp_path):
    page = tmp_path / "otp-mention.html"
    page.write_text(
        "<!DOCTYPE html><body>"
        "<p>OTP was verified earlier. Continue with your application details.</p>"
        "<label for='name'>Full name</label><input id='name'>"
        "</body>",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        brief = browser._page_brief(browser._page)
        evidence = browser._page_evidence(browser._page)
        assert evidence.get("has_otp_control") is False
        assert browser._asks_for_otp_or_captcha(browser._page) is False
        assert brief.get("otp") is False
        assert brief.get("protected") is False
    finally:
        browser.close()
