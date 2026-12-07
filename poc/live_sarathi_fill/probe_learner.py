"""UP home → contactless eKYC → newLLDet instructions → continue to form fields."""

from urllib.parse import urlsplit, urljoin

from app.browser import BrowserSession
from app.safety_controller import new_network_permit


def dump(page, label):
    print("---", label, "---")
    print("url", page.url)
    print("title", (page.title() or "")[:80])
    print("selects", page.locator("select").count(), "inputs", page.locator("input").count())
    try:
        print("body_head", (page.inner_text("body") or "")[:1500])
    except Exception as error:
        print("body_err", type(error).__name__)
    fields = page.evaluate(
        """() => Array.from(document.querySelectorAll('input,select,textarea,button')).slice(0,60).map(el => ({
          tag: el.tagName, type: el.type||'', name: el.name||'', id: el.id||'',
          text: (el.value||el.textContent||'').trim().slice(0,50),
          placeholder: (el.placeholder||'').slice(0,40)
        }))"""
    )
    print("FIELDS", fields)


def main():
    browser = BrowserSession()
    browser.open("https://sarathi.parivahan.gov.in/sarathiservice/stateSelection.do")
    page = browser._page
    page.wait_for_timeout(2000)

    # State UP
    info = page.evaluate(
        """() => {
          const s = document.querySelector('#stfNameId');
          const form = s && s.form;
          return {action: form ? (form.getAttribute('action')||form.action||'') : ''};
        }"""
    )
    action_url = urljoin(page.url, str((info or {}).get("action") or "stateSelectBean.do"))
    browser._network_permit = new_network_permit(page.url, post_path=urlsplit(action_url).path)
    page.evaluate("() => { const s=document.querySelector('#stfNameId'); if(s&&s.form) s.form.setAttribute('data-fb-permit','1'); }")
    with page.expect_navigation(timeout=45000):
        page.locator("select#stfNameId").select_option(value="UP")
    page = browser._live_page()
    print("UP", page.url)

    # Contactless eKYC entry (click — goto gets 403)
    browser._network_permit = new_network_permit(page.url, document_any=True)
    ekyc = page.locator("a[href*='contactlessekyc.do']")
    print("ekyc", ekyc.count())
    with page.expect_navigation(timeout=45000, wait_until="domcontentloaded"):
        ekyc.first.click(force=True, timeout=8000)
    page = browser._live_page()
    dump(page, "instructions")

    # Continue / Proceed / Next on instructions
    browser._network_permit = new_network_permit(page.url, document_any=True)
    clicked = None
    for label in ("Continue", "Proceed", "Next", "Apply", "Start", "FILL APPLICATION", "Click here"):
        loc = page.get_by_role("button", name=label)
        if loc.count() == 0:
            loc = page.get_by_role("link", name=label)
        if loc.count() == 0:
            loc = page.locator(f"input[type=submit][value*='{label}' i], input[type=button][value*='{label}' i], a, button").filter(has_text=label)
        if loc.count() == 0:
            continue
        try:
            # permit form submit if needed
            page.evaluate(
                """() => {
                  document.querySelectorAll('form').forEach(f => f.setAttribute('data-fb-permit','1'));
                }"""
            )
            browser._network_permit = new_network_permit(page.url, document_any=True)
            # also allow POST to same-origin path from form
            forms = page.evaluate(
                """() => Array.from(document.forms).map(f => ({
                  method:(f.method||'').toLowerCase(),
                  action:f.getAttribute('action')||f.action||''
                }))"""
            )
            print("forms", forms)
            for f in forms or []:
                if str(f.get("method") or "") == "post":
                    path = urlsplit(urljoin(page.url, str(f.get("action") or page.url))).path
                    browser._network_permit = new_network_permit(page.url, post_path=path)
                    break
            with page.expect_navigation(timeout=20000, wait_until="domcontentloaded"):
                loc.first.click(timeout=5000)
            clicked = label
            break
        except Exception as error:
            print("click_fail", label, type(error).__name__, str(error)[:120])
            try:
                loc.first.click(timeout=3000, force=True)
                page.wait_for_timeout(3000)
                clicked = label + "_noforce_nav"
                break
            except Exception as error2:
                print("click_fail2", label, type(error2).__name__)

    print("clicked", clicked)
    page = browser._live_page()
    dump(page, "after_continue")

    # If still instructions, try any submit
    if page.locator("select").count() == 0 and page.locator("input:not([type=hidden]):not([type=button]):not([type=submit])").count() < 3:
        print("trying submit inputs")
        for sel in ("input[type=submit]", "button[type=submit]", "a.btn", ".btn"):
            loc = page.locator(sel)
            if loc.count() == 0:
                continue
            for i in range(min(loc.count(), 5)):
                txt = ((loc.nth(i).inner_text() or "") + " " + (loc.nth(i).get_attribute("value") or "")).strip()
                print("candidate", sel, txt[:60])
                blob = txt.casefold()
                if any(x in blob for x in ("pay", "final", "payment")):
                    continue
                try:
                    page.evaluate("() => document.querySelectorAll('form').forEach(f => f.setAttribute('data-fb-permit','1'))")
                    forms = page.evaluate(
                        """() => Array.from(document.forms).map(f => ({
                          method:(f.method||'').toLowerCase(),
                          action:f.getAttribute('action')||f.action||''
                        }))"""
                    )
                    for f in forms or []:
                        if str(f.get("method") or "") == "post":
                            path = urlsplit(urljoin(page.url, str(f.get("action") or page.url))).path
                            browser._network_permit = new_network_permit(page.url, post_path=path)
                            break
                    else:
                        browser._network_permit = new_network_permit(page.url, document_any=True)
                    with page.expect_navigation(timeout=20000, wait_until="domcontentloaded"):
                        loc.nth(i).click(timeout=5000)
                    print("clicked candidate", txt[:40])
                    break
                except Exception as error:
                    print("cand_fail", type(error).__name__)
            else:
                continue
            break
        page = browser._live_page()
        dump(page, "after_submit_try")

    page.wait_for_timeout(10000)
    browser.close()


if __name__ == "__main__":
    main()
