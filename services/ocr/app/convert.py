"""Converts Office documents to PDF with LibreOffice, using the service's own profile.

The profile has macros turned off. Each conversion is killed, with its whole process tree, when it
runs longer than OCR_TIMEOUT_SECONDS.
"""

import asyncio
import os
import subprocess
from pathlib import Path

from app.config import Settings

WORD_AND_SLIDES = {"doc", "docx", "ppt", "pptx"}
SPREADSHEETS = {"xls", "xlsx"}

# Macro security level 3 is "high"; macros are also switched off outright.
REGISTRY_MODIFICATIONS = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" \
xmlns:xs="http://www.w3.org/2001/XMLSchema" \
xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting">\
<prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting">\
<prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
</oor:items>
"""

LO_SHEETS_SCRIPT = Path(__file__).with_name("lo_sheets.py")


class ExtractError(Exception):
    """An error the service reports to the caller as {"error": code, "message": ...}."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def profile_dir(settings: Settings) -> Path:
    return settings.model_cache_dir / "lo-profile"


def ensure_profile(settings: Settings) -> Path:
    """Create the profile on first use. LibreOffice keeps these two settings when it rewrites it."""
    profile = profile_dir(settings)
    registry = profile / "user" / "registrymodifications.xcu"
    if not registry.exists():
        registry.parent.mkdir(parents=True, exist_ok=True)
        registry.write_text(REGISTRY_MODIFICATIONS, encoding="utf-8", newline="\n")
    return profile


def kill_tree(pid: int) -> None:
    subprocess.run(
        ["taskkill", "/PID", str(pid), "/T", "/F"],
        capture_output=True,
        check=False,
        timeout=30,
    )


def kill_profile_processes(profile: Path) -> None:
    """Kill any LibreOffice process still running with this service's profile.

    A conversion killed very early can leave a process that was started just after taskkill
    listed the tree. Its parent is gone, so only its command line (which names the profile)
    identifies it. LibreOffice windows the user has open use another profile and are not touched.
    """
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name like 'soffice%'\" | "
        "Where-Object { $_.CommandLine -and "
        "$_.CommandLine.Contains($env:TASKMASTER_LO_PROFILE) } | "
        "ForEach-Object { taskkill /PID $_.ProcessId /T /F | Out-Null }"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        env={**os.environ, "TASKMASTER_LO_PROFILE": profile.as_uri()},
        capture_output=True,
        check=False,
        timeout=60,
    )


def _run(command: list[str], timeout: float, profile: Path) -> int:
    """Run a command; on timeout kill its process tree. Returns the exit code."""
    process = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        return process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(process.pid)
        process.wait()
        kill_profile_processes(profile)
        raise ExtractError(504, "timeout", "The conversion took too long") from None


def _convert_command(settings: Settings, profile: Path, source: Path, outdir: Path) -> list[str]:
    return [
        str(settings.soffice_path),
        "--headless",
        "--norestore",
        "--nolockcheck",
        "--nodefault",
        "--nofirststartwizard",
        f"-env:UserInstallation={profile.as_uri()}",
        "--convert-to",
        "pdf",
        "--outdir",
        str(outdir),
        str(source),
    ]


def _sheets_command(settings: Settings, profile: Path, source: Path, target: Path) -> list[str]:
    lo_python = settings.soffice_path.parent / "python.exe"
    return [
        str(lo_python),
        str(LO_SHEETS_SCRIPT),
        str(settings.soffice_path),
        profile.as_uri(),
        str(source),
        str(target),
    ]


async def to_pdf(settings: Settings, source: Path, extension: str, workdir: Path) -> Path:
    """Convert source (inside workdir) to a PDF and return its path."""
    profile = ensure_profile(settings)
    outdir = workdir / "converted"
    outdir.mkdir()
    target = outdir / f"{source.stem}.pdf"
    if extension in SPREADSHEETS:
        command = _sheets_command(settings, profile, source, target)
    else:
        command = _convert_command(settings, profile, source, outdir)
    # The server runs on a selector event loop, which cannot start subprocesses on Windows,
    # so the process runs in a thread.
    code = await asyncio.to_thread(_run, command, settings.ocr_timeout_seconds, profile)
    if code != 0 or not target.exists():
        raise ExtractError(422, "conversion_failed", "LibreOffice could not convert this file")
    return target
