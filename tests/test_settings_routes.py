"""Settings → General API (handoff v2 §8)."""

from fastapi.testclient import TestClient

from starr_studio.app import create_app
from starr_studio.settings import Settings


def client(tmp_path, peer=("192.168.1.20", 50000)):
    app = create_app(Settings(data_dir=tmp_path / "data"), static_dir=tmp_path / "no-static")
    return TestClient(app, client=peer)


def test_general_reports_how_studio_sees_the_visitor(tmp_path):
    with client(tmp_path, ("192.168.1.20", 50000)) as lan:
        key = lan.get("/api/v1/settings/general").json()["api_key"]
        you = lan.get("/api/v1/settings/general").json()["you"]
    assert you == {
        "address": "192.168.1.20",
        "peer": "192.168.1.20",
        "proxied": False,
        "trusted_proxy": False,
        "local": True,
    }

    with client(tmp_path, ("8.8.8.8", 50000)) as remote:
        you = remote.get("/api/v1/settings/general", headers={"X-Api-Key": key}).json()["you"]
    assert you == {
        "address": "8.8.8.8",
        "peer": "8.8.8.8",
        "proxied": False,
        "trusted_proxy": False,
        "local": False,
    }