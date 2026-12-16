"""The simulated phone, uploading over MQTT instead of HTTPS (protocol/README.md §3.2).

Pairing stays an HTTPS call (a one-off account action). Every ride is published
on the Clip's sessions topic with MQTT 5 *Response Topic* and *Correlation
Data*; the backend's receipt comes back on the Clip's receipts topic and is
matched to the waiting upload by its correlation data.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from types import TracebackType
from urllib.parse import urlsplit

import aiomqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties
from umi_protocol import mqtt as topics
from umi_protocol import trim_session
from umi_protocol.constants import FORMAT_MEDIA_TYPE

from .clip import ClipIdentity
from .phone import Athlete, BackendError, Pairing, Phone, Receipt, RequestRejectedError, SyncResult


class MqttPhone:
    """Same interface as `Phone` (`pair`, `sync`), so `run_fleet` uses either."""

    def __init__(self, http: Phone, broker_url: str, *, receipt_timeout_s: float = 30.0, pace_s: float = 0.0) -> None:
        parts = urlsplit(broker_url)
        if parts.scheme not in ("mqtt", "mqtts") or not parts.hostname:
            raise ValueError(f"broker URL must look like mqtt://host:1883, got {broker_url!r}")
        self._http = http
        self._client = aiomqtt.Client(
            parts.hostname,
            parts.port or (8883 if parts.scheme == "mqtts" else 1883),
            identifier=f"umi-sim-{uuid.uuid4().hex[:8]}",
            username=parts.username,
            password=parts.password,
            protocol=aiomqtt.ProtocolVersion.V5,
            tls_params=aiomqtt.TLSParameters() if parts.scheme == "mqtts" else None,
        )
        self._timeout = receipt_timeout_s
        self._pace = pace_s
        self._pace_lock = asyncio.Lock()
        self._waiting: dict[bytes, asyncio.Future[topics.MqttReceipt]] = {}
        self._reader: asyncio.Task[None] | None = None

    async def __aenter__(self) -> MqttPhone:
        try:
            await self._client.__aenter__()
        except aiomqtt.MqttError as exc:
            raise BackendError(None, f"MQTT broker unreachable: {exc}") from None
        await self._client.subscribe(topics.RECEIPTS_FILTER, qos=topics.RECEIPT_QOS)
        self._reader = asyncio.create_task(self._read_receipts())
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        if self._reader is not None:
            self._reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, aiomqtt.MqttError):
                await self._reader
        await self._client.__aexit__(exc_type, exc, tb)

    async def _read_receipts(self) -> None:
        async for message in self._client.messages:
            correlation = getattr(message.properties, "CorrelationData", None) if message.properties else None
            future = self._waiting.pop(bytes(correlation), None) if correlation else None
            if future is None or future.done():
                continue
            try:
                payload = message.payload if isinstance(message.payload, bytes | bytearray) else b""
                future.set_result(topics.MqttReceipt.from_json(bytes(payload)))
            except ValueError as exc:
                future.set_exception(BackendError(None, str(exc)))

    async def pair(self, clip: ClipIdentity, athlete: Athlete) -> Pairing:
        return await self._http.pair(clip, athlete)

    async def sync(self, pairing: Pairing, session: bytes) -> SyncResult:
        """Trim the session, publish it and wait for the backend's receipt."""
        trim = trim_session(session)
        if trim.data is None:
            return SyncResult(trim, None)
        if self._pace:
            # One upload at a time, spaced out: lets a demo watch the rides arrive.
            async with self._pace_lock:
                await asyncio.sleep(self._pace)
        correlation = uuid.uuid4().bytes
        future: asyncio.Future[topics.MqttReceipt] = asyncio.get_running_loop().create_future()
        self._waiting[correlation] = future
        properties = Properties(PacketTypes.PUBLISH)  # type: ignore[no-untyped-call]
        properties.ResponseTopic = topics.receipts_topic(pairing.device_id)
        properties.CorrelationData = correlation
        properties.ContentType = FORMAT_MEDIA_TYPE
        try:
            await self._client.publish(
                topics.sessions_topic(pairing.device_id), trim.data, qos=topics.SESSION_QOS, properties=properties
            )
            answer = await asyncio.wait_for(future, self._timeout)
        except TimeoutError:
            raise BackendError(None, f"no receipt within {self._timeout:.0f} s: is the MQTT bridge on?") from None
        except aiomqtt.MqttError as exc:
            raise BackendError(None, f"MQTT: {exc}") from None
        finally:
            self._waiting.pop(correlation, None)
        if 400 <= answer.status < 500:
            raise RequestRejectedError(answer.status, answer.detail or "refused")
        if not answer.ok:
            raise BackendError(answer.status, answer.detail or "failed")
        receipt = Receipt(
            activity_id=answer.activity_id or "",
            segments_matched=answer.segments_matched,
            flags_accepted=answer.flags_accepted,
            flags_rejected=answer.flags_rejected,
            events=answer.events,
            duplicate=answer.status == 200,
        )
        return SyncResult(trim, receipt)
