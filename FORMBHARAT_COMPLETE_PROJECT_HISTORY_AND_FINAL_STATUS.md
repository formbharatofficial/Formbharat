# FORMBHARAT — Complete Project History and Final Status

Audit date: 2026-11-12  
Repository: `D:\form bharat\FormBharat_GITHUB`  
Method: Git history plus the current working tree. Commit messages and older status files were used only to order the history. Every current claim below was checked against source that is on disk today. No application code was changed. No commit, push, stash, reset, or delete was done.

This file does not replace `FORMBHARAT_COMPLETE_INDEPENDENT_AUDIT.md`. That earlier report is history from 2026-11-05, before Batch 1 integration. Where they differ, this file follows the code read on 2026-11-12.

Production readiness: **Not Ready**.

## 1. Repository at the time of this audit

| Item | Value |
|---|---|
| Branch | `main` |
| HEAD | `b88b7eafec01911542ee5c5a6fb633740918af31` |
| HEAD subject | Let Gemini fill each saved value in the box that asks for it. |
| HEAD date | 2026-11-03 |
| Commits on `main` | 32, from 2026-08-03 through 2026-11-03 |
| Uncommitted work | Large. P0–P5, Batch 1, and many earlier dirty files are not in HEAD. |

A clone of HEAD alone does not contain `safety_controller.py`, `field_understanding.py`, `form_workflow.py`, `generic_executor.py`, `model_client.py`, `page_observation.py`, `p5_validation.py`, or `test_batch1_integration.py`. Those are untracked. Password-reset hold, HTML already-filled skip, and the attachment consent gate are in tracked files that are modified and not committed.

## 2. Development history

Dates and subjects are `git log --reverse`. They are not certificates that the subject was finished.

| Date | Commit | Subject |
|---|---|---|
| 2026-08-03 | `d2db31c` | First FormBharat commit |
| 2026-08-03 | `d21f8b5` | first commit |
| 2026-08-15 | `9f3b44b` | Initial FormBharat project backup |
| 2026-08-15 | `88aaa24` | Merge GitHub history |
| 2026-08-15 | `491d07d` | Fix src tracking and save profile matcher |
| 2026-08-15 | `83773a8` | Add locked FormBharat project roadmap and state |
| 2026-08-28 | `2a77d72` | Implement safe AI field matching |
| 2026-08-30 | `4709b05` | Complete Phase 2 user system |
| 2026-08-30 | `98d32a1` | Add Phase 2 profile API and storage tests |
| 2026-08-30 | `d2c9228` | Complete Phase 3 document vault |
| 2026-09-03 | `d6c3e16` | Checkpoint: profile enhancements and document vault integration |
| 2026-09-03 | `952dbe7` | Complete Phase 3 document vault verification and status |
| 2026-09-03 | `c8e605f` | Ignore runtime uploaded documents |
| 2026-09-10 | `7ec80f0` | Add Phase 4 vacancy data foundation |
| 2026-09-21 | `058ab11` | Add project continuity status and verification |
| 2026-09-23 | `a7335ad` | Require confirmed matching verified documents before promoting a verified profile |
| 2026-09-24 | `bfa6cba` | Fix vacancy API test app import |
| 2026-09-24 | `0a4fea7` | Return rendered HTML from a real browser page open |
| 2026-09-25 | `748ffbf` | Complete Phase 1-4 foundation and quality gates |
| 2026-09-25 | `dd5a2aa` | Complete Phase 5 Form Intelligence |
| 2026-10-06 | `ac1d964` | Complete Phase 6 assisted form filling safety pass |
| 2026-10-06 | `f9af558` | Add Phase 7 application tracker foundation |
| 2026-10-06 | `e199f38` | Add Phase 7 application tracker API |
| 2026-10-06 | `520b633` | Fix Phase 7 application API validation |
| 2026-10-06 | `f6f836f` | Add mobile navigation to the existing pages |
| 2026-10-06 | `0110136` | Add Phase 8 final mobile UI |
| 2026-10-06 | `9cb28f6` | Harden Phase 8 security and testing |
| 2026-10-06 | `e0f61b4` | Add Phase 8 production configuration |
| 2026-10-16 | `5a4db63` | Save the local accounts, encryption, and form-assist checkpoint |
| 2026-10-17 | `88b32c3` | Use one saved profile for documents and local autofill |
| 2026-10-29 | `f90bd4c` | Let a saved profile fill one government form page after the Rs 20 step |
| 2026-10-30 | `fd36921` | Check only the fields a chosen service needs before any government page opens |
| 2026-11-03 | `b88b7ea` | Let Gemini fill each saved value in the box that asks for it |

Work after HEAD, still uncommitted on 2026-11-12:

- P0 safety controller, action gateway, and same-Edge handoff.
- P1 shared Hindi-English field understanding.
- P2 missing-information questions and multi-page workflow.
- P3 generic executor and shared model client.
- P4 DOM-first page observation. No paid vision reader.
- P5 local validation fixtures.
- Batch 1: password reset held, safe fills before a question, already-filled skip, attachment consent gate.
- Batch 1 integration: the live loop actually calls type/select before it stops for a question. Attachment permission is on the old live path and fails closed without consent.

`PROJECT_STATUS.md` and `CURRENT_STATE.md` still say Phases 6–8 have not started and that the current phase is Phase 5. `DECISIONS.md` and `PROJECT_SPEC.md` still say the current phase is Phase 3. Those files were not edited. They disagree with the commit subjects above and with the code. They are not the status in this report.

## 3. Eight phases, from the code

Roadmap text is only in `PROJECT_SPEC.md`. The Master Bible was not readable, so these are not Bible verdicts.

| Phase | Code today | Status |
|---|---|---|
| 1 Foundation | Flask app, `serve` in `src/main.py`, health route, `requirements.txt`, tests | Partial. Local app exists. Public deployment does not. |
| 2 User system | `profile.py`, `verified_profile.py`, `accounts.py`, ownership and claim | Partial. Local register and login work. Password reset is held. No emailed proof. |
| 3 Document vault | `document_vault.py`, `document_encryption.py` | Partial. Upload, scoped read, optional `FBDOC1` encryption. Lost-key recovery is not implemented. Real user files were not opened. |
| 4 Vacancy | `vacancy.py`, `eligibility.py` | Partial. Local CRUD and alerts. `discover_vacancies` does not fetch websites. Eligibility stays unknown without an explicit criteria list. |
| 5 Form intelligence | `form_reader.py`, `field_analyzer.py`, `field_understanding.py` | Partial. Hindi and English reading exists in the working tree. It is not a live-portal certificate, and the status file that calls Phase 5 complete is stale. |
| 6 Assisted filling | `fill_engine.py`, `browser.py`, `rendered_assist.py`, workflow, executor, safety | Partial. Local assist and safety stops exist. Live government submission does not. Status files that say "not started" are stale. |
| 7 Application tracker | `application_tracker.py` and `/api/applications` | Partial. Local statuses `draft`, `in_progress`, `submitted`, `withdrawn` and history rows. No official-portal status and no notification sender. |
| 8 Mobile, security, production | `add_mobile_nav`, `request_guard.py`, Waitress branch in `serve` | Partial. Mobile nav, CSRF, and a production server branch exist. No verified public launch. |

No completion percentage is given.

## 4. Feature-by-feature status

### Profile

`src/app/profile.py`: `PROFILE_FIELDS`, `MAX_PROFILES = 5`, `save_profile`, `get_profile`.  
`src/app/verified_profile.py`: separate verified record.  
Tests that passed on 2026-11-06 inside the 159-test run: `test_profile_api.py`, `test_profile_storage.py` was not in that exact command; profile matcher and verified-profile boundary tests that were included passed. `test_profile_storage.py` and `test_verified_profile.py` passed inside the 2026-11-05 run of 352. They were not repeated on 2026-11-12.

PAN and Aadhaar are not columns in `PROFILE_FIELDS`.

### Accounts

`register_user` and `authenticate` use a password hash.  
`reset_password` raises `Password reset is held until a verified email channel exists` before any database write. `/account/reset` shows no new-password form. POST returns 403. CSRF remains on form posts when `install_request_guard` is installed.  
There is no SMTP or other mail sender in `src`.

### Document vault

Upload, type checks, profile-scoped paths, and optional encryption are implemented. `verified_documents_for_profile` returns only `verified = 1` rows for one profile.  
`saved_documents` now also reads `profile_id` and `verified`.  
Real `documents\` and `formbharat.db` were not opened.

### Vacancy

`create_vacancy`, list, update, delete, and alerts exist. `discover_vacancies` calls a caller-supplied `discover()` and its docstring says it does not fetch websites. Official links in `test_official_notices.py` are stored strings. Those sites were not fetched.

### Eligibility

`assess_eligibility` returns `unknown` unless `criteria` is a list of explicit field/equals rules. Free text is not a pass or fail.

### Application tracker

Local status book and history. The word `submitted` is a local label, not proof of a government submission. No mail or push notifier is in `application_tracker.py`.

### OTR and board registration

`src/app/board_registration.py` states that live `ssc.gov.in` and `rrbapply.gov.in` pages are not assisted. `save_record` stores a board, record type, number, and consent. Password, OTP, CAPTCHA, cookie, token, and Aadhaar names are rejected. This is a local consented identifier, not a live SSC or RRB registration.

### Payment

`src/app/fill_fee.py`: `FEE_RUPEES = 20`, `FEE_PAISE = 2000`, purpose `form_fill_service`. `confirm_razorpay_payment` requires an HMAC from the Razorpay secret. A missing secret or a bad signature does not mark the row paid.  
`test_fill_fee.py` passed on 2026-11-05 with a temporary database: unpaid without a gateway, UPI link stays unpaid, bad signature rejected. It was not re-run on 2026-11-12. No live Razorpay or UPI call was made. `LAUNCH.md` still says payment is not implemented. That sentence is older than the fee module. The accurate statement is: a local unpaid-by-default ledger exists; collection was not verified.

### Assisted fill and the universal agent

See section 5.

### Mobile UI

`_uses_mobile_nav` and `add_mobile_nav` in `src/main.py`. `test_mobile_ui.py` passed on 2026-11-05. The untracked JPEG and PNG files under `FormBharat_UI_References/` were not opened. Their presence is not proof that the screens match them. Count of WhatsApp JPEGs in git status: 29, plus `RRB_screen_flow.png`.

### Production configuration

`serve` uses Waitress when `FORMBHARAT_ENV=production`, and forces `DEBUG` false. `load_settings` defaults host `0.0.0.0` and port `5000`. `LAUNCH.md` says no public deployment was verified. This audit did not deploy.

## 5. Universal AI agent, P0 through P5, plus Batch 1

All of this is on the working tree. It is not in HEAD unless the path is also a modified tracked file.

### P0

`network_decision`, `ActionGateway`, `classify_action`, and `assess_progression` are in `src/app/safety_controller.py`. `PERMIT_SECONDS = 8.0`.  
`BrowserSession._show_handoff` sets the actor to human and clears the network permit. `resume` continues only after the resume control and a clear page.  
OTP, CAPTCHA, password, payment, and final Submit stay out of the automatic actions. A human POST inside the paused Edge window is still blocked. That limitation was not removed.

### P1

`understand_field` in `src/app/field_understanding.py` is the shared Hindi-English reading. Ambiguous relatives stay empty. It is used by the workflow, field analyzer, profile matcher, and profile parts.

### P2

`WorkflowSession`, `question_for`, `plan_page`, and `walk_pages` are in `src/app/form_workflow.py`. Answers stay on the session. They are not written into the permanent profile. Protected words are not requested.

### P3

`choose_page`, `browser_actions`, and `step` are in `src/app/generic_executor.py`. Sarathi URL preference runs only when `learner=True`.  
`complete` in `src/app/model_client.py` raises before any network call when the model name or key is empty.

### P4

`needs_vision`, `apply_vision`, and `observe` are in `src/app/page_observation.py`. A suggestion cannot click by coordinates. Stale, unreadable, ambiguous, mismatched, and protected suggestions fail closed.  
`BrowserSession._read_screenshot` does not call a model. `vision_reader` is optional. Missing reader means `vision_unavailable`. No paid vision API is enabled.

### P5

`src/app/p5_validation.py` and `src/app/test_p5_validation.py` run local HTML fixtures through the shared functions. They do not submit a government form.

### Batch 1, as it stands after the integration fix

Verified in the current source:

- Password reset is held. No fake email channel was added.
- `_actions_for_plan` in `browser.py` keeps type and select actions when the plan stop is `need_answer`. It drops Next. `_apply_universal_workflow` performs that filtered list, then breaks, clears the network permit, and does not click Next.
- A session answer without a profile key is still emitted by `browser_actions` when `source` is `session`. `_perform_action` types that action value only for `source == "session"`. It does not copy the answer into the saved profile.
- `fill_form` skips a text, textarea, or select value that is already the same and records reason `already shown`. `apply_filled` still skips a live DOM value that already matches, through `_same_value`.
- `plan_attachments` calls `attachment_permission` before it copies a file. Consent must match the page URL, field, document id, and profile id. The document must be verified and owned by that profile. An ambiguous upload label is not attached.
- `attach_files` refuses a file unless permission is `verified_owned_and_consented`, the page URL matches, and the path is inside `prepared_dir`.

The offline test `test_live_executor_runs_safe_fields_and_does_not_click_next` calls `_actions_for_plan` and a stubbed `_perform_action`. It does not open Edge and type into a real page. The Edge regression tests that did open Edge are a different set. They passed on 2026-11-06. They were not repeated on 2026-11-12.

## 6. Tests and the results that were actually run

There is no `pytest.ini`. Tests are run from `src` with `py -3 -m pytest`.

This 2026-11-12 audit did not start a new pytest process. The results below are from earlier commands on this same working tree, after the Batch 1 integration code was present and before any later commit. HEAD is still `b88b7ea`. No commit has landed since those runs.

### 2026-11-06, after the integration fix

Command included Batch 1, password-reset hold, attachment permission, form attachments, fill engine, generic executor, workflow, P5, page observation, field understanding, safety controller, P0 agent safety, same-edge handoff, Gemini operator, profile matcher, and rendered assist. The public `example.com` test was deselected.

Result: **159 passed, 0 failed, 1 deselected**, about 438 seconds.

### 2026-11-06, narrower run just after the session-answer fix

**41 passed, 0 failed.** Files: Batch 1 integration, form attachments, fill engine, generic executor, workflow, password-reset hold.

### 2026-11-06, first integration run, before that fix

**2 failed, 39 passed** in the same file set. Failures were `test_a_session_answer_updates_only_the_related_field` and `test_attachment_consent_does_not_survive_another_page`. Both were fixed before the 41-pass and 159-pass runs. They are not open failures.

### 2026-11-05, before Batch 1 integration

A broad offline command, excluding the public-page test, reported **352 passed, 1 deselected, 12 warnings**. Warnings were `datetime.utcnow()` in `document_vault.py`. That run did not include Batch 1 integration tests, because those tests did not exist yet. It is history, not the result for today's tree.

### 2026-10-16, written in `PROJECT_STATUS.md`

The file says `py -3 -m pytest app -q --tb=line` passed 200 tests. This audit did not re-run that full directory. The number is a document claim.

### Not run, on purpose

- `test_profile_media.py` imports `src/main.py`, and `main.py` calls `load_env_file()` on the real `.env`. It was not run, so the `.env` contents were not read.
- The real `formbharat.db` was not used. Guardian migration tests use a temporary database and include a guard that fails if the real file is opened. That guard passed inside the 2026-11-05 run.
- No government portal, Gemini live call, or Razorpay call was made.
- Full `pytest app` as one command was not run on 2026-11-12.

There are 47 `src/app/test_*.py` files on disk today.

## 7. Master Bible

File: `docs/📘 FormBharat Master Bible.pdf`  
It is untracked. Size previously measured: 2,657,890 bytes. It is not encrypted. It uses FlateDecode. No PDF library is installed. Nothing was installed for this audit. A stdlib inflate on 2026-11-05 did not produce readable requirement sentences. The file was not parsed again on 2026-11-12.

**Bible requirements were not matched, because the Bible text was not read.** No requirement was invented from it.

The eight phase names used above come from `PROJECT_SPEC.md` only.

## 8. Lists

### Complete enough to leave alone

These exist and their tests passed on the dates above. They should not be rebuilt.

- Local profile storage, five slots, and verified profile.
- Account registration and password-hash login.
- Password-reset hold until a real email channel exists.
- Document vault upload and profile-scoped read. Optional encryption.
- Vacancy CRUD and alerts. Explicit-criteria eligibility.
- Local application tracker and history.
- SSC/RRB local consent record, without live portal fill.
- ₹20 fee ledger that stays unpaid without a confirmed signature.
- P0 safety controller, network decision, and same-Edge handoff.
- P1 `understand_field`.
- P2 session questions and multi-page plan.
- P3 generic executor and model client that does not call the network without a key.
- P4 DOM-first observation and fail-closed vision.
- P5 local fixtures.
- Batch 1 integration: type/select before a question, no Next while a question is open, HTML already-shown skip, attachment consent fail-closed.
- CSRF and same-origin guard for form posts.
- Mobile navigation injection.
- Waitress branch for `FORMBHARAT_ENV=production`.

### Partial

- Assisted fill. Local and Edge paths exist. Live government submission does not.
- Document attachment. The consent gate is wired, but a normal assist still attaches nothing until that session grants consent for that page and field.
- Vision. Capture exists. No production reader.
- Vacancy discovery. Adapter hook only.
- Eligibility. Unknown without structured criteria.
- Tracker. Local labels only.
- OTR. Stored number only.
- Payment. Ledger only.
- Accounts. No emailed reset.
- Phase status documents. They contradict the code.
- Cross-origin iframes. Unreadable frames are skipped. The page fails closed only when no frame can be read.

### Not implemented

- Public deployment, custom domain, hosted database.
- Email delivery and email verification.
- Live SSC, RRB, Sarathi, or other government fill and submit.
- Official application-status sync.
- Notification sender for the tracker.
- Recovery of a lost document key.
- Paid vision model.
- A way for a person to submit OTP, CAPTCHA, or payment inside the paused Edge window without weakening the network guard.
- Master Bible compliance. The text was not available.

### Not verified

- Master Bible requirements.
- Whether UI reference images match the screens.
- Contents of `.env`, `formbharat.db`, and `documents\`.
- `test_profile_media.py`.
- A full `pytest app` run on 2026-11-12.
- Live Gemini, Razorpay, UPI, and government responses.
- That Edge itself types Applicant Name and Father Name while Town is still a question. The code path does call `_perform_action` for those type actions. The test used a stub, not a real page.
- Tesseract and Poppler on a production host. `LAUNCH.md` says OCR needs them. `test_document_reader.py` passed on 2026-11-05 on this machine. That was not repeated today.

## 9. Launch blockers

1. The launch-critical agent and safety files are uncommitted. HEAD is not the tree that was tested.
2. No verified public deployment.
3. Password reset cannot be turned back on until a real email channel exists. None is in the repo.
4. Live government portals are not assisted, and final Submit stays with the user.
5. The paused Edge window still cannot accept an OTP, CAPTCHA, or payment POST.
6. Vision fails closed when labels are missing.
7. Document attach fails closed until a matching verified-owner consent exists. That is safe, and it means automatic attachment is not a finished user flow.
8. Tracker status `submitted` must not be shown as an official submission.
9. Eligibility does not judge free-text vacancy rules.
10. Bible compliance is unknown.
11. Default development settings use host `0.0.0.0` and `debug` true. Production mode is a separate setting and was not deployed.
12. Playwright is imported by `browser.py` and is not pinned in `requirements.txt`.

## 10. Work that is already done and must not be repeated

Do not rebuild, revert, or redesign these unless a new defect is reproduced in the current code:

- The eight-phase names in `PROJECT_SPEC.md`. Do not invent a ninth phase.
- P0 network policy and handoff. Do not allow a protected POST during pause.
- P1 field understanding, including the rule that Father or Mother is filled only from confirming context.
- P2 questions that stay off the permanent profile.
- P3 separation of the generic step from the learner-licence prompt.
- P4 rule that vision only suggests a label and never clicks coordinates.
- P5 local fixtures and the decision not to call a paid vision API.
- Batch 1 password-reset hold.
- Batch 1 rule that a missing question does not delete safe type/select actions, and does not click Next.
- Batch 1 attachment rule: verified, owned, same-page consent, or no file.
- The ₹20 fee stays unpaid unless a real provider signature is checked. Do not mark fees paid by hand.
- Do not point tests at the real `formbharat.db` or read `.env` into a report.

## 11. Current file map

| Area | File | Symbol |
|---|---|---|
| Entry | `src/main.py` | `serve`, `local_assist_api`, `add_mobile_nav` |
| Safety | `src/app/safety_controller.py` | `network_decision`, `ActionGateway` |
| Browser | `src/app/browser.py` | `_actions_for_plan`, `_apply_universal_workflow`, `_show_handoff`, `attach_files`, `apply_filled` |
| Fields | `src/app/field_understanding.py` | `understand_field` |
| Workflow | `src/app/form_workflow.py` | `plan_page`, `grant_attachment` |
| Executor | `src/app/generic_executor.py` | `step`, `browser_actions` |
| Model | `src/app/model_client.py` | `complete` |
| Vision | `src/app/page_observation.py` | `observe` |
| HTML fill | `src/app/fill_engine.py` | `fill_form` |
| Attachments | `src/app/form_attachments.py` | `plan_attachments`, `attachment_permission` |
| Assist | `src/app/rendered_assist.py` | `assist_verified_profile` |
| Accounts | `src/app/accounts.py` | `reset_password`, `account_reset` |
| Profile | `src/app/profile.py` | `PROFILE_FIELDS` |
| Vault | `src/app/document_vault.py` | `register_document_vault` |
| Vacancy | `src/app/vacancy.py` | `discover_vacancies` |
| Eligibility | `src/app/eligibility.py` | `assess_eligibility` |
| Tracker | `src/app/application_tracker.py` | `create_application` |
| OTR | `src/app/board_registration.py` | `save_record` |
| Fee | `src/app/fill_fee.py` | `create_fee`, `confirm_razorpay_payment` |
| Roadmap | `PROJECT_SPEC.md` | eight phase names |
| Stale status | `PROJECT_STATUS.md`, `CURRENT_STATE.md`, `DECISIONS.md` | labels that disagree with the code |

## 12. Bottom line

FormBharat is a local Windows Flask application with a real profile, vault, vacancy book, tracker, account login, ₹20 fee ledger, and a guarded form agent. The agent work from P0 through Batch 1 is in the working tree and was exercised by the 159-test run on 2026-11-06. It is not committed. It is not a public launch, not a live government filer, and not a verified match to the Master Bible.

**Not Ready.**
