import hashlib
import os
import queue
import re
import secrets
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urljoin, urlsplit

from app.safety_controller import (
    FINAL_CUE_PATTERN,
    PROTECTED_CONTEXT_PATTERN,
    ActionGateway,
    _plain_path,
    _append_diag_jsonl,
    append_auto_resume_log,
    append_network_guard_log,
    append_safety_pause_diagnostic,
    sanitize_diagnostic_url,
    build_safety_pause_record,
    handoff_reason,
    network_decision,
    new_network_permit,
    permits_page_update,
)

_HIDE_WEBDRIVER_JS = """
Object.defineProperty(Navigator.prototype, "webdriver", {
  get: function () { return undefined; },
  configurable: true
});
"""


def hide_webdriver_enabled():
    """Hide the automation flag unless FORMBHARAT_HIDE_WEBDRIVER=0."""
    return os.environ.get("FORMBHARAT_HIDE_WEBDRIVER", "").strip() != "0"


def _is_sarathi_host(url):
    host = urlsplit(str(url or "")).netloc.lower().split("@")[-1].split(":")[0]
    return host == "sarathi.parivahan.gov.in"


def _is_otp_endpoint(url):
    return "getotpfromsarathi.do" in urlsplit(str(url or "")).path.lower()


def _diag_name(name):
    text = " ".join(str(name or "").split())[:80]
    if not text or re.search(r"\d{6,}", text):
        return ""
    return text


def _post_parameter_names(body, content_type=""):
    """Names only. Empty names are listed separately. Values are never returned."""
    if isinstance(body, bytes):
        text = body.decode("utf-8", "replace")
    else:
        text = str(body or "")
    ctype = str(content_type or "").lower()
    names = []
    empty = []

    def add(name, blank):
        cleaned = _diag_name(name)
        if not cleaned:
            return
        if cleaned not in names:
            names.append(cleaned)
        if blank and cleaned not in empty:
            empty.append(cleaned)

    if "multipart/form-data" in ctype:
        for name in re.findall(r'name="([^"]*)"', text):
            add(name, False)
        return names, empty
    if "application/json" in ctype:
        import json
        try:
            data = json.loads(text)
        except Exception:
            data = None
        if isinstance(data, dict):
            for key, value in data.items():
                blank = value is None or (isinstance(value, str) and not value.strip())
                add(key, blank)
        return names, empty
    for name, value in parse_qsl(text, keep_blank_values=True):
        add(name, not str(value).strip())
    return names, empty


def _header_names(headers):
    found = []
    for key in headers or {}:
        name = str(key or "").strip().lower()
        if name and name not in found and not re.search(r"\d{6,}", name):
            found.append(name[:60])
    return sorted(found)


def _cookie_names(cookie_header):
    names = []
    for part in str(cookie_header or "").split(";"):
        name = _diag_name(part.split("=", 1)[0].strip())
        if name and name not in names:
            names.append(name)
    return names


def classify_otp_response(status, text):
    """Map a response to a class. The response text itself is not kept."""
    folded = " ".join(str(text or "").casefold().split())
    if (
        "valid captcha" in folded
        or "invalid captcha" in folded
        or "enter the captcha" in folded
    ):
        return "invalid_captcha"
    if "bad request" in folded or "cannot be processed" in folded:
        return "bad_request"
    if (
        "otp has been sent" in folded
        or "otp sent" in folded
        or "sms sent" in folded
        or "has been sent to" in folded
    ):
        return "otp_sent"
    return "other"


_NAVIGATION_ACTIONS = {"click", "close"}
_FIELD_ACTIONS = {"type", "select", "check", "attach"}
_BROWSER_SOURCE_PATH = str(Path(__file__).resolve())


def _file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


try:
    _BROWSER_IMPORT_SHA256 = _file_sha256(_BROWSER_SOURCE_PATH)
except OSError:
    _BROWSER_IMPORT_SHA256 = ""


def runtime_fingerprint():
    """Compare the browser.py bytes imported by this process with the file on disk.

    The loaded hash is taken once, when this module is imported. A later edit
    on disk makes match false until the process imports the file again.
    """
    try:
        disk = _file_sha256(_BROWSER_SOURCE_PATH)
    except OSError:
        disk = ""
    loaded = _BROWSER_IMPORT_SHA256
    return {
        "pid": os.getpid(),
        "loaded_source": _BROWSER_SOURCE_PATH,
        "loaded_sha256": loaded,
        "disk_sha256": disk,
        "match": bool(loaded) and loaded == disk,
    }


class BrowserCaller:
    """Run Edge work on one thread.

    Waitress serves each click on a different thread. Playwright only
    allows the thread that opened Edge to touch that window.
    """

    def __init__(self):
        self._queue = queue.Queue()
        self._thread = None
        self._lock = threading.Lock()
        self._pumps = []
        self._pump_lock = threading.Lock()

    def register_idle_pump(self, pump):
        """Watch one live page while this thread is between calls.

        Only the Playwright-owning thread may register. A session opened on
        a test thread stays out of this loop so two threads never share it.
        """
        if self._thread is None or threading.current_thread() is not self._thread:
            return False
        with self._pump_lock:
            if pump not in self._pumps:
                self._pumps.append(pump)
        return True

    def unregister_idle_pump(self, pump):
        if pump is None:
            return
        with self._pump_lock:
            self._pumps = [item for item in self._pumps if item is not pump]

    def _run_idle_pumps(self):
        with self._pump_lock:
            pumps = list(self._pumps)
        for pump in pumps:
            try:
                pump()
            except Exception:
                continue

    def _loop(self):
        # Playwright route handlers run only while this thread is inside a
        # Playwright call. queue.get() with no timeout left Generate OTP and
        # every other request pending for the whole handoff. While a page is
        # open, wake often and pump. A request that was already stuck is
        # released on the next pump by the same guard (continue or abort).
        while True:
            with self._pump_lock:
                has_pumps = bool(self._pumps)
            try:
                item = self._queue.get(timeout=0.05 if has_pumps else 0.5)
            except queue.Empty:
                self._run_idle_pumps()
                continue
            func, args, kwargs, box = item
            try:
                box["result"] = func(*args, **kwargs)
            except BaseException as exc:
                box["error"] = exc
            box["ready"].set()

    def _ensure(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._loop,
                name="formbharat-browser",
                daemon=True,
            )
            self._thread.start()

    def call(self, func, *args, **kwargs):
        self._ensure()
        if threading.current_thread() is self._thread:
            return func(*args, **kwargs)
        box = {"ready": threading.Event()}
        self._queue.put((func, args, kwargs, box))
        box["ready"].wait()
        if "error" in box:
            raise box["error"]
        return box["result"]


browser_calls = BrowserCaller()


def _district_needles(value):
    text = " ".join(str(value or "").split())
    folded = re.sub(r"(.)\1+", r"\1", text, flags=re.IGNORECASE)
    needles = []
    for item in (text, folded):
        if item and item.casefold() not in {needle.casefold() for needle in needles}:
            needles.append(item)
    return needles


# Shared by select writers. Exact option wins. Two partial matches stay blank.
_SELECT_HELPERS_JS = """
const fbFold = (value) => String(value || "").replace(/\\s+/g, " ").trim().toLowerCase();
const fbPlaceholder = (text) => {
  const folded = fbFold(text);
  return !folded || folded === "select" || folded.startsWith("select ") || folded.startsWith("--") || folded.startsWith("choose ");
};
const fbChooseOption = (select, needles) => {
  const list = Array.isArray(needles) ? needles : [needles];
  for (const needle of list) {
    const want = fbFold(needle);
    if (!want || want.startsWith("--")) continue;
    const matches = [];
    for (const option of Array.from(select.options || [])) {
      const text = fbFold(option.text);
      const value = fbFold(option.value);
      if (fbPlaceholder(text)) continue;
      const exact = text === want || value === want;
      if (exact || text.includes(want)) matches.push({option, exact});
    }
    const exacts = matches.filter((item) => item.exact);
    if (exacts.length === 1) return exacts[0].option;
    if (exacts.length > 1) return null;
    if (matches.length === 1) return matches[0].option;
  }
  return null;
};
const fbIsCascade = (select) => {
  const handler = String(select.getAttribute("onchange") || select.onchange || "");
  if (!/submit\\s*\\(/.test(handler)) return false;
  let labelled = "";
  if (select.id) {
    const lab = document.querySelector('label[for="' + String(select.id).replace(/"/g, "") + '"]');
    if (lab) labelled = String(lab.innerText || "");
  }
  const parent = select.closest("tr, label, li");
  const row = parent ? String(parent.innerText || "").slice(0, 160) : "";
  const idn = [select.id, select.name, select.getAttribute("aria-label") || "", row, labelled].join(" ").toLowerCase();
  // stfNameId / stName is the state picker on stateSelection.do.
  if (!/state|district|stcode|stcd|stfnameid|\\bstname\\b/.test(idn)) return false;
  const form = select.form;
  if (!form) return false;
  const blob = ((form.getAttribute("action") || "") + " " + (form.id || "") + " " + (form.getAttribute("name") || "")).toLowerCase();
  if (/payment|paynow|finalsubmit|password|passwd/.test(blob)) return false;
  return true;
};
const fbArmCascade = (select) => {
  if (!fbIsCascade(select)) return false;
  select.form.setAttribute("data-fb-permit", "1");
  return true;
};
const fbApplySelect = (select, option) => {
  const current = select.options[select.selectedIndex];
  if (current && fbFold(current.text) === fbFold(option.text) && String(select.value) === String(option.value)) return "already";
  select.value = option.value;
  fbArmCascade(select);
  if (typeof select.onchange === "function") {
    select.onchange();
  } else {
    select.dispatchEvent(new Event("input", { bubbles: true }));
    select.dispatchEvent(new Event("change", { bubbles: true }));
    if (window.jQuery) {
      try { window.jQuery(select).trigger("change"); } catch (error) {}
    }
  }
  return "set";
};
"""


def _same_value(observed, expected, fold=False):
    """Whether the page already shows the value; choices ignore doubled letters."""
    if observed is None:
        return False
    seen = " ".join(str(observed).split()).casefold()
    want = " ".join(str(expected).split()).casefold()
    if fold:
        seen = re.sub(r"(.)\1+", r"\1", seen)
        want = re.sub(r"(.)\1+", r"\1", want)
    return seen == want


class Browser:
    """Open a URL in Chromium and return the rendered page HTML.

    This step only reads the page. It does not fill fields, enter
    OTP or CAPTCHA, or submit a form.
    """

    _EDGE_EXECUTABLE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

    @staticmethod
    def resolve_browser_executable():
        """Prefer installed Edge. On a machine without that path, use Chrome.

        Windows keeps the Edge path. This does not switch the owner's PC to
        another browser when Edge is installed.
        """
        candidates = []
        env = os.environ.get("FORMBHARAT_BROWSER_EXECUTABLE", "").strip()
        if env:
            candidates.append(env)
        candidates.append(Browser._EDGE_EXECUTABLE)
        candidates.extend((
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            "/usr/bin/microsoft-edge",
            "/usr/bin/microsoft-edge-stable",
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
        ))
        for path in candidates:
            if path and os.path.isfile(path):
                return path
        return ""

    @staticmethod
    def _launch_kwargs(headless):
        kwargs = {"headless": bool(headless)}
        executable = Browser.resolve_browser_executable()
        if executable:
            kwargs["executable_path"] = executable
        args = []
        if os.name != "nt":
            args.extend(["--no-sandbox", "--disable-dev-shm-usage"])
        if hide_webdriver_enabled():
            args.append("--disable-blink-features=AutomationControlled")
        if args:
            kwargs["args"] = args
        return kwargs

    def open(self, url):
        if not isinstance(url, str) or not url.strip():
            raise ValueError("url must be a non-empty string")

        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**Browser._launch_kwargs(True))
            try:
                page = browser.new_page()
                page.goto(url, wait_until="load")
                return page.content()
            finally:
                browser.close()


class BrowserSession:
    """Keep one Edge page open and reread its current DOM.

    open() accepts a local file or an http(s) form page. A website opens
    in a visible window. read_current() does not navigate, click, type,
    or submit. close() ends the browser process.
    """

    def __init__(self):
        self._playwright = None
        self._browser = None
        self._page = None
        self._prepared_dirs = []
        self.url = None
        self._handoff_required = False
        self._handoff_origin = ""
        self._actor = "ai"
        self._navigation_idle = False
        self._handoff_secret = secrets.token_hex(16)
        self._pause_reason = ""
        self._planned_url = None
        self._planned_marker = None
        self._network_blocked = False
        self._submission_blocked = False
        self._network_permit = None
        self._opening = False
        self._opening_used = False
        self._context = None
        self._idle_pump_cb = None
        self._auto_resume_fires = 0
        self._auto_resume_consumed = False
        self._auto_saw_protected = False
        self._auto_pause_url = ""
        self._auto_pause_was_challenge = False
        self._auto_tick_at = 0.0
        self._auto_resume_running = False
        self._auto_resume_pending_reset = False
        self._auto_watch_at = 0.0
        self._auto_logged_hold = ""
        self._auto_stop_logged = False
        self._resume_profile = None
        self._resume_learner_choice = None
        self._resume_profile_id = None
        self._resume_board_context = None
        self._resume_registration_identity = None
        self._satisfied = []
        self._skipped = []
        self._registration_done = set()
        self.registration_note = ""
        self._last_safety_pause = None

    def field_report(self):
        """Fields left as they were: already correct, or skipped with a reason."""
        return {"satisfied": list(self._satisfied), "skipped": list(self._skipped)}

    def last_safety_pause(self):
        """Most recent redacted safety-pause diagnostic, if any."""
        return dict(self._last_safety_pause) if isinstance(self._last_safety_pause, dict) else None

    def _reset_report(self):
        self._satisfied = []
        self._skipped = []

    def _skip(self, target, reason):
        entry = {"field": str(target or "")[:80], "reason": reason, "message": handoff_reason(reason)}
        if entry not in self._skipped:
            self._skipped.append(entry)

    def _mark_satisfied(self, target):
        field = str(target or "")[:80]
        if field not in self._satisfied:
            self._satisfied.append(field)

    def _browser_alive(self):
        try:
            if self._browser is None or not self._browser.is_connected():
                return False
            for context in self._browser.contexts:
                for page in context.pages:
                    if not page.is_closed():
                        return True
            return False
        except Exception:
            return False

    def _drop_browser(self):
        browser_calls.unregister_idle_pump(getattr(self, "_idle_pump_cb", None))
        self._idle_pump_cb = None
        self._log_auto_stop_once()
        browser = self._browser
        playwright = self._playwright
        self._browser = None
        self._page = None
        self._context = None
        self._playwright = None
        try:
            if browser is not None:
                browser.close()
        except Exception:
            pass
        try:
            if playwright is not None:
                playwright.stop()
        except Exception:
            pass

    def _start_browser(self):
        from playwright.sync_api import sync_playwright

        self._drop_browser()
        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(
            **Browser._launch_kwargs(str(self.url or "").lower().startswith("file:"))
        )
        self._context = self._browser.new_context(service_workers="block")
        if hide_webdriver_enabled():
            self._context.add_init_script(_HIDE_WEBDRIVER_JS)
        self._install_otp_request_log(self._context)
        self._context.route("**/*", self._guard_network_request)
        if not hasattr(self._context, "route_web_socket"):
            raise RuntimeError("Browser network guard requires Playwright WebSocket routing support")
        self._context.route_web_socket("**/*", self._guard_web_socket)
        self._page = self._context.new_page()
        self._remember_webdriver()
        secret = self._handoff_secret
        self._page.add_init_script("""
            (() => {
                const secret = "%s";
                let humanHandoff = false;
                let resumeRequested = false;
                window.__fbSafetyActive = true;
                const formPermitted = (form) => {
                    if (humanHandoff || !form || form.getAttribute("data-fb-permit") !== "1") return false;
                    form.removeAttribute("data-fb-permit");
                    return true;
                };
                const explain = () => {
                    window.__fbSafetyStop = "Automation cannot submit this form.";
                };
                const token = (text, word) => new RegExp("(^|[^a-z])" + word + "([^a-z]|$)").test(text);
                const clearStuckLoading = () => {
                    try {
                        document.querySelectorAll(
                            ".blockUI, .blockOverlay, .ui-widget-overlay, .modal-backdrop"
                        ).forEach((el) => el.remove());
                        document.querySelectorAll("body *").forEach((el) => {
                            const text = String(el.innerText || "").replace(/\\s+/g, " ").trim();
                            if (text !== "Loading..." && text !== "Loading") return;
                            const style = getComputedStyle(el);
                            if (style.position === "fixed" || style.position === "absolute") el.remove();
                        });
                        if (window.jQuery && jQuery.unblockUI) jQuery.unblockUI();
                    } catch (e) {}
                };
                let loadingWatch = null;
                let lastHumanChallenge = 0;
                const armLoadingWatch = () => {
                    if (loadingWatch) return;
                    let seenAt = 0;
                    loadingWatch = setInterval(() => {
                        if (!humanHandoff) return;
                        // Generate OTP / Submit OTP needs its Loading overlay.
                        // Clearing it early makes the portal open the form from the start.
                        if (lastHumanChallenge && Date.now() - lastHumanChallenge < 20000) return;
                        const blocked = document.querySelector(".blockUI, .blockOverlay")
                            || Array.from(document.querySelectorAll("body *")).some((el) => {
                                const text = String(el.innerText || "").replace(/\\s+/g, " ").trim();
                                return text === "Loading..." || text === "Loading";
                            });
                        if (!blocked) { seenAt = 0; return; }
                        if (!seenAt) seenAt = Date.now();
                        // Portal blockUI often never clears when a request is aborted.
                        if (Date.now() - seenAt >= 20000) {
                            clearStuckLoading();
                            seenAt = 0;
                        }
                    }, 1000);
                };
                // During handoff the person owns the page: allow Submit except payment/password/final.
                // CAPTCHA/OTP forms are always allowed for the person.
                const markHumanOtp = () => {
                    humanHandoff = true;
                    lastHumanChallenge = Date.now();
                    window.__fbHumanOtpAt = Date.now();
                    document.cookie = "fb_human_otp=1; path=/; max-age=180; samesite=lax";
                };
                const humanMaySubmit = (form) => {
                    if (!form || !form.querySelectorAll) return false;
                    const bits = [form.getAttribute("action") || "", form.id || "", form.getAttribute("name") || ""];
                    form.querySelectorAll("input, button, textarea").forEach((el) => {
                        bits.push(el.name || "", el.id || "", el.getAttribute("aria-label") || "", el.getAttribute("placeholder") || "");
                        if (el.tagName === "BUTTON" || el.type === "submit" || el.type === "button") {
                            bits.push(el.textContent || el.value || "");
                        }
                    });
                    const text = bits.join(" ").toLowerCase();
                    if (["payment", "paynow", "pay", "final", "finalsubmit", "password", "passwd", "signup", "createaccount"].some((word) => token(text, word))) return false;
                    if (!humanHandoff && !window.__fbNavigationIdle) return false;
                    if (/\\botp\\b|captcha|one[- ]?time|one-time-code/.test(text)) return true;
                    return true;
                };
                document.addEventListener("submit", (event) => {
                    if (humanMaySubmit(event.target) || !window.__fbSafetyActive || formPermitted(event.target)) return;
                    event.preventDefault(); event.stopImmediatePropagation(); explain();
                }, true);
                document.addEventListener("keydown", (event) => {
                    if (!window.__fbSafetyActive || event.key !== "Enter") return;
                    const form = event.target && event.target.form;
                    if (!form || humanMaySubmit(form)) return;
                    event.preventDefault(); event.stopImmediatePropagation(); explain();
                }, true);
                document.addEventListener("click", (event) => {
                    const resumeBtn = event.target && event.target.closest && event.target.closest("#formbharat-resume");
                    if (resumeBtn && event.isTrusted) {
                        event.preventDefault();
                        event.stopPropagation();
                        resumeRequested = true;
                        window.__fbResumePending = true;
                        resumeBtn.textContent = "Selected — अब FormBharat";
                        const tip = document.getElementById("formbharat-safety-text");
                        if (tip) {
                            tip.textContent = (
                                "Edge Resume मिल गया। अब FormBharat टैब खोलकर «जारी रखो (Resume)» दबाएँ — "
                                + "सिर्फ Edge Resume से Agent आगे नहीं बढ़ता। वही Edge खुला रखें।"
                            );
                        }
                        return;
                    }
                    const btn = event.target && event.target.closest && event.target.closest(
                        "button, input[type=submit], input[type=button], a"
                    );
                    if (!btn) return;
                    const label = String(btn.innerText || btn.value || "").toLowerCase();
                    if (/(generate|send|resend|submit)\\s*otp|captcha/.test(label)) {
                        markHumanOtp();
                        const form = btn.form || (btn.closest && btn.closest("form"));
                        if (form) form.setAttribute("data-fb-permit", "1");
                        armLoadingWatch();
                    }
                    if (!humanHandoff || !event.isTrusted) return;
                }, true);
                const nativeSubmit = HTMLFormElement.prototype.submit;
                const nativeRequestSubmit = HTMLFormElement.prototype.requestSubmit;
                HTMLFormElement.prototype.submit = function() {
                    if (window.__fbSafetyActive && !humanMaySubmit(this) && !formPermitted(this)) { explain(); return; }
                    if (humanHandoff) armLoadingWatch();
                    return nativeSubmit.call(this);
                };
                HTMLFormElement.prototype.requestSubmit = function() {
                    if (window.__fbSafetyActive && !humanMaySubmit(this) && !formPermitted(this)) { explain(); return; }
                    if (humanHandoff) armLoadingWatch();
                    return nativeRequestSubmit.apply(this, arguments);
                };
                window.__fbBeginHandoff = (given, message) => {
                    if (given !== secret) return "denied";
                    humanHandoff = true;
                    armLoadingWatch();
                    // Do not clear Loading here. Sarathi Generate OTP needs that
                    // overlay; removing it at handoff start resets the portal and
                    // the SMS request never leaves the browser.
                    let box = document.getElementById("formbharat-safety-handoff");
                    if (!box) {
                        box = document.createElement("div");
                        box.id = "formbharat-safety-handoff";
                        box.setAttribute("role", "alert");
                        box.style.cssText = "position:fixed;z-index:2147483647;top:0;left:0;right:0;padding:14px;background:#fff3cd;color:#402d00;border:2px solid #8a6d00;font:16px sans-serif;pointer-events:none";
                        const text = document.createElement("div");
                        text.id = "formbharat-safety-text";
                        const button = document.createElement("button");
                        button.id = "formbharat-resume";
                        button.type = "button";
                        button.textContent = "Resume";
                        button.style.cssText = "pointer-events:auto;margin-top:8px";
                        box.append(text, button);
                        if (document.body) document.body.prepend(box);
                    }
                    const text = document.getElementById("formbharat-safety-text");
                    if (text) text.textContent = message;
                    return secret + ":ready";
                };
                window.__fbEndHandoff = (given) => {
                    if (given !== secret) return "denied";
                    humanHandoff = false;
                    resumeRequested = false;
                    window.__fbHumanOtpAt = 0;
                    document.cookie = "fb_human_otp=; path=/; max-age=0; samesite=lax";
                    const box = document.getElementById("formbharat-safety-handoff");
                    if (box && box.parentNode) box.parentNode.removeChild(box);
                    return secret + ":ended";
                };
                window.__fbConsumeResume = () => {
                    const chosen = resumeRequested;
                    resumeRequested = false;
                    return secret + ":" + (chosen ? "1" : "0");
                };
            })();
        """ % secret)
        self._arm_idle_watch()

    def _arm_idle_watch(self):
        """Keep route handlers and the handoff watcher alive between clicks."""
        browser_calls.unregister_idle_pump(getattr(self, "_idle_pump_cb", None))

        def pump():
            self._idle_pump()

        self._idle_pump_cb = pump
        self._auto_stop_logged = False
        browser_calls.register_idle_pump(pump)

    def _log_auto_stop_once(self):
        if getattr(self, "_auto_stop_logged", False):
            return
        if not getattr(self, "_handoff_required", False) and not getattr(self, "_auto_saw_protected", False):
            return
        self._auto_stop_logged = True
        self._log_auto_resume("stopped")

    def _idle_pump(self):
        """Pump Playwright, then look at the page. Never types or clicks here."""
        callback = getattr(self, "_idle_pump_cb", None)
        if not self._browser_alive():
            browser_calls.unregister_idle_pump(callback)
            self._log_auto_stop_once()
            return
        # Pump the page the person is on. A stored page that can no longer
        # wait must not skip route handlers for the page that replaced it.
        try:
            page = self._live_page()
        except Exception:
            page = self._page
        pumped = False
        if page is not None:
            try:
                # Short wait so timers and route handlers run. Does not focus a field.
                page.wait_for_timeout(30)
                pumped = True
            except Exception:
                pumped = False
        if not pumped:
            try:
                for context in list(self._browser.contexts):
                    for other in list(context.pages):
                        if other is page or other.is_closed():
                            continue
                        try:
                            other.wait_for_timeout(30)
                            self._page = other
                            pumped = True
                            break
                        except Exception:
                            continue
                    if pumped:
                        break
            except Exception:
                pass
        if not self._browser_alive():
            browser_calls.unregister_idle_pump(callback)
            self._log_auto_stop_once()
            return
        try:
            self._watch_handoff()
        except Exception:
            return

    def _protected_step_active(self, page):
        """True while a visible OTP/CAPTCHA step still belongs to the person.

        A hidden copy of those fields does not count. This check does not
        click, type, or change the page.
        """
        if page is None:
            return False
        if self._visible_generate_otp(page):
            return True
        if self._page_looks_like_otp_challenge(page):
            return True
        evidence = self._page_evidence(page)
        if evidence.get("has_unfilled_otp"):
            return True
        if not evidence.get("ll_final_captcha_only"):
            if evidence.get("has_unfilled_captcha"):
                return True
            if evidence.get("has_otp_control") or evidence.get("has_captcha_control"):
                return True
        from app.safety_controller import _page_is_clear

        clear, _reason = _page_is_clear(evidence)
        return not clear

    def _log_auto_resume(self, decision):
        if decision in {"still_protected", "still_on_pause"}:
            if getattr(self, "_auto_logged_hold", "") == decision:
                return
            self._auto_logged_hold = decision
        elif decision != "stopped":
            self._auto_logged_hold = ""
        url = ""
        try:
            page = self._page
            url = (page.url if page is not None else "") or ""
        except Exception:
            url = str(getattr(self, "url", "") or "")
        append_auto_resume_log(decision, url)

    def _arm_auto_pause(self, page):
        """A handoff is the pause. Remember whether it was a live challenge."""
        self._auto_saw_protected = True
        url = ""
        try:
            url = (page.url if page is not None else "") or ""
        except Exception:
            url = ""
        self._auto_pause_url = url
        try:
            self._auto_pause_was_challenge = bool(page is not None and self._live_challenge(page))
        except Exception:
            self._auto_pause_was_challenge = False

    def _live_challenge(self, page):
        """True only for a visible OTP/CAPTCHA step, not a generic protected pause."""
        if page is None:
            return False
        if self._visible_generate_otp(page):
            return True
        try:
            evidence = self._page_evidence(page)
        except Exception:
            evidence = {}
        if evidence.get("has_unfilled_otp"):
            return True
        if not evidence.get("ll_final_captcha_only"):
            if evidence.get("has_unfilled_captcha"):
                return True
            if evidence.get("has_otp_control") or evidence.get("has_captcha_control"):
                return True
        try:
            return bool(self._page_looks_like_otp_challenge(page))
        except Exception:
            return False

    def _same_document(self, left, right):
        left_parts = urlsplit(str(left or ""))
        right_parts = urlsplit(str(right or ""))
        return (
            left_parts.scheme,
            left_parts.netloc,
            left_parts.path,
        ) == (
            right_parts.scheme,
            right_parts.netloc,
            right_parts.path,
        )

    def _pause_page_unchanged(self, page):
        """True while a non-challenge pause is still the same document.

        An OTP/CAPTCHA pause may finish without a new URL. Any other pause
        waits until the person leaves that document, so a clear-looking
        licence page is not filled again on the same screen.
        """
        if getattr(self, "_auto_pause_was_challenge", False):
            return False
        paused = str(getattr(self, "_auto_pause_url", "") or "")
        if not paused or page is None:
            return False
        try:
            current = page.url or ""
        except Exception:
            return False
        return self._same_document(current, paused)

    def _watch_tick(self, page, protected):
        now = time.monotonic()
        if now - float(getattr(self, "_auto_tick_at", 0) or 0) < 15.0:
            return
        self._auto_tick_at = now
        url = ""
        try:
            url = (page.url if page is not None else "") or ""
        except Exception:
            url = ""
        append_auto_resume_log(
            "tick",
            url,
            protected=bool(protected),
            saw_pause=bool(getattr(self, "_auto_saw_protected", False)),
            pause_url=str(getattr(self, "_auto_pause_url", "") or ""),
        )

    def _watch_handoff(self):
        """After the human step is gone, take the same path as Resume."""
        if not self._handoff_required:
            return
        if getattr(self, "_auto_resume_running", False):
            return
        now = time.monotonic()
        if now - float(getattr(self, "_auto_watch_at", 0) or 0) < 1.0:
            return
        self._auto_watch_at = now
        page = self._live_page()
        if page is None:
            return
        try:
            protected = self._protected_step_active(page)
        except Exception:
            self._log_auto_resume("watch_error")
            return
        self._watch_tick(page, protected)
        if protected:
            self._auto_saw_protected = True
            self._log_auto_resume("still_protected")
            return
        if not getattr(self, "_auto_saw_protected", False):
            return
        if self._pause_page_unchanged(page):
            self._log_auto_resume("still_on_pause")
            return
        if getattr(self, "_auto_resume_consumed", False):
            return
        self._auto_resume_consumed = True
        self._auto_resume_fires = int(getattr(self, "_auto_resume_fires", 0) or 0) + 1
        self._log_auto_resume("resume")
        self._auto_resume_running = True
        outcome = {"resumed": False}
        try:
            outcome = self._continue_after_human_step()
        except Exception:
            outcome = {"resumed": False}
        finally:
            self._auto_resume_running = False
            if getattr(self, "_auto_resume_pending_reset", False):
                self._auto_resume_pending_reset = False
                self._auto_resume_consumed = False
        if isinstance(outcome, dict) and outcome.get("resumed"):
            self._log_auto_resume("resumed")
        else:
            self._log_auto_resume("resume_declined")

    def _continue_after_human_step(self):
        """Same gate as the Resume button, then the fill already in progress.

        Does not call claim_agent_start (that needs the logged-in request and
        must not open a second fee). resume_when_clear / resume(app_confirmed)
        is the button's gate. apply_ai_guide is the fill that follows it.
        """
        if self.resume_when_clear():
            status = {"resumed": True, "reason": "ready"}
        else:
            status = self.resume(app_confirmed=True)
        if not isinstance(status, dict) or not status.get("resumed"):
            return status if isinstance(status, dict) else {"resumed": False}
        profile = getattr(self, "_resume_profile", None)
        if isinstance(profile, dict):
            self.apply_ai_guide(
                profile,
                getattr(self, "_resume_learner_choice", None),
                profile_id=getattr(self, "_resume_profile_id", None),
                board_context=getattr(self, "_resume_board_context", None),
                registration_identity=getattr(self, "_resume_registration_identity", None),
            )
        return {"resumed": True}

    def _remember_webdriver(self):
        try:
            self._navigator_webdriver = self._page.evaluate("() => navigator.webdriver")
        except Exception:
            self._navigator_webdriver = None

    def _install_otp_request_log(self, context):
        """Watch Sarathi posts. Does not change the request or the guard."""
        def on_response(response):
            try:
                self._log_sarathi_post(response)
            except Exception:
                return
        try:
            context.on("response", on_response)
        except Exception:
            return

    def _log_sarathi_post(self, response):
        request = response.request
        if str(request.method or "").upper() != "POST":
            return
        url = str(request.url or "")
        otp = _is_otp_endpoint(url)
        if not otp and not _is_sarathi_host(url):
            return
        try:
            headers = request.headers or {}
        except Exception:
            headers = {}
        try:
            body = request.post_data or ""
        except Exception:
            body = ""
        names, empty = _post_parameter_names(body, headers.get("content-type", ""))
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "kind": "otp" if otp else "sarathi_post",
            "url": sanitize_diagnostic_url(url),
            "resource": str(request.resource_type or "").lower()[:24],
            "parameter_names": names,
            "empty_parameter_names": empty,
            "hide_webdriver": hide_webdriver_enabled(),
            "http_status": int(response.status or 0),
        }
        if not otp:
            try:
                _append_diag_jsonl("otp_request.jsonl", record)
            except Exception:
                return
            return
        header_names = _header_names(headers)
        present = set(header_names)
        response_text = ""
        try:
            response_text = response.text()
        except Exception:
            response_text = ""
        record.update({
            "header_names": header_names,
            "has_x_requested_with": "x-requested-with" in present,
            "has_origin": "origin" in present,
            "has_referer": "referer" in present,
            "has_content_type": "content-type" in present,
            "cookie_names": _cookie_names(headers.get("cookie", "")),
            "navigator_webdriver": getattr(self, "_navigator_webdriver", None),
            "response_class": classify_otp_response(response.status, response_text),
            "response_length": len(response_text),
        })
        try:
            _append_diag_jsonl("otp_request.jsonl", record)
        except Exception:
            return

    def _field_xhr_open(self):
        return time.monotonic() < float(getattr(self, "_field_xhr_until", 0) or 0)

    def _arm_field_xhr(self):
        """Let the page ask its own site for the next list while a field is written."""
        self._field_xhr_until = time.monotonic() + 8

    def _close_field_xhr(self):
        self._field_xhr_until = 0

    def _guard_network_request(self, route):
        """Enforce a browser-network method boundary below page JavaScript."""
        request = route.request
        resource_type = str(request.resource_type or "").lower()
        redirected = request.redirected_from is not None
        opening = self._opening and (redirected or not self._opening_used)
        # Human OTP/CAPTCHA posts need a live origin; recover if it was cleared.
        if self._handoff_required and not self._handoff_origin:
            from app.safety_controller import _origin

            try:
                self._handoff_origin = _origin(
                    getattr(self._page, "url", "") if self._page is not None else ""
                ) or _origin(request.url)
            except Exception:
                self._handoff_origin = _origin(request.url)
        cookie = ""
        try:
            cookie = str(request.headers.get("cookie") or "")
        except Exception:
            cookie = ""
        if "fb_human_otp=1" in cookie:
            from app.safety_controller import _HANDOFF_FORBIDDEN_ENDPOINT, _endpoint, _origin

            page_url = ""
            try:
                page_url = getattr(self._page, "url", "") if self._page is not None else ""
            except Exception:
                page_url = ""
            page_origin = _origin(page_url) or _origin(request.url)
            if (
                page_origin
                and _origin(request.url) == page_origin
                and not _HANDOFF_FORBIDDEN_ENDPOINT.search(_endpoint(request.url))
                and str(request.method or "").upper() in {"GET", "HEAD", "POST"}
                and resource_type in {"document", "fetch", "xhr"}
            ):
                self._actor = "human"
                self._handoff_required = True
                self._handoff_origin = page_origin
                self._pause_reason = self._pause_reason or "user_handoff_otp_or_captcha"
                try:
                    route.continue_()
                    outcome = "continue"
                except Exception:
                    outcome = "abort"
                append_network_guard_log(
                    request.method, resource_type, request.url, outcome, "allowed_human_cookie",
                )
                return
        page_url = ""
        try:
            page_url = getattr(self._page, "url", "") if self._page is not None else ""
        except Exception:
            page_url = ""
        allowed, reason = network_decision(
            request.method,
            resource_type,
            request.url,
            self._network_permit,
            redirected=redirected,
            opening=opening,
            human_handoff=self._handoff_required,
            handoff_origin=self._handoff_origin,
            field_xhr=self._field_xhr_open(),
            page_origin=page_url,
            ai_idle=bool(getattr(self, "_navigation_idle", False)),
        )
        if allowed and reason == "allowed_open" and not redirected:
            self._opening_used = True
        elif allowed and isinstance(self._network_permit, dict) and reason in {
            "allowed_post", "allowed_navigation", "allowed_redirect",
        }:
            slot = {
                "allowed_post": "post_remaining",
                "allowed_navigation": "document_remaining",
                "allowed_redirect": "redirect_remaining",
            }[reason]
            self._network_permit[slot] -= 1
        if not allowed:
            self._network_blocked = True
            if resource_type == "document" and self._is_main_document(request):
                self._submission_blocked = True
                # abort("blockedbyclient") surfaces in Edge as ERR_BLOCKED_BY_CLIENT.
                # Pause automation so the person can finish OTP/navigation themselves;
                # do not silently leave AI active on a chrome-error tab.
                if not self._handoff_required:
                    from app.safety_controller import _origin

                    self._actor = "human"
                    self._handoff_required = True
                    self._pause_reason = "network_action_blocked"
                    self._network_permit = None
                    # Origin must be set or human document navigations stay denied.
                    try:
                        self._handoff_origin = _origin(request.url) or _origin(
                            getattr(self._page, "url", "") if self._page is not None else ""
                        )
                    except Exception:
                        self._handoff_origin = _origin(request.url)
            try:
                route.abort("blockedbyclient")
            except Exception:
                pass
            append_network_guard_log(
                request.method, resource_type, request.url, "abort", reason,
            )
            return
        outcome = "continue"
        try:
            route.continue_()
        except Exception:
            outcome = "abort"
            try:
                route.abort("blockedbyclient")
            except Exception:
                pass
        append_network_guard_log(
            request.method, resource_type, request.url, outcome, reason,
        )

    def _guard_web_socket(self, web_socket_route):
        self._network_blocked = True
        try:
            web_socket_route.close()
        except Exception:
            pass

    def _control_info(self, page, target, wanted_kind=None):
        script = """([target, wantedKind]) => {
            const norm = (v) => String(v || "").replace(/\\s+/g, " ").trim().toLowerCase();
            const qualifying = ["applicant", "father", "mother", "representative", "guardian", "spouse", "office", "residence", "residential"];
            const visible = (el) => { const r=el.getBoundingClientRect(),s=getComputedStyle(el); return s.display!=="none"&&s.visibility!=="hidden"&&r.width>0&&r.height>0; };
            const isData = (node) => node && node.nodeType === 1 && ["INPUT", "SELECT", "TEXTAREA"].includes(node.tagName)
                && !["hidden", "submit", "button", "reset", "image"].includes((node.getAttribute("type") || "").toLowerCase());
            const controlsIn = (node) => {
                if (!node) return [];
                const direct = isData(node) ? [node] : [];
                if (node.querySelectorAll) direct.push(...Array.from(node.querySelectorAll("input, select, textarea")).filter(isData));
                return direct;
            };
            const writerAfter = (labelNode) => {
                const found = [];
                let next = labelNode.nextElementSibling;
                while (next && !found.length) {
                    found.push(...controlsIn(next));
                    next = next.nextElementSibling;
                }
                const writers = found.filter((item) => item.tagName !== "SELECT" && !["radio", "checkbox"].includes((item.getAttribute("type") || "").toLowerCase()));
                if (writers.length === 1) return writers[0];
                return found.length === 1 ? found[0] : null;
            };
            for (const el of document.querySelectorAll("a,button,input,select,textarea,[role=button],[role=link]")) {
                if (!visible(el)) continue;
                const lab = Array.from(document.querySelectorAll("label")).find((x) => el.id && x.htmlFor===el.id);
                let linked = (lab && lab.innerText) || "";
                if (!linked && el.closest("label")) linked = el.closest("label").innerText || "";
                if (!linked) {
                    let node = el;
                    for (let depth = 0; depth < 4 && node && !linked; depth += 1) {
                        const previous = node.previousElementSibling;
                        if (previous && previous.tagName === "LABEL" && writerAfter(previous) === el) linked = previous.innerText || "";
                        node = node.parentElement;
                    }
                }
                const own = (el.getAttribute("aria-label") || linked || el.getAttribute("placeholder") || "").replace(/\\s+/g," ").trim();
                const buttonText = (el.tagName === "A" || el.tagName === "BUTTON" || ["button", "submit"].includes((el.getAttribute("type") || "").toLowerCase())) ? (el.innerText || el.value || "") : "";
                const cell = el.closest("td, th");
                const tableRow = el.closest("tr");
                const tableCells = tableRow ? Array.from(tableRow.children).filter((node) => node.tagName === "TD" || node.tagName === "TH") : [];
                const dataControls = (node) => Array.from(node.querySelectorAll("input,select,textarea")).filter((item) => !["hidden", "submit", "button", "reset", "image"].includes((item.getAttribute("type") || "").toLowerCase()));
                let tableLabel = "";
                if (!own && cell && tableCells.includes(cell)) {
                    const index = tableCells.indexOf(cell);
                    const inCell = dataControls(cell);
                    const writers = inCell.filter((node) => (node.getAttribute("type") || "").toLowerCase() !== "radio" && !node.hasAttribute("readonly") && node.readOnly !== true);
                    if (index > 0 && dataControls(tableCells[index - 1]).length === 0 && ((inCell.length === 1 && inCell[0] === el) || (writers.length === 1 && writers[0] === el)) && (el.getAttribute("type") || "").toLowerCase() !== "radio") {
                        tableLabel = tableCells[index - 1].innerText || "";
                    }
                    if (!tableLabel && (el.getAttribute("type") || "").toLowerCase() === "radio") {
                        let node = el.nextSibling;
                        let bits = "";
                        while (node && !(node.nodeType === 1 && ["INPUT", "SELECT", "TEXTAREA"].includes(node.tagName))) {
                            bits += node.nodeType === 3 ? node.textContent : (node.innerText || "");
                            node = node.nextSibling;
                        }
                        tableLabel = bits;
                    }
                }
                const label = (own || tableLabel || buttonText).replace(/\\s+/g," ").trim();
                const legendNode = el.closest("fieldset") ? el.closest("fieldset").querySelector("legend") : null;
                let section = norm(legendNode ? legendNode.innerText : "");
                if (!section) {
                    const headings = Array.from(document.querySelectorAll("h1,h2,h3,h4,h5,h6"));
                    for (let index = headings.length - 1; index >= 0; index -= 1) {
                        if (headings[index].compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) {
                            section = norm(headings[index].innerText);
                            break;
                        }
                    }
                }
                const tokens = section.split(/[^a-z0-9]+/).filter(Boolean);
                const qualified = section && tokens.some((token) => qualifying.includes(token)) && norm(label).indexOf(section) === -1;
                const full = norm(qualified ? (section + " " + label) : label);
                if (norm(label)!==norm(target) && full!==norm(target) && norm(el.id)!==norm(target) && norm(el.getAttribute("name"))!==norm(target)) continue;
                const kind = el.tagName.toLowerCase();
                if (wantedKind && kind!==wantedKind) continue;
                let row = el.closest("tr,label,li");
                return {kind, type:(el.getAttribute("type") || (kind==="button"?"submit":kind)).toLowerCase(), label,
                    name:el.getAttribute("name")||"", id:el.id||"", placeholder:el.getAttribute("placeholder")||"",
                    aria_label:el.getAttribute("aria-label")||"", autocomplete:el.getAttribute("autocomplete")||"",
                    href:el.getAttribute("href")||"",
                    onclick:(el.getAttribute("onclick")||"").slice(0,300),
                    row:(row && row.innerText || "").slice(0,200),
                    form_method:el.form?(el.form.getAttribute("method")||"get").toLowerCase():"",
                    form_action:el.form?(el.form.getAttribute("action")||""):""};
            }
            const clean = (text) => String(text || "").replace(/\\s+/g, " ").trim().toLowerCase();
            const wanted = clean(target);
            const cells = Array.from(document.querySelectorAll("input")).filter((el) => {
                if (!visible(el) || (el.getAttribute("maxlength") || "") !== "1") return false;
                const kind = (el.getAttribute("type") || "text").toLowerCase();
                return ["text", "tel", "number", "search"].includes(kind);
            });
            let run = [];
            const finish = () => {
                if (run.length < 2) return null;
                const legendNode = run[0].closest("fieldset") ? run[0].closest("fieldset").querySelector("legend") : null;
                const section = clean(legendNode ? legendNode.innerText : "");
                const name = clean(run[0].getAttribute("aria-label") || "");
                const tokens = section.split(/[^a-z0-9]+/).filter(Boolean);
                const qualified = section && tokens.some((token) => qualifying.includes(token)) && name.indexOf(section) === -1;
                const full = clean(qualified ? (section + " " + name) : name);
                if (full !== wanted) return null;
                const el = run[0];
                return {kind: "input", type: (el.getAttribute("type") || "text").toLowerCase(), label: target,
                    name: el.getAttribute("name") || "", id: el.id || "", placeholder: "",
                    aria_label: el.getAttribute("aria-label") || "", autocomplete: "",
                    href: "", row: "", form_method: el.form ? (el.form.getAttribute("method") || "get").toLowerCase() : "",
                    form_action: el.form ? (el.form.getAttribute("action") || "") : ""};
            };
            for (const el of cells) {
                const legendNode = el.closest("fieldset") ? el.closest("fieldset").querySelector("legend") : null;
                const section = clean(legendNode ? legendNode.innerText : "");
                const name = clean(el.getAttribute("aria-label") || "");
                const key = section + "|" + name;
                if (!run.length || run.key === key) {
                    run.push(el);
                    run.key = key;
                    continue;
                }
                const found = finish();
                if (found) return found;
                run = [el];
                run.key = key;
            }
            const grouped = finish();
            if (grouped) return grouped;
            const legendMatch = Array.from(document.querySelectorAll("fieldset")).find((box) => {
                const legend = box.querySelector("legend");
                return legend && clean(legend.innerText) === wanted;
            });
            if (!legendMatch) return null;
            const choice = Array.from(legendMatch.querySelectorAll("input")).find((el) => {
                const type = (el.getAttribute("type") || "").toLowerCase();
                return type === "radio" || type === "checkbox";
            });
            if (!choice) return null;
            const form = choice.form;
            return {kind: "input", type: (choice.getAttribute("type") || "").toLowerCase(), label: target,
                name: choice.getAttribute("name") || "", id: "", placeholder: "",
                aria_label: "", autocomplete: "", href: "",
                row: clean(legendMatch.innerText).slice(0, 200),
                form_method: form ? (form.getAttribute("method") || "get").toLowerCase() : "",
                form_action: form ? (form.getAttribute("action") || "") : ""};
        }"""
        try:
            return page.evaluate(script, [target, wanted_kind])
        except Exception:
            return None

    def _authorize(self, page, action, target, wanted_kind=None):
        info = self._control_info(page, target, wanted_kind)
        return self._gateway_authorize(page, action, target, info)

    def _deny(self, page, action, target, reason, info):
        """A navigation denial stops automation; a field denial skips only that field."""
        if action in _NAVIGATION_ACTIONS:
            self._show_handoff(
                page,
                reason,
                action=action,
                target=target,
                info=info,
            )
        else:
            self._skip(target, reason)
        return False, reason, info

    def _gateway_authorize(self, page, action, target, info):
        # Consented file attach may finish after a safe text-field pause.
        # OTP/CAPTCHA/password/payment/submit stay blocked elsewhere.
        if self._actor != "ai" and action != "attach":
            return self._deny(page, action, target, "user_handoff_active", info)
        navigation = action in _NAVIGATION_ACTIONS
        if self._submission_blocked:
            self._show_handoff(page, "network_action_blocked")
            if navigation:
                return False, "network_action_blocked", info
        if not isinstance(info, dict):
            return self._deny(page, action, target, "user_handoff_ambiguous_control", info)
        if self._planned_url and (page.url or "") != self._planned_url:
            return self._deny(page, action, target, "stale_page_action", info)
        if self._planned_marker:
            try:
                if self._brief_marker(self._page_brief(page)) != self._planned_marker:
                    return self._deny(page, action, target, "stale_page_action", info)
            except Exception:
                return self._deny(page, action, target, "user_handoff_ambiguous_control", info)
        context = " ".join(str(info.get(key) or "") for key in ("row", "form_context", "context"))[:1200]
        evidence = self._page_evidence(page) if action in {"click", "select", "check"} else None
        allowed, reason = ActionGateway.authorize(
            {"action": action, "target": target},
            info,
            context,
            evidence if action == "click" else None,
        )
        if not allowed:
            return self._deny(page, action, target, reason, info)
        if reason == "allowed_intermediate" or action == "click" or (
            action in {"select", "check"} and permits_page_update(evidence)
        ):
            self._arm_navigation(page, action, reason, info)
        return allowed, reason, info

    def _is_main_document(self, request):
        try:
            frame = request.frame
            return frame is not None and frame.parent_frame is None
        except Exception:
            return True

    def _arm_navigation(self, page, action, reason, info):
        """Allow only the navigation this authorized control itself performs."""
        info = info or {}
        kind = str(info.get("kind") or "").lower()
        href = str(info.get("href") or "")
        if action == "click" and kind in {"a", "link"}:
            if not href or href.startswith("#") or href.lower().startswith("javascript:"):
                return
            parts = urlsplit(urljoin(page.url or "", href))
            self._network_permit = new_network_permit(
                page.url or "",
                document_path=parts.path or "/",
                document_query=parts.query,
                query_exact=True,
            )
            return
        if reason != "allowed_intermediate" and action not in {"select", "check"}:
            return
        form_method = str(info.get("form_method") or "").lower()
        if form_method not in {"get", "post"}:
            self._arm_scripted_page_change(page)
            return
        action_url = urljoin(page.url or "", str(info.get("form_action") or ""))
        path = urlsplit(action_url).path or urlsplit(page.url or "").path or "/"
        if form_method == "post":
            self._network_permit = new_network_permit(page.url or "", post_path=path)
        else:
            self._network_permit = new_network_permit(page.url or "", document_path=path, query_exact=False)
        self._mark_submit_form(page, info)

    def _arm_scripted_page_change(self, page):
        """A Next button or dropdown can move the page from its own script.

        The destination is not written on the control. Allow one page load:
        the same site for a website, or the same folder for a local file.
        """
        page_url = page.url or ""
        if urlsplit(page_url).scheme == "file":
            directory = _plain_path(page_url).rsplit("/", 1)[0]
            self._network_permit = new_network_permit(page_url, document_directory=directory)
            return
        self._network_permit = new_network_permit(page_url, document_any=True)

    def _mark_submit_form(self, page, info):
        try:
            page.evaluate(
                """([id, name, label]) => {
                    const wanted = String(label || "").replace(/\\s+/g, " ").trim().toLowerCase();
                    let el = id ? document.getElementById(id) : null;
                    if (!el && name) el = document.querySelector(`[name="${name}"]`);
                    if (!el && wanted) {
                        el = Array.from(document.querySelectorAll("button,input")).find((node) =>
                            String(node.value || node.innerText || "").replace(/\\s+/g, " ").trim().toLowerCase() === wanted
                        );
                    }
                    const form = el && (el.form || el.closest("form"));
                    if (!form) return;
                    form.setAttribute("data-fb-permit", "1");
                }""",
                [str(info.get("id") or ""), str(info.get("name") or ""), str(info.get("label") or "")],
            )
        except Exception:
            pass

    def _page_evidence(self, page):
        """Scan every accessible frame, including text below the first screen."""
        script = """([protectedPattern, finalPattern]) => {
            const visible = (el) => { const r=el.getBoundingClientRect(),s=getComputedStyle(el); return s.display!=="none"&&s.visibility!=="hidden"&&r.width>0&&r.height>0; };
            const pageCopy = document.body ? document.body.cloneNode(true) : null;
            if (pageCopy) pageCopy.querySelectorAll(
                ".blockUI, .blockOverlay, .ui-widget-overlay, .modal-backdrop, [aria-busy='true']"
            ).forEach((el) => el.remove());
            const text = String(pageCopy ? pageCopy.innerText : "").replace(/\\s+/g, " ").trim();
            const found = (pattern) => {
                let expression;
                try { expression = new RegExp(pattern, "i"); }
                catch (error) { return null; }
                const size = 8000;
                const overlap = 80;
                if (text.length <= size) return expression.test(text);
                for (let start = 0; start < text.length; start += size - overlap) {
                    if (expression.test(text.slice(start, start + size))) return true;
                }
                return false;
            };
            const protectedHit = found(protectedPattern);
            const finalHit = found(finalPattern);
            if (protectedHit === null || finalHit === null) return {read: false};
            const usable = (el) => {
                // Must be on-screen. display:none ancestors can still leave
                // computed display as inline-block with a 0×0 box in Edge.
                if (!visible(el)) return false;
                const type = (el.getAttribute("type") || "text").toLowerCase();
                return !["hidden", "password", "file", "submit", "button", "radio", "checkbox"].includes(type);
            };
            const blobOf = (el) => [el.name, el.id, el.getAttribute("placeholder"), el.getAttribute("aria-label"), el.getAttribute("autocomplete")].join(" ").toLowerCase();
            const sensitive = Array.from(document.querySelectorAll("input,textarea")).some((el) => {
                if (!visible(el)) return false;
                const type = (el.getAttribute("type") || "").toLowerCase();
                if (type === "password") return true;
                const blob = blobOf(el);
                return /otp|one-time-code|captcha|password|passcode|cvv|upi|cc-number|card ?number/.test(blob);
            });
            // Only visible challenge boxes count — hidden last-page OTP/CAPTCHA
            // must not block filling earlier wizard steps on the same DOM.
            const challengeInputs = Array.from(document.querySelectorAll("input,textarea")).filter(usable);
            const captchaInputs = challengeInputs.filter((el) => /captcha/.test(blobOf(el)));
            const otpInputs = challengeInputs.filter((el) => /\\botp\\b|one[- ]?time|one-time-code/.test(blobOf(el)) && !/captcha/.test(blobOf(el)));
            const hasCaptchaControl = captchaInputs.length > 0;
            const hasOtpControl = otpInputs.length > 0;
            const hasUnfilledCaptcha = captchaInputs.some((el) => !String(el.value || "").trim());
            const hasUnfilledOtp = otpInputs.some((el) => !String(el.value || "").trim());
            const entryTypes = new Set(["text","search","email","tel","number","url","date","datetime-local","month","week","time"]);
            const hasTextEntry = Array.from(document.querySelectorAll("input,textarea")).some((el) => {
                if (!visible(el)) return false;
                const blob = blobOf(el);
                if (/captcha|\\botp\\b|one[- ]?time|password|passcode/.test(blob)) return false;
                const type = (el.getAttribute("type") || (el.tagName === "TEXTAREA" ? "text" : "text")).toLowerCase();
                if (el.tagName === "TEXTAREA") return true;
                return entryTypes.has(type);
            });
            const hasChoice = Array.from(document.querySelectorAll("select,input[type=radio],input[type=checkbox]")).some((el) => visible(el));
            // Prefer a text window that actually contains the protected cue so
            // payment/password deep in a long iframe is not lost to slice(0,4000).
            let sample = text.slice(0, 4000);
            if (protectedHit && text.length > 4000) {
                let expression;
                try { expression = new RegExp(protectedPattern, "i"); } catch (error) { expression = null; }
                if (expression) {
                    const size = 8000;
                    const overlap = 80;
                    for (let start = 0; start < text.length; start += size - overlap) {
                        const slice = text.slice(start, start + size);
                        if (expression.test(slice)) { sample = slice.slice(0, 4000); break; }
                    }
                }
            }
            return {
                read: true,
                protected: protectedHit,
                final: finalHit,
                sensitive: sensitive,
                has_text_entry: hasTextEntry,
                has_choice_controls: hasChoice,
                has_captcha_control: hasCaptchaControl,
                has_otp_control: hasOtpControl,
                has_unfilled_captcha: hasUnfilledCaptcha,
                has_unfilled_otp: hasUnfilledOtp,
                chars: text.length,
                text: sample,
            };
        }"""
        protected = False
        final = False
        sensitive = False
        has_text_entry = False
        has_choice_controls = False
        has_captcha_control = False
        has_otp_control = False
        has_unfilled_captcha = False
        has_unfilled_otp = False
        chars = 0
        page_text = ""
        read_any = False
        try:
            frames = self._frames(page)
        except Exception:
            return {"read": False}
        for frame in frames:
            try:
                part = frame.evaluate(script, [PROTECTED_CONTEXT_PATTERN, FINAL_CUE_PATTERN]) or {}
            except Exception:
                continue
            if part.get("read") is not True:
                continue
            read_any = True
            protected = protected or bool(part.get("protected"))
            final = final or bool(part.get("final"))
            sensitive = sensitive or bool(part.get("sensitive"))
            has_text_entry = has_text_entry or bool(part.get("has_text_entry"))
            has_choice_controls = has_choice_controls or bool(part.get("has_choice_controls"))
            has_captcha_control = has_captcha_control or bool(part.get("has_captcha_control"))
            has_otp_control = has_otp_control or bool(part.get("has_otp_control"))
            has_unfilled_captcha = has_unfilled_captcha or bool(part.get("has_unfilled_captcha"))
            has_unfilled_otp = has_unfilled_otp or bool(part.get("has_unfilled_otp"))
            chars += int(part.get("chars") or 0)
            chunk = str(part.get("text") or "")
            if chunk and len(page_text) < 4000:
                page_text = (page_text + "\n" + chunk).strip()[:4000]
        if not read_any:
            return {"read": False}
        evidence = {
            "read": True,
            "protected": protected,
            "final": final,
            "sensitive_inputs": sensitive,
            "has_text_entry": has_text_entry,
            "has_choice_controls": has_choice_controls,
            "has_captcha_control": has_captcha_control,
            "has_otp_control": has_otp_control,
            "has_unfilled_captcha": has_unfilled_captcha,
            "has_unfilled_otp": has_unfilled_otp,
            "scanned_chars": chars,
            "page_text": page_text,
        }
        # Learner application with only the final captcha left. Hidden OTP
        # carry-over fields are already ignored. A Generate OTP button is not.
        if (
            not has_unfilled_otp
            and self._page_has_portal_profile_ids(page)
            and not self._visible_generate_otp(page)
        ):
            evidence["ll_final_captcha_only"] = True
        return evidence

    def _content(self, page):
        """Page HTML with each select's current choice written as its selected option."""
        try:
            page.evaluate("""() => {
                for (const select of document.querySelectorAll("select")) {
                    for (const option of select.options) option.toggleAttribute("selected", option.selected);
                }
            }""")
        except Exception:
            pass
        return page.content()

    @staticmethod
    def _brief_marker(brief):
        """Fingerprint the form fields. A calendar or typed value is not a new page."""
        controls = []
        for item in (brief or {}).get("controls") or []:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "")
            if kind not in {"input", "select", "textarea"}:
                continue
            controls.append((
                kind,
                str(item.get("type") or ""),
                str(item.get("label") or ""),
                str(item.get("name") or ""),
                str(item.get("id") or ""),
            ))
        return repr((
            (brief or {}).get("url"),
            bool((brief or {}).get("dialog")),
            bool((brief or {}).get("otp")),
            tuple(controls),
        ))

    def _set_navigation_idle(self, idle):
        """Park or resume. While parked, the person may change page on this site."""
        self._navigation_idle = bool(idle)
        page = getattr(self, "_page", None)
        if page is None:
            return
        try:
            page.evaluate("(idle) => { window.__fbNavigationIdle = !!idle; }", bool(idle))
        except Exception:
            return

    def _show_handoff(self, page, reason, *, action="", target="", info=None):
        """Pause automation in this same window and clear every AI permit."""
        from app.safety_controller import _origin

        self._handoff_required = True
        self._pause_reason = str(reason or "")
        self._network_permit = None
        # A new human step may auto-resume once, after it is actually finished.
        # Do not reset mid-resume; the watcher applies that when the call ends.
        if getattr(self, "_auto_resume_running", False):
            self._auto_resume_pending_reset = True
        else:
            self._auto_resume_consumed = False
            self._auto_logged_hold = ""
        self._arm_auto_pause(page)
        try:
            self._handoff_origin = _origin(getattr(page, "url", "") or "")
        except Exception:
            self._handoff_origin = ""
        self._planned_url = None
        self._planned_marker = None
        self._actor = "human"
        self._set_navigation_idle(True)
        # Read-only diagnostic — must not affect pause/resume or filling.
        try:
            page_url = ""
            page_title = ""
            if page is not None:
                try:
                    page_url = getattr(page, "url", "") or ""
                except Exception:
                    page_url = ""
                try:
                    page_title = page.title() if callable(getattr(page, "title", None)) else ""
                except Exception:
                    page_title = ""
            trigger = ""
            plan = getattr(self, "_workflow_plan", None)
            if isinstance(plan, dict):
                trigger = str(plan.get("protected_trigger") or "")
            record = build_safety_pause_record(
                pause_reason=reason,
                page_url=page_url,
                page_title=page_title,
                action=action,
                target=target,
                control=info,
                decision="denied",
                protected_trigger=trigger,
            )
            self._last_safety_pause = record
            append_safety_pause_diagnostic(record)
        except Exception:
            pass
        message = self._handoff_user_message(reason)
        try:
            page.evaluate(
                "([secret, text]) => window.__fbBeginHandoff ? window.__fbBeginHandoff(secret, text) : ''",
                [self._handoff_secret, message],
            )
        except Exception:
            pass
        # Live pages may predate the init-script watchdog — arm helpers now.
        try:
            self._arm_live_handoff_loading_watch(page)
        except Exception:
            pass
        try:
            self._wire_live_resume_click_hint(page)
        except Exception:
            pass
        # A stuck overlay may hide Submit OTP after the code was sent.
        # Do not clear it on the Generate OTP step: that overlay is how
        # Sarathi shows the request, and removing it resets the portal.
        try:
            if self._otp_entry_visible(page):
                self._dismiss_stuck_portal_loading(page)
        except Exception:
            pass

    def _visible_generate_otp(self, page):
        """True when a visible Generate/Send OTP button is on screen."""
        if page is None:
            return False
        try:
            return bool(page.evaluate(
                """() => {
                  const visible = (el) => {
                    const r = el.getBoundingClientRect();
                    const s = getComputedStyle(el);
                    return s.display !== "none" && s.visibility !== "hidden" && r.width > 0 && r.height > 0;
                  };
                  const cue = /\\b(generate|send|resend)\\s*otp\\b/i;
                  return Array.from(document.querySelectorAll(
                    "button, input[type=button], input[type=submit], a, [role=button]"
                  )).some((el) => {
                    if (!visible(el)) return false;
                    const text = [el.innerText, el.value, el.getAttribute("aria-label"), el.id, el.name]
                      .join(" ").replace(/\\s+/g, " ").trim();
                    return cue.test(text);
                  });
                }"""
            ))
        except Exception:
            return False

    def _otp_entry_visible(self, page):
        """True when an OTP box is already on the page (the person must type it)."""
        if page is None:
            return False
        try:
            return bool(page.evaluate(
                """() => Array.from(document.querySelectorAll("input, textarea")).some((el) => {
                    const blob = [el.id, el.name, el.placeholder, el.getAttribute("aria-label"), el.getAttribute("autocomplete")]
                      .join(" ").toLowerCase();
                    return /\\botp\\b|one-time|one time/.test(blob);
                })"""
            ))
        except Exception:
            return False

    def _page_looks_like_otp_challenge(self, page):
        """True when the person still must finish a live OTP/CAPTCHA step.

        After OTP succeeds Sarathi often keeps URL ``eKycOTPAuth.do`` while
        showing the full LL form (fname/…). That is NOT an OTP challenge —
        soft-resume must continue filling. Only unfilled OTP/CAPTCHA (or a
        pure OTP page without application fields) stays human-owned.
        """
        if page is None:
            return False
        try:
            evidence = self._page_evidence(page)
        except Exception:
            evidence = {}
        unfilled = bool(
            evidence.get("has_unfilled_otp") or evidence.get("has_unfilled_captcha")
        )
        # Application details on screen ⇒ OTP step already passed unless an
        # empty challenge box is still waiting for the person.
        if self._page_has_portal_profile_ids(page):
            if self._visible_generate_otp(page) or evidence.get("has_unfilled_otp"):
                return True
            return False
        if self._visible_generate_otp(page):
            return True
        if unfilled:
            return True
        if evidence.get("has_otp_control") or evidence.get("has_captcha_control"):
            return True
        # Scan portal body only — ignore FormBharat yellow-bar tip text
        # (it mentions OTP and would false-positive forever).
        try:
            blob = str(
                page.evaluate(
                    """() => {
                      const box = document.getElementById('formbharat-safety-handoff');
                      const clone = document.body ? document.body.cloneNode(true) : null;
                      if (!clone) return '';
                      if (box) {
                        const drop = clone.querySelector('#formbharat-safety-handoff');
                        if (drop && drop.parentNode) drop.parentNode.removeChild(drop);
                      }
                      return String(clone.innerText || '').replace(/\\s+/g, ' ').trim();
                    }"""
                )
                or ""
            ).casefold()
        except Exception:
            blob = ""
        return bool(
            blob
            and (
                "enter otp" in blob
                or "submit otp" in blob
                or "otp has been sent" in blob
                or "resend otp" in blob
            )
        )

    def _dismiss_stuck_portal_loading(self, page):
        """Remove hung blockUI/Loading overlays so the person can click Submit OTP."""
        if page is None:
            return False
        try:
            return bool(
                page.evaluate(
                    """() => {
                      let removed = false;
                      document.querySelectorAll(
                        '.blockUI, .blockOverlay, .ui-widget-overlay, .modal-backdrop'
                      ).forEach((el) => { el.remove(); removed = true; });
                      document.querySelectorAll('body *').forEach((el) => {
                        const text = String(el.innerText || '').replace(/\\s+/g, ' ').trim();
                        if (text !== 'Loading...' && text !== 'Loading') return;
                        const style = getComputedStyle(el);
                        if (style.position === 'fixed' || style.position === 'absolute') {
                          el.remove();
                          removed = true;
                        }
                      });
                      try { if (window.jQuery && jQuery.unblockUI) jQuery.unblockUI(); } catch (e) {}
                      return removed;
                    }"""
                )
            )
        except Exception:
            return False

    def _arm_live_handoff_loading_watch(self, page):
        """Inject a Loading watchdog into an already-open handoff tab."""
        if page is None:
            return False
        try:
            return bool(
                page.evaluate(
                    """() => {
                      if (window.__fbLoadingWatchArmed) return true;
                      window.__fbLoadingWatchArmed = true;
                      const clear = () => {
                        if (window.__fbHumanOtpAt && Date.now() - window.__fbHumanOtpAt < 20000) return;
                        try {
                          document.querySelectorAll(
                            '.blockUI, .blockOverlay, .ui-widget-overlay, .modal-backdrop'
                          ).forEach((el) => el.remove());
                          document.querySelectorAll('body *').forEach((el) => {
                            const text = String(el.innerText || '').replace(/\\s+/g, ' ').trim();
                            if (text !== 'Loading...' && text !== 'Loading') return;
                            const style = getComputedStyle(el);
                            if (style.position === 'fixed' || style.position === 'absolute') el.remove();
                          });
                          if (window.jQuery && jQuery.unblockUI) jQuery.unblockUI();
                        } catch (e) {}
                      };
                      let seenAt = 0;
                      setInterval(() => {
                        if (window.__fbHumanOtpAt && Date.now() - window.__fbHumanOtpAt < 20000) {
                          seenAt = 0;
                          return;
                        }
                        const blocked = document.querySelector('.blockUI, .blockOverlay')
                          || Array.from(document.querySelectorAll('body *')).some((el) => {
                            const text = String(el.innerText || '').replace(/\\s+/g, ' ').trim();
                            return text === 'Loading...' || text === 'Loading';
                          });
                        if (!blocked) { seenAt = 0; return; }
                        if (!seenAt) seenAt = Date.now();
                        if (Date.now() - seenAt >= 20000) { clear(); seenAt = 0; }
                      }, 1000);
                      return true;
                    }"""
                )
            )
        except Exception:
            return False

    def _wire_live_resume_click_hint(self, page):
        """Ensure Edge Resume tells the person to press FormBharat जारी रखो."""
        if page is None:
            return False
        try:
            return bool(
                page.evaluate(
                    """() => {
                      const btn = document.getElementById('formbharat-resume');
                      if (!btn || btn.dataset.fbHintWired === '1') return !!btn;
                      btn.dataset.fbHintWired = '1';
                      btn.addEventListener('click', (event) => {
                        if (!event.isTrusted) return;
                        window.__fbResumePending = true;
                        const tip = document.getElementById('formbharat-safety-text');
                        if (tip) {
                          tip.textContent = (
                            'Edge Resume मिल गया। अब FormBharat टैब खोलकर «जारी रखो (Resume)» दबाएँ — '
                            + 'सिर्फ Edge Resume से Agent आगे नहीं बढ़ता। वही Edge खुला रखें।'
                          );
                        }
                        btn.textContent = 'Selected — अब FormBharat';
                      }, true);
                      return true;
                    }"""
                )
            )
        except Exception:
            return False

    def _handoff_user_message(self, reason):
        """Yellow-bar text: honest next step — never pretend OTP/CAPTCHA if absent."""
        code = str(reason or "").strip()
        base = handoff_reason(code)
        page = self._live_page()
        page_blob = ""
        otp_page = False
        app_form = False
        auth_choice_page = False
        try:
            if page is not None:
                app_form = self._page_has_portal_profile_ids(page)
                otp_page = self._page_looks_like_otp_challenge(page)
                brief = self._page_brief(page)
                page_blob = " ".join(
                    [
                        str(brief.get("text") or ""),
                        str(brief.get("url") or ""),
                    ]
                ).casefold()
        except Exception:
            page_blob = ""
        # LL form already open (often still on eKycOTPAuth.do) — not an OTP tip.
        if app_form and not otp_page:
            tip = (
                " फॉर्म खुल चुका है।"
                " Edge पर Resume के बाद FormBharat टैब में «जारी रखो» दबाएँ"
                " (सिर्फ Edge Resume से Agent नहीं चलता)।"
                " Agent District/DOB भरेगा; RTO/Qualification/गाड़ी आप चुनें।"
            )
            return (
                base
                + tip
                + " FormBharat पर बार-बार लौटने की ज़रूरत नहीं जब तक यही Edge खुला है।"
            )
        auth_choice_page = bool(
            (not otp_page)
            and (not app_form)
            and page_blob
            and (
                "sarathi mobile authentication" in page_blob
                or "aadhaar authentication" in page_blob
                or "authentication with non e-kyc" in page_blob
            )
            and "submit" in page_blob
        )
        otpish = otp_page or (
            (not app_form)
            and (
                code in {"user_handoff_otp_or_captcha"}
                or ("otp" in code.casefold() or "captcha" in code.casefold())
            )
        )
        # Captcha + Generate OTP is the step before an OTP box exists.
        # Telling the person to press Submit OTP here makes them restart the form.
        generate_visible = False
        try:
            generate_visible = bool(page is not None and self._visible_generate_otp(page))
        except Exception:
            generate_visible = False
        generate_otp_step = (
            (generate_visible or "generate otp" in page_blob)
            and "enter otp" not in page_blob
            and "otp has been sent" not in page_blob
        )
        # Protected page without a live OTP/CAPTCHA box is usually a choice step.
        choiceish = code in {
            "user_handoff_click_not_allowlisted",
            "user_handoff_no_safe_progress",
            "user_handoff_ambiguous_progression",
            "user_handoff_submit_capable_control",
            "user_handoff_possible_final_step",
            "user_handoff_protected_page",
            "form_submit_blocked",
            "stale_page_action",
            "network_action_blocked",
            "network_navigation_blocked",
        } or auth_choice_page
        if generate_otp_step:
            tip = (
                " कैप्चा भरें और नीचे Generate OTP एक बार दबाएँ।"
                " ऊपर वाला Submit इस कदम पर न दबाएँ।"
                " OTP आने के बाद OTP भरकर Submit OTP दबाएँ।"
                " जारी रखो तभी जब यह पन्ना हट जाए। Agent OTP नहीं भरेगा।"
            )
        elif otpish and not auth_choice_page:
            tip = (
                " OTP और CAPTCHA खुद भरें, फिर Submit OTP दबाएँ।"
                " Loading अटक जाए तो थोड़ा रुकें या Cancel→दोबारा OTP।"
                " OTP पन्ना हटे के बाद ही Resume दबाएँ — Agent OTP नहीं भरेगा।"
            )
        elif auth_choice_page:
            tip = (
                " Authentication पन्ने पर Sarathi Mobile / Aadhaar चुनकर"
                " नीला Submit एक बार दबाएँ। OTP बाद में आएगा — अभी सिर्फ Submit।"
            )
        elif choiceish:
            tip = (
                " RTO Office, Qualification, Sub-district/Village या गाड़ी की श्रेणी"
                " आप चुनें — Agent अनुमान से नहीं भरेगा।"
                " District/नाम जैसे सुरक्षित खाने Resume पर Agent फिर से भरेगा।"
                " Final Submit/Payment न दबाएँ।"
            )
        else:
            tip = (
                " सुरक्षित खाने भरने के लिए Resume दबाएँ।"
                " OTP/CAPTCHA तभी भरें जब पन्ने पर सच में दिखे।"
            )
        return (
            base
            + tip
            + " FormBharat पर बार-बार लौटने की ज़रूरत नहीं जब तक यही Edge खुला है।"
        )

    def _finish_clear_resume(self, page):
        """End yellow-bar handoff after the page was already verified clear."""
        self._network_permit = None
        self._planned_url = None
        self._planned_marker = None
        self._network_blocked = False
        self._submission_blocked = False
        self._actor = "ai"
        self._handoff_required = False
        self._pause_reason = ""
        self._set_navigation_idle(False)
        try:
            page.evaluate(
                "(secret) => window.__fbEndHandoff ? window.__fbEndHandoff(secret) : ''",
                self._handoff_secret,
            )
        except Exception:
            self._show_handoff(page, "user_handoff_ambiguous_control")
            return False
        self.url = page.url
        self._handoff_origin = ""
        return True

    def page_looks_blocked(self, page=None):
        """True when the open tab is a chrome-error / ERR_BLOCKED_BY_CLIENT page."""
        target = page if page is not None else self._live_page()
        if target is None:
            return True
        try:
            url = str(target.url or "")
        except Exception:
            return True
        lowered = url.casefold()
        if lowered.startswith("chrome-error://") or lowered.startswith("chrome://"):
            return True
        if "err_blocked_by_client" in lowered or "blockedbyclient" in lowered:
            return True
        try:
            body = str(
                target.evaluate(
                    "() => (document.body && document.body.innerText) ? document.body.innerText.slice(0, 500) : ''"
                )
                or ""
            )
        except Exception:
            body = ""
        folded = body.casefold()
        return "err_blocked_by_client" in folded or "blocked by client" in folded

    def resume_when_clear(self):
        """If handoff is on and the page is clear, end handoff so safe fill can continue.

        Does not fill OTP, CAPTCHA, or password. Payment and final-submit guards
        stay in force via `_page_is_clear`. Returns True when fill is allowed.
        Soft-clears mid-form pauses when no OTP/CAPTCHA controls remain.
        Filled OTP boxes still keep handoff — otherwise Submit OTP XHR is aborted
        and the portal Loading spinner hangs forever.
        """
        page = self._live_page()
        if page is None:
            return False
        if self.page_looks_blocked(page):
            return False
        if not self._handoff_required:
            return self._actor == "ai"
        # LL application fields on screen (even on eKycOTPAuth.do URL) → continue fill.
        if self._page_has_portal_profile_ids(page):
            evidence = self._page_evidence(page)
            # Empty OTP/CAPTCHA still belongs to the person. Filled boxes beside
            # the open form mean Submit already happened — do not stop again.
            if evidence.get("has_unfilled_captcha") or evidence.get("has_unfilled_otp"):
                try:
                    self._dismiss_stuck_portal_loading(page)
                except Exception:
                    pass
                return False
            if evidence.get("read") is not True:
                self._show_handoff(page, "user_handoff_ambiguous_progression")
                return False
            return self._finish_clear_resume(page)
        # Pure OTP page: never steal while challenge UI is still present.
        if self._page_looks_like_otp_challenge(page):
            try:
                self._dismiss_stuck_portal_loading(page)
            except Exception:
                pass
            return False
        evidence = self._page_evidence(page)
        from app.safety_controller import _page_is_clear

        clear, _reason = _page_is_clear(evidence)
        if clear:
            return self._finish_clear_resume(page)
        if evidence.get("has_unfilled_captcha") or evidence.get("has_unfilled_otp"):
            return False
        if evidence.get("has_captcha_control") or evidence.get("has_otp_control"):
            return False
        if (
            evidence.get("has_text_entry")
            or evidence.get("has_choice_controls")
            or self._page_has_portal_profile_ids(page)
        ):
            return self._finish_clear_resume(page)
        return False

    def resume(self, *, app_confirmed=False):
        """Continue after the page is safe again.

        Edge yellow-bar Resume still counts. When ``app_confirmed`` is True
        (FormBharat App Flow POST), a clear page may resume without that click
        so the user is not stuck in a no-op loop. OTP/CAPTCHA pages stay blocked
        via ``_page_is_clear``.
        """
        page = self._live_page()
        if page is None:
            return {"resumed": False, "reason": "no_page", "message": "No page is open."}
        if self.page_looks_blocked(page):
            return {
                "resumed": False,
                "reason": "browser_page_error",
                "message": (
                    "Edge shows ERR_BLOCKED_BY_CLIENT or an error tab (often FormBharat's "
                    "network guard aborting an unauthorized navigation). Go back to the "
                    "government form in the same Edge window, finish OTP/CAPTCHA, then "
                    "press Continue once in FormBharat. No new application will start."
                ),
            }
        if self._actor != "human" and not self._handoff_required:
            return {
                "resumed": False,
                "reason": "not_paused",
                "message": "Automation is not paused.",
            }
        edge_ok = False
        try:
            token = page.evaluate(
                "() => window.__fbConsumeResume ? window.__fbConsumeResume() : ''"
            )
            edge_ok = token == f"{self._handoff_secret}:1"
        except Exception:
            edge_ok = False
        if not edge_ok and not app_confirmed:
            self._show_handoff(page, self._pause_reason or "user_handoff_ambiguous_control")
            return {
                "resumed": False,
                "reason": "resume_not_confirmed",
                "message": "Press Resume in the Edge window, or finish OTP/CAPTCHA so the page is clear, then continue from FormBharat.",
            }
        evidence = self._page_evidence(page)
        from app.safety_controller import _page_is_clear

        app_form = self._page_has_portal_profile_ids(page)
        unfilled_challenge = bool(
            evidence.get("has_unfilled_captcha") or evidence.get("has_unfilled_otp")
        )
        clear, reason = _page_is_clear(evidence)
        if not clear:
            # Application form after OTP: resume fill unless an empty challenge remains.
            if app_form and not unfilled_challenge:
                pass  # fall through to _finish_clear_resume
            else:
                # Stay paused on a pure OTP page (or unfilled challenge on the form).
                challenge = bool(
                    unfilled_challenge
                    or (
                        not app_form
                        and (
                            evidence.get("has_captcha_control")
                            or evidence.get("has_otp_control")
                            or self._page_looks_like_otp_challenge(page)
                        )
                    )
                )
                if challenge:
                    try:
                        self._dismiss_stuck_portal_loading(page)
                    except Exception:
                        pass
                    self._show_handoff(page, reason if reason else "user_handoff_otp_or_captcha")
                    return {
                        "resumed": False,
                        "reason": reason or "user_handoff_otp_or_captcha",
                        "message": self._handoff_user_message(
                            reason or "user_handoff_otp_or_captcha"
                        ),
                    }
                # Mid-form soft resume (common on Sarathi LL details) — no OTP UI.
                if not (
                    evidence.get("has_text_entry")
                    or evidence.get("has_choice_controls")
                    or app_form
                ):
                    self._show_handoff(page, reason)
                    return {
                        "resumed": False,
                        "reason": reason,
                        "message": self._handoff_user_message(reason),
                    }
        # Pure OTP page with filled boxes still human-owned until Submit OTP leaves.
        if (not app_form) and self._page_looks_like_otp_challenge(page):
            try:
                self._dismiss_stuck_portal_loading(page)
            except Exception:
                pass
            self._show_handoff(page, "user_handoff_otp_or_captcha")
            return {
                "resumed": False,
                "reason": "user_handoff_otp_or_captcha",
                "message": self._handoff_user_message("user_handoff_otp_or_captcha"),
            }
        if not self._finish_clear_resume(page):
            return {
                "resumed": False,
                "reason": "user_handoff_ambiguous_control",
                "message": handoff_reason("user_handoff_ambiguous_control"),
            }
        # Allow another observe/plan cycle on this page after human OTP/CAPTCHA.
        session = getattr(self, "workflow_session", None)
        if session is not None and isinstance(getattr(session, "observations", None), dict):
            session.observations.clear()
        try:
            self.url = page.url or self.url
        except Exception:
            pass
        return {
            "resumed": True,
            "reason": "ready",
            "message": (
                "Automation can continue on safe fields. "
                "Choose RTO/Qualification yourself if still empty."
            ),
        }

    def open(self, url):
        from app.rendered_assist import assist_page_url

        self._handoff_required = False
        self._handoff_origin = ""
        self._actor = "ai"
        self._navigation_idle = False
        self._pause_reason = ""
        self._registration_done = set()
        self._network_blocked = False
        self._submission_blocked = False
        self._network_permit = None
        self._planned_url = None
        self._planned_marker = None
        self._reset_report()
        self.url = assist_page_url(url)
        wait = "load" if self.url.lower().startswith("file:") else "domcontentloaded"
        last_error = None
        for _ in range(2):
            if not self._browser_alive():
                self._start_browser()
            try:
                self._opening = True
                self._opening_used = False
                try:
                    self._page.goto(self.url, wait_until=wait, timeout=45000)
                finally:
                    self._opening = False
                if self._submission_blocked:
                    self._show_handoff(self._page, "network_action_blocked")
                return self._page.content()
            except Exception as error:
                if "playwright" not in type(error).__module__:
                    raise
                from app.safety_controller import append_browser_error_log

                append_browser_error_log(
                    "goto",
                    self.url,
                    error,
                    blocked=self._network_blocked,
                    submission_blocked=self._submission_blocked,
                )
                last_error = error
                self._drop_browser()
        raise last_error

    def _live_page(self):
        """The page the current walk owns. Learner focus is opt-in."""
        from app.generic_executor import choose_page

        browser = self._browser
        if browser is None:
            return self._page
        found = []
        for context in browser.contexts:
            for page in context.pages:
                if not page.is_closed():
                    found.append(page)
        if not found:
            return self._page
        current = self._page.url if self._page is not None and not self._page.is_closed() else ""
        chosen = choose_page(
            [page.url or "" for page in found],
            current,
            learner=bool(getattr(self, "_learner_focus", False)),
        )
        for page in found:
            if (page.url or "") == chosen:
                self._page = page
                return page
        self._page = found[-1]
        return self._page

    def _frames(self, page):
        try:
            frames = list(page.frames)
        except Exception:
            frames = []
        return frames or [page]

    def _page_text(self, page):
        parts = []
        for frame in self._frames(page):
            try:
                parts.append(frame.locator("body").inner_text(timeout=1500) or "")
            except Exception:
                continue
        return "\n".join(parts)

    def _control_signature(self, page):
        try:
            return page.evaluate(
                """() => Array.from(document.querySelectorAll("input,select,textarea")).map((el) => {
                    const count = el.options ? el.options.length : 0;
                    return (el.id || el.name || "") + ":" + count;
                }).join("|")"""
            )
        except Exception:
            return ""

    def _wait_for_control_change(self, page, before):
        """Wait until a dropdown or field list changes. A timeout is only the limit."""
        if not before:
            return
        try:
            page.wait_for_function(
                """(before) => {
                    const now = Array.from(document.querySelectorAll("input,select,textarea")).map((el) => {
                        const count = el.options ? el.options.length : 0;
                        return (el.id || el.name || "") + ":" + count;
                    }).join("|");
                    return now !== before;
                }""",
                arg=before,
                timeout=2000,
            )
        except Exception:
            return

    def _wait_page(self, page):
        """Wait for the live page after a click/select that may navigate."""
        try:
            page = self._live_page() or page
        except Exception:
            page = page
        if page is None:
            return
        try:
            page.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:
            pass
        try:
            # Let post-nav UI (Continue/Next) appear before the next probe.
            page.wait_for_timeout(800)
        except Exception:
            return

    def _click_named(self, page, name):
        # Missing labels are normal while probing Continue/Next/Submit. Do not
        # hand off just because this page uses a different progression word.
        info = self._control_info(page, name)
        if not isinstance(info, dict):
            return False
        allowed, _reason, info = self._gateway_authorize(page, "click", name, info)
        if not allowed or not info:
            return False
        # JS click: Playwright actionability can hang on submit inputs while the
        # page-network guard settles; other helpers already click via evaluate.
        before_url = page.url or ""
        try:
            clicked = bool(
                page.evaluate(
                    """([id, domName, label]) => {
                        const wanted = String(label || "").replace(/\\s+/g, " ").trim().toLowerCase();
                        let el = id ? document.getElementById(id) : null;
                        if (!el && domName) el = document.querySelector(`[name="${domName}"]`);
                        if (!el && wanted) {
                            el = Array.from(document.querySelectorAll(
                                "button,input[type=submit],input[type=button],a[href]"
                            )).find((node) =>
                                String(node.value || node.innerText || "")
                                    .replace(/\\s+/g, " ").trim().toLowerCase() === wanted
                            );
                        }
                        if (!el) return false;
                        el.click();
                        return true;
                    }""",
                    [
                        str(info.get("id") or ""),
                        str(info.get("name") or ""),
                        str(info.get("label") or name),
                    ],
                )
            )
        except Exception:
            return False
        if not clicked:
            return False
        expects_nav = bool(
            str(info.get("form_method") or "").strip() or str(info.get("href") or "").strip()
        )
        if expects_nav:
            # Form/link navigation is async after a JS click; wait so callers see it.
            try:
                page.wait_for_function(
                    "(before) => location.href !== before",
                    arg=before_url,
                    timeout=5000,
                )
            except Exception:
                try:
                    if page.evaluate("() => window.__fbSafetyStop || null"):
                        return False
                except Exception:
                    pass
                if self._submission_blocked or self._network_blocked:
                    return False
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=1500)
                except Exception:
                    pass
        try:
            if page.evaluate("() => window.__fbSafetyStop || null"):
                return False
        except Exception:
            # Navigation may have replaced the document; URL change is enough.
            pass
        if self._submission_blocked or self._network_blocked:
            return False
        return True

    def _choose_in_selects(self, page, wanted, exact):
        info = None
        try:
            info = page.evaluate("""([wanted, exact]) => {
                const fold=(v)=>String(v||"").trim().toLowerCase();
                const select=Array.from(document.querySelectorAll("select")).find((node)=>Array.from(node.options).some((option)=>{
                    const text=fold(option.text),needle=fold(wanted);return exact?text===needle:text.includes(needle);
                }));
                if(!select)return null;const row=select.closest("tr,label,li")||select.parentElement;
                const form=select.form;
                return {kind:"select",type:"select",label:(select.getAttribute("aria-label")||select.name||select.id||"")+" "+(row&&row.innerText||"").slice(0,160),name:select.name||"",id:select.id||"",row:(row&&row.innerText||"").slice(0,200),form_method:form?(form.getAttribute("method")||"get").toLowerCase():"",form_action:form?(form.getAttribute("action")||""):""};
            }""", [wanted, exact])
        except Exception:
            return False
        if not info:
            return False
        allowed, _reason, _ = self._gateway_authorize(page, "select", str(wanted), info)
        if not allowed:
            return False
        try:
            return bool(page.evaluate(
                """([wanted, exact]) => {
                    const needle = String(wanted || "").trim().toLowerCase();
                    if (!needle) return false;
                    for (const select of document.querySelectorAll("select")) {
                        const option = Array.from(select.options).find((item) => {
                            const text = item.text.trim().toLowerCase();
                            return exact ? text === needle : text.includes(needle);
                        });
                        if (!option) continue;
                        select.value = option.value;
                        select.dispatchEvent(new Event("input", { bubbles: true }));
                        select.dispatchEvent(new Event("change", { bubbles: true }));
                        return true;
                    }
                    return false;
                }""",
                [wanted, exact],
            ))
        except Exception:
            return False

    def _prepare_cascade_permit(self, page, identity="", name="", needles=None):
        """Allow one form.submit() from a state or district select.

        Sarathi posts the page from the select's onchange. Without a permit
        the network guard aborts that POST and the district list never loads.
        Payment and final-submit actions are not armed.
        """
        from app.safety_controller import _HANDOFF_FORBIDDEN_ENDPOINT, _endpoint

        try:
            probe = page.evaluate(
                "(args) => {\n" + _SELECT_HELPERS_JS + """
                const id = args[0], name = args[1], needles = args[2] || [];
                let el = id ? document.getElementById(id) : null;
                if (!el && name) {
                  const safe = String(name).replace(/\\\\/g, "\\\\\\\\").replace(/"/g, '\\\\"');
                  el = document.querySelector('select[name="' + safe + '"]');
                }
                if (!el && needles.length) {
                  el = Array.from(document.querySelectorAll("select")).find((select) => fbChooseOption(select, needles));
                }
                if (!el || el.tagName !== "SELECT") return null;
                const form = el.form;
                const action = form ? (form.getAttribute("action") || "") : "";
                return {
                  cascade: fbIsCascade(el),
                  action: action
                };
                }""",
                [identity, name, list(needles or [])],
            )
        except Exception:
            return False
        if not isinstance(probe, dict) or not probe.get("cascade"):
            return False
        page_url = ""
        try:
            page_url = page.url or ""
        except Exception:
            page_url = ""
        action = str(probe.get("action") or "")
        target = urljoin(page_url, action) if action else page_url
        if _HANDOFF_FORBIDDEN_ENDPOINT.search(_endpoint(target)):
            return False
        path = urlsplit(target).path or urlsplit(page_url).path
        if not path:
            return False
        self._network_permit = new_network_permit(
            page_url or target, post_path=path, document_path=path,
        )
        return True

    def _select_shows_saved(self, page, identity, name, needles):
        """True when this select already shows one saved option."""
        if page is None:
            return False
        try:
            return bool(page.evaluate(
                "(args) => {\n" + _SELECT_HELPERS_JS + """
                const id = args[0], name = args[1], needles = args[2] || [];
                let el = id ? document.getElementById(id) : null;
                if (!el && name) {
                  const safe = String(name).replace(/\\\\/g, "\\\\\\\\").replace(/"/g, '\\\\"');
                  el = document.querySelector('select[name="' + safe + '"]');
                }
                if (!el || el.tagName !== "SELECT" || el.selectedIndex < 0) return false;
                const option = el.options[el.selectedIndex];
                if (!option || fbPlaceholder(option.text)) return false;
                const text = fbFold(option.text);
                return needles.some((needle) => {
                  const want = fbFold(needle);
                  return Boolean(want) && (text === want || text.includes(want));
                });
                }""",
                [identity, name, list(needles or [])],
            ))
        except Exception:
            return False

    def _commit_select(self, page, wanted_values, navigate=False):
        """Choose a saved option and run the page's own change handler."""
        needles = []
        for value in wanted_values or []:
            for needle in _district_needles(value):
                if needle.casefold() not in {item.casefold() for item in needles}:
                    needles.append(needle)
        if not needles:
            return ""
        self._arm_field_xhr()
        try:
            info = page.evaluate("""(needles) => {
                const fold=(v)=>String(v||"").replace(/\\s+/g," ").trim().toLowerCase();
                const el=Array.from(document.querySelectorAll("select")).find((n)=>n.getClientRects().length && Array.from(n.options).some((o)=>needles.some((v)=>fold(o.text)===fold(v)||fold(o.text).includes(fold(v)))));
                if(!el)return null;const row=el.closest("tr,label,li")||el.parentElement;
                const form=el.form;
                return {kind:"select",type:"select",label:(el.getAttribute("aria-label")||el.name||el.id||"")+" "+(row&&row.innerText||"").slice(0,180),name:el.name||"",id:el.id||"",row:(row&&row.innerText||"").slice(0,200),form_method:form?(form.getAttribute("method")||"get").toLowerCase():"",form_action:form?(form.getAttribute("action")||""):""};
            }""", needles)
            if not info:
                return ""
            allowed, _reason, _ = self._gateway_authorize(page, "select", needles[0], info)
            if not allowed:
                return ""
        except Exception:
            return ""
        before = page.url or ""
        self._prepare_cascade_permit(page, needles=needles)
        script = "(needles) => {\n" + _SELECT_HELPERS_JS + """
            for (const select of document.querySelectorAll("select")) {
                if (!select.getClientRects().length) continue;
                const option = fbChooseOption(select, needles);
                if (!option) continue;
                return fbApplySelect(select, option);
            }
            return "";
        }"""
        result = ""
        for frame in self._frames(page):
            try:
                result = frame.evaluate(script, needles) or ""
            except Exception:
                if navigate:
                    self._wait_page(page)
                    return "set"
                continue
            if result:
                break
        if result == "set" and navigate:
            try:
                page.wait_for_function(
                    "(before) => window.location.href !== before && document.readyState === 'complete'",
                    before,
                    timeout=8000,
                )
            except Exception:
                self._wait_page(page)
        return result

    @staticmethod
    def _has_select_option(page, value):
        try:
            return bool(page.evaluate("""(value) => {
                const fold=(v)=>String(v||"").replace(/\\s+/g," ").trim().toLowerCase();
                const wanted=fold(value);
                return Array.from(document.querySelectorAll("select")).some((select)=>
                    Array.from(select.options).some((option)=>fold(option.text)===wanted||fold(option.text).includes(wanted))
                );
            }""", str(value or "")))
        except Exception:
            return False

    def _check_choice(self, page, target, value, info=None):
        """Tick one visible radio or checkbox that matches the planned label."""
        wanted = str(target or "")
        saved = str(value or "")
        identity = str((info or {}).get("id") or "")
        try:
            return bool(page.evaluate(
                """([wanted, saved, identity]) => {
                    const clean = (text) => String(text || "").replace(/\\s+/g, " ").trim().toLowerCase();
                    const captionOf = (el) => {
                        let caption = el.getAttribute("aria-label") || "";
                        if (!caption && el.id) {
                            const found = Array.from(document.querySelectorAll("label")).find((item) => item.htmlFor === el.id);
                            if (found) caption = found.innerText || "";
                        }
                        if (!caption && el.closest("label")) caption = el.closest("label").innerText || "";
                        return caption;
                    };
                    const want = clean(wanted);
                    const need = clean(saved);
                    const boxes = Array.from(document.querySelectorAll("input[type=radio], input[type=checkbox]")).filter((el) => {
                        const style = window.getComputedStyle(el);
                        const box = el.getBoundingClientRect();
                        if (style.display === "none" || style.visibility === "hidden" || box.width < 8 || box.height < 8) return false;
                        const blob = [el.name, el.id, el.getAttribute("aria-label")].join(" ").toLowerCase();
                        if (blob.includes("otp") || blob.includes("captcha") || blob.includes("password")) return false;
                        const caption = captionOf(el);
                        const legendNode = el.closest("fieldset") ? el.closest("fieldset").querySelector("legend") : null;
                        const legend = clean(legendNode ? legendNode.innerText : "");
                        const matchesValue = !need || clean(caption) === need || clean(el.value) === need;
                        if (identity && el.id === identity) return matchesValue;
                        const matchesWanted = (
                            legend === want
                            || clean(caption) === want
                            || clean(el.name) === want
                            || clean(el.id) === want
                        );
                        return matchesWanted && matchesValue;
                    });
                    if (boxes.length !== 1) return false;
                    boxes[0].click();
                    return boxes[0].checked === true;
                }""",
                [wanted, saved, identity],
            ))
        except Exception:
            return False

    def _check_containing(self, page, text):
        info = None
        try:
            info = page.evaluate("""(text) => {
                const fold=(v)=>String(v||"").replace(/\\s+/g," ").trim().toLowerCase();
                const wordHit=(hay, needle)=>{
                    if(!needle)return false;
                    const h=fold(hay);
                    if(h===needle)return true;
                    // Avoid female matching male; require whole-word or exact value.
                    try{return new RegExp("(^|[^a-z0-9])"+needle.replace(/[.*+?^${}()|[\\]\\\\]/g,"\\\\$&")+"(?=[^a-z0-9]|$)", "i").test(String(hay||""));}
                    catch(e){return h.includes(needle);}
                };
                const want=fold(text);
                if(!want)return null;
                // Prefer the tightest node so a shared parent with two radios does
                // not always click the first option.
                const nodes=Array.from(document.querySelectorAll("label,td,div,span,p,li"))
                    .filter((item)=>wordHit(item.innerText, want))
                    .sort((a,b)=>fold(a.innerText).length-fold(b.innerText).length);
                for (const node of nodes) {
                    const candidates=Array.from(node.querySelectorAll("input[type=radio],input[type=checkbox]"));
                    if(!candidates.length){
                        const near=(node.closest("td,div,label,li")||node).querySelector("input[type=radio],input[type=checkbox]");
                        if(near)candidates.push(near);
                    }
                    for (const input of candidates) {
                        const row=input.closest("tr,label,li")||input.parentElement;
                        const caption=(()=>{
                            if(input.id){const lab=document.querySelector('label[for="'+input.id+'"]'); if(lab)return lab.innerText||"";}
                            if(input.closest("label"))return input.closest("label").innerText||"";
                            let sib=input.nextSibling; let bits=[];
                            while(sib && bits.length<4){ if(sib.nodeType===3)bits.push(sib.textContent||""); else if(sib.innerText)bits.push(sib.innerText); sib=sib.nextSibling; }
                            return bits.join(" ");
                        })();
                        const rowText=fold(row&&row.innerText||"");
                        if(!wordHit(caption, want) && !wordHit(input.value||"", want) && !wordHit(rowText, want)) continue;
                        // When several radios share a row, pick the one whose own caption/value matches.
                        if(candidates.length>1 && !wordHit(caption, want) && !wordHit(input.value||"", want)) continue;
                        const form=input.form;
                        return {kind:"input",type:(input.type||"").toLowerCase(),label:(caption||row&&row.innerText||input.value||"").slice(0,160),name:input.name||"",id:input.id||"",row:(row&&row.innerText||"").slice(0,200),form_method:form?(form.getAttribute("method")||"get").toLowerCase():"",form_action:form?(form.getAttribute("action")||""):""};
                    }
                }
                return null;
            }""", text)
        except Exception:
            return False
        if not info:
            return False
        allowed, _reason, _ = self._gateway_authorize(page, "check", text, info)
        if not allowed:
            return False
        try:
            return bool(page.evaluate(
                """(text) => {
                    const fold = (v) => String(v || "").replace(/\\s+/g, " ").trim().toLowerCase();
                    const wordHit = (hay, needle) => {
                        if (!needle) return false;
                        const h = fold(hay);
                        if (h === needle) return true;
                        try {
                            return new RegExp("(^|[^a-z0-9])" + needle.replace(/[.*+?^${}()|[\\]\\\\]/g, "\\\\$&") + "(?=[^a-z0-9]|$)", "i").test(String(hay || ""));
                        } catch (e) {
                            return h.includes(needle);
                        }
                    };
                    const needle = fold(text);
                    if (!needle) return false;
                    const nodes = Array.from(document.querySelectorAll("label, td, div, span, p, li"))
                        .filter((item) => wordHit(item.innerText, needle))
                        .sort((a, b) => fold(a.innerText).length - fold(b.innerText).length);
                    for (const node of nodes) {
                        const candidates = Array.from(node.querySelectorAll("input[type=radio], input[type=checkbox]"));
                        if (!candidates.length) {
                            const near = (node.closest("td, div, label, li") || node).querySelector("input[type=radio], input[type=checkbox]");
                            if (near) candidates.push(near);
                        }
                        for (const input of candidates) {
                            const row = input.closest("tr, label, li") || input.parentElement;
                            let caption = "";
                            if (input.id) {
                                const lab = document.querySelector('label[for="' + input.id + '"]');
                                if (lab) caption = lab.innerText || "";
                            }
                            if (!caption && input.closest("label")) caption = input.closest("label").innerText || "";
                            if (!caption) {
                                let sib = input.nextSibling;
                                const bits = [];
                                while (sib && bits.length < 4) {
                                    if (sib.nodeType === 3) bits.push(sib.textContent || "");
                                    else if (sib.innerText) bits.push(sib.innerText);
                                    sib = sib.nextSibling;
                                }
                                caption = bits.join(" ");
                            }
                            const rowText = (row && row.innerText) || "";
                            if (!wordHit(caption, needle) && !wordHit(input.value || "", needle) && !wordHit(rowText, needle)) continue;
                            if (candidates.length > 1 && !wordHit(caption, needle) && !wordHit(input.value || "", needle)) continue;
                            const own = (caption + " " + (input.id || "") + " " + (input.name || "")).toLowerCase();
                            if (/declar|hereby|consent|\\bagree\\b|i agree/.test(own)) continue;
                            input.click();
                            return !!input.checked;
                        }
                    }
                    return false;
                }""",
                text,
            ))
        except Exception:
            return False

    def _check_gender_radio(self, page, value, info=None):
        """Click the gender radio matching the saved profile (Male/Female/…)."""
        folded = " ".join(str(value or "").split()).casefold()
        aliases = {
            "male": ["male", "m", "1", "man", "पुरुष", "gender1"],
            "female": ["female", "f", "2", "woman", "महिला", "gender2"],
            "transgender": ["transgender", "trans", "t", "3", "other", "अन्य", "gender3"],
            "other": ["other", "o", "3", "transgender", "gender3"],
        }
        needles = []
        for key, words in aliases.items():
            if folded == key or folded.startswith(key) or key.startswith(folded):
                needles = words
                break
        if not needles and folded:
            needles = [folded]
        identity = str((info or {}).get("id") or "")
        name = str((info or {}).get("name") or "") or "gender"
        # Prefer Sarathi-style id gender1/2/3 when caption text is sparse.
        preferred_ids = {
            "male": "gender1",
            "female": "gender2",
            "transgender": "gender3",
            "other": "gender3",
        }
        for key, rid in preferred_ids.items():
            if folded == key or folded.startswith(key):
                try:
                    hit = page.evaluate(
                        """(rid) => {
                            const el = document.getElementById(rid);
                            if (!el || (el.type || "").toLowerCase() !== "radio") return null;
                            const form = el.form;
                            return {
                                kind: "input", type: "radio",
                                label: rid, name: el.name || "", id: el.id || "",
                                row: rid,
                                form_method: form ? (form.getAttribute("method") || "get").toLowerCase() : "",
                                form_action: form ? (form.getAttribute("action") || "") : "",
                                _direct: true,
                            };
                        }""",
                        rid,
                    )
                except Exception:
                    hit = None
                if isinstance(hit, dict):
                    allowed, _reason, _ = self._gateway_authorize(page, "check", rid, hit)
                    if allowed:
                        try:
                            if bool(page.evaluate(
                                """(rid) => {
                                    const el = document.getElementById(rid);
                                    if (!el) return false;
                                    el.checked = true;
                                    el.click();
                                    el.dispatchEvent(new Event("input", { bubbles: true }));
                                    el.dispatchEvent(new Event("change", { bubbles: true }));
                                    return !!el.checked;
                                }""",
                                rid,
                            )):
                                return True
                        except Exception:
                            pass
                break
        try:
            info_hit = page.evaluate(
                """([needles, name, identity]) => {
                    const fold=(v)=>String(v||"").replace(/\\s+/g," ").trim().toLowerCase();
                    const wordHit=(hay, needle)=>{
                        const h=fold(hay); const n=fold(needle);
                        if(!n)return false;
                        if(h===n)return true;
                        try{return new RegExp("(^|[^a-z0-9])"+n.replace(/[.*+?^${}()|[\\]\\\\]/g,"\\\\$&")+"(?=[^a-z0-9]|$)", "i").test(String(hay||""));}
                        catch(e){return h.includes(n);}
                    };
                    const boxes=Array.from(document.querySelectorAll("input[type=radio]")).filter((el)=>{
                        const style=getComputedStyle(el);
                        if(style.display==="none"||style.visibility==="hidden")return false;
                        const blob=[el.name,el.id].join(" ").toLowerCase();
                        return blob.includes("gender") || blob.includes("sex") || (name && fold(el.name)===fold(name));
                    });
                    for (const needle of needles) {
                        for (const el of boxes) {
                            let caption="";
                            if(el.id){const lab=document.querySelector('label[for="'+el.id+'"]'); if(lab)caption=lab.innerText||"";}
                            if(!caption && el.closest("label")) caption=el.closest("label").innerText||"";
                            if(!caption){
                                let sib=el.nextSibling; const bits=[];
                                while(sib && bits.length<4){ if(sib.nodeType===3)bits.push(sib.textContent||""); else if(sib.innerText)bits.push(sib.innerText); sib=sib.nextSibling; }
                                caption=bits.join(" ");
                            }
                            if(wordHit(caption, needle) || wordHit(el.value||"", needle) || fold(el.id)===fold(needle) || (identity && el.id===identity && wordHit(caption+" "+el.value, needle))){
                                const form=el.form;
                                return {kind:"input",type:"radio",label:(caption||el.value||"").slice(0,120),name:el.name||"",id:el.id||"",row:caption.slice(0,160),form_method:form?(form.getAttribute("method")||"get").toLowerCase():"",form_action:form?(form.getAttribute("action")||""):"",_needle:needle};
                            }
                        }
                    }
                    return null;
                }""",
                [needles, name, identity],
            )
        except Exception:
            return False
        if not isinstance(info_hit, dict):
            return False
        allowed, _reason, _ = self._gateway_authorize(
            page, "check", info_hit.get("label") or needles[0], info_hit
        )
        if not allowed:
            return False
        try:
            return bool(page.evaluate(
                """([needles, name]) => {
                    const fold=(v)=>String(v||"").replace(/\\s+/g," ").trim().toLowerCase();
                    const wordHit=(hay, needle)=>{
                        const h=fold(hay); const n=fold(needle);
                        if(!n)return false;
                        if(h===n)return true;
                        try{return new RegExp("(^|[^a-z0-9])"+n.replace(/[.*+?^${}()|[\\]\\\\]/g,"\\\\$&")+"(?=[^a-z0-9]|$)", "i").test(String(hay||""));}
                        catch(e){return h.includes(n);}
                    };
                    const boxes=Array.from(document.querySelectorAll("input[type=radio]")).filter((el)=>{
                        const style=getComputedStyle(el);
                        if(style.display==="none"||style.visibility==="hidden")return false;
                        const blob=[el.name,el.id].join(" ").toLowerCase();
                        return blob.includes("gender") || blob.includes("sex") || (name && fold(el.name)===fold(name));
                    });
                    for (const needle of needles) {
                        for (const el of boxes) {
                            let caption="";
                            if(el.id){const lab=document.querySelector('label[for="'+el.id+'"]'); if(lab)caption=lab.innerText||"";}
                            if(!caption && el.closest("label")) caption=el.closest("label").innerText||"";
                            if(!caption){
                                let sib=el.nextSibling; const bits=[];
                                while(sib && bits.length<4){ if(sib.nodeType===3)bits.push(sib.textContent||""); else if(sib.innerText)bits.push(sib.innerText); sib=sib.nextSibling; }
                                caption=bits.join(" ");
                            }
                            if(wordHit(caption, needle) || wordHit(el.value||"", needle) || fold(el.id)===fold(needle)){
                                el.checked = true;
                                el.click();
                                el.dispatchEvent(new Event("input", { bubbles: true }));
                                el.dispatchEvent(new Event("change", { bubbles: true }));
                                return !!el.checked;
                            }
                        }
                    }
                    return false;
                }""",
                [needles, name],
            ))
        except Exception:
            return False

    def _choose_vehicle(self, page, vehicle):
        phrases = {
            "mcwog": ["without gear", "mcwog"],
            "mcwg": ["mcwg", "motor cycle with gear"],
            "lmv": ["light motor vehicle", "motor car", "lmv"],
        }.get(vehicle, [])
        if not phrases:
            return False
        try:
            info = page.evaluate("""(phrases) => {
                const match=(text)=>phrases.some((p)=>String(text||"").toLowerCase().includes(p));
                let el=Array.from(document.querySelectorAll("select")).find((n)=>Array.from(n.options).some((o)=>match(o.text)));
                if(!el)el=Array.from(document.querySelectorAll('input[type=radio],input[type=checkbox]')).find((n)=>match((n.closest("tr,fieldset,section,div")||n.parentElement||{}).innerText));
                if(!el)return null;const row=el.closest("tr,label,li")||el.parentElement;
                const form=el.form;
                return {kind:el.tagName.toLowerCase(),type:(el.type||el.tagName).toLowerCase(),label:(row&&row.innerText||"").slice(0,180),row:(row&&row.innerText||"").slice(0,200),form_method:form?(form.getAttribute("method")||"get").toLowerCase():"",form_action:form?(form.getAttribute("action")||""):""};
            }""", phrases)
            if not info:
                return False
            action = "select" if info and info.get("kind") == "select" else "check"
            allowed, _reason, _ = self._gateway_authorize(page, action, "vehicle", info)
            if not allowed:
                return False
        except Exception:
            return False
        try:
            return bool(page.evaluate(
                """(phrases) => {
                    const match = (text) => phrases.some((item) => String(text || "").toLowerCase().includes(item));
                    const mover = Array.from(document.querySelectorAll("button, input[type=button]")).find((el) => {
                        const label = String(el.value || el.textContent || "").replace(/\\s+/g, " ").trim();
                        return label === "=>" || label === ">>";
                    });
                    if (mover) {
                        for (const select of document.querySelectorAll("select")) {
                            const option = Array.from(select.options).find((item) => match(item.text));
                            if (!option) continue;
                            option.selected = true;
                            mover.click();
                            return true;
                        }
                    }
                    for (const select of document.querySelectorAll("select")) {
                        const option = Array.from(select.options).find((item) => match(item.text));
                        if (!option) continue;
                        select.value = option.value;
                        select.dispatchEvent(new Event("change", { bubbles: true }));
                        return true;
                    }
                    const labelFor = (input) => {
                        const direct = input.closest("label");
                        if (direct && direct.innerText) return direct.innerText;
                        const cell = input.closest("td, th");
                        const row = input.closest("tr");
                        if (!row || !cell) return (input.parentElement && input.parentElement.innerText) || "";
                        const cells = Array.from(row.children);
                        const next = cells[cells.indexOf(cell) + 1];
                        return ((cell.innerText || "") + " " + ((next && next.innerText) || ""));
                    };
                    for (const input of document.querySelectorAll("input[type=checkbox], input[type=radio]")) {
                        if (!match(labelFor(input))) continue;
                        input.click();
                        return true;
                    }
                    return false;
                }""",
                phrases,
            ))
        except Exception:
            return False

    def _asks_for_otp_or_captcha(self, page):
        """True when a visible OTP/CAPTCHA input or request button exists.

        Help text alone is not enough. A Send/Generate OTP button is a live step.
        """
        evidence = self._page_evidence(page)
        if evidence.get("read") is not True:
            return False
        if evidence.get("has_unfilled_otp"):
            return True
        if evidence.get("has_unfilled_captcha") and not evidence.get("ll_final_captcha_only"):
            return True
        # The application is on screen and the challenge boxes are not empty.
        # A leftover Submit OTP button must not pause the rest of the form.
        if self._page_has_portal_profile_ids(page) or (
            evidence.get("has_text_entry")
            and not evidence.get("has_otp_control")
            and not evidence.get("has_captcha_control")
        ):
            return False
        if evidence.get("has_otp_control") or evidence.get("has_captcha_control"):
            return True
        try:
            return bool(page.evaluate("""() => {
                const visible = (el) => {
                    const r = el.getBoundingClientRect();
                    const s = getComputedStyle(el);
                    return s.display !== "none" && s.visibility !== "hidden" && r.width > 0 && r.height > 0;
                };
                const cue = /\\b(send|generate|get|resend)\\s*otp\\b|\\botp\\b|captcha/i;
                return Array.from(document.querySelectorAll(
                    "button, input[type=button], input[type=submit], a[href], [role=button]"
                )).some((el) => {
                    if (!visible(el)) return false;
                    const text = [el.innerText, el.value, el.getAttribute("aria-label"), el.id, el.name]
                        .join(" ").replace(/\\s+/g, " ").trim();
                    return cue.test(text);
                });
            }"""))
        except Exception:
            return False

    def _learner_application_ready(self, page):
        """True when learner portal reached a fillable application / CAPTCHA stage.

        Used to hand navigation off to the Universal Engine for fill+readback.
        Does not mean eKYC or final form is complete.
        """
        if page is None:
            return False
        url = (page.url or "").casefold()
        if any(
            token in url
            for token in (
                "newll_displaynewll",
                "newll_executenewll",
                "newll_display",
                "llapplication",
            )
        ):
            return True
        try:
            found = page.evaluate(
                """() => {
                  const cat = document.querySelectorAll(
                    '#applCategory, select[name=\"applCategory\"]'
                  ).length;
                  const licence = document.querySelectorAll(
                    '#licenceType1, input[name=\"licenceType\"]'
                  ).length;
                  const captcha = document.querySelectorAll(
                    '#entcaptxt, input[name=\"entcaptxt\"]'
                  ).length;
                  return {cat, licence, captcha};
                }"""
            ) or {}
        except Exception:
            found = {}
        if int(found.get("cat") or 0) > 0 and int(found.get("licence") or 0) > 0:
            return True
        if int(found.get("captcha") or 0) > 0 and int(found.get("licence") or 0) > 0:
            return True
        return False

    def _advance_generic_portal(self, page):
        """One safe Apply/Start/Continue hop on an unfamiliar portal landing page.

        Uses label + href only. Never OTP/CAPTCHA/payment/final Submit.
        Not tied to one government site.
        """
        from app.safety_controller import (
            ActionGateway,
            assess_safe_link_navigation,
            new_network_permit,
        )

        if page is None or self._actor != "ai" or self._handoff_required:
            return False
        if bool(getattr(self, "_generic_portal_hopped", False)):
            return False
        try:
            candidates = page.evaluate(
                """() => {
                  const clean = (t) => String(t || "").replace(/\\s+/g, " ").trim();
                  return Array.from(document.querySelectorAll("a[href],button,input[type=button]")).map((el) => {
                    const r = el.getBoundingClientRect();
                    return {
                      kind: el.tagName.toLowerCase() === "a" ? "a" : "button",
                      type: (el.getAttribute("type") || (el.tagName.toLowerCase() === "button" ? "button" : "")).toLowerCase(),
                      label: clean(el.innerText || el.value || el.getAttribute("aria-label") || ""),
                      href: el.getAttribute("href") || "",
                      onclick: (el.getAttribute("onclick") || "").slice(0, 200),
                      visible: !!(r.width && r.height),
                    };
                  }).filter((item) => item.label && item.visible);
                }"""
            ) or []
        except Exception:
            return False
        evidence = self._page_evidence(page)
        chosen = None
        for item in candidates:
            if not isinstance(item, dict):
                continue
            ok, _why = assess_safe_link_navigation(item, evidence)
            if ok:
                chosen = item
                break
            # Continue/Next buttons remain under progression rules.
            from app.safety_controller import assess_progression

            ok, _why = assess_progression(item, evidence)
            if ok:
                chosen = item
                break
        if not chosen:
            return False
        label = str(chosen.get("label") or "")
        info = self._control_info(page, label) or chosen
        allowed, _reason = ActionGateway.authorize(
            {"action": "click", "target": label},
            info,
            "",
            evidence,
        )
        if not allowed:
            return False
        self._network_permit = new_network_permit(page.url or "", document_any=True)
        before = page.url or ""
        try:
            clicked = bool(
                page.evaluate(
                    """([label, href]) => {
                      const clean = (t) => String(t || "").replace(/\\s+/g, " ").trim().toLowerCase();
                      const want = clean(label);
                      let el = null;
                      if (href) {
                        el = Array.from(document.querySelectorAll("a[href]")).find(
                          (a) => (a.getAttribute("href") || "") === href
                        );
                      }
                      if (!el) {
                        el = Array.from(document.querySelectorAll(
                          "a[href],button,input[type=button]"
                        )).find((node) => clean(node.innerText || node.value || "") === want);
                      }
                      if (!el) return false;
                      el.dispatchEvent(new MouseEvent("click", {
                        bubbles: true, cancelable: true, view: window
                      }));
                      return true;
                    }""",
                    [label, str(chosen.get("href") or "")],
                )
            )
        except Exception:
            clicked = False
        if not clicked:
            return False
        self._generic_portal_hopped = True
        try:
            page.wait_for_function(
                "(before) => location.href !== before",
                arg=before,
                timeout=12000,
            )
        except Exception:
            self._wait_page(page)
        return True

    def _advance_learner_licence_portal(self, page):
        """Public learner-portal hops toward the LL application stage.

        Detects contactless / newLLDet links and Continue on instruction pages.
        Never solves CAPTCHA/OTP; never payment/final submit. Not a second engine —
        only progression before Universal fill.
        """
        from urllib.parse import urljoin, urlsplit

        from app.safety_controller import new_network_permit

        if page is None or self._actor != "ai" or self._handoff_required:
            return False
        advanced = False
        already_ready = self._learner_application_ready(page)
        # When already on LL entry, skip further portal hops; still seed safe defaults.
        entry = None
        if not already_ready:
            # Contactless dialog/links can appear shortly after state selection.
            for _attempt in range(4):
                try:
                    entry = page.evaluate(
                        """() => {
                          const clean = (t) => String(t || "").replace(/\\s+/g, " ").trim().toLowerCase();
                          const links = Array.from(document.querySelectorAll("a[href]"));
                          const score = (a) => {
                            const h = a.getAttribute("href") || "";
                            const t = clean(a.textContent);
                            if (t === "issue of learners licence" && /contactlessekyc/i.test(h)) return 8;
                            if (/contactlessekyc\\.do/i.test(h) && /q=501/i.test(h)) return 7;
                            if (/contactlessekyc\\.do/i.test(h) && /learner|ll\\b|शिक्षार्थी|learners|issue of learners/i.test(t)) return 6;
                            if (/contactlessekyc\\.do/i.test(h) && /newlldet/i.test(h)) return 5;
                            if (/contactlessekyc\\.do/i.test(h)) return 4;
                            if (/newLLDet\\.do/i.test(h) && /apply for learner licence|application for new learner/i.test(t)) return 3;
                            if (/newLLDet\\.do/i.test(h) && /learner|apply|ll\\b/i.test(t)) return 2;
                            return 0;
                          };
                          links.sort((a, b) => score(b) - score(a));
                          const best = links.find((a) => score(a) > 0);
                          if (best) {
                            return {
                              mode: "href",
                              href: best.getAttribute("href") || "",
                              label: clean(best.textContent).slice(0, 120),
                            };
                          }
                          // Known portal entry may be a JS button whose onclick opens contactless/newLLDet.
                          const nodes = Array.from(document.querySelectorAll(
                            "button,input[type=button],a,[role=button]"
                          ));
                          const wanted = nodes.find((el) => {
                            const label = clean(el.innerText || el.value || "");
                            if (label !== "issue of learners licence"
                                && label !== "apply for learner licence"
                                && label !== "application for new learner licence") {
                              return false;
                            }
                            const dest = [
                              el.getAttribute("href") || "",
                              el.getAttribute("onclick") || "",
                              el.form ? (el.form.getAttribute("action") || "") : "",
                            ].join(" ");
                            return /contactlessekyc\\.do|newLLDet\\.do/i.test(dest);
                          });
                          if (!wanted) return null;
                          return {
                            mode: "entry_control",
                            href: wanted.getAttribute("href") || "",
                            onclick: (wanted.getAttribute("onclick") || "").slice(0, 300),
                            label: clean(wanted.innerText || wanted.value || "").slice(0, 120),
                            id: wanted.id || "",
                          };
                        }"""
                    )
                except Exception:
                    entry = None
                if isinstance(entry, dict) and (entry.get("href") or entry.get("mode") == "entry_control"):
                    break
                try:
                    page.wait_for_timeout(700)
                except Exception:
                    break
                page = self._live_page()
                if page is None:
                    break
        def _js_click_entry(href_value, label_value=""):
            """Sarathi menu/dialog links often ignore Playwright actionability; use DOM click."""
            before = page.url or ""
            clicked = bool(
                page.evaluate(
                    """([href, label]) => {
                      const clean = (t) => String(t || "").replace(/\\s+/g, " ").trim().toLowerCase();
                      const wantHref = String(href || "");
                      const wantLabel = clean(label);
                      let el = null;
                      if (wantHref) {
                        el = Array.from(document.querySelectorAll("a[href]")).find(
                          (a) => (a.getAttribute("href") || "") === wantHref
                        );
                      }
                      if (!el && (wantLabel.includes("issue of learners") || wantHref.includes("contactlessekyc"))) {
                        el = Array.from(document.querySelectorAll("a[href*='contactlessekyc']")).find(
                          (a) => clean(a.innerText || "").includes("issue of learners")
                        ) || document.querySelector("a[href*='contactlessekyc.do'][href*='q=501']");
                      }
                      if (!el && wantHref.toLowerCase().includes("newlldet")) {
                        const links = Array.from(document.querySelectorAll("a[href*='newLLDet']"));
                        el = links.find((a) => {
                          const r = a.getBoundingClientRect();
                          return r.width > 0 && r.height > 0;
                        }) || links[0] || null;
                      }
                      if (!el && wantLabel) {
                        el = Array.from(document.querySelectorAll(
                          "a,button,input[type=button],[role=button]"
                        )).find((node) => clean(node.innerText || node.value || "") === wantLabel);
                      }
                      if (!el) return false;
                      el.dispatchEvent(new MouseEvent("click", {
                        bubbles: true, cancelable: true, view: window
                      }));
                      return true;
                    }""",
                    [str(href_value or ""), str(label_value or "")],
                )
            )
            if not clicked:
                return False
            try:
                page.wait_for_function(
                    "(before) => location.href !== before",
                    arg=before,
                    timeout=15000,
                )
            except Exception:
                self._wait_page(page)
            return True

        if isinstance(entry, dict) and entry.get("mode") == "href" and entry.get("href"):
            href = str(entry.get("href") or "")
            label = str(entry.get("label") or "")
            self._network_permit = new_network_permit(page.url or "", document_any=True)
            if _js_click_entry(href, label):
                advanced = True
            else:
                try:
                    loc = page.locator(f"a[href=\"{href}\"]")
                    if loc.count() == 0:
                        loc = page.locator(
                            "a[href*='contactlessekyc.do'][href*='q=501'], "
                            "a[href*='contactlessekyc'], a[href*='newLLDet']"
                        )
                    with page.expect_navigation(timeout=45000, wait_until="domcontentloaded"):
                        loc.first.click(force=True, timeout=8000)
                    advanced = True
                except Exception:
                    try:
                        page.locator(
                            "a[href*='contactlessekyc.do'][href*='q=501'], a[href*='contactlessekyc']"
                        ).first.click(force=True, timeout=5000)
                        self._wait_page(page)
                        advanced = True
                    except Exception:
                        pass
            page = self._live_page()
        elif isinstance(entry, dict) and entry.get("mode") == "entry_control":
            # Destination-verified ISSUE/Apply control — click once with document permit.
            self._network_permit = new_network_permit(page.url or "", document_any=True)
            label = str(entry.get("label") or "ISSUE OF LEARNERS LICENCE")
            try:
                info = self._control_info(page, label) or {
                    "kind": "button" if not entry.get("href") else "a",
                    "type": "button",
                    "label": label,
                    "href": entry.get("href") or "",
                    "onclick": entry.get("onclick") or "",
                    "id": entry.get("id") or "",
                }
                allowed, _reason, info = self._gateway_authorize(page, "click", label, info)
                if allowed and info:
                    if _js_click_entry(info.get("href") or entry.get("href") or "", label):
                        advanced = True
            except Exception:
                pass
            page = self._live_page()

        page = self._live_page()
        if page is None:
            return advanced
        try:
            body = (page.inner_text("body") or "")[:2000].casefold()
        except Exception:
            body = ""
        url_l = (page.url or "").casefold()
        continue_btn = page.locator(
            "input[type=button][value='Continue'], input[type=submit][value='Continue'], button:has-text('Continue')"
        )
        if (
            not self._learner_application_ready(page)
            and continue_btn.count() > 0
            and (
                "instruction" in body
                or "fill application details" in body
                or "newlldet" in url_l
                or "stage" in body
            )
        ):
            try:
                page.evaluate(
                    "() => document.querySelectorAll('form').forEach((f) => f.setAttribute('data-fb-permit', '1'))"
                )
            except Exception:
                pass
            forms = []
            try:
                forms = page.evaluate(
                    """() => Array.from(document.forms).map((f) => ({
                      method: (f.method || '').toLowerCase(),
                      action: f.getAttribute('action') || f.action || ''
                    }))"""
                ) or []
            except Exception:
                forms = []
            armed = False
            for form in forms:
                if str(form.get("method") or "") == "post":
                    path = urlsplit(urljoin(page.url or "", str(form.get("action") or page.url or ""))).path
                    self._network_permit = new_network_permit(page.url or "", post_path=path)
                    armed = True
                    break
            if not armed:
                self._network_permit = new_network_permit(page.url or "", document_any=True)
            try:
                with page.expect_navigation(timeout=25000, wait_until="domcontentloaded"):
                    continue_btn.first.click(timeout=5000)
                advanced = True
            except Exception:
                try:
                    continue_btn.first.click(force=True, timeout=3000)
                    self._wait_page(page)
                    advanced = True
                except Exception:
                    pass
            page = self._live_page()

        page = self._live_page()
        if page is None:
            return advanced
        # Safe LL entry choices only — CAPTCHA stays empty for the user.
        try:
            cat = page.locator("select#applCategory, select[name='applCategory']")
            if cat.count() > 0 and cat.first.is_visible():
                try:
                    cat.first.select_option(label="General")
                    advanced = True
                except Exception:
                    try:
                        cat.first.select_option(value="G")
                        advanced = True
                    except Exception:
                        pass
        except Exception:
            pass
        try:
            checked = page.evaluate(
                """() => {
                  const el = document.querySelector('#licenceType1, input[name=licenceType][value=\"1\"]');
                  if (!el) return null;
                  el.checked = true;
                  el.dispatchEvent(new Event('change', {bubbles: true}));
                  return !!el.checked;
                }"""
            )
            if checked:
                advanced = True
        except Exception:
            pass
        # Choice-step Submit (submitOfNewLL) → personal details. Not final Submit:
        # only when name/address portal ids are still absent (no free-text entry yet).
        try:
            page = self._live_page() or page
            if page is not None and not self._page_has_portal_profile_ids(page):
                if self._click_sarathi_choice_step_submit(page):
                    advanced = True
                    page = self._live_page() or page
                    self._wait_page(page)
        except Exception:
            pass
        return advanced

    def _seed_sarathi_auth_choice(self, page):
        """Select saved Non-eKYC / Aadhaar radio when present. Never invent OTP."""
        if page is None:
            return False
        choice = getattr(self, "_learner_choice", None) or {}
        auth = str(choice.get("auth") or "").strip()
        needle = {
            "sarathi": "Sarathi Mobile",
            "aadhaar": "Aadhaar Authentication",
        }.get(auth.casefold(), auth)
        if needle and self._check_containing(page, needle):
            return True
        # Prefer already-checked radio; else leave for the person.
        try:
            return bool(
                page.evaluate(
                    """() => {
                      const radios = Array.from(document.querySelectorAll('input[type=radio]'));
                      const auth = radios.filter((el) => {
                        const label = (el.closest('label') && el.closest('label').innerText)
                          || (el.id && (document.querySelector('label[for=\"'+el.id+'\"]')||{}).innerText)
                          || '';
                        const blob = [el.name, el.id, label].join(' ').toLowerCase();
                        return /aadhaar|sarathi\\s*mobile|authentication/.test(blob);
                      });
                      if (!auth.length) return false;
                      if (auth.some((el) => el.checked)) return true;
                      const sarathi = auth.find((el) => {
                        const label = (el.closest('label') && el.closest('label').innerText)
                          || (el.id && (document.querySelector('label[for=\"'+el.id+'\"]')||{}).innerText)
                          || '';
                        return /sarathi\\s*mobile/i.test(label + ' ' + (el.id||'') + ' ' + (el.name||''));
                      });
                      // Only auto-pick Sarathi Mobile when that option exists and
                      // nothing is checked — never force Aadhaar.
                      if (!sarathi) return false;
                      sarathi.checked = true;
                      sarathi.dispatchEvent(new Event('input', {bubbles: true}));
                      sarathi.dispatchEvent(new Event('change', {bubbles: true}));
                      return !!sarathi.checked;
                    }"""
                )
            )
        except Exception:
            return False

    def _click_sarathi_choice_step_submit(self, page):
        """Click intermediate choice-step Submit (licence type OR auth method).

        Covers submitOfNewLL and plain Submit on Non-eKYC auth radios.
        Requires visible choice controls and no free-text entry. Does not solve
        CAPTCHA/OTP. Final personal-form Submit stays blocked elsewhere.
        """
        from urllib.parse import urljoin, urlsplit

        from app.safety_controller import assess_progression, new_network_permit

        if page is None or self._actor != "ai" or self._handoff_required:
            return False
        if self._visible_generate_otp(page):
            return False
        submit_sel = (
            "#submitOfNewLL, input#submitOfNewLL, input[name='newll.submit'], "
            "input[type='submit'][value='Submit'], button[type='submit']"
        )
        if page.locator(submit_sel).count() <= 0:
            return False
        # Seed auth radio before evidence / click when this is the Non-eKYC page.
        self._seed_sarathi_auth_choice(page)
        evidence = self._page_evidence(page)
        if evidence.get("read") is not True:
            return False
        if evidence.get("has_text_entry"):
            return False
        if not evidence.get("has_choice_controls"):
            return False
        if evidence.get("has_unfilled_captcha") or evidence.get("has_unfilled_otp"):
            return False
        info = self._control_info(page, "Submit")
        if not isinstance(info, dict):
            info = {
                "kind": "input",
                "type": "submit",
                "label": "Submit",
                "id": "submitOfNewLL",
                "name": "newll.submit",
            }
        # Choice-step progression check (same rule as safety tests).
        allowed, reason = assess_progression(info, evidence)
        if not allowed:
            return False
        form_method = str(info.get("form_method") or "post").lower() or "post"
        action_url = urljoin(page.url or "", str(info.get("form_action") or page.url or ""))
        path = urlsplit(action_url).path or urlsplit(page.url or "").path or "/"
        if form_method == "post":
            self._network_permit = new_network_permit(page.url or "", post_path=path)
        else:
            self._network_permit = new_network_permit(
                page.url or "", document_path=path, query_exact=False
            )
        try:
            page.evaluate(
                "() => document.querySelectorAll('form').forEach((f) => f.setAttribute('data-fb-permit', '1'))"
            )
        except Exception:
            pass
        before = page.url or ""
        before_sig = self._control_signature(page)
        clicked = False
        try:
            with page.expect_navigation(timeout=25000, wait_until="domcontentloaded"):
                page.locator(submit_sel).first.click(timeout=5000)
            clicked = True
        except Exception:
            try:
                page.locator(submit_sel).first.click(force=True, timeout=3000)
                self._wait_page(page)
                clicked = True
            except Exception:
                # Fallback: named Submit through the gateway (same intermediate rule).
                clicked = self._click_named(page, "Submit")
                if clicked:
                    self._wait_page(page)
        if not clicked:
            return False
        page = self._live_page() or page
        after = ""
        try:
            after = str((page.url if page is not None else "") or "")
        except Exception:
            after = ""
        if after and after != before:
            return True
        if self._page_has_portal_profile_ids(page):
            return True
        try:
            return self._control_signature(page) != before_sig
        except Exception:
            return False

    def _dismiss_contactless(self, page):
        """Close contactless chrome only after learner entry was attempted when focused."""
        from app.legacy_portal import legacy_portal_enabled

        if (
            legacy_portal_enabled()
            and getattr(self, "_learner_focus", False)
            and self._advance_learner_licence_portal(page)
        ):
            return True
        allowed, reason, _ = self._gateway_authorize(page, "close", "dialog", {"kind": "dialog"})
        if not allowed:
            self._show_handoff(page, reason)
            return False
        removed = False
        script = """() => {
            const title = "contactless licence services";
            const nodes = Array.from(document.querySelectorAll("body *"));
            const boxes = nodes.filter((el) => {
                const text = (el.innerText || "").toLowerCase();
                return text.includes(title) && text.includes("issue of learners licence");
            });
            boxes.sort((a, b) => (a.innerText || "").length - (b.innerText || "").length);
            const box = boxes[0];
            if (!box) return false;
            const parent = box.parentElement;
            const cls = String((parent && parent.className) || "").toLowerCase();
            const target = parent && parent !== document.body && (
                cls.includes("dialog") || cls.includes("modal") || cls.includes("popup")
            ) ? parent : box;
            target.remove();
            document.querySelectorAll(
                ".ui-widget-overlay, .modal-backdrop, .blockOverlay"
            ).forEach((el) => el.remove());
            return true;
        }"""
        for frame in self._frames(page):
            try:
                if frame.evaluate(script):
                    removed = True
            except Exception:
                continue
        return removed

    def _click_exact_link(self, page, name):
        # Resolve the link before authorize. A missing menu label must not hand off
        # while the walker still has other safe ways to move.
        info = self._control_info(page, name)
        if not isinstance(info, dict):
            info = self._link_info(page, name)
        if not isinstance(info, dict):
            return False
        allowed, _reason, info = self._gateway_authorize(page, "click", name, info)
        if not allowed or not info:
            return False
        script = """(name) => {
            const wanted = String(name || "").replace(/\\s+/g, " ").trim().toLowerCase();
            if (!wanted) return false;
            const nodes = Array.from(document.querySelectorAll("a[href]"));
            const textOf = (item) => (item.innerText || "").replace(/\\s+/g, " ").trim().toLowerCase();
            let hits = nodes.filter((item) => textOf(item) === wanted);
            if (!hits.length) {
                hits = nodes.filter((item) => {
                    const text = textOf(item);
                    return text.includes(wanted) && text.length < wanted.length + 20;
                });
            }
            hits.sort((a, b) => textOf(a).length - textOf(b).length);
            if (!hits.length) return false;
            hits[0].click();
            return true;
        }"""
        for frame in self._frames(page):
            try:
                if frame.evaluate(script, name):
                    return True
            except Exception:
                continue
        return False

    def _link_info(self, page, name):
        """Build control info for an exact/near-exact visible link label."""
        try:
            return page.evaluate(
                """(name) => {
                    const wanted = String(name || "").replace(/\\s+/g, " ").trim().toLowerCase();
                    if (!wanted) return null;
                    const textOf = (item) => (item.innerText || "").replace(/\\s+/g, " ").trim().toLowerCase();
                    const nodes = Array.from(document.querySelectorAll("a[href]"));
                    let hits = nodes.filter((item) => textOf(item) === wanted);
                    if (!hits.length) {
                        hits = nodes.filter((item) => {
                            const text = textOf(item);
                            return text.includes(wanted) && text.length < wanted.length + 20;
                        });
                    }
                    hits.sort((a, b) => textOf(a).length - textOf(b).length);
                    const el = hits[0];
                    if (!el) return null;
                    return {
                        kind: "a",
                        type: "link",
                        role: "link",
                        label: (el.innerText || "").replace(/\\s+/g, " ").trim(),
                        name: "",
                        id: el.id || "",
                        placeholder: "",
                        aria_label: el.getAttribute("aria-label") || "",
                        autocomplete: "",
                        href: el.getAttribute("href") || "",
                        row: "",
                        form_method: "",
                        form_action: "",
                    };
                }""",
                name,
            )
        except Exception:
            return None

    def _page_brief(self, page, needles=None):
        wanted = [str(item) for item in (needles or []) if str(item or "").strip()]
        script = """(needles) => {
            const clean = (value) => String(value || "").replace(/\\s+/g, " ").trim();
            const captionText = (value) => {
                const text = clean(value);
                if (!text || text.length > 80 || !/[a-z0-9\\u0900-\\u097f]/i.test(text)) return "";
                return text;
            };
            const isControl = (node) => node && node.nodeType === 1 && ["INPUT", "SELECT", "TEXTAREA"].includes(node.tagName)
                && !["hidden", "submit", "button", "reset", "image"].includes((node.getAttribute("type") || "").toLowerCase());
            const cellParts = (cell) => {
                const parts = [];
                const walk = (node) => {
                    for (const child of Array.from(node.childNodes || [])) {
                        if (child.nodeType === 3) {
                            const text = clean(child.textContent);
                            if (!text) continue;
                            if (parts.length && parts[parts.length - 1].kind === "text") parts[parts.length - 1].text += " " + text;
                            else parts.push({kind: "text", text});
                        } else if (child.nodeType === 1 && !["SCRIPT", "STYLE"].includes(child.tagName)) {
                            if (isControl(child)) parts.push({kind: "control", node: child});
                            else walk(child);
                        }
                    }
                };
                walk(cell);
                return parts;
            };
            const cellControls = (cell) => cellParts(cell).filter((part) => part.kind === "control").map((part) => part.node);
            const pureText = (cell) => {
                const parts = cellParts(cell);
                if (parts.some((part) => part.kind === "control")) return "";
                return captionText(parts.filter((part) => part.kind === "text").map((part) => part.text).join(" "));
            };
            const tableContext = (el) => {
                const found = {label: "", question: "", section: ""};
                const headings = Array.from(document.querySelectorAll("h1,h2,h3,h4,h5,h6"));
                for (let index = headings.length - 1; index >= 0; index -= 1) {
                    const heading = headings[index];
                    if (heading.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) {
                        const text = captionText(heading.innerText);
                        if (text) { found.section = text; break; }
                    }
                }
                const cell = el.closest("td, th");
                const row = el.closest("tr");
                const cells = row ? Array.from(row.children).filter((node) => node.tagName === "TD" || node.tagName === "TH") : [];
                if (!cell || !cells.includes(cell)) return found;
                const parts = cellParts(cell);
                const controls = parts.filter((part) => part.kind === "control").map((part) => part.node);
                if (!controls.includes(el)) return found;
                let caption = "";
                let start = -1;
                for (let earlier = cells.indexOf(cell) - 1; earlier >= 0; earlier -= 1) {
                    if (cellControls(cells[earlier]).length) break;
                    const text = pureText(cells[earlier]);
                    if (text) { caption = text; start = earlier; break; }
                }
                let ownsCaption = false;
                if (start >= 0) {
                    const following = [];
                    for (const later of cells.slice(start + 1)) {
                        if (pureText(later)) break;
                        if (cellControls(later).length) following.push(later);
                    }
                    ownsCaption = following.length === 1 && following[0] === cell;
                }
                const radios = controls.filter((node) => (node.getAttribute("type") || "").toLowerCase() === "radio");
                const names = new Set(radios.map((node) => node.getAttribute("name") || ""));
                const afterText = (node) => {
                    const from = parts.findIndex((part) => part.kind === "control" && part.node === node);
                    const bits = [];
                    for (const part of parts.slice(from + 1)) {
                        if (part.kind === "control") break;
                        bits.push(part.text);
                    }
                    return captionText(bits.join(" "));
                };
                if (radios.length && radios.length === controls.length && names.size === 1 && !names.has("") && ownsCaption) {
                    found.question = caption;
                    if (radios.every((node) => afterText(node))) found.label = afterText(el);
                    return found;
                }
                const beforeText = () => {
                    const seen = [];
                    let pending = "";
                    for (const part of parts) {
                        if (part.kind === "text") pending = clean(pending + " " + part.text);
                        else { seen.push([part.node, captionText(pending)]); pending = ""; }
                    }
                    if (!seen.length || seen.some((item) => !item[1])) return "";
                    const own = seen.find((item) => item[0] === el);
                    return own ? own[1] : "";
                };
                const writers = controls.filter((node) => (node.getAttribute("type") || "").toLowerCase() !== "radio" && !node.hasAttribute("readonly") && node.readOnly !== true);
                if (writers.length === 1 && writers[0] === el && ownsCaption && controls.every((node) => node === el || node.hasAttribute("readonly") || node.readOnly === true)) {
                    found.label = caption;
                    return found;
                }
                if ((el.getAttribute("type") || "").toLowerCase() !== "radio") {
                    if (controls.length === 1 && controls[0] === el) found.label = (ownsCaption ? caption : "") || beforeText();
                    else found.label = beforeText();
                }
                return found;
            };
            const visible = (el) => {
                const style = window.getComputedStyle(el);
                const box = el.getBoundingClientRect();
                return style.display !== "none" && style.visibility !== "hidden" && box.width > 8 && box.height > 8;
            };
            const bodyText = clean(document.body ? document.body.innerText : "").slice(0, 1800);
            const isCalendar = (el) => {
                const days = Array.from(el.querySelectorAll("button, [role=gridcell], td, span, div")).filter((item) => {
                    if (item.children && item.children.length) return false;
                    return /^(?:[1-9]|[12]\\d|3[01])$/.test(clean(item.textContent));
                });
                return days.length >= 28;
            };
            const marked = Array.from(document.querySelectorAll("[role=dialog], .ui-dialog, .modal, .popup")).filter((el) => visible(el) && !isCalendar(el));
            const titled = Array.from(document.querySelectorAll("body *")).filter((el) =>
                visible(el) && clean(el.innerText).toLowerCase().includes("contactless licence services")
            );
            const controlsIn = (node) => {
                if (!node) return [];
                const direct = isControl(node) ? [node] : [];
                if (node.querySelectorAll) direct.push(...Array.from(node.querySelectorAll("input, select, textarea")).filter(isControl));
                return direct;
            };
            const writerAfter = (labelNode) => {
                const found = [];
                let next = labelNode.nextElementSibling;
                while (next && !found.length) {
                    found.push(...controlsIn(next));
                    next = next.nextElementSibling;
                }
                const writers = found.filter((item) => item.tagName !== "SELECT" && !["radio", "checkbox"].includes((item.getAttribute("type") || "").toLowerCase()));
                if (writers.length === 1) return writers[0];
                return found.length === 1 ? found[0] : null;
            };
            const controls = [];
            for (const el of Array.from(document.querySelectorAll("a, button, input, select, textarea, [onclick], [role=button], [role=link]"))) {
                if (!visible(el)) continue;
                let type = (el.getAttribute("type") || "").toLowerCase();
                if (!type) type = el.tagName === "INPUT" ? "text" : el.tagName.toLowerCase();
                if (type === "hidden") continue;
                let around = "";
                const choice = type === "radio" || type === "checkbox";
                if (el.id) {
                    const lab = Array.from(document.querySelectorAll("label")).find((item) => item.htmlFor === el.id);
                    if (lab) around = lab.innerText || "";
                }
                if (!around && !el.getAttribute("aria-label") && el.closest("label")) around = el.closest("label").innerText || "";
                if (!around && !el.getAttribute("aria-label")) {
                    let node = el;
                    for (let depth = 0; depth < 4 && node && !around; depth += 1) {
                        const previous = node.previousElementSibling;
                        if (previous && previous.tagName === "LABEL" && writerAfter(previous) === el) around = previous.innerText || "";
                        node = node.parentElement;
                    }
                }
                // Radio/checkbox: keep visible caption; do not prefer machine value= over label text.
                if (choice) {
                    const tight = clean(around);
                    if (tight && tight.length <= 48) around = tight;
                    else if (tight) around = tight.slice(0, 48);
                    else around = "";
                }
                const caption = (type === "button" || type === "submit" || el.tagName === "BUTTON" || el.tagName === "A") ? (el.value || el.innerText || "") : "";
                const context = ["INPUT", "SELECT", "TEXTAREA"].includes(el.tagName) ? tableContext(el) : {label: "", question: "", section: ""};
                const own = clean(around || el.getAttribute("aria-label") || el.getAttribute("placeholder") || "");
                // Prefer table/sibling caption ("Technical") over value="technical".
                const label = clean(own || context.label || caption || (choice ? (el.value || "") : "")).slice(0, 100);
                if (!label) continue;
                const legendNode = el.closest("fieldset") ? el.closest("fieldset").querySelector("legend") : null;
                let legend = clean(legendNode ? legendNode.innerText : "") || context.question || (context.section && context.section.toLowerCase() !== label.toLowerCase() ? context.section : "");
                if (legend && (legend.length > 24 || /registration form|application form|student registration/i.test(legend))) {
                    legend = "";
                }
                // Named radio groups often have a short heading label beside the options, not a fieldset legend.
                // Do not scrape sibling option labels from neighboring choice DIVs.
                if (choice && el.getAttribute("name") && (!legend || legend.length > 24 || legend.toLowerCase() === label.toLowerCase())) {
                    let groupLabel = "";
                    let node = el.parentElement;
                    for (let depth = 0; depth < 5 && node && !groupLabel; depth += 1) {
                        const prev = node.previousElementSibling;
                        if (prev && prev.tagName === "LABEL" && !prev.htmlFor) {
                            const text = clean(prev.innerText || "");
                            if (text && text.length <= 40 && text.toLowerCase() !== label.toLowerCase()) groupLabel = text;
                        }
                        node = node.parentElement;
                    }
                    if (groupLabel) legend = groupLabel;
                }
                const item = {kind: el.tagName.toLowerCase(), type: type, label: label,
                    href: el.getAttribute("href") || "", name: el.getAttribute("name") || "",
                    id: el.id || "", placeholder: el.getAttribute("placeholder") || "",
                    aria_label: el.getAttribute("aria-label") || "", autocomplete: el.getAttribute("autocomplete") || "",
                    maxlength: el.getAttribute("maxlength") || "",
                    pattern: el.getAttribute("pattern") || "",
                    legend: clean(legend).slice(0, 80),
                    section: context.section || ""};
                if (el.tagName === "SELECT") {
                    const opt = el.options[el.selectedIndex];
                    item.value = opt ? clean(opt.text) : "";
                } else if (type === "radio" || type === "checkbox") {
                    item.checked = !!el.checked;
                    item.value = el.checked ? (el.value || label || "") : "";
                } else if (el.tagName === "INPUT" || el.tagName === "TEXTAREA") {
                    item.value = el.value || "";
                }
                const row = el.closest("tr");
                if (row) {
                    const cells = Array.from(row.children).filter((cell) => !cell.contains(el));
                    const caption = clean(cells.map((cell) => cell.innerText || "").join(" ")).slice(0, 80);
                    if (caption) item.row = caption;
                }
                if (el.tagName === "SELECT") {
                    const names = Array.from(el.options).map((opt) => clean(opt.text)).filter(Boolean);
                    const extra = names.filter((text) => (needles || []).some((needle) => {
                        const want = String(needle || "").trim().toLowerCase();
                        return want && text.toLowerCase().includes(want);
                    }));
                    const first = names.slice(0, 40);
                    item.options = first.concat(extra.filter((text) => !first.includes(text))).slice(0, 80);
                }
                controls.push(item);
                if (controls.length >= 200) break;
            }
            const otp = Array.from(document.querySelectorAll("input, textarea")).some((el) => {
                if (!visible(el)) return false;
                const type = (el.getAttribute("type") || "text").toLowerCase();
                if (["hidden", "password", "file", "submit", "button", "radio", "checkbox"].includes(type)) return false;
                const blob = [el.name, el.id, el.getAttribute("placeholder"), el.getAttribute("aria-label"), el.getAttribute("autocomplete")].join(" ").toLowerCase();
                return /captcha/.test(blob) || (/\\botp\\b|one[- ]?time|one-time-code/.test(blob) && !/captcha/.test(blob));
            });
            return {dialog: marked.length > 0 || titled.length > 0, otp: otp, text: bodyText, controls: controls};
        }"""
        brief = {"url": page.url or "", "dialog": False, "otp": False, "text": "", "controls": []}
        for frame in self._frames(page):
            try:
                part = frame.evaluate(script, wanted) or {}
            except Exception:
                continue
            brief["dialog"] = brief["dialog"] or bool(part.get("dialog"))
            brief["otp"] = brief["otp"] or bool(part.get("otp"))
            if part.get("text") and len(brief["text"]) < 1800:
                brief["text"] = (brief["text"] + "\n" + part.get("text")).strip()[:1800]
            for item in part.get("controls") or []:
                if len(brief["controls"]) >= 200:
                    break
                brief["controls"].append(item)
        if self._asks_for_otp_or_captcha(page):
            brief["otp"] = True
        self._mark_page_safety(page, brief)
        return brief

    def _read_screenshot(self, page, marker):
        """Capture the current view. No model is called."""
        try:
            image = page.screenshot(type="png")
        except Exception:
            image = b""
        return {
            "url": page.url or "",
            "marker": marker,
            "image": image if isinstance(image, (bytes, bytearray)) else b"",
            "readable": bool(image),
        }

    def _mark_page_safety(self, page, brief):
        """Use the full-page scan, not the short text sent to the planner."""
        from app.safety_controller import _page_is_clear

        if not isinstance(brief, dict):
            return
        if brief.get("otp"):
            brief["protected"] = True
            brief["protected_reason"] = "user_handoff_protected_page"
            return
        evidence = self._page_evidence(page)
        if evidence.get("read") is not True:
            try:
                page.wait_for_timeout(300)
            except Exception:
                pass
            evidence = self._page_evidence(page)
        clear, reason = _page_is_clear(evidence)
        brief["protected"] = not clear
        brief["protected_reason"] = "" if clear else reason

    def _remove_top_dialog(self, page):
        script = """() => {
            const roots = Array.from(document.querySelectorAll("[role=dialog], .ui-dialog, .modal, .popup"));
            let box = roots.find((el) => el !== document.body) || null;
            if (!box) {
                const titled = Array.from(document.querySelectorAll("body *")).filter((el) =>
                    (el.innerText || "").toLowerCase().includes("contactless licence services")
                );
                titled.sort((a, b) => (a.innerText || "").length - (b.innerText || "").length);
                box = titled[0] || null;
                let node = box;
                while (node && node.parentElement && node.parentElement !== document.body) {
                    const parent = node.parentElement;
                    if ((parent.innerText || "").length < 5000) box = parent;
                    node = parent;
                    if ((box.innerText || "").length > 400) break;
                }
            }
            if (!box || box === document.body) return false;
            const parent = box.parentElement;
            if (parent && parent !== document.body && parent.matches("[role=dialog], .ui-dialog, .modal, .popup")) {
                box = parent;
            }
            box.remove();
            document.querySelectorAll(".ui-widget-overlay, .modal-backdrop, .blockOverlay").forEach((el) => el.remove());
            return true;
        }"""
        removed = False
        for frame in self._frames(page):
            try:
                if frame.evaluate(script):
                    removed = True
            except Exception:
                continue
        return removed

    def _close_dialog(self, page):
        allowed, reason, _ = self._gateway_authorize(page, "close", "dialog", {"kind": "dialog"})
        if not allowed:
            self._show_handoff(page, reason)
            return False
        self._remove_top_dialog(page)
        return True

    def _type_labeled(self, page, label, value, authorized=False):
        if not authorized:
            allowed, _reason, info = self._authorize(page, "type", label)
            if not allowed or not info:
                return False
        script = """([label, value]) => {
            const clean = (text) => String(text || "").replace(/\\s+/g, " ").trim().toLowerCase();
            const wanted = clean(label);
            if (!wanted) return false;
            const qualifying = ["applicant", "father", "mother", "representative", "guardian", "spouse", "office", "residence", "residential"];
            const writeControl = (el, next) => {
                const owner = el.tagName === "TEXTAREA" ? window.HTMLTextAreaElement : window.HTMLInputElement;
                const descriptor = Object.getOwnPropertyDescriptor(owner.prototype, "value");
                if (descriptor && descriptor.set) descriptor.set.call(el, String(next));
                else el.value = String(next);
                el.dispatchEvent(new Event("input", {bubbles: true}));
                el.dispatchEvent(new Event("change", {bubbles: true}));
            };
            const isData = (node) => node && node.nodeType === 1 && ["INPUT", "SELECT", "TEXTAREA"].includes(node.tagName)
                && !["hidden", "submit", "button", "reset", "image"].includes((node.getAttribute("type") || "").toLowerCase());
            const controlsIn = (node) => {
                if (!node) return [];
                const nested = isData(node) ? [node] : [];
                if (node.querySelectorAll) nested.push(...Array.from(node.querySelectorAll("input, select, textarea")).filter(isData));
                return nested;
            };
            const writerAfter = (labelNode) => {
                const found = [];
                let next = labelNode.nextElementSibling;
                while (next && !found.length) {
                    found.push(...controlsIn(next));
                    next = next.nextElementSibling;
                }
                const writers = found.filter((item) => item.tagName !== "SELECT" && !["radio", "checkbox"].includes((item.getAttribute("type") || "").toLowerCase()));
                if (writers.length === 1) return writers[0];
                return found.length === 1 ? found[0] : null;
            };
            const nodes = Array.from(document.querySelectorAll("input, textarea"));
            const described = nodes.map((el) => {
                const type = (el.getAttribute("type") || "text").toLowerCase();
                if (["hidden", "password", "file", "submit", "button", "radio", "checkbox"].includes(type)) return null;
                let caption = el.getAttribute("aria-label") || "";
                if (!caption && el.id) {
                    const found = Array.from(document.querySelectorAll("label")).find((item) => item.htmlFor === el.id);
                    if (found) caption = found.innerText || "";
                }
                if (!caption) {
                    let node = el;
                    for (let depth = 0; depth < 4 && node && !caption; depth += 1) {
                        const previous = node.previousElementSibling;
                        if (previous && previous.tagName === "LABEL" && writerAfter(previous) === el) caption = previous.innerText || "";
                        node = node.parentElement;
                    }
                }
                if (!caption) {
                    const cell = el.closest("td, th");
                    const row = el.closest("tr");
                    const cells = row ? Array.from(row.children).filter((node) => node.tagName === "TD" || node.tagName === "TH") : [];
                    const dataControls = (node) => Array.from(node.querySelectorAll("input,select,textarea")).filter((item) => !["hidden", "submit", "button", "reset", "image"].includes((item.getAttribute("type") || "").toLowerCase()));
                    if (cell && cells.includes(cell)) {
                        const index = cells.indexOf(cell);
                        const inCell = dataControls(cell);
                        const writers = inCell.filter((node) => (node.getAttribute("type") || "").toLowerCase() !== "radio" && !node.hasAttribute("readonly") && node.readOnly !== true);
                        if (index > 0 && dataControls(cells[index - 1]).length === 0 && ((inCell.length === 1 && inCell[0] === el) || (writers.length === 1 && writers[0] === el))) {
                            caption = cells[index - 1].innerText || "";
                        }
                    }
                }
                const blob = [el.name, el.id, el.getAttribute("placeholder"), el.getAttribute("aria-label"), caption].join(" ").toLowerCase();
                if (blob.includes("otp") || blob.includes("captcha") || blob.includes("password")) return null;
                const legendNode = el.closest("fieldset") ? el.closest("fieldset").querySelector("legend") : null;
                let section = clean(legendNode ? legendNode.innerText : "");
                if (!section) {
                    const headings = Array.from(document.querySelectorAll("h1,h2,h3,h4,h5,h6"));
                    for (let index = headings.length - 1; index >= 0; index -= 1) {
                        if (headings[index].compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) {
                            section = clean(headings[index].innerText);
                            break;
                        }
                    }
                }
                const name = clean(caption);
                const sectionTokens = section.split(/[^a-z0-9]+/).filter(Boolean);
                const qualified = section && sectionTokens.some((token) => qualifying.includes(token)) && name.indexOf(section) === -1;
                const full = clean(qualified ? (section + " " + name) : name);
                return {el, type, max: el.getAttribute("maxlength") || "", full, text: blob + " " + full};
            }).filter(Boolean);
            const groups = [];
            let current = null;
            described.forEach((item, index) => {
                const cell = item.max === "1" && item.full;
                if (cell && current && current.full === item.full && current.last === index - 1) {
                    current.items.push(item);
                    current.last = index;
                    return;
                }
                if (current) groups.push(current);
                current = cell ? {full: item.full, items: [item], last: index} : null;
            });
            if (current) groups.push(current);
            const cells = groups.filter((group) => group.items && group.items.length >= 2 && group.full === wanted);
            if (cells.length === 1) {
                const chars = String(value || "").replace(/\\s+/g, "").split("");
                if (!chars.length || chars.length > cells[0].items.length) return false;
                cells[0].items.forEach((item, index) => {
                    item.el.focus();
                    writeControl(item.el, chars[index] || "");
                });
                return cells[0].items[0].el.value === chars[0];
            }
            if (cells.length > 1) return false;
            const node = described.find((item) => item.max !== "1" && item.text.includes(wanted));
            if (!node) {
                const saved = clean(value);
                const choiceCaption = (el) => {
                    let caption = el.getAttribute("aria-label") || "";
                    if (!caption && el.id) {
                        const found = Array.from(document.querySelectorAll("label")).find((item) => item.htmlFor === el.id);
                        if (found) caption = found.innerText || "";
                    }
                    if (!caption && el.closest("label")) caption = el.closest("label").innerText || "";
                    if (!caption && el.previousElementSibling && el.previousElementSibling.tagName === "LABEL") {
                        const sibling = el.previousElementSibling;
                        let next = sibling.nextElementSibling;
                        let nextControl = null;
                        while (next && !nextControl) {
                            const nextType = (next.getAttribute("type") || "").toLowerCase();
                            if (["INPUT", "SELECT", "TEXTAREA"].includes(next.tagName) && !["hidden", "submit", "button", "reset", "image"].includes(nextType)) nextControl = next;
                            else if (next.querySelector) {
                                const nested = next.querySelector("input,select,textarea");
                                if (nested) {
                                    const nestedType = (nested.getAttribute("type") || "").toLowerCase();
                                    if (!["hidden", "submit", "button", "reset", "image"].includes(nestedType)) nextControl = nested;
                                }
                            }
                            if (!nextControl) next = next.nextElementSibling;
                        }
                        if (nextControl === el) caption = sibling.innerText || "";
                    }
                    return caption;
                };
                const radios = Array.from(document.querySelectorAll("input[type=radio]")).filter((el) => {
                    const blob = [el.name, el.id, el.getAttribute("aria-label")].join(" ").toLowerCase();
                    if (blob.includes("otp") || blob.includes("captcha") || blob.includes("password")) return false;
                    const caption = choiceCaption(el);
                    const legendNode = el.closest("fieldset") ? el.closest("fieldset").querySelector("legend") : null;
                    const legend = clean(legendNode ? legendNode.innerText : "");
                    return (
                        (legend === wanted && clean(caption) === saved)
                        || (clean(caption) === wanted && (clean(caption) === saved || clean(el.value) === saved))
                        || (clean(el.name) === wanted && clean(el.value) === saved)
                    );
                });
                if (radios.length === 1) {
                    radios[0].checked = true;
                    radios[0].dispatchEvent(new Event("input", {bubbles: true}));
                    radios[0].dispatchEvent(new Event("change", {bubbles: true}));
                    return radios[0].checked === true;
                }
                const boxes = Array.from(document.querySelectorAll("input[type=checkbox]")).filter((el) => {
                    const blob = [el.name, el.id, el.getAttribute("aria-label")].join(" ").toLowerCase();
                    if (blob.includes("otp") || blob.includes("captcha") || blob.includes("password")) return false;
                    const caption = choiceCaption(el);
                    const legendNode = el.closest("fieldset") ? el.closest("fieldset").querySelector("legend") : null;
                    const legend = clean(legendNode ? legendNode.innerText : "");
                    const marks = clean(caption) === wanted || legend === wanted || clean(el.name) === wanted;
                    const valueMatch = !el.value || clean(el.value) === saved || saved.includes(clean(el.value));
                    return marks && valueMatch;
                });
                if (boxes.length !== 1) return false;
                boxes[0].checked = true;
                boxes[0].dispatchEvent(new Event("input", {bubbles: true}));
                boxes[0].dispatchEvent(new Event("change", {bubbles: true}));
                return boxes[0].checked === true;
            }
            const combo = (node.el.getAttribute("role") || "").toLowerCase() === "combobox"
                || ["list", "both"].includes((node.el.getAttribute("aria-autocomplete") || "").toLowerCase());
            if (combo) {
                const fold = (text) => String(text || "").replace(/\\s+/g, " ").trim().toLowerCase();
                const want = fold(value);
                node.el.focus();
                writeControl(node.el, value);
                const options = Array.from(document.querySelectorAll("[role=listbox] [role=option]"));
                const exact = options.filter((option) => fold(option.textContent) === want && !fold(option.textContent).startsWith("select ") && !fold(option.textContent).startsWith("choose "));
                if (exact.length !== 1) {
                    writeControl(node.el, "");
                    node.el.blur();
                    return false;
                }
                exact[0].click();
                return fold(node.el.value) === want;
            }
            node.el.focus();
            writeControl(node.el, value);
            node.el.blur();
            return node.el.value === String(value);
        }"""
        for frame in self._frames(page):
            try:
                if frame.evaluate(script, [label, value]):
                    return True
            except Exception:
                continue
        return False

    def _perform_action(self, page, action, profile):
        if self._actor != "ai" or self._handoff_required:
            return False
        if self._planned_url and (page.url or "") != self._planned_url:
            self._needs_replan = True
            return False
        if self._planned_marker:
            if self._brief_marker(self._page_brief(page)) != self._planned_marker:
                # Dependent dropdowns change the form after a field write.
                # Re-read the page instead of stopping for review.
                self._needs_replan = True
                return False
        name = str(action.get("action") or "")
        if name == "click":
            self._close_field_xhr()
        if name == "close":
            return self._close_dialog(page)
        if name == "click":
            target = str(action.get("target") or "")
            # _authorize/_deny already records a labeled handoff when denied.
            allowed, _reason, info = self._authorize(page, "click", target)
            if not allowed:
                return False
            before = page.url or ""
            clicked = False
            try:
                with page.expect_navigation(wait_until="domcontentloaded", timeout=12000):
                    clicked = self._click_exact_link(page, target) or self._click_named(page, target)
            except Exception:
                # SPA or slow portals: click may have worked without a full navigation event.
                clicked = clicked or self._click_exact_link(page, target) or self._click_named(page, target)
            if not clicked:
                # Universal fallback: DOM click by label/href (Playwright actionability is brittle).
                try:
                    clicked = bool(
                        page.evaluate(
                            """([label, href]) => {
                              const clean = (t) => String(t || "").replace(/\\s+/g, " ").trim().toLowerCase();
                              const want = clean(label);
                              let el = null;
                              if (href) {
                                el = Array.from(document.querySelectorAll("a[href]")).find(
                                  (a) => (a.getAttribute("href") || "") === href
                                );
                              }
                              if (!el && want) {
                                el = Array.from(document.querySelectorAll(
                                  "a[href],button,input[type=button],input[type=submit],[role=button]"
                                )).find((node) => clean(node.innerText || node.value || "") === want);
                              }
                              if (!el) return false;
                              el.dispatchEvent(new MouseEvent("click", {
                                bubbles: true, cancelable: true, view: window
                              }));
                              return true;
                            }""",
                            [target, str((info or {}).get("href") or "")],
                        )
                    )
                except Exception:
                    clicked = False
            if clicked:
                try:
                    page.wait_for_function(
                        "(before) => location.href !== before",
                        arg=before,
                        timeout=8000,
                    )
                except Exception:
                    self._wait_page(page)
            return clicked
        if name == "select":
            value = str(action.get("value") or "")
            allowed, _reason, _info = self._authorize(page, "select", str(action.get("target") or ""))
            if not allowed:
                return False
            result = self._commit_select(page, [value], navigate=False)
            if result == "already":
                self._mark_satisfied(action.get("target"))
            return result in {"set", "already"}
        if name == "check":
            target = str(action.get("target") or "")
            value = str(action.get("value") or "")
            allowed, _reason, info = self._authorize(page, "check", target)
            if not allowed:
                return False
            return self._check_choice(page, target, value, info)
        if name == "type" and action.get("source") == "registration":
            return self._type_registration(page, action)
        if name == "type":
            from app.profile_parts import written_value

            key = str(action.get("profile_key") or "")
            saved = profile if isinstance(profile, dict) else {}
            target = str(action.get("target") or "")
            allowed, _reason, _info = self._authorize(page, "type", target)
            if not allowed:
                return False
            if action.get("source") == "session":
                value = str(action.get("value") or "")
            else:
                field = target
                if isinstance(_info, dict):
                    field = {
                        "label": _info.get("label") or target,
                        "placeholder": _info.get("placeholder") or "",
                        "id": _info.get("id") or "",
                        "name": _info.get("name") or "",
                        "type": _info.get("type") or "",
                    }
                value = written_value(key, saved.get(key), field)
            if not value:
                return False
            return self._type_labeled(page, target, value)
        return False

    def _type_registration(self, page, action):
        """Type one resolved number, then drop it. The plan never stores it."""
        from app.safety_controller import classify_action
        from app.registration_resolver import resolve_registration

        target = str(action.get("target") or "")
        done_key = (str(page.url or ""), target)
        if done_key in self._registration_done:
            self._mark_satisfied(target)
            return True
        if self._planned_url and (page.url or "") != self._planned_url:
            self._show_handoff(page, "stale_page_action")
            return False
        info = self._control_info(page, target, "input")
        allowed, reason = classify_action({
            "action": "type",
            "target": target,
            "source": "registration",
            "record_id": action.get("record_id"),
            "value": "",
        }, info)
        if not allowed:
            self._skip(target, reason)
            return False
        decision = None
        for proposal in (self._workflow_plan or {}).get("proposals") or []:
            if str(proposal.get("field_label") or "") == target and isinstance(proposal.get("decision"), dict):
                decision = proposal.get("decision")
                break
        found = resolve_registration({
            "board_context": getattr(self, "_registration_context", None),
            "decision": decision,
            "profile_id": (getattr(self, "_registration_identity", None) or {}).get("profile_id"),
            "owner_user_id": (getattr(self, "_registration_identity", None) or {}).get("owner_user_id"),
            "field_label": target,
            "page_text": target,
        })
        value = found.get("registration_value") if found.get("status") == "resolved" else ""
        found["registration_value"] = ""
        if not value:
            self._skip(target, found.get("reason") or "not_resolved")
            return False
        try:
            typed = self._type_labeled(page, target, value, authorized=True)
        finally:
            value = ""
        if typed:
            self._registration_done.add(done_key)
            self._mark_satisfied(target)
            self.registration_note = "typed_locally"
        return bool(typed)

    def _ensure_formbharat_agent(self):
        """Attach FormBharatAgent with default_provider for normal App Flow.

        When a Gemini key exists, understand/plan run by default. Without a
        key, NullModelProvider keeps rules-only fill — never invents values.
        """
        from app.form_workflow import WorkflowSession
        from app.formbharat_agent import FormBharatAgent

        if not isinstance(getattr(self, "workflow_session", None), WorkflowSession):
            self.workflow_session = WorkflowSession()
        agent = getattr(self, "formbharat_agent", None)
        if not isinstance(agent, FormBharatAgent):
            self.formbharat_agent = FormBharatAgent(workflow=self.workflow_session)
        elif getattr(agent, "workflow", None) is not self.workflow_session:
            try:
                agent.workflow = self.workflow_session
            except Exception:
                pass
        return self.formbharat_agent

    def apply_ai_guide(self, profile=None, learner_choice=None, decide=None, profile_id=None, board_context=None, registration_identity=None, proposer=None):
        """Let the model guide any open form; Python applies answers and safe Next.

        Popups are closed. OTP, CAPTCHA, and payment are not touched.
        learner_choice only drives portal navigation; fill always uses the
        Universal Engine (_apply_universal_workflow) unless an explicit decide
        callback is provided for tests/legacy callers.
        """
        from app.gemini_operator import next_action

        if isinstance(profile, dict):
            self._resume_profile = profile
        self._resume_learner_choice = learner_choice
        self._resume_profile_id = profile_id
        self._resume_board_context = board_context
        self._resume_registration_identity = registration_identity
        page = self._live_page()
        if page is None:
            raise RuntimeError("no local page is open")
        # After the person finishes OTP/CAPTCHA/eKYC, clear yellow-bar handoff
        # when the page is safe again so name/address fill can continue once.
        if self._handoff_required and not self.resume_when_clear():
            self._set_navigation_idle(True)
            return page.content()
        if self._actor != "ai":
            self._set_navigation_idle(True)
            return page.content()
        from app.profile_document_verification import filling_gate

        blocked = filling_gate(profile_id)
        if blocked:
            self._verification_block = blocked
            self._show_handoff(page, "profile_document_mismatch")
            return page.content()
        choice = learner_choice if isinstance(learner_choice, dict) else {}
        from app.generic_filler import public_task

        self._navigation_task = public_task(
            "",
            choice,
            profile if isinstance(profile, dict) else {},
        )
        if choice:
            self._learner_choice = choice
        self._set_navigation_idle(False)
        # Default AI-first: ensure agent+provider for every App Flow call.
        agent = self._ensure_formbharat_agent()
        guide_proposer = proposer
        if guide_proposer is None:
            provider = getattr(agent, "provider", None)
            if provider is not None and getattr(provider, "available", lambda: False)():
                try:
                    from app.agent_brain import field_proposer

                    guide_proposer = field_proposer(
                        provider, usage=getattr(agent, "usage", None),
                    )
                except Exception:
                    guide_proposer = getattr(agent, "_semantic_ask", None)

        def _run_universal():
            self._learner_focus = False
            return self._apply_universal_workflow(
                profile,
                profile_id=profile_id,
                board_context=board_context,
                registration_identity=registration_identity,
                proposer=guide_proposer,
            )

        # No learner choice → Universal Engine only.
        if decide is None and not choice:
            return _run_universal()

        # Learner choice + default decide: navigate portal, then Universal fill.
        # This closes the App Flow defect where learner_choice permanently
        # bypassed _apply_universal_workflow.
        if choice and decide is None:
            from app.legacy_portal import legacy_portal_enabled

            if not legacy_portal_enabled():
                return _run_universal()
            self._learner_focus = True
            self._learner_choice = choice
            needles = []
            if choice.get("state"):
                needles.append(str(choice.get("state")))
            needles.extend(_district_needles(choice.get("district")))
            seen = {}
            self._reset_report()
            self._planned_url = None
            self._planned_marker = None
            for _ in range(10):
                page = self._live_page()
                if page is None or self._actor != "ai":
                    break
                if self._handoff_required:
                    if not self.resume_when_clear():
                        break
                    page = self._live_page()
                if self._learner_application_ready(page):
                    # Seed safe entry defaults; CAPTCHA stays for Universal handoff.
                    self._advance_learner_licence_portal(page)
                    break
                self._apply_saved_answers(page, choice, profile)
                if self._advance_learner_licence_portal(page):
                    continue
                brief = self._page_brief(page, needles)
                if brief.get("dialog"):
                    if self._advance_learner_licence_portal(page):
                        continue
                    self._dismiss_contactless(page)
                    continue
                page = self._live_page()
                if self._learner_application_ready(page):
                    self._advance_learner_licence_portal(page)
                    break
                brief = self._page_brief(page, needles)
                # Auth / licence choice Submit first — do not hand off as OTP
                # while the only step left is intermediate Submit.
                if not self._learner_application_ready(page):
                    if self._click_sarathi_choice_step_submit(page):
                        continue
                    if self._try_safe_progression(page):
                        continue
                # CAPTCHA/OTP on a non-ready portal page → hand off; on ready page
                # Universal Engine owns fill + CAPTCHA handoff.
                if (
                    not self._learner_application_ready(page)
                    and (
                        brief.get("protected")
                        or brief.get("otp")
                        or self._asks_for_otp_or_captcha(page)
                    )
                ):
                    self._apply_saved_answers(page, choice, profile)
                    # One more choice-submit attempt after seeding answers.
                    if self._click_sarathi_choice_step_submit(page):
                        continue
                    self._show_handoff(
                        page,
                        brief.get("protected_reason") or "user_handoff_protected_page",
                    )
                    break
                marker = (
                    (brief.get("url") or "")
                    + "\n"
                    + ("1" if brief.get("dialog") else "0")
                    + "\n"
                    + (brief.get("text") or "")[:300]
                )
                seen[marker] = seen.get(marker, 0) + 1
                if seen[marker] >= 3:
                    break
                if self._try_safe_progression(page):
                    continue
                break
            page = self._live_page()
            try:
                if page is not None:
                    page.wait_for_load_state("domcontentloaded", timeout=8000)
            except Exception:
                pass
            if self._handoff_required and not self.resume_when_clear():
                page = self._live_page()
                self.url = page.url if page is not None else self.url
                self._set_navigation_idle(True)
                return self._content(page) if page is not None else ""
            # Always finish with Universal Engine for observe/plan/fill/readback.
            return _run_universal()

        # Explicit decide callback (tests/legacy): keep guided walk.
        chooser = decide or next_action
        self._learner_focus = bool(choice)
        self._learner_choice = choice
        needles = []
        if choice.get("state"):
            needles.append(str(choice.get("state")))
        needles.extend(_district_needles(choice.get("district")))
        seen = {}
        acted = False
        self._reset_report()
        self._planned_url = None
        self._planned_marker = None
        # AI decides; Python only applies saved answers and safe progression.
        for _ in range(10):
            page = self._live_page()
            if self._handoff_required:
                if not self.resume_when_clear():
                    break
                page = self._live_page()
            # Deterministic fill first — model is optional for known profile fields.
            self._apply_saved_answers(page, choice, profile)
            from app.legacy_portal import legacy_portal_enabled

            if legacy_portal_enabled() and self._learner_focus and self._advance_learner_licence_portal(page):
                acted = True
                continue
            brief = self._page_brief(page, needles)
            if brief.get("dialog"):
                # Learner: use contactless entry link; do not only strip the popup.
                if legacy_portal_enabled() and self._learner_focus and self._advance_learner_licence_portal(page):
                    acted = True
                    continue
                if self._learner_focus:
                    self._dismiss_contactless(page)
                else:
                    self._remove_top_dialog(page)
                acted = True
                continue
            self._apply_saved_answers(page, choice, profile)
            if legacy_portal_enabled() and self._learner_focus and self._advance_learner_licence_portal(page):
                acted = True
                continue
            page = self._live_page()
            brief = self._page_brief(page, needles)
            if brief.get("protected") or brief.get("otp") or self._asks_for_otp_or_captcha(page):
                # Choice-step Submit (auth / licence) before OTP handoff.
                if legacy_portal_enabled() and self._click_sarathi_choice_step_submit(page):
                    acted = True
                    continue
                # Mobile and other safe profile fields still fill; CAPTCHA/OTP stay user-owned.
                self._apply_saved_answers(page, choice, profile)
                for _ in range(3):
                    self._fill_safe_profile_fields(page, profile)
                    page = self._live_page()
                if legacy_portal_enabled() and self._click_sarathi_choice_step_submit(page):
                    acted = True
                    continue
                self._show_handoff(
                    page,
                    brief.get("protected_reason") or "user_handoff_protected_page",
                )
                break
            marker = (brief.get("url") or "") + "\n" + ("1" if brief.get("dialog") else "0") + "\n" + (brief.get("text") or "")[:300]
            seen[marker] = seen.get(marker, 0) + 1
            if seen[marker] >= 3:
                break
            action = chooser(brief, profile, learner_choice)
            if not isinstance(action, dict) or action.get("action") in (None, "", "stop"):
                reason = ""
                if isinstance(action, dict):
                    reason = str(action.get("reason") or "").strip()
                # Explicit handoff reasons must pause immediately — do not try Next/Submit first.
                if reason.startswith("user_handoff") or reason in {
                    "otp_or_captcha", "user_only", "wrong_service", "bad_page",
                }:
                    self._show_handoff(page, reason)
                    break
                page = self._live_page()
                if self._try_safe_progression(page):
                    acted = True
                    continue
                # Otherwise stop quietly: saved answers and progression are done.
                break
            self._planned_url = brief.get("url")
            self._planned_marker = self._brief_marker(brief)
            done = self._perform_action(page, action, profile)
            self._planned_url = None
            self._planned_marker = None
            if not done:
                if self._handoff_required:
                    break
                if action.get("action") in _FIELD_ACTIONS:
                    if not any(item["field"] == str(action.get("target") or "")[:80] for item in self._skipped):
                        self._skip(action.get("target"), "user_handoff_action_failed")
                    continue
                page = self._live_page()
                if self._try_safe_progression(page):
                    acted = True
                    continue
                break
            acted = True
            self._wait_page(page)
            page = self._live_page()
            if self._submission_blocked:
                self._show_handoff(page, "network_action_blocked")
                break
            if page.evaluate("window.__fbSafetyStop || ''"):
                self._show_handoff(page, "form_submit_blocked")
                break
        page = self._live_page()
        try:
            page.wait_for_load_state("domcontentloaded", timeout=8000)
        except Exception:
            pass
        self._apply_saved_answers(page, choice, profile)
        self.url = page.url
        self._set_navigation_idle(True)
        return self._content(page)

    def _actions_for_plan(self, planned):
        """Safe fills still run when a question is waiting. Next does not."""
        actions = list((planned or {}).get("actions") or [])
        plan = (planned or {}).get("plan") or {}
        if plan.get("stop") == "need_answer":
            return [item for item in actions if item.get("action") in {"type", "select", "check"}]
        if plan.get("stop"):
            return []
        return actions

    def _merge_ai_plan_into_step(self, planned, session, evidence):
        """Blend validated Gemini next_actions when Python has no safe advance.

        Python remains authoritative: AI clicks still pass ActionGateway;
        OTP/payment/final never auto-run. Soft AI failure leaves planned unchanged.
        """
        from app.safety_controller import ActionGateway, assess_safe_link_navigation

        if not isinstance(planned, dict):
            return {"plan": {}, "actions": []}
        plan = dict(planned.get("plan") or {})
        actions = list(planned.get("actions") or [])
        packed = getattr(session, "last_ai_plan", None) if session is not None else None
        if not isinstance(packed, dict) or not packed.get("ok"):
            return {"plan": plan, "actions": actions}
        ai_plan = packed.get("plan") or {}
        if not isinstance(ai_plan, dict):
            return {"plan": plan, "actions": actions}
        has_click = any(item.get("action") == "click" for item in actions) or bool(plan.get("advance"))
        if has_click:
            return {"plan": plan, "actions": actions}
        stop = str(plan.get("stop") or "")
        if stop and stop not in {"", "no_safe_progress", "need_answer"}:
            return {"plan": plan, "actions": actions}
        for item in ai_plan.get("next_actions") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("action") or "").casefold()
            target = str(item.get("target") or "").strip()
            if name == "reobserve":
                if not any(a.get("action") == "reobserve" for a in actions):
                    actions.append({"action": "reobserve", "source": "ai_plan"})
                return {"plan": plan, "actions": actions}
            if name != "click" or not target:
                continue
            # Prefer live control metadata when the label is on the page brief.
            control = {"kind": "button", "type": "button", "label": target}
            page = self._live_page()
            if page is not None:
                info = self._control_info(page, target)
                if isinstance(info, dict) and info:
                    control = info
            allowed, reason = ActionGateway.authorize(
                {"action": "click", "target": target},
                control,
                "",
                evidence if isinstance(evidence, dict) else {"read": True},
            )
            if not allowed and str(control.get("kind") or "").lower() in {"a", "link"}:
                allowed, reason = assess_safe_link_navigation(control, evidence)
            if not allowed:
                continue
            advance = {"action": "click", "target": target, "source": "ai_plan"}
            plan["advance"] = advance
            if stop == "no_safe_progress":
                plan["stop"] = ""
                plan["reason"] = ""
            if not any(
                a.get("action") == "click" and str(a.get("target") or "") == target
                for a in actions
            ):
                actions.append(dict(advance))
            break
        return {"plan": plan, "actions": actions}

    def _seed_profile_state_selection(self, page, profile):
        """On portal state pickers, select profile.state via select — never invent RTO/vehicle.

        Universal App Fill must not click state names (click allowlist blocks that).
        Profile-backed <select> is the safe path used by learner_choice state seeding.
        """
        if page is None or self._actor != "ai" or self._handoff_required:
            return False
        if not isinstance(profile, dict):
            return False
        state = str(profile.get("state") or "").strip()
        if not state:
            return False
        url = ""
        try:
            url = str(page.url or "")
        except Exception:
            url = ""
        url_l = url.casefold()
        on_state_page = "stateselection" in url_l or "stateselect" in url_l
        has_option = False
        try:
            has_option = bool(self._has_select_option(page, state))
        except Exception:
            has_option = False
        if not on_state_page and not has_option:
            return False
        if not has_option:
            return False
        before = url
        result = self._commit_select(page, [state], navigate=True)
        if result not in {"set", "already"}:
            return False
        self._mark_satisfied(state)
        page = self._live_page()
        after = ""
        try:
            after = str((page.url if page is not None else "") or "")
        except Exception:
            after = ""
        if after and after != before:
            self._wait_page(page)
            return True
        # onchange may have navigated slowly or already been selected
        self._wait_page(page)
        return True

    def _form_is_fillable(self, page):
        """True when safe profile fields are on screen and no empty OTP/CAPTCHA box."""
        if page is None:
            return False
        try:
            evidence = self._page_evidence(page)
        except Exception:
            return False
        if evidence.get("read") is not True:
            return False
        if evidence.get("has_unfilled_otp"):
            return False
        if evidence.get("has_unfilled_captcha") and not evidence.get("ll_final_captcha_only"):
            return False
        if self._page_has_portal_profile_ids(page):
            return True
        if self._page_looks_like_otp_challenge(page):
            return False
        return bool(evidence.get("has_text_entry"))

    def _select_unique_option_containing(self, page, element_id, needle):
        """Select a dropdown only when one option clearly names the saved value."""
        if page is None or not element_id or not needle or len(str(needle).strip()) < 3:
            return False
        try:
            return bool(
                page.evaluate(
                    """([id, needle]) => {
                      const el = document.getElementById(id);
                      if (!el || el.tagName !== "SELECT") return false;
                      const fold = (v) => String(v || "").replace(/\\s+/g, " ").trim().toLowerCase();
                      const want = fold(needle);
                      if (!want) return false;
                      let pattern;
                      try {
                        pattern = new RegExp(
                          "(^|[^a-z0-9])" + want.replace(/[.*+?^${}()|[\\]\\\\]/g, "\\\\$&") + "(?=[^a-z0-9]|$)",
                          "i"
                        );
                      } catch (error) { return false; }
                      const options = Array.from(el.options).filter((opt) => {
                        const text = fold(opt.text);
                        if (!text || text === "select" || text.startsWith("select ")) return false;
                        return pattern.test(text);
                      });
                      if (options.length !== 1) return false;
                      el.value = options[0].value;
                      el.dispatchEvent(new Event("input", { bubbles: true }));
                      el.dispatchEvent(new Event("change", { bubbles: true }));
                      return fold(el.options[el.selectedIndex] && el.options[el.selectedIndex].text).includes(want);
                    }""",
                    [str(element_id), str(needle)],
                )
            )
        except Exception:
            return False

    def _recover_fillable_page(self, page, profile):
        """Keep filling a form that is already open. Do not stop for a stale OTP flag."""
        page = self._live_page() or page
        if not self._form_is_fillable(page):
            return False
        if self._handoff_required:
            if not self._finish_clear_resume(page):
                self._handoff_required = False
                self._actor = "ai"
        page = self._live_page() or page
        if page is None or self._actor != "ai":
            return False
        choice = getattr(self, "_learner_choice", None) or {}
        if isinstance(choice, dict) and str(choice.get("vehicle") or "").strip():
            try:
                self._choose_vehicle(page, str(choice.get("vehicle")))
            except Exception:
                pass
        before_sig = ""
        before_url = ""
        try:
            before_sig = self._control_signature(page)
            before_url = str(page.url or "")
        except Exception:
            before_sig = ""
        self._fill_safe_profile_fields(page, profile if isinstance(profile, dict) else {})
        page = self._live_page() or page
        progressed = False
        try:
            if self._try_safe_progression(page):
                page = self._live_page() or page
                after_url = str((page.url if page is not None else "") or "")
                after_sig = self._control_signature(page) if page is not None else ""
                progressed = bool(after_url and after_url != before_url) or bool(
                    after_sig and after_sig != before_sig
                )
        except Exception:
            progressed = False
        if progressed:
            self._recover_sig = ""
            return True
        previous = getattr(self, "_recover_sig", None)
        if previous != before_sig:
            self._recover_sig = before_sig
            return True
        return False

    def _wait_for_release(self, page, seconds=150):
        """Stay on this thread until the form is fillable or Edge Resume is pressed.

        One wait per fill. OTP, CAPTCHA, payment, and final Submit stay with the person.
        """
        if getattr(self, "_human_wait_used", False):
            return False
        self._human_wait_used = True
        import time

        deadline = time.monotonic() + max(1, int(seconds))
        while True:
            page = self._live_page() or page
            if page is None:
                return False
            otp = False
            try:
                otp = self._page_looks_like_otp_challenge(page)
            except Exception:
                otp = False
            pending = False
            try:
                pending = bool(page.evaluate("() => !!window.__fbResumePending"))
            except Exception:
                pending = False
            if self._form_is_fillable(page) and not otp:
                try:
                    page.evaluate("() => { window.__fbResumePending = false }")
                except Exception:
                    pass
                if self._handoff_required:
                    self._finish_clear_resume(page)
                else:
                    self._actor = "ai"
                return self._actor == "ai"
            if pending and not otp:
                try:
                    page.evaluate("() => { window.__fbResumePending = false }")
                except Exception:
                    pass
                if self._handoff_required:
                    self._finish_clear_resume(page)
                return self._actor == "ai"
            if time.monotonic() >= deadline:
                return False
            try:
                page.wait_for_timeout(1200)
            except Exception:
                time.sleep(1.2)

    def _apply_universal_workflow(self, profile, profile_id=None, board_context=None, registration_identity=None, proposer=None):
        """Thin App Fill orchestrator: observe → agent_loop.run_cycle(browser=self) → handoff.

        Planning, validation, ACT, and DOM readback are owned by FormBharatAgent
        agent_cycle → agent_loop.run_cycle on this same BrowserSession.
        A saved learner-licence walk is not used. Session answers are not copied
        into the permanent profile.
        """
        from app.form_workflow import MAX_OBSERVATIONS, WorkflowSession
        from app.agent_loop import EXECUTION_PATH

        # proposer retained for API compatibility; field proposer comes from agent.
        _ = proposer

        agent = self._ensure_formbharat_agent()
        session = self.workflow_session
        if not isinstance(session, WorkflowSession):
            self.workflow_session = WorkflowSession()
            session = self.workflow_session
            try:
                agent.workflow = session
            except Exception:
                pass
        self._workflow_plan = None
        self._learner_focus = False
        self._registration_context = board_context
        self._registration_identity = registration_identity
        from app.generic_filler import public_task

        nav_task = public_task(
            getattr(self, "_navigation_task", ""),
            getattr(self, "_learner_choice", None),
            profile if isinstance(profile, dict) else {},
        ) or "app_fill"
        self._set_navigation_idle(False)
        if self._handoff_required and not self.resume_when_clear():
            page = self._live_page()
            if not self._recover_fillable_page(page, profile) and not self._wait_for_release(page):
                self._set_navigation_idle(True)
                return self._content(page) if page is not None else ""
        for _ in range(10):
            page = self._live_page()
            if page is None or self._actor != "ai":
                break
            if (
                page is not None
                and self._visible_generate_otp(page)
                and not self._page_has_portal_profile_ids(page)
            ):
                self._show_handoff(page, "user_handoff_otp_or_captcha")
                if self._wait_for_release(page):
                    continue
                break
            if self._handoff_required:
                if self._recover_fillable_page(page, profile):
                    continue
                break
            # Profile-proven state only — no RTO / vehicle invention.
            if self._seed_profile_state_selection(page, profile):
                page = self._live_page()
                if page is None or self._actor != "ai" or self._handoff_required:
                    break
            # Public Sarathi licence menu / instruction Continues (not a second filler).
            # Keep hopping until the fillable LL/DL application stage — do not ask
            # Gemini to invent progress on empty instruction landings.
            try:
                portal_url = str((page.url if page is not None else "") or "").casefold()
            except Exception:
                portal_url = ""
            from app.legacy_portal import legacy_portal_enabled

            if (
                legacy_portal_enabled()
                and page is not None
                and ("sarathi" in portal_url or "parivahan" in portal_url)
            ):
                for _hop in range(8):
                    # Stop only when personal-detail portal fields exist (fname/…).
                    # newLL_displayNewLL choice step is "ready" for CAPTCHA later but
                    # still needs intermediate Submit before name fields appear.
                    if self._page_has_portal_profile_ids(page):
                        break
                    before_hop = ""
                    try:
                        before_hop = str(page.url or "")
                    except Exception:
                        before_hop = ""
                    hopped = self._advance_learner_licence_portal(page)
                    page = self._live_page()
                    if page is None or self._actor != "ai" or self._handoff_required:
                        break
                    after_hop = ""
                    try:
                        after_hop = str(page.url or "")
                    except Exception:
                        after_hop = ""
                    if self._page_has_portal_profile_ids(page):
                        break
                    if not hopped:
                        break
                    if after_hop == before_hop and not self._learner_application_ready(page):
                        break
                if page is None or self._actor != "ai" or self._handoff_required:
                    break
            from app.form_attachments import document_facts
            from app.page_observation import needs_vision, observe, page_marker

            docs = None
            if isinstance(profile_id, int) and not isinstance(profile_id, bool):
                docs = document_facts(profile_id)
            brief = self._page_brief(page)
            evidence = self._page_evidence(page)
            otp_challenge = self._asks_for_otp_or_captcha(page)

            # OBSERVE only — no App-level prefill (run_cycle ACT owns safe fill).
            marker = page_marker(brief.get("url") or page.url or "", brief.get("controls") or [])
            dom = {
                "url": brief.get("url") or page.url or "",
                "marker": marker,
                "controls": brief.get("controls") or [],
                "evidence": evidence,
            }
            screenshot = self._read_screenshot(page, marker) if needs_vision(brief.get("controls") or []) else None
            observation = observe(
                dom,
                screenshot=screenshot,
                fresh=dom,
                reader=getattr(self, "vision_reader", None),
            )
            if observation.get("vision_stop"):
                self._show_handoff(page, observation.get("vision_stop") or "user_handoff_ambiguous_control")
                break
            if evidence.get("read") is True and (brief.get("controls") or []):
                self._unreadable_retries = 0

            file_fields = []
            text_fields = []
            for item in observation.get("fields") or []:
                if str(item.get("type") or "").lower() == "file":
                    file_fields.append(item)
                else:
                    text_fields.append(item)
            safe_text_fields = []
            for item in text_fields:
                blob = " ".join(
                    str(item.get(key) or "")
                    for key in ("id", "name", "label", "placeholder", "type")
                ).casefold()
                if any(token in blob for token in ("otp", "captcha", "password", "passcode", "cvv")):
                    continue
                if str(item.get("type") or "").lower() == "password":
                    continue
                safe_text_fields.append(item)
            text_view = dict(observation)
            text_view["fields"] = safe_text_fields
            evidence_for_plan = dict(text_view.get("evidence") or {})
            evidence_for_plan["page_text"] = brief.get("text") or ""
            text_view["evidence"] = evidence_for_plan
            application_fields_present = bool(safe_text_fields or file_fields)

            # OTP/CAPTCHA-only challenge page: never invent; hand to user.
            # Exception: Sarathi licence-type choice step still needs intermediate
            # Submit before personal fields (and CAPTCHA) appear.
            if otp_challenge and not application_fields_present:
                from app.legacy_portal import legacy_portal_enabled

                if legacy_portal_enabled() and self._click_sarathi_choice_step_submit(page):
                    continue
                if self._recover_fillable_page(page, profile):
                    continue
                if self._form_is_fillable(page):
                    break
                self._show_handoff(page, "user_handoff_otp_or_captcha")
                if self._wait_for_release(page):
                    continue
                break

            if agent is not None and getattr(agent, "workflow", None) is not session:
                try:
                    agent.workflow = session
                except Exception:
                    pass
            usage = getattr(agent, "usage", None) if agent is not None else None
            if agent is not None and not isinstance(usage, dict):
                try:
                    agent.usage = {
                        "model_calls": 0,
                        "model_errors": 0,
                        "last_model_error": "",
                    }
                except Exception:
                    pass

            before_url = str(observation.get("url") or page.url or "")
            self._agent_execution_path = EXECUTION_PATH
            cycle = {}
            try:
                cycle_payload = agent.run(
                    "agent_cycle",
                    observation=text_view,
                    profile=profile if isinstance(profile, dict) else {},
                    documents=docs,
                    browser=self,
                    act_mode="actions",
                    profile_id=profile_id,
                    board_context=board_context,
                    registration_identity=registration_identity,
                    user_intent=nav_task,
                    state={
                        "has_observation": True,
                        "otp_challenge": bool(otp_challenge),
                        "application_fields_present": application_fields_present,
                    },
                ) if agent is not None else None
                if isinstance(cycle_payload, dict):
                    cycle = cycle_payload.get("data") if isinstance(cycle_payload.get("data"), dict) else {}
            except Exception:
                cycle = {}
                try:
                    session.last_ai_understanding = {
                        "ok": False,
                        "error": "agent_cycle_exception",
                        "handoff": False,
                    }
                except Exception:
                    pass

            self._last_agent_cycle = cycle if isinstance(cycle, dict) else {}
            if isinstance(cycle, dict) and cycle.get("execution_path"):
                self._agent_execution_path = cycle.get("execution_path")
            plan = (cycle.get("plan") if isinstance(cycle, dict) else None) or {}
            if isinstance(plan, dict):
                self._workflow_plan = plan
            self.registration_note = "typed_locally" if self._registration_done else "not_typed"

            # No silent step() bypass — failed cycle hands off.
            if not isinstance(cycle, dict) or (not cycle.get("ok") and not plan):
                self._show_handoff(page, "agent_cycle_failed")
                break

            page = self._live_page() or page
            if self._handoff_required:
                break
            if self._submission_blocked:
                self._show_handoff(page, "network_action_blocked")
                break

            if cycle.get("handoff"):
                if str(cycle.get("handoff_reason") or "") == "user_handoff_no_safe_progress":
                    self._show_handoff(page, "user_handoff_no_safe_progress")
                    break
                if self._recover_fillable_page(page, profile):
                    continue
                if self._form_is_fillable(page) and not self._page_looks_like_otp_challenge(page):
                    if self._handoff_required:
                        self._finish_clear_resume(page)
                else:
                    self._show_handoff(
                        page,
                        cycle.get("handoff_reason")
                        or plan.get("reason")
                        or brief.get("protected_reason")
                        or "user_handoff_protected_page",
                    )
                    if self._wait_for_release(page):
                        continue
                    break

            # Attachment consent UI stays App-owned (not an autofill planner).
            file_questions = []
            if file_fields and not self._handoff_required and not self._submission_blocked:
                file_questions = self._review_live_files(
                    page, file_fields, profile_id, session, show=False,
                )
                if file_questions:
                    plan = dict(plan)
                    plan["questions"] = list(plan.get("questions") or []) + file_questions
                    plan["stop"] = "need_answer"
                    plan["reason"] = "a document needs a decision"
                    self._workflow_plan = plan
            if getattr(self, "_pending_offer", None) and not self._handoff_required:
                self._show_attachment_consent(page, self._pending_offer)

            # Mixed page: an empty OTP/CAPTCHA still waits. A submitted challenge
            # beside the open form does not stop the rest of the fill.
            if otp_challenge and application_fields_present and self._page_looks_like_otp_challenge(page):
                if self._recover_fillable_page(page, profile):
                    continue
                if self._form_is_fillable(page):
                    if self._handoff_required:
                        self._finish_clear_resume(page)
                else:
                    self._show_handoff(page, "user_handoff_otp_or_captcha")
                    if self._wait_for_release(page):
                        continue
                    break

            fresh = self._page_brief(page) if page is not None else {}
            if fresh.get("otp") or (
                fresh.get("protected")
                and fresh.get("protected_reason") == "user_handoff_protected_page"
            ):
                if self._recover_fillable_page(page, profile):
                    continue
                if self._form_is_fillable(page) and not self._page_looks_like_otp_challenge(page):
                    if self._handoff_required:
                        self._finish_clear_resume(page)
                else:
                    self._show_handoff(
                        page,
                        fresh.get("protected_reason") or "user_handoff_protected_page",
                    )
                    if self._wait_for_release(page):
                        continue
                    break

            identity = observation.get("marker") or marker
            still_room = session.observations.get(identity, 0) < MAX_OBSERVATIONS
            pending_files = bool(file_questions) or bool(getattr(self, "_pending_offer", None))

            stop = str(plan.get("stop") or "")
            if stop == "need_answer" or pending_files:
                self._network_permit = None
                self._planned_url = None
                self._planned_marker = None
                break

            if stop in {"unreadable", "bounded_retry"}:
                retries = int(getattr(self, "_unreadable_retries", 0) or 0)
                if retries < 1 and still_room:
                    self._unreadable_retries = retries + 1
                    self._wait_page(page)
                    continue
                self._unreadable_retries = 0
                self._show_handoff(page, plan.get("reason") or "user_handoff_ambiguous_progression")
                break

            # Landing-only hop: explicit portal precondition, not a second planner.
            if stop == "no_safe_progress" and not text_fields and not file_fields:
                if self._advance_generic_portal(page):
                    continue
                self._show_handoff(page, plan.get("reason") or "user_handoff_no_safe_progress")
                break

            after_url = ""
            try:
                after_url = str((page.url if page is not None else "") or "")
            except Exception:
                after_url = ""
            page_moved = bool(after_url and after_url != before_url)
            if cycle.get("advanced") and still_room and not pending_files:
                self._wait_page(page)
                continue
            actions = list(cycle.get("actions") or [])
            had_click = any(
                isinstance(item, dict) and item.get("action") == "click" for item in actions
            )

            # A Next that does not open a new page stops. Filling the same page
            # does not: a clerk looks again and then presses Next.
            if cycle.get("page_unchanged") or (had_click and not page_moved and not cycle.get("click_failed")):
                break

            filled_here = bool(cycle.get("verified"))
            if page_moved and still_room and not pending_files:
                self._wait_page(page)
                continue
            if (
                (cycle.get("reobserve") or cycle.get("click_failed") or cycle.get("failed") or filled_here)
                and still_room
                and not pending_files
                and (page_moved or filled_here)
            ):
                self._wait_page(page)
                continue
            # The form changed under a planned action (a lookup added options).
            # Look again, a few times, instead of pausing.
            if cycle.get("reobserve") and not page_moved:
                replans = int(getattr(self, "_stale_replans", 0) or 0)
                if replans < 3:
                    self._stale_replans = replans + 1
                    self._planned_marker = None
                    self._planned_url = None
                    try:
                        page.wait_for_timeout(400)
                    except Exception:
                        pass
                    continue
            break

        page = self._live_page()
        self.url = page.url if page is not None else self.url
        self._set_navigation_idle(True)
        return self._content(page) if page is not None else ""

    def _fill_saved_choices(self, page, state, district, vehicle):
        self._commit_select(page, [state], navigate=False)
        self._commit_select(page, _district_needles(district), navigate=False)
        self._choose_vehicle(page, vehicle)

    def _apply_saved_answers(self, page, choice=None, profile=None):
        """Write saved choice/profile values onto matching controls on any form.

        OTP, CAPTCHA, password, and payment controls stay blocked by the gateway.
        """
        if page is None or self._actor != "ai" or self._handoff_required:
            return False
        choice = choice if isinstance(choice, dict) else {}
        profile = profile if isinstance(profile, dict) else {}
        applied = False
        state = str(choice.get("state") or "").strip()
        district = str(choice.get("district") or "").strip()
        vehicle = str(choice.get("vehicle") or "").strip()
        auth = str(choice.get("auth") or "").strip()
        category = str(choice.get("category") or "").strip()
        service = str(choice.get("service") or choice.get("entry") or "").strip()
        licence = str(choice.get("licence") or choice.get("licence_status") or "").strip()
        if state:
            navigate = bool(self._has_select_option(page, state))
            result = self._commit_select(page, [state], navigate=navigate)
            if result in {"set", "already"}:
                applied = True
                self._mark_satisfied(state)
            elif self._click_exact_link(page, state):
                self._wait_page(page)
                applied = True
                self._mark_satisfied(state)
        if district and self._commit_select(page, _district_needles(district), navigate=False) in {
            "set", "already",
        }:
            applied = True
        if vehicle and self._choose_vehicle(page, vehicle):
            applied = True
        if category and self._commit_select(page, [category], navigate=False) in {"set", "already"}:
            applied = True
        if licence and self._check_containing(page, licence):
            applied = True
        if auth:
            auth_needle = {
                "sarathi": "Sarathi Mobile",
                "aadhaar": "Aadhaar Authentication",
            }.get(auth.casefold(), auth)
            if self._check_containing(page, auth_needle):
                applied = True
        service_l = service.casefold()
        bare_learner = service_l in {
            "learner", "ll", "learner_licence", "learners", "learner licence",
        }
        learner_service = self._learner_focus or bare_learner
        from app.legacy_portal import legacy_portal_enabled

        if learner_service and legacy_portal_enabled():
            # Bare "learner" is not allowlisted — use portal hops. Named menu
            # labels like "Apply for Learner Licence" remain clickable.
            if self._advance_learner_licence_portal(page):
                applied = True
                page = self._live_page()
            elif service and not bare_learner and self._click_exact_link(page, service):
                self._wait_page(page)
                applied = True
        elif service and self._click_exact_link(page, service):
            self._wait_page(page)
            applied = True
        # Extra choice values: try as select option or radio/checkbox label.
        reserved = {
            "state", "district", "vehicle", "auth", "category", "service", "entry",
            "licence", "licence_status",
        }
        for key, raw in choice.items():
            if str(key).casefold() in reserved:
                continue
            value = str(raw or "").strip()
            if not value:
                continue
            if self._commit_select(page, [value], navigate=False) in {"set", "already"}:
                applied = True
            elif self._check_containing(page, value):
                applied = True
        if self._fill_safe_profile_fields(page, profile):
            applied = True
        return applied

    def _question_already_filled(self, page, question, profile=None):
        """True when a blank need_answer caption already holds a safe profile value."""
        if page is None or not isinstance(question, dict):
            return False
        from app.field_understanding import understand_field
        from app.form_workflow import fields_from_controls, reading_field
        from app.profile_parts import written_value

        en = str(question.get("en") or "")
        brief = self._page_brief(page)
        for field in fields_from_controls(brief.get("controls") or []):
            box = reading_field(field)
            label = str(box.get("label") or "").strip()
            if not label or f'"{label}"' not in en:
                continue
            decision = understand_field(box, profile=profile)
            key = str(decision.get("profile_key") or "").strip()
            if not key or decision.get("ambiguous"):
                return False
            expected = written_value(key, (profile or {}).get(key), box)
            if not expected:
                return False
            shown = " ".join(str(box.get("value") or "").split())
            return shown.casefold() == " ".join(expected.split()).casefold()
        return False

    def _select_by_identity(self, page, info, value):
        """Set one select by id/name to a saved option (district needles allowed)."""
        if page is None or not isinstance(info, dict):
            return False
        identity = str(info.get("id") or "").strip()
        name = str(info.get("name") or "").strip()
        if not identity and not name:
            return bool(self._commit_select(page, _district_needles(value), navigate=False))
        needles = _district_needles(value)
        if not needles:
            return False
        target = (
            str(info.get("label") or "").strip()
            or identity
            or name
            or "field"
        )
        allowed, _reason, _ = self._gateway_authorize(page, "select", target, info)
        if not allowed:
            return False
        self._arm_field_xhr()
        armed = self._prepare_cascade_permit(page, identity, name, needles)
        try:
            result = page.evaluate(
                "(args) => {\n" + _SELECT_HELPERS_JS + """
                    const id = args[0], name = args[1], needles = args[2] || [];
                    let el = id ? document.getElementById(id) : null;
                    if (!el && name) {
                      const safe = String(name).replace(/\\\\/g, "\\\\\\\\").replace(/"/g, '\\\\"');
                      el = document.querySelector('select[name="' + safe + '"]');
                    }
                    if (!el || el.tagName !== "SELECT") return "";
                    const option = fbChooseOption(el, needles);
                    if (!option) return "";
                    return fbApplySelect(el, option);
                }""",
                [identity, name, needles],
            )
        except Exception:
            result = ""
            armed = True
        if result in {"set", "already"}:
            if armed:
                self._wait_page(self._live_page() or page)
            return True
        if not armed:
            return False
        self._wait_page(self._live_page() or page)
        return self._select_shows_saved(self._live_page() or page, identity, name, needles)

    @staticmethod
    def _blob_rejects_profile_key(blob, profile_key):
        """True when this control must not receive that profile value."""
        text = " ".join(str(blob or "").casefold().split())
        key = str(profile_key or "").strip().casefold()
        if not text or not key:
            return False
        if any(word in text for word in ("otp", "captcha", "password", "passcode", "payment")):
            return True
        if key == "pincode":
            # Never let a PIN land in name/mobile/relation/email boxes.
            if any(
                word in text
                for word in (
                    "mobile", "phone", "email", "fname", "lname", "mname",
                    "swdm", "relation", "gender", "dob", "birth", "age",
                    "house", "street", "village", "cov",
                )
            ):
                return True
            if "pin" not in text and "zip" not in text and "postal" not in text:
                return True
        if key == "mobile":
            if any(word in text for word in ("pin", "zip", "email", "captcha", "otp", "name", "swdm")):
                if "mobile" not in text and "phone" not in text:
                    return True
        if key in {"name", "father_name", "mother_name", "guardian_name"}:
            if any(word in text for word in ("pin", "mobile", "phone", "email", "otp", "captcha")):
                return True
        # Applicant first/middle/last/full boxes must never receive a relative's name.
        if key in {"father_name", "mother_name", "guardian_name"}:
            applicant_only = (
                "fname", "mname", "lname", "newfullname", "firstname", "lastname",
                "middlename", "givenname", "familyname",
            )
            relative_cue = (
                "swd", "relname", "relation", "father", "mother", "guardian",
                "record", "s/o", "d/o", "w/o", "son of", "daughter of",
            )
            if any(token in text for token in applicant_only) and not any(
                token in text for token in relative_cue
            ):
                return True
        # Relative / "as per records" boxes must never receive the applicant name.
        if key == "name":
            if any(
                token in text
                for token in (
                    "swdm", "swdf", "swdl", "swdmm", "relname",
                    "as per record", "asperrecord", "name as per",
                    "father", "mother", "guardian",
                )
            ):
                # Allow plain "name" labels; block only relative-tagged controls.
                if any(
                    token in text
                    for token in (
                        "swdm", "swdf", "swdl", "swdmm", "relname",
                        "as per record", "asperrecord", "name as per",
                        "father name", "mother name", "guardian name",
                    )
                ):
                    return True
        return False

    def _read_control_value(self, page, info):
        """Read the current DOM value for one control by exact id/name."""
        if page is None or not isinstance(info, dict):
            return ""
        try:
            return str(page.evaluate(
                """([id, name]) => {
                    let el = id ? document.getElementById(id) : null;
                    if (!el && name) {
                      const safe = String(name).replace(/\\\\/g, "\\\\\\\\").replace(/"/g, '\\\\"');
                      el = document.querySelector('[name="' + safe + '"]');
                    }
                    if (!el) return "";
                    const type = (el.getAttribute("type") || el.tagName || "").toLowerCase();
                    if (type === "checkbox" || type === "radio") return el.checked ? (el.value || "1") : "";
                    if (el.tagName === "SELECT") {
                      const opt = el.options[el.selectedIndex];
                      return opt ? String(opt.text || opt.value || "").trim() : "";
                    }
                    return String(el.value || "").trim();
                }""",
                [str(info.get("id") or ""), str(info.get("name") or "")],
            ) or "")
        except Exception:
            return ""

    def _clear_control_value(self, page, info):
        """Clear a contaminated text control by exact id."""
        identity = str((info or {}).get("id") or "").strip()
        if not identity or page is None:
            return False
        try:
            return bool(page.evaluate(
                """(id) => {
                    const el = document.getElementById(id);
                    if (!el) return false;
                    const type = (el.getAttribute("type") || "text").toLowerCase();
                    if (["hidden", "password", "file", "submit", "button", "radio", "checkbox"].includes(type)) {
                      return false;
                    }
                    if (el.tagName === "SELECT") return false;
                    const owner = el.tagName === "TEXTAREA" ? window.HTMLTextAreaElement : window.HTMLInputElement;
                    const descriptor = Object.getOwnPropertyDescriptor(owner.prototype, "value");
                    if (descriptor && descriptor.set) descriptor.set.call(el, "");
                    else el.value = "";
                    el.dispatchEvent(new Event("input", { bubbles: true }));
                    el.dispatchEvent(new Event("change", { bubbles: true }));
                    return String(el.value || "").trim() === "";
                }""",
                identity,
            ))
        except Exception:
            return False

    def _write_control_value(self, page, info, value, profile_key=""):
        """Write one safe value by exact id (preferred) after gateway allow.

        Never OTP/CAPTCHA. When an id is given, only that element is written —
        no silent fallback onto an unrelated name= match (that caused pincode
        bleed into mobile/relation boxes on Sarathi).
        """
        if page is None or not isinstance(info, dict):
            return False
        from app.fill_semantics import accept_fill_value, readback_matches

        ok, _reason = accept_fill_value(profile_key, value, info)
        if not ok:
            return False
        blob = " ".join(
            str(info.get(key) or "")
            for key in ("id", "name", "label", "placeholder", "aria_label", "type")
        ).casefold()
        if any(word in blob for word in ("otp", "captcha", "password", "passcode", "payment")):
            return False
        if self._blob_rejects_profile_key(blob, profile_key):
            return False
        kind = str(info.get("kind") or "input").lower()
        control_type = str(info.get("type") or "text").lower()
        target = (
            str(info.get("label") or "").strip()
            or str(info.get("placeholder") or "").strip()
            or str(info.get("id") or "").strip()
            or str(info.get("name") or "").strip()
            or "field"
        )
        if control_type in {"radio", "checkbox"} or kind == "select":
            action = "select" if kind == "select" else "check"
            allowed, _reason, _ = self._gateway_authorize(page, action, target, info)
            if not allowed:
                return False
            if kind == "select":
                # Prefer exact-id select. Global _commit_select can hit the wrong
                # dropdown on multi-select Sarathi pages (RTO vs district).
                if str(info.get("id") or "").strip():
                    return self._select_by_identity(page, info, value)
                return bool(self._commit_select(page, _district_needles(value), navigate=False))
            gender_blob = " ".join(
                str(info.get(key) or "") for key in ("id", "name", "label")
            ).casefold()
            if (
                "gender" in gender_blob
                or gender_blob.strip() in {"sex"}
                or (
                    control_type == "radio"
                    and any(word in gender_blob for word in ("gender", "sex", "male", "female"))
                )
            ):
                if self._check_gender_radio(page, value, info):
                    return True
            return bool(
                self._check_containing(page, value)
                or self._check_containing(page, target)
            )
        allowed, _reason, _ = self._gateway_authorize(page, "type", target, info)
        if not allowed:
            return False
        self._arm_field_xhr()
        max_len = str(info.get("maxlength") or "").strip()
        if max_len.isdigit() and int(max_len) > 0 and len(str(value)) > int(max_len):
            # Leave character-cell groups to _type_labeled.
            return False
        identity = str(info.get("id") or "").strip()
        name = str(info.get("name") or "").strip()
        # Exact-id writes: do not fall back to a loose name= query that can hit
        # the first unrelated input on crowded government forms.
        exact_id_only = bool(identity)
        try:
            wrote = bool(page.evaluate(
                """([id, name, next, exactId, profileKey]) => {
                    let el = null;
                    if (id) el = document.getElementById(id);
                    if (!el && !exactId && name) {
                      const safe = String(name).replace(/\\\\/g, "\\\\\\\\").replace(/"/g, '\\\\"');
                      const nodes = Array.from(document.querySelectorAll('[name="' + safe + '"]'));
                      el = nodes.find((node) => {
                        const type = (node.getAttribute("type") || "text").toLowerCase();
                        return !["hidden", "password", "file", "submit", "button", "radio", "checkbox"].includes(type);
                      }) || null;
                    }
                    if (!el) return false;
                    if (exactId && id && el.id !== id) return false;
                    const type = (el.getAttribute("type") || "text").toLowerCase();
                    if (["hidden", "password", "file", "submit", "button", "radio", "checkbox"].includes(type)) {
                      return false;
                    }
                    const blob = [el.id, el.name, el.getAttribute("placeholder"), el.getAttribute("aria-label")]
                      .join(" ").toLowerCase();
                    if (/otp|captcha|password|passcode|payment/.test(blob)) return false;
                    const key = String(profileKey || "").toLowerCase();
                    if (key === "pincode") {
                      if (!/(pin|zip|postal)/.test(blob)) return false;
                      if (/(mobile|phone|email|fname|lname|mname|swdm|relation|gender|birth|age)/.test(blob)) return false;
                    }
                    if (key === "mobile") {
                      if (!/(mobile|phone)/.test(blob)) return false;
                      if (/(pin|zip|otp|captcha|email)/.test(blob)) return false;
                    }
                    if ((key === "father_name" || key === "name") && /(pin|mobile|phone|email|otp)/.test(blob)) {
                      return false;
                    }
                    const maxAttr = el.getAttribute("maxlength");
                    if (maxAttr && /^\\d+$/.test(maxAttr) && String(next).length > Number(maxAttr)) {
                      return false;
                    }
                    if (el.readOnly) {
                      el.readOnly = false;
                      el.removeAttribute("readonly");
                    }
                    if (el.disabled) {
                      el.disabled = false;
                      el.removeAttribute("disabled");
                    }
                    // Combobox / list autocomplete: only commit when exactly one
                    // option matches. Duplicate labels stay empty (uncertain).
                    const fold = (text) => String(text || "").replace(/\\s+/g, " ").trim().toLowerCase();
                    const combo = (el.getAttribute("role") || "").toLowerCase() === "combobox"
                      || ["list", "both"].includes((el.getAttribute("aria-autocomplete") || "").toLowerCase());
                    if (combo) {
                      const want = fold(next);
                      let optionRoot = document;
                      const controlsId = el.getAttribute("aria-controls");
                      if (controlsId) {
                        const list = document.getElementById(controlsId);
                        if (list) optionRoot = list;
                      }
                      const options = Array.from(optionRoot.querySelectorAll("[role=option]"));
                      const exact = options.filter((option) => {
                        const text = fold(option.textContent);
                        return text === want && !text.startsWith("select ") && !text.startsWith("choose ");
                      });
                      if (exact.length !== 1) return false;
                      el.focus();
                      const ownerCombo = window.HTMLInputElement;
                      const descCombo = Object.getOwnPropertyDescriptor(ownerCombo.prototype, "value");
                      if (descCombo && descCombo.set) descCombo.set.call(el, String(next));
                      else el.value = String(next);
                      el.dispatchEvent(new Event("input", { bubbles: true }));
                      el.dispatchEvent(new Event("change", { bubbles: true }));
                      exact[0].click();
                      return fold(el.value) === want;
                    }
                    el.focus();
                    const owner = el.tagName === "TEXTAREA" ? window.HTMLTextAreaElement : window.HTMLInputElement;
                    const descriptor = Object.getOwnPropertyDescriptor(owner.prototype, "value");
                    if (descriptor && descriptor.set) descriptor.set.call(el, String(next));
                    else el.value = String(next);
                    el.dispatchEvent(new Event("input", { bubbles: true }));
                    el.dispatchEvent(new Event("change", { bubbles: true }));
                    el.dispatchEvent(new Event("blur", { bubbles: true }));
                    return String(el.value || "").trim() === String(next).trim()
                      || String(el.value || "").trim().length > 0;
                }""",
                [identity, name, str(value), exact_id_only, str(profile_key or "")],
            ))
        except Exception:
            return False
        if not wrote:
            return False
        # Mandatory readback: wrong semantic in the DOM is not success.
        observed = self._read_control_value(page, info)
        matched, _why = readback_matches(profile_key, value, observed, info)
        if not matched:
            self._clear_control_value(page, info)
            self._skip(
                str(info.get("id") or info.get("name") or target),
                f"semantic_readback:{_why}",
            )
            return False
        return True

    def _fill_safe_profile_fields(self, page, profile=None, documents=None):
        """Type safe profile values onto matching fields (name, mobile, email, …).

        OTP, CAPTCHA, password, and payment boxes stay blocked by the gateway.
        Prefers id/name writes so portal fields like fname/lname still fill when
        visible labels are missing.
        """
        if page is None or self._actor != "ai" or self._handoff_required:
            return False
        profile = profile if isinstance(profile, dict) else {}
        applied = False
        mobile = str(profile.get("mobile") or "").strip()
        if mobile:
            for label in ("Mobile Number", "Mobile No", "Mobile", "Phone Number", "Phone"):
                if self._type_labeled(page, label, mobile):
                    applied = True
                    break
            if not applied:
                applied = self._type_mobile_control(page, mobile) or applied

        # After OTP/eKYC, learner walks still need name/address/email without a model.
        from app.field_understanding import understand_field
        from app.form_workflow import _document_disagreement, fields_from_controls, reading_field
        from app.profile_parts import written_value

        brief = self._page_brief(page)
        # Same shaped fields as observe/plan — row/group captions become labels.
        shaped = fields_from_controls(brief.get("controls") or [])
        by_id = {
            str(item.get("id") or ""): item
            for item in (brief.get("controls") or [])
            if isinstance(item, dict) and item.get("id")
        }
        for field in shaped:
            box = reading_field(field)
            decision = understand_field(box, profile=profile, documents=documents)
            key = str(decision.get("profile_key") or "").strip()
            if not key or decision.get("ambiguous"):
                continue
            if key in {"otp", "captcha", "password", "payment"}:
                continue
            # Preference radios are filled only when the saved choice matches
            # this option. Text boxes never receive the word Email/Phone.
            if key == "contact_preference":
                choice_type = str(box.get("type") or "").lower()
                if choice_type not in {"radio", "checkbox"}:
                    continue
                if "not chosen" in str(decision.get("reason") or ""):
                    continue
            if documents and _document_disagreement(key, profile, documents):
                continue
            control = dict(by_id.get(str(box.get("id") or "")) or {})
            for attr in ("id", "name", "label", "placeholder", "aria_label", "type", "kind", "maxlength"):
                if not control.get(attr) and box.get(attr):
                    control[attr] = box.get(attr)
            if not control.get("kind"):
                control_type = str(control.get("type") or box.get("type") or "text").lower()
                if control_type == "select" or str(box.get("kind") or "").lower() == "select":
                    control["kind"] = "select"
                else:
                    control["kind"] = "input"
            value = written_value(key, profile.get(key), box)
            if not value:
                continue
            from app.fill_semantics import accept_fill_value

            allowed_sem, _sem_reason = accept_fill_value(key, value, control or box)
            if not allowed_sem:
                self._skip(
                    str(control.get("id") or box.get("id") or key),
                    f"semantic_reject:{_sem_reason}",
                )
                continue
            # maxlength=1 groups are written by label/character path, not id dump.
            max_len = str(control.get("maxlength") or box.get("maxlength") or "").strip()
            if max_len.isdigit() and int(max_len) > 0 and len(str(value)) > int(max_len):
                target = (
                    str(control.get("label") or "").strip()
                    or str(box.get("label") or "").strip()
                    or str(box.get("aria_label") or "").strip()
                    or str(box.get("placeholder") or "").strip()
                )
                if target and self._type_labeled(page, target, value):
                    applied = True
                    self._mark_satisfied(target)
                continue
            if self._write_control_value(page, control, value, profile_key=key):
                applied = True
                target = (
                    str(control.get("id") or "").strip()
                    or str(control.get("name") or "").strip()
                    or key
                )
                self._mark_satisfied(target)
                continue
            # Fallback to label typing when id write is unavailable.
            target = (
                str(control.get("label") or "").strip()
                or str(box.get("label") or "").strip()
                or str(box.get("placeholder") or "").strip()
                or str(box.get("id") or "").strip()
                or str(box.get("name") or "").strip()
            )
            if not target:
                continue
            # Never type a pincode via a vague label — that re-opens bleed risk.
            if key == "pincode" and "pin" not in target.casefold() and "zip" not in target.casefold():
                continue
            if key == "mobile" and "mobile" not in target.casefold() and "phone" not in target.casefold():
                continue
            control_type = str(box.get("type") or "").lower()
            if key == "gender" and control_type in {"radio", "checkbox"}:
                if self._check_gender_radio(page, value, control):
                    applied = True
                    continue
            if control_type in {"radio", "checkbox"}:
                if self._check_containing(page, value) or self._check_containing(page, target):
                    applied = True
                continue
            if self._type_labeled(page, target, value):
                applied = True
        # Present address same as permanent — tick when the portal exposes it.
        if self._check_named_checkbox(
            page, ("presSameAsPerm", "sameAsPerm", "same_as_perm")
        ) or self._check_containing(page, "same as permanent"):
            applied = True
        # Site-scoped last-pass: only when known Indian-LL portal ids exist.
        # Generic sites rely on label/semantic fill above — never force Sarathi
        # ids onto unrelated pages.
        from app.legacy_portal import legacy_portal_enabled

        if (
            legacy_portal_enabled()
            and self._page_has_portal_profile_ids(page)
            and self._force_sarathi_profile_ids(page, profile)
        ):
            applied = True
        return applied

    def verify_filled_fields(self, page, expectations):
        """Read back each expected fill; clear contaminated text boxes on mismatch.

        ``expectations`` is a list of ``{id, profile_key, value}`` (optional
        name/type/kind/label). Mismatched rows carry reason codes only — never
        the secret or observed value.
        """
        from app.fill_semantics import (
            is_blocked_autofill_control,
            readback_matches,
            verify_mismatch_entry,
            verify_skip_entry,
        )

        verified = []
        mismatched = []
        skipped = []
        for item in expectations or []:
            if not isinstance(item, dict):
                skipped.append(verify_skip_entry("", "invalid_expectation"))
                continue
            field_id = str(item.get("id") or "").strip()
            profile_key = str(item.get("profile_key") or "").strip()
            if not field_id:
                skipped.append(verify_skip_entry("", "missing_id"))
                continue
            if not profile_key:
                skipped.append(verify_skip_entry(field_id, "missing_profile_key"))
                continue
            info = {
                "id": field_id,
                "name": str(item.get("name") or field_id).strip(),
                "type": str(item.get("type") or "text").lower() or "text",
                "kind": str(item.get("kind") or "input").lower() or "input",
                "label": item.get("label") or "",
                "placeholder": item.get("placeholder") or "",
                "aria_label": item.get("aria_label") or "",
            }
            if is_blocked_autofill_control(info) or is_blocked_autofill_control(item):
                skipped.append(verify_skip_entry(field_id, "blocked_control"))
                continue
            observed = self._read_control_value(page, info)
            matched, reason = readback_matches(profile_key, item.get("value"), observed, info)
            if matched:
                verified.append(field_id)
                continue
            control_type = str(info.get("type") or "text").lower()
            kind = str(info.get("kind") or "input").lower()
            if kind != "select" and control_type not in {
                "radio", "checkbox", "hidden", "password", "file", "submit", "button",
            }:
                self._clear_control_value(page, info)
            entry = verify_mismatch_entry(field_id, reason or "readback_mismatch")
            mismatched.append(entry)
            self._skip(field_id, f"verify_readback:{entry['reason']}")
        return {"verified": verified, "mismatched": mismatched, "skipped": skipped}

    def _expectations_from_safe_fill(self, page, profile, documents=None):
        """Build verify expectations from satisfied controls, else re-walk shaped fields."""
        from app.field_understanding import understand_field
        from app.fill_semantics import accept_fill_value, is_blocked_autofill_control
        from app.form_workflow import _document_disagreement, fields_from_controls, reading_field
        from app.profile_parts import written_value

        profile = profile if isinstance(profile, dict) else {}
        brief = self._page_brief(page)
        shaped = fields_from_controls(brief.get("controls") or [])
        by_id = {
            str(item.get("id") or ""): item
            for item in (brief.get("controls") or [])
            if isinstance(item, dict) and item.get("id")
        }
        satisfied = {
            str(item).strip()
            for item in (self.field_report().get("satisfied") or [])
            if str(item).strip()
        }
        expectations = []
        seen = set()
        for field in shaped:
            box = reading_field(field)
            decision = understand_field(box, profile=profile, documents=documents)
            key = str(decision.get("profile_key") or "").strip()
            if not key or decision.get("ambiguous"):
                continue
            if key in {"otp", "captcha", "password", "payment", "contact_preference"}:
                continue
            if documents and _document_disagreement(key, profile, documents):
                continue
            control = dict(by_id.get(str(box.get("id") or "")) or {})
            for attr in ("id", "name", "label", "placeholder", "aria_label", "type", "kind", "maxlength"):
                if not control.get(attr) and box.get(attr):
                    control[attr] = box.get(attr)
            if not control.get("kind"):
                control_type = str(control.get("type") or box.get("type") or "text").lower()
                if control_type == "select" or str(box.get("kind") or "").lower() == "select":
                    control["kind"] = "select"
                else:
                    control["kind"] = "input"
            if is_blocked_autofill_control(control or box):
                continue
            control_id = str(control.get("id") or box.get("id") or "").strip()
            control_name = str(control.get("name") or box.get("name") or "").strip()
            identity = control_id or control_name
            if not identity:
                continue
            if satisfied and (
                control_id not in satisfied
                and control_name not in satisfied
                and key not in satisfied
            ):
                continue
            value = written_value(key, profile.get(key), box)
            if not value:
                continue
            allowed, _reason = accept_fill_value(key, value, control or box)
            if not allowed:
                continue
            if identity in seen:
                continue
            seen.add(identity)
            expectations.append({
                "id": identity,
                "name": control_name or identity,
                "profile_key": key,
                "value": value,
                "type": str(control.get("type") or box.get("type") or "text"),
                "kind": str(control.get("kind") or "input"),
                "label": control.get("label") or box.get("label") or "",
                "placeholder": control.get("placeholder") or box.get("placeholder") or "",
                "aria_label": control.get("aria_label") or box.get("aria_label") or "",
            })
        return expectations

    def fill_and_verify_safe_fields(self, page, profile, documents=None):
        """Fill safe profile fields, then mandatory readback with mismatch clearing.

        OTP/CAPTCHA/password stay blocked by the existing write gateway and are
        skipped during verify. Returns counts plus handoff state — mismatch rows
        never echo secret values. Successful readbacks may update site-scoped
        verified knowledge for THIS host only.
        """
        filled_attempted = bool(
            self._fill_safe_profile_fields(page, profile, documents=documents)
        )
        expectations = self._expectations_from_safe_fill(
            page, profile, documents=documents
        )
        verify = self.verify_filled_fields(page, expectations)
        self._remember_verified_site_mappings(page, expectations, verify)
        return {
            "filled_attempted": filled_attempted,
            "verified_count": len(verify.get("verified") or []),
            "mismatched_count": len(verify.get("mismatched") or []),
            "handoff": bool(self._handoff_required),
            "verified": list(verify.get("verified") or []),
            "mismatched": list(verify.get("mismatched") or []),
            "skipped": list(verify.get("skipped") or []),
        }

    def _remember_verified_site_mappings(self, page, expectations, verify):
        """Persist site-scoped profile_key hints after successful readback only."""
        try:
            from app.site_knowledge import field_fingerprint, remember, site_key_from_url
        except Exception:
            return
        url = ""
        try:
            url = str(getattr(page, "url", "") or "")
        except Exception:
            url = ""
        site = site_key_from_url(url)
        if not site:
            return
        verified_ids = {
            str(item).strip()
            for item in (verify.get("verified") or [])
            if str(item).strip()
        }
        if not verified_ids:
            return
        for item in expectations or []:
            if not isinstance(item, dict):
                continue
            field_id = str(item.get("id") or "").strip()
            profile_key = str(item.get("profile_key") or "").strip()
            if not field_id or field_id not in verified_ids or not profile_key:
                continue
            remember(
                site,
                field_fingerprint(item),
                profile_key,
                readback_ok=True,
                confidence="high",
            )

    def _page_has_portal_profile_ids(self, page):
        """True when the DOM exposes known Indian-LL portal control ids."""
        if page is None:
            return False
        try:
            return bool(page.evaluate(
                """() => {
                    const ids = [
                        "fname", "lname", "mname", "swdfName", "swdlName", "swdmName",
                        "presPinCode", "presState", "presDistrict", "licenceFromRTO",
                        "licenceFromState", "dateOfBirth", "eduQual", "newFullName"
                    ];
                    return ids.some((id) => document.getElementById(id));
                }"""
            ))
        except Exception:
            return False

    def _force_sarathi_profile_ids(self, page, profile):
        """Last-pass exact-id writes for known Indian LL portal control ids.

        Only touches getElementById targets. Never uses bare name=pincode fallbacks.
        Never maps applicant name onto relation boxes, district onto RTO, or
        incomplete pins. State → district cascade waits for options to load.
        Callers must gate with ``_page_has_portal_profile_ids`` so generic sites
        are not delayed by portal-only waits.
        """
        if page is None or not isinstance(profile, dict):
            return False
        from app.fill_semantics import accept_fill_value
        from app.profile_parts import age_years, format_dob, mobile_digits, name_parts, written_value

        applied = False
        state = str(profile.get("state") or "").strip()
        district = str(profile.get("district") or "").strip()
        father = str(profile.get("father_name") or "").strip()
        applicant = str(profile.get("name") or "").strip()
        pin = str(profile.get("pincode") or "").strip()
        mobile = mobile_digits(profile.get("mobile") or "")
        address = str(profile.get("address") or "").strip()
        dob = str(profile.get("dob") or "").strip()
        gender = str(profile.get("gender") or "").strip()

        def current_page():
            return self._live_page() or page

        def write_id(element_id, value, key):
            if not element_id or not value:
                return False
            info = {"id": element_id, "name": element_id, "kind": "input", "type": "text"}
            ok, _ = accept_fill_value(key, value, info)
            if not ok:
                return False
            wrote = self._write_control_value(current_page(), info, value, profile_key=key)
            if wrote:
                self._mark_satisfied(element_id)
            return wrote

        def select_id(element_id, value, key=""):
            if not element_id or not value:
                return False
            info = {"id": element_id, "name": element_id, "kind": "select", "type": "select"}
            if key:
                ok, _ = accept_fill_value(key, value, info)
                if not ok:
                    return False
            chose = self._select_by_identity(current_page(), info, value)
            if chose:
                self._mark_satisfied(element_id)
            return chose

        def has_id(element_id):
            try:
                return bool(current_page().evaluate("(id) => Boolean(document.getElementById(id))", element_id))
            except Exception:
                return False

        # State and district first. Their onchange posts the whole form, so
        # text typed earlier would be wiped by the reload.
        for state_id in ("licenceFromState", "permState", "presState"):
            if state and select_id(state_id, state, "state"):
                applied = True
        for dist_id in ("presDistrict", "permDistrict"):
            if district and select_id(dist_id, district, "district"):
                applied = True
        if district:
            def select_when_ready(element_id):
                for _ in range(6):
                    if select_id(element_id, district, "district"):
                        return True
                    try:
                        current_page().wait_for_timeout(200)
                    except Exception:
                        return False
                return False

            for sub_id in ("presSubDistrict", "permSubDistrict"):
                if select_when_ready(sub_id):
                    applied = True
            for village_id in ("presVillage", "permVillage", "village"):
                if select_when_ready(village_id):
                    applied = True

        # Clear contaminated header/address pins that hold letters (e.g. surname).
        for pin_id in ("pincode", "pinCode", "presPinCode", "permPinCode", "applPinCode"):
            observed = self._read_control_value(
                page, {"id": pin_id, "name": pin_id, "kind": "input", "type": "text"}
            )
            if observed and not re.fullmatch(r"\d{6}", observed.strip()):
                self._clear_control_value(page, {"id": pin_id})

        # Undo cross-person contamination before writing (applicant vs father).
        for aid in ("fname", "mname", "lname", "newFullName"):
            observed = self._read_control_value(
                page, {"id": aid, "name": aid, "kind": "input", "type": "text"}
            )
            if not observed:
                continue
            if father and observed.casefold() == father.casefold():
                self._clear_control_value(page, {"id": aid})
            elif (
                father
                and aid == "mname"
                and father.casefold() in observed.casefold()
                and applicant
                and observed.casefold() != (name_parts(applicant).get("middle") or "").casefold()
            ):
                self._clear_control_value(page, {"id": aid})
        for rid in ("swdmName", "swdfName", "swdlName", "swdmMname", "swdMfName", "swdMlName"):
            observed = self._read_control_value(
                page, {"id": rid, "name": rid, "kind": "input", "type": "text"}
            )
            if observed and applicant and observed.casefold() == applicant.casefold():
                self._clear_control_value(page, {"id": rid})

        # Applicant name pieces only — never dump the full name into fname,
        # and never write a relative's name into these ids.
        if applicant:
            parts = name_parts(applicant)
            first = parts.get("first") or ""
            last = parts.get("last") or ""
            middle = parts.get("middle") or ""
            full = parts.get("full") or applicant
            if first and " " not in first and write_id("fname", first, "name"):
                applied = True
            if middle and " " not in middle and write_id("mname", middle, "name"):
                applied = True
            if last and " " not in last and write_id("lname", last, "name"):
                applied = True
            split_name_controls = any(has_id(item) for item in ("fname", "mname", "lname"))
            if full and not split_name_controls and write_id("newFullName", full, "name"):
                applied = True

        # Father/relation: only father_name. Never copy applicant pieces.
        if father and father.casefold() != applicant.casefold():
            for needle in ("Father", "S/O", "Son of", "Father's Name"):
                if select_id("relationType", needle, "father_name"):
                    applied = True
                    break
            fparts = name_parts(father)
            for rid, piece in (
                ("swdfName", fparts.get("first")),
                ("swdlName", fparts.get("last")),
                ("swdmMname", fparts.get("middle")),
                ("swdMfName", fparts.get("first")),
                ("swdMlName", fparts.get("last")),
            ):
                if piece and " " not in piece and write_id(rid, piece, "father_name"):
                    applied = True
            # Full Name as per Records is the father's full name, even when
            # the first/last boxes are also on the page.
            if write_id("swdmName", father, "father_name"):
                applied = True
        elif father and father.casefold() == applicant.casefold():
            # Unverified identical strings — leave relation name boxes alone.
            pass

        if mobile and len(mobile) >= 10:
            for mid in (
                "mobileNumber", "mobile", "applMobileNo", "mobileNo", "altMobileNumber",
                "cmobile", "emgmobile", "emergencyMobile", "applMobNo",
            ):
                if write_id(mid, mobile, "mobile"):
                    applied = True
        email = str(profile.get("email") or "").strip()
        if "@" in email and "." in email.split("@")[-1]:
            for eid in ("email", "emailId", "applEmail", "contactEmail", "presEmail"):
                if write_id(eid, email, "email"):
                    applied = True

        pin_digits = re.sub(r"\D", "", pin)
        if len(pin_digits) == 6:
            for pin_id in ("presPinCode", "permPinCode", "pincode", "pinCode"):
                if write_id(pin_id, pin_digits, "pincode"):
                    applied = True

        if address:
            house = written_value("address", address, {"id": "presHouseNo"})
            street = written_value("address", address, {"id": "presStreet"})
            for hid, val in (
                ("presHouseNo", house),
                ("permHouseNo", house),
                ("presStreet", street),
                ("permStreet", street),
                ("presLocation", address),
                ("permLocation", address),
            ):
                if val and write_id(hid, val, "address"):
                    applied = True
        if district and write_id("placeOfBirth", district, "district"):
            applied = True
        # Qualification only when the saved profile text matches one option.
        qual = ""
        for qkey in ("other_qualification", "graduation_degree", "diploma_name"):
            qual = str(profile.get(qkey) or "").strip()
            if qual:
                break
        if qual:
            for qid in ("eduQual", "qualification"):
                if self._select_by_identity(
                    current_page(),
                    {"id": qid, "name": qid, "kind": "select", "type": "select"},
                    qual,
                ):
                    applied = True
                    self._mark_satisfied(qid)
        # RTO only when exactly one office name contains the saved district.
        if district and self._select_unique_option_containing(current_page(), "licenceFromRTO", district):
            applied = True
            self._mark_satisfied("licenceFromRTO")

        if dob:
            dob_text = format_dob(dob, {"id": "dateOfBirth", "type": "text"})
            if dob_text:
                observed_dob = self._read_control_value(
                    page,
                    {"id": "dateOfBirth", "name": "dateOfBirth", "kind": "input", "type": "text"},
                )
                # Always correct a mismatched DOB from the verified profile.
                if not observed_dob or observed_dob.strip() != dob_text:
                    if write_id("dateOfBirth", dob_text, "dob"):
                        applied = True
                elif write_id("dateOfBirth", dob_text, "dob"):
                    applied = True
            years = age_years(dob)
            if years and write_id("age", years, "dob"):
                applied = True
        if gender and self._check_gender_radio(current_page(), gender, {"id": "gender1", "name": "gender"}):
            applied = True
            self._mark_satisfied("gender1")
        # Never invent identification marks / blood group / qualification / RTO.
        return applied

    def _check_named_checkbox(self, page, identities):
        """Tick a visible checkbox/radio by id or name when gateway allows."""
        if page is None:
            return False
        for identity in identities or ():
            try:
                info = page.evaluate(
                    """(identity) => {
                        const el = document.getElementById(identity)
                            || document.querySelector('[name="'+identity+'"]');
                        if (!el) return null;
                        const type = (el.getAttribute("type") || "").toLowerCase();
                        if (type !== "checkbox" && type !== "radio") return null;
                        const style = getComputedStyle(el);
                        if (style.display === "none" || style.visibility === "hidden") return null;
                        if (el.checked) return {already: true};
                        const form = el.form;
                        return {
                            kind: "input",
                            type,
                            label: el.getAttribute("aria-label") || el.name || el.id || identity,
                            name: el.name || "",
                            id: el.id || "",
                            row: "",
                            form_method: form ? (form.getAttribute("method") || "get").toLowerCase() : "",
                            form_action: form ? (form.getAttribute("action") || "") : "",
                        };
                    }""",
                    str(identity),
                )
            except Exception:
                continue
            if not isinstance(info, dict):
                continue
            if info.get("already"):
                return True
            allowed, _reason, _ = self._gateway_authorize(
                page, "check", info.get("label") or identity, info
            )
            if not allowed:
                continue
            try:
                clicked = bool(page.evaluate(
                    """(identity) => {
                        const el = document.getElementById(identity)
                            || document.querySelector('[name="'+identity+'"]');
                        if (!el) return false;
                        el.click();
                        return !!el.checked;
                    }""",
                    str(identity),
                ))
            except Exception:
                clicked = False
            if clicked:
                return True
        return False

    def prepare_ai_fill(self, page=None):
        """Clear yellow-bar handoff so safe profile fill can run on this page.

        Does not type OTP/CAPTCHA/password and does not submit payment/final.
        """
        page = page if page is not None else self._live_page()
        if page is None:
            return False
        return bool(self._finish_clear_resume(page))

    def _type_mobile_control(self, page, mobile):
        """Fill a mobile/phone input by common name/id when labels differ.

        Some portals keep the box in the DOM with a zero-size rect until a
        radio expands the section; display:none still means unavailable.
        """
        info = None
        try:
            info = page.evaluate(
                """() => {
                    const usable = (el) => {
                        const s = getComputedStyle(el);
                        if (s.display === "none" || s.visibility === "hidden") return false;
                        const type = (el.getAttribute("type") || "text").toLowerCase();
                        return !["hidden", "password", "file", "submit", "button", "radio", "checkbox"].includes(type);
                    };
                    const nodes = Array.from(document.querySelectorAll("input, textarea")).filter(usable);
                    // Skip maxlength=1 character cells — those are filled as a group.
                    const el = nodes.find((node) => {
                        const max = node.getAttribute("maxlength");
                        if (max === "1") return false;
                        const blob = [node.name, node.id, node.getAttribute("placeholder"), node.getAttribute("aria-label")].join(" ").toLowerCase();
                        if (/otp|captcha|password|passcode/.test(blob)) return false;
                        return /mobile|phone|mobileno|mobile_no|mobilenumber/.test(blob);
                    });
                    if (!el) return null;
                    const form = el.form;
                    return {
                        kind: "input",
                        type: (el.getAttribute("type") || "text").toLowerCase(),
                        label: el.getAttribute("aria-label") || el.placeholder || el.name || el.id || "Mobile Number",
                        name: el.name || "",
                        id: el.id || "",
                        placeholder: el.getAttribute("placeholder") || "",
                        aria_label: el.getAttribute("aria-label") || "",
                        maxlength: el.getAttribute("maxlength") || "",
                        row: "",
                        form_method: form ? (form.getAttribute("method") || "get").toLowerCase() : "",
                        form_action: form ? (form.getAttribute("action") || "") : "",
                    };
                }"""
            )
        except Exception:
            return False
        if not isinstance(info, dict):
            return False
        max_len = str(info.get("maxlength") or "").strip()
        if max_len.isdigit() and int(max_len) > 0 and len(str(mobile)) > int(max_len):
            return False
        allowed, _reason, _ = self._gateway_authorize(page, "type", info.get("label") or "Mobile Number", info)
        if not allowed:
            return False
        try:
            return bool(page.evaluate(
                """([id, name, value]) => {
                    let el = id ? document.getElementById(id) : null;
                    if (!el && name) el = document.querySelector(`[name="${name}"]`);
                    if (!el) return false;
                    const max = el.getAttribute("maxlength");
                    if (max === "1") return false;
                    if (max && /^\\d+$/.test(max) && String(value).length > Number(max)) return false;
                    const owner = el.tagName === "TEXTAREA" ? window.HTMLTextAreaElement : window.HTMLInputElement;
                    const descriptor = Object.getOwnPropertyDescriptor(owner.prototype, "value");
                    if (descriptor && descriptor.set) descriptor.set.call(el, String(value));
                    else el.value = String(value);
                    el.dispatchEvent(new Event("input", { bubbles: true }));
                    el.dispatchEvent(new Event("change", { bubbles: true }));
                    return true;
                }""",
                [str(info.get("id") or ""), str(info.get("name") or ""), str(mobile)],
            ))
        except Exception:
            return False

    def _try_safe_progression(self, page):
        """Click Continue/Next/allowed intermediate Submit when the gateway permits."""
        page = self._live_page() if page is not None else None
        if page is None or self._actor != "ai" or self._handoff_required:
            return False
        before_url = page.url or ""
        before_sig = self._control_signature(page)
        for name in ("Continue", "Next", "Submit"):
            if self._handoff_required or self._submission_blocked:
                return False
            page = self._live_page()
            if page is None:
                return False
            if not self._click_named(page, name):
                continue
            self._wait_page(page)
            page = self._live_page()
            if page is None:
                return True
            if (page.url or "") != before_url or self._control_signature(page) != before_sig:
                return True
            return True
        return False

    def apply_learner_choices(self, choice):
        """Apply saved answers and safe progression on any open form.

        Uses only generic helpers. OTP, CAPTCHA, and final payment stay with the user.
        """
        if not isinstance(choice, dict):
            raise ValueError("learner choice must be a dictionary")
        page = self._live_page()
        if page is None:
            raise RuntimeError("no local page is open")
        if self._actor != "ai" or self._handoff_required:
            return page.content()
        self._learner_focus = True
        self._learner_choice = choice
        seen = set()
        repeats = 0
        for _ in range(8):
            page = self._live_page()
            if self._submission_blocked or self._handoff_required:
                if self._submission_blocked:
                    self._show_handoff(page, "network_action_blocked")
                break
            marker = (page.url or "") + "\n" + self._page_text(page)[:500]
            if marker in seen:
                repeats += 1
                if repeats >= 2:
                    break
            else:
                repeats = 0
            seen.add(marker)
            brief = self._page_brief(page)
            if brief.get("dialog"):
                if self._advance_learner_licence_portal(page):
                    continue
                self._dismiss_contactless(page) or self._remove_top_dialog(page)
                continue
            self._apply_saved_answers(page, choice)
            if self._advance_learner_licence_portal(page):
                continue
            page = self._live_page()
            brief = self._page_brief(page)
            if brief.get("protected") or self._asks_for_otp_or_captcha(page) or brief.get("otp"):
                self._apply_saved_answers(page, choice)
                page = self._live_page()
                self._show_handoff(
                    page,
                    brief.get("protected_reason") or "user_handoff_protected_page",
                )
                break
            if not self._try_safe_progression(page):
                break
        page = self._live_page()
        self._apply_saved_answers(page, choice)
        self._advance_learner_licence_portal(page)
        if self._submission_blocked:
            self._show_handoff(page, "network_action_blocked")
        self.url = page.url
        return self._content(page)

    def read_current(self):
        if self._page is None:
            raise RuntimeError("no local page is open")
        page = self._live_page()
        try:
            if page.evaluate("window.__fbSafetyStop || ''") and not self._handoff_required:
                self._show_handoff(page, "form_submit_blocked")
        except Exception:
            pass
        self._reset_report()
        return self._content(page)

    def _read_attachment_choice(self, page):
        try:
            choice = page.evaluate("() => window.__fbAttachmentChoice || null")
        except Exception:
            return None
        return choice if isinstance(choice, dict) else None

    def _clear_attachment_choice(self, page):
        try:
            page.evaluate("() => { window.__fbAttachmentChoice = null }")
        except Exception:
            pass

    def _choice_matches(self, choice, decision, field, profile_id, url):
        if not isinstance(choice, dict):
            return False
        field_id = str(field.get("id") or field.get("name") or "")
        try:
            chosen_profile = int(choice.get("profile_id"))
            chosen_document = int(choice.get("document_id"))
        except (TypeError, ValueError):
            return False
        return (
            chosen_profile == profile_id
            and chosen_document == decision.get("document_id")
            and str(choice.get("field_id") or "") == field_id
            and str(choice.get("url") or "") == str(url or "")
        )

    def _show_attachment_consent(self, page, offer):
        try:
            page.evaluate(
                """(offer) => {
                    let box = document.getElementById("formbharat-attachment-consent");
                    if (!box) {
                        box = document.createElement("div");
                        box.id = "formbharat-attachment-consent";
                        box.style.cssText = "position:fixed;bottom:16px;left:16px;z-index:2147483646;background:#ffffff;color:#111111;padding:12px 14px;border:2px solid #146c43;max-width:380px;font:14px sans-serif;";
                        document.body.appendChild(box);
                    }
                    box.textContent = "";
                    const note = document.createElement("p");
                    note.textContent = offer.message;
                    const button = document.createElement("button");
                    button.id = "formbharat-attachment-allow";
                    button.type = "button";
                    button.textContent = "Allow this document";
                    button.onclick = () => {
                        window.__fbAttachmentChoice = {
                            profile_id: offer.profile_id,
                            document_id: offer.document_id,
                            field_id: offer.field_id,
                            url: offer.url
                        };
                    };
                    box.appendChild(note);
                    box.appendChild(button);
                }""",
                offer,
            )
        except Exception:
            pass

    def _hide_attachment_consent(self, page):
        try:
            page.evaluate(
                """() => {
                    const box = document.getElementById("formbharat-attachment-consent");
                    if (box) box.remove();
                }"""
            )
        except Exception:
            pass

    def _attach_consented_file(self, field, documents, profile_id, session, url):
        from app.form_attachments import plan_attachments

        if not getattr(self, "_attachment_dir", None):
            self._attachment_dir = tempfile.mkdtemp(prefix="fb-live-attach-")
        planned = plan_attachments(
            [field],
            documents,
            self._attachment_dir,
            profile_id=profile_id,
            page_url=url,
            consents=session.attachment_consents,
        )
        self.attach_files(planned)

    def _review_live_files(self, page, file_fields, profile_id, session, show=True):
        """Offer one verified file, then attach only after the page button is pressed."""
        self._pending_offer = None
        if not isinstance(profile_id, int) or isinstance(profile_id, bool) or not file_fields:
            self._hide_attachment_consent(page)
            return []
        from app.form_attachments import attachment_question, review_file_field, saved_documents

        documents = saved_documents(profile_id)
        choice = self._read_attachment_choice(page)
        url = page.url or ""
        questions = []
        shown = False
        for field in file_fields:
            decision = review_file_field(field, documents, profile_id)
            status = decision.get("status")
            if status in {"ignored", "protected"}:
                continue
            consented = (
                status == "offer"
                and session.attachment_consent(url, field, decision.get("document_id"), profile_id)
            )
            if (
                status == "offer"
                and not consented
                and self._choice_matches(choice, decision, field, profile_id, url)
            ):
                session.grant_attachment(url, field, decision.get("document_id"), profile_id)
                self._clear_attachment_choice(page)
                consented = True
            if consented:
                self._attach_consented_file(field, documents, profile_id, session, url)
                continue
            if status == "offer" and not shown:
                if decision.get("user_reviewed") and not decision.get("document_verified"):
                    offer_message = (
                        f'Allow your reviewed document {decision.get("document_id")} '
                        f'for "{field.get("label") or "this file"}" on this page only? '
                        "This review is not government or official verification."
                    )
                else:
                    offer_message = (
                        f'Allow verified document {decision.get("document_id")} '
                        f'for "{field.get("label") or "this file"}" on this page only?'
                    )
                self._pending_offer = {
                    "message": offer_message,
                    "profile_id": profile_id,
                    "document_id": decision.get("document_id"),
                    "field_id": str(field.get("id") or field.get("name") or ""),
                    "url": url,
                }
                if show:
                    self._show_attachment_consent(page, self._pending_offer)
                shown = True
            question = attachment_question(field, decision)
            if question:
                questions.append(question)
        if not shown:
            self._hide_attachment_consent(page)
        return questions

    def _same_page_url(self, left, right):
        """Compare page URLs loosely enough for trailing-slash / about:blank noise."""
        a = str(left or "").strip()
        b = str(right or "").strip()
        if not a or not b:
            return False
        if a == b:
            return True
        return a.rstrip("/") == b.rstrip("/")

    def file_input_readback(self, field_id="", field_name=""):
        """Read the live file input selection. Never returns file bytes."""
        if self._page is None:
            return {"count": 0, "name": "", "size": 0}
        try:
            info = self._page.evaluate(
                """([id, name]) => {
                    const nodes = Array.from(document.querySelectorAll('input[type="file"]'));
                    const index = nodes.findIndex((node) =>
                        (id && node.id === id) || (name && node.getAttribute('name') === name)
                    );
                    if (index < 0) return {count: 0, name: '', size: 0};
                    const node = nodes[index];
                    const file = (node.files && node.files[0]) ? node.files[0] : null;
                    return {
                        count: node.files ? node.files.length : 0,
                        name: file ? String(file.name || '') : '',
                        size: file ? Number(file.size || 0) : 0
                    };
                }""",
                [str(field_id or ""), str(field_name or "")],
            )
        except Exception:
            return {"count": 0, "name": "", "size": 0}
        if not isinstance(info, dict):
            return {"count": 0, "name": "", "size": 0}
        return {
            "count": int(info.get("count") or 0),
            "name": str(info.get("name") or "")[:120],
            "size": int(info.get("size") or 0),
        }

    def attach_files(self, attachments):
        """Place prepared files on ordinary file inputs.

        A capture or crop control is left for the user. This does not
        click, type a password, or submit. Status becomes attached only
        after DOM readback shows a selected file.
        """
        if self._page is None:
            raise RuntimeError("no local page is open")
        if not isinstance(attachments, list):
            raise ValueError("attachments must be a list")
        # After need_answer / handoff pause, _actor may be human. Consented
        # vault files may still be placed — never OTP/CAPTCHA/payment/submit.
        has_consented_ready = any(
            isinstance(item, dict)
            and item.get("status") == "ready"
            and item.get("permission") == "verified_owned_and_consented"
            for item in attachments
        )
        if self._actor != "ai" and not has_consented_ready:
            return []
        previous_actor = self._actor
        if self._actor != "ai" and has_consented_ready:
            self._actor = "ai"
        placed = []
        try:
            placed = self._attach_files_body(attachments)
        finally:
            self._actor = previous_actor
        return placed

    def _attach_files_body(self, attachments):
        placed = []
        for item in attachments:
            if not isinstance(item, dict) or item.get("status") != "ready":
                continue
            current_url = str(getattr(self._page, "url", "") or "")
            prepared = str(item.get("prepared_dir") or "")
            target = str(item.get("path") or "")
            allowed_file = False
            if (
                prepared
                and target
                and self._same_page_url(item.get("page_url"), current_url)
            ):
                try:
                    Path(target).resolve().relative_to(Path(prepared).resolve())
                    allowed_file = True
                except (OSError, ValueError):
                    allowed_file = False
            if item.get("permission") != "verified_owned_and_consented" or not allowed_file:
                item["status"] = "needs_user"
                item["reason"] = "attachment consent is missing or no longer matches this page"
                continue
            info = self._page.evaluate(
                """([id, name]) => {
                    const nodes = Array.from(document.querySelectorAll('input[type="file"]'));
                    const index = nodes.findIndex((node) =>
                        (id && node.id === id) || (name && node.getAttribute('name') === name)
                    );
                    if (index < 0) return null;
                    const node = nodes[index];
                    return {
                        index: index,
                        id: node.id || '',
                        name: node.getAttribute('name') || '',
                        capture: node.getAttribute('capture') || '',
                        type: (node.getAttribute('type') || '').toLowerCase()
                    };
                }""",
                [str(item.get("id") or ""), str(item.get("name") or "")],
            )
            if not info or info.get("type") != "file" or info.get("capture"):
                item["status"] = "needs_user"
                item["reason"] = "site asks the user to choose this file"
                continue
            field_key = str(item.get("field") or item.get("name") or item.get("id") or "")
            control = self._control_info(self._page, field_key)
            if not control:
                # File inputs are often unlabeled for text matching; DOM id/name
                # already located the control above — use that for safety checks.
                control = {
                    "kind": "input",
                    "type": "file",
                    "id": str(info.get("id") or item.get("id") or ""),
                    "name": str(info.get("name") or item.get("name") or ""),
                    "label": field_key,
                }
            control["kind"] = "input"
            control["type"] = "file"
            # Attach must not be blocked by a stale text-fill plan marker.
            self._planned_url = None
            self._planned_marker = None
            allowed, _reason, _ = self._gateway_authorize(
                self._page, "attach", field_key or "file", control
            )
            if not allowed:
                item["status"] = "needs_user"
                item["reason"] = "upload requires user review"
                continue
            ok, _reason = ActionGateway.execute(
                {"action": "attach", "target": field_key or "file"},
                control,
                lambda: (self._page.locator('input[type="file"]').nth(info["index"]).set_input_files(item["path"]) or True),
            )
            if not ok:
                item["status"] = "needs_user"
                item["reason"] = "upload could not be completed safely"
                self._skip(item.get("field") or "file", "user_handoff_action_failed")
                continue
            readback = self.file_input_readback(
                str(item.get("id") or info.get("id") or ""),
                str(item.get("name") or info.get("name") or ""),
            )
            if int(readback.get("count") or 0) < 1:
                item["status"] = "needs_user"
                item["reason"] = "upload readback found no selected file"
                self._skip(item.get("field") or "file", "user_handoff_readback_mismatch")
                continue
            item["status"] = "attached"
            item["readback"] = {
                "count": readback.get("count"),
                "name": readback.get("name") or "",
                "size": readback.get("size") or 0,
            }
            placed.append(item.get("field"))
        return placed

    def apply_filled(self, filled):
        """Write already accepted text values into the open local page.

        Password, file, and submit controls are left unchanged.
        """
        if self._page is None:
            raise RuntimeError("no local page is open")
        if not isinstance(filled, list):
            raise ValueError("filled must be a list")
        if self._actor != "ai":
            return
        script = """([field, value, mode]) => {
                    const nodes = Array.from(document.querySelectorAll("input, textarea, select"));
                    const node = nodes.find((item) => item.id === field || item.getAttribute("name") === field);
                    if (!node || node.tagName === "BUTTON") return false;
                    const type = (node.getAttribute("type") || "").toLowerCase();
                    if (["password", "file", "submit", "button", "reset", "image", "hidden"].includes(type)) return false;
                    const choice = node.tagName === "SELECT" || type === "radio" || type === "checkbox";
                    if (mode === "choice" && !choice) return false;
                    if (mode === "text" && choice) return false;
                    const wanted = String(value || "").replace(/\\s+/g, " ").trim().toLowerCase();
                    const folded = wanted.replace(/(.)\\1+/g, "$1");
                    if (node.tagName === "SELECT") {
                        const options = Array.from(node.options);
                        let option = options.find((item) => item.text.trim().toLowerCase() === wanted || String(item.value || "").trim().toLowerCase() === wanted);
                        if (!option && folded.length >= 4) {
                            const hits = options.filter((item) => {
                                const text = item.text.trim().toLowerCase().replace(/(.)\\1+/g, "$1");
                                return text === folded || text.includes(folded) || folded.includes(text);
                            });
                            option = hits.length === 1 ? hits[0] : null;
                        }
                        if (!option) return false;
                        node.value = option.value;
                        node.dispatchEvent(new Event("input", { bubbles: true }));
                        node.dispatchEvent(new Event("change", { bubbles: true }));
                        return option.text.trim();
                    } else if (type === "radio") {
                        const radios = Array.from(document.querySelectorAll("input[type=radio]")).filter((item) => item.name === node.name);
                        const picked = radios.find((item) => {
                            const label = Array.from(document.querySelectorAll("label")).find((lab) => lab.htmlFor === item.id);
                            const text = ((label && label.innerText) || item.value || "").replace(/\\s+/g, " ").trim().toLowerCase();
                            return text === wanted;
                        });
                        if (!picked) return false;
                        picked.click();
                    } else if (type === "checkbox") {
                        const label = Array.from(document.querySelectorAll("label")).find((item) => item.htmlFor === node.id);
                        const text = ((label && label.innerText) || node.value || "").replace(/\\s+/g, " ").trim().toLowerCase();
                        if (text !== wanted) return false;
                        node.checked = true;
                    } else {
                        node.value = String(value);
                    }
                    node.dispatchEvent(new Event("input", { bubbles: true }));
                    node.dispatchEvent(new Event("change", { bubbles: true }));
                    return true;
                }"""
        observe = """(field) => {
                    const node=Array.from(document.querySelectorAll("input,textarea,select")).find((n)=>n.id===field||n.getAttribute("name")===field);
                    if(!node)return null;
                    if(node.tagName==="SELECT"){const opt=node.options[node.selectedIndex];return opt?opt.text.trim():null;}
                    if((node.type||"").toLowerCase()==="radio"){
                        const selected=Array.from(document.querySelectorAll('input[type=radio]')).find((n)=>n.name===node.name&&n.checked);
                        if(!selected)return null;const label=Array.from(document.querySelectorAll("label")).find((l)=>l.htmlFor===selected.id);
                        return ((label&&label.innerText)||selected.value||"").replace(/\\s+/g," ").trim();
                    }
                    if((node.type||"").toLowerCase()==="checkbox"){
                        const label=Array.from(document.querySelectorAll("label")).find((l)=>l.htmlFor===node.id);
                        return node.checked?((label&&label.innerText)||node.value||"").replace(/\\s+/g," ").trim():null;
                    }
                    return node.value;
                }"""
        # Selects can clear a pincode that was written earlier. Write choices first.
        for mode in ("choice", "text"):
            for item in filled:
                if not isinstance(item, dict) or item.get("value") is None:
                    continue
                field = str(item.get("field") or "")
                if not field:
                    continue
                info = self._control_info(self._page, field)
                is_choice = bool(info and (
                    info.get("kind") == "select"
                    or info.get("type") in {"radio", "checkbox"}
                ))
                if (mode == "choice") != is_choice:
                    continue
                action = "select" if info and info.get("kind") == "select" else ("check" if info and info.get("type") in {"radio", "checkbox"} else "type")
                expected = str(item.get("value"))
                try:
                    current = self._page.evaluate(observe, field)
                except Exception:
                    current = None
                if _same_value(current, expected, fold=is_choice):
                    self._mark_satisfied(field)
                    continue
                allowed, _reason, _ = self._gateway_authorize(self._page, action, field, info)
                if not allowed:
                    continue
                try:
                    wrote = self._page.evaluate(script, [field, expected, mode])
                    observed = self._page.evaluate(observe, field) if wrote else None
                except Exception:
                    wrote = False
                if not wrote:
                    self._skip(field, "user_handoff_ambiguous_control")
                    continue
                if not _same_value(observed, wrote if isinstance(wrote, str) else expected):
                    self._skip(field, "readback_mismatch")
        saved_choice = getattr(self, "_learner_choice", None) or {}
        if saved_choice.get("vehicle"):
            self._choose_vehicle(self._page, str(saved_choice.get("vehicle") or ""))

    def keep_prepared_files(self, directory):
        """Keep temporary upload copies until the local page session closes."""
        if directory:
            self._prepared_dirs.append(directory)

    def close(self):
        import shutil

        prepared = list(self._prepared_dirs)
        self._prepared_dirs = []
        self._drop_browser()
        for directory in prepared:
            shutil.rmtree(directory, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        return False
