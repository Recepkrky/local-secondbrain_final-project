import json
import re
from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


# University-specific Moodle course site host. Change this (together with MOODLE_ORIGIN in
# browser_extension/shared/adapters.js and browser_extension/manifest.json) for another university.
MOODLE_HOST = "obs.yildiz.edu.tr"

ADAPTER_HOSTS: dict[str, set[str]] = {
    "gmail": {"mail.google.com"},
    "outlook": {"outlook.office.com", "outlook.office365.com", "outlook.live.com", "outlook.cloud.microsoft"},
    "google_calendar": {"calendar.google.com"},
    "moodle": {MOODLE_HOST},
    "youtube": {"www.youtube.com", "youtube.com"},
    "google_docs": {"docs.google.com"},
    "medium": {"medium.com", "www.medium.com"},
    "arxiv": {"arxiv.org", "www.arxiv.org"},
    "trello": {"trello.com"},
    "github": {"github.com"},
}


class BrowserCapture(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schemaVersion: Literal[1]
    id: str
    itemId: str | None
    mainType: Literal["item", "event"]
    adapter: str
    type: str
    occurredAt: str
    url: str = Field(max_length=8192)
    title: str = Field(max_length=4096)
    data: dict[str, Any]

    @field_validator("schemaVersion", mode="before")
    @classmethod
    def check_version(cls, value: Any) -> int:
        if type(value) is not int or value != 1:
            raise ValueError("schemaVersion must be the integer 1")
        return value

    @field_validator("id")
    @classmethod
    def check_id(cls, value: str) -> str:
        identifier = UUID(value)
        if identifier.version != 4 or str(identifier) != value.lower():
            raise ValueError("id must be a UUID v4")
        return value.lower()

    @field_validator("itemId")
    @classmethod
    def check_item_id(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[a-f0-9]{64}", value):
            raise ValueError("itemId must be a SHA-256 digest")
        return value

    @field_validator("adapter", "type")
    @classmethod
    def check_name(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value):
            raise ValueError("Invalid adapter or type")
        return value

    @field_validator("occurredAt")
    @classmethod
    def check_time(cls, value: str) -> str:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", value):
            raise ValueError("occurredAt must use the browser's UTC ISO format")
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return value

    @field_validator("data")
    @classmethod
    def check_data(cls, value: dict[str, Any]) -> dict[str, Any]:
        def check(item: Any, depth: int = 0) -> None:
            if depth > 20:
                raise ValueError("Payload is nested too deeply")
            if isinstance(item, dict):
                for child in item.values():
                    check(child, depth + 1)
            elif isinstance(item, list):
                for child in item:
                    check(child, depth + 1)
        check(value)
        json.dumps(value, allow_nan=False)
        return value

    @model_validator(mode="after")
    def check_source(self) -> "BrowserCapture":
        if self.mainType == "item" and self.itemId is None:
            raise ValueError("Items require itemId")
        url = urlsplit(self.url)
        if (url.scheme != "https" or url.hostname not in ADAPTER_HOSTS.get(self.adapter, set())
                or url.username or url.password or url.port not in (None, 443)):
            raise ValueError("URL does not belong to the adapter")
        return self
