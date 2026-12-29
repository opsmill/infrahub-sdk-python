from __future__ import annotations

import asyncio
import errno
import hashlib
import os
import stat
import tempfile
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anyio
import httpx
import pytest
from pytest_httpx import IteratorStream

from infrahub_sdk.exceptions import AuthenticationError, NodeNotFoundError, ServerNotResponsiveError
from infrahub_sdk.file_handler import FileHandler, FileHandlerBase, FileHandlerSync, PreparedFile, sha1_of_source

if TYPE_CHECKING:
    from pytest_httpx import HTTPXMock

    from infrahub_sdk import InfrahubClient
    from tests.unit.sdk.conftest import BothClients


FILE_CONTENT_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR..."
NODE_ID = "test-node-123"


async def test_prepare_upload_with_bytes() -> None:
    """Test preparing upload with bytes content (async)."""
    content = b"test file content"
    prepared = await FileHandlerBase.prepare_upload(content=content, name="test.txt")

    assert isinstance(prepared, PreparedFile)
    assert prepared.file_object is not None
    assert isinstance(prepared.file_object, BytesIO)
    assert prepared.filename == "test.txt"
    assert prepared.should_close is False
    assert prepared.file_object.read() == content


async def test_prepare_upload_with_bytes_default_name() -> None:
    """Test preparing upload with bytes content and no name (async)."""
    content = b"test file content"
    prepared = await FileHandlerBase.prepare_upload(content=content)

    assert prepared.file_object is not None
    assert prepared.filename == "uploaded_file"
    assert prepared.should_close is False


async def test_prepare_upload_with_path() -> None:
    """Test preparing upload with Path content (async, opens in thread pool)."""
    with tempfile.NamedTemporaryFile(suffix=".txt") as tmp:
        tmp.write(b"test content from file")
        tmp.flush()
        tmp_path = Path(tmp.name)

        prepared = await FileHandlerBase.prepare_upload(content=tmp_path)

        assert prepared.file_object is not None
        assert prepared.filename == tmp_path.name
        assert prepared.should_close is True
        assert prepared.file_object.read() == b"test content from file"
        prepared.file_object.close()


async def test_prepare_upload_with_path_custom_name() -> None:
    """Test preparing upload with Path content and custom name (async)."""
    with tempfile.NamedTemporaryFile(suffix=".txt") as tmp:
        tmp.write(b"test content")
        tmp.flush()
        tmp_path = Path(tmp.name)

        prepared = await FileHandlerBase.prepare_upload(content=tmp_path, name="custom_name.txt")

        assert prepared.filename == "custom_name.txt"
        assert prepared.file_object
        prepared.file_object.close()


async def test_prepare_upload_with_binary_io() -> None:
    """Test preparing upload with BinaryIO content (async)."""
    content = BytesIO(b"binary io content")
    prepared = await FileHandlerBase.prepare_upload(content=content, name="binary.bin")

    assert prepared.file_object is content
    assert prepared.filename == "binary.bin"
    assert prepared.should_close is False


async def test_prepare_upload_with_none() -> None:
    """Test preparing upload with None content (async)."""
    prepared = await FileHandlerBase.prepare_upload(content=None)

    assert prepared.file_object is None
    assert prepared.filename is None
    assert prepared.should_close is False


def test_prepare_upload_sync_with_bytes() -> None:
    """Test preparing upload with bytes content (sync)."""
    content = b"test file content"
    prepared = FileHandlerBase.prepare_upload_sync(content=content, name="test.txt")

    assert isinstance(prepared, PreparedFile)
    assert prepared.file_object is not None
    assert isinstance(prepared.file_object, BytesIO)
    assert prepared.filename == "test.txt"
    assert prepared.should_close is False
    assert prepared.file_object.read() == content


def test_prepare_upload_sync_with_bytes_default_name() -> None:
    """Test preparing upload with bytes content and no name (sync)."""
    content = b"test file content"
    prepared = FileHandlerBase.prepare_upload_sync(content=content)

    assert prepared.file_object is not None
    assert prepared.filename == "uploaded_file"
    assert prepared.should_close is False


def test_prepare_upload_sync_with_path() -> None:
    """Test preparing upload with Path content (sync)."""
    with tempfile.NamedTemporaryFile(suffix=".txt") as tmp:
        tmp.write(b"test content from file")
        tmp.flush()
        tmp_path = Path(tmp.name)

        prepared = FileHandlerBase.prepare_upload_sync(content=tmp_path)

        assert prepared.file_object is not None
        assert prepared.filename == tmp_path.name
        assert prepared.should_close is True
        assert prepared.file_object.read() == b"test content from file"
        prepared.file_object.close()


def test_prepare_upload_sync_with_path_custom_name() -> None:
    """Test preparing upload with Path content and custom name (sync)."""
    with tempfile.NamedTemporaryFile(suffix=".txt") as tmp:
        tmp.write(b"test content")
        tmp.flush()
        tmp_path = Path(tmp.name)

        prepared = FileHandlerBase.prepare_upload_sync(content=tmp_path, name="custom_name.txt")

        assert prepared.filename == "custom_name.txt"
        assert prepared.file_object
        prepared.file_object.close()


def test_prepare_upload_sync_with_binary_io() -> None:
    """Test preparing upload with BinaryIO content (sync)."""
    content = BytesIO(b"binary io content")
    prepared = FileHandlerBase.prepare_upload_sync(content=content, name="binary.bin")

    assert prepared.file_object is content
    assert prepared.filename == "binary.bin"
    assert prepared.should_close is False


def test_prepare_upload_sync_with_none() -> None:
    """Test preparing upload with None content (sync)."""
    prepared = FileHandlerBase.prepare_upload_sync(content=None)

    assert prepared.file_object is None
    assert prepared.filename is None
    assert prepared.should_close is False


def test_handle_error_response_401() -> None:
    """Test handling 401 authentication error."""
    response = httpx.Response(status_code=401, json={"errors": [{"message": "Invalid token"}]})
    exc = httpx.HTTPStatusError(message="Unauthorized", request=httpx.Request("GET", "http://test"), response=response)

    with pytest.raises(AuthenticationError) as excinfo:
        FileHandlerBase.handle_error_response(exc=exc)

    assert "Invalid token" in str(excinfo.value)


def test_handle_error_response_403() -> None:
    """Test handling 403 forbidden error."""
    response = httpx.Response(status_code=403, json={"errors": [{"message": "Access denied"}]})
    exc = httpx.HTTPStatusError(message="Forbidden", request=httpx.Request("GET", "http://test"), response=response)

    with pytest.raises(AuthenticationError) as excinfo:
        FileHandlerBase.handle_error_response(exc=exc)

    assert "Access denied" in str(excinfo.value)


def test_handle_error_response_404() -> None:
    """Test handling 404 not found error."""
    response = httpx.Response(status_code=404, json={"detail": "File not found with ID abc123"})
    exc = httpx.HTTPStatusError(message="Not Found", request=httpx.Request("GET", "http://test"), response=response)

    with pytest.raises(NodeNotFoundError) as excinfo:
        FileHandlerBase.handle_error_response(exc=exc)

    assert "File not found with ID abc123" in str(excinfo.value)


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"text": "<html><body>404 Not Found</body></html>"}, id="html-page"),
        pytest.param({"text": ""}, id="empty-body"),
        pytest.param({"json": ["not an object"]}, id="json-array"),
        pytest.param({"json": {"detail": None}}, id="detail-that-is-not-a-string"),
    ],
)
def test_handle_error_response_404_with_a_body_carrying_no_detail(body: dict[str, Any]) -> None:
    """A 404 body the SDK cannot read must still surface as NodeNotFoundError, never as a decode error."""
    response = httpx.Response(status_code=404, **body)
    exc = httpx.HTTPStatusError(message="Not Found", request=httpx.Request("GET", "http://test"), response=response)

    with pytest.raises(NodeNotFoundError, match="File not found"):
        FileHandlerBase.handle_error_response(exc=exc)


def test_handle_error_response_500() -> None:
    """Test handling 500 server error (re-raises)."""
    response = httpx.Response(status_code=500, json={"error": "Internal server error"})
    exc = httpx.HTTPStatusError(message="Server Error", request=httpx.Request("GET", "http://test"), response=response)

    with pytest.raises(httpx.HTTPStatusError):
        FileHandlerBase.handle_error_response(exc=exc)


def test_handle_response_success() -> None:
    """Test handling successful response."""
    request = httpx.Request("GET", "http://test")
    response = httpx.Response(status_code=200, content=FILE_CONTENT_BYTES, request=request)

    result = FileHandlerBase.handle_response(resp=response)

    assert result == FILE_CONTENT_BYTES


@pytest.fixture
def mock_download_success(httpx_mock: HTTPXMock) -> HTTPXMock:
    """Mock successful file download."""
    httpx_mock.add_response(
        method="GET",
        url="http://mock/api/storage/files/test-node-123?branch=main",
        content=FILE_CONTENT_BYTES,
        headers={"Content-Type": "application/octet-stream"},
    )
    return httpx_mock


@pytest.fixture
def mock_download_stream(httpx_mock: HTTPXMock) -> HTTPXMock:
    """Mock successful streaming file download."""
    httpx_mock.add_response(
        method="GET",
        url="http://mock/api/storage/files/stream-node?branch=main",
        content=FILE_CONTENT_BYTES,
        headers={"Content-Type": "application/octet-stream"},
    )
    return httpx_mock


client_types = ["standard", "sync"]


@pytest.mark.parametrize("client_type", client_types)
async def test_file_handler_download_to_memory(
    client_type: str, clients: BothClients, mock_download_success: HTTPXMock
) -> None:
    """Test downloading file to memory via FileHandler."""
    client = getattr(clients, client_type)

    if client_type == "standard":
        handler = FileHandler(client=client)
        content = await handler.download(node_id=NODE_ID, branch="main")
    else:
        handler = FileHandlerSync(client=client)
        content = handler.download(node_id=NODE_ID, branch="main")

    assert content == FILE_CONTENT_BYTES


@pytest.mark.parametrize("client_type", client_types)
async def test_file_handler_download_to_disk(
    client_type: str, clients: BothClients, mock_download_stream: HTTPXMock
) -> None:
    """Test streaming file download to disk via FileHandler."""
    client = getattr(clients, client_type)

    with tempfile.TemporaryDirectory() as tmpdir:
        dest_path = Path(tmpdir) / "downloaded.bin"

        if client_type == "standard":
            handler = FileHandler(client=client)
            bytes_written = await handler.download(node_id="stream-node", branch="main", dest=dest_path)
        else:
            handler = FileHandlerSync(client=client)
            bytes_written = handler.download(node_id="stream-node", branch="main", dest=dest_path)

        assert bytes_written == len(FILE_CONTENT_BYTES)
        assert await anyio.Path(dest_path).read_bytes() == FILE_CONTENT_BYTES


@pytest.mark.parametrize("client_type", client_types)
async def test_file_handler_build_url_with_branch(client_type: str, clients: BothClients) -> None:
    """Test URL building with branch parameter."""
    client = getattr(clients, client_type)

    handler = FileHandler(client=client) if client_type == "standard" else FileHandlerSync(client=client)

    url = handler._build_url(node_id="node-123", branch="feature-branch")
    assert url == "http://mock/api/storage/files/node-123?branch=feature-branch"


@pytest.mark.parametrize("client_type", client_types)
async def test_file_handler_build_url_without_branch(client_type: str, clients: BothClients) -> None:
    """Test URL building without branch parameter."""
    client = getattr(clients, client_type)

    handler = FileHandler(client=client) if client_type == "standard" else FileHandlerSync(client=client)

    url = handler._build_url(node_id="node-456", branch=None)
    assert url == "http://mock/api/storage/files/node-456"


OLD_CONTENT = b"copy of yesterday"
NEW_CONTENT = b"copy of today, which is longer than the copy of yesterday"
FIRST_CHUNK = b"x" * 65536


def _interrupted_body() -> IteratorStream:
    def chunks() -> Iterator[bytes]:
        yield FIRST_CHUNK
        raise httpx.ReadError("connection reset by peer")

    return IteratorStream(chunks())


async def _download(clients: BothClients, client_type: str, dest: Path) -> int:
    if client_type == "standard":
        return await FileHandler(client=clients.standard).download(node_id=NODE_ID, branch="main", dest=dest)
    return FileHandlerSync(client=clients.sync).download(node_id=NODE_ID, branch="main", dest=dest)


def _entries(directory: Path) -> list[str]:
    return sorted(entry.name for entry in directory.iterdir())


def _existing_file(directory: Path) -> Path:
    dest = directory / "contract.pdf"
    dest.write_bytes(OLD_CONTENT)
    return dest


def _link_to_an_existing_file(directory: Path) -> Path:
    target = directory / "files" / "contract.pdf"
    target.parent.mkdir()
    target.write_bytes(OLD_CONTENT)
    dest = directory / "link.pdf"
    dest.symlink_to(target)
    return dest


def _missing_file(directory: Path) -> Path:
    return directory / "contract.pdf"


def _link_to_a_missing_file(directory: Path) -> Path:
    dest = directory / "link.pdf"
    dest.symlink_to(directory / "contract.pdf")
    return dest


@dataclass
class DestCase:
    name: str
    create: Callable[[Path], Path]
    old_content: bytes | None
    is_link: bool


DEST_CASES = [
    DestCase(name="existing-file", create=_existing_file, old_content=OLD_CONTENT, is_link=False),
    DestCase(name="link-to-existing-file", create=_link_to_an_existing_file, old_content=OLD_CONTENT, is_link=True),
    DestCase(name="missing-file", create=_missing_file, old_content=None, is_link=False),
    DestCase(name="link-to-missing-file", create=_link_to_a_missing_file, old_content=None, is_link=True),
]


def _existing_file_of_another_group(directory: Path) -> Path:
    groups = {1234} if os.geteuid() == 0 else set(os.getgroups())
    if not (other_groups := groups - {os.getegid()}):
        pytest.skip("the user belongs to one group only")
    dest = _existing_file(directory)
    os.chown(dest, -1, other_groups.pop())
    return dest


def _refuse_in_directory(monkeypatch: pytest.MonkeyPatch, function: str, directory: Path) -> None:
    """Make ``os.<function>`` fail when it reads or writes an entry of ``directory``.

    Mode bits cannot be used for this: the suite may run as root, which bypasses them.
    """
    real = getattr(os, function)

    def refuse(*args: object, **kwargs: object) -> object:
        if any(isinstance(arg, (str, os.PathLike)) and Path(arg).parent == directory for arg in args):
            raise PermissionError(errno.EPERM, "Operation not permitted", str(directory))
        return real(*args, **kwargs)

    monkeypatch.setattr(os, function, refuse)


@dataclass
class InPlaceCase:
    name: str
    create: Callable[[Path], Path]
    refused: list[str]


IN_PLACE_CASES = [
    InPlaceCase(name="mount-point", create=_existing_file, refused=["replace"]),
    InPlaceCase(name="read-only-directory", create=_existing_file, refused=["open", "replace"]),
    InPlaceCase(name="another-owner", create=_existing_file_of_another_group, refused=["chown"]),
]


@pytest.mark.parametrize("client_type", client_types)
class TestDownloadToDisk:
    @pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in DEST_CASES])
    async def test_a_failed_download_leaves_dest_as_it_was(
        self, client_type: str, clients: BothClients, httpx_mock: HTTPXMock, tmp_path: Path, case: DestCase
    ) -> None:
        dest = case.create(tmp_path)
        target = dest.resolve()
        entries = _entries(tmp_path), _entries(target.parent)
        httpx_mock.add_response(stream=_interrupted_body())

        with pytest.raises(ServerNotResponsiveError, match="was lost while reading the response"):
            await _download(clients, client_type, dest)

        assert (target.read_bytes() if target.exists() else None) == case.old_content
        assert dest.is_symlink() is case.is_link
        assert (_entries(tmp_path), _entries(target.parent)) == entries

    @pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in DEST_CASES])
    async def test_a_complete_download_writes_the_file(
        self, client_type: str, clients: BothClients, httpx_mock: HTTPXMock, tmp_path: Path, case: DestCase
    ) -> None:
        dest = case.create(tmp_path)
        target = dest.resolve()
        entries = {*_entries(target.parent), target.name}
        httpx_mock.add_response(content=NEW_CONTENT)

        assert await _download(clients, client_type, dest) == len(NEW_CONTENT)

        assert target.read_bytes() == NEW_CONTENT
        assert dest.is_symlink() is case.is_link
        assert set(_entries(target.parent)) == entries

    async def test_an_existing_file_keeps_its_permissions(
        self, client_type: str, clients: BothClients, httpx_mock: HTTPXMock, tmp_path: Path
    ) -> None:
        dest = _existing_file(tmp_path)
        dest.chmod(0o664)
        httpx_mock.add_response(content=NEW_CONTENT)

        await _download(clients, client_type, dest)

        assert dest.read_bytes() == NEW_CONTENT
        assert stat.S_IMODE(dest.stat().st_mode) == 0o664

    async def test_a_new_file_gets_the_default_permissions(
        self, client_type: str, clients: BothClients, httpx_mock: HTTPXMock, tmp_path: Path
    ) -> None:
        reference = tmp_path / "reference"
        reference.touch()
        dest = _missing_file(tmp_path)
        httpx_mock.add_response(content=NEW_CONTENT)

        await _download(clients, client_type, dest)

        assert dest.stat().st_mode == reference.stat().st_mode

    async def test_the_modification_time_is_the_time_of_the_download(
        self, client_type: str, clients: BothClients, httpx_mock: HTTPXMock, tmp_path: Path
    ) -> None:
        dest = _existing_file(tmp_path)
        os.utime(dest, (0, 0))
        reference = tmp_path / "reference"
        reference.touch()
        httpx_mock.add_response(content=NEW_CONTENT)

        await _download(clients, client_type, dest)

        assert dest.stat().st_mtime >= reference.stat().st_mtime

    async def test_an_existing_file_keeps_its_group(
        self, client_type: str, clients: BothClients, httpx_mock: HTTPXMock, tmp_path: Path
    ) -> None:
        dest = _existing_file_of_another_group(tmp_path)
        group = dest.stat().st_gid
        httpx_mock.add_response(content=NEW_CONTENT)

        await _download(clients, client_type, dest)

        assert dest.read_bytes() == NEW_CONTENT
        assert dest.stat().st_gid == group

    async def test_every_name_of_an_existing_file_gets_the_new_content(
        self, client_type: str, clients: BothClients, httpx_mock: HTTPXMock, tmp_path: Path
    ) -> None:
        dest = _existing_file(tmp_path)
        other_name = tmp_path / "other-name.pdf"
        other_name.hardlink_to(dest)
        httpx_mock.add_response(content=NEW_CONTENT)

        await _download(clients, client_type, dest)

        assert dest.read_bytes() == NEW_CONTENT
        assert other_name.read_bytes() == NEW_CONTENT
        assert _entries(tmp_path) == [dest.name, other_name.name]

    @pytest.mark.skipif(os.geteuid() == 0, reason="the root user can read every file")
    async def test_a_file_without_read_permission_is_written(
        self, client_type: str, clients: BothClients, httpx_mock: HTTPXMock, tmp_path: Path
    ) -> None:
        dest = _existing_file(tmp_path)
        dest.chmod(0o200)
        httpx_mock.add_response(content=NEW_CONTENT)

        await _download(clients, client_type, dest)

        assert stat.S_IMODE(dest.stat().st_mode) == 0o200
        dest.chmod(0o600)
        assert dest.read_bytes() == NEW_CONTENT

    @pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in IN_PLACE_CASES])
    async def test_a_file_that_cannot_be_replaced_is_written_in_place(
        self,
        client_type: str,
        clients: BothClients,
        httpx_mock: HTTPXMock,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        case: InPlaceCase,
    ) -> None:
        dest = case.create(tmp_path)
        inode = dest.stat().st_ino
        for function in case.refused:
            _refuse_in_directory(monkeypatch, function, tmp_path)
        httpx_mock.add_response(content=NEW_CONTENT)

        assert await _download(clients, client_type, dest) == len(NEW_CONTENT)

        assert dest.read_bytes() == NEW_CONTENT
        assert dest.stat().st_ino == inode
        assert _entries(tmp_path) == [dest.name]

    @pytest.mark.parametrize("complete", [pytest.param(True, id="complete"), pytest.param(False, id="interrupted")])
    async def test_a_named_pipe_is_written_and_not_replaced(
        self, client_type: str, clients: BothClients, httpx_mock: HTTPXMock, tmp_path: Path, complete: bool
    ) -> None:
        dest = tmp_path / "pipe"
        os.mkfifo(dest)
        received: list[bytes] = []
        reader = threading.Thread(target=lambda: received.append(dest.read_bytes()), daemon=True)
        reader.start()

        if complete:
            httpx_mock.add_response(content=NEW_CONTENT)
            assert await _download(clients, client_type, dest) == len(NEW_CONTENT)
        else:
            httpx_mock.add_response(stream=_interrupted_body())
            with pytest.raises(ServerNotResponsiveError, match="was lost while reading the response"):
                await _download(clients, client_type, dest)

        reader.join(timeout=5)
        assert received == [NEW_CONTENT if complete else FIRST_CHUNK]
        assert dest.is_fifo()
        assert _entries(tmp_path) == ["pipe"]


class _EndlessBody(httpx.AsyncByteStream):
    """A body that stops after its first bytes, so that the download can be cancelled in the middle."""

    def __init__(self) -> None:
        self.waiting = asyncio.Event()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield FIRST_CHUNK
        self.waiting.set()
        await asyncio.Event().wait()


async def _cancel_task(client: InfrahubClient, dest: Path, body: _EndlessBody) -> None:
    task = asyncio.create_task(FileHandler(client=client).download(node_id=NODE_ID, branch="main", dest=dest))
    await body.waiting.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def _cancel_scope(client: InfrahubClient, dest: Path, body: _EndlessBody) -> None:
    async def cancel_when_waiting(scope: anyio.CancelScope) -> None:
        await body.waiting.wait()
        scope.cancel()

    async with anyio.create_task_group() as group:
        group.start_soon(cancel_when_waiting, group.cancel_scope)
        await FileHandler(client=client).download(node_id=NODE_ID, branch="main", dest=dest)


@dataclass
class CancelCase:
    name: str
    cancel: Callable[[InfrahubClient, Path, _EndlessBody], Any]
    create: Callable[[Path], Path]
    old_content: bytes | None


CANCEL_CASES = [
    CancelCase(name="task-existing-file", cancel=_cancel_task, create=_existing_file, old_content=OLD_CONTENT),
    CancelCase(name="task-missing-file", cancel=_cancel_task, create=_missing_file, old_content=None),
    CancelCase(name="scope-existing-file", cancel=_cancel_scope, create=_existing_file, old_content=OLD_CONTENT),
    CancelCase(name="scope-missing-file", cancel=_cancel_scope, create=_missing_file, old_content=None),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in CANCEL_CASES])
async def test_a_cancelled_download_leaves_dest_as_it_was(
    clients: BothClients, httpx_mock: HTTPXMock, tmp_path: Path, case: CancelCase
) -> None:
    dest = case.create(tmp_path)
    entries = _entries(tmp_path)
    body = _EndlessBody()
    httpx_mock.add_response(stream=body)

    await case.cancel(clients.standard, dest, body)

    assert (dest.read_bytes() if dest.exists() else None) == case.old_content
    assert _entries(tmp_path) == entries


KNOWN_CONTENT = b"hello infrahub"
KNOWN_SHA1 = hashlib.sha1(KNOWN_CONTENT, usedforsecurity=False).hexdigest()


class TestSha1OfSource:
    def test_bytes_matches_known_digest(self) -> None:
        assert sha1_of_source(KNOWN_CONTENT) == KNOWN_SHA1

    def test_path_matches_known_digest(self, tmp_path: Path) -> None:
        target = tmp_path / "sample.bin"
        target.write_bytes(KNOWN_CONTENT)
        assert sha1_of_source(target) == KNOWN_SHA1

    def test_binaryio_matches_known_digest(self) -> None:
        stream = BytesIO(KNOWN_CONTENT)
        assert sha1_of_source(stream) == KNOWN_SHA1

    def test_binaryio_resets_position(self) -> None:
        stream = BytesIO(KNOWN_CONTENT)
        sha1_of_source(stream)
        # Hashing must not consume the stream — later callers (upload_from_bytes)
        # still need to read it.
        assert stream.read() == KNOWN_CONTENT

    def test_large_file_streams_without_full_read(self, tmp_path: Path) -> None:
        # 2 MiB — bigger than the 64 KiB chunk to exercise the streaming loop.
        payload = b"x" * (2 * 1024 * 1024)
        target = tmp_path / "big.bin"
        target.write_bytes(payload)
        expected = hashlib.sha1(payload, usedforsecurity=False).hexdigest()
        assert sha1_of_source(target) == expected

    def test_rejects_none(self) -> None:
        with pytest.raises(TypeError):
            sha1_of_source(None)  # type: ignore[arg-type]

    def test_binaryio_resets_to_original_position_not_start(self) -> None:
        stream = BytesIO(b"prefixhello")
        stream.read(6)  # advance to position 6, so only b"hello" remains
        digest = sha1_of_source(stream)
        assert digest == hashlib.sha1(b"hello", usedforsecurity=False).hexdigest()
        assert stream.tell() == 6  # rewound to the original non-zero position, not 0
