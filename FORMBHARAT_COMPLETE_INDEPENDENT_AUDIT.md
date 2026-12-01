# FORMBHARAT — Complete Independent Audit

Audit date: 2026-11-05  
Repository: `D:\form bharat\FormBharat_GITHUB`  
Method: source, tests, and repository documents were inspected. Status files were not treated as proof that a phase is finished. No application code was changed for this audit. No live government portal was opened. No payment, OTP, CAPTCHA, or application was submitted. The real `formbharat.db`, `.env`, document store, and private images were not read.

This package is evidence for an external reviewer. It is not a certificate of production readiness.

## 1. Executive Summary

FormBharat is a local Flask application with a SQLite database, a document vault, vacancy records, a local application tracker, account login, and a universal form agent guarded by `ActionGateway`. The locked roadmap in `PROJECT_SPEC.md` and `DECISIONS.md` has eight phases. Those files, `PROJECT_STATUS.md`, and `CURRENT_STATE.md` disagree with each other and with the current code. Later code exists for assisted filling and application tracking even where a status file still says "NOT STARTED".

P0 through P5 are present as code and tests on the dirty working tree. They are not in the HEAD commit. The HEAD commit is still the 2026-11-03 Gemini fill commit.

Production readiness: **Not Ready**.

The strongest evidence is local and offline. There is no verified public deployment, no live government-portal fill, no enabled production vision reader, and no completed live ₹20 collection in this audit. A password-reset route can set a new password for an existing email without an emailed one-time token.

## 2. Repository and Git Status

Recorded before this report file was created.

| Item | Value |
|---|---|
| Branch | `main` |
| HEAD | `b88b7eafec01911542ee5c5a6fb633740918af31` |
| HEAD subject | Let Gemini fill each saved value in the box that asks for it. |
| HEAD time | 2026-11-03 10:30:06 +0530 |
| `audit/` directory | Not present. This report is at the repository root for that reason. |
| pytest config | No `pytest.ini`, `pyproject.toml`, or `conftest.py` was found. Tests are run from `src` with `py -3 -m pytest`. |

### Tracked files with uncommitted modifications

- `src/app/browser.py`
- `src/app/document_vault.py`
- `src/app/field_analyzer.py`
- `src/app/form_reader.py`
- `src/app/gemini_assist.py`
- `src/app/gemini_operator.py`
- `src/app/ownership.py`
- `src/app/profile_matcher.py`
- `src/app/profile_parts.py`
- `src/app/profile_ui.py`
- `src/app/rendered_assist.py`
- `src/app/test_account_guardian_encryption.py`
- `src/app/test_analyze.py`
- `src/app/test_application_api.py`
- `src/app/test_board_registration.py`
- `src/app/test_document_vault.py`
- `src/app/test_eligibility.py`
- `src/app/test_field_analyzer.py`
- `src/app/test_form_attachments.py`
- `src/app/test_gemini_assist.py`
- `src/app/test_gemini_operator.py`
- `src/app/test_mobile_ui.py`
- `src/app/test_profile_api.py`
- `src/app/test_profile_matcher.py`
- `src/app/test_profile_media.py`
- `src/app/test_rendered_assist.py`
- `src/app/test_request_guard.py`
- `src/app/test_security.py`
- `src/app/test_vacancy.py`
- `src/app/test_verified_profile_boundary.py`
- `src/main.py`

### Untracked files present before this report

Product code and tests:

- `src/app/field_understanding.py`
- `src/app/form_workflow.py`
- `src/app/generic_executor.py`
- `src/app/model_client.py`
- `src/app/page_observation.py`
- `src/app/p5_validation.py`
- `src/app/safety_controller.py`
- `src/app/testing_access.py`
- `src/app/test_agent_p0_safety.py`
- `src/app/test_field_understanding.py`
- `src/app/test_form_workflow.py`
- `src/app/test_generic_executor.py`
- `src/app/test_p5_validation.py`
- `src/app/test_page_observation.py`
- `src/app/test_safety_controller.py`
- `src/app/test_same_edge_handoff.py`

Other untracked paths, not opened or modified by this audit:

- `docs/📘 FormBharat Master Bible.pdf`
- `phase1-4-review.txt`
- `phone-link.html`
- `FormBharat_UI_References/RRB_screen_flow.png`
- 29 JPEG files under `FormBharat_UI_References/` whose names begin with `WhatsApp Image 2026-10-14`

No commit, push, pull, stash, reset, checkout, or revert was performed.

## 3. Master Bible Coverage

File found: `docs/📘 FormBharat Master Bible.pdf`  
Size read from the file header only: 2,657,890 bytes.  
`/Encrypt` was not present. `/FlateDecode` occurred 266 times.

No PDF library is installed (`pypdf`, `fitz`, and `pdfminer` are absent). Nothing was installed. The standard-library `zlib` decompressor produced streams, but those streams did not contain readable ASCII requirement sentences or UTF-16 text markers. The extracted bytes were not used to invent requirements.

**The Master Bible text was not inspected.** Coverage against the Bible cannot be claimed.

The roadmap text below comes only from repository Markdown, which is not a substitute for the Bible:

- `PROJECT_SPEC.md` defines eight locked phases: Foundation, User System, Document Vault, Vacancy, Form Intelligence, Assisted Form Filling, Application Tracker, and Mobile UI + Security + Production.
- `DECISIONS.md` repeats those eight phases, then says the current phase is Phase 3 and the next is Phase 4.
- `PROJECT_STATUS.md` and `CURRENT_STATE.md` say Phases 1–5 are complete and Phases 6–8 are not started.
- `PROJECT_STATUS.md` also says those phase labels are not a certificate, and its verified checkpoint is 2026-10-16.

Because the documents conflict, phase status in this audit follows code and tests.

## 4. P0–P5 Implementation Evidence

These modules are on the working tree. They are not part of HEAD unless a path is also in the tracked-diff list.

### P0 — Safety Controller, ActionGateway, Same Edge Handoff

| Evidence | Location |
|---|---|
| Network allow/deny | `network_decision` in `src/app/safety_controller.py` |
| One short permit | `new_network_permit`, `PERMIT_SECONDS = 8.0` |
| Mutation gate | `ActionGateway.authorize` and `ActionGateway.execute` |
| Click and type policy | `classify_action` |
| Next/Continue only when the page evidence is clear | `assess_progression` |
| Pause in the same Edge window | `BrowserSession._show_handoff` in `src/app/browser.py` |
| Resume | `BrowserSession.resume` |
| Page script keeps submit and `requestSubmit` blocked during handoff | init script in `BrowserSession`, including `humanHandoff` |

`_show_handoff` sets `_actor` to `"human"`, clears `_network_permit`, `_planned_url`, and `_planned_marker`, and does not authorize a POST.

Tests in this audit: `test_safety_controller.py`, `test_agent_p0_safety.py`, `test_same_edge_handoff.py`. They passed inside the 352-test run. They use local pages and Edge, not a government portal.

### P1 — Shared Hindi-English Field Understanding

`understand_field` in `src/app/field_understanding.py` is called by:

- `question_for` and `plan_page` in `src/app/form_workflow.py`
- `src/app/field_analyzer.py`
- `src/app/profile_matcher.py`
- `src/app/profile_parts.py`

Tests: `test_field_understanding.py`, `test_field_analyzer.py`, `test_profile_matcher.py`. Passed in this audit run.

The old Phase 5 note in `PROJECT_STATUS.md` says unsupported Hindi labels stay unknown. That sentence is stale relative to `understand_field`. This audit did not treat the status file as the current matcher.

### P2 — Missing Information and Multi-page Workflow

| Evidence | Location |
|---|---|
| Session answers, not the permanent profile | `WorkflowSession`, `accept_answer` |
| Hindi and English question | `question_for` |
| One page plan | `plan_page` |
| Stop after a stop reason or six pages | `walk_pages`, `MAX_PAGES = 6`, `MAX_OBSERVATIONS = 2` |
| Control list to fields, skipping file/password/submit | `fields_from_controls` |

A missing or choice question sets `stop` to `need_answer`. `browser_actions` in `src/app/generic_executor.py` returns no actions when `plan["stop"]` is set. Fills already calculated for that page are not executed in that step.

Tests: `test_form_workflow.py`. Passed in this audit run.

### P3 — Generic Executor and Shared Model Client

| Evidence | Location |
|---|---|
| Page choice; Sarathi preference only when `learner=True` | `choose_page` |
| Plan to type, select, reobserve, or Next | `browser_actions`, `step` |
| Gemini HTTP only when model and key are both present | `complete` in `src/app/model_client.py` |
| Endpoint | `generativelanguage.googleapis.com` `generateContent` |

`test_generic_executor.py` patches `urlopen`. It passed. This audit made no paid model call.

`gemini_assist.py` and `gemini_operator.py` are modified tracked files and call the shared client. The learner prompt remains on the learner path. The generic step does not receive a Sarathi script from `generic_executor.py`.

### P4 — DOM-first Page Observation and Vision Framework

| Evidence | Location |
|---|---|
| Vision only when a visible control has no label | `needs_vision` |
| Stale, unreadable, ambiguous, mismatch, and protected suggestions fail closed | `apply_vision` |
| No coordinate click | module text and suggestion handling in `page_observation.py` |
| Screenshot only when needed; no model inside the capture | `BrowserSession._read_screenshot` |
| Reader used by the universal walk | `getattr(self, "vision_reader", None)` inside `_apply_universal_workflow` |

There is no production assignment of `vision_reader` in the inspected browser walk. `apply_vision` returns `vision_unavailable` when the reader is missing. That stops the page rather than calling a paid vision API.

Tests: `test_page_observation.py` uses a fake reader. Passed.

### P5 — Controlled Validation

`src/app/p5_validation.py` parses local HTML fixtures and calls the existing observation, field, match, workflow, executor, and safety functions. It does not add a second agent.

`test_p5_validation.py` covers a government-style form, recruitment, multi-page, Hindi/English, dynamic category, missing town, document field, OTP pause, submit control, stale screenshot, ambiguous relative, unreadable page, and cross-origin document GET.

This audit deselected `test_safe_public_page_is_read_without_submission` so `https://example.com/` was not requested again. The local Edge fixture test remained selected and passed.

## 5. Product Feature Coverage

"Implemented" below means the named code exists and a test in this audit passed, or the code path was read and the missing test is stated. It does not mean the feature is production-complete.

### User profile and accounts

- `src/app/profile.py`: `PROFILE_FIELDS`, `MAX_PROFILES = 5`, `save_profile`, `get_profile`, `init_db`.
- `src/app/verified_profile.py`: `save_verified_profile`, `get_verified_profile`.
- `src/app/accounts.py`: `register_user`, `authenticate` with `check_password_hash`, `start_session`, `register_account_routes`.
- Tests passed: `test_profile_api.py`, `test_profile_storage.py`, `test_verified_profile.py`, `test_verified_profile_boundary.py`, `test_account_guardian_encryption.py`.

`reset_password` and route `account_reset` set a new password hash when the posted email matches an account and the two password fields match. The inspected function does not check an emailed one-time token. The form does include a CSRF field, and `install_request_guard` rejects a form POST whose CSRF token does not match. See Security.

`PROFILE_FIELDS` has no PAN or Aadhaar column. Identity numbers understood by `understand_field` are not the same thing as columns in this tuple.

### Document Vault

- `src/app/document_vault.py`: `init_db`, `register_document_vault`, `allowed_file`, `file_contents_match`.
- `src/app/document_encryption.py`: `MAGIC = b"FBDOC1"`, `TEXT_PREFIX = "FBTEXT1:"`, `protect_text`.
- Tests passed: `test_document_vault.py`, `test_security.py` upload and path checks, `test_document_reader.py`, `test_media_rules.py`.

`test_profile_media.py` was not run. Importing `src/main.py` calls `load_env_file()` on the repository `.env`. This audit did not read `.env` and did not run that file.

Encryption is conditional on a valid document key. This audit did not read the key or the `documents` directory. `LAUNCH.md` states that a lost key cannot be recovered and old files without `FBDOC1` stay readable. That statement matches `document_encryption.py`'s own module text. It was not re-proven against real user files.

### Vacancy and eligibility

- `src/app/vacancy.py`: `create_vacancy`, `list_vacancies`, `update_vacancy`, `delete_vacancy`, `create_vacancy_alert`, `list_vacancy_alerts`.
- `discover_vacancies` calls a caller-supplied `discover()`. Its docstring says it does not fetch websites.
- `src/app/eligibility.py`: `assess_eligibility` returns `unknown` unless `criteria` is an explicit list of field/equals rules.
- Routes in `src/main.py`: `/api/vacancies`, `/api/vacancies/<id>/eligibility`, `/vacancies`.
- Tests passed: `test_vacancy.py`, `test_eligibility.py`, `test_official_notices.py`.

`test_official_notices.py` asserts stored official links. It does not fetch those sites. This audit did not open them.

### Application tracker

- `src/app/application_tracker.py`: `APPLICATION_STATUSES` are `draft`, `in_progress`, `submitted`, `withdrawn`.
- `create_application`, `update_application_status`, `list_application_history`.
- Routes in `src/main.py`: `/api/applications` and `/applications`.
- Tests passed: `test_application_tracker.py`, `test_application_api.py`.

The status `submitted` is a local label. No code path inspected here reads a government portal and proves that an official form was submitted. No email or push notification sender was found in `application_tracker.py`.

### Assisted form filling

- `fill_form` in `src/app/fill_engine.py`.
- `Browser` and `BrowserSession` in `src/app/browser.py`. `Browser.open` returns rendered HTML and its docstring says it does not fill, enter OTP/CAPTCHA, or submit.
- `assist_verified_profile` in `src/app/rendered_assist.py`.
- `/api/local-assist` in `src/main.py`.
- Tests passed: `test_fill_engine.py`, `test_fill_profile.py`, `test_form_reader.py`, `test_rendered_assist.py`, `test_local_browser_assist.py`, `test_browser.py`, `test_form_attachments.py`, `test_analyze.py`, `test_gemini_assist.py`, `test_gemini_operator.py`.

Gemini tests use a patched network call. This audit did not send a live Gemini request.

### ₹20 per-application payment flow

`src/app/fill_fee.py` defines `FEE_RUPEES = 20`, `FEE_PAISE = 2000`, and purpose `form_fill_service`. `create_fee` records an order. `fee_settings` reads UPI and Razorpay environment names and does not mark a fee paid by itself. `confirm_razorpay_payment` rejects a bad HMAC and only then updates a row to `paid`. `_attach_razorpay_order` can POST to Razorpay only when keys exist.

Tests passed: `test_fill_fee.py` (unpaid without a gateway, UPI link stays unpaid, bad signature rejected). They use a temporary database. This audit did not call Razorpay and did not read a UPI VPA.

`LAUNCH.md` says payment is not implemented. That document is older than `fill_fee.py`. The accurate statement is: a local fee ledger and unpaid-by-default confirmation exist; a live collected payment was not verified.

### SSC / RRB OTR and `board_registration.py`

`src/app/board_registration.py` states that live `ssc.gov.in` and `rrbapply.gov.in` pages are not assisted. `save_record` stores a board, record type, registration number, and consent. `_has_forbidden` rejects password, OTP, CAPTCHA, cookie, token, and Aadhaar names. `register_board_routes` exposes the local API. `docs/BOARD_REGISTRATION.md` says the same boundary.

Tests passed: `test_board_registration.py`. This is a local consent record and checklist, not a working live OTR submission.

### User-controlled OTP, CAPTCHA, password, payment, and final Submit

- `classify_action` and `assess_progression` deny sensitive and non-allowlisted clicks.
- `plan_page` stops with `protected` when evidence is protected, final, or has sensitive inputs, or when the field text is a protected word.
- `question_for` does not ask for those secrets.
- `apply_vision` rejects suggestion text containing OTP, CAPTCHA, password, payment, or submit.
- Handoff clears the network permit.

The product still cannot reliably let a person submit OTP inside the paused Edge window, because the network guard and the in-page submit block remain active after handoff. That is a limitation, not a bypass.

### Mobile UI and approved UI references

`_uses_mobile_nav` and `add_mobile_nav` in `src/main.py` inject a shared mobile header. `test_mobile_ui.py` and `test_test_form_ui.py` passed.

The untracked JPEG and PNG files under `FormBharat_UI_References/` were not opened. Their existence is not evidence that the running screens match them. No visual diff against those files was performed.

### Production deployment

`serve` in `src/main.py` uses Waitress when `load_settings()` reports production, and it forces `DEBUG` false in that mode. `runtime_config.load_settings` defaults host `0.0.0.0` and port `5000` when the environment is unset. `LAUNCH.md` says no public deployment was verified from this repository. This audit did not deploy the app. `.replit` was not executed.

`requirements.txt` pins Flask, cryptography, BeautifulSoup, Pillow, pytesseract, and Waitress. Playwright is imported by `browser.py` but is not listed in `requirements.txt`.

## 6. Test Results and Test Gaps

### This audit run

Command, from `src`, on 2026-11-05:

```text
py -3 -m pytest app/test_p5_validation.py app/test_page_observation.py app/test_generic_executor.py app/test_form_workflow.py app/test_field_understanding.py app/test_field_analyzer.py app/test_profile_matcher.py app/test_gemini_operator.py app/test_gemini_assist.py app/test_safety_controller.py app/test_agent_p0_safety.py app/test_same_edge_handoff.py app/test_account_guardian_encryption.py app/test_fill_fee.py app/test_vacancy.py app/test_eligibility.py app/test_application_tracker.py app/test_application_api.py app/test_document_vault.py app/test_board_registration.py app/test_profile_api.py app/test_profile_storage.py app/test_verified_profile.py app/test_verified_profile_boundary.py app/test_fill_engine.py app/test_form_reader.py app/test_fill_profile.py app/test_mobile_ui.py app/test_security.py app/test_request_guard.py app/test_runtime_config.py app/test_official_notices.py app/test_form_attachments.py app/test_analyze.py app/test_browser.py app/test_rendered_assist.py app/test_local_browser_assist.py app/test_document_reader.py app/test_media_rules.py app/test_ai_engine.py app/test_ai_matcher.py app/test_verification.py app/test_test_form_ui.py -q -p no:cacheprovider --tb=line -k "not safe_public_page"
```

Result: **352 passed, 1 deselected, 12 warnings, exit code 0, 850.95 seconds.**

The deselected test was `test_safe_public_page_is_read_without_submission`. The warnings are `datetime.utcnow()` in `document_vault.py` line 469, reported against `test_document_vault.py` and `test_security.py`.

Database use in this run was through temporary paths and monkeypatches. `test_account_guardian_encryption.py` includes `test_profile_migration_never_opens_the_real_database`, which fails if the real database path is opened. That test passed. The real `formbharat.db` was not opened by this audit's own inspection.

### Historical results, not re-run here

- `PROJECT_STATUS.md` says that on 2026-10-16, `py -3 -m pytest app -q --tb=line` from `src` passed 200 tests. This audit did not run the full `app` directory, so that number is a document claim, not a current result.
- `phase1-4-review.txt` was not used as evidence.

### Gaps

- `test_profile_media.py` was not run, because it imports `main.py`, and `main.py` calls `load_env_file()` on the real `.env`.
- The public `example.com` observation was not repeated.
- No government portal test was run.
- No live Gemini or Razorpay call was run.
- Full `pytest app` was not run, because a blanket run can import `main.py` and can touch configured database paths.
- No test config file records markers for "safe offline" versus "needs Edge" versus "needs secrets".

## 7. Security Review Findings

Findings are from code that was read. They are not a penetration test.

1. **Password reset has no emailed proof.** `account_reset` in `src/app/accounts.py` calls `reset_password(email, password)` after checking that the two password fields match. CSRF is required for form posts by `install_request_guard` in `src/app/request_guard.py`. A person who can open the local app and knows the account email can set a new password. There is no separate verification mail in the inspected function.

2. **Default bind is all interfaces in development.** `load_settings` uses host `0.0.0.0` when `HOST` is unset, and development mode sets `debug` true. Production mode sets `debug` false and uses Waitress. This audit did not observe a running server.

3. **Session secret falls back to a random process value.** `install_request_guard` uses `FORMBHARAT_SECRET_KEY` or `secrets.token_hex(32)`. A restart can invalidate sessions. The key was not read.

4. **Protected POST stays blocked during handoff.** That prevents an AI submit. It also prevents treating a human click in the same Edge window as an allowed OTP or payment POST. `network_decision` still requires a live same-origin permit for document POST.

5. **Cross-origin frames are skipped.** `_page_evidence` continues after `frame.evaluate` throws. If the main frame is readable, the page is not failed closed solely because another frame could not be read. If no frame is readable, the result is `read: False`.

6. **Document encryption is optional unless the require flag is set.** Missing-key behavior is described in `document_encryption.py` and `LAUNCH.md`. Real files were not inspected.

7. **Fee confirmation depends on the Razorpay secret HMAC.** A missing secret raises `FillFeeError`. A bad signature is rejected. This does not prove the live Razorpay account is configured. Secrets were not printed.

8. **Tracker status `submitted` is local.** It must not be read as proof of an official submission.

9. **Secrets were not extracted.** `.env`, API keys, passwords, tokens, UPI VPA, and personal profile rows were not read and are not reproduced here.

## 8. Universal Agent Capability Matrix

| Capability | Evidence | Limit shown by code |
|---|---|---|
| Read DOM labels | `_page_brief`, `observe` | Unlabeled controls need vision |
| Hindi and English field meaning | `understand_field` | Ambiguous relatives stay empty |
| Match a saved profile | `match_profile_to_fields`, `plan_page` | One address field; permanent versus correspondence is not guessed |
| Ask for a missing value | `question_for` | The question blocks the whole page step |
| Multi-page plan | `walk_pages` | Stops on question, protection, unreadable page, or bounds |
| Execute a generic step | `step` | Does not click coordinates or final Submit |
| Safe Next | `assess_progression` | Only listed progression labels on a clear page |
| Pause and resume | `_show_handoff`, `resume` | Resume token and a clear page are required |
| Block unauthorized POST | `network_decision` | Human POST in the paused window is also blocked |
| Screenshot suggestion | `apply_vision` | No production reader; fail closed |
| Learner-licence URL preference | `choose_page(..., learner=True)` | Not used when the universal walk sets learner focus false |
| Paid model | `complete` | No key means no request |

## 9. Known Limitations and Blockers

Confirmed in the current code:

1. **A missing question stops the page step.** `plan_page` sets `need_answer`. `browser_actions` returns `[]` whenever `stop` is set, so earlier fills on that page are not actions.

2. **Document attachment is not automatic.** `fields_from_controls` skips `type="file"`. `observe` can still keep a labeled file input as a field. P5 then records a missing question and no attach action. No vision or executor path attaches a file by itself.

3. **No production vision reader.** `vision_reader` is optional. The default path returns `vision_unavailable` and does not call a vision model. A real pixel reading would require a separate paid multimodal API. It is not enabled.

4. **The planner can propose a value that is already on the page.** `_fill_from` does not compare the control's current value. `generic_executor.step` can emit the type action again. A different browser write path, around `_same_value` in `browser.py`, skips writing when the observed value already matches. Those two paths are not the same.

5. **Cross-origin iframes are not fully read.** An unreadable frame is skipped. The page fails closed only when no frame can be read.

6. **Paused Edge window does not accept an OTP/CAPTCHA/payment POST as a human exception.** Handoff clears permits and the page script keeps submit blocked. Hardware input versus Playwright input was not implemented.

7. **No real government portal validation.** P5 fixtures are local HTML. `example.com` was not reopened in this audit. SSC, RRB, and Sarathi pages were not opened.

Additional limits found in this inspection:

- Status documents disagree. Phase 6 and Phase 7 code exists while `PROJECT_STATUS.md` still says those phases have not started. `DECISIONS.md` still points at Phase 3.
- Password reset does not use an emailed token.
- Application `submitted` is a local status.
- Vacancy discovery does not fetch official sites.
- Eligibility is unknown without an explicit criteria list stored in memory. The vacancy table's free-text eligibility is not a pass/fail rule (`eligibility.py`).
- OTR is a consented local record, not live portal registration.
- The ₹20 fee can remain unpaid forever when UPI and Razorpay settings are absent. That is deliberate in `fill_fee.py`, and no live payment was verified.
- Playwright is used but not pinned in `requirements.txt`.
- OCR still depends on external Tesseract, as `LAUNCH.md` states. This audit did not prove Tesseract is installed; `test_document_reader.py` passed with the current machine's available behavior.
- Master Bible requirements could not be checked.
- UI reference images were not compared with the app.
- P0–P5 files are uncommitted. A reviewer who clones HEAD alone will not see `safety_controller.py`, `field_understanding.py`, `form_workflow.py`, `generic_executor.py`, `model_client.py`, `page_observation.py`, or `p5_validation.py`.

## 10. Production Readiness

**Not Ready.**

Reasons tied to evidence:

- No verified public deployment (`LAUNCH.md`, and this audit did not deploy).
- HEAD does not contain the P0–P5 working-tree files.
- Live government fill and official submission are not implemented.
- Vision fallback is fail-closed because no reader is configured.
- Password reset lacks an out-of-band proof.
- Human completion of OTP, CAPTCHA, and payment inside the paused browser is still blocked.
- The Master Bible could not be read, so Bible compliance is unknown.
- Payment collection was not executed against a provider.

## 11. Files and Code References

Primary files a reviewer should open:

| Area | File | Symbols |
|---|---|---|
| App entry | `src/main.py` | `serve`, `local_assist_api`, vacancy and application routes, `add_mobile_nav` |
| Settings | `src/app/runtime_config.py` | `database_path`, `load_settings`, `gemini_api_key` |
| Safety | `src/app/safety_controller.py` | `network_decision`, `ActionGateway`, `classify_action`, `assess_progression` |
| Browser and handoff | `src/app/browser.py` | `Browser.open`, `BrowserSession.open`, `_page_evidence`, `_show_handoff`, `resume`, `_apply_universal_workflow`, `_read_screenshot`, `_same_value` |
| Fields | `src/app/field_understanding.py` | `understand_field` |
| Questions | `src/app/form_workflow.py` | `question_for`, `plan_page`, `walk_pages`, `fields_from_controls` |
| Executor | `src/app/generic_executor.py` | `choose_page`, `browser_actions`, `step` |
| Model | `src/app/model_client.py` | `complete` |
| Vision | `src/app/page_observation.py` | `needs_vision`, `apply_vision`, `observe` |
| P5 fixtures | `src/app/p5_validation.py` | `validate_page`, `validate_walk` |
| Profile | `src/app/profile.py` | `PROFILE_FIELDS`, `save_profile` |
| Accounts | `src/app/accounts.py` | `register_user`, `authenticate`, `reset_password`, `account_reset` |
| Vault | `src/app/document_vault.py`, `src/app/document_encryption.py` | `register_document_vault`, `protect_text` |
| Vacancy | `src/app/vacancy.py` | `create_vacancy`, `discover_vacancies` |
| Eligibility | `src/app/eligibility.py` | `assess_eligibility` |
| Tracker | `src/app/application_tracker.py` | `create_application`, `update_application_status` |
| OTR | `src/app/board_registration.py` | `save_record`, `review_profile` |
| Fee | `src/app/fill_fee.py` | `create_fee`, `confirm_razorpay_payment` |
| Request guard | `src/app/request_guard.py` | `install_request_guard` |
| Fill | `src/app/fill_engine.py` | `fill_form` |
| Roadmap docs | `PROJECT_SPEC.md`, `DECISIONS.md`, `PROJECT_STATUS.md`, `CURRENT_STATE.md`, `LAUNCH.md` | conflicting phase labels |

## Phase 1–8 status

No completion percentage is given. A phase is not marked complete from `PROJECT_STATUS.md` or a commit message.

### Phase 1 — Foundation

- Roadmap text in `PROJECT_SPEC.md`: core foundation, architecture, base routes, and foundational testing.
- Bible text: not available.
- Code: Flask app, `serve`, health route, `requirements.txt`, runtime settings. This is a working local application shell.
- Tests: the audit run includes route, security, runtime, and UI tests and they passed. The full historical 200-test run was not repeated.
- Incomplete: public deployment, pinned Playwright, a single current status document.
- Not only a mockup. It is a running local foundation, not a finished production foundation.

### Phase 2 — User System

- Roadmap text: profile fields, storage, profile API, and matching foundation.
- Code: profile slots, verified profile, registration, login, session, and a reset form.
- Tests: profile, verified-profile, and account-guardian tests passed.
- Incomplete: emailed password reset, email verification, and hosted accounts. `LAUNCH.md` still lists those as absent. The reset function exists, but it is not a verified email flow.
- Not only a mockup. Local accounts work in tests. The reset path is a real route with a security gap, not a finished account system.

### Phase 3 — Document Vault

- Roadmap text: secure document storage, metadata, and document-related profile data.
- Code: upload, type checks, profile-scoped download, optional `FBDOC1` / `FBTEXT1` encryption.
- Tests: document vault, security upload tests, and document reader passed. Media route tests were not run.
- Incomplete: recovery of a lost key, encryption of already stored files, and this audit's unread real `documents` directory.
- Working local feature with an optional encryption gate. Not a finished custody system for production documents.

### Phase 4 — Vacancy

- Roadmap text: vacancy discovery, vacancy data, alerts, and related user features.
- Code: CRUD, deadline status, alerts, and import from a supplied adapter. Eligibility comparison is separate and conservative.
- Tests: vacancy, eligibility, and official-notice storage tests passed.
- Incomplete: live discovery, parsing free-text eligibility, and fetching the official links stored in tests.
- Working local records and alerts. Discovery is a foundation for a caller-supplied source, not a crawler.

### Phase 5 — Form Intelligence

- Roadmap text: form reading, structure detection, field analysis, and understanding online forms.
- Status file says this phase is complete and does not fill or submit. The current tree goes further: shared Hindi/English understanding exists.
- Tests: form reader, field analyzer, field understanding, and profile matcher passed.
- Incomplete: unlabeled controls without a vision reader, cross-origin frames, and any Bible check.
- Working local form understanding. The status file's "complete" label is not accepted as a certificate.

### Phase 6 — Assisted Form Filling

- Roadmap text: profile-to-form matching, AI-assisted filling, and user-controlled submission assistance.
- Status files say not started. Code shows `fill_engine`, `rendered_assist`, `BrowserSession`, workflow, generic executor, safety gate, and local-assist API.
- Tests: fill, rendered assist, local Edge assist, safety, handoff, and P5 fixture tests passed.
- Incomplete: live government navigation, final submit by the agent, OTP completion by the user inside the paused window, automatic documents, and a production vision model.
- This is a real local assisted-fill path with hard stops. It is not a finished assisted-fill product, and it is not "not started".

### Phase 7 — Application Tracker

- Roadmap text: tracking, status, history, and notifications.
- Status files say not started. Code shows applications, four local statuses, and history rows.
- Tests: tracker and application API tests passed.
- Incomplete: notifications, official-portal status, and any link from local `submitted` to a real submission.
- Working local status book. Notification is not implemented. Not a finished tracker.

### Phase 8 — Mobile UI, Security, and Production

- Roadmap text: final mobile UI, security hardening, complete testing, production configuration, deployment, and launch preparation.
- Code: injected mobile navigation, CSRF and same-origin guard, Waitress production branch, account and document controls.
- Tests: mobile UI, request guard, security, and runtime config passed. No deployment test exists.
- Incomplete: approved UI comparison, password-reset proof, public hosting, production secret management, and a full-suite run that is safe by configuration.
- Partial implementation. Not production launch.

## Feature-wise position

| Feature | Position |
|---|---|
| Local profile and verified profile | Working in tests, five slots, not a hosted account system |
| Document vault | Working local upload and scoped read; encryption is optional and was not checked on real files |
| Vacancy records and alerts | Working local CRUD; no live discovery |
| Eligibility | Explicit criteria only; otherwise unknown |
| Application tracker | Local status and history; no notification and no official status |
| Assisted fill | Local HTML and Edge path with safety stops; no live portal submission |
| ₹20 fee | Local unpaid-by-default ledger and signature check; no live collection verified |
| SSC/RRB OTR | Local consented identifier; live portal not assisted |
| OTP/CAPTCHA/final Submit | Kept away from the agent; human completion in the paused window is still blocked |
| Mobile UI | Shared nav is implemented and tested; reference images were not verified |
| Production | Waitress path exists; deployment was not verified |

## What this audit could not verify

- The words inside the Master Bible PDF.
- Whether the untracked UI images match the screens.
- Contents of `.env`, `formbharat.db`, `documents`, or private images.
- A live Gemini, Razorpay, UPI, or government-portal response.
- `test_profile_media.py`, because it loads the real `.env` through `main.py`.
- The full `pytest app` command as a single current number.
- That a human can finish OTP inside the paused Edge window. The code shows that POST remains blocked.
