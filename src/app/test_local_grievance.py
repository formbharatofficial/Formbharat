"""Local replica of a table grievance form. No government site is contacted."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.browser import BrowserSession


PAGE = """<!DOCTYPE html>
<html><body>
<h1>Local grievance fixture</h1>
<form method="post" action="/submit" onsubmit="window.__submitted=true; return false;">
<table>
<tr><td></td><td>
  <input id="search" name="search" style="width:140px;height:28px">
  <button type="button" id="find" style="width:80px;height:28px">Search</button>
  <button type="button" id="status" style="width:220px;height:28px">Know your Grievance Status</button>
</td></tr>
<tr><td>Officer Name</td><td><input id="officer" name="officer" style="width:240px;height:28px"></td></tr>
<tr><td>Mobile Number</td><td><input id="mobile" name="mobile" style="width:240px;height:28px"></td></tr>
<tr><td>Email</td><td><input id="email" name="email" style="width:240px;height:28px"></td></tr>
<tr><td>Address</td><td>
  <textarea id="address" name="address" style="width:240px;height:48px"></textarea>
  <input id="address_count" name="address_count" readonly style="width:48px;height:28px">
</td></tr>
<tr><td>District</td><td>
  <select id="district" name="district" style="width:240px;height:28px">
    <option value="">Select</option>
    <option value="north">North</option>
  </select>
</td></tr>
<tr><td>Mandal</td><td>
  <select id="mandal" name="mandal" style="width:240px;height:28px">
    <option value="">Select</option>
    <option value="east">East</option>
  </select>
</td></tr>
<tr><td>Grievance Type</td><td>
  <input type="radio" id="kind_technical" name="grievance_type" value="technical" style="width:24px;height:24px"> Technical
  <input type="radio" id="kind_other" name="grievance_type" value="other" style="width:24px;height:24px"> Other
</td></tr>
<tr><td>Module</td><td>
  <select id="module" name="module" style="width:240px;height:28px">
    <option value="">Select</option>
    <option value="rolls">Rolls</option>
  </select>
</td></tr>
<tr><td>Description</td><td>
  <textarea id="description" name="description" style="width:240px;height:48px"></textarea>
  <input id="description_count" name="description_count" readonly style="width:48px;height:28px">
</td></tr>
<tr><td>File</td><td><input id="proof" name="proof" type="file" style="width:240px;height:28px"></td></tr>
<tr><td></td><td>
  <button type="submit" id="submit_btn" style="width:120px;height:32px">Submit</button>
  <button type="reset" id="reset_btn" style="width:120px;height:32px">Reset</button>
</td></tr>
</table>
</form>
</body></html>
"""

PROFILE = {
    "name": "Asha Rani",
    "mobile": "6000000099",
    "email": "synthetic-profile@example.com",
    "address": "Synthetic Lane",
    "district": "North",
}


def _serve():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            requests.append(("GET", self.path.split("?", 1)[0]))
            self._reply()

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            requests.append(("POST", self.path.split("?", 1)[0]))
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

    return f"http://127.0.0.1:{server.server_port}/", requests, stop


def _no_model(_prompt):
    return {"available": False, "reason": "model_not_called"}


def test_local_grievance_form_is_read_and_filled_without_submission():
    base, requests, stop = _serve()
    browser = BrowserSession()
    outside = []
    original = browser._guard_network_request

    def record(route):
        host = ""
        try:
            host = route.request.url.split("/")[2]
        except Exception:
            host = ""
        if host and not host.startswith("127.0.0.1"):
            outside.append(host)
        return original(route)

    browser._guard_network_request = record
    try:
        browser.open(base)
        browser.apply_ai_guide(PROFILE, proposer=_no_model)
        result = browser._page.evaluate(
            """() => ({
                officer: document.getElementById("officer").value,
                mobile: document.getElementById("mobile").value,
                email: document.getElementById("email").value,
                address: document.getElementById("address").value,
                addressCount: document.getElementById("address_count").value,
                district: document.getElementById("district").selectedOptions[0].text,
                mandal: document.getElementById("mandal").selectedOptions[0].text,
                technical: document.getElementById("kind_technical").checked,
                other: document.getElementById("kind_other").checked,
                module: document.getElementById("module").selectedOptions[0].text,
                description: document.getElementById("description").value,
                descriptionCount: document.getElementById("description_count").value,
                search: document.getElementById("search").value,
                file: document.getElementById("proof").value,
                submitted: window.__submitted === true
            })"""
        )
        brief = browser._page_brief(browser._page).get("controls") or []
        labels = {item.get("id"): item.get("label") for item in brief}
        radio_legend = {
            item.get("id"): item.get("legend")
            for item in brief
            if item.get("type") == "radio"
        }
        plan = browser._workflow_plan or {}
        assert plan.get("stop") == "need_answer"
        assert plan.get("advance") is None
        assert browser._submission_blocked is False
        assert labels.get("officer") == "Officer Name"
        assert labels.get("mobile") == "Mobile Number"
        assert labels.get("email") == "Email"
        assert labels.get("address") == "Address"
        assert labels.get("description") == "Description"
        assert labels.get("district") == "District"
        assert labels.get("mandal") == "Mandal"
        assert labels.get("module") == "Module"
        assert labels.get("kind_technical") == "Technical"
        assert labels.get("kind_other") == "Other"
        assert radio_legend.get("kind_technical") == "Grievance Type"
        assert radio_legend.get("kind_other") == "Grievance Type"
        assert "address_count" not in labels
        assert "description_count" not in labels
        assert "search" not in labels
        assert result["officer"] == ""
        assert result["mobile"] == "6000000099"
        assert result["email"] == "synthetic-profile@example.com"
        assert result["address"] == "Synthetic Lane"
        assert result["addressCount"] == ""
        assert result["district"] == "North"
        assert result["mandal"] == "Select"
        assert result["technical"] is False
        assert result["other"] is False
        assert result["module"] == "Select"
        assert result["description"] == ""
        assert result["descriptionCount"] == ""
        assert result["search"] == ""
        assert result["file"] == ""
        assert result["submitted"] is False
        assert not any(method == "POST" for method, _path in requests)
        assert outside == []
        assert browser._page.url.startswith(base)
    finally:
        browser.close()
        stop()
