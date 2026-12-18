"""Output adapter contract and built-in LightRAG registration."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from typing import Literal, Protocol
from urllib.parse import urlsplit

import httpx

Outcome = Literal["accepted", "retryable", "failed", "unconfirmed"]


@dataclass(frozen=True)
class Document:
    id: str
    kind: Literal["synthesis", "source"]
    text: str


class Adapter(Protocol):
    def __init__(self, url: str, api_key_env: str) -> None: ...

    async def submit(
        self, client: httpx.AsyncClient, document: Document
    ) -> Outcome: ...


class LightRAG:
    """Transfer a text document and stop at the submission receipt."""

    def __init__(self, url: str, api_key_env: str) -> None:
        self.url = url.rstrip("/") + "/documents/texts"
        self.api_key_env = api_key_env

    async def submit(self, client: httpx.AsyncClient, document: Document) -> Outcome:
        if not isinstance(document, Document) or document.kind not in {
            "source",
            "synthesis",
        }:
            return "failed"
        key = os.environ.get(self.api_key_env, "").strip()
        if not key:
            return "failed"

        identity = document.id
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", identity):
            identity = hashlib.sha256(identity.encode()).hexdigest()
        filename = f"groktocrawl-{document.kind}-{identity}.md"
        try:
            response = await client.post(
                self.url,
                headers={"X-API-Key": key},
                json={
                    "texts": [document.text],
                    "file_sources": [filename],
                },
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            return "retryable"
        except httpx.HTTPError:
            return "unconfirmed"

        if response.status_code == 429:
            return "retryable"
        if response.status_code == 409:
            try:
                conflict = response.json().get("detail")
            except (ValueError, AttributeError):
                return "failed"
            existing = f"Document storage already contains '{filename}' (Status: "
            if isinstance(conflict, str) and conflict.startswith(existing):
                return "accepted"
        if not response.is_success:
            if response.status_code >= 500:
                return "unconfirmed"
            return "failed"
        try:
            receipt = response.json()
        except ValueError:
            return "unconfirmed"
        if (
            isinstance(receipt, dict)
            and receipt.get("status") == "success"
            and isinstance(receipt.get("track_id"), str)
            and receipt["track_id"].strip()
        ):
            return "accepted"
        return "unconfirmed"


ADAPTERS: dict[str, type[Adapter]] = {"lightrag": LightRAG}


def normalize_url(url: str) -> str:
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or any(character.isspace() or character == "\\" for character in url)
    ):
        raise ValueError("invalid destination base URL")
    # Accessing the port also validates its syntax and range.
    if parsed.port == 0:
        raise ValueError("invalid destination port")
    return url.rstrip("/")
