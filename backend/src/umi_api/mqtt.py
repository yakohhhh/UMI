"""MQTT ingest (protocol/README.md §3.2): sessions published by phones and fleet Clips.

`IngestBridge.handle` turns one published session into a receipt and, for a new
ride, a live summary; it knows nothing about the broker, so it is tested without
one. `run_bridge` connects to the broker, subscribes through the shared
subscription and publishes the answers. It runs inside the API when
`UMI_MQTT_URL` is set, or alone with `umi-api mqtt`.

The rider is the one the Clip is paired with: on MQTT the topic names the Clip,
and the broker's ACL (one credential per Clip or app install) guarantees that a
client publishes only under its own device id.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import UTC
from typing import Any
from urllib.parse import urlsplit

import aiomqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties
from sqlalchemy import select
from umi_protocol import ProtocolError
from umi_protocol import mqtt as topics
from umi_protocol.records import Header

from umi_api.api.ingest import MAX_SESSION_BYTES
from umi_api.clock import Clock
from umi_api.db.locks import CriticalSection
from umi_api.db.models import Activity, ActivitySegment, Flag, RideEvent
from umi_api.db.session import Database
from umi_api.repositories.devices import DeviceRepository
from umi_api.services.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceError,
    UnavailableError,
    UnprocessableError,
)
from umi_api.services.ingest import IngestService
from umi_api.services.street_network import StreetNetwork
from umi_api.settings import Settings

log = logging.getLogger("umi_api.mqtt")

_STATUS: dict[type[ServiceError], int] = {
    ForbiddenError: 403,
    NotFoundError: 404,
    ConflictError: 409,
    UnprocessableError: 422,
    UnavailableError: 503,
}


@dataclass(frozen=True)
class Handled:
    receipt: topics.MqttReceipt
    # JSON for umi/v1/live/rides; only for a ride stored by this message.
    live: dict[str, Any] | None = None


class IngestBridge:
    def __init__(
        self, settings: Settings, database: Database, clock: Clock, network: StreetNetwork, section: CriticalSection
    ) -> None:
        self._settings = settings
        self._database = database
        self._clock = clock
        self._network = network
        self._section = section

    @classmethod
    def for_app(cls, state: Any) -> IngestBridge:
        """The bridge of an API built by `create_app` (shares its database, clock, network and ingest lock)."""
        return cls(state.settings, state.database, state.clock, state.street_network, state.ingest_section)

    async def handle(self, topic: str, payload: bytes) -> Handled:
        try:
            device_id = topics.device_from_sessions_topic(topic)
        except topics.TopicError as exc:
            return Handled(topics.MqttReceipt(400, detail=str(exc)))
        if len(payload) > MAX_SESSION_BYTES:
            return Handled(topics.MqttReceipt(413, detail=f"Sessions are limited to {MAX_SESSION_BYTES} bytes"))
        try:
            recorded_by = Header.from_bytes(payload).device_hex
        except (ProtocolError, ValueError) as exc:
            return Handled(topics.MqttReceipt(422, detail=f"Not a v1 session log: {exc}"))
        if recorded_by != device_id:
            # The log names another Clip than the topic: refused, like a token for another rider.
            return Handled(topics.MqttReceipt(403, detail=f"This session was recorded by Clip {recorded_by}"))
        try:
            async with self._database.sessions() as session:
                device = await DeviceRepository(session).get(device_id)
                if device is None or device.athlete_id is None:
                    raise ForbiddenError(f"Clip {device_id} is not paired with a rider")
                ingest = IngestService(session, self._clock, self._network, self._settings, self._section)
                result = await ingest.ingest(device.athlete_id, payload)
                r = result.receipt
                receipt = topics.MqttReceipt(
                    201 if result.created else 200,
                    activity_id=r.activity_id,
                    segments_matched=r.segments_matched,
                    flags_accepted=r.flags_accepted,
                    flags_rejected=r.flags_rejected,
                    events=r.events,
                )
                live = await _live_summary(session, r.activity_id) if result.created else None
                return Handled(receipt, live)
        except ServiceError as exc:
            return Handled(topics.MqttReceipt(_STATUS.get(type(exc), 422), detail=exc.detail))
        except Exception:
            log.exception("ingest failed for a session from %s", device_id)
            return Handled(topics.MqttReceipt(500, detail="Ingest failed; publish the session again later"))


async def _live_summary(session: Any, activity_id: str) -> dict[str, Any]:
    """What a monitor may see of a new ride: its scores, the streets it went through, events and flags.

    No rider id and no track: the trimmed ends never left the phone, and only points
    the city would see anyway (events, flags) are sent with coordinates.
    """
    activity = await session.get(Activity, activity_id)
    segments = (
        await session.scalars(select(ActivitySegment.segment_id).where(ActivitySegment.activity_id == activity_id))
    ).all()
    events = (await session.scalars(select(RideEvent).where(RideEvent.activity_id == activity_id))).all()
    flags = (await session.scalars(select(Flag).where(Flag.activity_id == activity_id))).all()
    return {
        "activityId": activity_id,
        "type": str(activity.type),
        "startedAt": activity.started_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "distanceM": activity.distance_m,
        "durationS": activity.duration_s,
        "scores": {
            "comfort": activity.comfort,
            "safety": activity.safety,
            "air": activity.air,
            "noise": activity.noise,
        },
        "segments": list(segments),
        "events": [
            {"type": str(e.type), "lon": round(e.lon, 6), "lat": round(e.lat, 6), "street": e.street} for e in events
        ],
        "flags": [{"lon": round(f.lon, 6), "lat": round(f.lat, 6), "street": f.street} for f in flags],
    }


# ---------------------------------------------------------------- broker side


@dataclass(frozen=True)
class BrokerAddress:
    hostname: str
    port: int
    tls: bool
    username: str | None
    password: str | None

    @classmethod
    def parse(cls, url: str) -> BrokerAddress:
        """`mqtt://host:1883` or `mqtts://user:pass@host:8883`."""
        parts = urlsplit(url)
        if parts.scheme not in ("mqtt", "mqtts") or not parts.hostname:
            raise ValueError(f"UMI_MQTT_URL must look like mqtt://host:1883 or mqtts://host:8883, got {url!r}")
        tls = parts.scheme == "mqtts"
        return cls(parts.hostname, parts.port or (8883 if tls else 1883), tls, parts.username, parts.password)


def _client(address: BrokerAddress, identifier: str) -> aiomqtt.Client:
    return aiomqtt.Client(
        address.hostname,
        address.port,
        identifier=identifier,
        username=address.username,
        password=address.password,
        protocol=aiomqtt.ProtocolVersion.V5,
        tls_params=aiomqtt.TLSParameters() if address.tls else None,
        max_queued_outgoing_messages=1000,
    )


def _answer_properties(message: aiomqtt.Message) -> tuple[str | None, Properties]:
    """Where to answer (Response Topic) and the Correlation Data to echo."""
    asked = message.properties
    answer = Properties(PacketTypes.PUBLISH)  # type: ignore[no-untyped-call]
    answer.ContentType = "application/json"
    response_topic = getattr(asked, "ResponseTopic", None) if asked is not None else None
    correlation = getattr(asked, "CorrelationData", None) if asked is not None else None
    if correlation:
        answer.CorrelationData = correlation
    return response_topic, answer


async def serve_messages(client: aiomqtt.Client, bridge: IngestBridge) -> None:
    await client.subscribe(topics.shared(topics.SESSIONS_FILTER), qos=topics.SESSION_QOS)
    log.info("subscribed to %s", topics.shared(topics.SESSIONS_FILTER))
    async for message in client.messages:
        topic = message.topic.value
        payload = message.payload if isinstance(message.payload, bytes | bytearray) else b""
        handled = await bridge.handle(topic, bytes(payload))
        response_topic, properties = _answer_properties(message)
        if response_topic is None:
            try:
                response_topic = topics.receipts_topic(topics.device_from_sessions_topic(topic))
            except topics.TopicError:
                continue
        await client.publish(response_topic, handled.receipt.to_json(), qos=topics.RECEIPT_QOS, properties=properties)
        log.info("%s → %s %s", topic, handled.receipt.status, handled.receipt.activity_id or handled.receipt.detail)
        if handled.live is not None:
            await client.publish(
                topics.LIVE_RIDES_TOPIC, json.dumps(handled.live, separators=(",", ":")), qos=topics.LIVE_QOS
            )


async def run_bridge(bridge: IngestBridge, url: str, *, identifier: str = "umi-api-ingest") -> None:
    """Serve sessions until cancelled; reconnects with backoff when the broker goes away."""
    address = BrokerAddress.parse(url)
    delay = 1.0
    while True:
        try:
            async with _client(address, identifier) as client:
                log.info("connected to MQTT broker %s:%s", address.hostname, address.port)
                delay = 1.0
                await serve_messages(client, bridge)
        except aiomqtt.MqttError as exc:
            log.warning(
                "MQTT broker %s:%s unavailable (%s); retrying in %.0f s", address.hostname, address.port, exc, delay
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30.0)
