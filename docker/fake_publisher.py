#!/usr/bin/env python3
"""
Publish random sensor data to the MQTT broker, so the live plots of the web interface can be demonstrated without any
hardware. Used by the "fake-publisher" service (profile "demo") of docker-compose.yml.

The messages look exactly like the ones published by the Kraken sensor daemon:
``{"timestamp": <unix time>, "uuid": "<sensor uuid>", "sid": <sensor id>, "value": <number>, "unit": "<unit>"}``
on fixed sensor UUIDs and topics (``CHANNELS``). To see the data in the web interface, create sensors with these UUIDs
and topics.

Environment variables: MQTT_HOST (default "localhost", "host:port" is allowed), MQTT_CLIENT_USER,
MQTT_CLIENT_PASSWORD, FAKE_PUBLISHER_INTERVAL (in seconds, default 1).
"""

import asyncio
import json
import logging
import math
import os
import random
import time
from dataclasses import dataclass

import aiomqtt


@dataclass(frozen=True)
class FakeChannel:  # pylint: disable=too-many-instance-attributes
    """A sensor channel that produces a slow sine wave with some noise."""

    uuid: str
    sid: int
    topic: str
    unit: str
    offset: float
    amplitude: float
    period: float  # in s
    noise: float

    def payload(self, timestamp: float) -> dict[str, str | int | float]:
        """Create the message of the sensor daemon for the given point in time."""
        value = (
            self.offset
            + self.amplitude * math.sin(2 * math.pi * timestamp / self.period)
            + random.gauss(0, self.noise)  # nosec B311 # demo data, no cryptography
        )
        return {"timestamp": timestamp, "uuid": self.uuid, "sid": self.sid, "value": round(value, 6), "unit": self.unit}


# Create sensors with these UUIDs and topics in the web interface to see the data
CHANNELS = (
    FakeChannel(
        "0d2f6f7e-8a5b-4b8e-b0c1-7f3e2d1c9a01", 0, "sensors/lab101/dmm/voltage", "V", 9.99995, 0.00002, 600, 0.000002
    ),
    FakeChannel("9f4e8b2a-6c1d-4e3f-a5b7-2d8c0e1f4a33", 0, "sensors/lab101/humidity", "%rH", 42.0, 3.0, 900, 0.2),
    FakeChannel("9f4e8b2a-6c1d-4e3f-a5b7-2d8c0e1f4a33", 1, "sensors/lab101/temperature", "°C", 22.5, 0.5, 300, 0.02),
    FakeChannel(
        "5a8c3e1f-7b2d-4c9a-9e0f-3b6d8a2c1e55", 0, "sensors/lab101/labnode/temperature", "K", 295.0, 0.1, 120, 0.002
    ),
    FakeChannel("5a8c3e1f-7b2d-4c9a-9e0f-3b6d8a2c1e55", 17, "sensors/lab101/labnode/output", "", 1500, 200, 120, 5),
)


def parse_host(host: str) -> tuple[str, int]:
    """Split "host[:port]" into the host name and the port (default 1883)."""
    hostname, _, port = host.partition(":")
    return hostname, int(port) if port else 1883


async def main() -> None:
    """Connect to the broker and publish a value for every channel in each interval. Reconnects on errors."""
    hostname, port = parse_host(os.getenv("MQTT_HOST", "localhost").split(",")[0].strip())
    interval = float(os.getenv("FAKE_PUBLISHER_INTERVAL", "1"))
    logger = logging.getLogger("fake_publisher")
    while "not stopped":
        try:
            async with aiomqtt.Client(
                hostname=hostname,
                port=port,
                username=os.getenv("MQTT_CLIENT_USER") or None,
                password=os.getenv("MQTT_CLIENT_PASSWORD") or None,
                identifier="kraken-webui-fake-publisher",
            ) as client:
                logger.info("Connected to %s:%i. Publishing %i channels.", hostname, port, len(CHANNELS))
                while "connected":
                    timestamp = time.time()
                    for channel in CHANNELS:
                        await client.publish(channel.topic, payload=json.dumps(channel.payload(timestamp)), qos=0)
                    await asyncio.sleep(interval)
        except aiomqtt.MqttError as exc:
            logger.warning("Connection to %s:%i lost (%s). Reconnecting in 3 s.", hostname, port, exc)
            await asyncio.sleep(3)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
