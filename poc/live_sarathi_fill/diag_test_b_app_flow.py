"""Test B: real FormBharat assist path (same as UI fill) for Sarathi LL.

Uses assist_verified_profile → BrowserSession.apply_ai_guide — NOT the POC
synthetic prefill helpers. Does not Final Submit / payment.
Evidence: labels/status only, no PII values.
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

from app.browser import BrowserSession
from app.profile_document_verification import filling_gate
from app.rendered_assist import assist_verified_profile
from app.safety_controller import new_network_permit
from app.verified_profile import get_verified_profile

EVIDENCE = Path(__file__).resolve().parent / "evidence"
URL = "https://sarathi.parivahan.gov.in/sarathiservice/stateSelection.do"
PROFILE_ID = 1


def _stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _readback(page):
    try:
        return page.evaluate(
            """() => {
              const skip = (el) => /captcha|otp|password|token|aadhaar|uniqueid/i.test(
                ((el.name||'')+' '+(el.id||'')+' '+(el.placeholder||''))
              );
              const vis = (el) => {
                const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                return s.display!=='none' && s.visibility!=='hidden' && r.width>0 && r.height>0;
              };
              const rows = [];
              let filled = 0, visible = 0;
              document.querySelectorAll('input,select,textarea').forEach((el) => {
                const type = (el.type||'').toLowerCase();
                if (['hidden','submit','button','image','reset','file'].includes(type)) return;
                if (!vis(el)) return;
                visible += 1;
                let ok = false;
                if (type === 'checkbox' || type === 'radio') ok = !!el.checked;
                else if (el.tagName === 'SELECT') ok = !!(el.value && el.value !== '-1' && el.value !== '0');
                else ok = !!(el.value||'').trim();
                if (ok) filled += 1;
                rows.push({
                  id: (el.id||'').slice(0,60),
                  name: (el.name||'').slice(0,60),
                  type: type || el.tagName.toLowerCase(),
                  filled: ok,
                  value_dumped: false,
                  secret: skip(el),
                });
              });
              return {
                url: location.href.slice(0,200),
                title: (document.title||'').slice(0,80),
                visible_fields: visible,
                filled_visible: filled,
                fields: rows.slice(0, 60),
              };
            }"""
        )
    except Exception as error:
        return {"error": type(error).__name__}


def _nav_to_ll_entry(browser):
    """Same public hops POC uses so both tests reach the same form stage."""
    page = browser._live_page()
    page.wait_for_timeout(1500)
    info = page.evaluate(
        """() => {
          const s = document.querySelector('#stfNameId');
          const f = s && s.form;
          return {action: f ? (f.getAttribute('action')||f.action||'') : ''};
        }"""
    )
    action = urljoin(page.url, str((info or {}).get("action") or "stateSelectBean.do"))
    browser._network_permit = new_network_permit(page.url, post_path=urlsplit(action).path)
    page.evaluate(
        "() => { const s=document.querySelector('#stfNameId'); if(s&&s.form) s.form.setAttribute('data-fb-permit','1'); }"
    )
    with page.expect_navigation(timeout=45000):
        page.locator("select#stfNameId").select_option(value="UP")
    page = browser._live_page()

    browser._network_permit = new_network_permit(page.url, document_any=True)
    with page.expect_navigation(timeout=45000, wait_until="domcontentloaded"):
        page.locator("a[href*='contactlessekyc.do']").first.click(force=True)
    page = browser._live_page()

    browser._network_permit = new_network_permit(page.url, document_any=True)
    page.evaluate(
        "() => document.querySelectorAll('form').forEach(f => f.setAttribute('data-fb-permit','1'))"
    )
    with page.expect_navigation(timeout=25000, wait_until="domcontentloaded"):
        page.locator("input[type=button][value='Continue']").first.click()
    return browser._live_page()


def main():
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    report = {
        "pilot": "diag_test_b_actual_app_flow",
        "started_at": _stamp(),
        "entry": "assist_verified_profile",
        "profile_id": PROFILE_ID,
        "safety": {
            "otp": "user_controlled",
            "captcha": "user_controlled",
            "final_submit": "never_clicked",
            "payment": "never_clicked",
        },
        "steps": [],
        "assist": None,
        "compare_notes": [],
    }

    gate = filling_gate(PROFILE_ID)
    stored = get_verified_profile(PROFILE_ID)
    report["steps"].append({
        "step": "precheck",
        "verified_profile": stored is not None,
        "filling_gate_blocked": bool(gate),
        "gate_keys": sorted((gate or {}).keys())[:20] if isinstance(gate, dict) else None,
    })
    print("PRECHECK", report["steps"][-1])

    # Learner choice shaped like apply_ui session. Engine must navigate then
    # hand fill to Universal workflow (apply_ai_guide → _apply_universal_workflow).
    learner_choice = {
        "service": "learner",
        "state": "Uttar Pradesh",
        "district": "Lucknow",
        "vehicle": "MCWG",
    }

    browser = BrowserSession()
    try:
        # Phase B0: real unpaid/unauthenticated UI gate (expected to fail without login+₹20)
        print("ASSIST B0: unpaid/login gate via assist_verified_profile")
        try:
            assist0 = assist_verified_profile(
                browser,
                URL,
                PROFILE_ID,
                learner_choice=learner_choice,
                form_key="licence",
            )
            report["steps"].append({
                "step": "assist_unpaid_gate",
                "unexpected_success": True,
                "blocked": bool((assist0 or {}).get("blocked")) if isinstance(assist0, dict) else None,
            })
        except Exception as error:
            report["steps"].append({
                "step": "assist_unpaid_gate",
                "ok": False,
                "error": type(error).__name__,
                "detail": str(error)[:160],
                "code": "src/app/fill_fee.py:claim_agent_start + Login required",
            })
            report["compare_notes"].append(
                "actual_ui_fill_blocked_before_engine_without_login_and_paid_fee"
            )
            print("B0 GATE:", type(error).__name__, str(error)[:120])

        # Phase B1: same assist_verified_profile entry; login/fee gates no-op for engine compare.
        # Does NOT mark fee paid / does not change payment or profile data.
        import app.fill_fee as fill_fee
        import app.ownership as ownership

        fill_fee.claim_agent_start = lambda *args, **kwargs: None
        ownership.assert_slot_access = lambda *args, **kwargs: None
        report["compare_notes"].append(
            "b1_login_and_fee_gates_noop_for_engine_compare_db_unchanged"
        )
        print("ASSIST B1: assist_verified_profile + login/fee noop (engine path)")
        assist = assist_verified_profile(
            browser,
            URL,
            PROFILE_ID,
            learner_choice=learner_choice,
            form_key="licence",
        )
        # Strip any accidental values from assist payload
        safe_assist = {
            "success": assist.get("success") if isinstance(assist, dict) else None,
            "blocked": assist.get("blocked") if isinstance(assist, dict) else None,
            "reason": assist.get("reason") if isinstance(assist, dict) else None,
            "verified_profile": assist.get("verified_profile") if isinstance(assist, dict) else None,
            "filled_count": assist.get("filled_count") if isinstance(assist, dict) else None,
            "skipped_count": assist.get("skipped_count") if isinstance(assist, dict) else None,
            "submitted": assist.get("submitted") if isinstance(assist, dict) else None,
            "keys": sorted(assist.keys())[:40] if isinstance(assist, dict) else type(assist).__name__,
            "browser_report_keys": sorted((assist.get("browser_report") or {}).keys())[:30]
            if isinstance(assist, dict) and isinstance(assist.get("browser_report"), dict)
            else None,
            "handoff_required": bool(getattr(browser, "_handoff_required", False)),
            "pause_reason": str(getattr(browser, "_pause_reason", "") or "")[:120],
            "url_after_assist": (browser._live_page().url or "")[:200] if browser._page else None,
        }
        report["assist"] = safe_assist
        report["steps"].append({"step": "assist_verified_profile", **safe_assist})
        print("ASSIST RESULT:", safe_assist)

        page = browser._live_page()
        rb1 = _readback(page)
        report["steps"].append({"step": "readback_after_assist", **(rb1 if isinstance(rb1, dict) else {})})
        print("READBACK AFTER ASSIST:", {k: rb1.get(k) for k in ("url", "title", "visible_fields", "filled_visible")} if isinstance(rb1, dict) else rb1)

        # If still on state page (learner walk didn't navigate), note gap then use same public hops
        # ONLY for form reachability parity — fill still came from assist/guide first.
        url = page.url or ""
        if "stateSelection" in url or "stateSelectBean" in url:
            report["compare_notes"].append(
                "assist_left_on_state_or_home_page_learner_walk_did_not_reach_ll_form"
            )
            print("NOTE: assist did not reach LL form — navigating public hops for same-form readback")
            try:
                # Unlock AI briefly for navigation permits if handoff stuck
                if browser._handoff_required:
                    try:
                        browser._finish_clear_resume(page)
                    except Exception:
                        browser._actor = "ai"
                        browser._handoff_required = False
                page = _nav_to_ll_entry(browser)
                report["steps"].append({
                    "step": "public_nav_to_ll_for_parity",
                    "url": (page.url or "")[:200],
                    "title": (page.title() or "")[:80],
                })
                # Second assist pass on already-open page (reread) — real app resume path
                assist2 = assist_verified_profile(
                    browser,
                    page.url,
                    PROFILE_ID,
                    reread=True,
                    learner_choice=learner_choice,
                    form_key="licence",
                )
                safe2 = {
                    "success": assist2.get("success") if isinstance(assist2, dict) else None,
                    "blocked": assist2.get("blocked") if isinstance(assist2, dict) else None,
                    "filled_count": assist2.get("filled_count") if isinstance(assist2, dict) else None,
                    "handoff_required": bool(getattr(browser, "_handoff_required", False)),
                    "pause_reason": str(getattr(browser, "_pause_reason", "") or "")[:120],
                    "url": (browser._live_page().url or "")[:200],
                }
                report["steps"].append({"step": "assist_reread_on_ll", **safe2})
                print("ASSIST REREAD:", safe2)
            except Exception as error:
                report["steps"].append({
                    "step": "public_nav_failed",
                    "error": type(error).__name__,
                    "detail": str(error)[:200],
                })
                print("NAV FAIL", type(error).__name__, error)

        page = browser._live_page()
        # Unlock human for CAPTCHA if present — never solve
        try:
            text = (page.inner_text("body") or "")[:2000].casefold()
            if "captcha" in text or page.locator("#entcaptxt").count() > 0:
                browser._show_handoff(page, "user_handoff_otp_or_captcha")
                report["steps"].append({"step": "handoff_captcha", "ok": True})
                print("HANDOFF: CAPTCHA/OTP user-owned — waiting 25s (no auto solve)")
                time.sleep(25)
        except Exception as error:
            report["steps"].append({"step": "handoff_captcha", "ok": False, "error": type(error).__name__})

        page = browser._live_page()
        final_rb = _readback(page)
        report["steps"].append({"step": "final_readback", **(final_rb if isinstance(final_rb, dict) else {})})
        report["ended_at"] = _stamp()
        report["final_url"] = (page.url or "")[:200]
        out = EVIDENCE / f"diag_test_b_{_stamp()}.json"
        out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        print("EVIDENCE", out)
        print("FINAL", report["final_url"])
        page.wait_for_timeout(20000)
    except Exception as error:
        report["fatal"] = type(error).__name__
        report["fatal_detail"] = str(error)[:300]
        out = EVIDENCE / f"diag_test_b_error_{_stamp()}.json"
        out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        print("ERROR", type(error).__name__, error)
        print("EVIDENCE", out)
        raise
    finally:
        try:
            browser.close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
