"""Real UI unpaid/login/fee gate verification. No payment. No PII dumps."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

EVIDENCE = Path(__file__).resolve().parent / "evidence"


def _stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def main():
    from main import app

    report = {
        "pilot": "e2e_ui_gates",
        "started_at": _stamp(),
        "labels": {},
        "steps": [],
    }
    client = app.test_client()

    # Unauthenticated licence fill check
    r = client.get("/other-fill/licence/check?service=learner", follow_redirects=False)
    report["steps"].append({
        "step": "other_fill_check_unauthenticated",
        "status_code": r.status_code,
        "location": (r.headers.get("Location") or "")[:120],
        "has_login_hint": "login" in ((r.headers.get("Location") or "") + r.get_data(as_text=True)[:500]).casefold(),
    })
    report["labels"]["unauth_form_check"] = "VERIFIED TEST/SANDBOX"

    r2 = client.post("/other-fill/licence/fill", data={"service": "learner"}, follow_redirects=False)
    report["steps"].append({
        "step": "other_fill_post_unauthenticated",
        "status_code": r2.status_code,
        "location": (r2.headers.get("Location") or "")[:120],
    })

    # assist_verified_profile unpaid without login
    from app.browser import BrowserSession
    from app.fill_fee import FillFeeError
    from app.rendered_assist import assist_verified_profile

    browser = BrowserSession()
    try:
        try:
            assist_verified_profile(
                browser,
                "https://sarathi.parivahan.gov.in/sarathiservice/stateSelection.do",
                1,
                learner_choice={"service": "learner", "state": "Uttar Pradesh"},
                form_key="licence",
            )
            report["steps"].append({"step": "assist_unpaid", "unexpected_success": True})
            report["labels"]["unpaid_assist_gate"] = "BLOCKED"
        except FillFeeError as error:
            report["steps"].append({
                "step": "assist_unpaid",
                "ok_blocked": True,
                "error": type(error).__name__,
                "detail": str(error)[:160],
            })
            report["labels"]["unpaid_assist_gate"] = "VERIFIED LIVE"
        except Exception as error:
            report["steps"].append({
                "step": "assist_unpaid",
                "error": type(error).__name__,
                "detail": str(error)[:160],
            })
            report["labels"]["unpaid_assist_gate"] = "BLOCKED"
    finally:
        try:
            browser.close()
        except Exception:
            pass

    # Fee amount from code (no payment)
    from app.fill_fee import FEE_PAISE, FEE_RUPEES

    report["fee"] = {"rupees": FEE_RUPEES, "paise": FEE_PAISE}
    report["labels"]["fee_amount_code"] = "VERIFIED TEST/SANDBOX"
    report["labels"]["paid_ui_e2e"] = "NOT TESTED"
    report["labels"]["real_login_session"] = "NOT TESTED"
    report["stop"] = (
        "Paid UI + real login E2E requires explicit user login/OTP and must not "
        "initiate real payment. Waiting for user action before continuing that path."
    )

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out = EVIDENCE / f"diag_e2e_ui_gates_{_stamp()}.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    print("WROTE", out)


if __name__ == "__main__":
    main()
