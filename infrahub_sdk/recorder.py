from __future__ import annotations

import enum
import re
from pathlib import Path
from threading import Lock
from typing import Protocol, runtime_checkable

import httpx
import ujson
from pydantic_settings import BaseSettings, SettingsConfigDict

from .utils import generate_request_filename


class RecorderType(str, enum.Enum):
    NONE = "none"
    JSON = "json"


@runtime_checkable
class Recorder(Protocol):
    def record(self, response: httpx.Response) -> None:
        """Record the response from Infrahub."""


class NoRecorder:
    @staticmethod
    def record(response: httpx.Response) -> None:
        """The NoRecorder just silently returns."""

    @classmethod
    def default(cls) -> NoRecorder:
        return cls()

    def __eq__(self, other: object) -> bool:
        return isinstance(other, NoRecorder)

    def __hash__(self) -> int:
        return hash(self.__class__)


class CountingRecorder:
    """Count recorded responses, excluding streamed downloads.

    Transport retries count once. A 401, token refresh or login, and the retried request count separately.
    """

    def __init__(self, inner: Recorder | None = None) -> None:
        self._inner = inner if inner is not None else NoRecorder()
        self._lock = Lock()
        self.http_requests: int = 0
        self.graphql_requests: int = 0

    def record(self, response: httpx.Response) -> None:
        with self._lock:
            self.http_requests += 1
            if re.search(rb"/graphql(?:/[^/?]+)?(?:\?|\Z)", response.request.url.raw_path):
                self.graphql_requests += 1
        self._inner.record(response)

    def reset(self) -> None:
        with self._lock:
            self.http_requests = 0
            self.graphql_requests = 0


class JSONRecorder(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="INFRAHUB_JSON_RECORDER_")
    directory: str = "."
    host: str = ""

    def record(self, response: httpx.Response) -> None:
        self._set_url_host(response)
        filename = generate_request_filename(response.request)
        data = {
            "status_code": response.status_code,
            "method": response.request.method,
            "url": str(response.request.url),
            "headers": dict(response.request.headers),
            "response_content": response.content.decode("utf-8"),
            "request_content": response.request.content.decode("utf-8"),
        }

        with Path(f"{self.directory}/{filename}.json").open(mode="w", encoding="utf-8") as fobj:
            ujson.dump(data, fobj, indent=4, sort_keys=True)

    def _set_url_host(self, response: httpx.Response) -> None:
        if not self.host:
            return
        original = str(response.request.url)
        if response.request.url.port:
            modified = original.replace(
                f"{response.request.url.scheme}://{response.request.url.host}:",
                f"{response.request.url.scheme}://{self.host}:",
            )
        else:
            modified = original.replace(
                f"{response.request.url.scheme}://{response.request.url.host}/",
                f"{response.request.url.scheme}://{self.host}/",
            )

        response.request.url = httpx.URL(url=modified)
