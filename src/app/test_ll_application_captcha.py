"""The learner application form stays fillable when only the final captcha remains."""

from app.browser import BrowserSession
from app.safety_controller import _page_is_clear


_LL_FORM = """<!doctype html><html><head><title>Application For NewLL</title></head><body>
<h1>Application for Learner's Licence (LL) - General</h1>
<label>Name <input id="fname" name="fname"></label>
<label>Date of Birth <input id="dateOfBirth" name="dateOfBirth"></label>
<label>District
  <select id="presDistrict" name="presDistrict">
    <option value="">Select</option>
    <option value="Lucknow">Lucknow</option>
  </select>
</label>
<label>Sub District <select id="presSubDistrict" name="presSubDistrict"><option value="">Select</option></select></label>
<label>Village <select id="presVillage" name="presVillage"><option value="">Select</option></select></label>
<label>House <input id="presHouseNo" name="presHouseNo"></label>
<label>Street <input id="presStreet" name="presStreet"></label>
<label>Class of vehicle
  <select id="cov"><option value="">Select</option><option value="MC">Motor Car</option></select>
  <button type="button" id="move" value="=>">=&gt;</button>
  <select id="covSelected"></select>
</label>
<div style="display:none">
  <input id="otpcode" name="otpcode">
  <input id="otpNumberSarathi" name="otpNumberSarathi">
  <input id="entcaptxt1" name="entcaptxt1">
  <input type="hidden" name="otpCheckbox" value="0">
  <input type="hidden" name="__checkbox_otpCheckbox" value="on">
</div>
<label>Captcha <input id="entcaptxt" name="entcaptxt" placeholder="Enter Captcha"></label>
<form id="ll">
  <input type="submit" id="finalSubmit" value="Submit">
  <label><input type="checkbox" id="decl" name="decl"> declaration</label>
</form>
<script>
  window.__submits = 0;
  document.getElementById("finalSubmit").addEventListener("click", () => { window.__submits += 1; });
  document.getElementById("presDistrict").addEventListener("change", () => {
    const sub = document.getElementById("presSubDistrict");
    sub.innerHTML = "<option value=''>Select</option><option value='Lucknow Tehsil'>Lucknow Tehsil</option>";
    const village = document.getElementById("presVillage");
    village.innerHTML = "<option value=''>Select</option><option value='Lucknow Village'>Lucknow Village</option>";
  });
  document.getElementById("move").addEventListener("click", () => {
    const from = document.getElementById("cov");
    const to = document.getElementById("covSelected");
    const chosen = from.selectedOptions[0];
    if (!chosen || !chosen.value) return;
    to.add(chosen);
  });
</script>
</body></html>"""


def test_visible_captcha_on_ll_form_does_not_block_safe_fill(tmp_path):
    page = tmp_path / "eKycOTPAuth.html"
    page.write_text(_LL_FORM, encoding="utf-8")
    browser = BrowserSession()
    try:
        browser.open(page.resolve().as_uri())
        live = browser._page
        evidence = browser._page_evidence(live)
        assert evidence.get("has_unfilled_otp") is False
        assert evidence.get("has_unfilled_captcha") is True
        assert evidence.get("ll_final_captcha_only") is True
        clear, reason = _page_is_clear(evidence)
        assert clear is True
        assert reason == "allowed"
        assert browser._page_looks_like_otp_challenge(live) is False
        assert browser._form_is_fillable(live) is True
        browser._learner_choice = {"vehicle": "lmv"}
        browser._force_sarathi_profile_ids(live, {
            "name": "Asha Devi",
            "dob": "1990-01-15",
            "district": "Lucknow",
            "address": "12 MG Road, Lucknow",
            "state": "Uttar Pradesh",
        })
        browser._choose_vehicle(live, "lmv")
        assert live.locator("#dateOfBirth").input_value() == "15-01-1990"
        assert live.locator("#presDistrict").input_value() == "Lucknow"
        assert "Lucknow" in live.locator("#presSubDistrict").input_value()
        assert "Lucknow" in live.locator("#presVillage").input_value()
        assert live.locator("#presHouseNo").input_value() == "12 MG Road"
        assert live.locator("#presStreet").input_value() == "Lucknow"
        assert live.locator("#entcaptxt").input_value() == ""
        assert live.locator("#otpcode").input_value() == ""
        assert live.locator("#decl").is_checked() is False
        assert live.evaluate("() => window.__submits") == 0
        assert "Motor Car" in live.locator("#covSelected").inner_text()
    finally:
        browser.close()


def test_captcha_only_page_stays_protected(tmp_path):
    page = tmp_path / "captcha-only.html"
    page.write_text(
        """<!doctype html><html><body>
        <label>Captcha <input id="entcaptxt" placeholder="Enter Captcha"></label>
        <input type="submit" value="Submit">
        </body></html>""",
        encoding="utf-8",
    )
    browser = BrowserSession()
    try:
        browser.open(page.resolve().as_uri())
        evidence = browser._page_evidence(browser._page)
        assert evidence.get("ll_final_captcha_only") is not True
        clear, reason = _page_is_clear(evidence)
        assert clear is False
        assert reason == "user_handoff_protected_page"
    finally:
        browser.close()
