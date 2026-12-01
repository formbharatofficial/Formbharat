"""Captions that sit beside a control, not on a label element."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.browser import BrowserSession
from app.field_understanding import understand_field
from app.fill_engine import fill_form
from app.form_reader import FormReader
from app.profile_matcher import match_profile_to_fields


def _by_name(html):
    return {field["name"]: field for field in FormReader().read(html) if field.get("name")}


def test_preceding_cell_names_the_input():
    fields = _by_name("""
    <form><table><tr>
      <td>Hall ticket</td><td><input name="ticket"></td>
    </tr></table></form>
    """)
    assert fields["ticket"]["label"] == "Hall ticket"
    assert fields["ticket"]["name"] == "ticket"


def test_one_row_keeps_distinct_captions():
    fields = _by_name("""
    <form><table><tr>
      <td>First name</td><td><input name="first"></td>
      <td>Last name</td><td><input name="last"></td>
    </tr></table></form>
    """)
    assert fields["first"]["label"] == "First name"
    assert fields["last"]["label"] == "Last name"


def test_preceding_cell_names_a_dropdown():
    fields = _by_name("""
    <form><table><tr>
      <td>District</td>
      <td><select name="district"><option>One</option><option>Two</option></select></td>
    </tr></table></form>
    """)
    assert fields["district"]["label"] == "District"
    assert [item["label"] for item in fields["district"]["options"]] == ["One", "Two"]


def test_radio_question_stays_with_its_choices():
    fields = FormReader().read("""
    <form><table><tr>
      <td>Gender</td>
      <td>
        <input type="radio" name="gender" value="f"> Female
        <input type="radio" name="gender" value="m"> Male
      </td>
    </tr></table></form>
    """)
    assert len(fields) == 1
    assert fields[0]["label"] == "Gender"
    assert {item["label"] for item in fields[0]["options"]} == {"Female", "Male"}


def test_an_existing_label_wins_over_the_cell():
    fields = _by_name("""
    <form><table><tr>
      <td>Town</td>
      <td><label for="city">City</label><input id="city" name="place"></td>
    </tr></table></form>
    """)
    assert fields["place"]["label"] == "City"


def test_ambiguous_row_is_not_named():
    fields = _by_name("""
    <form><table><tr>
      <td>Name and age</td>
      <td><input name="left"><input name="right"></td>
    </tr></table></form>
    """)
    assert fields["left"]["label"] == ""
    assert fields["right"]["label"] == ""


def test_a_readonly_counter_does_not_take_the_caption():
    fields = _by_name("""
    <form><table>
      <tr><td>Address</td><td>
        <textarea name="address"></textarea>
        <input name="address_count" readonly>
      </td></tr>
      <tr><td>Description</td><td>
        <textarea name="description"></textarea>
        <input name="description_count" readonly>
      </td></tr>
      <tr><td>Officer Name</td><td><input name="officer"></td></tr>
    </table></form>
    """)
    assert fields["address"]["label"] == "Address"
    assert fields["address_count"]["label"] == ""
    assert fields["description"]["label"] == "Description"
    assert fields["description_count"]["label"] == ""
    officer = understand_field(fields["officer"], profile={"name": "Asha Rani"})
    assert officer["profile_key"] != "name"


def test_same_caption_in_two_sections_stays_distinct():
    fields = _by_name("""
    <form>
      <h2>Residence</h2>
      <table><tr><td>Address</td><td><textarea name="home"></textarea></td></tr></table>
      <h2>Office</h2>
      <table><tr><td>Address</td><td><textarea name="work"></textarea></td></tr></table>
      <h2>Applicant</h2>
      <table>
        <tr><td>Aadhaar name</td><td><input name="own_name"></td></tr>
        <tr><td>Aadhaar number</td><td><input name="own_number"></td></tr>
      </table>
      <h2>Representative</h2>
      <table><tr><td>Aadhaar name</td><td><input name="rep_name"></td></tr></table>
    </form>
    """)
    assert fields["home"]["label"] == "Address"
    assert fields["home"]["legend"] == "Residence"
    assert fields["work"]["label"] == "Address"
    assert fields["work"]["legend"] == "Office"
    profile = {"name": "Asha Rani", "aadhaar_number": "123412341234", "address": "12 Lake Road"}
    assert understand_field(fields["own_name"], profile=profile)["profile_key"] == ""
    assert understand_field(fields["own_number"], profile=profile)["profile_key"] == "aadhaar_number"
    assert understand_field(fields["rep_name"], profile=profile)["ambiguous"] is True
    matched = match_profile_to_fields(
        [fields["home"], fields["work"]],
        profile,
    )
    assert all(item["matched"] is not True for item in matched)


def test_otp_password_and_final_submit_stay_blocked():
    html = """
    <form>
      <table>
        <tr><td>OTP</td><td><input name="code"></td></tr>
        <tr><td>Password</td><td><input type="password" name="secret"></td></tr>
      </table>
      <button type="submit">Final Submit</button>
    </form>
    """
    fields = _by_name(html)
    assert fields["code"]["label"] == "OTP"
    assert understand_field(fields["code"])["profile_key"] == ""
    matched = match_profile_to_fields(list(fields.values()), {"name": "Asha"})
    assert all(item["matched"] is not True for item in matched)
    filled = fill_form(html, matched)
    assert filled["filled_count"] == 0
    assert "secret" not in filled["html"] or 'type="password"' in filled["html"]
    structure = FormReader().read_structure(html)
    assert structure["forms"][0]["user_controls"][0]["label"] == "Final Submit"
    assert all(field["type"] != "submit" for field in structure["forms"][0]["fields"])


def _serve(page):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return f"http://127.0.0.1:{server.server_port}/", server, thread


def test_live_brief_uses_the_table_caption():
    page = """<!DOCTYPE html><html><body>
    <h2>Residence</h2>
    <table><tr><td>Address</td><td><textarea name="home" style="width:200px;height:40px"></textarea></td></tr></table>
    <table><tr>
      <td>First name</td><td><input name="given0" style="width:120px;height:28px"></td>
      <td>Last name</td><td><input name="family0" style="width:120px;height:28px"></td>
    </tr></table>
    <table><tr><td>Name and age</td><td>
      <input name="left" style="width:80px;height:28px">
      <input name="right" style="width:80px;height:28px">
    </td></tr></table>
    </body></html>"""
    base, server, thread = _serve(page)
    session = BrowserSession()
    try:
        session.open(base)
        labels = [item.get("label") for item in session._page_brief(session._page).get("controls") or []]
        assert "Address" in labels
        assert "First name" in labels
        assert "Last name" in labels
        assert "given0" not in labels
        assert "Name and age" not in labels
        assert session._submission_blocked is False
    finally:
        session.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
