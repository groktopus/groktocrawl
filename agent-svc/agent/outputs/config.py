"""Load the operator's destination configuration without exposing credentials."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .adapters import ADAPTERS, Adapter, normalize_url
from .artifacts import PrivateDownload


class ContentSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    synthesis: bool = True
    sources: bool = False


class DestinationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    type: str
    url: str
    api_key_env: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    content: ContentSelection = Field(default_factory=ContentSelection)


class DownloadSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    type: Literal["private_download"]
    directory: str = Field(min_length=1, max_length=1024)
    quota_bytes: int = Field(default=536870912, ge=1, le=1099511627776)

    def adapter(self) -> PrivateDownload:
        return PrivateDownload(self.name, Path(self.directory), self.quota_bytes)


class OutputSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    artifact_destination: DownloadSettings | None = None
    default_destinations: list[str] = Field(default_factory=list)
    destinations: list[DestinationSettings] = Field(default_factory=list, max_length=32)
    admission_timeout_seconds: float = Field(default=0.1, gt=0, le=1)
    max_queue_bytes: int = Field(default=16 * 1024 * 1024, gt=0)
    max_attempts: int = Field(default=3, ge=1, le=10)
    max_age_seconds: int = Field(default=86_400, ge=60, le=604_800)
    submission_timeout_seconds: float = Field(default=10.0, gt=0, le=30)


@dataclass(frozen=True)
class Destination:
    name: str
    revision: str
    content: ContentSelection
    adapter: Adapter


def load_configuration(raw: str) -> tuple[OutputSettings, dict[str, Destination]]:
    try:
        config = OutputSettings.model_validate_json(raw or "{}")
    except ValidationError as error:
        locations = ", ".join(
            ".".join(str(part) for part in entry["loc"]) or "configuration"
            for entry in error.errors(include_input=False, include_context=False)
        )
        raise ValueError(
            f"invalid GROKTOCRAWL_OUTPUTS_JSON fields: {locations}"
        ) from None

    destinations: dict[str, Destination] = {}
    for settings in config.destinations:
        name = settings.name
        if name in destinations:
            raise ValueError(f"duplicate output destination: {name}")
        adapter_type = ADAPTERS.get(settings.type)
        if adapter_type is None:
            raise ValueError(f"unregistered adapter for output destination: {name}")
        if not settings.content.synthesis and not settings.content.sources:
            raise ValueError(f"no content selected for output destination: {name}")
        if not os.environ.get(settings.api_key_env, "").strip():
            raise ValueError(f"missing API key for output destination: {name}")
        try:
            url = normalize_url(settings.url)
        except ValueError:
            raise ValueError(f"invalid URL for output destination: {name}") from None
        revision_input = json.dumps([settings.type, url, settings.api_key_env])
        revision = hashlib.sha256(revision_input.encode()).hexdigest()
        destinations[name] = Destination(
            name, revision, settings.content, adapter_type(url, settings.api_key_env)
        )

    if config.artifact_destination is not None:
        if config.artifact_destination.name in destinations:
            raise ValueError("duplicate artifact and text destination")
        config.artifact_destination.adapter()
    defaults = config.default_destinations
    if len(set(defaults)) != len(defaults) or not set(defaults) <= destinations.keys():
        raise ValueError("default_destinations contains duplicate or unknown names")
    return config, destinations
