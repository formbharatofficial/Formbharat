"""Open UP home, click Apply for Learner Licence / contactless entry, dump ISSUE control.

No OTP/CAPTCHA fill, no payment, no final Submit.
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


def dump(page):
    return page.evaluate(
        """() => {
          const clean = (t) => String(t || '').replace(/\\s+/g, ' ').trim();
          const body = document.body ? clean(document.body.innerText) : '';
          const nodes = Array.from(document.querySelectorAll('a,button,input[type=button],input[type=submit],img,[onclick],div,span'));
          const hits = [];
          for (const el of nodes) {
            const text = clean(el.innerText || el.value || el.getAttribute('alt') || el.getAttribute('title') || '');
            const href = el.getAttribute('href') || '';
            const onclick = el.getAttribute('onclick') || '';
            const blob = (text + ' ' + href + ' ' + onclick + ' ' + (el.id||'') + ' ' + String(el.className||'')).toLowerCase();
            if (!(blob.includes('issue of learners') || blob.includes('contactlessekyc') || (blob.includes('contactless') && blob.includes('licence')))) {
              continue;
            }
            const r = el.getBoundingClientRect();
            hits.push({
              tag: el.tagName.toLowerCase(),
              type: (el.getAttribute('type') || '').toLowerCase(),
              id: el.id || '',
              href,
              onclick: onclick.slice(0, 400),
              text: text.slice(0, 180),
              className: String(el.className || '').slice(0, 120),
              visible: !!(r.width && r.height),
              form_action: el.form ? (el.form.getAttribute('action') || '') : '',
            });
            if (hits.length >= 50) break;
          }
          const hrefs = Array.from(document.querySelectorAll('a[href]')).map((a) => ({
            href: a.getAttribute('href') || '',
            text: clean(a.innerText).slice(0, 120),
          })).filter((a) => /contactless|newlldet|issue of learners|learner/i.test(a.href + ' ' + a.text)).slice(0, 40);
          return {
            url: location.href,
            title: document.title || '',
            hits,
            hrefs,
            has_issue_phrase: body.toLowerCase().includes('issue of learners licence'),
            has_contactless: body.toLowerCase().includes('contactless'),
            body_snip: body.slice(0, 1500),
          };
        }"""
    )


def main():
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    report = {"started_at": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"), "steps": []}
    browser = BrowserSession()
    try:
        browser.open("https://sarathi.parivahan.gov.in/sarathiservice/stateSelection.do")
        page = browser._live_page()
        page.wait_for_timeout(1500)
        info = page.evaluate(
            """() => { const s=document.querySelector('#stfNameId'); const f=s&&s.form; return {action:f?(f.getAttribute('action')||f.action||''):''}; }"""
        )
        action_url = urljoin(page.url, str((info or {}).get("action") or "stateSelectBean.do"))
        browser._network_permit = new_network_permit(page.url, post_path=urlsplit(action_url).path)
        page.evaluate(
            """() => { const s=document.querySelector('#stfNameId'); if(s&&s.form) s.form.setAttribute('data-fb-permit','1'); }"""
        )
        page.locator("#stfNameId").first.select_option(label="Uttar Pradesh")
        page.wait_for_timeout(3000)
        page = browser._live_page()
        report["steps"].append({"step": "home", **{k: dump(page).get(k) for k in ("url", "has_issue_phrase", "has_contactless")}})

        # Prefer contactless anchor if present; else Apply for Learner Licence / newLLDet.
        browser._network_permit = new_network_permit(page.url or "", document_any=True)
        clicked = page.evaluate(
            """() => {
              const clean = (t) => String(t||'').replace(/\\s+/g,' ').trim().toLowerCase();
              const links = Array.from(document.querySelectorAll('a[href]'));
              const score = (a) => {
                const h = a.getAttribute('href') || '';
                const t = clean(a.textContent);
                if (/contactlessekyc\\.do/i.test(h)) return 5;
                if (/newLLDet\\.do/i.test(h) && t.includes('apply for learner')) return 4;
                if (/newLLDet\\.do/i.test(h) && t.includes('application for new learner')) return 3;
                if (/newLLDet\\.do/i.test(h)) return 2;
                return 0;
              };
              links.sort((a,b) => score(b)-score(a));
              const best = links.find((a) => score(a) > 0);
              if (!best) return {ok:false};
              const href = best.getAttribute('href') || '';
              best.click();
              return {ok:true, href, text: clean(best.textContent).slice(0,120)};
            }"""
        )
        report["steps"].append({"step": "click_entry", **(clicked or {})})
        page.wait_for_timeout(4000)
        page = browser._live_page()
        report["after_click"] = dump(page)

        # If ISSUE button visible, record authorize decision without clicking Submit/OTP.
        issue = None
        for hit in (report["after_click"] or {}).get("hits") or []:
            if "issue of learners" in str(hit.get("text") or "").casefold():
                issue = hit
                break
        report["issue_control"] = issue
        if issue:
            info = {
                "kind": "a" if issue.get("tag") == "a" else ("button" if issue.get("tag") == "button" else issue.get("tag")),
                "type": issue.get("type") or ("button" if issue.get("tag") == "button" else ""),
                "label": issue.get("text") or "ISSUE OF LEARNERS LICENCE",
                "href": issue.get("href") or "",
                "id": issue.get("id") or "",
                "name": "",
                "row": "",
                "form_context": "",
            }
            from app.safety_controller import ActionGateway
            allowed, reason = ActionGateway.authorize(
                {"action": "click", "target": "ISSUE OF LEARNERS LICENCE"},
                info,
                "",
                {"read": True, "page_text": "home"},
            )
            report["authorize_issue"] = {"allowed": allowed, "reason": reason, "control": info}
    finally:
        try:
            browser.close()
        except Exception:
            pass
    out = EVIDENCE / f"issue_after_apply_{report['started_at']}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "evidence": str(out),
        "after_url": (report.get("after_click") or {}).get("url"),
        "has_issue": (report.get("after_click") or {}).get("has_issue_phrase"),
        "issue_control": report.get("issue_control"),
        "authorize": report.get("authorize_issue"),
    }, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
