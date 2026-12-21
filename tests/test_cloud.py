import time
from unittest.mock import Mock

import pytest

import cloud_worker as worker
from autorepost.db import Database
from autorepost.engine import Engine


@pytest.fixture
def cloud(tmp_path):
    service = worker.Cloud(Engine(Database(":memory:"), data_dir=tmp_path))
    service.db.update_settings({"autopilot": True})
    service.save(
        "tiktok",
        {"state": "active", "context": "private", "handle": "creator", "after": 5, "ready": 0},
    )
    service.engine.due_picks = Mock(
        return_value=[{"platform": "tiktok", "status": "scheduled", "clip_id": 6}]
    )
    return service


def test_reject_old_and_ineligible(cloud, monkeypatch):
    session = Mock()
    monkeypatch.setattr(worker, "session", session)
    monkeypatch.setattr(worker.native, "eligible", lambda *_: False)
    cloud.step("tiktok")
    cloud.engine.due_picks.return_value[0]["clip_id"] = 5
    monkeypatch.setattr(worker.native, "eligible", lambda *_: True)
    cloud.step("tiktok")
    session.assert_not_called()


@pytest.mark.parametrize("fail", [False, True])
def test_cloud_dispatch_and_release(cloud, monkeypatch, fail):
    pick = cloud.engine.due_picks.return_value[0]
    pick["post_url"] = "https://www.tiktok.com/@author/video/123"
    monkeypatch.setattr(worker.native, "eligible", lambda *_: True)
    monkeypatch.setattr(worker, "session", lambda _: {"id": "test", "connectUrl": "mock"})
    monkeypatch.setattr(worker, "visit", lambda url, callback: callback("page"))
    release = Mock()
    process = Mock(side_effect=ValueError if fail else None)
    monkeypatch.setattr(worker, "release", release)
    monkeypatch.setattr(worker.native, "process", process)
    cloud.step("tiktok")
    process.assert_called_once_with(cloud.engine, "page", "tiktok", "creator", pick)
    release.assert_called_once_with("test")
    data = cloud.get("tiktok")
    assert data["state"] == ("paused" if fail else "active")
    if not fail:
        assert data["ready"] > time.time()
    cloud.step("tiktok")
    assert process.call_count == 1


def test_approval_is_specific_to_pick_and_original(cloud, monkeypatch):
    pick = cloud.engine.due_picks.return_value[0]
    pick.update(id=7, post_url="https://www.tiktok.com/@author/video/123", due_at=1)
    monkeypatch.setattr(worker.native, "eligible", lambda *_: True)
    session = Mock()
    monkeypatch.setattr(worker, "session", session)
    request = {"handle": "creator", "id": 7, "url": pick["post_url"], "mode": "approval"}
    cloud.decide("tiktok", "mode", request)
    cloud.step("tiktok")
    session.assert_not_called()
    cloud.decide("tiktok", "approve", request)
    data = cloud.get("tiktok")
    assert cloud.allowed(data, pick)
    assert not cloud.allowed(data, dict(pick, id=8))
    assert not cloud.allowed(data, dict(pick, post_url="changed"))
    cloud.decide("tiktok", "revoke", request)
    assert not cloud.allowed(cloud.get("tiktok"), pick)
    cloud.decide("tiktok", "mode", dict(request, mode="auto"))
    assert cloud.allowed(cloud.get("tiktok"), pick)
