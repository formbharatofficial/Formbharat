"""Generic form understanding. No government site and no site-specific script."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.browser import BrowserSession
from app.character_groups import collapse_character_cells
from app.field_understanding import understand_field
from app.fill_engine import fill_form
from app.form_reader import FormReader
from app.form_workflow import plan_page
from app.profile_matcher import match_profile_to_fields


def _cells(legend, caption, stem, count):
    boxes = []
    for index in range(count):
        boxes.append(
            f'<input id="{stem}{index}" name="{stem}{index}" maxlength="1" '
            f'aria-label="{caption}" style="width:24px;height:28px">'
        )
    return f"<fieldset><legend>{legend}</legend>{''.join(boxes)}</fieldset>"


def _page():
    return f"""<!DOCTYPE html>
<html><body>
<h1>Synthetic application</h1>
{_cells("Applicant", "First Name", "given", 8)}
{_cells("Identity", "Name as per Aadhaar", "docname", 12)}
{_cells("Identity", "Aadhaar Number", "docnum", 12)}
<fieldset><legend>Residence</legend>
<label for="home">Address</label>
<textarea id="home" name="home" style="width:240px;height:48px"></textarea>
</fieldset>
<fieldset><legend>Office</legend>
<label for="work">Address</label>
<textarea id="work" name="work" style="width:240px;height:48px"></textarea>
</fieldset>
{_cells("Contact", "Country Code", "cc", 4)}
{_cells("Contact", "Mobile Number", "mob", 10)}
<label for="mail">Email</label>
<input id="mail" name="mail" type="email" style="width:240px;height:28px">
<label for="born">Date of Birth</label>
<input id="born" name="born" style="width:240px;height:28px">
{_cells("Code", "Area Code", "area", 3)}
{_cells("Code", "Range Code", "range", 3)}
{_cells("Representative", "First Name", "rep", 8)}
<fieldset><legend>Gender</legend>
<label for="female">Female</label>
<input id="female" name="gender" type="radio" value="Female" style="width:24px;height:24px">
<label for="male">Male</label>
<input id="male" name="gender" type="radio" value="Male" style="width:24px;height:24px">
</fieldset>
<fieldset><legend>Income</legend>
<label for="salary">Salary</label>
<input id="salary" name="income" type="checkbox" value="Salary" style="width:24px;height:24px">
</fieldset>
<label for="proof">Identity document</label>
<input id="proof" name="proof" type="file" style="width:240px;height:28px">
<button type="button" id="next" style="width:120px;height:32px">Continue</button>
</body></html>
"""


PROFILE = {
    "name": "Asha Rani Singh",
    "aadhaar_name": "Asha Rani",
    "aadhaar_number": "123412341234",
    "address": "12 Lake Road",
    "residence_address": "Synthetic Lane",
    "mobile": "6000000099",
    "mobile_country_code": "91",
    "email": "synthetic-profile@example.com",
    "dob": "2000-01-01",
    "gender": "Female",
}


def _values(html, stem, count):
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    return [str((soup.find(id=f"{stem}{index}") or {}).get("value") or "") for index in range(count)]


def test_character_cells_collapse_only_when_the_caption_agrees():
    shared = [
        {"type": "text", "maxlength": "1", "aria_label": "First Name", "legend": "Applicant", "id": "a0", "name": "a0"},
        {"type": "text", "maxlength": "1", "aria_label": "First Name", "legend": "Applicant", "id": "a1", "name": "a1"},
        {"type": "text", "maxlength": "1", "aria_label": "Area Code", "legend": "Code", "id": "c0", "name": "c0"},
        {"type": "text", "maxlength": "1", "aria_label": "Area Code", "legend": "Code", "id": "c1", "name": "c1"},
        {"type": "text", "maxlength": "1", "aria_label": "Range Code", "legend": "Code", "id": "r0", "name": "r0"},
        {"type": "text", "maxlength": "1", "aria_label": "Range Code", "legend": "Code", "id": "r1", "name": "r1"},
        {"type": "text", "maxlength": "2", "label": "Town", "id": "town", "name": "town"},
    ]
    grouped = collapse_character_cells(shared)

    assert [field["label"] for field in grouped] == [
        "Applicant First Name", "Area Code", "Range Code", "Town",
    ]
    assert grouped[0]["cell_count"] == 2
    assert grouped[1]["cell_count"] == 2
    assert "cells" not in grouped[3]


def test_unchecked_radio_group_is_not_treated_as_already_filled():
    grouped = collapse_character_cells([
        {
            "type": "radio",
            "name": "gender",
            "legend": "Gender",
            "label": "Female",
            "id": "female",
            "value": "Female",
            "checked": False,
        },
        {
            "type": "radio",
            "name": "gender",
            "legend": "Gender",
            "label": "Male",
            "id": "male",
            "value": "Male",
            "checked": False,
        },
    ])

    assert len(grouped) == 1
    assert grouped[0]["label"] == "Gender"
    assert grouped[0]["value"] == ""
    assert grouped[0]["kind"] == "radio"
    assert [item["label"] for item in grouped[0]["options"]] == ["Female", "Male"]


def test_similar_facts_stay_separate_and_missing_facts_are_not_invented():
    name = understand_field(
        {"label": "Name as per Aadhaar"},
        profile={"aadhaar_number": "123412341234"},
    )
    number = understand_field(
        {"label": "Aadhaar Number"},
        profile={"aadhaar_number": "123412341234", "aadhaar_name": "Asha Rani"},
    )
    office = understand_field({"label": "Office Address", "legend": "Office"}, profile=PROFILE)
    country = understand_field({"label": "Country Code"}, profile={"mobile": "6000000099"})
    representative = understand_field(
        {"label": "Representative First Name"},
        profile=PROFILE,
    )

    assert name["profile_key"] == ""
    assert "number" in name["reason"]
    assert number["profile_key"] == "aadhaar_number"
    assert office["profile_key"] == ""
    assert country["profile_key"] == ""
    assert representative["ambiguous"] is True
    assert representative["profile_key"] == ""


def test_html_fill_writes_one_character_per_cell_and_skips_unclear_groups():
    fields = FormReader().read(_page())
    labels = [field["label"] for field in fields]
    assert "Applicant First Name" in labels
    assert "Representative First Name" in labels
    assert labels.count("Applicant First Name") == 1

    matched = match_profile_to_fields(fields, PROFILE)
    result = fill_form(_page(), matched)
    html = result["html"]

    assert _values(html, "given", 8) == ["A", "s", "h", "a", "", "", "", ""]
    assert _values(html, "docname", 12)[:8] == list("AshaRani")
    assert _values(html, "docnum", 12) == list("123412341234")
    assert _values(html, "cc", 4)[:2] == ["9", "1"]
    assert _values(html, "mob", 10) == list("6000000099")
    assert _values(html, "rep", 8) == [""] * 8
    assert _values(html, "area", 3) == ["", "", ""]
    assert 'id="work"' in html and 'id="work" value=' not in html
    assert "Synthetic Lane" in html
    assert "12 Lake Road" not in html
    assert 'id="salary" checked' not in html
    assert 'id="female" checked' not in html
    assert 'id="proof"' in html
    assert 'id="proof" value=' not in html

    short = """
    <fieldset><legend>Applicant</legend>
    <input id="n0" name="n0" maxlength="1" aria-label="First Name">
    <input id="n1" name="n1" maxlength="1" aria-label="First Name">
    </fieldset>
    """
    short_fields = match_profile_to_fields(FormReader().read(short), PROFILE)
    short_html = fill_form(short, short_fields)["html"]
    assert _values(short_html, "n", 2) == ["", ""]


def test_ordinary_input_still_receives_the_whole_saved_value():
    html = '<label for="mail">Email</label><input id="mail" name="mail" type="email">'
    matched = match_profile_to_fields(FormReader().read(html), PROFILE)
    filled = fill_form(html, matched)["html"]
    assert 'value="synthetic-profile@example.com"' in filled


def test_plan_asks_instead_of_copying_the_applicant_or_the_only_address():
    fields = FormReader().read(_page())
    shared_address = dict(PROFILE)
    shared_address.pop("residence_address")
    plan = plan_page({"url": "http://127.0.0.1/form", "fields": fields, "evidence": {"read": True}}, shared_address)
    targets = [item["target"] for item in plan["fills"]]
    asked = " ".join(item["en"] for item in plan["questions"])

    assert "Residence Address" not in targets
    assert "Office Address" not in targets
    assert "Representative First Name" not in targets
    assert "Area Code" in asked or "Range Code" in asked
    assert plan["advance"] is None
    assert plan["stop"] == "need_answer"


def _serve(pages):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            body = pages.get(self.path.split("?")[0], "<p>missing</p>").encode("utf-8")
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


def _no_model(_prompt):
    return {"available": False, "reason": "model_not_called"}


def test_edge_fills_character_cells_and_stops_before_the_challenge():
    challenge = """<!DOCTYPE html>
<html><body>
<h1>Check</h1>
<p>Enter the OTP</p>
<label for="otp">One time password</label>
<input id="otp" name="otp" style="width:160px;height:28px">
<button type="submit" style="width:160px;height:32px">Final Submit</button>
</body></html>
"""
    base, requests, stop = _serve({"/": _page(), "/check": challenge})
    browser = BrowserSession()
    try:
        browser.open(base + "/")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        values = browser._page.evaluate(
            """() => ({
                given: ["given0","given1","given2","given3","given4"].map((id) => document.getElementById(id).value),
                docnum: Array.from({length: 12}, (_, i) => document.getElementById("docnum" + i).value).join(""),
                docname: Array.from({length: 12}, (_, i) => document.getElementById("docname" + i).value).join(""),
                home: document.getElementById("home").value,
                work: document.getElementById("work").value,
                rep: document.getElementById("rep0").value,
                area: document.getElementById("area0").value,
                cc: ["cc0","cc1","cc2"].map((id) => document.getElementById(id).value),
                mob: Array.from({length: 10}, (_, i) => document.getElementById("mob" + i).value).join(""),
                mail: document.getElementById("mail").value,
                female: document.getElementById("female").checked,
                salary: document.getElementById("salary").checked,
                proof: document.getElementById("proof").value
            })"""
        )
        assert values["given"] == ["A", "s", "h", "a", ""]
        assert values["docnum"] == "123412341234"
        assert values["docname"].startswith("AshaRani")
        assert values["home"] == "Synthetic Lane"
        assert values["work"] == ""
        assert values["rep"] == ""
        assert values["area"] == ""
        assert values["cc"] == ["9", "1", ""]
        assert values["mob"] == "6000000099"
        assert values["mail"] == "synthetic-profile@example.com"
        assert values["female"] is True
        assert values["salary"] is False
        assert values["proof"] == ""
        assert browser._page.url.startswith(base)
        assert "/check" not in browser._page.url
        assert not any(method == "POST" for method, _path in requests)

        browser.open(base + "/check")
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        assert browser._actor == "human"
        assert browser._handoff_required is True
        assert browser._page.locator("#otp").input_value() == ""
        assert not any(method == "POST" for method, _path in requests)
    finally:
        browser.close()
        stop()
