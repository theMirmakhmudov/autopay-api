from autopay.services.merchant_service import MerchantService


def test_merchant_session_lifecycle(db_session):
    service = MerchantService(db_session)

    # Whitelist check
    assert not service.is_allowed_merchant(123456)
    assert service.add_allowed_merchant("123456") is True
    assert service.add_allowed_merchant("123456") is False
    assert service.is_allowed_merchant(123456) is True

    # Create session
    merchant, is_new, raw_api_key = service.update_merchant_session(
        123456, "+998901234567", "enc_session_1"
    )
    assert is_new is True
    assert len(raw_api_key) == 64
    assert merchant.telegram_id == "123456"
    assert merchant.is_connected is True
    assert merchant.encrypted_session == "enc_session_1"
    assert service.get_total_merchants_count() == 1
    assert service.get_connected_merchants_count() == 1

    # Lookup works via telegram_id even if merchant.name changes
    merchant.name = "TechStore UZ"
    db_session.commit()
    assert service.get_merchant_by_telegram_id(123456) is not None

    # Update webhook & card mask
    assert service.set_webhook_url(123456, "https://shop.uz/hook") is True
    assert service.set_receiving_card_mask(123456, "*4183") is True
    db_session.refresh(merchant)
    assert merchant.webhook_url == "https://shop.uz/hook"
    assert merchant.receiving_card_mask == "*4183"

    assert service.unset_receiving_card_mask(123456) is True
    db_session.refresh(merchant)
    assert merchant.receiving_card_mask is None

    # Disconnect clears encrypted_session
    disconnected_id = service.disconnect_merchant(123456)
    assert disconnected_id == merchant.id
    db_session.refresh(merchant)
    assert merchant.is_connected is False
    assert merchant.encrypted_session is None
    assert service.get_connected_merchants_count() == 0

    # Reconnect and ban clears encrypted_session
    merchant, is_new2, raw_api_key2 = service.update_merchant_session(
        123456, "+998901234567", "enc_session_2"
    )
    assert is_new2 is False
    assert raw_api_key2 == ""
    assert service.ban_merchant(merchant.id) is True
    db_session.refresh(merchant)
    assert merchant.is_connected is False
    assert merchant.encrypted_session is None
    assert service.ban_merchant("missing_id") is False
