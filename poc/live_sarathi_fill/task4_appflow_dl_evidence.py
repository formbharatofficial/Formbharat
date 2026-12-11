"""Task 4 — Real FormBharat App Fill → Sarathi DL evidence (not standalone POC).

Uses the same path as /other-fill/licence/fill:
  claim_agent_start → run_local_assist → assist_verified_profile → apply_ai_guide
  → FormBharatAgent agent_cycle → run_cycle (Gemini) → Universal BrowserSession.

Does NOT Final Submit, pay Razorpay, or solve OTP/CAPTCHA.
Leaves BrowserSession open for user handoff/resume.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))
os.chdir(REPO)
os.environ.pop("FORMBHARAT_PYTEST", None)
os.environ.setdefault("FORMBHARAT_BYPASS_FILL_FEE", "1")

from app.runtime_config import load_env_file, database_path

load_env_file()

from app.accounts import _store_session, init_accounts
from app.fill_fee import claim_agent_start, get_application, local_fill_fee_bypass_enabled
from app import profile as profile_mod
from app.rendered_assist import run_local_assist
from app.browser import BrowserSession

EVIDENCE_DIR = Path(__file__).resolve().parent / "evidence"
EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

SARATHI_URL = "https://sarathi.parivahan.gov.in/sarathiservice/stateSelection.do"
FORM_KEY = "licence"
SERVICE = "driving"  # FormBharat DL service label
PROFILE_ID = 2
APPLICATION_ID = 1
USER_ID = 2


def _stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _log(*args):
    print(*args, flush=True)


def _mask(value, keep=2):
    text = str(value or "")
    if len(text) <= keep * 2:
        return "*" * len(text)
    return text[:keep] + "*" * max(0, len(text) - keep * 2) + text[-keep:]


def _field_rows(page):
    if page is None:
        return []
    try:
        return page.evaluate(
            """() => Array.from(document.querySelectorAll('input,select,textarea')).map(el => {
              const id = el.id || '';
              const name = el.name || '';
              const type = (el.type || el.tagName || '').toLowerCase();
              let label = '';
              if (id) {
                const lab = document.querySelector(`label[for="${CSS.escape(id)}"]`);
                if (lab) label = (lab.innerText || '').trim();
              }
              if (!label) {
                const wrap = el.closest('td,th,div,li,label');
                if (wrap) label = (wrap.innerText || '').trim().split('\\n')[0].slice(0, 120);
              }
              let value = '';
              if (el.tagName === 'SELECT') {
                const opt = el.options[el.selectedIndex];
                value = opt ? (opt.text || opt.value || '') : '';
              } else if (type === 'checkbox' || type === 'radio') {
                value = el.checked ? (el.value || 'checked') : '';
              } else {
                value = el.value || '';
              }
              return {id, name, type, label: label.slice(0, 160), value: String(value).slice(0, 200)};
            })"""
        )
    except Exception as error:
        return [{"error": type(error).__name__}]


def _match_row(row, needles):
    blob = " ".join(
        str(row.get(k) or "") for k in ("id", "name", "label")
    ).casefold()
    return any(n in blob for n in needles)


def main():
    started = _stamp()
    report = {
        "mission": "task4_real_dl_appflow",
        "started_at": started,
        "database": str(database_path()),
        "form_key": FORM_KEY,
        "service": SERVICE,
        "profile_id": PROFILE_ID,
        "application_id": APPLICATION_ID,
        "user_id": USER_ID,
        "fee_bypass_local": local_fill_fee_bypass_enabled(),
        "razorpay_payment": False,
        "final_submit": False,
        "otp_solved_by_agent": False,
        "captcha_solved_by_agent": False,
        "path": "run_local_assist←_site_fill/other-fill (App Fill Universal Agent)",
        "steps": [],
        "field_evidence": [],
        "gemini_evidence": {},
        "handoff": {},
        "ok": False,
    }

    init_accounts()
    saved = profile_mod.get_profile(PROFILE_ID) or {}
    expected = {
        "name": saved.get("name"),
        "father_name": saved.get("father_name"),
        "mother_name": saved.get("mother_name"),
        "dob": saved.get("dob"),
        "gender": saved.get("gender"),
        "mobile": saved.get("mobile"),
        "email": saved.get("email"),
        "address": saved.get("address"),
        "state": saved.get("state"),
        "district": saved.get("district"),
        "pincode": saved.get("pincode"),
    }
    report["profile_keys_present"] = {
        k: bool(str(v or "").strip()) for k, v in expected.items()
    }
    report["profile_values_redacted"] = {
        "name": expected.get("name"),
        "father_name": expected.get("father_name"),
        "mother_name": expected.get("mother_name"),
        "dob": expected.get("dob"),
        "gender": expected.get("gender"),
        "state": expected.get("state"),
        "district": expected.get("district"),
        "pincode": expected.get("pincode"),
        "mobile": _mask(expected.get("mobile")),
        "email": _mask(expected.get("email"), 3),
        "address": expected.get("address"),
    }
    _log("profile", PROFILE_ID, report["profile_keys_present"])
    _log("db", database_path())
    _log("bypass", report["fee_bypass_local"])

    # Authenticated app context (same ownership checks as UI after login).
    # Use in-process product Flask app (same routes/helpers as UI App Fill).
    sys.path.insert(0, str(REPO / "src"))
    import main as product  # noqa: WPS433 — product Flask app

    app = product.app
    sessions = app.extensions.setdefault("local_browser_sessions", {})

    with app.test_request_context("/other-fill/licence/fill"):
        from flask import session

        raw = secrets.token_urlsafe(32)
        _store_session(USER_ID, raw)
        session["user_id"] = USER_ID
        session["auth_token"] = raw
        report["steps"].append({"step": "session_bound", "user_id": USER_ID})

        application = get_application(APPLICATION_ID)
        report["steps"].append({
            "step": "application_loaded",
            "status": (application or {}).get("status"),
            "form_key": (application or {}).get("form_key"),
            "profile_id": (application or {}).get("profile_id"),
        })
        if not application or int(application.get("profile_id") or 0) != PROFILE_ID:
            report["error"] = "application_profile_mismatch"
            _write(report, started)
            return 2

        granted = claim_agent_start(
            APPLICATION_ID,
            PROFILE_ID,
            form_key=FORM_KEY,
            continue_existing=True,
        )
        report["steps"].append({
            "step": "claim_agent_start",
            "continue_existing": True,
            "status": granted.get("status"),
            "fee_bypass": report["fee_bypass_local"],
        })

        payload = {
            "profile_id": PROFILE_ID,
            "url": SARATHI_URL,
            "action": "open",
            "application_id": APPLICATION_ID,
            "form_key": FORM_KEY,
            "continue_existing": True,
            "start_nonce": granted.get("start_nonce"),
        }
        _log("starting App Fill → Sarathi…")
        result = run_local_assist(payload, sessions, BrowserSession)
        report["steps"].append({
            "step": "run_local_assist",
            "keys": sorted(result.keys()) if isinstance(result, dict) else [],
            "blocked": bool(isinstance(result, dict) and result.get("blocked")),
            "handoff": bool(isinstance(result, dict) and result.get("handoff")),
            "submitted": bool(isinstance(result, dict) and result.get("submitted")),
        })

        browser = sessions.get(PROFILE_ID)
        cycle = {}
        if browser is not None:
            cycle = getattr(browser, "_last_agent_cycle", None) or {}
            report["gemini_evidence"] = (
                (isinstance(result, dict) and result.get("gemini_evidence"))
                or cycle.get("gemini_evidence")
                or {}
            )
            report["execution_path"] = getattr(browser, "_agent_execution_path", "")
            report["browser_session_id"] = id(browser)
            report["handoff"] = {
                "handoff_required": bool(getattr(browser, "_handoff_required", False)),
                "cycle_handoff": bool(cycle.get("handoff")),
                "pause_reason": getattr(browser, "_pause_reason", None),
                "url": None,
                "title": None,
            }
            page = None
            try:
                page = browser._live_page()
                report["handoff"]["url"] = page.url if page is not None else None
                report["handoff"]["title"] = page.title() if page is not None else None
            except Exception as error:
                report["handoff"]["page_error"] = type(error).__name__

            rows = _field_rows(page)
            plan = cycle.get("plan") if isinstance(cycle.get("plan"), dict) else {}
            fills = plan.get("fills") if isinstance(plan.get("fills"), list) else []
            fill_by_id = {
                str(item.get("id") or ""): item
                for item in fills
                if isinstance(item, dict) and item.get("id")
            }
            stages = cycle.get("stages") if isinstance(cycle.get("stages"), dict) else {}
            verified = []
            for bucket in ("verified", "failed", "skipped"):
                for item in cycle.get(bucket) or []:
                    if isinstance(item, dict):
                        verified.append({**item, "_bucket": bucket})

            # Prefer exact Sarathi portal ids when present.
            portal_snapshot = {}
            try:
                portal_snapshot = page.evaluate(
                    """() => {
                      const get = (id) => {
                        const el = document.getElementById(id);
                        if (!el) return null;
                        if (el.tagName === 'SELECT') {
                          const opt = el.options[el.selectedIndex];
                          return opt ? (opt.text || opt.value || '') : '';
                        }
                        return el.value || '';
                      };
                      return {
                        fname: get('fname'), mname: get('mname'), lname: get('lname'),
                        swdmName: get('swdmName'), swdfName: get('swdfName'),
                        dateOfBirth: get('dateOfBirth'),
                        presPinCode: get('presPinCode'),
                        presState: get('presState'),
                        presDistrict: get('presDistrict'),
                        has_fname: !!document.getElementById('fname'),
                      };
                    }"""
                ) or {}
            except Exception as error:
                portal_snapshot = {"error": type(error).__name__}
            report["portal_snapshot"] = portal_snapshot
            if isinstance(result, dict):
                report["assist_filled_count"] = result.get("filled_count")
                report["assist_skipped_count"] = result.get("skipped_count")
                report["assist_filled"] = result.get("filled")
                report["assist_skipped"] = result.get("skipped")

            checks = [
                ("applicant_name", ["fname", "first name", "applicant", "full name of", "newfullname"], "name", "applicant"),
                ("father_name", ["father", "swdm", "swdf", "relation", "as per record"], "father_name", "father"),
                ("dob", ["dob", "date of birth", "birth", "dateofbirth"], "dob", "applicant"),
                ("gender", ["gender", "sex"], "gender", "applicant"),
                ("mobile", ["mobile", "phone", "contact"], "mobile", "applicant"),
                ("address", ["address", "street", "village", "pres"], "address", "applicant"),
                ("state", ["state", "presstate"], "state", "applicant"),
                ("district", ["district", "presdistrict"], "district", "applicant"),
                ("pincode", ["pin", "pincode", "prespincode", "zip"], "pincode", "applicant"),
            ]
            for key, needles, profile_key, person in checks:
                matches = [r for r in rows if isinstance(r, dict) and _match_row(r, needles)]
                # Prefer filled non-empty
                chosen = None
                for row in matches:
                    if str(row.get("value") or "").strip():
                        chosen = row
                        break
                if chosen is None and matches:
                    chosen = matches[0]
                expected_value = str(expected.get(profile_key) or "").strip()
                live_value = str((chosen or {}).get("value") or "").strip()
                planned = None
                if chosen and chosen.get("id") in fill_by_id:
                    planned = fill_by_id[chosen["id"]]
                person_ok = True
                if person == "applicant" and expected.get("father_name"):
                    if live_value and live_value.casefold() == str(expected["father_name"]).casefold():
                        person_ok = False
                if person == "father" and expected.get("name"):
                    if live_value and live_value.casefold() == str(expected["name"]).casefold():
                        person_ok = False
                readback_match = False
                if live_value and expected_value:
                    readback_match = (
                        live_value.casefold() == expected_value.casefold()
                        or expected_value.casefold() in live_value.casefold()
                        or live_value.casefold() in expected_value.casefold()
                    )
                report["field_evidence"].append({
                    "field_key": key,
                    "website_label": (chosen or {}).get("label"),
                    "dom_id": (chosen or {}).get("id"),
                    "dom_name": (chosen or {}).get("name"),
                    "agent_person": person,
                    "profile_source": profile_key,
                    "expected": expected_value if profile_key not in {"mobile", "email"} else _mask(expected_value),
                    "planned_value": (planned or {}).get("value") if planned else None,
                    "planned_profile_key": (planned or {}).get("profile_key") if planned else None,
                    "browser_value": live_value if profile_key not in {"mobile", "email"} else _mask(live_value),
                    "readback_match": readback_match,
                    "person_separation_ok": person_ok,
                    "candidates": len(matches),
                })

            report["cycle_summary"] = {
                "execution_path": cycle.get("execution_path") or report.get("execution_path"),
                "provider_used": cycle.get("provider_used"),
                "ok": cycle.get("ok"),
                "reobserve": cycle.get("reobserve"),
                "failed_count": len(cycle.get("failed") or []),
                "verified_count": len(cycle.get("verified") or []),
                "skipped_count": len(cycle.get("skipped") or []),
                "actions": [
                    {
                        "action": a.get("action"),
                        "target": a.get("target"),
                        "profile_key": a.get("profile_key"),
                    }
                    for a in (cycle.get("actions") or [])
                    if isinstance(a, dict)
                ][:40],
                "stages_keys": sorted(stages.keys()),
            }
            report["browser_kept_open"] = True
            report["ok"] = True
            _log("URL", report["handoff"].get("url"))
            _log("gemini", report.get("gemini_evidence"))
            _log("fields", len(report["field_evidence"]))
        else:
            report["error"] = "browser_session_missing"
            report["assist_result_preview"] = {
                k: result.get(k)
                for k in ("blocked", "handoff", "submitted", "error", "message", "pause_reason")
                if isinstance(result, dict) and k in result
            }

    report["ended_at"] = _stamp()
    path = _write(report, started)
    _log("EVIDENCE", path)
    _log(
        "NOTE: Edge BrowserSession left open for OTP/CAPTCHA/user control. "
        "No Final Submit. No Razorpay charge."
    )
    keep = os.environ.get("FORMBHARAT_KEEP_BROWSER", "1").strip() not in {"0", "false", "no"}
    if keep and sessions.get(PROFILE_ID) is not None:
        hold = int(os.environ.get("FORMBHARAT_KEEP_BROWSER_SEC", "900") or "900")
        _log(f"KEEP_BROWSER {hold}s — fill OTP/CAPTCHA in Edge if shown; no Final Submit.")
        import time

        time.sleep(max(30, hold))
    return 0 if report.get("ok") else 1


def _write(report, started):
    path = EVIDENCE_DIR / f"task4_dl_appflow_{started}.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    latest = EVIDENCE_DIR / "task4_dl_appflow_latest.json"
    latest.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


if __name__ == "__main__":
    raise SystemExit(main())
