"""Sarathi UP completion pilot — observe/open only unless form is already safe.

Never solves CAPTCHA/OTP. Never Final Submit / Payment.
Writes sarathi-completion-pilot.json (no PII values).
"""

from __future__ import annotations

import json
from pathlib import Path

from app.browser import Browser, BrowserSession


REPORT = Path("sarathi-completion-pilot.json")
URL = "https://sarathi.parivahan.gov.in/sarathiservice/stateSelection.do"


def main():
    from app.legacy_portal import legacy_portal_enabled

    if not legacy_portal_enabled():
        print("FORMBHARAT_LEGACY_PORTAL_CODE is off. The generic filler owns this site.")
        return 0
    offline = {
        "mode": "offline_plus_live_probe",
        "note": "Field mapping from offline engine; live fill requires user CAPTCHA/OTP",
    }
    prior = Path("sarathi-pilot-field-report.json")
    if prior.exists():
        try:
            offline["prior_offline"] = json.loads(prior.read_text(encoding="utf-8"))
        except Exception:
            offline["prior_offline"] = {"error": "unreadable"}

    live = {
        "attempted": False,
        "edge_available": Path(Browser._EDGE_EXECUTABLE).exists(),
        "url": URL,
        "outcome": "not_attempted",
        "detail": "",
        "fields_live": {},
    }
    if live["edge_available"]:
        live["attempted"] = True
        browser = BrowserSession()
        try:
            browser.open(URL)
            page = browser._page
            title = ""
            url = ""
            try:
                title = (page.title() or "")[:80]
                url = (page.url or "")[:160]
            except Exception as error:
                live["outcome"] = "open_failed"
                live["detail"] = type(error).__name__
            else:
                text = ""
                try:
                    text = (page.inner_text("body") or "")[:2500].casefold()
                except Exception:
                    text = ""
                has_captcha = (
                    "captcha" in text
                    or page.locator("input[name*=captcha i], #captcha, img[src*=captcha i]").count() > 0
                )
                has_otp = "otp" in text
                live["page_title_len"] = len(title)
                live["on_sarathi_host"] = "sarathi.parivahan.gov.in" in url
                # Never autofill on challenge pages.
                if has_captcha or has_otp:
                    live["outcome"] = "handoff_required_captcha_or_otp"
                    live["detail"] = "User must complete CAPTCHA/OTP. No fill, no submit, no payment."
                else:
                    # Still do not claim fill success without an authenticated learner form.
                    live["outcome"] = "opened_no_authenticated_form_fill"
                    live["detail"] = (
                        "Page opened; no Learner Licence profile form filled in unattended mode. "
                        "Full field pilot remains Pending for interactive user session."
                    )
                live["fields_live"] = {
                    "state": "not_tested",
                    "name": "not_tested",
                    "father": "not_tested",
                    "gender": "not_tested",
                    "dob": "not_tested",
                    "address": "not_tested",
                    "district": "not_tested",
                    "pin": "not_tested",
                    "mobile": "not_tested",
                    "email": "not_tested",
                    "rto": "not_tested",
                    "eduQual": "not_tested",
                    "cov": "not_tested",
                }
        except Exception as error:
            live["outcome"] = "blocked_or_error"
            live["detail"] = type(error).__name__
            live["fields_live"] = {k: "not_tested" for k in (
                "state", "name", "father", "gender", "dob", "address",
                "district", "pin", "mobile", "email", "rto", "eduQual", "cov",
            )}
        finally:
            try:
                browser.close()
            except Exception:
                pass
    else:
        live["outcome"] = "no_edge"
        live["detail"] = "Microsoft Edge not installed"

    report = {
        "pilot": "sarathi_up_completion",
        "safety": {
            "otp": "user_controlled",
            "captcha": "user_controlled",
            "payment": "user_controlled",
            "final_submit": "user_controlled",
        },
        "offline": offline,
        "live": live,
        "honest": "Live field-by-field fill was not completed unattended.",
    }
    REPORT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({"live_outcome": live["outcome"], "report": str(REPORT)}, indent=2))


if __name__ == "__main__":
    main()
