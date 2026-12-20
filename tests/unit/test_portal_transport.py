"""Reuse default trust roots without freezing operator overrides."""

import ssl

import httpx
import pytest

from common.portal_transport import portal_trust


def test_default_portal_trust_is_verified_and_respects_custom_roots(monkeypatch):
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    default = portal_trust(trust_env=False)
    assert portal_trust(trust_env=True) is default
    assert default.check_hostname and default.verify_mode == ssl.CERT_REQUIRED
    assert default.get_ca_certs()
    monkeypatch.setenv("SSL_CERT_FILE", "/does-not-exist/invalid-ca.pem")
    with pytest.raises(FileNotFoundError):
        portal_trust(trust_env=True)
    assert portal_trust(trust_env=False) is default


@pytest.mark.asyncio
async def test_independent_portal_clients_keep_cookies_private():
    trust = portal_trust(trust_env=False)
    async with (
        httpx.AsyncClient(verify=trust, trust_env=False) as first,
        httpx.AsyncClient(verify=trust, trust_env=False) as second,
    ):
        first.cookies.set("session", "first-owner")
        assert not second.cookies
