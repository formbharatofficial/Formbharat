# FormBharat — Developer Handoff

Date: 2026-12-06
Repository: `D:\form bharat\FormBharat_GITHUB`
Branch at handoff start: `main`
Parent commit before this checkpoint: `47508c9` — Harden agent matching, site knowledge, OCR helpers, and launch docs.

This document is a status record. It is not a claim that FormBharat is production-ready or that Sarathi filling is finished. `README.md` still says the app is not production-ready. `PROJECT_STATUS.md` and `CURRENT_STATE.md` are older roadmap notes (they still say assisted filling has not started). The code has moved past those notes. Use this file for the current state.

## What FormBharat is

FormBharat is a local Windows Flask application that helps a person fill forms from their own saved profile and documents. The person keeps OTP, CAPTCHA, Aadhaar entry, passwords, payment, consent, and final submit.

The App Fill path used by the current work is:

`POST /api/local-assist` → `run_local_assist` → `assist_verified_profile` → fill-fee claim → `BrowserSession` (Playwright sync API, installed Microsoft Edge) → `FormBharatAgent` `agent_cycle` → `agent_loop.run_cycle`.

`http` and `https` pages go through `apply_ai_guide` and then the agent cycle. `file://` pages do not use that same agent-cycle stamp. A passing `file://` test is not proof of the App Fill agent path.

Start from the repository root:

```text
py -3 -m pip install -r requirements.txt
py -3 src/main.py
```

Development is the default (`FORMBHARAT_ENV` unset): Flask debug on `0.0.0.0:5000`. Open `http://127.0.0.1:5000/`. Production mode uses Waitress and is not a completed launch. See `README.md`, `LAUNCH.md`, and `.env.example`. Do not commit `.env`.

## What is built

These pieces exist in the source tree:

- Accounts, profile slots, document vault, vacancy records, and an application tracker.
- A safety controller and a browser init script that leave OTP, CAPTCHA, payment, password, and final submit with the person.
- An agent loop: observe, understand, plan, validate, act, read back the DOM, then decide whether to continue or hand off.
- Field understanding that separates the applicant from father/mother, formats dates, and refuses several portal controls that must not be invented (including RTO office and qualification ids).
- A payment gate. Razorpay live keys are refused. Production configuration rejects `FORMBHARAT_BYPASS_FILL_FEE=1`. Tests strip that variable. It is not a feature to turn on.
- Local mock-portal tests for mapping, resume, handoff, and readback.

## What is not finished

- Live Sarathi eKYC “Generate OTP” has no proven root cause. No live OTP request was sent during this handoff, and no click was made on the open Sarathi page.
- Live website verification of a full application is not done. Offline and local-host tests are not live verification.
- Three focused local tests failed in this handoff run. They were not patched here, because the write path or product conflict was not isolated far enough to justify a guess.
- `PROJECT_STATUS.md` / `CURRENT_STATE.md` were not rewritten. They are stale.
- OCR was not executed in this handoff. It needs Tesseract, and PDF OCR needs Poppler.
- This handoff did not run the full `pytest app` suite.

## Feature status

Categories used below:

1. Implemented — code exists and is on the App Fill path or a real module.
2. Implemented but not fully verified — code exists; this handoff did not re-run that module’s own suite.
3. Tested with mock/local tests — exercised on local HTML, `127.0.0.1`, or unit fixtures in the run below.
4. Verified on a real website — not claimed for any row.
5. Pending — designed or named, not treated as done.
6. Blocked — cannot proceed without a person, a missing proof, or a safety stop.

| Area | Status | Evidence limit |
| --- | --- | --- |
| FormBharatAgent | 1 and 3 | `agent_cycle` calls `agent_loop.run_cycle`. Local tests passed except the three named below. Not verified on a live government site. |
| Agent Brain and Agent Loop | 1 and 3 | Brain can call a provider. Loop owns act + readback when `act_mode="actions"`. Local tests. Not a live-site proof. |
| Gemini ModelProvider | 1, and 6 for live proof | See Gemini section. Configured, called, successful response, and executed action are different facts. |
| Universal Browser Engine | 1 and 3 | Playwright sync, Edge executable, one kept-open session. Local `http://127.0.0.1` and `file://` tests. Not live Sarathi. |
| Page observation and Page Intelligence | 1 and 3 | `analyze_observation` and browser DOM read exist. Unit and local page tests. One earlier resume diagnostic classified a page as `application_form`. That single label is not verification of the feature. |
| Field understanding and semantic mapping | 1 and 3 | Applicant vs father, DOB format, and “do not map RTO id to district” are in code and mostly covered by local tests. One local test still saw an RTO `<select>` change. See known bugs. |
| Profile and Document Vault | 1 and 2 | Modules and earlier phase work exist. This handoff did not re-run the vault suite. |
| OCR and Source Resolver | 1 and 2 | `document_ocr.extract_text` and `source_resolver.resolve_field_source` exist. OCR was not run here. Resolver is used by understanding; live documents were not re-checked. |
| Fill and DOM readback | 1 and 3 | A field counts only when the source was chosen, the browser wrote it, and the same control was read back. `test_appflow_readback_regression.py` was in the passing set. That run is local HTTP, not Sarathi. |
| Resume and human handoff | 1 and 3 | Yellow bar, Resume button, and challenge-page auto-resume hold exist. Local handoff tests passed. Live Generate OTP after handoff is not proven. |
| Safety Controller | 1 and 3 | Network and submit guards exist. Most safety tests passed. One radio-group test failed. |
| Application Tracker | 1 and 2 | `application_tracker` is used by the agent, fill fee, and UI. No dedicated tracker run in this handoff. |
| Payment Gate | 1 and 3 | Checkout and Razorpay test-mode code exist. One older “start only once” test failed because a second fill of an already-started application is now reopened. No live payment. |

No row is category 4.

## Gemini — four separate facts

1. **Configured.** `GeminiModelProvider.available()` is true only when an API key is present. `GET /health` reports a boolean `gemini_configured`. A previous local server in this project reported that boolean as true. This handoff did not print the key and did not re-query that process.
2. **Actually called.** `complete()` increments `calls` and uses `model_client.complete`. Pytest clears `FORMBHARAT_GEMINI_API_KEY` and `GEMINI_API_KEY` in `conftest.py`, so this test run did not call Gemini. `test_gemini_evidence_ladder.py` uses `NullModelProvider` and a recording stub. Its name is telemetry, not a live API call.
3. **Successful response.** A successful model response is `understand_ok` / `plan_ok` on the evidence ladder inside a cycle. That was not observed against the live API in this handoff.
4. **Executed action.** An executed action is a browser write plus DOM readback inside `agent_loop.run_cycle`. Local tests can do that with a stub provider. A Gemini response that led to a live Sarathi write is not established.

If the key is missing, `default_provider()` returns `NullModelProvider` and the loop stays on rules. Rules-only success is not Gemini success.

## Universal Agent — current ability

On a local page the agent can observe controls, map saved profile fields, type or select when the source is unique, read the control back, skip OTP/CAPTCHA/payment/password/final submit, and stop for a person.

It must leave a dropdown blank when there is no verified source or the match is not unique. District is not an RTO office. The same calendar day is not a date conflict. A postal PIN is not a secret PIN.

This ability is demonstrated on local fixtures. It is not demonstrated on `sarathi.parivahan.gov.in`.

## Sarathi — current state

The learner flow’s official URL in the UI is the Sarathi state-selection page. A person can reach the eKYC choice page in Edge. The last observed live problem: the person clicked Generate OTP and the page did not advance and no OTP arrived.

What was checked in source, without a live click:

- The yellow handoff bar is `pointer-events: none` except the Resume control.
- The click listener calls `preventDefault` for `#formbharat-resume` only.
- A Generate OTP / CAPTCHA label sets a short-lived `fb_human_otp` cookie and `data-fb-permit`. It does not cancel the click.
- Same-origin document, fetch, and xhr after that cookie are allowed through the network guard unless the URL is a payment, password, or final-submit endpoint. Other blocked xhr calls are aborted and are not logged.
- Playwright is launched with `--remote-debugging-pipe` only. A second debugger cannot attach without taking that pipe. Console and network of the open Sarathi tab were not captured. Disk profile text with no OTP string does not prove the request was absent.

**Root cause of the live Generate OTP failure: unknown.** No source change was made for it in this handoff.

## Known bugs and test failures

Focused command (from `src`, Python 3.13):

```text
py -3.13 -m pytest -q --tb=line app/test_agent_brain.py app/test_form_workflow.py app/test_page_intelligence.py app/test_point7_checkout.py app/test_point7_payment_gate.py app/test_safety_controller.py app/test_sarathi_mapping_matrix.py app/test_appfill_agent_loop_owns_act.py app/test_appfill_unified_agent_loop.py app/test_field_person_separation_universal.py app/test_field_rto_not_district.py app/test_gemini_evidence_ladder.py app/test_handoff_message_and_soft_resume.py app/test_live_appflow_mapping_resume.py app/test_local_fill_fee_bypass.py app/test_master_universal_agent.py app/test_other_fill_razorpay_checkout.py app/test_profile_state_seed_universal.py app/test_resume_diagnostic.py app/test_resume_same_session.py app/test_safety_pause_diagnostics.py app/test_sarathi_auth_choice_submit.py app/test_sarathi_ll_entry_navigation.py app/test_started_app_reopen.py app/test_universal_mock_portals.py app/test_appflow_readback_regression.py app/test_runtime_fingerprint.py app/test_point7_checkout_edge.py
```

Result of this single run: **229 passed, 3 failed, 0 skipped, 0 errors.** Time: 2327.54s. Exit code 1.

There was no second “before” run of this same 28-file command in this handoff. Earlier smaller runs in the same working tree are not this result.

Failures, not repaired here:

1. `test_point7_checkout.py::test_local_success_starts_the_agent_once` — second `POST /apply/1/fill` returned 200; the test expected 400. In `apply_ui.py` `apply_fill`, `claim_agent_start` raising “already started” is caught and the same application is reopened (`continue_existing=True`). That conflicts with this older test. Not changed, because reopen-vs-reject is a product behavior already covered by `test_started_app_reopen.py`, which passed.
2. `test_safety_controller.py::test_a_radio_group_legend_checks_only_the_named_option` — on a local `file://` page the ZIP code was filled and the Email radio stayed unchecked (`email: False`). The fill step that skipped the legend group was not isolated. No change.
3. `test_live_appflow_mapping_resume.py::test_portal_missing_source_leaves_rto_and_unknown_empty` — local `127.0.0.1` page, not Sarathi. RTO `selectedIndex` was 1; the test required 0 (the blank option). `understand_field` returns empty for `licenceFromRTO`. The other writer that still changed the select was not isolated. No change. The file name says “live”; the fixture is a local mock.

Not run, and therefore not passed:

- The rest of `src/app/test_*.py` (full suite).
- Any test that opens `sarathi.parivahan.gov.in`.
- OCR / Tesseract.
- A Gemini HTTP call.

## Security limitations

- OTP, CAPTCHA, payment, password, consent, and final submit stay with the person. Do not automate or bypass them.
- Do not click, request OTP, or submit on a live government site from an agent session.
- `.env`, `formbharat.db`, `documents/`, and `poc/` were left out of the checkpoint commit. `poc/` matched patterns for long digit strings, an email address, a `BEGIN` marker, and `api_key` text. Those values were not printed and the files were not opened for their secrets. They stay on disk.
- Diagnostics under `%LOCALAPPDATA%\FormBharat\diagnostics` are local runtime logs. They are not in git. The handoff ZIP may include them only after a scan found no 10+ digit strings and no email addresses. `safety_pauses.jsonl` contains the word “otp” as labels, not as a captured code.
- Flask debug reloader restarts when a `.py` file under the app changes and will close the Playwright Edge that the server opened. Do not edit Python while a person’s Sarathi window is that session.
- A lost `FORMBHARAT_DOCUMENT_KEY` cannot be recovered.

## Exact next tasks (in order)

1. Read this file, `README.md`, and `src/app/rendered_assist.py` (`assist_verified_profile`). Do not start a new agent or a new browser engine.
2. Reproduce Generate OTP on a **local** page whose button markup matches the live control (button vs submit, `onclick`, form owner). Record whether the click reaches the page handler. Do not open Sarathi to do this.
3. Only after that local proof, decide if the init script or the network guard is involved. If the local click arrives and the live click still does nothing, the cause is outside this repository until console/network of that tab exists.
4. Isolate the RTO select writer (failure 3) and the legend radio writer (failure 2) before changing them.
5. Decide whether a second fill of an already-started application should reopen (current code) or return 400 (older checkout test). Update only the side that is wrong after that decision.
6. Live Sarathi only with the person performing OTP, CAPTCHA, payment, consent, and final submit. Count a field only after DOM readback.

## Where the next developer should start

`src/app/browser.py` init script (click and submit guards), `_guard_network_request`, `_apply_universal_workflow`, and `apply_ai_guide`. Then `src/app/agent_loop.py` `run_cycle`. Then `src/app/field_understanding.py` portal id refusals.

## What does not need to be rebuilt

Accounts and login, profile slots, document vault and encryption, vacancy records, application tracker, fill-fee / payment gate, safety controller, the single BrowserSession, and the agent loop. Extend those. Do not replace them with a second Playwright stack or a Sarathi-only script.

## Checkpoint rules used for the commit

Included: application source, tests, docs, project specs, `.env.example`, and this handoff.

Excluded on purpose: `.env`, `formbharat.db`, `documents/`, `poc/`, `backups/` (preserved on disk and in the external ZIP, not as a second copy inside git), caches, and private diagnostics.

No push.
