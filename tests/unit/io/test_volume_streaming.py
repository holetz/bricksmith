"""Streaming transfer, mkdir, recursive listing and deletion on both volume clients (synthetic data)."""

from __future__ import annotations

import hashlib
import io
from types import SimpleNamespace
from typing import TYPE_CHECKING, BinaryIO

import pytest

from bricksmith.io import (
    ArtifactNotFoundError,
    ArtifactStore,
    FilesApiVolumeClient,
    FilesystemVolumeClient,
    PathError,
    PermanentIoError,
)

if TYPE_CHECKING:
    from pathlib import Path

VOLUME = "main.sandbox.files"
CHUNK = 1024 * 1024
FILES_SEEN: list[FakeFiles] = []


class NotFound(Exception):  # noqa: N818 - mirrors the SDK class name the client matches on
    pass


class FakeFiles:
    """In-memory ``workspace.files`` that reads uploads in bounded pieces and records the largest read."""

    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}
        self.dirs: set[str] = set()
        self.largest_read = 0

    def upload(self, file_path: str, contents: BinaryIO, *, overwrite: bool | None = None) -> None:
        if file_path in self.blobs and not overwrite:
            raise ValueError(file_path)
        parts: list[bytes] = []
        while True:
            part = contents.read(CHUNK)
            self.largest_read = max(self.largest_read, len(part))
            if not part:
                break
            parts.append(part)
        self.blobs[file_path] = b"".join(parts)

    def download(self, file_path: str) -> SimpleNamespace:
        if file_path not in self.blobs:
            raise NotFound(file_path)
        return SimpleNamespace(contents=io.BytesIO(self.blobs[file_path]))

    def delete(self, file_path: str) -> None:
        if file_path not in self.blobs:
            raise NotFound(file_path)
        del self.blobs[file_path]

    def create_directory(self, directory_path: str) -> None:
        self.dirs.add(directory_path.rstrip("/"))

    def delete_directory(self, directory_path: str) -> None:
        key = directory_path.rstrip("/")
        if any(p.startswith(key + "/") for p in self.blobs) or any(d.startswith(key + "/") for d in self.dirs):
            msg = "not empty"
            raise ValueError(msg)
        self.dirs.discard(key)

    def get_directory_metadata(self, directory_path: str) -> None:
        key = directory_path.rstrip("/")
        if key not in self.dirs and not any(p.startswith(key + "/") for p in self.blobs):
            raise NotFound(directory_path)

    def get_metadata(self, file_path: str) -> SimpleNamespace:
        if file_path not in self.blobs:
            raise NotFound(file_path)
        return SimpleNamespace(content_length=len(self.blobs[file_path]))

    def list_directory_contents(self, directory_path: str) -> list[SimpleNamespace]:
        prefix = directory_path.rstrip("/") + "/"
        names: dict[str, SimpleNamespace] = {}
        for path, blob in self.blobs.items():
            if path.startswith(prefix):
                head, _, rest = path[len(prefix) :].partition("/")
                names[head] = SimpleNamespace(name=head, is_directory=bool(rest), file_size=None if rest else len(blob))
        for directory in self.dirs:
            if directory.startswith(prefix):
                head = directory[len(prefix) :].partition("/")[0]
                names.setdefault(head, SimpleNamespace(name=head, is_directory=True, file_size=None))
        return list(names.values())


@pytest.fixture(params=["files_api", "filesystem"])
def volume_streaming_store(request: pytest.FixtureRequest, tmp_path: Path) -> ArtifactStore:
    if request.param == "files_api":
        files = FakeFiles()
        FILES_SEEN.append(files)
        return ArtifactStore(VOLUME, FilesApiVolumeClient(files), max_bytes=1024)  # type: ignore[arg-type]
    return ArtifactStore(VOLUME, FilesystemVolumeClient(tmp_path / "vol"), max_bytes=1024)


def _big_file(path: Path, size: int) -> str:
    digest = hashlib.sha256()
    block = hashlib.sha256(b"seed").digest() * (CHUNK // 32)
    with path.open("wb") as handle:
        left = size
        while left:
            piece = block[: min(left, len(block))]
            handle.write(piece)
            digest.update(piece)
            left -= len(piece)
    return digest.hexdigest()


def test_large_file_round_trip_keeps_checksum_and_streams(
    volume_streaming_store: ArtifactStore, tmp_path: Path
) -> None:
    # 100 MiB on the filesystem client; the in-memory Files API fake holds bytes, so it moves 24 MiB (still 24 chunks)
    size = (24 if isinstance(volume_streaming_store.client, FilesApiVolumeClient) else 100) * 1024 * 1024
    source = tmp_path / "big.bin"
    expected = _big_file(source, size)
    up = volume_streaming_store.upload_file("data/big.bin", source)
    assert (up.size, up.sha256) == (size, expected)
    down = volume_streaming_store.download_file("data/big.bin", tmp_path / "out" / "big.bin")
    assert (down.size, down.sha256) == (size, expected)
    assert (tmp_path / "out" / "big.bin").stat().st_size == size
    assert not [p for p in (tmp_path / "out").iterdir() if p.name.startswith(".download-")]
    client = volume_streaming_store.client
    if isinstance(client, FilesApiVolumeClient):
        assert FILES_SEEN[-1].largest_read <= CHUNK


def test_upload_refuses_overwrite_when_asked(volume_streaming_store: ArtifactStore, tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("one")
    volume_streaming_store.upload_file("a.txt", tmp_path / "a.txt")
    with pytest.raises(Exception):  # noqa: B017, PT011 - each client raises its own error type
        volume_streaming_store.upload_file("a.txt", tmp_path / "a.txt", overwrite=False)


def test_download_missing_raises_and_leaves_nothing(volume_streaming_store: ArtifactStore, tmp_path: Path) -> None:
    with pytest.raises(ArtifactNotFoundError):
        volume_streaming_store.download_file("nope.bin", tmp_path / "x" / "nope.bin")
    assert not (tmp_path / "x" / "nope.bin").exists()


def test_failed_download_leaves_no_partial_file(tmp_path: Path) -> None:
    class Broken:
        def read(self, size: int = -1) -> bytes:  # noqa: ARG002
            msg = "connection reset"
            raise OSError(msg)

        def close(self) -> None:
            pass

    client = FilesystemVolumeClient(tmp_path / "vol")
    client.download_stream = lambda path: Broken()  # type: ignore[method-assign,assignment,return-value]  # noqa: ARG005
    store = ArtifactStore(VOLUME, client)
    with pytest.raises(OSError, match="reset"):
        store.download_file("a.bin", tmp_path / "out" / "a.bin")
    assert list((tmp_path / "out").iterdir()) == []


def test_recursive_list_mkdir_and_delete(volume_streaming_store: ArtifactStore) -> None:
    volume_streaming_store.mkdir("empty/inner")
    volume_streaming_store.write("a/b/c.txt", "c")
    volume_streaming_store.write("a/d.txt", "d")
    shallow = {e.name for e in volume_streaming_store.list("a")}
    deep = {(e.name, e.is_dir) for e in volume_streaming_store.list("a", recursive=True)}
    assert shallow == {"b", "d.txt"}
    assert deep == {("b", True), ("b/c.txt", False), ("d.txt", False)}
    assert ("inner", True) in {(e.name, e.is_dir) for e in volume_streaming_store.list("empty", recursive=True)}
    with pytest.raises(PermanentIoError):
        volume_streaming_store.delete("a")
    volume_streaming_store.delete("a", recursive=True)
    assert volume_streaming_store.list("a", recursive=True) == []
    volume_streaming_store.delete("empty/inner")
    assert not volume_streaming_store.exists("a/d.txt")


def test_mkdir_and_recursive_delete_validate_paths(volume_streaming_store: ArtifactStore) -> None:
    with pytest.raises(PathError):
        volume_streaming_store.mkdir("../escape")
    with pytest.raises(PathError):
        volume_streaming_store.delete("a/../..", recursive=True)
    with pytest.raises(PathError):
        volume_streaming_store.upload_file("/abs", "/dev/null")


def test_filesystem_refuses_deleting_the_root(tmp_path: Path) -> None:
    client = FilesystemVolumeClient(tmp_path / "vol")
    (tmp_path / "vol").mkdir()
    with pytest.raises(PathError):
        client.delete("/Volumes", recursive=True)


def test_upload_reader_is_a_one_pass_stream(tmp_path: Path) -> None:
    """The SDK probes ``seekable``; the hashing reader must say it is not and must cap each read at a chunk."""
    seen: list[BinaryIO] = []

    class Spy(FilesystemVolumeClient):
        def upload_stream(self, path: str, stream: BinaryIO, *, overwrite: bool) -> None:
            seen.append(stream)
            assert stream.seekable() is False
            assert len(stream.read(10 * CHUNK)) <= CHUNK
            super().upload_stream(path, stream, overwrite=overwrite)

    (tmp_path / "s.bin").write_bytes(b"x" * (3 * CHUNK))
    store = ArtifactStore(VOLUME, Spy(tmp_path / "vol"))
    store.upload_file("s.bin", tmp_path / "s.bin")
    assert seen
