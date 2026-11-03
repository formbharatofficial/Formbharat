import queue
import re
import threading


class BrowserCaller:
    """Run Edge work on one thread.

    Waitress serves each click on a different thread. Playwright only
    allows the thread that opened Edge to touch that window.
    """

    def __init__(self):
        self._queue = queue.Queue()
        self._thread = None
        self._lock = threading.Lock()

    def _loop(self):
        while True:
            func, args, kwargs, box = self._queue.get()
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


class Browser:
    """Open a URL in Chromium and return the rendered page HTML.

    This step only reads the page. It does not fill fields, enter
    OTP or CAPTCHA, or submit a form.
    """

    _EDGE_EXECUTABLE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

    def open(self, url):
        if not isinstance(url, str) or not url.strip():
            raise ValueError("url must be a non-empty string")

        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                headless=True,
                executable_path=self._EDGE_EXECUTABLE,
            )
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

    def _browser_alive(self):
        try:
            return (
                self._browser is not None
                and self._page is not None
                and self._browser.is_connected()
                and not self._page.is_closed()
            )
        except Exception:
            return False

    def _drop_browser(self):
        browser = self._browser
        playwright = self._playwright
        self._browser = None
        self._page = None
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
            headless=str(self.url or "").lower().startswith("file:"),
            executable_path=Browser._EDGE_EXECUTABLE,
        )
        self._page = self._browser.new_page()

    def open(self, url):
        from app.rendered_assist import assist_page_url

        self.url = assist_page_url(url)
        wait = "load" if self.url.lower().startswith("file:") else "domcontentloaded"
        last_error = None
        for _ in range(2):
            if not self._browser_alive():
                self._start_browser()
            try:
                self._page.goto(self.url, wait_until=wait, timeout=45000)
                return self._page.content()
            except Exception as error:
                if "playwright" not in type(error).__module__:
                    raise
                last_error = error
                self._drop_browser()
        raise last_error

    def _live_page(self):
        browser = self._browser
        if browser is None:
            return self._page
        found = []
        for context in browser.contexts:
            for page in context.pages:
                if not page.is_closed():
                    found.append(page)
        sarathi = [
            page for page in found
            if "sarathi" in (page.url or "").lower() or "parivahan" in (page.url or "").lower()
        ]
        if sarathi:
            self._page = sarathi[-1]
        elif found:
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

    def _wait_page(self, page):
        try:
            page.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:
            return

    def _click_named(self, page, name):
        try:
            button = page.get_by_role("button", name=name, exact=True)
            if button.count() == 0:
                button = page.locator(
                    f'input[type="submit"][value="{name}"], input[type="button"][value="{name}"]'
                )
            if button.count() == 0:
                return False
            button.first.click(timeout=5000)
            return True
        except Exception:
            return False

    def _choose_in_selects(self, page, wanted, exact):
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

    def _commit_select(self, page, wanted_values, navigate=False):
        """Choose a saved option and run the page's own change handler."""
        needles = []
        for value in wanted_values or []:
            for needle in _district_needles(value):
                if needle.casefold() not in {item.casefold() for item in needles}:
                    needles.append(needle)
        if not needles:
            return ""
        before = page.url or ""
        script = """(needles) => {
            const fold = (value) => String(value || "").replace(/\\s+/g, " ").trim().toLowerCase();
            const selectedText = (select) => {
                const option = select.options[select.selectedIndex];
                return fold(option && option.text);
            };
            for (const needle of needles) {
                const want = fold(needle);
                if (!want || want.startsWith("--")) continue;
                for (const select of document.querySelectorAll("select")) {
                    const option = Array.from(select.options).find((item) => {
                        const text = fold(item.text);
                        return text === want || text.includes(want);
                    });
                    if (!option || fold(option.text).startsWith("--")) continue;
                    if (selectedText(select) === fold(option.text)) return "already";
                    select.value = option.value;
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
                }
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

    def _check_containing(self, page, text):
        try:
            return bool(page.evaluate(
                """(text) => {
                    const needle = String(text || "").toLowerCase();
                    const nodes = Array.from(document.querySelectorAll("label, td, div, span, p"));
                    const node = nodes.find((item) => (item.innerText || "").toLowerCase().includes(needle));
                    if (!node) return false;
                    const input = node.querySelector("input[type=radio], input[type=checkbox]")
                        || (node.closest("td, div, label") || node).querySelector("input[type=radio], input[type=checkbox]");
                    if (!input) return false;
                    input.click();
                    return true;
                }""",
                text,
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
            return bool(page.evaluate(
                """(phrases) => {
                    const match = (text) => phrases.some((item) => String(text || "").toLowerCase().includes(item));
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
        try:
            return bool(page.evaluate(
                """() => {
                    const visible = (item) => {
                        const style = window.getComputedStyle(item);
                        const box = item.getBoundingClientRect();
                        return style.display !== "none"
                            && style.visibility !== "hidden"
                            && box.width > 0
                            && box.height > 0;
                    };
                    const nodes = Array.from(document.querySelectorAll("input, textarea"));
                    return nodes.some((item) => {
                        if (!visible(item)) return false;
                        const text = [
                            item.getAttribute("name"),
                            item.getAttribute("id"),
                            item.getAttribute("placeholder"),
                            item.getAttribute("aria-label")
                        ].join(" ").toLowerCase();
                        return text.includes("otp") || text.includes("captcha");
                    });
                }"""
            ))
        except Exception:
            return False

    def _dismiss_contactless(self, page):
        """Remove the contactless box. Do not press its blue service buttons."""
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
        script = """(name) => {
            const wanted = String(name || "").replace(/\\s+/g, " ").trim().toLowerCase();
            if (!wanted) return false;
            const nodes = Array.from(document.querySelectorAll("a, button, div, span, li, td, p"));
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
            let target = hits[0];
            let node = target;
            while (node && node !== document.body) {
                if (node.getAttribute("href") || node.getAttribute("onclick")) {
                    target = node;
                    break;
                }
                node = node.parentElement;
            }
            target.click();
            return true;
        }"""
        for frame in self._frames(page):
            try:
                if frame.evaluate(script, name):
                    return True
            except Exception:
                continue
        return False

    def _page_brief(self, page, needles=None):
        wanted = [str(item) for item in (needles or []) if str(item or "").strip()]
        script = """(needles) => {
            const clean = (value) => String(value || "").replace(/\\s+/g, " ").trim();
            const visible = (el) => {
                const style = window.getComputedStyle(el);
                const box = el.getBoundingClientRect();
                return style.display !== "none" && style.visibility !== "hidden" && box.width > 8 && box.height > 8;
            };
            const bodyText = clean(document.body ? document.body.innerText : "").slice(0, 1800);
            const marked = Array.from(document.querySelectorAll("[role=dialog], .ui-dialog, .modal, .popup")).filter(visible);
            const titled = Array.from(document.querySelectorAll("body *")).filter((el) =>
                visible(el) && clean(el.innerText).toLowerCase().includes("contactless licence services")
            );
            const controls = [];
            for (const el of Array.from(document.querySelectorAll("a, button, input, select, textarea, [onclick], [role=button], [role=link]"))) {
                if (!visible(el)) continue;
                const type = (el.getAttribute("type") || el.tagName).toLowerCase();
                if (type === "hidden") continue;
                let around = "";
                if (el.id) {
                    const lab = Array.from(document.querySelectorAll("label")).find((item) => item.htmlFor === el.id);
                    if (lab) around = lab.innerText || "";
                }
                const label = clean(el.innerText || el.value || el.getAttribute("aria-label") || el.getAttribute("placeholder") || around).slice(0, 100);
                if (!label) continue;
                const item = {kind: el.tagName.toLowerCase(), type: type, label: label};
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
                if (controls.length >= 40) break;
            }
            const otp = Array.from(document.querySelectorAll("input, textarea")).some((el) => {
                if (!visible(el)) return false;
                const blob = [el.name, el.id, el.getAttribute("placeholder"), el.getAttribute("aria-label")].join(" ").toLowerCase();
                return blob.includes("otp") || blob.includes("captcha");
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
                if len(brief["controls"]) >= 40:
                    break
                brief["controls"].append(item)
        if self._asks_for_otp_or_captcha(page):
            brief["otp"] = True
        return brief

    def _click_dialog_x(self, page):
        script = """() => {
            const visible = (el) => {
                const style = window.getComputedStyle(el);
                const box = el.getBoundingClientRect();
                return style.display !== "none" && style.visibility !== "hidden" && box.width > 0 && box.height > 0;
            };
            const isCloser = (el) => {
                const label = (el.innerText || el.getAttribute("alt") || "").replace(/\\s+/g, " ").trim().toLowerCase();
                const hint = [
                    el.getAttribute("class"), el.id,
                    el.getAttribute("aria-label"), el.getAttribute("title"),
                    el.getAttribute("alt"), el.getAttribute("src")
                ].join(" ").toLowerCase();
                if (hint.includes("learner") || hint.includes("issue of") || label.includes("learner")) return false;
                return hint.includes("close") || hint.includes("closethick") || label === "x" || label === "×" || label === "close";
            };
            const roots = Array.from(document.querySelectorAll("[role=dialog], .ui-dialog, .modal, .popup")).filter(visible);
            let dialog = roots[0] || null;
            if (!dialog) {
                const titled = Array.from(document.querySelectorAll("body *")).filter((el) =>
                    visible(el) && (el.innerText || "").toLowerCase().includes("contactless licence services")
                );
                titled.sort((a, b) => (a.innerText || "").length - (b.innerText || "").length);
                let node = titled[0] || null;
                dialog = node;
                while (node && node.parentElement && node.parentElement !== document.body) {
                    const parent = node.parentElement;
                    if (parent.matches("[role=dialog], .ui-dialog, .modal, .popup") || Array.from(parent.querySelectorAll("button, a, span, img, i")).some(isCloser)) {
                        dialog = parent;
                        break;
                    }
                    node = parent;
                }
            }
            if (!dialog) return false;
            const closer = Array.from(dialog.querySelectorAll("button, a, span, img, i, div")).filter(visible).find(isCloser);
            if (!closer) return false;
            closer.click();
            return true;
        }"""
        for frame in self._frames(page):
            try:
                if frame.evaluate(script):
                    return True
            except Exception:
                continue
        return False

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
        self._click_dialog_x(page)
        if self._page_brief(page).get("dialog"):
            self._remove_top_dialog(page)
        return True

    def _type_labeled(self, page, label, value):
        script = """([label, value]) => {
            const wanted = String(label || "").replace(/\\s+/g, " ").trim().toLowerCase();
            if (!wanted) return false;
            const nodes = Array.from(document.querySelectorAll("input, textarea"));
            const node = nodes.find((el) => {
                const type = (el.getAttribute("type") || "text").toLowerCase();
                if (["hidden", "password", "file", "submit", "button", "radio", "checkbox"].includes(type)) return false;
                const blob = [el.name, el.id, el.getAttribute("placeholder"), el.getAttribute("aria-label")].join(" ");
                let lab = "";
                if (el.id) {
                    const found = Array.from(document.querySelectorAll("label")).find((item) => item.htmlFor === el.id);
                    if (found) lab = found.innerText || "";
                }
                const around = ((el.closest("td, div, p, label") || {}).innerText) || "";
                const text = (blob + " " + lab + " " + around).replace(/\\s+/g, " ").toLowerCase();
                if (text.includes("otp") || text.includes("captcha") || text.includes("password")) return false;
                return text.includes(wanted);
            });
            if (!node) return false;
            node.focus();
            node.value = String(value);
            node.dispatchEvent(new Event("input", {bubbles: true}));
            node.dispatchEvent(new Event("change", {bubbles: true}));
            return true;
        }"""
        for frame in self._frames(page):
            try:
                if frame.evaluate(script, [label, value]):
                    return True
            except Exception:
                continue
        return False

    def _perform_action(self, page, action, profile):
        name = str(action.get("action") or "")
        if name == "close":
            return self._close_dialog(page)
        if name == "click":
            target = str(action.get("target") or "")
            clicked = False
            try:
                with page.expect_navigation(wait_until="domcontentloaded", timeout=5000):
                    clicked = self._click_exact_link(page, target) or self._click_named(page, target)
            except Exception:
                return clicked
            return clicked
        if name == "select":
            value = str(action.get("value") or "")
            return self._commit_select(page, [value], navigate=False) in {"set", "already"}
        if name == "type":
            from app.profile_parts import written_value

            key = str(action.get("profile_key") or "")
            saved = profile if isinstance(profile, dict) else {}
            target = str(action.get("target") or "")
            value = written_value(key, saved.get(key), target)
            if not value:
                return False
            return self._type_labeled(page, target, value)
        return False

    def apply_ai_guide(self, profile=None, learner_choice=None, decide=None):
        """Let Gemini move through the open site, then return the page it stops on.

        Popups are closed. OTP, CAPTCHA, and payment are not touched.
        With no model, a saved learner choice still uses the local walker.
        """
        from app.gemini_operator import next_action

        page = self._live_page()
        if page is None:
            raise RuntimeError("no local page is open")
        chooser = decide or next_action
        choice = learner_choice if isinstance(learner_choice, dict) else {}
        self._learner_choice = choice
        needles = []
        if choice.get("state"):
            needles.append(str(choice.get("state")))
        needles.extend(_district_needles(choice.get("district")))
        seen = {}
        acted = False
        for _ in range(10):
            page = self._live_page()
            if choice.get("state") and "stateselection" in (page.url or "").lower():
                if self._commit_select(page, [choice.get("state")], navigate=True) == "set":
                    acted = True
                    continue
            elif choice:
                self._commit_select(page, _district_needles(choice.get("district")), navigate=False)
                self._choose_vehicle(page, str(choice.get("vehicle") or ""))
            brief = self._page_brief(page, needles)
            marker = (brief.get("url") or "") + "\n" + ("1" if brief.get("dialog") else "0") + "\n" + (brief.get("text") or "")[:300]
            seen[marker] = seen.get(marker, 0) + 1
            if seen[marker] >= 3:
                break
            action = chooser(brief, profile, learner_choice)
            if not isinstance(action, dict) or action.get("action") in (None, "", "stop"):
                break
            if not self._perform_action(page, action, profile):
                break
            acted = True
            self._wait_page(page)
        page = self._live_page()
        try:
            page.wait_for_load_state("domcontentloaded", timeout=8000)
        except Exception:
            pass
        if choice.get("district"):
            self._commit_select(page, _district_needles(choice.get("district")), navigate=False)
        if choice.get("vehicle"):
            self._choose_vehicle(page, str(choice.get("vehicle") or ""))
        text = self._page_text(page)
        stuck_early = "stateselection" in (page.url or "").lower() or "contactless licence services" in text.lower()
        if choice and stuck_early and callable(getattr(self, "apply_learner_choices", None)):
            return self.apply_learner_choices(choice)
        if not acted and choice and callable(getattr(self, "apply_learner_choices", None)):
            return self.apply_learner_choices(choice)
        self.url = page.url
        return page.content()

    def _fill_saved_choices(self, page, state, district, vehicle):
        self._commit_select(page, [state], navigate=False)
        self._commit_select(page, _district_needles(district), navigate=False)
        self._choose_vehicle(page, vehicle)

    def apply_learner_choices(self, choice):
        """Choose the saved state, district, vehicle, and auth on the open site.

        The app moves through the learner pages until the name form, OTP,
        or CAPTCHA. It does not press the name form's final Submit.
        """
        if not isinstance(choice, dict):
            raise ValueError("learner choice must be a dictionary")
        page = self._live_page()
        if page is None:
            raise RuntimeError("no local page is open")
        state = str(choice.get("state") or "")
        district = str(choice.get("district") or "")
        vehicle = str(choice.get("vehicle") or "")
        auth = str(choice.get("auth") or "")
        seen = set()
        repeats = 0
        for _ in range(8):
            page = self._live_page()
            marker = (page.url or "") + "\n" + self._page_text(page)[:500]
            if marker in seen:
                repeats += 1
                if repeats >= 2:
                    break
            else:
                repeats = 0
            seen.add(marker)
            text = self._page_text(page)
            lowered = text.lower()
            self._fill_saved_choices(page, state, district, vehicle)
            if "name of the applicant" in lowered or "ekycotpauth" in (page.url or "").lower():
                break
            if "contactless licence services" in lowered:
                self._dismiss_contactless(page)
                if self._click_exact_link(page, "Apply for Learner Licence"):
                    self._wait_page(page)
                continue
            if self._asks_for_otp_or_captcha(page):
                break
            if "instructions for application submission" in lowered:
                if self._click_named(page, "Continue") or self._click_named(page, "Next"):
                    self._wait_page(page)
                    continue
            if "applicant does not hold" in lowered:
                self._check_containing(page, "Applicant does not hold any Driving")
                try:
                    page.evaluate(
                        """() => {
                            const select = Array.from(document.querySelectorAll("select")).find((item) => {
                                const around = ((item.closest("tr, div, td") || item.parentElement || {}).innerText) || "";
                                return around.toLowerCase().includes("category");
                            });
                            if (!select) return false;
                            const option = Array.from(select.options).find((item) => item.text.trim().toLowerCase() === "general");
                            if (!option) return false;
                            select.value = option.value;
                            select.dispatchEvent(new Event("change", { bubbles: true }));
                            return true;
                        }"""
                    )
                except Exception:
                    pass
                if self._click_named(page, "Submit") or self._click_named(page, "Continue"):
                    self._wait_page(page)
                    continue
            if "submit via aadhaar" in lowered or "sarathi mobile" in lowered:
                needle = "Sarathi Mobile" if auth == "sarathi" else "Aadhaar Authentication"
                self._check_containing(page, needle)
                if self._click_named(page, "Submit") or self._click_named(page, "Continue"):
                    self._wait_page(page)
                    continue
            moved = False
            if "stateselection" in (page.url or "").lower():
                if self._commit_select(page, [state], navigate=True) == "set":
                    continue
                try:
                    link = page.get_by_role("link", name=state, exact=True)
                    if link.count():
                        link.first.click(timeout=5000)
                        self._wait_page(page)
                        moved = True
                except Exception:
                    pass
            if not moved:
                try:
                    link = page.get_by_role("link", name="Apply for Learner Licence")
                    if link.count():
                        link.first.click(timeout=5000)
                        self._wait_page(page)
                        moved = True
                except Exception:
                    pass
            if not moved and (
                self._click_named(page, "Continue") or self._click_named(page, "Next")
            ):
                self._wait_page(page)
                moved = True
            if not moved:
                break
        page = self._live_page()
        self._fill_saved_choices(page, state, district, vehicle)
        self.url = page.url
        return page.content()

    def read_current(self):
        if self._page is None:
            raise RuntimeError("no local page is open")
        return self._live_page().content()

    def attach_files(self, attachments):
        """Place prepared files on ordinary file inputs.

        A capture or crop control is left for the user. This does not
        click, type a password, or submit.
        """
        if self._page is None:
            raise RuntimeError("no local page is open")
        if not isinstance(attachments, list):
            raise ValueError("attachments must be a list")
        placed = []
        for item in attachments:
            if not isinstance(item, dict) or item.get("status") != "ready":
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
            self._page.locator('input[type="file"]').nth(info["index"]).set_input_files(item["path"])
            item["status"] = "attached"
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
                    } else if (type === "radio") {
                        const radios = Array.from(document.querySelectorAll("input[type=radio]")).filter((item) => item.name === node.name);
                        const picked = radios.find((item) => {
                            const label = Array.from(document.querySelectorAll("label")).find((lab) => lab.htmlFor === item.id);
                            const text = ((label && label.innerText) || item.value || "").replace(/\\s+/g, " ").trim().toLowerCase();
                            return text === wanted;
                        });
                        if (!picked) return false;
                        picked.click();
                    } else {
                        node.value = String(value);
                    }
                    node.dispatchEvent(new Event("input", { bubbles: true }));
                    node.dispatchEvent(new Event("change", { bubbles: true }));
                    return true;
                }"""
        # Selects can clear a pincode that was written earlier. Write choices first.
        for mode in ("choice", "text"):
            for item in filled:
                if not isinstance(item, dict) or item.get("value") is None:
                    continue
                field = str(item.get("field") or "")
                if not field:
                    continue
                self._page.evaluate(script, [field, str(item.get("value")), mode])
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
