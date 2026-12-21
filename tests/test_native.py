from unittest.mock import Mock

import pytest

import native_worker as worker
from autorepost.platforms import instagram, tiktok


@pytest.mark.parametrize("platform", ["tiktok", "instagram"])
def test_no_publish(platform):
    client = {"tiktok": tiktok, "instagram": instagram}[platform]
    assert not hasattr(client, "publish")
    assert "publish" not in client.SCOPES


def test_reject_foreign_host():
    with pytest.raises(ValueError):
        worker.original("instagram", "https://instagram.com.example.org/reel/123")


def test_wrong_account_stops_before_click():
    page = Mock(url="https://www.tiktok.com/@author/video/123")
    page.locator.return_value.get_attribute.return_value = "/@wrong"
    claim = Mock()
    with pytest.raises(ValueError, match="Account mismatch"):
        worker.repost(page, "tiktok", "selected", page.url, claim)
    claim.assert_not_called()
    page.locator.return_value.click.assert_not_called()


def test_revoked_consent_blocks_browser():
    engine = Mock()
    engine.db.settings.return_value = {
        "threshold": 70,
        "required_name": "Lacy",
        "required_hashtag": "#Lacy",
        "blocked_words": [],
    }
    url = "https://www.tiktok.com/@author/video/123"
    engine.db.row.return_value = {
        "state": "picked",
        "platform": "tiktok",
        "post_url": url,
        "score": 99,
        "score_detail": '{"eligible": true}',
        "caption": "Lacy #Lacy",
        "approved": True,
        "consent": False,
    }
    page = Mock()
    worker.process(engine, page, "tiktok", "selected", {"clip_id": 1, "post_url": url})
    page.goto.assert_not_called()
