"""Shared rules for official vacancy adapters.

A future board adapter uses the same transport and registry checks.
This module does not fetch a website.
"""

from app.vacancy_sources import get_source, host_matches


class TransportFailure(Exception):
    """The injected transport could not retrieve a document."""


class OfficialSourceAdapter:
    """Read-only adapter. Subclasses parse one registered source."""

    source_id = ""

    def __init__(self, transport):
        if transport is None or not callable(getattr(transport, "fetch", None)):
            raise ValueError("adapter requires an injected transport")
        source = get_source(self.source_id)
        if not source or not source.get("enabled"):
            raise ValueError("source is not an enabled registry source")
        self.transport = transport
        self.source = source

    def accepted_url(self, url):
        """True only for this source's registered domains."""
        domains = self.source.get("official_domains") or ()
        return any(host_matches(url, domain) for domain in domains)

    def retrieve(self, url, retrieved_at=""):
        raise NotImplementedError
