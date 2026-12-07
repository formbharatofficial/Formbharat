"""Real App engine path: assist_verified_profile + learner_choice → Sarathi LL entry.

Same code path as POST /other-fill/licence/fill after login/fee claim.
Does NOT solve OTP/CAPTCHA, does NOT pay, does NOT Final Submit.
Evidence: labels/status only.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

from flask import Flask, session

from app.browser import BrowserSession
from app.fill_fee import claim_agent_start, create_fee, init_fill_fee_db
from app.rendered_assist import assist_verified_profile
from app.safety_controller import new_network_permit
from app.testing_access import bind_test_session

EVIDENCE = Path(__file__).resolve().parent / "evidence"
URL = "https://sarathi.parivahan.gov.in/sarathiservice/stateSelection.do"


def main():
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    report = {
        "mission": "formbharat_appflow_sarathi_ll_entry",
        "started_at": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        "otp_solved_by_agent": False,
        "payment": False,
        "final_submit": False,
        "steps": [],
        "blocks": [],
    }
    # Isolated fee DB so we do not mutate the owner's production sqlite.
    db = EVIDENCE / f"appflow_fee_{report['started_at']}.db"
    os.environ["FORMBHARAT_BYPASS_FILL_FEE"] = "1"
    from app import fill_fee, profile as profile_module, vacancy

    fill_fee._db_path = lambda: db  # type: ignore
    vacancy.DB_PATH = db
    profile_module.DB_PATH = db
    vacancy.init_vacancy_db()
    init_fill_fee_db()
    profile_module.init_db()

    app = Flask(__name__)
    app.secret_key = "appflow-diag"
    browser = BrowserSession()
    try:
        with app.test_request_context("/"):
            bind_test_session(session, 1)
            import sqlite3

            connection = sqlite3.connect(db)
            connection.execute(
                "INSERT INTO profile (id, owner_user_id) VALUES (1, 1) "
                "ON CONFLICT(id) DO UPDATE SET owner_user_id=excluded.owner_user_id"
            )
            connection.commit()
            connection.close()
            fee = create_fee(None, 1, "upi", form_key="licence")
            application_id = fee["application_id"]
            started = claim_agent_start(application_id, 1, form_key="licence")
            report["steps"].append(
                {
                    "step": "claim_start",
                    "application_id": application_id,
                    "status": started.get("status"),
                    "fee_status": fee.get("status"),
                }
            )

            # Open Sarathi like the App fill URL does.
            browser.open(URL)
            page = browser._live_page()
            page.wait_for_timeout(1500)
            info = page.evaluate(
                """() => {
                  const s = document.querySelector('#stfNameId, select[name=stName]');
                  const f = s && s.form;
                  return {action: f ? (f.getAttribute('action') || f.action || '') : ''};
                }"""
            )
            action_url = urljoin(page.url, str((info or {}).get("action") or "stateSelectBean.do"))
            browser._network_permit = new_network_permit(
                page.url, post_path=urlsplit(action_url).path or "/sarathiservice/stateSelectBean.do"
            )
            page.evaluate(
                """() => {
                  const s = document.querySelector('#stfNameId, select[name=stName]');
                  if (s && s.form) s.form.setAttribute('data-fb-permit', '1');
                }"""
            )
            # assist_verified_profile applies learner_choice via apply_ai_guide.
            result = assist_verified_profile(
                browser,
                URL,
                1,
                learner_choice={
                    "state": "Uttar Pradesh",
                    "district": "Lucknow",
                    "vehicle": "lmv",
                    "auth": "sarathi",
                    "service": "learner",
                },
                application_id=application_id,
                form_key="licence",
                continue_existing=True,
            )
            page = browser._live_page()
            report["steps"].append(
                {
                    "step": "assist_verified_profile",
                    "url": page.url if page else None,
                    "title": (page.title() if page else "")[:80],
                    "filled_count": result.get("filled_count"),
                    "skipped_count": result.get("skipped_count"),
                    "submitted": result.get("submitted"),
                    "handoff": bool(getattr(browser, "_handoff_required", False)),
                    "pause_reason": getattr(browser, "_pause_reason", "") or None,
                    "same_session": browser is not None,
                }
            )
            # Same application continue_existing reclaim — must not create a new app.
            again = claim_agent_start(
                application_id, 1, form_key="licence", continue_existing=True
            )
            report["steps"].append(
                {
                    "step": "continue_existing",
                    "application_id": again.get("id"),
                    "status": again.get("status"),
                    "same_application": again.get("id") == application_id,
                }
            )
            if page is not None:
                url_l = (page.url or "").casefold()
                if "newll_displaynewll" in url_l or "newlldet" in url_l or "contactless" in url_l:
                    report["ll_entry_or_instructions"] = True
                if "ekycotp" in url_l:
                    report["blocks"].append("OTP page reached — user-owned; agent stopped")
                if getattr(browser, "_handoff_required", False):
                    report["blocks"].append(
                        f"human_handoff:{getattr(browser, '_pause_reason', '') or 'unknown'}"
                    )
            # Prove session continuity API exists for resume.
            report["steps"].append(
                {
                    "step": "session_resume_api",
                    "has_resume": callable(getattr(browser, "resume", None)),
                    "has_resume_when_clear": callable(
                        getattr(browser, "resume_when_clear", None)
                    ),
                    "handoff_required": bool(getattr(browser, "_handoff_required", False)),
                }
            )
    except Exception as error:
        report["blocks"].append(f"error:{type(error).__name__}:{error}")
    finally:
        try:
            browser.close()
        except Exception:
            pass

    report["ended_at"] = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    # Never claim full E2E PASS without logged-in UI + user OTP.
    report["appflow_pass"] = bool(
        report.get("ll_entry_or_instructions")
        and not any(str(b).startswith("error:") for b in report.get("blocks") or [])
    )
    report["full_e2e_pass"] = False
    report["full_e2e_note"] = (
        "Full Login→Vault→paid UI E2E not claimed. Engine path evidence only; "
        "OTP/CAPTCHA/payment remain user-owned."
    )
    out = EVIDENCE / f"diag_appflow_ll_entry_{report['started_at']}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"evidence": str(out), "appflow_pass": report["appflow_pass"], "blocks": report["blocks"], "last": (report["steps"] or [None])[-1]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
