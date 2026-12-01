"""Site-scoped verified field knowledge.

Mappings are remembered only after a successful DOM readback on that host.
They never propagate to another site. Ambiguous or unverified mappings are
never stored. Values (PII) are never stored — only profile_key hints.
"""

from __future__ import annotations

import re
import time
from urllib.parse import urlsplit


_STORE: dict[str, dict[str, dict]] = {}

_MAX_ENTRIES_PER_SITE = 200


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


def lookup(site_key: str, fingerprint: str):
    """Return a verified mapping for this site only, or None."""
    site = str(site_key or "").strip().casefold()
    fp = str(fingerprint or "").strip()
    if not site or not fp:
        return None
    bucket = _STORE.get(site) or {}
    item = bucket.get(fp)
    if not isinstance(item, dict):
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
    return True


def clear_site(site_key: str = ""):
    """Test helper: clear one site or the whole store."""
    site = str(site_key or "").strip().casefold()
    if not site:
        _STORE.clear()
        return
    _STORE.pop(site, None)


def known_sites():
    """Host keys currently holding verified mappings (no field details)."""
    return sorted(_STORE.keys())
