"""Site-scoped verified field knowledge.

Mappings are remembered only after a successful DOM readback on that host.
They never propagate to another site. Ambiguous or unverified mappings are
never stored. Values (PII) are never stored — only profile_key hints.

Optional disk persistence stores the same non-PII map under the document
storage directory so process restarts can reuse verified fingerprints.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit


_STORE: dict[str, dict[str, dict]] = {}
_LOCK = threading.RLock()
_LOADED = False

_MAX_ENTRIES_PER_SITE = 200
_STORE_FILENAME = "site_knowledge_v1.json"
# Visible control text only. A navigation memory never stores a typed value.
_NAV_BLOCKED = re.compile(
    r"captcha|one[- ]?time|\botp\b|password|passcode|\bcvv\b|"
    r"payment|pay now|pay fee|\bupi\b|\bpay\b|"
    r"declar|hereby|\bconsent\b|\bagree\b|"
    r"\bsubmit\b|\bfinal\b",
    re.IGNORECASE,
)


def site_key_from_url(url: str) -> str:
    """Normalize a page URL to a host-scoped key. file: pages stay isolated."""
    text = str(url or "").strip()
    if not text:
        return ""
    parts = urlsplit(text)
    if parts.scheme == "file":
        # Keep file fixtures isolated from each other by path basename only.
        path = (parts.path or "").replace("\\", "/")
        name = path.rsplit("/", 1)[-1].casefold()
        return f"file:{name}" if name else "file:local"
    host = (parts.netloc or "").casefold()
    if not host:
        return ""
    # Drop default ports for stable keys.
    if host.endswith(":80") or host.endswith(":443"):
        host = host.rsplit(":", 1)[0]
    return host


def field_fingerprint(field) -> str:
    """Stable non-PII fingerprint for one control on a site."""
    if not isinstance(field, dict):
        return ""
    parts = []
    for key in ("id", "name", "type", "kind"):
        raw = re.sub(r"[^a-z0-9_\-]", "", str(field.get(key) or "").casefold())
        if raw:
            parts.append(f"{key}:{raw}")
    label = " ".join(str(field.get("label") or "").split()).casefold()
    # Keep short label tokens only — never free-text values.
    if label and len(label) <= 80:
        label = re.sub(r"[^a-z0-9\s]", "", label)
        label = " ".join(label.split())
        if label:
            parts.append(f"label:{label}")
    return "|".join(parts)


def _storage_path() -> Path | None:
    raw = (os.environ.get("FORMBHARAT_STORAGE_DIR") or "").strip()
    if raw:
        return Path(raw) / _STORE_FILENAME
    # Dev fallback next to repo documents/ — still outside git when documents/ ignored.
    try:
        from app.document_vault import STORAGE_DIR

        return Path(STORAGE_DIR) / _STORE_FILENAME
    except Exception:
        return None


def navigation_target_blocked(text):
    """True when a visible control is payment, submit, captcha, OTP, or consent."""
    return bool(_NAV_BLOCKED.search(" ".join(str(text or "").split())))


def _sanitize_bucket(bucket):
    clean = {}
    if not isinstance(bucket, dict):
        return clean
    for fp, item in bucket.items():
        if not isinstance(item, dict):
            continue
        if str(item.get("kind") or "") == "navigation":
            target = " ".join(str(item.get("target") or "").split())[:120]
            if not target or not item.get("verified") or navigation_target_blocked(target):
                continue
            clean[str(fp)] = {
                "kind": "navigation",
                "target": target,
                "verified": True,
                "remembered_at": float(item.get("remembered_at") or time.time()),
            }
            continue
        key = str(item.get("profile_key") or "").strip()
        if not key or key in {"otp", "captcha", "password", "payment", "consent"}:
            continue
        if not item.get("verified"):
            continue
        conf = str(item.get("confidence") or "medium").casefold()
        if conf not in {"high", "medium"}:
            conf = "medium"
        clean[str(fp)] = {
            "profile_key": key,
            "confidence": conf,
            "verified": True,
            "remembered_at": float(item.get("remembered_at") or time.time()),
        }
    return clean


def _ensure_loaded():
    global _LOADED
    with _LOCK:
        if _LOADED:
            return
        _LOADED = True
        path = _storage_path()
        if path is None or not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            return
        if not isinstance(data, dict):
            return
        for site, bucket in data.items():
            site_key = str(site or "").strip().casefold()
            if not site_key:
                continue
            cleaned = _sanitize_bucket(bucket)
            if cleaned:
                _STORE[site_key] = cleaned


def _persist():
    path = _storage_path()
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {site: _sanitize_bucket(bucket) for site, bucket in _STORE.items()}
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=0), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        return


def lookup(site_key: str, fingerprint: str):
    """Return a verified mapping for this site only, or None."""
    _ensure_loaded()
    site = str(site_key or "").strip().casefold()
    fp = str(fingerprint or "").strip()
    if not site or not fp:
        return None
    with _LOCK:
        bucket = _STORE.get(site) or {}
        item = bucket.get(fp)
    if not isinstance(item, dict):
        return None
    if str(item.get("kind") or "") == "navigation":
        return None
    if not item.get("verified"):
        return None
    key = str(item.get("profile_key") or "").strip()
    if not key:
        return None
    return {
        "profile_key": key,
        "confidence": str(item.get("confidence") or "medium"),
        "verified": True,
        "site_key": site,
        # Never include values.
    }


def remember(
    site_key: str,
    fingerprint: str,
    profile_key: str,
    *,
    readback_ok: bool = False,
    confidence: str = "medium",
):
    """Store a mapping only after successful readback on this site.

    Returns True when stored. Cross-site copies are impossible by design:
    callers must pass the observing page's site_key.
    """
    if not readback_ok:
        return False
    _ensure_loaded()
    site = str(site_key or "").strip().casefold()
    fp = str(fingerprint or "").strip()
    key = str(profile_key or "").strip()
    if not site or not fp or not key:
        return False
    if key in {"otp", "captcha", "password", "payment", "consent"}:
        return False
    conf = str(confidence or "medium").casefold()
    if conf not in {"high", "medium"}:
        conf = "medium"
    with _LOCK:
        bucket = _STORE.setdefault(site, {})
        if fp not in bucket and len(bucket) >= _MAX_ENTRIES_PER_SITE:
            # Drop oldest by remembered_at.
            oldest = sorted(bucket.items(), key=lambda kv: kv[1].get("remembered_at") or 0)
            for drop_fp, _ in oldest[: max(1, len(oldest) // 10)]:
                bucket.pop(drop_fp, None)
        bucket[fp] = {
            "profile_key": key,
            "confidence": conf,
            "verified": True,
            "remembered_at": time.time(),
        }
        _persist()
    return True


def lookup_navigation(site_key: str, fingerprint: str):
    """Return a confirmed navigation choice for this host, or None.

    The target is visible control text. Values typed by a person are never stored.
    """
    _ensure_loaded()
    site = str(site_key or "").strip().casefold()
    fp = str(fingerprint or "").strip()
    if not site or not fp:
        return None
    with _LOCK:
        item = (_STORE.get(site) or {}).get(fp)
    if not isinstance(item, dict) or str(item.get("kind") or "") != "navigation":
        return None
    if not item.get("verified"):
        return None
    target = " ".join(str(item.get("target") or "").split())
    if not target or navigation_target_blocked(target):
        return None
    return {"target": target, "verified": True, "site_key": site}


def remember_navigation(site_key: str, fingerprint: str, target: str, *, confirmed: bool = False):
    """Remember a navigation choice only after the page actually advanced.

    ``confirmed`` is the readback: the URL changed, a dialog closed, or the
    visible choices changed. A click that did nothing is not stored.
    """
    if not confirmed:
        return False
    _ensure_loaded()
    site = str(site_key or "").strip().casefold()
    fp = str(fingerprint or "").strip()
    label = " ".join(str(target or "").split())[:120]
    if not site or not fp or not label or navigation_target_blocked(label):
        return False
    with _LOCK:
        bucket = _STORE.setdefault(site, {})
        if fp not in bucket and len(bucket) >= _MAX_ENTRIES_PER_SITE:
            oldest = sorted(bucket.items(), key=lambda kv: kv[1].get("remembered_at") or 0)
            for drop_fp, _ in oldest[: max(1, len(oldest) // 10)]:
                bucket.pop(drop_fp, None)
        bucket[fp] = {
            "kind": "navigation",
            "target": label,
            "verified": True,
            "remembered_at": time.time(),
        }
        _persist()
    return True


def clear_site(site_key: str = ""):
    """Test helper: clear one site or the whole store."""
    global _LOADED
    _ensure_loaded()
    site = str(site_key or "").strip().casefold()
    with _LOCK:
        if not site:
            _STORE.clear()
            _LOADED = True
        else:
            _STORE.pop(site, None)
        path = _storage_path()
        if path is not None and path.is_file() and not site:
            try:
                path.unlink()
            except OSError:
                pass
        elif site:
            _persist()


def known_sites():
    """Host keys currently holding verified mappings (no field details)."""
    _ensure_loaded()
    with _LOCK:
        return sorted(_STORE.keys())
