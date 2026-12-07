"""Deeper observe after UP state select: frames, menus, all hrefs."""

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


def main():
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    report = {"started_at": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"), "steps": []}
    browser = BrowserSession()
    try:
        browser.open(URL)
        page = browser._live_page()
        page.wait_for_timeout(2000)
        info = page.evaluate(
            """() => {
              const s = document.querySelector('#stfNameId, select[name=stName]');
              const f = s && s.form;
              return {action: f ? (f.getAttribute('action') || f.action || '') : ''};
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
        page.locator("#stfNameId, select[name=stName]").first.select_option(label="Uttar Pradesh")
        try:
            page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        page.wait_for_timeout(3000)
        page = browser._live_page()

        def dump_frame(frame):
            try:
                return frame.evaluate(
                    """() => {
                      const clean = (t) => String(t || '').replace(/\\s+/g, ' ').trim();
                      const hrefs = Array.from(document.querySelectorAll('a[href]')).map((a) => ({
                        href: a.getAttribute('href') || '',
                        text: clean(a.innerText).slice(0, 100),
                      }));
                      const buttons = Array.from(document.querySelectorAll('button,input[type=button],input[type=submit]')).map((el) => ({
                        tag: el.tagName.toLowerCase(),
                        type: (el.getAttribute('type') || '').toLowerCase(),
                        value: clean(el.value).slice(0, 100),
                        text: clean(el.innerText).slice(0, 100),
                        onclick: (el.getAttribute('onclick') || '').slice(0, 250),
                        id: el.id || '',
                        name: el.getAttribute('name') || '',
                      }));
                      const menus = Array.from(document.querySelectorAll('[class*=menu], [id*=menu], .nav, .navbar, li > a')).slice(0, 40).map((el) => clean(el.innerText || el.textContent).slice(0, 80));
                      return {
                        url: location.href,
                        title: document.title || '',
                        href_count: hrefs.length,
                        button_count: buttons.length,
                        href_sample: hrefs.filter((h) => /ll|learner|contact|ekyc|licence|license|apply|sarathi/i.test(h.href + ' ' + h.text)).slice(0, 40),
                        all_href_sample: hrefs.slice(0, 40),
                        button_sample: buttons.slice(0, 40),
                        menu_sample: menus.filter(Boolean).slice(0, 40),
                        body_len: clean(document.body ? document.body.innerText : '').length,
                        body_snip: clean(document.body ? document.body.innerText : '').slice(0, 1200),
                      };
                    }"""
                )
            except Exception as error:
                return {"error": type(error).__name__, "url": getattr(frame, "url", "")}

        frames = []
        try:
            for frame in page.frames:
                frames.append(dump_frame(frame))
        except Exception as error:
            frames = [{"error": type(error).__name__}]
        report["url"] = page.url
        report["title"] = (page.title() or "")[:80]
        report["frame_count"] = len(getattr(page, "frames", []) or [])
        report["frames"] = frames

        # Try hover Applied Services / Learner menu labels if present.
        for label in [
            "Applied Services",
            "Apply Online",
            "Learners Licence",
            "Learner Licence",
            "New Learners",
            "Contactless",
        ]:
            loc = page.get_by_text(label, exact=False)
            try:
                if loc.count() > 0:
                    loc.first.hover(timeout=2000)
                    page.wait_for_timeout(800)
                    report.setdefault("hovers", []).append({"label": label, "ok": True})
            except Exception as error:
                report.setdefault("hovers", []).append({"label": label, "ok": False, "error": type(error).__name__})

        page = browser._live_page()
        report["after_hover"] = dump_frame(page.main_frame)
        # Also search pages for ISSUE text anywhere
        report["issue_text_count"] = page.evaluate(
            """() => {
              const t = (document.body && document.body.innerText || '').toLowerCase();
              return {
                issue: (t.match(/issue of learners/g) || []).length,
                contactless: (t.match(/contactless/g) || []).length,
                learner: (t.match(/learner/g) || []).length,
              };
            }"""
        )
    finally:
        try:
            browser.close()
        except Exception:
            pass
    out = EVIDENCE / f"issue_button_observe2_{report['started_at']}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "evidence": str(out),
        "url": report.get("url"),
        "frames": report.get("frame_count"),
        "body_len": ((report.get("frames") or [{}])[0] or {}).get("body_len"),
        "issue_text": report.get("issue_text_count"),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
