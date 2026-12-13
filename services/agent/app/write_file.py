"""`write_file`: write one text file inside WRITE_DIR, and nowhere else.

A path is checked twice. `check_path` refuses anything that could name a place outside the
folder or a Windows device: an absolute path, `..`, a drive letter, a UNC prefix, a `:`, a NUL
character or a reserved name such as `con.txt`. Then the target is resolved, which follows
symlinks and junctions, and must still be inside the folder.

The file is written to a temporary file next to the target, flushed to disk, then renamed over
the target. A repeat of the same call produces the same file; nothing is ever appended.
"""

import os
import re
from pathlib import Path, PureWindowsPath
from typing import Any

MAX_CONTENT_CHARS = 1_000_000
RESERVED_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [f"COM{n}" for n in range(1, 10)]
    + [f"LPT{n}" for n in range(1, 10)]
)


class PathRejected(ValueError):
    """The path could lead outside WRITE_DIR, or names a Windows device."""


def check_path(path: str) -> str:
    """Return the path unchanged if it is a plain relative path, else raise `PathRejected`."""
    if not path.strip():
        raise PathRejected("The path is empty.")
    if "\0" in path:
        raise PathRejected("The path contains a NUL character.")
    if ":" in path:
        raise PathRejected("The path contains a ':' (a drive letter or a stream name).")
    if path.startswith(("\\\\", "//")):
        raise PathRejected("UNC paths are not allowed.")
    pure = PureWindowsPath(path)
    if pure.anchor or pure.drive or pure.root:
        raise PathRejected("The path must be relative to the output folder.")
    if ".." in path:
        raise PathRejected("The path must not contain '..'.")
    for part in pure.parts:
        # Windows ignores an extension and trailing dots and spaces here: `con.txt` is `CON`.
        if part.split(".")[0].rstrip(" .").upper() in RESERVED_NAMES:
            raise PathRejected(f"{part!r} is a reserved Windows name.")
    return path


def resolve_target(write_dir: Path, path: str) -> tuple[Path, Path]:
    """The resolved target, and the resolved folder it must be inside."""
    check_path(path)
    root = write_dir.resolve()
    target = (write_dir / path).resolve()
    if not target.is_relative_to(root) or target == root:
        raise PathRejected("The path leads outside the output folder.")
    return target, root


def _temp_name(name: str, tool_call_id: str) -> str:
    # A tool call ID comes from the model, so keep only characters that are safe in a filename.
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", tool_call_id)
    return f".{name}.tmp-{safe_id}"


def write_file(write_dir: Path, path: str, content: str, tool_call_id: str) -> dict[str, Any]:
    """Write `content` as UTF-8 to `path` inside `write_dir`, replacing any file there.

    Raises `PathRejected` for a refused path, and `OSError` if the file cannot be written.
    """
    target, root = resolve_target(write_dir, path)
    data = content.encode("utf-8")
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.parent / _temp_name(target.name, tool_call_id)
    try:
        with open(temp, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, target)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return {"path": target.relative_to(root).as_posix(), "bytes": len(data)}
