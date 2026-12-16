"""A simulated fleet uploading over a real MQTT broker (Mosquitto) to the backend's ingest bridge.

The same path as ``umi-sim fleet --api ... --mqtt ...`` against ``umi-api serve``
with ``UMI_MQTT_URL`` set (infra/README.md, "MQTT demo"): Clips are paired over
HTTPS (in-process), every ride is published on its Clip's sessions topic, the
bridge ingests it and answers on the receipts topic, and the live feed gets one
summary per new ride. Skipped when ``mosquitto`` is not installed.
"""

import asyncio
import contextlib
import json
import shutil
import socket
import subprocess
from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
from pathlib import Path

import aiomqtt
import httpx
import pytest
from umi_api.clock import FixedClock
from umi_api.main import create_app
from umi_api.mqtt import BrokerAddress, IngestBridge, serve_messages
from umi_api.settings import Environment, Settings
from umi_protocol import mqtt as topics
from umi_sim.clip import KeyStore
from umi_sim.fleet import plan, run_fleet
from umi_sim.mqtt_phone import MqttPhone
from umi_sim.phone import Phone
from umi_sim.simulation import City

from .demo import API_URL, DEMO_NOW

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(shutil.which("mosquitto") is None, reason="needs the mosquitto broker"),
]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


@pytest.fixture
def broker(tmp_path: Path) -> Iterator[str]:
    port = _free_port()
    conf = tmp_path / "mosquitto.conf"
    conf.write_text(f"listener {port} 127.0.0.1\nallow_anonymous true\nmax_packet_size 3145728\n")
    process = subprocess.Popen(["mosquitto", "-c", str(conf)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), timeout=0.1):
                break
            subprocess.run(["sleep", "0.1"], check=False)
        yield f"mqtt://127.0.0.1:{port}"
    finally:
        process.terminate()
        process.wait(timeout=5)


@pytest.fixture
async def backend(seeded_db: Path, tmp_path: Path, broker: str) -> AsyncIterator[httpx.AsyncClient]:
    """The API in-process for pairing and reads, and its MQTT bridge connected to the broker."""
    path = tmp_path / "umi-e2e.db"
    shutil.copyfile(seeded_db, path)
    app = create_app(
        Settings(env=Environment.TEST, database_url=f"sqlite+aiosqlite:///{path}"), clock=FixedClock(DEMO_NOW)
    )
    address = BrokerAddress.parse(broker)
    async with aiomqtt.Client(address.hostname, address.port, protocol=aiomqtt.ProtocolVersion.V5) as mqtt_client:
        serving = asyncio.create_task(serve_messages(mqtt_client, IngestBridge.for_app(app.state)))
        await asyncio.sleep(0.2)  # subscribed before the first publish
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=API_URL) as client:
            yield client
        serving.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await serving
    await app.state.database.dispose()


async def test_a_fleet_uploads_over_mqtt(city: City, keys: KeyStore, backend: httpx.AsyncClient, broker: str) -> None:
    rides = plan(city.network, riders=3, days=1, start=DEMO_NOW.date() - timedelta(days=1), seed=11)
    address = BrokerAddress.parse(broker)
    live: list[dict[str, object]] = []

    async with aiomqtt.Client(address.hostname, address.port, protocol=aiomqtt.ProtocolVersion.V5) as monitor:
        await monitor.subscribe(topics.LIVE_RIDES_TOPIC)

        async def watch() -> None:
            async for message in monitor.messages:
                live.append(json.loads(bytes(message.payload)))  # type: ignore[arg-type]

        watching = asyncio.create_task(watch())
        async with MqttPhone(Phone(backend, API_URL, attempts=1), broker, receipt_timeout_s=20) as phone:
            report = await run_fleet(city, rides, keys=keys, phone=phone, concurrency=4)
            again = await run_fleet(city, rides, keys=keys, phone=phone, concurrency=4)
        await asyncio.sleep(0.3)
        watching.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watching

    assert report.failed == 0, report.errors
    assert report.uploaded == report.recorded - report.too_short > 0
    # Publishing the same sessions again is safe: every receipt says "already there".
    assert (again.uploaded, again.duplicates, again.failed) == (report.uploaded, report.uploaded, 0)
    # One live summary per new ride, none for the duplicates; streets and points only.
    assert len(live) == report.uploaded
    assert all(summary["segments"] and "athleteId" not in summary for summary in live)

    feed = await backend.get("/v1/feed", headers={"Authorization": "Bearer dev:sim-0001"})
    assert feed.status_code == 200
