# FormBharat production launch checklist

This document prepares a launch. It does not deploy the application, enable Razorpay Live Mode, send email, or record a legal approval. Local tests do not make FormBharat production-ready.

`FORMBHARAT_ENV=production` refuses to start unless every item in the startup section is present. Development behavior is unchanged when `FORMBHARAT_ENV` is unset or `development`.

## Startup configuration

Set these in the process environment. Do not commit the values.

| Name | Production rule |
| --- | --- |
| `FORMBHARAT_ENV` | `production`. The Flask debugger stays off. Waitress serves the app. |
| `FORMBHARAT_DATABASE_PATH` | Absolute SQLite path outside the git checkout. The repository `formbharat.db` is refused. |
| `FORMBHARAT_STORAGE_DIR` | Absolute directory outside the git checkout. The server creates it if it is missing. |
| `FORMBHARAT_SECRET_KEY` | At least 32 characters. A missing key is refused, so a restart cannot silently rotate sessions. |
| `FORMBHARAT_DOCUMENT_KEY` | 32 bytes as 64 hex characters or url-safe base64. |
| `FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION` | `1`. Uploads stay blocked until the key is valid. |
| `HOST` | Bind address. Put TLS and public host checks on the reverse proxy. |
| `PORT` | Integer from 1 to 65535. |
| `FORMBHARAT_RAZORPAY_KEY_ID` | Test keys may be present. A value starting with `rzp_live` stops startup. |
| `FORMBHARAT_RAZORPAY_KEY_SECRET` | Server-only. Never send it to the browser. |

Session cookies are `HttpOnly` and `SameSite=Strict`. In production they are also `Secure`. Serve the site over HTTPS. A reverse proxy must not leave the app believing a public request is a local tunnel.

`/health` returns `status`, whether document uploads are encrypted, whether password reset is configured, and the checkout mode (`missing`, `test`, or `refused`). It does not return keys, paths, or personal data.

Production responses add `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store`.

Unsafe form and upload requests need the session CSRF token from `/api/csrf`. JSON APIs keep the existing same-origin and size limits. Error responses stay generic.

## Database deployment

1. Stop the application.
2. Copy the SQLite file with the application stopped so the copy is consistent. Keep that copy outside the git checkout and outside the document-key store.
3. Point `FORMBHARAT_DATABASE_PATH` at the new file. Start once and confirm `/health` returns `status` `ok`.
4. Schema updates run when the application opens the file. There is no separate migration command. Take the backup before the first start on a new version.
5. Restore by stopping the app and replacing the SQLite file with the backup. Do not copy a backup back over the repository `formbharat.db`.
6. Automated tests cannot open the repository database. Keep production data on the configured path only.

Legacy plaintext OCR and profile text are migrated to `FBTEXT1` when a valid key is present (backup first under `FormBharat_SECURE_BACKUPS`). A database backup is not an encryption-key backup. Keep `FORMBHARAT_DOCUMENT_KEY` outside the repository; a lost or rotated key cannot decrypt older ciphertext.

## Document key and file recovery

1. Generate the 32-byte key on the operator machine. Store it in a password manager or an offline copy that is not the git repository, the SQLite file, or the document directory.
2. Set `FORMBHARAT_DOCUMENT_KEY` and `FORMBHARAT_REQUIRE_DOCUMENT_ENCRYPTION=1` before the first production upload.
3. Back up `FORMBHARAT_STORAGE_DIR` and the SQLite file together. Restore both from the same moment. The key stays in its separate store.
4. Files with an `FBDOC1` header decrypt only with the key that wrote them. Files without that header stay in their original bytes and are not rewritten.
5. If the key is lost, encrypted documents and `FBTEXT1` values cannot be recovered. A replacement key does not open the old files. There is no master key and no in-database copy of the key.
6. The checkout file `formbharat-key-backup.txt` is **not** read by the application. An empty copy is only a placeholder and must not be treated as a key backup. Confirm the real key lives in a password manager or offline store outside git. Do not rotate or replace the live key to “fix” backup files — a new key cannot decrypt data sealed with the old key.

The application does not delete an account or export a user's data as a single package. Those procedures are not implemented.

## Payment, still in Test Mode

Live Mode is not enabled. Do not put live keys in the environment.

Before a later, separate decision to accept real money, confirm all of the following in Razorpay's own dashboard and in this code:

- Key id and secret are a pair, and the id does not start with `rzp_live` until that separate decision.
- The server checks the payment signature, amount of 2000 paise, and currency `INR`.
- The fee belongs to the signed-in profile and vacancy. One paid fee can start the agent once.
- A failed or cancelled checkout can be retried. A paid fee is not reused for a second start.
- There is no refund API and no webhook handler in this repository. Failed payments stay unpaid. Refunds would be a manual Razorpay dashboard action until a handler exists.
- The browser receives the test key id only. The secret stays on the server.

Until that work exists, production may run with no Razorpay keys. Checkout then stays `missing` and the fill is not paid.

## Email and password reset

Password reset stays disabled until `accounts.set_email_sender` is given a real sender. That function is how a provider is attached. No provider account is configured here.

A future sender must:

- send only to an address the user has already verified;
- deliver a one-time link whose token is stored as a hash, expires, and cannot be reused;
- use the same response for an unknown address and a known address;
- keep the existing request rate limit;
- leave `reset_password()` closed so a caller cannot set a password directly.

Logout, password change, and a completed reset revoke the relevant session tokens. Do not send mail from this checklist.

## Operations

- Check `GET /health` after each start. Alert when it is down or when `document_uploads` is not `encrypted`.
- Keep Waitress or reverse-proxy logs. Do not log request bodies, passwords, session cookies, document contents, Aadhaar or PAN values, registration numbers, or payment secrets.
- Watch unpaid, failed, and cancelled fee rows. Watch upload responses that say the file was not saved.
- After each backup, confirm the SQLite copy and a storage copy exist, are outside the checkout, and are not the only copy of the document key.
- On a bad release, stop the process, restore the paired database and storage backups, and start the previous application version. Do not restore over the repository database.
- On a suspected leak, revoke `FORMBHARAT_SECRET_KEY` by replacing it and restarting, which signs everyone out. Replace the document key only for future uploads; say plainly that old encrypted files still need the old key. Disable Razorpay keys in the provider dashboard.

## Hosting shape

The app is a Flask process on Waitress. Python 3.13 is the version used in this workspace. SQLite and the document directory must be on persistent disk on the same machine. Playwright drives a local Microsoft Edge window for Assisted Filling, so that step needs a Windows desktop session with Edge installed, not a headless container. Tesseract is required for OCR and is not a Python package. There is no separate worker queue. Memory must hold one browser plus the Flask process; size it from a real filled form, not from the health check.

HTTPS, the domain name, and certificate renewal belong on the reverse proxy. This repository does not buy or configure them.

## Legal and permission items still open

No privacy policy, terms of use, retention schedule, or account-closure flow is published from this repository. No MeitY or other government permission is recorded here. A lawyer needs to review the DPDP Act 2023 duties, payment and refund wording, and whether assisted use of a government website needs that site's permission. Do not describe those reviews as complete.

## Fee amount note

Owner decision (2026-12-02): the assisted autofill fee is **₹20** (`FEE_RUPEES = 20`, `FEE_PAISE = 2000`) per application. Code, UI, Razorpay amount checks, UPI links, and payment tests use this amount. Do not change it without an explicit owner decision and a matching update to Razorpay amount checks, UPI links, UI copy, and tests.

## Portal compatibility honesty

Practice HTML and offline Sarathi mapping tests are not production portal certification. Treat live SSC, RRB, Sarathi/Parivahan, state portals, and scholarship sites as **NOT TESTED** for launch certification until an authorized interactive session produces field-level evidence. Do not advertise universal government-site support.

## External blockers before public launch

1. Fee amount is owner-confirmed at **₹20** (see Fee amount note). Retire any external product copy that still says ₹15.
2. Razorpay: Test Mode only in this repository. Live keys (`rzp_live…`) are refused at startup. Enabling Live Mode is a separate owner decision plus dashboard configuration. No webhook/refund API is implemented.
3. Email/password-reset sender is not configured (`accounts.set_email_sender`).
4. Production host: `FORMBHARAT_ENV=production` paths, secret, document key, HTTPS reverse proxy, persistent disk, Windows Edge for Assisted Filling, Tesseract/Poppler.
5. Legal: privacy policy, terms, DPDP duties, MeitY/other permissions if counsel advises they apply — none are claimed here.
6. Live government portal sessions with user-authorized accounts for field-level certification.

## Workflow the code already enforces

Registration and login use a revocable server session. A new account does not receive an old profile. Documents are accepted only for an owned slot, and production startup requires encryption. Vacancy eligibility can return eligible, not eligible, or information required. The ₹20 fee is checked before assisted filling. The agent attaches a verified file only after consent for that page, field, document, and profile. OTP, CAPTCHA, passwords, portal payment, and final Submit stay with the person. The tracker marks Submitted only after that person confirms. An application number is stored only with the owner's permission. Assisted filling cannot mark Submitted by itself.

## Health check

`GET /health` must return `status` `ok` after production start. Confirm `document_uploads` is `encrypted` and checkout mode is not unexpectedly `refused`. The response must not include keys, paths, or personal data.
