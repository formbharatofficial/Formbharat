from app.browser import BrowserSession


def main():
    browser = BrowserSession()
    browser.open("https://sarathi.parivahan.gov.in/sarathiservice/stateSelection.do")
    page = browser._page
    page.wait_for_timeout(2500)
    sel = page.locator("select#stfNameId")
    sel.select_option(value="UP")
    print("selected_value", sel.input_value())
    page.evaluate(
        """() => {
          const s = document.querySelector('#stfNameId');
          if (!s) return false;
          s.dispatchEvent(new Event('change', {bubbles: true}));
          s.dispatchEvent(new Event('input', {bubbles: true}));
          if (typeof window.stateSelection === 'function') {
            try { window.stateSelection(); } catch (e) {}
          }
          if (s.form) {
            // do not submit blindly if action unknown
          }
          return true;
        }"""
    )
    # Sarathi often uses onchange=... location redirect
    onchange = sel.get_attribute("onchange") or ""
    print("onchange", onchange[:200])
    try:
        page.wait_for_url("**/sarathi**", timeout=8000)
    except Exception as error:
        print("url_wait", type(error).__name__)
    page.wait_for_timeout(5000)
    print("url", page.url)
    print("title", page.title())
    print("selects", page.locator("select").count(), "inputs", page.locator("input").count())
    print("forms", page.locator("form").count())
    body = page.inner_text("body") or ""
    print("body_head", body[:1200])
    browser.close()


if __name__ == "__main__":
    main()
