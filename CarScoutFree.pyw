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
    CarScoutApp().mainloop()
