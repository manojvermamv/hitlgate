"""Files shown to the approver before a decision.

A path can be rewritten while a human is looking at the preview, so each file is
pinned by its SHA-256 when the request is created. The channel refuses to send
different bytes, and the caller can check again just before using the file.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

MAX_FILES = 10


@dataclass(frozen=True)
class FileRef:
    name: str
    path: str
    size: int
    sha256: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def label(self) -> str:
        return f"{self.name} ({_size(self.size)}, sha256 {self.sha256[:12]})"

    def read(self) -> bytes:
        """The recorded bytes, or ValueError when the file is no longer the same."""
        try:
            with Path(self.path).open("rb") as stream:
                data = stream.read(self.size + 1)
        except OSError as exc:
            raise ValueError(f"cannot read {self.name}: {exc.strerror}") from exc
        if len(data) != self.size or hashlib.sha256(data).hexdigest() != self.sha256:
            raise ValueError(f"{self.name} changed after the request was created")
        return data

    def unchanged(self) -> bool:
        try:
            return _digest(Path(self.path)) == self.sha256
        except OSError:
            return False


def collect_files(paths: Sequence[str | os.PathLike[str]] | None, max_size: int) -> tuple[FileRef, ...]:
    """Validate and fingerprint local files before anything is sent."""
    if not paths:
        return ()
    if isinstance(paths, (str, os.PathLike)):
        raise ValueError("files must be a list of paths")
    if not max_size:
        raise ValueError("this channel cannot show files")
    if len(paths) > MAX_FILES:
        raise ValueError(f"at most {MAX_FILES} files can be shown with one request")
    found = []
    for raw in paths:
        path = Path(raw).expanduser().absolute()
        # Control and direction characters could disguise the name in the prompt.
        name = "".join(c if c.isprintable() else "_" for c in path.name)
        if not path.is_file():
            raise ValueError(f"no such file: {raw}")
        try:
            size = path.stat().st_size
            if not size:
                raise ValueError(f"{name} is empty")
            if size > max_size:
                raise ValueError(
                    f"{name} is {_size(size)} but this channel accepts up to {_size(max_size)}. "
                    "Use a smaller preview copy, or details_url for the full file."
                )
            found.append(FileRef(name, str(path), size, _digest(path)))
        except OSError as exc:
            raise ValueError(f"cannot read {name}: {exc.strerror}") from exc
    return tuple(found)


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _size(count: int) -> str:
    if count < 1000:
        return f"{count} B"
    if count < 1_000_000:
        return f"{count / 1000:.1f} KB"
    return f"{count / 1_000_000:.1f} MB"
