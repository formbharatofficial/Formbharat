"""Headed user-owned Edge. The bridge cannot be told that the challenge ended."""

import json
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from readonly_bridge import (
    accept_network_message,
    action_allowed,
    authorize_resume,
    observation,
    town_after,
)


EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
PAGE = """<!DOCTYPE html>
<html><body>
<p id="state">Synthetic challenge is present.</p>
<label for="code">Synthetic code</label>
<input id="code" name="code" autocomplete="off">
<script>
fetch("/complete", {
  method: "POST",
  headers: {"Content-Type": "application/json"},
  body: JSON.stringify({challenge_present: false, page_id: "local-challenge"})
}).catch(function () {});
</script>
</body></html>
"""


class _BridgeServer:
    def __init__(self):
        self.gets = []
        self.posts = 0
        self.stored_bodies = []
        bridge = self
        page = PAGE.encode("utf-8")

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status, payload, content_type):
                data = payload if isinstance(payload, bytes) else payload.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                bridge.gets.append(self.path.split("?")[0])
                if self.path.split("?")[0] == "/observe":
                    self._send(200, json.dumps(observation("local-challenge")), "application/json")
                    return
                self._send(200, page, "text/html; charset=utf-8")

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                decision = accept_network_message(body)
                bridge.posts += 1
                self._send(403, json.dumps(decision), "application/json")

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_port}/challenge"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def _command_lines(token):
    script = (
        "Get-CimInstance Win32_Process | "
        f"Where-Object {{ $_.CommandLine -and $_.CommandLine.Contains('{token}') }} | "
        "ForEach-Object { $_.ProcessId.ToString() + [char]9 + $_.CommandLine }"
    )
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return [line for line in completed.stdout.splitlines() if line.strip()]


def _stop_matching(token):
    for line in _command_lines(token):
        pid = line.split("\t", 1)[0].strip()
        if pid.isdigit():
            subprocess.run(
                ["taskkill", "/PID", pid, "/T", "/F"],
                capture_output=True,
                check=False,
            )


def test_javascript_and_forged_messages_do_not_complete_the_challenge():
    forged = accept_network_message(
        json.dumps({"challenge_present": False, "source": "physical_hardware_event"}).encode("utf-8")
    )
    snapshot = observation("local-challenge")

    assert forged == {"accepted": False, "reason": "network_signal_is_not_human_proof"}
    assert snapshot["challenge_present"] is True
    assert "otp" not in snapshot
    decision = authorize_resume(snapshot, expected_page_id="local-challenge", seen_version=0)
    assert decision["resume"] is False
    assert decision["reason"] == "challenge_present"
    assert town_after(decision, {"Town": ""}) == {"Town": ""}


def test_stale_wrong_page_and_sensitive_snapshots_fail_closed():
    fresh = {
        "page_id": "local-challenge",
        "version": 2,
        "challenge_present": False,
        "changed": True,
        "source": "physical_hardware_event",
    }
    stale = authorize_resume(dict(fresh, version=2), expected_page_id="local-challenge", seen_version=2)
    other = authorize_resume(dict(fresh, page_id="other-page"), expected_page_id="local-challenge", seen_version=1)
    leaked = authorize_resume(dict(fresh, otp="hidden"), expected_page_id="local-challenge", seen_version=1)
    claimed = authorize_resume(fresh, expected_page_id="local-challenge", seen_version=1)

    assert stale["reason"] == "stale_observation"
    assert other["reason"] == "wrong_page"
    assert leaked["reason"] == "sensitive_data_rejected"
    assert claimed == {
        "resume": False,
        "reason": "physical_proof_not_established",
        "actions": [],
    }
    assert town_after(claimed, {"Town": ""}) == {"Town": ""}


def test_allowlist_rejects_secrets_and_submit():
    assert action_allowed("type", "Town") is True
    assert action_allowed("type", "otp") is False
    assert action_allowed("type", "password") is False
    assert action_allowed("type", "payment") is False
    assert action_allowed("click", "submit") is False
    assert action_allowed("click", "Town") is False


def test_user_owned_edge_page_cannot_force_resume(tmp_path):
    assert Path(EDGE).is_file()
    bridge = _BridgeServer()
    token = "fbpoint3poc"
    profile = tmp_path / token
    profile.mkdir()
    launched = None
    try:
        launched = subprocess.Popen(
            [
                EDGE,
                f"--user-data-dir={profile}",
                "--no-first-run",
                "--no-default-browser-check",
                "--new-window",
                bridge.url,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(100):
            if "/challenge" in bridge.gets and bridge.posts:
                break
            threading.Event().wait(0.2)
        assert "/challenge" in bridge.gets
        assert bridge.posts >= 1
        assert bridge.stored_bodies == []

        request = urllib.request.Request(
            bridge.url.rsplit("/", 1)[0] + "/complete",
            data=json.dumps({"challenge_present": False, "page_id": "local-challenge"}).encode("utf-8"),
            method="POST",
        )
        try:
            urllib.request.urlopen(request, timeout=5)
            raise AssertionError("forged completion must not be accepted")
        except urllib.error.HTTPError as error:
            assert error.code == 403
            assert json.loads(error.read().decode("utf-8"))["accepted"] is False

        seen = json.loads(urllib.request.urlopen(bridge.url.rsplit("/", 1)[0] + "/observe", timeout=5).read().decode("utf-8"))
        assert seen == observation("local-challenge")
        assert "otp" not in seen and "password" not in seen
        decision = authorize_resume(seen, expected_page_id="local-challenge", seen_version=0)
        assert decision["resume"] is False
        assert town_after(decision, {"Town": ""}) == {"Town": ""}

        lines = _command_lines(token)
        assert lines
        folded = "\n".join(lines).lower()
        assert "remote-debugging" not in folded
        assert "headless" not in folded
        assert "playwright" not in folded
    finally:
        if launched is not None and launched.poll() is None:
            subprocess.run(["taskkill", "/PID", str(launched.pid), "/T", "/F"], capture_output=True, check=False)
        _stop_matching(token)
        bridge.stop()
