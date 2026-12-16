"""MQTT transport v1 (protocol/README.md §3.2): topic names, QoS and the receipt payload.

The phone (or an LTE-M fleet Clip) publishes the trimmed ``.umis`` bytes, exactly
as it would POST them, and the backend answers on the Clip's receipt topic. Both
sides build and parse topics here, so a name can never differ between them.

    umi/v1/clips/{deviceId}/sessions   phone → backend   trimmed .umis bytes, QoS 1
    umi/v1/clips/{deviceId}/receipts   backend → phone   JSON receipt, QoS 1
    umi/v1/live/rides                  backend → monitors  JSON summary of each new ride, QoS 0

``deviceId`` is the Clip's 64-bit id in 16 lowercase hex digits, the same string
the REST API uses. MQTT 5 request/response: the publisher sets *Response Topic*
and *Correlation Data*; the backend echoes the correlation data on its answer.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

PREFIX = "umi/v1"
SESSION_QOS = 1
RECEIPT_QOS = 1
LIVE_QOS = 0

LIVE_RIDES_TOPIC = f"{PREFIX}/live/rides"
# Every Clip's uploads. The backend subscribes through a shared subscription
# (`$share/<group>/...`) so several ingest workers split the load.
SESSIONS_FILTER = f"{PREFIX}/clips/+/sessions"
RECEIPTS_FILTER = f"{PREFIX}/clips/+/receipts"
INGEST_GROUP = "umi-ingest"

_DEVICE = re.compile(r"[0-9a-f]{16}")
_SESSION_TOPIC = re.compile(rf"{re.escape(PREFIX)}/clips/([0-9a-f]{{16}})/sessions")


class TopicError(ValueError):
    """Not a topic of this protocol version."""


def _device(device_id: str) -> str:
    if not _DEVICE.fullmatch(device_id):
        raise TopicError(f"device id must be 16 lowercase hex digits, got {device_id!r}")
    return device_id


def sessions_topic(device_id: str) -> str:
    return f"{PREFIX}/clips/{_device(device_id)}/sessions"


def receipts_topic(device_id: str) -> str:
    return f"{PREFIX}/clips/{_device(device_id)}/receipts"


def shared(topic_filter: str, group: str = INGEST_GROUP) -> str:
    """The MQTT 5 shared subscription for ``topic_filter``: each message goes to one member of ``group``."""
    return f"$share/{group}/{topic_filter}"


def device_from_sessions_topic(topic: str) -> str:
    """The device id in ``umi/v1/clips/{deviceId}/sessions``."""
    match = _SESSION_TOPIC.fullmatch(topic)
    if match is None:
        raise TopicError(f"not a sessions topic: {topic!r}")
    return match.group(1)


@dataclass(frozen=True, slots=True)
class MqttReceipt:
    """The backend's answer to a published session; ``status`` follows the HTTP codes of §3.

    201 processed, 200 already uploaded (same body), 4xx refused (``detail`` says why,
    retrying cannot help), 5xx failed on our side (retry later).
    """

    status: int
    activity_id: str | None = None
    segments_matched: int = 0
    flags_accepted: int = 0
    flags_rejected: int = 0
    events: int = 0
    detail: str | None = None

    @property
    def ok(self) -> bool:
        return self.status in (200, 201)

    def to_json(self) -> bytes:
        body: dict[str, Any] = {"status": self.status}
        if self.ok:
            body |= {
                "activityId": self.activity_id,
                "segmentsMatched": self.segments_matched,
                "flags": {"accepted": self.flags_accepted, "rejected": self.flags_rejected},
                "events": self.events,
            }
        if self.detail is not None:
            body["detail"] = self.detail
        return json.dumps(body, separators=(",", ":")).encode()

    @classmethod
    def from_json(cls, payload: bytes | str) -> MqttReceipt:
        try:
            body = json.loads(payload)
            flags = body.get("flags") or {}
            return cls(
                status=int(body["status"]),
                activity_id=body.get("activityId"),
                segments_matched=int(body.get("segmentsMatched", 0)),
                flags_accepted=int(flags.get("accepted", 0)),
                flags_rejected=int(flags.get("rejected", 0)),
                events=int(body.get("events", 0)),
                detail=body.get("detail"),
            )
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ValueError(f"not a receipt: {payload[:200]!r}") from exc
