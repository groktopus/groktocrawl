"""HTTP and rendering contracts for the NVD and CVE Program adapters."""

import httpx
import pytest
from scraper.adapters import cveorg, nvd
from scraper.adapters.base import AdapterContext

CVE_ID = "CVE-2099-12345"
DESCRIPTION = "Synthetic advisory for the scraper fixture."


@pytest.mark.parametrize(
    "url", [f"https://nvd.nist.gov/vuln/detail/{CVE_ID}", f"cve:{CVE_ID}"]
)
async def test_nvd_format_from_structured_api(monkeypatch, url):
    requests = []

    def handle(request):
        requests.append(request.url)
        return httpx.Response(
            200,
            json={
                "vulnerabilities": [
                    {
                        "cve": {
                            "id": CVE_ID,
                            "descriptions": [{"lang": "en", "value": DESCRIPTION}],
                        }
                    }
                ]
            },
        )

    transport = httpx.MockTransport(handle)
    monkeypatch.setattr(
        nvd,
        "source_httpx_client",
        lambda **kwargs: httpx.AsyncClient(transport=transport, **kwargs),
    )
    monkeypatch.setattr(
        nvd,
        "_public_limiter",
        nvd._InMemoryRateLimiter(nvd.PUBLIC_RATE_LIMIT, nvd.PUBLIC_RATE_WINDOW),
    )
    adapter = nvd.NVDAdapter()
    assert await adapter.can_handle(url)
    result = await adapter.scrape(url, AdapterContext())

    assert requests == [httpx.URL(nvd.NVD_API_BASE, params={"cveId": CVE_ID})]
    assert result.success
    assert result.source == "nvd-api"
    assert result.metadata["cve_id"] == CVE_ID
    assert DESCRIPTION in result.markdown


async def test_cve_program_format_from_structured_api(monkeypatch):
    requests = []

    def handle(request):
        requests.append(request.url)
        return httpx.Response(
            200,
            json={
                "cveMetadata": {"cveId": CVE_ID, "state": "PUBLISHED"},
                "containers": {
                    "cna": {"descriptions": [{"lang": "en", "value": DESCRIPTION}]}
                },
            },
        )

    transport = httpx.MockTransport(handle)
    monkeypatch.setattr(
        cveorg,
        "source_httpx_client",
        lambda **kwargs: httpx.AsyncClient(transport=transport, **kwargs),
    )
    adapter = cveorg.CVEOrgAdapter()
    url = f"https://cve.org/CVERecord?id={CVE_ID}"
    assert await adapter.can_handle(url)
    result = await adapter.scrape(url, AdapterContext())

    assert requests == [httpx.URL(f"{cveorg.CVE_API_BASE}/{CVE_ID}")]
    assert result.success
    assert result.source == "cve-api"
    assert result.metadata["cve_id"] == CVE_ID
    assert DESCRIPTION in result.markdown
