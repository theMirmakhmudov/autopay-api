def test_api_unauthorized(client):
    from autopay.app import app
    from autopay.core.security import get_current_merchant

    app.dependency_overrides.pop(get_current_merchant, None)

    response = client.post("/api/v1/payments/", json={"base_amount": 35000})
    assert response.status_code == 403


def test_create_and_check_payment(client, test_merchant):
    # 1. Create Payment
    resp1 = client.post("/api/v1/payments/", json={"base_amount": 35000})
    assert resp1.status_code == 200
    data = resp1.json()["data"]
    assert data["base_amount"] == 35000.0
    assert data["ws_token"]
    payment_id = data["payment_id"]

    # 2. Check Status
    resp2 = client.get(f"/api/v1/payments/status?payment_id={payment_id}")
    assert resp2.status_code == 200
    assert resp2.json()["data"]["status"] == "PENDING"

    # 3. Cancel Payment
    resp3 = client.post(f"/api/v1/payments/cancel?payment_id={payment_id}")
    assert resp3.status_code == 200
    assert resp3.json()["data"]["status"] == "CANCELLED"

    # 4. Check Status again
    resp4 = client.get(f"/api/v1/payments/status?payment_id={payment_id}")
    assert resp4.status_code == 200
    assert resp4.json()["data"]["status"] == "CANCELLED"


def test_webhook_disabled_by_default(client, test_merchant, monkeypatch):
    monkeypatch.setattr("autopay.core.config.settings.INTERNAL_WEBHOOK_SECRET", "")
    payload = {
        "message_id": 12345,
        "chat_username": "humocardbot",
        "raw_text": "🎉 To'ldirish\n➕ 99.000,00 UZS\n💳 HUMO *4183",
        "date_received": "2026-06-03T10:00:00Z",
    }
    resp = client.post(
        f"/api/v1/webhooks/telegram?merchant_id={test_merchant.id}",
        json=payload,
        headers={"X-API-Key": test_merchant.raw_api_key},
    )
    assert resp.status_code == 403


def test_webhook_unmatched(client, test_merchant, monkeypatch):
    monkeypatch.setattr("autopay.core.config.settings.INTERNAL_WEBHOOK_SECRET", "internal_secret")
    payload = {
        "message_id": 12345,
        "chat_username": "clickuz",
        "raw_text": "🎉 To'ldirish\n➕ 99.000,00 UZS\n💳 VISA *4183",
        "date_received": "2026-06-03T10:00:00Z",
    }

    resp = client.post(
        f"/api/v1/webhooks/telegram?merchant_id={test_merchant.id}",
        json=payload,
        headers={"X-Internal-Secret": "internal_secret"},
    )

    assert resp.status_code == 200
    assert resp.json()["data"]["matched"] is False
    assert resp.json()["data"]["amount"] == 99000.0


def test_webhook_matched(client, test_merchant, monkeypatch):
    monkeypatch.setattr("autopay.core.config.settings.INTERNAL_WEBHOOK_SECRET", "internal_secret")
    # 1. Create a payment intent for 35000
    resp_create = client.post("/api/v1/payments/", json={"base_amount": 35000})
    payment_id = resp_create.json()["data"]["payment_id"]

    # 2. Simulate Telegram message arriving for exactly 35000
    payload = {
        "message_id": 99999,
        "chat_username": "clickuz",
        "raw_text": "🎉 To'ldirish\n➕ 35.000,00 UZS\n💳 VISA *4183",
        "date_received": "2026-06-03T10:05:00Z",
    }

    resp_wh = client.post(
        f"/api/v1/webhooks/telegram?merchant_id={test_merchant.id}",
        json=payload,
        headers={"X-Internal-Secret": "internal_secret"},
    )

    assert resp_wh.status_code == 200
    assert resp_wh.json()["data"]["matched"] is True

    # 3. Status should now be PAID
    resp_status = client.get(f"/api/v1/payments/status?payment_id={payment_id}")
    assert resp_status.json()["data"]["status"] == "PAID"


def test_check_status_not_found(client, test_merchant):
    resp = client.get("/api/v1/payments/status?payment_id=nonexistent")
    assert resp.status_code == 404


def test_cancel_payment_not_found(client, test_merchant):
    resp = client.post("/api/v1/payments/cancel?payment_id=nonexistent")
    assert resp.status_code == 404


def test_cancel_payment_not_pending(client, test_merchant):
    # Create payment
    resp1 = client.post("/api/v1/payments/", json={"base_amount": 35000})
    payment_id = resp1.json()["data"]["payment_id"]

    # Cancel once (should succeed)
    resp2 = client.post(f"/api/v1/payments/cancel?payment_id={payment_id}")
    assert resp2.status_code == 200

    # Cancel twice (should return error because it's no longer PENDING)
    resp3 = client.post(f"/api/v1/payments/cancel?payment_id={payment_id}")
    assert resp3.status_code == 200
    assert resp3.json()["success"] is False


def test_websocket_payment_status_disconnect(client, test_merchant):
    resp = client.post("/api/v1/payments/", json={"base_amount": 35000})
    data = resp.json()["data"]
    payment_id = data["payment_id"]
    ws_token = data["ws_token"]

    # Supports both X-API-Key header and short-lived ws_token query param
    with client.websocket_connect(
        f"/api/v1/payments/ws/{payment_id}",
        headers={"X-API-Key": test_merchant.raw_api_key},
    ) as websocket:
        websocket.close()

    with client.websocket_connect(
        f"/api/v1/payments/ws/{payment_id}?ws_token={ws_token}"
    ) as websocket:
        websocket.close()


def test_websocket_requires_auth_and_handles_status(client, test_merchant):
    import pytest
    from starlette.websockets import WebSocketDisconnect

    resp = client.post("/api/v1/payments/", json={"base_amount": 40000})
    data = resp.json()["data"]
    payment_id = data["payment_id"]
    ws_token = data["ws_token"]

    # Missing auth is rejected with 1008
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(f"/api/v1/payments/ws/{payment_id}"):
            pass
    assert exc.value.code == 1008

    # Raw master api_key in query string is explicitly rejected with 1008
    with pytest.raises(WebSocketDisconnect) as exc_q:
        with client.websocket_connect(
            f"/api/v1/payments/ws/{payment_id}?api_key={test_merchant.raw_api_key}"
        ):
            pass
    assert exc_q.value.code == 1008

    # Live cancellation pushes update over shared hub (header auth)
    with client.websocket_connect(
        f"/api/v1/payments/ws/{payment_id}",
        headers={"X-API-Key": test_merchant.raw_api_key},
    ) as websocket:
        cancel_resp = client.post(f"/api/v1/payments/cancel?payment_id={payment_id}")
        assert cancel_resp.status_code == 200
        assert websocket.receive_json() == {"payment_id": payment_id, "status": "CANCELLED"}

    # Connecting to an already terminal intent returns status immediately (ws_token auth)
    with client.websocket_connect(
        f"/api/v1/payments/ws/{payment_id}?ws_token={ws_token}"
    ) as websocket:
        assert websocket.receive_json() == {"payment_id": payment_id, "status": "CANCELLED"}


def test_webhook_merchant_not_found(client, test_merchant, monkeypatch):
    monkeypatch.setattr("autopay.core.config.settings.INTERNAL_WEBHOOK_SECRET", "internal_secret")
    payload = {
        "message_id": 12345,
        "chat_username": "clickuz",
        "raw_text": "🎉 To'ldirish\n➕ 99.000,00 UZS\n💳 VISA *4183",
        "date_received": "2026-06-03T10:00:00Z",
    }
    resp = client.post(
        "/api/v1/webhooks/telegram?merchant_id=wrong_id",
        json=payload,
        headers={"X-Internal-Secret": "internal_secret"},
    )
    assert resp.status_code == 200
    assert resp.json()["success"] is False
    assert resp.json()["error_code"] == "MERCHANT_NOT_FOUND"


def test_webhook_duplicate(client, test_merchant, monkeypatch):
    monkeypatch.setattr("autopay.core.config.settings.INTERNAL_WEBHOOK_SECRET", "internal_secret")
    # 1. Create a payment intent for 99000
    client.post("/api/v1/payments/", json={"base_amount": 99000})

    payload = {
        "message_id": 77777,
        "chat_username": "clickuz",
        "raw_text": "🎉 To'ldirish\n➕ 99.000,00 UZS\n💳 VISA *4183",
        "date_received": "2026-06-03T10:00:00Z",
    }
    headers = {"X-Internal-Secret": "internal_secret"}
    # First request
    client.post(
        f"/api/v1/webhooks/telegram?merchant_id={test_merchant.id}", json=payload, headers=headers
    )
    # Second request with same message_id
    resp = client.post(
        f"/api/v1/webhooks/telegram?merchant_id={test_merchant.id}", json=payload, headers=headers
    )
    assert resp.status_code == 200
    assert resp.json()["message"] == "Duplicate — already processed"


def test_webhook_parse_error(client, test_merchant, monkeypatch):
    monkeypatch.setattr("autopay.core.config.settings.INTERNAL_WEBHOOK_SECRET", "internal_secret")
    payload = {
        "message_id": 88888,
        "chat_username": "unknown_bot",
        "raw_text": "some random text",
        "date_received": "2026-06-03T10:00:00Z",
    }
    resp = client.post(
        f"/api/v1/webhooks/telegram?merchant_id={test_merchant.id}",
        json=payload,
        headers={"X-Internal-Secret": "internal_secret"},
    )
    assert resp.status_code == 200
    assert resp.json()["success"] is False
    assert resp.json()["error_code"] == "PARSE_ERROR"


def test_root_health_check(client):
    resp = client.get("/", follow_redirects=False)
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_get_my_credentials(client, test_merchant):
    resp = client.get("/api/v1/merchants/me")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["id"] == test_merchant.id
    assert data["name"] == test_merchant.name
    assert "api_key" not in data


def test_create_payment_rejects_non_positive_amount(client):
    resp_zero = client.post("/api/v1/payments/", json={"base_amount": 0})
    assert resp_zero.status_code == 422
    resp_neg = client.post("/api/v1/payments/", json={"base_amount": -1000})
    assert resp_neg.status_code == 422
    resp_sub_tiyin = client.post("/api/v1/payments/", json={"base_amount": 0.001})
    assert resp_sub_tiyin.status_code == 422
    resp_huge = client.post("/api/v1/payments/", json={"base_amount": 1e20})
    assert resp_huge.status_code == 422


def test_webhook_matched_triggers_outbound_webhook(client, db_session, test_merchant, monkeypatch):
    from unittest.mock import AsyncMock

    monkeypatch.setattr("autopay.core.config.settings.INTERNAL_WEBHOOK_SECRET", "internal_secret")
    test_merchant.webhook_url = "https://merchant.example.com/hook"
    test_merchant.webhook_secret = "secret_key"
    db_session.commit()

    mock_fire = AsyncMock()
    monkeypatch.setattr("autopay.api.webhooks.fire_webhook_with_retry", mock_fire)

    resp_create = client.post("/api/v1/payments/", json={"base_amount": 35000})
    payment_id = resp_create.json()["data"]["payment_id"]

    payload = {
        "message_id": 55555,
        "chat_username": "humocardbot",
        "raw_text": "🎉 To'ldirish\n➕ 35.000,00 UZS\n💳 HUMO *4183",
        "date_received": "2026-06-03T10:05:00Z",
    }
    resp_wh = client.post(
        f"/api/v1/webhooks/telegram?merchant_id={test_merchant.id}",
        json=payload,
        headers={"X-Internal-Secret": "internal_secret"},
    )
    assert resp_wh.status_code == 200
    assert resp_wh.json()["data"]["matched"] is True

    mock_fire.assert_awaited_once()
    call_args = mock_fire.await_args.args
    assert call_args[0] == "https://merchant.example.com/hook"
    assert call_args[2] == payment_id
    assert call_args[3] == 3500000
    assert call_args[4] == "secret_key"


def test_create_payment_returns_429_when_cap_exceeded(client):
    for _ in range(51):
        resp = client.post("/api/v1/payments/", json={"base_amount": 35000})
        assert resp.status_code == 200

    resp_capped = client.post("/api/v1/payments/", json={"base_amount": 35000})
    assert resp_capped.status_code == 429
