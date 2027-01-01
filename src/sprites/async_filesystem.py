"""Async pathlib-like access to a sprite filesystem."""

from __future__ import annotations

import posixpath
from datetime import datetime
from typing import TYPE_CHECKING, Any, AsyncIterator, Dict, List, Optional, Union

import httpx

from ._path import _SpritePathBase
from ._utils import sprite_base_url
from .exceptions import (
    ERR_CODE_UNSUPPORTED_ON_SPRITES_2,
    FileNotFoundError_,
    FilesystemError,
    IsADirectoryError_,
)
from .filesystem import (
    SpritePath,
    _child_entry,
    _file_entry,
    _handle_filesystem_error,
    _root_stat,
)
from .types import FileStat

if TYPE_CHECKING:
    from .async_sprite import AsyncSprite


class AsyncSpritePath(_SpritePathBase["AsyncSpritePath", "AsyncSpriteFilesystem"]):
    """A pathlib-like sprite path with awaitable remote I/O methods."""

    def _build_url(self, endpoint: str) -> str:
        sprite = self._fs._sprite
        return f"{sprite_base_url(sprite.client.base_url, sprite.name)}/fs{endpoint}"

    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self._fs._sprite.client.token}"}

    def _handle_error(self, response: httpx.Response, operation: str) -> None:
        _handle_filesystem_error(response, operation, self._path)

    async def _request(
        self,
        method: str,
        endpoint: str,
        operation: str,
        **kwargs: Any,
    ) -> httpx.Response:
        try:
            response = await self._fs._sprite.client._client.request(
                method,
                self._build_url(endpoint),
                headers=kwargs.pop("headers", self._headers()),
                **kwargs,
            )
        except httpx.RequestError as exc:
            raise FilesystemError(str(exc), operation, self._path) from exc
        if not response.is_success:
            self._handle_error(response, operation)
        return response

    def _params(self) -> Dict[str, str]:
        return {"path": self._path, "workingDir": self._fs._working_dir}

    async def _list(self, operation: str, path: Optional[str] = None) -> Dict[str, Any]:
        """Return the /fs/list response for path, or for this path.

        Errors name this path either way, so a failure reading a directory's
        parent in stat() is reported for the path the caller asked about.
        """
        params = self._params()
        if path is not None:
            params["path"] = path
        response = await self._request("GET", "/list", operation, params=params)
        listing: Dict[str, Any] = response.json()
        return listing

    async def exists(self) -> bool:
        """Return whether the remote path exists."""
        try:
            await self._list("stat")
            return True
        except FileNotFoundError_:
            return False

    async def is_file(self) -> bool:
        """Return whether the remote path is a regular file."""
        try:
            return not await self._lists_as_dir()
        except FileNotFoundError_:
            return False

    async def is_dir(self) -> bool:
        """Return whether the remote path is a directory."""
        try:
            return await self._lists_as_dir()
        except FileNotFoundError_:
            return False

    async def _lists_as_dir(self) -> bool:
        """Return whether listing this path shows a directory.

        One request for the path itself is enough to tell, so the checks built
        on this work under a parent that cannot be listed, and follow links.
        """
        return _file_entry(await self._list("stat"), self._path) is None

    async def stat(self) -> FileStat:
        """Return remote file metadata.

        A file is described by its own listing. A directory's listing only has
        its children, so its size, mode and mod_time are read from its parent's
        listing. That is a second request, it fetches the whole parent listing,
        and it needs the parent to be listable: an error listing the parent is
        raised here for this path. exists(), is_dir() and is_file() only read
        the path itself.

        For a link to a directory, size, mode and mod_time are the link's own,
        which is all the parent's listing has.

        Returns:
            Metadata for the remote path.

        Raises:
            FileNotFoundError_: If the path does not exist, or is a directory
                that is not in its parent's listing, for example because it
                was removed in between.
        """
        listing = await self._list("stat")
        entry = _file_entry(listing, self._path)
        is_dir = entry is None
        if entry is None:
            path = posixpath.normpath(listing.get("path", self._path))
            if path == "/":
                return _root_stat()
            parent = await self._list("stat", posixpath.dirname(path))
            entry = _child_entry(parent, path)
            if entry is None:
                raise FileNotFoundError_("stat", self._path)
        mod_time = datetime.now()
        if entry.get("modTime"):
            try:
                mod_time = datetime.fromisoformat(
                    entry["modTime"].replace("Z", "+00:00")
                )
            except (ValueError, AttributeError):
                pass
        return FileStat(
            name=entry.get("name", posixpath.basename(self._path)),
            path=entry.get("path", self._path),
            size=entry.get("size", 0),
            mode=entry.get("mode", "0644"),
            mod_time=mod_time,
            is_dir=is_dir,
        )

    async def read_bytes(self) -> bytes:
        """Read and return the remote file as bytes."""
        response = await self._request("GET", "/read", "read", params=self._params())
        content: bytes = response.content
        return content

    async def read_text(self, encoding: str = "utf-8") -> str:
        """Read and decode the remote file.

        Args:
            encoding: Text encoding used to decode the file.

        Returns:
            Decoded file contents.
        """
        return (await self.read_bytes()).decode(encoding)

    async def write_bytes(
        self, data: bytes, mode: int = 0o644, mkdir_parents: bool = True
    ) -> None:
        """Write bytes to the remote file.

        Args:
            data: Bytes to write.
            mode: File permissions used when creating the file.
            mkdir_parents: Create missing parent directories.
        """
        params = {
            **self._params(),
            "mode": f"{mode:04o}",
            "mkdirParents": str(mkdir_parents).lower(),
        }
        headers = {**self._headers(), "Content-Type": "application/octet-stream"}
        await self._request(
            "PUT", "/write", "write", params=params, headers=headers, content=data
        )

    async def write_text(
        self,
        data: str,
        encoding: str = "utf-8",
        mode: int = 0o644,
        mkdir_parents: bool = True,
    ) -> None:
        """Encode and write text to the remote file.

        Args:
            data: Text to write.
            encoding: Text encoding used to encode the data.
            mode: File permissions used when creating the file.
            mkdir_parents: Create missing parent directories.
        """
        await self.write_bytes(data.encode(encoding), mode, mkdir_parents)

    async def iterdir(self) -> AsyncIterator["AsyncSpritePath"]:
        """Yield paths contained in this remote directory."""
        # An empty directory comes back as "entries": null.
        for entry in (await self._list("iterdir")).get("entries") or []:
            name = entry.get("name", "")
            if name:
                yield self._new(posixpath.join(self._lexical, name))

    async def listdir(self) -> List[str]:
        """Return names contained in this remote directory."""
        return [path.name async for path in self.iterdir()]

    async def mkdir(
        self, mode: int = 0o755, parents: bool = False, exist_ok: bool = False
    ) -> None:
        """Create a remote directory.

        Args:
            mode: Directory permissions.
            parents: Create missing parent directories.
            exist_ok: Do not fail when the directory already exists.
        """
        if exist_ok:
            try:
                if await self._lists_as_dir():
                    return
                raise FilesystemError(
                    "exists but is not a directory", "mkdir", self._path
                )
            except FileNotFoundError_:
                pass
            except FilesystemError as e:
                # Sprites 2 can't stat; create the directory anyway.
                if e.code != ERR_CODE_UNSUPPORTED_ON_SPRITES_2:
                    raise
        keep_path = self / ".keep"
        await keep_path.write_bytes(b"", mode=0o644, mkdir_parents=parents)
        try:
            await keep_path.unlink()
        except FileNotFoundError_:
            pass
        except FilesystemError as e:
            # Sprites 2 can't delete files, so the empty .keep stays.
            if e.code != ERR_CODE_UNSUPPORTED_ON_SPRITES_2:
                raise

    async def unlink(self, missing_ok: bool = False) -> None:
        """Remove a remote file.

        Args:
            missing_ok: Do not fail when the path does not exist.
        """
        params = {**self._params(), "recursive": "false"}
        try:
            await self._request("DELETE", "/delete", "unlink", params=params)
        except FileNotFoundError_:
            if not missing_ok:
                raise

    async def rmdir(self) -> None:
        """Remove an empty remote directory."""
        await self._request(
            "DELETE",
            "/delete",
            "rmdir",
            params={**self._params(), "recursive": "false"},
        )

    async def rmtree(self) -> None:
        """Recursively remove a remote directory and its contents."""
        await self._request(
            "DELETE",
            "/delete",
            "rmtree",
            params={**self._params(), "recursive": "true"},
        )

    def _target_path(self, target: Union[str, "AsyncSpritePath", SpritePath]) -> str:
        if hasattr(target, "_path"):
            return target._path
        if target.startswith("/"):
            return target
        return posixpath.join(posixpath.dirname(self._path), target)

    async def rename(
        self, target: Union[str, "AsyncSpritePath", SpritePath]
    ) -> "AsyncSpritePath":
        """Rename this remote path.

        Args:
            target: Destination path.

        Returns:
            A handle for the destination path.
        """
        target_path = self._target_path(target)
        await self._request(
            "POST",
            "/rename",
            "rename",
            json={
                "source": self._path,
                "dest": target_path,
                "workingDir": self._fs._working_dir,
            },
        )
        return self._target_result(
            target, target_path, type(self)(self._fs, target_path)
        )

    async def replace(
        self, target: Union[str, "AsyncSpritePath", SpritePath]
    ) -> "AsyncSpritePath":
        """Rename this path, replacing the destination when supported."""
        return await self.rename(target)

    async def copy_to(
        self,
        target: Union[str, "AsyncSpritePath", SpritePath],
        recursive: bool = True,
    ) -> "AsyncSpritePath":
        """Copy this remote path.

        Args:
            target: Destination path.
            recursive: Copy directory contents recursively.

        Returns:
            A handle for the destination path.
        """
        target_path = self._target_path(target)
        await self._request(
            "POST",
            "/copy",
            "copy",
            json={
                "source": self._path,
                "dest": target_path,
                "workingDir": self._fs._working_dir,
                "recursive": recursive,
            },
        )
        return self._target_result(
            target, target_path, type(self)(self._fs, target_path)
        )

    async def chmod(self, mode: int, recursive: bool = False) -> None:
        """Change remote path permissions.

        Args:
            mode: New permissions.
            recursive: Apply permissions recursively.
        """
        await self._request(
            "POST",
            "/chmod",
            "chmod",
            json={
                "path": self._path,
                "workingDir": self._fs._working_dir,
                "mode": f"{mode:04o}",
                "recursive": recursive,
            },
        )

    async def touch(self, mode: int = 0o644, exist_ok: bool = True) -> None:
        """Create a remote file or update its modification time.

        Args:
            mode: Permissions used when creating the file.
            exist_ok: Do not fail when the file already exists.
        """
        if await self.exists():
            if not exist_ok:
                raise FilesystemError("file exists", "touch", self._path, "EEXIST")
            try:
                await self.write_bytes(await self.read_bytes(), mode=mode)
            except IsADirectoryError_:
                pass
        else:
            await self.write_bytes(b"", mode=mode)


class AsyncSpriteFilesystem:
    """Filesystem factory for :class:`AsyncSpritePath` objects."""

    def __init__(self, sprite: "AsyncSprite", working_dir: str = "/"):
        """Initialize an async filesystem.

        Args:
            sprite: Sprite that owns the remote filesystem.
            working_dir: Base directory for relative paths.
        """
        self._sprite = sprite
        self._working_dir = working_dir.rstrip("/") or "/"

    def _new_path(self, path: str) -> AsyncSpritePath:
        return AsyncSpritePath(self, path)

    def __truediv__(
        self, path: Union[str, AsyncSpritePath, SpritePath]
    ) -> AsyncSpritePath:
        """Create a path relative to this filesystem."""
        if isinstance(path, _SpritePathBase) and path._origin:
            return self._new_path(path._lexical)._from_operand(path)
        if hasattr(path, "_path"):
            return self._new_path(path._path)
        return self._new_path(path)

    def __repr__(self) -> str:
        return (
            f"AsyncSpriteFilesystem(sprite={self._sprite.name!r}, "
            f"working_dir={self._working_dir!r})"
        )

    @property
    def root(self) -> AsyncSpritePath:
        """Return the remote root path."""
        return self._new_path("/")

    @property
    def cwd(self) -> AsyncSpritePath:
        """Return the configured working-directory path."""
        return self._new_path(self._working_dir)

    def path(self, *parts: str) -> AsyncSpritePath:
        """Create a path from one or more components."""
        if not parts:
            return self.cwd
        return self._new_path(posixpath.join(*parts))
