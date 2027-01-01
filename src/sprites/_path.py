"""Pure path manipulation shared by sync and async filesystem handles."""

from __future__ import annotations

import posixpath
from pathlib import PurePosixPath
from typing import Any, Generic, List, Protocol, TypeVar, Union, cast


class _WorkingDirFilesystem(Protocol):
    _working_dir: str


PathT = TypeVar("PathT", bound="_SpritePathBase[Any, Any]")
FilesystemT = TypeVar("FilesystemT", bound=_WorkingDirFilesystem)
PathOperand = Union[str, "_SpritePathBase[Any, Any]"]


def _lexical_path(path: str) -> str:
    """Normalize dots and separators, but keep parent components."""
    return str(PurePosixPath(path)) if ".." in path else posixpath.normpath(path)


class _SpritePathBase(Generic[PathT, FilesystemT]):
    """Path operations that do not perform remote I/O."""

    # Only paths derived from relative_to() need special handling.
    _origin = ""

    def __init__(self, filesystem: FilesystemT, path: str):
        self._fs = filesystem
        # Remote operations use _path. A relative_to() result keeps its
        # lexical spelling separately so joining it won't replace the base.
        if not path or path[0] != "/":
            path = path or "."
            if filesystem._working_dir == "/":
                path = "/" + path
            else:
                path = posixpath.join(filesystem._working_dir, path)
        self._path = self._lexical = posixpath.normpath(path)

    def _rebased(self, path: str) -> None:
        """The destination already includes its working directory."""
        if not path.startswith("/"):
            self._origin = "rebased"
            self._path = self._lexical = posixpath.normpath(path)
        if ".." in path or path.startswith("//"):
            self._origin = "rebased"
            self._lexical = str(PurePosixPath(path))

    def _new_relative(self, path: str) -> PathT:
        """Resolve a relative path for direct I/O only."""
        result = cast(PathT, type(self)(self._fs, path))
        result._origin = "relative"
        result._lexical = path
        return result

    def _new(self, path: str, *, rebase: bool = False) -> PathT:
        """Keep relative spellings across path operations."""
        if self._origin == "relative" and not path.startswith("/"):
            return self._new_relative(_lexical_path(path))
        result = cast(PathT, type(self)(self._fs, path))
        if rebase or self._origin:
            result._rebased(path)
        return result

    def _from_operand(self: PathT, operand: _SpritePathBase[Any, Any]) -> PathT:
        """Resolve a relative operand on the receiving filesystem."""
        if operand._origin == "rebased" and operand._fs is self._fs:
            self._rebased(operand._lexical)
        elif operand._origin:
            self._rebased(self._path)
        return self

    def _target_result(self, target: PathOperand, path: str, result: PathT) -> PathT:
        """Keep a copy or rename destination usable without resolving it twice."""
        if not path.startswith("/") and (
            self._origin or (isinstance(target, _SpritePathBase) and target._origin)
        ):
            result._rebased(posixpath.normpath(path))
        return result

    def __truediv__(self, other: PathOperand) -> PathT:
        """Join this path with another path component."""
        if isinstance(other, _SpritePathBase):
            if other._lexical[0] == "/":
                result = cast(PathT, type(self)(self._fs, other._path))
                result._lexical = other._lexical
                result._origin = other._origin
                return result
            return self._new(
                posixpath.join(self._lexical, other._lexical),
                rebase=bool(other._origin),
            )
        other = str(other)
        if other and other[0] == "/":
            return cast(PathT, type(self)(self._fs, other))
        path = posixpath.join(self._lexical, other)
        if not self._origin:
            return cast(PathT, type(self)(self._fs, path))
        return self._new(path)

    def __rtruediv__(self, other: str) -> PathT:
        """Join a string path on the left of this path."""
        if (
            isinstance(other, str)
            and self._lexical[0] == "/"
            and self._lexical == self._path
        ):
            return cast(PathT, type(self)(self._fs, self._path))
        return self._new(posixpath.join(other, self._lexical))

    def __str__(self) -> str:
        return self._lexical

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self._lexical!r})"

    def __fspath__(self) -> str:
        return self._lexical

    def __eq__(self, other: Any) -> bool:
        return (
            type(self) is type(other)
            and self._path == other._path
            and self._lexical == other._lexical
            and self._fs is other._fs
        )

    def __hash__(self) -> int:
        return hash(self._lexical)

    @property
    def name(self) -> str:
        """Return the final path component."""
        if self._lexical == "." and self._origin:
            return ""
        return self._lexical[self._lexical.rfind("/") + 1 :]

    @property
    def stem(self) -> str:
        """Return the final component without its last suffix."""
        dot_idx = self.name.rfind(".")
        return self.name[:dot_idx] if dot_idx > 0 else self.name

    @property
    def suffix(self) -> str:
        """Return the final component's last suffix."""
        dot_idx = self.name.rfind(".")
        return self.name[dot_idx:] if dot_idx > 0 else ""

    @property
    def suffixes(self) -> List[str]:
        """Return all suffixes on the final path component."""
        name = self.name[1:] if self.name.startswith(".") else self.name
        parts = name.split(".")
        return ["." + part for part in parts[1:]]

    @property
    def parent(self) -> PathT:
        """Return the logical parent path."""
        parent = posixpath.dirname(self._lexical)
        if not self._origin:
            return cast(PathT, type(self)(self._fs, parent or "/"))
        return self._new(parent or ".")

    @property
    def parents(self) -> List[PathT]:
        """Return all logical parents through the root."""
        if self._origin:
            return [self._new(str(p)) for p in PurePosixPath(self._lexical).parents]
        parents = []
        current = self.parent
        while current._path != "/" and current._path != self._path:
            parents.append(current)
            current = current.parent
        if current._path == "/":
            parents.append(current)
        return parents

    @property
    def parts(self) -> tuple:
        """Return the individual path components."""
        if self._lexical == "." and self._origin:
            return ()
        if self._lexical == "/":
            return ("/",)
        parts = self._lexical.split("/")
        if parts[0] == "":
            parts[0] = "/"
        return tuple(part for part in parts if part)

    def is_absolute(self) -> bool:
        """Return whether this path is absolute."""
        return self._lexical.startswith("/")

    def is_relative_to(self, other: PathOperand) -> bool:
        """Return whether this path is within another path."""
        path = self._lexical
        if type(other) is type(self):
            # Both paths already have canonical separators and dot components.
            base = other._lexical
            if path.startswith(base + "/"):
                return base != "/"
            if path == base:
                return True
            if len(base) > 2:  # Not a root or the current directory.
                return False
        else:
            base = str(other)
            if base == "/":
                return path[0] == "/" and (path == "/" or path[1] != "/")
            if path.startswith(base):
                if path == base or (
                    base and (path[len(base)] == "/" or base[-1] == "/")
                ):
                    return True
                if base and base[-1] != ".":
                    return False
            # A miss may be a differently spelled ancestor (e.g. /app/./data).
            elif base[-1] != "/" and "." not in base and "//" not in base:
                return False
            base = _lexical_path(base)
        if base == ".":
            return not self.is_absolute()
        if base == "/":
            return path.startswith("/") and not path.startswith("//")
        if base == "//":
            return path.startswith("//")
        return path == base or path.startswith(base + "/")

    def joinpath(self, *others: PathOperand) -> PathT:
        """Combine this path with one or more path components."""
        result = cast(PathT, self)
        for other in others:
            result = result / other
        return result

    def with_name(self, name: str) -> PathT:
        """Return a path with the final component replaced."""
        return self._new(posixpath.join(posixpath.dirname(self._lexical), name))

    def with_stem(self, stem: str) -> PathT:
        """Return a path with the final component's stem replaced."""
        return self.with_name(stem + self.suffix)

    def with_suffix(self, suffix: str) -> PathT:
        """Return a path with the final component's suffix replaced."""
        return self.with_name(self.stem + suffix)

    def relative_to(self, other: PathOperand) -> PathT:
        """Return this path relative to another path.

        Joining the result to another directory uses the relative path.
        Direct I/O still resolves it against the filesystem working directory.

        Raises:
            ValueError: If this path is not within ``other``.
        """
        if not self.is_relative_to(other):
            raise ValueError(f"{self._lexical} is not relative to {other}")
        base = (
            other._lexical if type(other) is type(self) else _lexical_path(str(other))
        )
        start = 0 if base == "." else len(base)
        return self._new_relative(self._lexical[start:].lstrip("/") or ".")
