"""Reusable trust settings for private portal requests with isolated clients."""

import os
import ssl
from functools import cache

import httpx


@cache
def _default_trust() -> ssl.SSLContext:
    # Only the default trust bundle is process-scoped. Never share HTTP
    # sessions, credentials, cookies or mutable per-request search budgets.
    return httpx.create_ssl_context(trust_env=False)


def portal_trust(*, trust_env: bool) -> ssl.SSLContext:
    if trust_env and (os.getenv("SSL_CERT_FILE") or os.getenv("SSL_CERT_DIR")):
        return httpx.create_ssl_context(trust_env=True)
    return _default_trust()
