"""Universal App Fill seeds profile.state via select, not click."""

from pathlib import Path

from app.browser import BrowserSession


def test_universal_seeds_profile_state_select_without_learner_choice(tmp_path):
    page = tmp_path / "state.html"
    page.write_text(
        """<!DOCTYPE html><html><body>
<form method="get" action="menu.html">
  <label for="stfNameId">Select State</label>
  <select id="stfNameId" name="stName" onchange="this.form.submit()">
    <option value="">--Select State--</option>
    <option value="UP">Uttar Pradesh</option>
    <option value="MH">Maharashtra</option>
  </select>
</form>
</body></html>""",
        encoding="utf-8",
    )
    menu = tmp_path / "menu.html"
    menu.write_text(
        """<!DOCTYPE html><html><body>
<h1>Services</h1>
<label for="applicant_display_name">Applicant Full Name</label>
<input id="applicant_display_name" name="applicant_display_name" type="text">
</body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        seeded = browser._seed_profile_state_selection(
            browser._live_page(),
            {"state": "Uttar Pradesh", "name": "Test User"},
        )
        assert seeded is True
        live = browser._page.evaluate(
            """() => {
              const s = document.getElementById('stfNameId');
              if (!s) return {hasSelect: false, url: location.href};
              const opt = s.options[s.selectedIndex];
              return {hasSelect: true, text: (opt && opt.text) || '', url: location.href};
            }"""
        )
        assert "Uttar Pradesh" in str(live.get("text") or "") or "menu" in str(live.get("url") or "").casefold()
    finally:
        browser.close()


def test_seed_skips_without_profile_state(tmp_path):
    page = tmp_path / "state.html"
    page.write_text(
        '<select id="stfNameId"><option>Uttar Pradesh</option></select>',
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.as_uri())
        assert browser._seed_profile_state_selection(browser._live_page(), {"name": "X"}) is False
    finally:
        browser.close()
