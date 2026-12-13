"""`write_file`: refused paths (test 7), and how a file is written."""

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import ValidationError

from app import tools
from app import write_file as files

# The table of refused paths: each one could name a place outside WRITE_DIR, or a Windows device.
REJECTED_PATHS = [
    "..\\x",
    "../x",
    "a/../../x",
    "C:\\x",
    "C:x",
    "\\\\server\\x",
    "//server/x",
    "\\x",
    "/x",
    "con.txt",
    "CON",
    "a\\nul",
    "a/Com1.log",
    "lpt9",
    "prn.tar.gz",
    "nul .txt",
    "a:b",
    "a\0b",
    "",
    "   ",
]


@pytest.fixture
def folders():
    """An empty WRITE_DIR, and a folder outside it, both removed afterwards."""
    base = Path(tempfile.mkdtemp(prefix="taskmaster-write-"))
    write_dir, outside = base / "out", base / "outside"
    write_dir.mkdir()
    outside.mkdir()
    yield write_dir, outside
    shutil.rmtree(base, ignore_errors=True)


def make_junction(link: Path, target: Path) -> None:
    """A directory junction, which needs no administrator rights (unlike a symlink)."""
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True
    )


def every_file(folder: Path) -> list[str]:
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*"))


@pytest.mark.parametrize("path", REJECTED_PATHS)
def test_rejected_paths_are_refused(folders, path):
    write_dir, _ = folders

    with pytest.raises(files.PathRejected):
        files.check_path(path)
    with pytest.raises(files.PathRejected):
        files.write_file(write_dir, path, "x", "call_0")
    with pytest.raises(ValidationError):
        tools.WriteFileArgs(path=path, content="x")
    assert every_file(write_dir) == []


def test_a_junction_that_points_outside_is_refused(folders):
    write_dir, outside = folders
    make_junction(write_dir / "link", outside)
    assert (write_dir / "link").is_junction()

    files.check_path("link/x.txt")  # nothing wrong with the text of the path ...
    with pytest.raises(files.PathRejected, match="outside"):  # ... but it leads outside
        files.write_file(write_dir, "link/x.txt", "x", "call_0")
    with pytest.raises(files.PathRejected, match="outside"):
        files.write_file(write_dir, "link/deeper/x.txt", "x", "call_0")

    assert every_file(outside) == []


def test_a_junction_that_stays_inside_is_allowed(folders):
    write_dir, _ = folders
    (write_dir / "real").mkdir()
    make_junction(write_dir / "link", write_dir / "real")

    result = files.write_file(write_dir, "link/x.txt", "x", "call_0")

    assert result == {"path": "real/x.txt", "bytes": 1}
    assert (write_dir / "real" / "x.txt").read_text("utf-8") == "x"


def test_the_folder_itself_is_not_a_file(folders):
    write_dir, _ = folders
    for path in (".", "a/.."):
        with pytest.raises(files.PathRejected):
            files.write_file(write_dir, path, "x", "call_0")


def test_writes_utf8_and_creates_folders(folders):
    write_dir, _ = folders
    content = "Résumé: naïve café\nline two\r\n"

    result = files.write_file(write_dir, "notes\\2026/plan.md", content, "call_7")

    target = write_dir / "notes" / "2026" / "plan.md"
    assert target.read_bytes() == content.encode("utf-8")  # no newline translation
    assert result == {"path": "notes/2026/plan.md", "bytes": len(content.encode("utf-8"))}
    assert every_file(write_dir) == ["notes", "notes/2026", "notes/2026/plan.md"]  # no temp file


def test_overwrites_and_never_appends(folders):
    write_dir, _ = folders
    files.write_file(write_dir, "a.txt", "first version, longer", "call_1")
    files.write_file(write_dir, "a.txt", "second", "call_2")
    files.write_file(write_dir, "a.txt", "second", "call_2")  # a repeat of the same call

    assert (write_dir / "a.txt").read_text("utf-8") == "second"
    assert every_file(write_dir) == ["a.txt"]


def test_a_failed_write_leaves_no_temp_file(folders):
    write_dir, _ = folders
    (write_dir / "taken").mkdir()  # a folder where the file should go: the rename fails

    with pytest.raises(OSError):
        files.write_file(write_dir, "taken", "x", "call_0")

    assert every_file(write_dir) == ["taken"]


def test_the_temp_name_is_safe_whatever_the_call_id(folders):
    write_dir, _ = folders
    assert files._temp_name("a.txt", "call:1/../x") == ".a.txt.tmp-call_1____x"
    files.write_file(write_dir, "a.txt", "x", "call:1/../x")
    assert every_file(write_dir) == ["a.txt"]


def test_content_is_limited_to_a_million_characters():
    tools.WriteFileArgs(path="a.txt", content="x" * 1_000_000)
    with pytest.raises(ValidationError):
        tools.WriteFileArgs(path="a.txt", content="x" * 1_000_001)


async def test_the_tool_reports_refusals_and_failures(folders, settings):
    write_dir, outside = folders
    make_junction(write_dir / "link", outside)
    (write_dir / "taken").mkdir()
    ctx = tools.ToolContext(
        db=cast(Any, None),  # write_file never touches the database
        settings=settings.model_copy(update={"write_dir": write_dir}),
        workspace_id="w",
        thread_id="t",
        run_id="r",
        message_id="m",
        tool_call_id="call_0",
    )

    ok = await tools.write_file(ctx, tools.WriteFileArgs(path="b.txt", content="hi"))
    outside_link = await tools.write_file(ctx, tools.WriteFileArgs(path="link/x", content="x"))
    failed = await tools.write_file(ctx, tools.WriteFileArgs(path="taken", content="x"))

    assert ok == {"path": "b.txt", "bytes": 2}
    assert outside_link["error"] == "invalid_path"
    assert failed["error"] == "write_failed"
    assert failed["detail"]
    assert every_file(outside) == []
    assert tools.summarize("write_file", {}, ok) == "write_file: wrote b.txt"
