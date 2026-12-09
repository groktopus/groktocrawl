"""Exercise the real search admission and meter path with no provider calls."""

import asyncio
import os
import sys
from pathlib import Path

import httpx
import uvicorn

from scripts.m13_brave_meter import create_app


async def main():
    def fixture(request):
        if not request.url.params.get("q"):
            return httpx.Response(400)
        return httpx.Response(200, json={"web": {"results": [{
            "url": "https://www.iana.org/domains/reserved",
            "title": "Example Domains",
            "description": "Synthetic public fixture.",
        }]}})

    async with httpx.AsyncClient(
        base_url="https://example.test", transport=httpx.MockTransport(fixture),
    ) as upstream:
        settings = uvicorn.Config(
            create_app(upstream, Path("/proof"), os.environ["GROKTOCRAWL_M13_BRAVE_METER_KEY"], 1),
            host="0.0.0.0", port=19102, access_log=False,
        )
        await uvicorn.Server(settings).serve()


if __name__ == "__main__":
    asyncio.run(main())
