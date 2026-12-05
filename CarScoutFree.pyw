from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

ROOT = Path(__file__).resolve().parent
INTERNAL = ROOT / "_internal"
sys.path.insert(0, str(INTERNAL))


def _ensure_dependencies() -> bool:
    try:
        import requests  # noqa: F401
        import bs4  # noqa: F401
        import pydantic  # noqa: F401
        import PIL  # noqa: F401
        import pypdf  # noqa: F401
        return True
    except Exception:
        pass

    if getattr(sys, 'frozen', False):
        return False

    python_exe = Path(sys.executable)
    if python_exe.name.lower() == "pythonw.exe":
        normal = python_exe.with_name("python.exe")
        if normal.exists():
            python_exe = normal
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    cmd = [
        str(python_exe), "-m", "pip", "install", "--user",
        "requests>=2.32,<3", "beautifulsoup4>=4.13,<5", "pydantic>=2.11,<3", "pillow>=11,<13", "pypdf>=5,<7",
    ]
    try:
        result = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            timeout=240,
        )
        if result.returncode != 0:
            return False
        import requests  # noqa: F401
        import bs4  # noqa: F401
        import pydantic  # noqa: F401
        import PIL  # noqa: F401
        import pypdf  # noqa: F401
        return True
    except Exception:
        return False


if getattr(sys, "frozen", False) and len(sys.argv) in (6, 7) and sys.argv[1] == "--apply-update":
    from app.updater import apply_update
    try:
        apply_update(sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5], smoke="--smoke-test" in sys.argv[6:])
    except Exception as exc:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk(); root.withdraw()
        messagebox.showerror("CarScout update", str(exc), parent=root)
        root.destroy()
        raise SystemExit(1)
    raise SystemExit(0)

if not _ensure_dependencies():
    import tkinter as tk
    from tkinter import messagebox
    root = tk.Tk(); root.withdraw()
    messagebox.showerror(
        "CarScout Free",
        "CarScout could not install its Python dependencies automatically.\n\n"
        "Make sure Python 3.11+ and pip are installed, then open CarScoutFree.pyw again.",
    )
    root.destroy()
    raise SystemExit(1)

from desktop_app import CarScoutApp

if __name__ == "__main__":
    app = CarScoutApp()
    if "--smoke-test" in sys.argv:
        from app import bulk_catalog, owned_catalog
        if sum(bulk_catalog.stats().values()) < 700 or owned_catalog.stats() < 180:
            app._on_close()
            raise SystemExit("Bundled catalog is missing or incomplete")
        # Verify the frozen PDF parser still works without collecting its entire package.
        import io
        from pypdf import PdfReader, PdfWriter
        writer=PdfWriter();writer.add_blank_page(width=72,height=72)
        buffer=io.BytesIO();writer.write(buffer);buffer.seek(0)
        if len(PdfReader(buffer).pages)!=1:
            app._on_close()
            raise SystemExit("PDF parser smoke test failed")
        from zipfile import ZipFile
        from app.connector_export import CONNECTOR_FILES, connector_zip
        with ZipFile(io.BytesIO(connector_zip())) as connector:
            if set(connector.namelist()) != set(CONNECTOR_FILES) or connector.testzip() is not None:
                app._on_close()
                raise SystemExit("Bundled browser connector smoke test failed")
        from app.marketplace_import import inspect_candidate, mount
        from tkinter import ttk
        from desktop_app import DARK
        fixture=inspect_candidate("https://www.facebook.com/marketplace/item/123/","2020 Toyota Camry","Actual price $18000",500,50000,"Las Vegas","NV")
        if fixture.vehicle is None or fixture.vehicle.price!=18000:
            app._on_close()
            raise SystemExit("Marketplace validator smoke test failed")
        top=ttk.Frame(app)
        panel=mount(top,app,DARK)
        app.update_idletasks()
        panel.destroy();top.destroy()
        app.after(1800, app._on_close)
    if len(sys.argv) in (3, 4) and sys.argv[1] == "--updated-marker":
        from app.updater import mark_ready
        app.after(750, lambda: mark_ready(sys.argv[2]))
    app.mainloop()
