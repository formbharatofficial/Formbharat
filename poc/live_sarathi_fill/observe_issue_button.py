"""READ-ONLY observe ISSUE OF LEARNERS LICENCE control on Sarathi UP home.

No OTP/CAPTCHA solve, no payment, no final Submit.
Stops after dumping control metadata (and optional safe contactless hop dump).
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

from app.browser import BrowserSession
from app.safety_controller import new_network_permit

EVIDENCE = Path(__file__).resolve().parent / "evidence"
URL = "https://sarathi.parivahan.gov.in/sarathiservice/stateSelection.do"


def _dump_issue_controls(page):
    return page.evaluate(
        """() => {
          const clean = (t) => String(t || '').replace(/\\s+/g, ' ').trim();
          const nodes = Array.from(document.querySelectorAll(
            'a,button,input[type=button],input[type=submit],[role=button],[onclick]'
          ));
          const hits = [];
          for (const el of nodes) {
            const label = clean(el.innerText || el.value || el.getAttribute('aria-label') || '');
            const blob = (label + ' ' + (el.getAttribute('href') || '') + ' ' + (el.getAttribute('onclick') || '')).toLowerCase();
            if (!blob.includes('issue of learners') && !blob.includes('learners licence') && !blob.includes('contactlessekyc') && !blob.includes('contactless')) {
              continue;
            }
            const r = el.getBoundingClientRect();
            hits.push({
              tag: el.tagName.toLowerCase(),
              type: (el.getAttribute('type') || '').toLowerCase(),
              role: (el.getAttribute('role') || '').toLowerCase(),
              id: el.id || '',
              name: el.getAttribute('name') || '',
              href: el.getAttribute('href') || '',
              onclick: (el.getAttribute('onclick') || '').slice(0, 300),
              label: label.slice(0, 160),
              form_action: el.form ? (el.form.getAttribute('action') || el.form.action || '') : '',
              form_method: el.form ? (el.form.getAttribute('method') || 'get').toLowerCase() : '',
              visible: !!(r.width && r.height),
              className: String(el.className || '').slice(0, 120),
            });
          }
          const links = Array.from(document.querySelectorAll('a[href]')).map((a) => ({
            href: a.getAttribute('href') || '',
            text: clean(a.innerText).slice(0, 120),
          })).filter((a) => /contactless|newlldet|learner|ll\\b/i.test(a.href + ' ' + a.text)).slice(0, 30);
          return {
            url: location.href,
            title: document.title || '',
            issue_like_controls: hits.slice(0, 40),
            learnerish_links: links,
            body_snip: clean(document.body ? document.body.innerText : '').slice(0, 800),
          };
        }"""
    )


def main():
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    report = {
        "started_at": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        "purpose": "observe_issue_of_learners_licence_control",
        "otp_solved": False,
        "payment": False,
        "final_submit": False,
        "steps": [],
    }
    browser = BrowserSession()
    try:
        browser.open(URL)
        page = browser._live_page()
        page.wait_for_timeout(1500)
        report["steps"].append({"step": "open", "url": page.url, "title": (page.title() or "")[:80]})

        info = page.evaluate(
            """() => {
              const s = document.querySelector('#stfNameId, select[name=stName]');
              const f = s && s.form;
              return {
                action: f ? (f.getAttribute('action') || f.action || '') : '',
                method: f ? (f.getAttribute('method') || 'get').toLowerCase() : '',
              };
            }"""
        )
        action_url = urljoin(page.url, str((info or {}).get("action") or "stateSelectBean.do"))
        path = urlsplit(action_url).path or "/sarathiservice/stateSelectBean.do"
        browser._network_permit = new_network_permit(page.url, post_path=path)
        page.evaluate(
            """() => {
              const s = document.querySelector('#stfNameId, select[name=stName]');
              if (s && s.form) s.form.setAttribute('data-fb-permit', '1');
            }"""
        )
        sel = page.locator("#stfNameId, select[name=stName]")
        sel.first.select_option(label="Uttar Pradesh")
        page.wait_for_timeout(2500)
        page = browser._live_page()
        report["steps"].append({"step": "after_state", "url": page.url, "title": (page.title() or "")[:80]})

        dump = _dump_issue_controls(page)
        report["home_controls"] = dump

        # If an anchor to contactlessekyc exists, hop once and dump instructions page controls.
        href = ""
        for item in dump.get("learnerish_links") or []:
            h = str(item.get("href") or "")
            if "contactlessekyc" in h.casefold():
                href = h
                break
        if href:
            browser._network_permit = new_network_permit(page.url or "", document_any=True)
            try:
                with page.expect_navigation(timeout=45000, wait_until="domcontentloaded"):
                    page.locator(f"a[href=\"{href}\"]").first.click(force=True, timeout=8000)
            except Exception as error:
                report["steps"].append({"step": "contactless_click", "ok": False, "error": type(error).__name__})
            else:
                page = browser._live_page()
                report["steps"].append({"step": "contactless_click", "ok": True, "url": page.url})
                report["after_contactless"] = _dump_issue_controls(page)
    finally:
        try:
            browser.close()
        except Exception:
            pass

    report["ended_at"] = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = EVIDENCE / f"issue_button_observe_{report['started_at']}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"evidence": str(out), "home_hits": len((report.get('home_controls') or {}).get('issue_like_controls') or []), "url": ((report.get('home_controls') or {}).get('url'))}, ensure_ascii=False))


if __name__ == "__main__":
    main()
