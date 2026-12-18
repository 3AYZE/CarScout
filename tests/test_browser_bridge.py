import http.client
import json
import sys
from pathlib import Path
from threading import Event

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_internal"))
from app.browser_bridge import BrowserBridge, MAX_TEXT, validate_post

KEY = "test-key-test-key-test-key-test1"
ORIGIN = "chrome-extension://" + "a"*32


def post(path, value, *, key=KEY, origin=ORIGIN):
    return validate_post(path, origin, key, KEY, json.dumps(value).encode())


def test_pair_does_not_deliver_any_listing():
    assert post("/pair", {}) == (204, None)
    assert post("/pair", {"url": "https://www.facebook.com/marketplace/item/42/"}) == (400, None)


def test_only_canonical_listing_is_accepted():
    assert post("/marketplace", {"url": "https://m.facebook.com/marketplace/item/42?ref=private#here"}) == (
        204, "https://www.facebook.com/marketplace/item/42/")
    for url in ["https://www.facebook.com/marketplace/",
                "https://www.facebook.com/marketplace/category/vehicles/",
                "https://facebook.com/messages/", "https://facebook.com.example/marketplace/item/42/",
                "http://www.facebook.com/marketplace/item/42/", "https://www.facebook.com@evil.com/marketplace/item/42/"]:
        assert post("/marketplace", {"url": url}) == (400, None)
    assert post("/marketplace", {"url": "https://www.facebook.com/marketplace/item/42/", "title": "private"}) == (400, None)
    assert post("/marketplace", {"url": "https://www.facebook.com/marketplace/item/42/", "text": 123}) == (400, None)
    assert post("/marketplace", {"url": "https://www.facebook.com/marketplace/item/42/", "text": "x"*(MAX_TEXT+1)}) == (400, None)
    assert post("/marketplace", {"url": "https://www.facebook.com/marketplace/item/42/", "text": "2020 Toyota Camry"}) == (
        204, "https://www.facebook.com/marketplace/item/42/")


def test_bridge_rejects_unpaired_origins_keys_and_oversize_payload():
    assert post("/pair", {}, key="x"*32) == (403, None)
    assert post("/pair", {}, origin="https://www.facebook.com") == (403, None)
    assert post("/not-supported", {}) == (404, None)
    assert post("/marketplace", {"url": "x"*600}) == (400, None)
    assert validate_post("/marketplace", ORIGIN, KEY, KEY, b"{" + b" "*(200_001) + b"}") == (413, None)
    assert validate_post("/marketplace", ORIGIN, KEY, KEY, b"{oops") == (400, None)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows local receiver test")
def test_actual_browser_bridge_only_delivers_a_canonical_url():
    seen, delivered = [], Event()
    def capture(url, text):
        seen.append((url, text))
        delivered.set()
    bridge = BrowserBridge(KEY, capture, port=0)
    def send(path, payload, *, key=KEY, origin=ORIGIN, extra=None):
        connection = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=3)
        try:
            headers={"Content-Type":"application/json", "X-CarScout-Key":key, "Origin":origin, **(extra or {})}
            connection.request("POST", path, json.dumps(payload), headers)
            response = connection.getresponse()
            response.read()
            return response.status
        finally:
            connection.close()
    try:
        assert bridge._server.server_address[0] == "127.0.0.1"
        assert send("/pair", {}) == 204
        item = {"url":"https://www.facebook.com/marketplace/item/42/?ref=1"}
        assert send("/marketplace", item, origin="https://www.facebook.com") == 403
        assert send("/marketplace", item, extra={"Host":"not-local.example"}) == 403
        assert send("/marketplace", {**item, "text": "2020 Toyota Camry\n$18,000"}) == 204
        assert delivered.wait(1)
        assert send("/marketplace", item) == 204
        assert seen == [("https://www.facebook.com/marketplace/item/42/", "2020 Toyota Camry\n$18,000")]
    finally:
        bridge.close()
        bridge._thread.join(timeout=3)
    assert not bridge._thread.is_alive()
