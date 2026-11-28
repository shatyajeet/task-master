"""Converts a spreadsheet to PDF, one page wide, in landscape. Run by convert.py with LibreOffice's
own Python (program\\python.exe), because only that Python can import `uno`.

    python.exe lo_sheets.py <soffice.exe> <profile file URL> <source> <target.pdf>

It starts LibreOffice with the service's profile, opens the workbook hidden, changes the page style
of every sheet, exports with calc_pdf_Export and closes. It must not import anything outside
LibreOffice's Python.
"""

import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import uno  # type: ignore[import-not-found]  # provided by LibreOffice's Python
from com.sun.star.beans import PropertyValue  # type: ignore[import-not-found]
from com.sun.star.connection import NoConnectException  # type: ignore[import-not-found]


def prop(name, value):
    item = PropertyValue()
    item.Name = name
    item.Value = value
    return item


def connect(pipe: str, process, deadline: float):
    context = uno.getComponentContext()
    resolver = context.ServiceManager.createInstanceWithContext(
        "com.sun.star.bridge.UnoUrlResolver", context
    )
    while True:
        if process.poll() is not None:
            raise SystemExit("LibreOffice exited before the connection was made")
        try:
            return resolver.resolve(f"uno:pipe,name={pipe};urp;StarOffice.ComponentContext")
        except NoConnectException:
            if time.monotonic() > deadline:
                raise SystemExit("Could not connect to LibreOffice") from None
            time.sleep(0.2)


def fit_one_page_wide(document) -> None:
    styles = document.StyleFamilies.getByName("PageStyles")
    for sheet in document.Sheets:
        style = styles.getByName(sheet.PageStyle)
        style.IsLandscape = True
        if style.Width < style.Height:
            width, height = style.Width, style.Height
            style.Width, style.Height = height, width
        style.ScaleToPagesX = 1
        style.ScaleToPagesY = 0


def main(soffice: str, profile_url: str, source: str, target: str) -> None:
    pipe = f"taskmaster-{uuid.uuid4().hex}"
    process = subprocess.Popen(
        [
            soffice,
            "--headless",
            "--norestore",
            "--nolockcheck",
            "--nodefault",
            "--nofirststartwizard",
            f"-env:UserInstallation={profile_url}",
            f"--accept=pipe,name={pipe};urp;",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    desktop = None
    try:
        context = connect(pipe, process, time.monotonic() + 60)
        desktop = context.ServiceManager.createInstanceWithContext(
            "com.sun.star.frame.Desktop", context
        )
        document = desktop.loadComponentFromURL(
            Path(source).as_uri(), "_blank", 0, (prop("Hidden", True), prop("ReadOnly", True))
        )
        if document is None:
            raise SystemExit("LibreOffice could not open the workbook")
        try:
            fit_one_page_wide(document)
            document.storeToURL(Path(target).as_uri(), (prop("FilterName", "calc_pdf_Export"),))
        finally:
            document.close(True)
    finally:
        try:
            if desktop is not None:
                desktop.terminate()
        except Exception:
            pass
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()


if __name__ == "__main__":
    if len(sys.argv) != 5:
        raise SystemExit(__doc__)
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    main(*sys.argv[1:])
