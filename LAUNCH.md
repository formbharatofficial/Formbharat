# FormBharat launch readiness

Point 15 launch checks, backup steps, and the Go/No-Go limits are in `docs/PRODUCTION_LAUNCH.md`. This file is the earlier local checklist. It is not a claim that a public deployment has succeeded.

## Ready

- The application starts from `python src/main.py`.
- `FORMBHARAT_ENV=production` uses Waitress and does not enable the Flask debugger.
- Local development still uses the Flask development server when `FORMBHARAT_ENV` is unset or `development`.
- `HOST` and `PORT` come from the environment. Defaults remain `0.0.0.0` and `5000`.
- Runtime dependencies are listed in `requirements.txt`.
- Optional database and document-storage locations are `FORMBHARAT_DATABASE_PATH` and `FORMBHARAT_STORAGE_DIR`. Unset values keep the existing local files.
- `.env.example` documents the settings and contains no credentials.
- `.replit` starts the app in production mode. Replit supplies `PORT`.
- Mobile navigation, form CSRF, and the local verified-profile fill path have tests.
- OTP, CAPTCHA, verification codes, and final form submission stay user-controlled.
- Local browser tests use installed Microsoft Edge. Playwright Chromium is not required.

## Launch readiness (this checkout)

Status: **CONDITIONALLY READY** for a restricted owner-controlled pilot on this Windows host — not certified for public “universal government form” marketing. Privacy/Terms draft pages, account export/delete APIs, durable non-PII site_knowledge, and Gemini honesty fixes are in the working tree (awaiting owner commit approval).

Verified in this mission (evidence in batched pytest runs): AI-first understand/plan wiring, practice Browser E2E fill/readback/upload, payment/security unit gates. Live Gemini API success is only claimed when `FORMBHARAT_LIVE_GEMINI=1` optional tests pass — RecordingProvider is not live proof. Live SSC/RRB/Sarathi/state portals remain **NOT TESTED** as production certification. Owner-confirmed fee is **₹20** (see `docs/PRODUCTION_LAUNCH.md`).

## Not yet ready

- No public deployment has been performed or verified from this repository.
- No custom domain or DNS is configured.
- No hosted production database is configured. The default is still the local SQLite file.
- OCR needs the Tesseract program, and PDF OCR needs Poppler's `pdftoppm`, installed on the host. Those are not Python packages.
- Razorpay Live Mode, email password-reset sender, and legal/MeitY reviews are owner/external blockers.
- Legal, business, and store-listing approvals are outside the repository.
- Accounts can register and log in. A new account does not receive old profile slots. Only an empty slot can be claimed, and only with `FORMBHARAT_SLOT_CLAIM_CODE` plus an explicit confirmation.
- New documents and sensitive profile/OCR text are encrypted when `FORMBHARAT_DOCUMENT_KEY` is a valid 32-byte key (64 hex or url-safe base64). Set `FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION=1` to reject writes when that key is missing — plaintext is never saved as a fallback. Existing document files without `FBDOC1` stay readable and are not rewritten. Profile fields, `verified_profile.data`, field-check comparison values, and legacy OCR text without `FBTEXT1` are sealed at rest (startup migration after a timestamped backup under `FormBharat_SECURE_BACKUPS` next to the checkout). A lost key cannot be recovered, and a new key does not open values written with the old key. Temporary OCR files are deleted after reading. Downloads are decrypted in memory and are not written back. The file `formbharat-key-backup.txt` in the checkout is ignored by the app; if it is empty it is not a backup — keep the real key in a password manager or offline store outside git, and never rotate the live key just to fill that file.
- Vacancy eligibility text is not an automatic pass or fail. Only an explicit criteria list can be compared, and a missing list stays unknown.
- Live government-site filling, payments, and a public deployment are not implemented.
- The browser test uses installed Edge through Playwright. Chromium download is not required.
