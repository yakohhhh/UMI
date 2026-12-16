"""Sessions published on MQTT (protocol/README.md §3.2): same ingest, same answers as HTTPS, plus a live summary."""

from collections.abc import AsyncIterator, Callable
from datetime import datetime

import pytest
from umi_api.clock import FixedClock
from umi_api.main import create_app
from umi_api.mqtt import BrokerAddress, IngestBridge
from umi_api.settings import Settings
from umi_protocol import HazardKind
from umi_protocol.mqtt import sessions_topic

from .riders import MakeRider, Rider
from .sessions import MALLORCA, Brake, Press, RideSpec, SoftwareClip


@pytest.fixture
async def bridge(
    writable_db: str, settings_for: Callable[..., Settings], demo_now: datetime
) -> AsyncIterator[IngestBridge]:
    """The bridge of an API on the same database as the riders' (no broker: `handle` is called directly)."""
    app = create_app(settings_for(writable_db), clock=FixedClock(demo_now))
    yield IngestBridge.for_app(app.state)
    await app.state.database.dispose()


async def test_a_published_ride_gets_the_same_receipt_as_an_upload(
    bridge: IngestBridge, rider: Rider, ride_start: datetime
) -> None:
    spec = RideSpec(
        start=ride_start, presses=(Press(700, HazardKind.POTHOLE, confidence=90),), brakes=(Brake(900, 5.0),)
    )
    body = rider.session(spec)

    first = await bridge.handle(sessions_topic(rider.clip.device_hex), body)

    assert first.receipt.status == 201
    assert first.receipt.activity_id == "ona-20261112-0830"
    assert (first.receipt.segments_matched, first.receipt.flags_accepted) == (4, 1)
    live = first.live
    assert live is not None
    assert live["segments"] == list(MALLORCA)
    assert {e["type"] for e in live["events"]} >= {"hard_brake"}
    assert len(live["flags"]) == 1
    # A monitor sees streets and points, never who rode or the track.
    assert "athleteId" not in live
    assert "samples" not in live

    again = await bridge.handle(sessions_topic(rider.clip.device_hex), body)
    assert (again.receipt.status, again.receipt.activity_id, again.live) == (200, first.receipt.activity_id, None)
    # The REST route sees the same session as already there.
    assert (await rider.upload(body)).status_code == 200


async def test_a_clip_publishes_only_its_own_sessions(
    bridge: IngestBridge, make_rider: MakeRider, ride_start: datetime
) -> None:
    ona = await make_rider("ona", 1)
    pau = await make_rider("pau", 2)
    handled = await bridge.handle(sessions_topic(pau.clip.device_hex), ona.session(RideSpec(start=ride_start)))
    assert handled.receipt.status == 403
    assert handled.live is None


async def test_an_unpaired_clip_is_refused(bridge: IngestBridge, rider: Rider, ride_start: datetime) -> None:
    stranger = SoftwareClip.numbered(9)
    body = rider.session(RideSpec(start=ride_start))
    handled = await bridge.handle(sessions_topic(stranger.device_hex), body)
    assert handled.receipt.status == 403


@pytest.mark.parametrize(
    ("topic", "payload", "status"),
    [
        ("umi/v1/live/rides", b"x", 400),
        (sessions_topic("00a1b2c3d4e5f607"), b"not a session log", 422),
        (sessions_topic("00a1b2c3d4e5f607"), b"\0" * (2 * 1024 * 1024 + 1), 413),
    ],
)
async def test_what_cannot_be_a_session_is_refused(
    bridge: IngestBridge, topic: str, payload: bytes, status: int
) -> None:
    handled = await bridge.handle(topic, payload)
    assert handled.receipt.status == status
    assert handled.receipt.detail


def test_broker_urls() -> None:
    assert BrokerAddress.parse("mqtt://127.0.0.1") == BrokerAddress("127.0.0.1", 1883, False, None, None)
    assert BrokerAddress.parse("mqtts://clip:pw@broker.umi.eu:8884") == BrokerAddress(
        "broker.umi.eu", 8884, True, "clip", "pw"
    )
    with pytest.raises(ValueError, match="UMI_MQTT_URL"):
        BrokerAddress.parse("http://127.0.0.1:1883")
