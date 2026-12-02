"""Opt-in Windows executable updates from a single GitHub rolling channel."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import requests

from .build_info import BUILD, COMMIT

REPO = "3AYZE/CarScout"
API = "https://api.github.com/repos/" + REPO
TAG = "rolling"
ASSET = "CarScout.exe"
MANIFEST = "update.json"
MAX_EXE = 150 * 1024 * 1024
MAX_ARCHIVE = MAX_EXE + 2 * 1024 * 1024
WORKFLOW = "windows.yml"
BRANCH = "codex/catalog-reliability-v024"

class AccessRequired(RuntimeError):
    pass

def available():
    return os.name == "nt" and getattr(sys, "frozen", False) and BUILD > 0

def _headers(token="", binary=False):
    h = {"Accept": "application/octet-stream" if binary else "application/vnd.github+json",
         "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "CarScout-Updater"}
    if token:
        h["Authorization"] = "Bearer " + token
    return h

def _check_response(r):
    if r.status_code in (401, 404):
        raise AccessRequired("The update channel is private or not yet published. Repository read access is required.")
    if r.status_code == 403:
        raise RuntimeError("GitHub denied access or rate-limited the update request.")
    r.raise_for_status()

def _asset(release, name):
    found = [a for a in release.get("assets", []) if a.get("name") == name and a.get("state") == "uploaded"]
    if len(found) != 1:
        raise RuntimeError("The update channel is being refreshed or is incomplete. Try again later.")
    a = found[0]
    if type(a.get("id")) is not int or a["id"] <= 0:
        raise ValueError("Invalid update asset ID.")
    return a

def _open_asset(asset, token):
    return requests.get(f"{API}/releases/assets/{asset['id']}", headers=_headers(token, True),
                        timeout=(8, 20), stream=True)

def validate_manifest(m, asset):
    if not isinstance(m, dict) or m.get("schema") != 1 or m.get("asset") != ASSET:
        raise ValueError("Unsupported update manifest.")
    if m.get("platform") != "windows-x64":
        raise ValueError("Incorrect update platform.")
    if type(m.get("build")) is not int or not 0 < m["build"] < 2**53:
        raise ValueError("Invalid build number.")
    if not isinstance(m.get("version"), str) or not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", m["version"]):
        raise ValueError("Invalid app version.")
    if not isinstance(m.get("commit"), str) or not re.fullmatch(r"[0-9a-f]{40}", m["commit"]):
        raise ValueError("Invalid build commit.")
    if not isinstance(m.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", m["sha256"]):
        raise ValueError("Invalid update checksum.")
    if type(m.get("size")) is not int or not 4096 <= m["size"] <= MAX_EXE or m["size"] != asset.get("size"):
        raise ValueError("Update file size does not match the manifest. Try again later.")
    digest = asset.get("digest")
    if digest and digest != "sha256:" + m["sha256"]:
        raise ValueError("Update checksum differs from GitHub asset metadata. Try again later.")
    return m

def newer(m, build=BUILD, commit=COMMIT):
    return m["build"] > build and m["commit"] != commit

def _check_release(token=""):
    with requests.get(f"{API}/releases/tags/{TAG}", headers=_headers(token), timeout=(8, 15)) as r:
        _check_response(r)
        release = r.json()
    meta, exe = _asset(release, MANIFEST), _asset(release, ASSET)
    if not 1 <= meta.get("size", 0) <= 16384:
        raise ValueError("Invalid update manifest size.")
    data = bytearray()
    with _open_asset(meta, token) as r:
        _check_response(r)
        for chunk in r.iter_content(4096):
            data.extend(chunk)
            if len(data) > 16384:
                raise ValueError("Update manifest too large.")
    m = validate_manifest(json.loads(data), exe)
    return (m, exe) if newer(m) else None

def _api_json(path, token, params=None):
    with requests.get(API + path, params=params, headers=_headers(token), timeout=(8, 15)) as r:
        _check_response(r)
        return r.json()

def _check_artifacts(token):
    payload = _api_json(f"/actions/workflows/{WORKFLOW}/runs", token,
                        {"branch": BRANCH, "status": "success", "event": "push", "per_page": 10})
    runs = sorted(payload.get("workflow_runs", []), key=lambda r: r.get("run_number", 0), reverse=True)
    for run in runs:
        if run.get("head_branch") != BRANCH or run.get("conclusion") != "success":
            continue
        number, commit, rid = run.get("run_number"), run.get("head_sha"), run.get("id")
        if type(number) is not int or type(rid) is not int or not isinstance(commit,str) or not re.fullmatch(r"[0-9a-f]{40}",commit):
            continue
        preview = {"build": number, "commit": commit}
        if not newer(preview):
            return None
        artifacts = _api_json(f"/actions/runs/{rid}/artifacts", token)
        for a in artifacts.get("artifacts", []):
            digest = a.get("digest") or ""
            if (a.get("name") == "CarScout-Windows" and not a.get("expired")
                    and type(a.get("id")) is int and type(a.get("size_in_bytes")) is int
                    and 1 <= a["size_in_bytes"] <= MAX_ARCHIVE
                    and re.fullmatch(r"sha256:[0-9a-f]{64}",digest)):
                return preview, {"kind":"artifact","id":a["id"],"size":a["size_in_bytes"],"digest":digest}
    return None

def check(token=""):
    # Prefer whichever verified channel has the higher build, including the
    # Actions artifact when release write access is unavailable.
    candidates, errors, successful = [], [], 0
    for provider in (_check_release, _check_artifacts):
        try:
            candidate = provider(token)
            successful += 1
            if candidate:
                candidates.append(candidate)
        except (RuntimeError, ValueError, requests.RequestException) as exc:
            errors.append(exc)
    if candidates:
        return max(candidates, key=lambda x: x[0]["build"])
    if successful:
        return None
    if any(isinstance(e,AccessRequired) for e in errors):
        raise AccessRequired("GitHub read access is required for the private update channel.")
    raise RuntimeError(str(errors[-1]) if errors else "Update channel unavailable.")

def sha256_file(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024*1024), b""):
            h.update(chunk)
    return h.hexdigest()

def verify_exe(path, size, digest):
    path = Path(path)
    if path.stat().st_size != size or sha256_file(path) != digest:
        raise ValueError("Downloaded executable failed integrity verification.")
    with path.open("rb") as f:
        if f.read(2) != b"MZ":
            raise ValueError("Downloaded file is not a Windows executable.")

def _receive(response, output, expected, cancel, limit=300):
    start, count = time.monotonic(), 0
    with response as r, Path(output).open("xb") as f:
        _check_response(r)
        for chunk in r.iter_content(256*1024):
            if cancel() or time.monotonic()-start > limit:
                raise TimeoutError("Update download cancelled or timed out.")
            count += len(chunk)
            if count > expected:
                raise ValueError("Update exceeds expected size.")
            f.write(chunk)
    if count != expected:
        raise ValueError("Incomplete update download.")

def unpack_artifact(archive, output, preview, cancel=lambda: False):
    with zipfile.ZipFile(archive) as z:
        if sorted(z.namelist()) != [ASSET, MANIFEST]:
            raise ValueError("Unexpected update archive contents.")
        meta, exe = z.getinfo(MANIFEST), z.getinfo(ASSET)
        if not 1 <= meta.file_size <= 16384 or not 4096 <= exe.file_size <= MAX_EXE:
            raise ValueError("Invalid update archive sizes.")
        manifest = validate_manifest(json.loads(z.read(meta)), {"size":exe.file_size})
        if manifest["build"] != preview["build"] or manifest["commit"] != preview["commit"]:
            raise ValueError("Update manifest does not match the verified workflow run.")
        count = 0
        with z.open(exe) as src, Path(output).open("xb") as dst:
            while True:
                if cancel():
                    raise TimeoutError("Update download cancelled.")
                chunk = src.read(256*1024)
                if not chunk:
                    break
                count += len(chunk)
                if count > manifest["size"]:
                    raise ValueError("Update exceeds expected size.")
                dst.write(chunk)
        verify_exe(output,manifest["size"],manifest["sha256"])
    return manifest

def download(m, asset, token="", cancel=lambda: False):
    if asset.get("kind") != "artifact":
        validate_manifest(m, asset)
    target = Path(sys.executable).resolve()
    stage = Path(tempfile.mkdtemp(prefix=".carscout-update-", dir=target.parent))
    output = stage / "new.exe"
    try:
        if asset.get("kind") == "artifact":
            archive = stage / "download.zip"
            response = requests.get(f"{API}/actions/artifacts/{asset['id']}/zip", headers=_headers(token), timeout=(8,20), stream=True)
            _receive(response, archive, asset["size"], cancel)
            if "sha256:" + sha256_file(archive) != asset["digest"]:
                raise ValueError("Workflow artifact failed integrity verification.")
            manifest = unpack_artifact(archive, output, m, cancel)
            m.update(manifest)
            archive.unlink()
        else:
            _receive(_open_asset(asset,token), output, m["size"], cancel)
            verify_exe(output, m["size"], m["sha256"])
        return stage
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise

def _spawn(argv):
    env = dict(os.environ)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    env.pop("CARSCOUT_GITHUB_TOKEN", None)
    return subprocess.Popen([str(x) for x in argv], env=env,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                            close_fds=True)

def launch_helper(stage, m):
    target = Path(sys.executable).resolve()
    stage = Path(stage).resolve()
    if stage.parent != target.parent or not stage.name.startswith(".carscout-update-"):
        raise ValueError("Invalid update staging directory.")
    verify_exe(stage / "new.exe", m["size"], m["sha256"])
    helper_dir = Path(tempfile.mkdtemp(prefix="CarScoutUpdater-"))
    helper = helper_dir / "CarScoutUpdater.exe"
    try:
        shutil.copy2(target, helper)
        _spawn([helper, "--apply-update", target, stage, str(m["size"]), m["sha256"]])
    except BaseException:
        shutil.rmtree(helper_dir, ignore_errors=True)
        raise

def _replace_when_free(src, dst, timeout=45):
    deadline = time.monotonic() + timeout
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.25)

def apply_update(target, stage, size, digest, spawn=_spawn, timeout=60, smoke=False):
    """Called from a separate frozen helper after the original app closes."""
    target, stage = Path(target).resolve(), Path(stage).resolve()
    if stage.parent != target.parent or not stage.name.startswith(".carscout-update-") or target.suffix.lower() != ".exe":
        raise ValueError("Invalid update paths.")
    new, backup, marker = stage/"new.exe", stage/"previous.exe", stage/"ready"
    if backup.exists() or marker.exists():
        raise ValueError("Update staging directory has already been used.")
    verify_exe(new, size, digest)
    _replace_when_free(target, backup)
    try:
        os.replace(new, target)
        process = spawn([target, "--updated-marker", marker] + (["--smoke-test"] if smoke else []))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if marker.is_file():
                shutil.rmtree(stage, ignore_errors=True)
                return True
            if process.poll() is not None:
                # A one-file bootloader normally remains running until its child exits.
                if marker.is_file():
                    shutil.rmtree(stage, ignore_errors=True)
                    return True
                break
            time.sleep(0.25)
        raise RuntimeError("Updated app did not confirm startup.")
    except BaseException:
        # Never kill a user process; on a locked file keep a recoverable previous copy.
        try:
            _replace_when_free(backup, target, timeout=5)
            spawn([target])
        except Exception:
            raise RuntimeError(f"Update could not be rolled back automatically. Previous EXE: {backup}")
        shutil.rmtree(stage, ignore_errors=True)
        raise

def mark_ready(path):
    marker = Path(path).resolve()
    target = Path(sys.executable).resolve()
    if marker.name != "ready" or marker.parent.parent != target.parent or not marker.parent.name.startswith(".carscout-update-"):
        raise ValueError("Invalid update confirmation path.")
    marker.touch(exist_ok=False)
