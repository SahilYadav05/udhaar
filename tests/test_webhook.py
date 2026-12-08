"""Webhook behaviour, with an in-memory store instead of Postgres."""

import pytest
from fastapi.testclient import TestClient

from udhaar.app import Services, create_app

SECRET = "s3cret"


@pytest.fixture
def stored():
    return {}


@pytest.fixture
def client(stored):
    def store_update(update):
        if update["update_id"] in stored:
            return False
        stored[update["update_id"]] = update
        return True

    app = create_app(Services(webhook_secret=SECRET, store_update=store_update))
    with TestClient(app) as c:
        yield c


def post(client, body, secret=SECRET):
    headers = {"X-Telegram-Bot-Api-Secret-Token": secret} if secret else {}
    return client.post("/telegram/webhook", json=body, headers=headers)


def test_rejects_missing_secret(client, stored):
    assert post(client, {"update_id": 1}, secret=None).status_code == 401
    assert stored == {}


def test_rejects_wrong_secret(client, stored):
    assert post(client, {"update_id": 1}, secret="nope").status_code == 401
    assert stored == {}


def test_stores_update(client, stored):
    resp = post(client, {"update_id": 7, "message": {"text": "hi"}})
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "duplicate": False}
    assert 7 in stored


def test_duplicate_delivery_is_acknowledged_but_not_stored_twice(client, stored):
    post(client, {"update_id": 7})
    resp = post(client, {"update_id": 7})
    assert resp.status_code == 200
    assert resp.json()["duplicate"] is True
    assert len(stored) == 1


def test_update_without_id_is_ignored_with_200(client, stored):
    resp = post(client, {"message": {}})
    assert resp.status_code == 200
    assert stored == {}
