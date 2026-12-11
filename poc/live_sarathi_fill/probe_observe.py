"""Debug observe() + prefill on live LL entry form."""

from urllib.parse import urlsplit, urljoin

from app.browser import BrowserSession
from app.page_observation import observe as observe_page
from app.safety_controller import new_network_permit


def main():
    browser = BrowserSession()
    browser.open("https://sarathi.parivahan.gov.in/sarathiservice/stateSelection.do")
    page = browser._page
    page.wait_for_timeout(1500)

    info = page.evaluate(
        """() => {
          const s = document.querySelector('#stfNameId');
          const f = s && s.form;
          return {action: f ? (f.getAttribute('action') || f.action || '') : ''};
        }"""
    )
    action_url = urljoin(page.url, str((info or {}).get("action") or "stateSelectBean.do"))
    browser._network_permit = new_network_permit(page.url, post_path=urlsplit(action_url).path)
    page.evaluate(
        "() => { const s=document.querySelector('#stfNameId'); if(s&&s.form) s.form.setAttribute('data-fb-permit','1'); }"
    )
    with page.expect_navigation(timeout=45000):
        page.locator("select#stfNameId").select_option(value="UP")
    page = browser._live_page()

    browser._network_permit = new_network_permit(page.url, document_any=True)
    with page.expect_navigation(timeout=45000, wait_until="domcontentloaded"):
        page.locator("a[href*='contactlessekyc.do']").first.click(force=True)
    page = browser._live_page()

    browser._network_permit = new_network_permit(page.url, document_any=True)
    page.evaluate(
        "() => document.querySelectorAll('form').forEach(f => f.setAttribute('data-fb-permit','1'))"
    )
    with page.expect_navigation(timeout=25000, wait_until="domcontentloaded"):
        page.locator("input[type=button][value='Continue']").first.click()
    page = browser._live_page()
    print("URL", page.url)

    obs = observe_page(page)
    print("obs_keys", sorted(obs.keys()) if isinstance(obs, dict) else type(obs))
    fields = (obs or {}).get("fields") if isinstance(obs, dict) else []
    print("field_count", len(fields or []))
    for row in (fields or [])[:12]:
        print("FIELD", {k: row.get(k) for k in ("id", "name", "type", "label", "kind")})
    evidence = (obs or {}).get("evidence") if isinstance(obs, dict) else {}
    print(
        "evidence",
        {
            k: evidence.get(k)
            for k in (
                "read",
                "has_captcha_control",
                "has_unfilled_captcha",
                "sensitive_inputs",
                "controls",
            )
        },
    )
    if isinstance(evidence.get("controls"), list):
        print("control_count", len(evidence.get("controls") or []))

    # Prefill experiments
    page.locator("select#applCategory").select_option(label="General")
    print("cat", page.locator("#applCategory").input_value())
    page.locator("#licenceType1").click(force=True)
    print("radio", page.locator("#licenceType1").is_checked())
    opts = page.evaluate(
        """() => Array.from(document.querySelectorAll('#countryOfBirth option'))
            .filter(o => /india/i.test((o.textContent||'') + ' ' + (o.value||'')))
            .map(o => ({v:o.value, t:(o.textContent||'').trim()}))"""
    )
    print("india_opts", opts[:8])
    if opts:
        page.locator("#countryOfBirth").select_option(value=opts[0]["v"])
        print("country", page.locator("#countryOfBirth").input_value())

    # Re-observe after prefill
    obs2 = observe_page(page)
    print("field_count_after", len((obs2 or {}).get("fields") or []))
    page.wait_for_timeout(5000)
    browser.close()


if __name__ == "__main__":
    main()
