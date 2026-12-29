from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import quote, urlencode

import httpx

from .exceptions import ServerNotReachableError, authentication_error_from_response

if TYPE_CHECKING:
    from .client import InfrahubClient, InfrahubClientSync


ALLOWED_TEXT_CONTENT_TYPES = {"application/json", "application/yaml", "application/x-yaml"}


def _extract_content_type(response: httpx.Response) -> str:
    """Extract and normalize the content-type from an HTTP response, stripping parameters."""
    return response.headers.get("content-type", "").split(";")[0].strip().lower()


class ObjectStoreBase:
    @staticmethod
    def _validate_text_content(response: httpx.Response, identifier: str) -> str:
        """Validate that a file response has a text-based content-type and return the text.

        Raises:
            ValueError: If the response content-type is not text-based.

        """
        content_type = _extract_content_type(response)
        if not content_type.startswith("text/") and content_type not in ALLOWED_TEXT_CONTENT_TYPES:
            raise ValueError(
                f"Binary content not supported: content-type '{content_type}' for identifier '{identifier}'"
            )
        return response.text


class ObjectStore(ObjectStoreBase):
    def __init__(self, client: InfrahubClient) -> None:
        self.client = client

    async def get(self, identifier: str, tracker: str | None = None) -> str:
        url = f"{self.client.address}/api/storage/object/{quote(str(identifier), safe='')}"
        headers = self.client._request_headers(tracker=tracker)

        try:
            resp = await self.client._get(url=url, headers=headers)
            resp.raise_for_status()

        except ServerNotReachableError:
            self.client.log.error(f"Unable to connect to {self.client.address} .. ")
            raise
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {401, 403}:
                raise authentication_error_from_response(response=exc.response) from exc
            raise

        return resp.text

    async def upload(self, content: str, tracker: str | None = None) -> dict[str, str]:
        url = f"{self.client.address}/api/storage/upload/content"
        headers = self.client._request_headers(tracker=tracker)

        try:
            resp = await self.client._post(url=url, payload={"content": content}, headers=headers)
            resp.raise_for_status()
        except ServerNotReachableError:
            self.client.log.error(f"Unable to connect to {self.client.address} .. ")
            raise
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {401, 403}:
                raise authentication_error_from_response(response=exc.response) from exc
            raise

        return resp.json()

    async def _get_file(self, url: str, identifier: str, tracker: str | None = None) -> str:
        """Fetch a file endpoint and validate that the response is text-based.

        Raises:
            ServerNotReachableError: If the Infrahub server is not reachable.
            AuthenticationError: If the server returns a 401 or 403 response.
            HTTPStatusError: For other non-2xx HTTP responses.

        """  # noqa: DOC501  # raises via a factory, whose name ruff reads as the exception's
        headers = self.client._request_headers(tracker=tracker)

        try:
            resp = await self.client._get(url=url, headers=headers)
            resp.raise_for_status()
        except ServerNotReachableError:
            self.client.log.error(f"Unable to connect to {self.client.address} .. ")
            raise
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {401, 403}:
                raise authentication_error_from_response(response=exc.response) from exc
            raise

        return self._validate_text_content(response=resp, identifier=identifier)

    async def get_file_by_storage_id(self, storage_id: str, tracker: str | None = None) -> str:
        """Retrieve file object content by storage_id."""
        url = f"{self.client.address}/api/storage/files/by-storage-id/{quote(str(storage_id), safe='')}"
        return await self._get_file(url=url, identifier=storage_id, tracker=tracker)

    async def get_file_by_id(self, node_id: str, tracker: str | None = None) -> str:
        """Retrieve file object content by node UUID."""
        url = f"{self.client.address}/api/storage/files/{quote(str(node_id), safe='')}"
        return await self._get_file(url=url, identifier=node_id, tracker=tracker)

    async def get_file_by_hfid(self, kind: str, hfid: list[str], tracker: str | None = None) -> str:
        """Retrieve file object content by Human-Friendly ID."""
        params = urlencode([("hfid", value) for value in hfid])
        url = f"{self.client.address}/api/storage/files/by-hfid/{quote(kind, safe='')}?{params}"
        return await self._get_file(url=url, identifier=f"{kind}:{'/'.join(hfid)}", tracker=tracker)


class ObjectStoreSync(ObjectStoreBase):
    def __init__(self, client: InfrahubClientSync) -> None:
        self.client = client

    def get(self, identifier: str, tracker: str | None = None) -> str:
        url = f"{self.client.address}/api/storage/object/{quote(str(identifier), safe='')}"
        headers = self.client._request_headers(tracker=tracker)

        try:
            resp = self.client._get(url=url, headers=headers)
            resp.raise_for_status()

        except ServerNotReachableError:
            self.client.log.error(f"Unable to connect to {self.client.address} .. ")
            raise
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {401, 403}:
                raise authentication_error_from_response(response=exc.response) from exc
            raise

        return resp.text

    def upload(self, content: str, tracker: str | None = None) -> dict[str, str]:
        url = f"{self.client.address}/api/storage/upload/content"
        headers = self.client._request_headers(tracker=tracker)

        try:
            resp = self.client._post(url=url, payload={"content": content}, headers=headers)
            resp.raise_for_status()
        except ServerNotReachableError:
            self.client.log.error(f"Unable to connect to {self.client.address} .. ")
            raise
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {401, 403}:
                raise authentication_error_from_response(response=exc.response) from exc
            raise

        return resp.json()

    def _get_file(self, url: str, identifier: str, tracker: str | None = None) -> str:
        """Fetch a file endpoint and validate that the response is text-based.

        Raises:
            ServerNotReachableError: If the Infrahub server is not reachable.
            AuthenticationError: If the server returns a 401 or 403 response.
            HTTPStatusError: For other non-2xx HTTP responses.

        """  # noqa: DOC501  # raises via a factory, whose name ruff reads as the exception's
        headers = self.client._request_headers(tracker=tracker)

        try:
            resp = self.client._get(url=url, headers=headers)
            resp.raise_for_status()
        except ServerNotReachableError:
            self.client.log.error(f"Unable to connect to {self.client.address} .. ")
            raise
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {401, 403}:
                raise authentication_error_from_response(response=exc.response) from exc
            raise

        return self._validate_text_content(resp, identifier)

    def get_file_by_storage_id(self, storage_id: str, tracker: str | None = None) -> str:
        """Retrieve file object content by storage_id."""
        url = f"{self.client.address}/api/storage/files/by-storage-id/{quote(str(storage_id), safe='')}"
        return self._get_file(url=url, identifier=storage_id, tracker=tracker)

    def get_file_by_id(self, node_id: str, tracker: str | None = None) -> str:
        """Retrieve file object content by node UUID."""
        url = f"{self.client.address}/api/storage/files/{quote(str(node_id), safe='')}"
        return self._get_file(url=url, identifier=node_id, tracker=tracker)

    def get_file_by_hfid(self, kind: str, hfid: list[str], tracker: str | None = None) -> str:
        """Retrieve file object content by Human-Friendly ID."""
        params = urlencode([("hfid", value) for value in hfid])
        url = f"{self.client.address}/api/storage/files/by-hfid/{quote(kind, safe='')}?{params}"
        return self._get_file(url=url, identifier=f"{kind}:{'/'.join(hfid)}", tracker=tracker)
