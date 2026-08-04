"""Validated, host-local paths for the inactive research workspace.

The workspace is deliberately outside the repository and outside common sync
roots.  Merely importing this module, asking for the default path, or creating
a :class:`WorkspacePaths` value never creates a directory.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Mapping


class WorkspacePathError(ValueError):
    """Raised when a workspace root or logical path violates containment."""


_SYNC_COMPONENTS = frozenset(
    {
        "box",
        "box sync",
        "dropbox",
        "google drive",
        "googledrive",
        "icloud drive",
        "icloudrive",
        "onedrive",
        "syncthing",
    }
)
_URI_OR_NETWORK_PREFIX = re.compile(
    r"^(?:[a-z][a-z0-9+.-]*://|smb:|nfs:|afp:)", re.IGNORECASE
)


def _platform_family(platform_name: str | None) -> str:
    value = (platform_name or sys.platform).casefold()
    if value.startswith("win"):
        return "windows"
    if value.startswith("linux"):
        return "linux"
    raise WorkspacePathError(f"unsupported workspace platform: {platform_name or sys.platform}")


def default_workspace_root(
    *,
    platform_name: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Return the platform default without creating or validating it."""

    env = os.environ if environ is None else environ
    family = _platform_family(platform_name)
    if family == "windows":
        local_app_data = env.get("LOCALAPPDATA")
        if not local_app_data:
            home = env.get("USERPROFILE") or str(Path.home())
            local_app_data = str(Path(home) / "AppData" / "Local")
        base = Path(local_app_data).expanduser()
        return base / "VectorMosaic" / "mathematical_research" / "projects" / "riemann_hypothesis"

    state_home = env.get("XDG_STATE_HOME")
    base = Path(state_home).expanduser() if state_home else Path.home() / ".local" / "state"
    return base / "vector_mosaic" / "mathematical_research" / "projects" / "riemann_hypothesis"


def _lexical_components(raw: str) -> tuple[str, ...]:
    # Parse both grammars.  This prevents a Windows traversal or sync marker
    # from being hidden when a fixture is inspected on Linux, and vice versa.
    components: list[str] = []
    for pure in (PureWindowsPath(raw), PurePosixPath(raw.replace("\\", "/"))):
        for part in pure.parts:
            normalized = part.rstrip("\\/")
            if normalized and normalized not in {pure.anchor, pure.drive}:
                components.append(normalized.casefold())
    return tuple(components)


def _assert_not_inside_git(resolved: Path) -> None:
    for candidate in (resolved, *resolved.parents):
        marker = candidate / ".git"
        if marker.exists():
            raise WorkspacePathError(
                f"workspace root must be outside every Git worktree: {resolved}"
            )


def _is_reparse_point(path: Path) -> bool:
    """Return true for symlinks, Windows junctions, or other reparse points."""

    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        if callable(is_junction) and is_junction():
            return True
        attributes = getattr(path.lstat(), "st_file_attributes", 0)
        return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    except FileNotFoundError:
        return False


def _assert_no_reparse_chain(path: Path) -> None:
    existing: list[Path] = []
    cursor = path
    while True:
        if cursor.exists() or cursor.is_symlink():
            existing.append(cursor)
        if cursor.parent == cursor:
            break
        cursor = cursor.parent
    for candidate in reversed(existing):
        if _is_reparse_point(candidate):
            raise WorkspacePathError(
                f"workspace root cannot traverse a symlink or reparse point: {candidate}"
            )


def validate_workspace_root(root: str | os.PathLike[str]) -> Path:
    """Return one resolved local root or raise before any filesystem mutation."""

    raw = os.fspath(root)
    if not isinstance(raw, str) or not raw.strip():
        raise WorkspacePathError("workspace root must be a non-empty path")
    raw = raw.strip()
    if _URI_OR_NETWORK_PREFIX.match(raw) or raw.startswith(("\\\\", "//")):
        raise WorkspacePathError("workspace root must be a local filesystem path")

    windows = PureWindowsPath(raw)
    native = Path(raw).expanduser()
    if not native.is_absolute() and not windows.is_absolute():
        raise WorkspacePathError("workspace root must be absolute; cwd inference is forbidden")

    components = _lexical_components(raw)
    if any(part in {".", ".."} for part in components):
        raise WorkspacePathError("workspace root cannot contain traversal components")
    if "artifacts" in components:
        raise WorkspacePathError("workspace root cannot be inside artifacts/**")
    if any(part in _SYNC_COMPONENTS or part.startswith("onedrive - ") for part in components):
        raise WorkspacePathError("workspace root cannot be inside a known sync location")

    normalized_slashes = raw.replace("\\", "/").casefold()
    if normalized_slashes.startswith("/net/") or normalized_slashes.startswith("/afs/"):
        raise WorkspacePathError("workspace root cannot be inside a known network location")
    if "/gvfs/smb-share:" in normalized_slashes:
        raise WorkspacePathError("workspace root cannot be inside a mounted network share")

    lexical = native.absolute()
    _assert_no_reparse_chain(lexical)
    resolved = native.resolve(strict=False)
    _assert_not_inside_git(lexical)
    _assert_not_inside_git(resolved)
    return resolved


def normalize_logical_path(value: str | PurePosixPath) -> str:
    """Return one canonical relative POSIX path used by persisted records."""

    raw = str(value)
    if not raw or "\\" in raw or "\x00" in raw:
        raise WorkspacePathError("logical paths must be non-empty POSIX paths")
    pure = PurePosixPath(raw)
    if not pure.parts or pure.as_posix() == ".":
        raise WorkspacePathError("logical paths must identify a child of the workspace root")
    if pure.is_absolute() or raw.startswith("/"):
        raise WorkspacePathError("logical paths cannot be absolute")
    if any(part in {"", ".", ".."} for part in pure.parts):
        raise WorkspacePathError("logical paths cannot contain traversal components")
    if any(":" in part for part in pure.parts):
        raise WorkspacePathError("logical paths cannot contain drive or URI syntax")
    return pure.as_posix()


def _physical_identity(path: Path) -> str:
    identity: dict[str, object] = {"physical_path": os.path.normcase(str(path))}
    try:
        root_stat = path.stat()
    except FileNotFoundError:
        pass
    else:
        identity.update({"device": root_stat.st_dev, "inode": root_stat.st_ino})
    return hashlib.sha256(repr(sorted(identity.items())).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class WorkspacePaths:
    """All filesystem locations owned by one local workspace instance."""

    root: Path
    requested_root: Path = field(init=False, repr=False, compare=False)
    _root_identity: str = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        supplied = Path(self.root).expanduser()
        resolved = validate_workspace_root(supplied)
        requested = supplied.absolute()
        object.__setattr__(self, "requested_root", requested)
        object.__setattr__(self, "root", resolved)
        object.__setattr__(self, "_root_identity", _physical_identity(resolved))

    @classmethod
    def from_root(cls, root: str | os.PathLike[str]) -> "WorkspacePaths":
        return cls(Path(root))

    @classmethod
    def default(
        cls,
        *,
        platform_name: str | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> "WorkspacePaths":
        return cls(default_workspace_root(platform_name=platform_name, environ=environ))

    @property
    def database(self) -> Path:
        return self.root / "workspace.sqlite3"

    @property
    def cas_sha256(self) -> Path:
        return self.root / "cas" / "sha256"

    @property
    def staging(self) -> Path:
        return self.root / "staging"

    @property
    def backups(self) -> Path:
        return self.root / "backups"

    @property
    def recovery(self) -> Path:
        return self.root / "recovery"

    @property
    def root_identity(self) -> str:
        """Return an opaque host binding without persisting the absolute path."""

        return self._root_identity

    def revalidate_physical(
        self,
        *,
        require_root: bool = False,
        require_database: bool = False,
    ) -> None:
        """Recheck the physical root and every store-owned direct child."""

        current = validate_workspace_root(self.requested_root)
        if current != self.root:
            raise WorkspacePathError("workspace physical root binding changed")
        if require_root and not self.root.is_dir():
            raise WorkspacePathError("workspace root is missing or is not a directory")
        if self.root.exists() and _physical_identity(self.root) != self._root_identity:
            raise WorkspacePathError("workspace physical root identity changed")
        if self.root.exists() and (_is_reparse_point(self.root) or not self.root.is_dir()):
            raise WorkspacePathError("workspace root is not a plain local directory")
        owned_directories = (self.cas_sha256, self.staging, self.backups, self.recovery)
        for child in owned_directories:
            if child.exists() or child.is_symlink():
                if _is_reparse_point(child) or not child.is_dir():
                    raise WorkspacePathError(
                        f"workspace-owned directory is not a plain directory: {child.name}"
                    )
                if child.resolve(strict=True).parent not in {
                    self.root,
                    self.root / "cas",
                }:
                    raise WorkspacePathError("workspace-owned directory escaped its physical root")
        if self.database.exists() or self.database.is_symlink():
            if _is_reparse_point(self.database) or not self.database.is_file():
                raise WorkspacePathError("workspace database is not a plain local file")
            if self.database.resolve(strict=True).parent != self.root:
                raise WorkspacePathError("workspace database escaped its physical root")
        elif require_database:
            raise WorkspacePathError("workspace database is missing")

    def resolve_logical(self, logical_path: str | PurePosixPath) -> Path:
        """Resolve a persisted logical path and prove it remains under root."""

        normalized = normalize_logical_path(logical_path)
        candidate = (self.root / Path(*PurePosixPath(normalized).parts)).resolve(strict=False)
        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise WorkspacePathError("logical path escapes the workspace root") from exc
        return candidate

    def logical_from_path(self, path: str | os.PathLike[str]) -> str:
        """Convert a contained host path into canonical persisted form."""

        candidate = Path(path).expanduser().resolve(strict=False)
        try:
            relative = candidate.relative_to(self.root)
        except ValueError as exc:
            raise WorkspacePathError("path is outside the workspace root") from exc
        return normalize_logical_path(PurePosixPath(*relative.parts))

    def cas_path(self, sha256_hex: str) -> Path:
        digest = sha256_hex.casefold()
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise WorkspacePathError("CAS digest must be 64 lowercase hexadecimal characters")
        return self.resolve_logical(f"cas/sha256/{digest[:2]}/{digest[2:]}")
