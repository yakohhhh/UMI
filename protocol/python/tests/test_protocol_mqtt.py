"""MQTT transport v1: topic names and the receipt codec (protocol/README.md §3.2)."""

import pytest
from umi_protocol import mqtt

DEVICE = "00a1b2c3d4e5f607"


def test_topics_name_the_clip() -> None:
    assert mqtt.sessions_topic(DEVICE) == "umi/v1/clips/00a1b2c3d4e5f607/sessions"
    assert mqtt.receipts_topic(DEVICE) == "umi/v1/clips/00a1b2c3d4e5f607/receipts"
    assert mqtt.device_from_sessions_topic(mqtt.sessions_topic(DEVICE)) == DEVICE
    assert mqtt.shared(mqtt.SESSIONS_FILTER) == "$share/umi-ingest/umi/v1/clips/+/sessions"


@pytest.mark.parametrize("device", ["00A1B2C3D4E5F607", "a1b2", "../../live", "00a1b2c3d4e5f607/x"])
def test_a_device_id_is_sixteen_lowercase_hex_digits(device: str) -> None:
    with pytest.raises(mqtt.TopicError):
        mqtt.sessions_topic(device)


@pytest.mark.parametrize(
    "topic", ["umi/v1/clips/00a1b2c3d4e5f607/receipts", "umi/v2/clips/00a1b2c3d4e5f607/sessions", "umi/v1/live/rides"]
)
def test_only_sessions_topics_carry_uploads(topic: str) -> None:
    with pytest.raises(mqtt.TopicError):
        mqtt.device_from_sessions_topic(topic)


def test_a_receipt_round_trips_with_the_rest_body() -> None:
    receipt = mqtt.MqttReceipt(201, "ona-20261112-0830", 4, 2, 0, 3)
    assert receipt.to_json() == (
        b'{"status":201,"activityId":"ona-20261112-0830","segmentsMatched":4,'
        b'"flags":{"accepted":2,"rejected":0},"events":3}'
    )
    assert mqtt.MqttReceipt.from_json(receipt.to_json()) == receipt


def test_a_refusal_says_why_and_nothing_else() -> None:
    refused = mqtt.MqttReceipt(422, detail="not trimmed")
    assert refused.to_json() == b'{"status":422,"detail":"not trimmed"}'
    assert not mqtt.MqttReceipt.from_json(refused.to_json()).ok


def test_garbage_is_not_a_receipt() -> None:
    with pytest.raises(ValueError, match="not a receipt"):
        mqtt.MqttReceipt.from_json(b"[1, 2]")
