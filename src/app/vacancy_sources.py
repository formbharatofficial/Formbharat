"""Official vacancy source registry.

A matching domain does not verify a notice. Curated, unverified, and
verified stay separate. This module does not fetch a website.
"""

from urllib.parse import urlsplit


TRUST_CURATED = "curated"
TRUST_UNVERIFIED = "unverified"
TRUST_VERIFIED = "verified"
TRUST_STATUSES = (TRUST_UNVERIFIED, TRUST_CURATED, TRUST_VERIFIED)

SOURCES = (
    {
        "source_id": "ssc",
        "source_name": "Staff Selection Commission",
        "official_domain": "ssc.gov.in",
        "official_domains": ("ssc.gov.in",),
        "category": "central",
        "enabled": True,
    },
    {
        "source_id": "rrb",
        "source_name": "Railway Recruitment Boards",
        "official_domain": "rrbapply.gov.in",
        "official_domains": ("rrbapply.gov.in", "rrb.indianrailways.gov.in"),
        "category": "central",
        "enabled": True,
    },
    {
        "source_id": "nta",
        "source_name": "National Testing Agency",
        "official_domain": "nta.ac.in",
        "official_domains": ("nta.ac.in",),
        "category": "central",
        "enabled": True,
    },
    {
        "source_id": "telangana-district",
        "source_name": "Telangana district notices",
        "official_domain": "telangana.gov.in",
        "official_domains": (
            "kamareddy.telangana.gov.in",
            "yadadri.telangana.gov.in",
        ),
        "category": "state",
        "enabled": True,
    },
    {
        "source_id": "unverified-copy",
        "source_name": "Unverified copy",
        "official_domain": "",
        "official_domains": (),
        "category": "third_party",
        "enabled": False,
    },
)


def list_sources():
    """Return the registry. Disabled sources are included and stay unverified."""
    return [dict(item) for item in SOURCES]


def get_source(source_id):
    """Return one source, or None when the id is unknown."""
    wanted = str(source_id or "").strip().lower()
    if not wanted:
        return None
    for item in SOURCES:
        if item["source_id"] == wanted:
            return dict(item)
    return None


def _host(url):
    text = str(url or "").strip()
    if not text:
        return ""
    try:
        return (urlsplit(text).hostname or "").casefold().rstrip(".")
    except ValueError:
        return ""


def host_matches(url, domain):
    """True when the URL host is the domain or a subdomain of it."""
    host = _host(url)
    allowed = str(domain or "").strip().casefold().rstrip(".")
    if not host or not allowed or host in {"localhost", "127.0.0.1"}:
        return False
    return host == allowed or host.endswith("." + allowed)


def source_for_url(url):
    """Find an enabled source whose domain matches. This does not verify a notice."""
    for item in SOURCES:
        if not item.get("enabled"):
            continue
        domains = item.get("official_domains") or ()
        if any(host_matches(url, domain) for domain in domains):
            return dict(item)
    return None


def trust_for_entry(source_id, url, curated=False):
    """Classify a local entry. A model cannot raise this to verified."""
    if curated:
        source = get_source(source_id)
        if source and source.get("enabled") and source_for_url(url) and source_for_url(url)["source_id"] == source["source_id"]:
            return TRUST_CURATED
        return TRUST_UNVERIFIED
    return TRUST_UNVERIFIED


def verification_allowed(source_id, url):
    """True only for an enabled registry source and its own official host."""
    source = get_source(source_id)
    if not source or not source.get("enabled"):
        return False
    domains = source.get("official_domains") or ()
    return any(host_matches(url, domain) for domain in domains)
