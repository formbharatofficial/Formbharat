"""Select Uttar Pradesh on Sarathi using BrowserSession safety permits.

select#stfNameId has onchange=this.form.submit(); so select_option itself posts.
Logs every network block reason so we can see path mismatches.
"""

from urllib.parse import urlsplit, urljoin

from app.browser import BrowserSession
from app.safety_controller import new_network_permit, network_decision


def main():
    browser = BrowserSession()
    blocks = []
    orig_guard = browser._guard_network_request

    def logging_guard(route):
        request = route.request
        resource_type = str(request.resource_type or "").lower()
        redirected = request.redirected_from is not None
        opening = browser._opening and (redirected or not browser._opening_used)
        allowed, reason = network_decision(
            request.method,
            resource_type,
            request.url,
            browser._network_permit,
            redirected=redirected,
            opening=opening,
            human_handoff=browser._handoff_required,
            handoff_origin=browser._handoff_origin,
        )
        if not allowed and resource_type in {"document", "fetch", "xhr"}:
            blocks.append({
                "method": request.method,
                "type": resource_type,
                "url": (request.url or "")[:180],
                "reason": reason,
                "redirected": redirected,
                "permit_post": (browser._network_permit or {}).get("post_path") if isinstance(browser._network_permit, dict) else None,
                "post_remaining": (browser._network_permit or {}).get("post_remaining") if isinstance(browser._network_permit, dict) else None,
            })
            print("BLOCK", request.method, resource_type, reason, (request.url or "")[:160])
        return orig_guard(route)

    browser._guard_network_request = logging_guard
    browser.open("https://sarathi.parivahan.gov.in/sarathiservice/stateSelection.do")
    # re-bind route after open replaced context — open already attached orig; re-route
    page = browser._page
    page.wait_for_timeout(2500)

    # Re-install logging guard on current context
    browser._context.unroute("**/*")
    browser._context.route("**/*", logging_guard)

    info = page.evaluate(
        """() => {
          const s = document.querySelector('#stfNameId, select[name=stName]');
          if (!s) return {found: false};
          const form = s.form;
          return {
            found: true,
            selectId: s.id || '',
            selectName: s.name || '',
            onchange: s.getAttribute('onchange') || '',
            formMethod: form ? (form.getAttribute('method') || form.method || '') : '',
            formAction: form ? (form.getAttribute('action') || form.action || '') : '',
            options: Array.from(s.options).slice(0, 40).map(o => ({v: o.value, t: (o.textContent||'').trim()})),
          };
        }"""
    )
    print("FORM", info)

    before = page.url
    action_url = urljoin(before, str((info or {}).get("formAction") or before))
    path = urlsplit(action_url).path or urlsplit(before).path or "/sarathiservice/stateSelection.do"
    browser._network_permit = new_network_permit(before, post_path=path)
    page.evaluate(
        """() => {
          const s = document.querySelector('#stfNameId, select[name=stName]');
          if (s && s.form) s.form.setAttribute('data-fb-permit', '1');
        }"""
    )
    print("armed", path, "before", before, "permit", browser._network_permit)

    try:
        with page.expect_navigation(timeout=45000):
            page.locator("select#stfNameId").select_option(value="UP")
    except Exception as error:
        print("nav_wait", type(error).__name__, str(error)[:200])
        page.wait_for_timeout(5000)

    page = browser._live_page()
    print("url", page.url)
    print("title", page.title())
    print("selects", page.locator("select").count(), "inputs", page.locator("input").count())
    print("forms", page.locator("form").count())
    print("blocks", len(blocks))
    for b in blocks[:20]:
        print("BLOCKED_DETAIL", b)
    body = ""
    try:
        body = page.inner_text("body") or ""
    except Exception as error:
        print("body_err", type(error).__name__)
    print("body_head", body[:2000])
    for i in range(min(page.locator("a").count(), 60)):
        t = (page.locator("a").nth(i).inner_text() or "").strip().replace("\n", " ")
        h = page.locator("a").nth(i).get_attribute("href") or ""
        if t and len(t) > 2:
            print("LINK", t[:90], "->", h[:140])
    page.wait_for_timeout(8000)
    browser.close()


if __name__ == "__main__":
    main()
