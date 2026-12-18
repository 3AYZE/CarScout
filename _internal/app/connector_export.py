"""Export the exact browser connector bundled with this desktop build."""
from __future__ import annotations

import io
import os
from pathlib import Path
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

CONNECTOR_FILES = ("manifest.json", "links.js", "worker.js", "content.js", "popup.html", "popup.js", "README.md")


def connector_zip() -> bytes:
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    folder = root / "browser-connector"
    output = io.BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name in CONNECTOR_FILES:
            archive.writestr(name, (folder / name).read_bytes())
    return output.getvalue()


def save_connector_zip(destination: Path) -> None:
    data = connector_zip()
    # Do not replace an existing destination unless the complete ZIP is ready.
    fd, temporary = tempfile.mkstemp(prefix=".carscout-connector-", suffix=".zip", dir=destination.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.replace(temporary, destination)
    finally:
        Path(temporary).unlink(missing_ok=True)
