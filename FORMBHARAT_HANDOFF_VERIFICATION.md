# FormBharat handoff ZIP — verification

Date: 2026-12-07

The original archive was not overwritten:

`D:\form bharat\FormBharat_HANDOFF_20261206\FormBharat_developer_handoff.zip`

A byte copy of that archive and of `formbharat.bundle` was saved first, under the names `FormBharat_developer_handoff_checkpoint_67e6f73.zip` and `formbharat_checkpoint_67e6f73.bundle`. Git commit `67e6f73dfe18ed3b4174ce61a92317420821f6cf` was not amended or reset.

## 469 entries and 467 checksums

`MANIFEST.sha256` lists the 467 content files. The two extra ZIP entries are written after that list:

- `MANIFEST.sha256` — the checksum list itself
- `MANIFEST.sha256.sha256` — SHA-256 of that list

They are ZIP members so a reader can check the list. They are not rows inside the list, because the list cannot contain its own final bytes. Integrity is: every listed file matches, and the stored manifest hash matches the file.

## Archive contents that were checked

Present in the original ZIP: README, LAUNCH, PROJECT_SPEC, DECISIONS, PROJECT_STATUS, CURRENT_STATE, `.env.example`, both complete-project audit/history documents, production launch notes, integration inventory, launch baseline, Sarathi pilot JSON, universal-agent result files, agent/browser/safety/payment/vault/OCR source, the focused tests, all eight `backups\` folders, the git bundle, resume diagnostics, and the manifest.

## Git bundle

`git bundle verify` reported a complete history. A clone of the bundle into an empty folder restored commit `67e6f73dfe18ed3b4174ce61a92317420821f6cf` with 38 commits. The clone was deleted after that check. The bundle file was not replaced.

## Secrets

The original ZIP has no `.env`, no `*.db`, no `documents\`, and no `poc\`. A content scan found no private-key blocks, no `AIza` keys, no AWS access-key ids, and no assigned `GEMINI_API_KEY` / secret / document-key lines. Strings beginning `rzp_live_` appear only as fake test ids (`rzp_live_disabled`, `rzp_live_blocked`, `rzp_live_example`, and similar) used to assert that live Razorpay keys are refused. `test_password_reset_hold.py` is a test module. Its name contains the word password. It is not a credential file.

## Three failing tests — root causes

Re-run after the two small fixes below: **10 passed, 1 failed.** The remaining failure is the RTO test.

1. `test_local_success_starts_the_agent_once` — A second plain `POST /apply/1/fill` (no `resume=yes`, no `again=yes`) hit `claim_agent_start`, which raises `FillFeeError` (“already started”). `apply_fill` caught that error and called `continue_existing=True`, then still ran the fill, so the response was 200 and the agent started twice. The Resume and Again forms already send `resume=yes` or `again=yes`. The catch was wider than a lost-browser reopen. **Fixed** by letting that error reach the existing `ValueError` handler, which returns 400. Explicit resume/again is unchanged. Re-run passed. `test_started_app_reopen.py` still passed.

2. `test_a_radio_group_legend_checks_only_the_named_option` — ZIP code was filled. The Email radio stayed unchecked because `_fill_safe_profile_fields` skipped every `contact_preference` key before the radio writer. `understand_field` maps an Email/Phone radio to `contact_preference`, and only to a radio. **Fixed** so a radio or checkbox is filled when the saved preference matches that option. Text boxes are still skipped. A radio whose option is not the saved choice is skipped (`reason` contains “not chosen”), so the Phone radio and the terms checkbox stay clear. Re-run passed.

3. `test_portal_missing_source_leaves_rto_and_unknown_empty` — Local mock, not Sarathi. Options are a blank entry, Lucknow, and Kanpur. The profile district uniquely equals Lucknow, so `selectedIndex` becomes 1. `understand_field` returns no profile key for `licenceFromRTO`. `plan_page` then calls `_clerk_select`, which overrides that refusal when exactly one option contains the saved district, and returns `profile_key` `district`. `_perform_action` for `select` calls `_commit_select`, which writes the first `<select>` whose option text contains that value. That select is `licenceFromRTO`. The same rule is asserted by `test_a_full_application_fills_known_choices_and_does_not_stop_for_blanks`: district Fatehpur selects “RTO Fatehpur” when the other office does not contain Fatehpur, and `test_two_rto_offices_are_left_blank` leaves the control empty when both options contain the district. **Not changed.** Changing `_clerk_select` would break that passing contract. This failure is that contract applied to a unique match, not an unknown writer.

## What this follow-up changed

`src/app/apply_ui.py` and `src/app/browser.py` only. No OTP, CAPTCHA, payment, or final-submit path was automated. No live government site was opened.
