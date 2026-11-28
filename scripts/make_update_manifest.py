import hashlib
import json
import runpy
import sys
from pathlib import Path

info = runpy.run_path(str(Path(__file__).resolve().parents[1] / "_internal/app/build_info.py"))
p = Path(sys.argv[1])
with p.open("rb") as f:
    digest = hashlib.file_digest(f, "sha256").hexdigest()
m = dict(schema=1, version=info["VERSION"], build=info["BUILD"], commit=info["COMMIT"],
         asset="CarScout.exe", platform="windows-x64", size=p.stat().st_size, sha256=digest)
p.with_name("update.json").write_text(json.dumps(m, indent=2), encoding="utf-8")
