import io
import json
from zipfile import ZipFile

from app.connector_export import CONNECTOR_FILES, connector_zip, save_connector_zip


def test_zip_contains_only_bundled_connector_and_no_settings(tmp_path):
    path = tmp_path / "CarScout-Browser-Connector.zip"
    save_connector_zip(path)
    with ZipFile(path) as archive:
        assert set(archive.namelist()) == set(CONNECTOR_FILES)
        assert archive.testzip() is None
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["manifest_version"] == 3
        assert manifest.get("host_permissions") == ["http://127.0.0.1/*"]
        assert all("facebook.com" in pattern for pattern in manifest.get("optional_host_permissions", ()))
        assert "cookies" not in manifest.get("permissions", ())
    with ZipFile(io.BytesIO(connector_zip())) as archive:
        assert b"Set up browser auto-detect" in archive.read("README.md")
