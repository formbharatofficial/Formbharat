"""The generic filler maps any form. A second visit uses the saved mapping."""

import json
import os

from app.agent_loop import run_cycle
from app.generic_filler import filler_model_name, planner_model_name
from app.model_provider import GeminiModelProvider
from app.safety_controller import classify_action
from app.site_knowledge import clear_site
from app.test_ll_application_captcha import _LL_FORM


_PROFILE = {
    "name": "Asha Devi",
    "dob": "1990-01-15",
    "district": "Lucknow",
    "address": "12, Civil Lines",
    "email": "asha@example.test",
    "vehicle": "Motor Car",
}

_RULES = (
    ("sub district", "district"),
    ("class of vehicle", "vehicle"),
    ("first name", "name"),
    ("last name", "name"),
    ("full name", "name"),
    ("date of birth", "dob"),
    ("district", "district"),
    ("village", "district"),
    ("email", "email"),
    ("house", "address"),
    ("street", "address"),
)


class _FakeModel:
    def __init__(self):
        self.calls = 0
        self.prompts = []

    def available(self):
        return True

    def complete(self, prompt, model=None, timeout=20):
        self.calls += 1
        self.prompts.append(prompt)
        start = prompt.find("Fields:\n")
        end = prompt.find("\nAllowed keys:")
        cards = json.loads(prompt[start + len("Fields:\n"):end])
        mapped = []
        for card in cards:
            label = str(card.get("label") or "").casefold()
            key = "person"
            if any(word in label for word in ("captcha", "declar", "organ", "submit", "otp")):
                key = "person"
            else:
                for needle, profile_key in _RULES:
                    if needle in label:
                        key = profile_key
                        break
            mapped.append({"ref": card.get("ref"), "profile_key": key})
        return json.dumps(mapped)


def _ll_html():
    html = _LL_FORM.replace(
        '<label>Name <input id="fname" name="fname"></label>',
        "<label>First Name <input id=\"given\" name=\"given\"></label>\n"
        "<label>Last Name <input id=\"surname\" name=\"surname\"></label>",
    ).replace(
        '<label>Date of Birth <input id="dateOfBirth" name="dateOfBirth"></label>',
        '<label>Date of Birth <input id="dateOfBirth" name="dateOfBirth" placeholder="DD-MM-YYYY"></label>',
    )
    html = html.replace(
        """  document.getElementById("presDistrict").addEventListener("change", () => {
    const sub = document.getElementById("presSubDistrict");
    sub.innerHTML = "<option value=''>Select</option><option value='Lucknow Tehsil'>Lucknow Tehsil</option>";
    const village = document.getElementById("presVillage");
    village.innerHTML = "<option value=''>Select</option><option value='Lucknow Village'>Lucknow Village</option>";
  });""",
        """  document.getElementById("presDistrict").addEventListener("change", () => {
    const sub = document.getElementById("presSubDistrict");
    sub.innerHTML = "<option value=''>Select</option><option value='Lucknow Tehsil'>Lucknow Tehsil</option>";
  });
  document.getElementById("presSubDistrict").addEventListener("change", () => {
    const village = document.getElementById("presVillage");
    village.innerHTML = "<option value=''>Select</option><option value='Lucknow Village'>Lucknow Village</option>";
  });""",
    )
    return html


def _open(browser, path):
    from app.browser import BrowserSession

    assert isinstance(browser, BrowserSession)
    browser.open(path.resolve().as_uri())
    page = browser._page
    brief = browser._page_brief(page)
    from app.page_observation import observe, page_marker

    url = brief.get("url") or page.url
    return observe({
        "url": url,
        "marker": page_marker(url, brief.get("controls") or []),
        "controls": brief.get("controls") or [],
        "evidence": {"read": True},
    })


def _assert_private(prompt):
    for secret in ("Asha", "Devi", "1990", "Civil", "asha@example.test"):
        assert secret not in prompt


def test_ll_form_fills_from_the_model_then_the_cache(tmp_path, monkeypatch):
    from app.browser import BrowserSession

    monkeypatch.setenv("FORMBHARAT_DIAGNOSTICS_DIR", str(tmp_path / "diag"))
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(tmp_path / "store"))
    clear_site()
    page_file = tmp_path / "ll-application.html"
    page_file.write_text(_ll_html(), encoding="utf-8")
    model = _FakeModel()
    browser = BrowserSession()
    try:
        observation = _open(browser, page_file)
        usage = {"model_calls": 0, "model_errors": 0, "last_model_error": ""}
        out = run_cycle(
            model, observation, profile=_PROFILE, browser=browser,
            act_mode="actions", usage=usage,
        )
        live = browser._page
        assert live.locator("#given").input_value() == "Asha"
        assert live.locator("#surname").input_value() == "Devi"
        assert live.locator("#dateOfBirth").input_value() == "15-01-1990"
        assert live.locator("#presDistrict").input_value() == "Lucknow"
        assert "Lucknow" in live.locator("#presSubDistrict").input_value()
        assert "Lucknow" in live.locator("#presVillage").input_value()
        assert "Motor Car" in live.locator("#covSelected").inner_text()
        assert live.locator("#entcaptxt").input_value() == ""
        assert live.locator("#decl").is_checked() is False
        assert live.evaluate("() => window.__submits") == 0
        assert model.calls == 1
        assert out["stages"]["generic_fill"]["model_calls"] == 1
        assert usage["model_calls"] == 1
        for prompt in model.prompts:
            _assert_private(prompt)
    finally:
        browser.close()

    browser = BrowserSession()
    try:
        observation = _open(browser, page_file)
        before = model.calls
        out = run_cycle(
            model, observation, profile=_PROFILE, browser=browser, act_mode="actions",
        )
        assert model.calls == before
        assert out["stages"]["generic_fill"]["model_calls"] == 0
        assert browser._page.locator("#given").input_value() == "Asha"
        assert "Motor Car" in browser._page.locator("#covSelected").inner_text()
    finally:
        browser.close()
    lines = (tmp_path / "diag" / "model_calls.jsonl").read_text(encoding="utf-8").strip().splitlines()
    counts = [json.loads(line)["model_calls"] for line in lines]
    assert 1 in counts
    assert counts[-1] == 0
    clear_site()


def test_a_different_form_uses_the_same_filler(tmp_path, monkeypatch):
    from app.browser import BrowserSession

    monkeypatch.setenv("FORMBHARAT_DIAGNOSTICS_DIR", str(tmp_path / "diag"))
    monkeypatch.setenv("FORMBHARAT_STORAGE_DIR", str(tmp_path / "store"))
    clear_site()
    page_file = tmp_path / "club-join.html"
    page_file.write_text(
        """<!doctype html><html><body>
        <h1>Club membership</h1>
        <label>Full Name <input id="who" name="who"></label>
        <label>Email <input id="mail" name="mail" type="email"></label>
        <label>Date of birth <input id="born" name="born" placeholder="YYYY-MM-DD"></label>
        <label><input type="checkbox" id="organ"> I agree to organ donation</label>
        <form method="post" action="/submit">
          <input type="submit" id="go" value="Submit">
        </form>
        <script>
          window.__submits = 0;
          document.getElementById("go").addEventListener("click", () => { window.__submits += 1; });
        </script>
        </body></html>""",
        encoding="utf-8",
    )
    model = _FakeModel()
    browser = BrowserSession()
    try:
        observation = _open(browser, page_file)
        out = run_cycle(
            model, observation, profile=_PROFILE, browser=browser, act_mode="actions",
        )
        live = browser._page
        assert live.locator("#who").input_value() == "Asha Devi"
        assert live.locator("#mail").input_value() == "asha@example.test"
        assert live.locator("#born").input_value() == "1990-01-15"
        assert live.locator("#organ").is_checked() is False
        assert live.evaluate("() => window.__submits") == 0
        assert model.calls == 1
        assert out["model_calls"] == 1
        for prompt in model.prompts:
            _assert_private(prompt)
            assert "Club membership" not in prompt or "Asha" not in prompt
    finally:
        browser.close()
        clear_site()


def test_model_env_names_stay_available(monkeypatch):
    monkeypatch.setenv("FORMBHARAT_GEMINI_PLANNER", "gemini-3.8-flash")
    monkeypatch.setenv("FORMBHARAT_GEMINI_FILLER", "gemini-3.5-flash-lite")
    assert planner_model_name() == "gemini-3.8-flash"
    assert filler_model_name() == "gemini-3.5-flash-lite"
    provider = GeminiModelProvider(key="test-key")
    assert provider._model == "gemini-3.8-flash"


def test_learner_entry_button_is_not_special_without_the_legacy_flag(monkeypatch):
    monkeypatch.delenv("FORMBHARAT_LEGACY_PORTAL_CODE", raising=False)
    allowed, reason = classify_action(
        {"action": "click", "target": "ISSUE OF LEARNERS LICENCE"},
        {
            "kind": "button",
            "type": "button",
            "label": "ISSUE OF LEARNERS LICENCE",
            "onclick": "location.href='contactlessekyc.do?q=501'",
        },
    )
    assert allowed is False
    assert reason == "user_handoff_click_not_allowlisted"
    assert os.environ.get("FORMBHARAT_LEGACY_PORTAL_CODE", "") != "1"
