import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_internal"))
from app import updater as u

def manifest(data=b"MZ"+b"a"*4094):
    m = dict(schema=1, version="0.27", build=8, commit="a"*40, asset="CarScout.exe",
             platform="windows-x64", size=len(data), sha256=hashlib.sha256(data).hexdigest())
    return m, dict(size=len(data), digest="sha256:"+m["sha256"])

def test_manifest_and_version():
    m,a = manifest()
    assert u.validate_manifest(m,a) == m
    assert u.newer(m,7,"b"*40)
    assert not u.newer(m,8,"b"*40)
    assert not u.newer(m,7,"a"*40)

@pytest.mark.parametrize("change", [{"asset":"other.exe"},{"sha256":"bad"},{"size":1},{"build":True},{"platform":"linux"},{"commit":"bad"},{"schema":2}])
def test_bad_manifest(change):
    m,a=manifest()
    with pytest.raises(ValueError): u.validate_manifest(m|change,a)

def test_verify_rejects_changed_bytes(tmp_path):
    data=b"MZ"+b"a"*4094
    m,_=manifest(data); p=tmp_path/"new.exe";p.write_bytes(data)
    u.verify_exe(p,m["size"],m["sha256"])
    p.write_bytes(data[:-1]+b"x")
    with pytest.raises(ValueError): u.verify_exe(p,m["size"],m["sha256"])

def test_replacement_and_confirmation(tmp_path):
    target=tmp_path/"CarScout.exe";target.write_bytes(b"old")
    stage=tmp_path/".carscout-update-test";stage.mkdir()
    data=b"MZ"+b"a"*4094;(stage/"new.exe").write_bytes(data)
    m,_=manifest(data)
    def spawn(args):
        Path(args[2]).touch()
        return None
    assert u.apply_update(target,stage,m["size"],m["sha256"],spawn=spawn)
    assert target.read_bytes()==data
    assert not stage.exists()

def test_failed_start_rolls_back(tmp_path):
    target=tmp_path/"CarScout.exe";target.write_bytes(b"old")
    stage=tmp_path/".carscout-update-test";stage.mkdir()
    data=b"MZ"+b"a"*4094;(stage/"new.exe").write_bytes(data)
    m,_=manifest(data)
    class Exited:
        def poll(self): return 1
    calls=[]
    def spawn(args):
        calls.append(args);return Exited()
    with pytest.raises(RuntimeError,match="did not confirm"):
        u.apply_update(target,stage,m["size"],m["sha256"],spawn=spawn)
    assert target.read_bytes()==b"old"
    assert len(calls)==2
    assert not stage.exists()

def test_asset_digest_mismatch():
    m,a=manifest()
    with pytest.raises(ValueError): u.validate_manifest(m,a|{"digest":"sha256:"+"0"*64})


def test_verified_artifact_unpack(tmp_path):
    import zipfile,json
    data=b"MZ"+b"a"*4094
    m,_=manifest(data); archive=tmp_path/"download.zip"
    with zipfile.ZipFile(archive,"w") as z:
        z.writestr("CarScout.exe",data)
        z.writestr("update.json",json.dumps(m))
    out=tmp_path/"new.exe"
    assert u.unpack_artifact(archive,out,{"build":m["build"],"commit":m["commit"]})==m
    assert out.read_bytes()==data
    with pytest.raises(ValueError,match="workflow run"):
        u.unpack_artifact(archive,tmp_path/"wrong.exe",{"build":9,"commit":m["commit"]})

def test_reject_unexpected_artifact_path(tmp_path):
    import zipfile
    archive=tmp_path/"download.zip"
    with zipfile.ZipFile(archive,"w") as z:
        z.writestr("../bad.exe","bad")
    with pytest.raises(ValueError,match="archive contents"):
        u.unpack_artifact(archive,tmp_path/"new.exe",{"build":8,"commit":"a"*40})

def test_artifact_fallback_when_release_unavailable(monkeypatch):
    def denied(token): raise u.AccessRequired("private")
    candidate=({"build":8,"commit":"a"*40},{"kind":"artifact","id":1})
    monkeypatch.setattr(u,"_check_release",denied)
    monkeypatch.setattr(u,"_check_artifacts",lambda token:candidate)
    assert u.check("example")==candidate
