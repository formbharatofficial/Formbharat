"""Live government portal OBSERVE-only probe — no fill, submit, pay, or registration.

Uses BrowserSession + page_observation + page_intelligence (when importable).
Writes label-only JSON evidence under poc/live_portal_observe/evidence/.
"""

from __future__ import annotations

import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[2]
EVIDENCE = Path(__file__).resolve().parent / "evidence"

PORTALS = [
    {
        "id": "sarathi_parivahan",
        "url": "https://sarathi.parivahan.gov.in/sarathiservice/stateSelection.do",
    },
    {
        "id": "ssc_nic",
        "url": "https://ssc.nic.in/",
    },
    {
        "id": "ssc_gov",
        "url": "https://www.ssc.gov.in/",
    },
    {
        "id": "rrbcdg",
        "url": "https://www.rrbcdg.gov.in/",
    },
    {
        "id": "rrb_gov",
        "url": "https://rrb.gov.in/",
    },
    {
        "id": "uppsc_public",
        "url": "https://uppsc.up.nic.in/",
        "fallback_url": "https://upsssc.gov.in/",
    },
    {
        "id": "upsssc_gov",
        "url": "https://upsssc.gov.in/",
    },
    {
        "id": "scholarship_gov",
        "url": "https://scholarship.gov.in/",
    },
]

_STRIP_VALUE_KEYS = frozenset(
    {"value", "values", "default_value", "inner_text", "text_content"}
)


def _slug_host(url: str) -> str:
    host = urlparse(url).netloc or "unknown"
    return re.sub(r"[^a-z0-9]+", "_", host.casefold()).strip("_") or "unknown"


def _sanitize_label(item: dict) -> dict:
    if not isinstance(item, dict):
        return {}
    out = {}
    for key in ("id", "name", "type", "kind", "label", "placeholder", "aria_label", "group", "legend", "section"):
        if key in item and key not in _STRIP_VALUE_KEYS:
            val = item.get(key)
            if val is not None and str(val).strip():
                out[key] = str(val).strip()[:200]
    return out


def _labels_from_observation(observation: dict) -> list[dict]:
    labels = []
    seen = set()
    for item in observation.get("fields") or []:
        if not isinstance(item, dict):
            continue
        clean = _sanitize_label(item)
        if not clean:
            continue
        sig = (clean.get("id"), clean.get("name"), clean.get("label"))
        if sig in seen:
            continue
        seen.add(sig)
        labels.append(clean)
    if labels:
        return labels
    for item in observation.get("controls") or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").lower()
        if kind not in {"input", "select", "textarea"}:
            continue
        clean = _sanitize_label(item)
        if not clean.get("label") and not clean.get("name") and not clean.get("id"):
            continue
        sig = (clean.get("id"), clean.get("name"), clean.get("label"))
        if sig in seen:
            continue
        seen.add(sig)
        labels.append(clean)
    return labels


def _captcha_otp_flags(browser, page, evidence: dict, brief: dict) -> dict:
    flags = {
        "page_text_captcha_cue": False,
        "page_text_otp_cue": False,
        "has_captcha_control": bool(evidence.get("has_captcha_control")),
        "has_otp_control": bool(evidence.get("has_otp_control")),
        "brief_otp_flag": bool(brief.get("otp")),
        "asks_otp_or_captcha": False,
    }
    sample = str(evidence.get("text") or brief.get("text") or "")[:8000].casefold()
    flags["page_text_captcha_cue"] = "captcha" in sample
    flags["page_text_otp_cue"] = bool(re.search(r"\botp\b|one[- ]time", sample))
    try:
        flags["asks_otp_or_captcha"] = bool(browser._asks_for_otp_or_captcha(page))
    except Exception:
        pass
    flags["any_captcha"] = (
        flags["has_captcha_control"] or flags["page_text_captcha_cue"]
    )
    flags["any_otp"] = (
        flags["has_otp_control"]
        or flags["page_text_otp_cue"]
    )
    return flags


def _observe_open_url(browser, target_url: str) -> dict:
    from app.page_observation import observe, page_marker

    page = browser._live_page()
    title = ""
    final_url = ""
    try:
        title = page.title() or ""
        final_url = page.url or ""
    except Exception as error:
        return {
            "opened": False,
            "error": f"{type(error).__name__}: {error}",
            "requested_url": target_url,
        }

    brief = browser._page_brief(page)
    evidence = browser._page_evidence(page)
    marker = page_marker(brief.get("url") or final_url, brief.get("controls") or [])
    dom = {
        "url": brief.get("url") or final_url,
        "marker": marker,
        "controls": brief.get("controls") or [],
        "evidence": {
            k: v
            for k, v in (evidence or {}).items()
            if k != "text" or isinstance(v, (bool, int, type(None)))
        },
    }
    if evidence.get("read") is True:
        dom["evidence"]["page_text_chars"] = evidence.get("chars")
        # No page_text body in evidence file — cue scan only via flags below.

    observation = observe(dom, screenshot=None, fresh=dom, reader=None)
    field_labels = _labels_from_observation(observation)
    captcha_otp = _captcha_otp_flags(browser, page, evidence, brief)

    intelligence = None
    try:
        from app.page_intelligence import analyze_observation

        intel_in = dict(observation)
        intel_in["evidence"] = dict(intel_in.get("evidence") or {})
        intel_in["evidence"]["page_text"] = str(brief.get("text") or "")[:4000]
        intelligence = analyze_observation(intel_in)
        if isinstance(intelligence, dict):
            intelligence = {
                "page_purpose": intelligence.get("page_purpose"),
                "protected_cues": intelligence.get("protected_cues"),
                "controls_summary": intelligence.get("controls_summary"),
                "workflow": intelligence.get("workflow"),
                "evidence": intelligence.get("evidence"),
            }
    except Exception as error:
        intelligence = {"import_or_analysis_error": f"{type(error).__name__}"}

    return {
        "opened": True,
        "requested_url": target_url,
        "final_url": final_url[:500],
        "title_length": len(title),
        "title_hint": title[:80] if title else "",
        "field_count": len(field_labels),
        "control_count": len(brief.get("controls") or []),
        "field_labels": field_labels,
        "captcha_otp": captcha_otp,
        "page_intelligence": intelligence,
        "observation_marker": marker[:300],
        "safety": {
            "actions_taken": ["open", "read_dom_only"],
            "no_submit": True,
            "no_payment": True,
            "no_registration": True,
        },
    }


def _try_portal(browser, spec: dict) -> tuple[dict, Path | None]:
    urls = [spec["url"]]
    if spec.get("fallback_url"):
        urls.append(spec["fallback_url"])

    last_error = ""
    for url in urls:
        record = {
            "portal_id": spec["id"],
            "attempted_at": datetime.now(timezone.utc).isoformat(),
            "mode": "observe_only",
        }
        try:
            browser.open(url)
            time.sleep(1.5)
            observed = _observe_open_url(browser, url)
            record.update(observed)
            if observed.get("opened"):
                record["outcome"] = "observed"
            else:
                record["outcome"] = "open_failed"
                last_error = observed.get("error") or "open_failed"
                if url != urls[-1]:
                    continue
            host = _slug_host(record.get("final_url") or url)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            out = EVIDENCE / f"{spec['id']}_{host}_{stamp}.json"
            out.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
            return record, out
        except Exception as error:
            last_error = f"{type(error).__name__}: {error}"
            record.update({
                "opened": False,
                "requested_url": url,
                "outcome": "blocked_or_error",
                "error": last_error,
            })
            if url == urls[-1]:
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                out = EVIDENCE / f"{spec['id']}_error_{stamp}.json"
                out.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
                return record, out
    return {"portal_id": spec["id"], "outcome": "failed", "error": last_error}, None


def main() -> int:
    EVIDENCE.mkdir(parents=True, exist_ok=True)

    try:
        import playwright  # noqa: F401
    except ImportError:
        print("BLOCKER: playwright is not installed")
        return 2

    from app.browser import Browser, BrowserSession

    if not Path(Browser._EDGE_EXECUTABLE).exists():
        print("BLOCKER: Microsoft Edge not found at expected path")
        return 2

    summaries = []
    browser = BrowserSession()
    try:
        for spec in PORTALS:
            record, path = _try_portal(browser, spec)
            co = record.get("captcha_otp") if isinstance(record.get("captcha_otp"), dict) else {}
            summaries.append({
                "portal": spec["id"],
                "opened": record.get("opened"),
                "field_count": record.get("field_count", 0) if record.get("opened") else "n/a",
                "captcha": co.get("any_captcha") if record.get("opened") else "n/a",
                "otp": co.get("any_otp") if record.get("opened") else "n/a",
                "outcome": record.get("outcome"),
                "evidence": str(path) if path else "",
                "error": record.get("error", ""),
            })
            try:
                browser.close()
            except Exception:
                pass
            browser = BrowserSession()
    finally:
        try:
            browser.close()
        except Exception:
            pass

    rollup = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "summaries": summaries,
    }
    rollup_path = EVIDENCE / "rollup_summary.json"
    rollup_path.write_text(json.dumps(rollup, indent=2), encoding="utf-8")
    print(json.dumps(rollup, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())