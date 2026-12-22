"""Immutable page text, stored under its SHA-256. Writing the same content twice is a no-op."""

from __future__ import annotations

import asyncio
import contextlib
import os
import uuid
from pathlib import Path
from typing import Any, Protocol

from ghidha_mcp.text import sha256


class BlobStore(Protocol):
    async def put(self, text: str) -> str: ...
    async def get(self, content_hash: str) -> str: ...
    async def close(self) -> None: ...


class LocalBlobStore:
    def __init__(self, root: Path) -> None:
        self._root = root

    def _path(self, content_hash: str) -> Path:
        return self._root / content_hash[:2] / f"{content_hash}.md"

    async def put(self, text: str) -> str:
        digest = sha256(text)
        await asyncio.to_thread(self._write, self._path(digest), text)
        return digest

    @staticmethod
    def _write(path: Path, text: str) -> None:
        if path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
        tmp.write_bytes(text.encode("utf-8", "replace"))
        try:
            os.replace(tmp, path)
        except PermissionError:  # Windows refuses when another task saves the same page. Same name, same bytes.
            if not path.exists():
                raise
        finally:
            tmp.unlink(missing_ok=True)

    async def get(self, content_hash: str) -> str:
        data = await asyncio.to_thread(self._path(content_hash).read_bytes)
        return data.decode("utf-8")

    async def close(self) -> None:
        return None


class AzureBlobStore:
    def __init__(self, account_url: str, container: str, credential: Any) -> None:
        from azure.storage.blob.aio import BlobServiceClient

        self._service = BlobServiceClient(account_url, credential=credential)
        self._container = self._service.get_container_client(container)

    async def put(self, text: str) -> str:
        from azure.core.exceptions import ResourceExistsError
        from azure.storage.blob import ContentSettings

        digest = sha256(text)
        # Same hash, same bytes: already stored is success.
        with contextlib.suppress(ResourceExistsError):
            await self._container.upload_blob(
                f"{digest}.md",
                text.encode("utf-8", "replace"),
                overwrite=False,  # the container is under an immutability policy
                content_settings=ContentSettings(content_type="text/markdown; charset=utf-8"),
            )
        return digest

    async def get(self, content_hash: str) -> str:
        stream = await self._container.download_blob(f"{content_hash}.md")
        return str((await stream.readall()).decode("utf-8"))

    async def close(self) -> None:
        await self._service.close()
