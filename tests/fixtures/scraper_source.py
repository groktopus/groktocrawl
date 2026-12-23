"""Authorize the loopback peer only in tests that serve an isolated HTML fixture."""

from ipaddress import IPv4Address


def allow_loopback_fixture_peer(monkeypatch):
    from scraper import public_source

    from common.capture_destination import parse_authority

    real_resolve = public_source.resolve_and_validate
    loopback = IPv4Address("127.0.0.1")

    async def resolve_fixture(authority, **kwargs):
        parsed = parse_authority(authority)
        if parsed.literal == loopback and kwargs.get("allow_private_networks"):
            return parsed, [loopback]
        return await real_resolve(authority, **kwargs)

    monkeypatch.setattr(public_source, "resolve_and_validate", resolve_fixture)
