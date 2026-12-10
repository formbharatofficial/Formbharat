"""One filler for every site.

The model sees labels and option lists. Python writes saved profile values,
waits for dependent lists, and remembers a mapping only after readback.
Captcha, OTP, declaration, Submit, payment, and organ-donation choices stay
with the person no matter what the model says.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

from app.model_client import redact_outbound
from app.profile import PROFILE_FIELDS
from app.profile_parts import format_dob, name_parts, written_value
from app.safety_controller import _append_diag_jsonl, sanitize_diagnostic_url
from app.site_knowledge import field_fingerprint, lookup, remember, site_key_from_url


_MAX_ROUNDS = 4
_PERSON = "person"
_NAME_KEYS = {"name", "father_name", "mother_name", "guardian_name"}
_HUMAN = re.compile(
    r"captcha|one[- ]?time|\botp\b|password|passcode|\bcvv\b|"
    r"payment|pay now|pay fee|\bupi\b|"
    r"declar|hereby|\bconsent\b|\bagree\b|"
    r"organ.{0,12}donat|"
    r"\bsubmit\b|\bfinal submit\b",
    re.IGNORECASE,
)
_PLACEHOLDER = re.compile(r"^(select|choose|please)\b", re.IGNORECASE)


def filler_model_name():
    """The fill model from the laptop env, when one is set."""
    return os.environ.get("FORMBHARAT_GEMINI_FILLER", "").strip()


def planner_model_name():
    """The planner model from the laptop env, when one is set."""
    return os.environ.get("FORMBHARAT_GEMINI_PLANNER", "").strip()


def page_cache_key(url):
    """Host plus the page name. Mappings do not cross pages or sites."""
    host = site_key_from_url(url)
    path = (urlsplit(str(url or "")).path or "/").replace("\\", "/")
    name = path.rsplit("/", 1)[-1].casefold() or path.casefold()
    if not host:
        return ""
    return f"{host}|{name}"


def _label_piece(field):
    """First, middle, or last, from the visible label only."""
    label = " ".join(str((field or {}).get("label") or "").split()).casefold()
    if re.search(r"\b(first|given)\b", label):
        return "first"
    if re.search(r"\bmiddle\b", label):
        return "middle"
    if re.search(r"\b(last|surname|family)\b", label):
        return "last"
    return ""


def _human_field(field):
    blob = " ".join(
        str((field or {}).get(key) or "")
        for key in ("label", "id", "name", "placeholder", "aria_label", "legend", "group", "section", "type")
    )
    return bool(_HUMAN.search(blob))


def _empty(field):
    if str((field or {}).get("type") or "").lower() in {"checkbox", "radio"}:
        return not (field or {}).get("checked")
    shown = " ".join(str((field or {}).get("value") or "").split())
    if not shown:
        return True
    return bool(_PLACEHOLDER.match(shown))


def _stable_fingerprint(field):
    """Id and the caption before the option list. Loaded options must not change the key."""
    copy = dict(field or {})
    label = " ".join(str(copy.get("label") or "").split())
    label = re.split(r"\b(?:select|choose|please)\b|=>|>>", label, maxsplit=1, flags=re.IGNORECASE)[0]
    copy["label"] = " ".join(label.split())
    return field_fingerprint(copy)


def _option_labels(field):
    labels = []
    for option in (field or {}).get("options") or []:
        if isinstance(option, dict):
            text = str(option.get("label") or option.get("value") or "").strip()
        else:
            text = str(option or "").strip()
        if text and text not in labels:
            labels.append(text)
    return labels


def _profile_tokens(profile):
    """Name, address, email, phone, and date strings to strip from labels."""
    saved = profile if isinstance(profile, dict) else {}
    tokens = []
    for key in ("name", "father_name", "mother_name", "guardian_name", "address", "email", "mobile", "dob"):
        text = " ".join(str(saved.get(key) or "").split())
        if len(text) >= 3:
            tokens.append(text)
        if key in {"name", "father_name", "mother_name", "guardian_name"}:
            for part in name_parts(text).values():
                if part and len(part) >= 3 and part not in tokens:
                    tokens.append(part)
        if key == "address":
            for part in re.split(r"[,;\n|]+", text):
                piece = part.strip(" -")
                if len(piece) >= 4 and any(ch.isdigit() for ch in piece) and piece not in tokens:
                    tokens.append(piece)
    tokens.sort(key=len, reverse=True)
    return tokens


def _redact_text(text, profile):
    cleaned = str(text or "")
    for token in _profile_tokens(profile):
        cleaned = re.sub(re.escape(token), "[redacted]", cleaned, flags=re.IGNORECASE)
    return redact_outbound(cleaned)


def _public_card(field, profile):
    """Label, kind, and options. Never the typed value."""
    ref = str(field.get("id") or field.get("name") or field.get("label") or "").strip()
    options = []
    for label in _option_labels(field):
        if _PLACEHOLDER.match(label):
            continue
        options.append(_redact_text(label, profile)[:80])
        if len(options) >= 40:
            break
    card = {
        "ref": _redact_text(ref, profile)[:80],
        "label": _redact_text(field.get("label") or "", profile)[:80],
        "kind": str(field.get("kind") or field.get("type") or "")[:20],
        "empty": True,
    }
    placeholder = _redact_text(field.get("placeholder") or field.get("pattern") or "", profile)[:40]
    if placeholder:
        card["placeholder"] = placeholder
    if options:
        card["options"] = options
    return card


def _allowed_keys(profile):
    saved = profile if isinstance(profile, dict) else {}
    keys = []
    for key in list(PROFILE_FIELDS) + [item for item in saved if item not in PROFILE_FIELDS]:
        if key in {"otp", "captcha", "password", "payment", "consent"}:
            continue
        if " ".join(str(saved.get(key) or "").split()):
            keys.append(str(key))
    return keys


def _mapping_prompt(cards, keys):
    return (
        "Map each empty form field to one profile key, or to \"person\" when a "
        "person must fill it. Reply with a JSON array of {\"ref\",\"profile_key\"}. "
        "Use only a key from the allowed list, or person. "
        "Captcha, OTP, declaration, consent, organ donation, Submit, and payment "
        "are person. Do not invent values. Do not repeat any personal data.\n"
        "Fields:\n"
        + json.dumps(cards, ensure_ascii=False)
        + "\nAllowed keys:\n"
        + json.dumps(keys, ensure_ascii=False)
    )


def _parse_mappings(text):
    raw = str(text or "").strip()
    start = raw.find("[")
    end = raw.rfind("]")
    if start < 0 or end < start:
        return []
    try:
        parsed = json.loads(raw[start:end + 1])
    except json.JSONDecodeError:
        return []
    return parsed if isinstance(parsed, list) else []


def _ask_model(provider, prompt, usage):
    model = filler_model_name() or None
    try:
        text = provider.complete(prompt, model=model, timeout=25)
    except TypeError:
        text = provider.complete(prompt, timeout=25)
    if isinstance(usage, dict):
        usage["model_calls"] = int(usage.get("model_calls") or 0) + 1
    return text


def _value_for(key, profile, field):
    raw = (profile or {}).get(key)
    if key == "dob":
        hint = {
            "label": field.get("label") or "",
            "placeholder": " ".join(
                str(field.get(item) or "") for item in ("placeholder", "pattern")
            ),
            "type": field.get("type") or "",
        }
        return format_dob(raw, hint)
    if key in _NAME_KEYS:
        piece = _label_piece(field)
        if piece:
            return name_parts(raw).get(piece) or ""
        return " ".join(str(raw or "").split())
    return written_value(key, raw, field)


def _matched_option(field, value):
    from app.form_workflow import _unique_option_label

    labels = _option_labels(field)
    if not labels:
        return ""
    return _unique_option_label(value, labels)


def _observe(browser):
    from app.page_observation import observe, page_marker

    page = browser._live_page()
    if page is None:
        return None, None
    brief = browser._page_brief(page)
    evidence = {}
    if callable(getattr(browser, "_page_evidence", None)):
        try:
            evidence = browser._page_evidence(page) or {}
        except Exception:
            evidence = {}
    controls = brief.get("controls") or []
    url = brief.get("url") or getattr(page, "url", "") or ""
    observation = observe(
        {
            "url": url,
            "marker": page_marker(url, controls),
            "controls": controls,
            "evidence": evidence,
        }
    )
    return page, observation


def _transfer(page, field):
    """Move the chosen option with a => button. Never a submit button."""
    identity = str(field.get("id") or "").strip()
    name = str(field.get("name") or "").strip()
    if page is None or (not identity and not name):
        return False
    try:
        return bool(page.evaluate(
            """([id, name]) => {
                let el = id ? document.getElementById(id) : null;
                if (!el && name) el = document.querySelector('select[name="' + name.replace(/"/g, '') + '"]');
                if (!el) return false;
                const root = el.closest("label, td, fieldset, li, div") || el.parentElement || document.body;
                const buttons = Array.from(root.querySelectorAll("button, input[type='button']"));
                const mover = buttons.find((node) => {
                    const type = (node.getAttribute("type") || node.type || "").toLowerCase();
                    if (type === "submit" || type === "reset") return false;
                    const text = String(node.value || node.textContent || "").replace(/\\s+/g, " ").trim();
                    return text === "=>" || text === ">>" || text === "»";
                });
                if (!mover) return false;
                mover.click();
                return true;
            }""",
            [identity, name],
        ))
    except Exception:
        return False


def _read_back(browser, page, field, expected):
    observed = ""
    if callable(getattr(browser, "_read_control_value", None)):
        try:
            observed = str(browser._read_control_value(page, field) or "")
        except Exception:
            observed = ""
    want = " ".join(str(expected or "").split()).casefold()
    got = " ".join(observed.split()).casefold()
    if want and (got == want or want in got or got in want):
        return True
    identity = str(field.get("id") or "")
    if not identity or page is None:
        return False
    try:
        sibling = page.evaluate(
            """(id) => {
                const el = document.getElementById(id);
                if (!el) return "";
                const root = el.closest("label, td, fieldset, div") || el.parentElement;
                if (!root) return "";
                return Array.from(root.querySelectorAll("select")).map((node) => {
                    const option = node.options[node.selectedIndex];
                    return option ? option.text : "";
                }).join(" ");
            }""",
            identity,
        )
    except Exception:
        sibling = ""
    folded = " ".join(str(sibling or "").split()).casefold()
    return bool(want and want in folded)


def _log_calls(url, calls, cached, filled):
    try:
        _append_diag_jsonl("model_calls.jsonl", {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "page": sanitize_diagnostic_url(url)[:180],
            "model_calls": int(calls),
            "cached_fields": int(cached),
            "filled_fields": int(filled),
        })
    except Exception:
        return


def fill_visible_page(browser, provider, profile, observation=None, usage=None):
    """Read, map, write, and re-read. Returns counts and what was verified.

    ``model_calls`` is the number of mapping requests for this page. A page
    whose fields are already cached makes none.
    """
    profile = profile if isinstance(profile, dict) else {}
    keys = _allowed_keys(profile)
    decided = {}
    counted = set()
    calls = 0
    cached = 0
    verified = []
    prompts = []
    url = str((observation or {}).get("url") or getattr(browser, "url", "") or "")
    site = page_cache_key(url)
    provider_ok = bool(provider is not None and getattr(provider, "available", lambda: False)())

    def _apply(page, plan):
        wrote = 0
        for field, key, fp in plan:
            if key == _PERSON or _human_field(field):
                continue
            value = _value_for(key, profile, field)
            if not value:
                continue
            kind = str(field.get("kind") or "").lower()
            if kind == "select" or str(field.get("type") or "").lower() == "select":
                chosen = _matched_option(field, value)
                if not chosen:
                    continue
                value = chosen
            if not callable(getattr(browser, "_write_control_value", None)):
                continue
            try:
                ok = bool(browser._write_control_value(page, field, value, profile_key=key))
            except Exception:
                ok = False
            if not ok:
                continue
            if kind == "select":
                _transfer(page, field)
            wrote += 1
            if _read_back(browser, page, field, value):
                verified.append({"id": field.get("id") or "", "profile_key": key})
                if site:
                    remember(site, fp, key, readback_ok=True, confidence="high")
        return wrote

    for _round in range(_MAX_ROUNDS):
        page, fresh = _observe(browser)
        if page is None or not isinstance(fresh, dict):
            break
        url = str(fresh.get("url") or url)
        site = page_cache_key(url) or site
        fields = [item for item in (fresh.get("fields") or []) if isinstance(item, dict)]
        need = []
        plan = []
        for field in fields:
            if _human_field(field) or not _empty(field):
                continue
            fp = _stable_fingerprint(field)
            if not fp:
                continue
            if fp in decided:
                if decided[fp] != _PERSON:
                    plan.append((field, decided[fp], fp))
                continue
            hit = lookup(site, fp) if site else None
            if hit and hit.get("profile_key"):
                decided[fp] = hit["profile_key"]
                if fp not in counted:
                    counted.add(fp)
                    cached += 1
                if hit["profile_key"] != _PERSON:
                    plan.append((field, hit["profile_key"], fp))
                continue
            need.append((field, fp))
        # Use what this site already learned before asking the model again.
        if plan and _apply(page, plan):
            try:
                page.wait_for_timeout(350)
            except Exception:
                pass
            continue
        if not need or not provider_ok:
            break
        cards = [_public_card(field, profile) for field, _fp in need]
        prompt = _mapping_prompt(cards, keys)
        prompts.append(prompt)
        try:
            text = _ask_model(provider, prompt, usage)
        except Exception:
            text = ""
        calls += 1
        by_ref = {}
        for item in _parse_mappings(text):
            if not isinstance(item, dict):
                continue
            ref = str(item.get("ref") or "").strip().casefold()
            key = str(item.get("profile_key") or "").strip()
            if ref and key:
                by_ref[ref] = key
        fresh_plan = []
        for field, fp in need:
            ref = str(field.get("id") or field.get("name") or field.get("label") or "").strip().casefold()
            label = str(field.get("label") or "").strip().casefold()
            stable = _stable_fingerprint(field)
            label_key = ""
            if stable:
                label_key = stable.split("label:", 1)[-1] if "label:" in stable else ""
            key = by_ref.get(ref) or by_ref.get(label) or by_ref.get(label_key) or ""
            if not key or key == _PERSON or key not in keys:
                decided[fp] = _PERSON
                continue
            decided[fp] = key
            fresh_plan.append((field, key, fp))
        if not _apply(page, fresh_plan):
            break
        try:
            page.wait_for_timeout(350)
        except Exception:
            pass

    human_left = False
    _page, last = _observe(browser)
    for field in (last or {}).get("fields") or []:
        if isinstance(field, dict) and _human_field(field) and _empty(field):
            human_left = True
            break
    _log_calls(url, calls, cached, len(verified))
    return {
        "model_calls": calls,
        "cached_fields": cached,
        "verified": verified,
        "prompts": prompts,
        "handoff": human_left,
        "url": url,
    }
