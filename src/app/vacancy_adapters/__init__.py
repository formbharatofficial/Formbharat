"""Read-only official vacancy source adapters.

Adapters receive an injected transport. They do not open network connections.
"""

from app.vacancy_adapters.base import OfficialSourceAdapter, TransportFailure
from app.vacancy_adapters.ssc import SscAdapter

__all__ = ["OfficialSourceAdapter", "SscAdapter", "TransportFailure"]
