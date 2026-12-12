"""An idle switch subscription keeps listening (`03` FR-268, `07` FR-422).

The switch subscriber reads its channel for as long as nothing is published. With a read timeout
it would raise when the timeout passes and stop listening, so `build_switch_client` states none.
This holds it against a real Redis: a subscription idle for longer than a few-second default
still receives the next message, and its listener has not ended.

The Redis is the one `GIP_REDIS_URL` names, on database 12 whatever index that URL gives. A
subscription and a publish write no key.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest

from app.platform.deployment_switch import build_switch_client

#: Longer than the 5 s socket timeout a later redis client is read as defaulting to (#2085).
_IDLE_SECONDS = 6
_DELIVERY_SECONDS = 2


def _database_12(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path="/12"))


@pytest.mark.req("FR-268")
async def test_an_idle_subscription_still_receives_the_next_message() -> None:
    url = _database_12(os.environ["GIP_REDIS_URL"])
    channel = f"gip:test:switch-idle:{uuid.uuid4().hex}"
    subscriber = build_switch_client(url)
    publisher = build_switch_client(url)
    pubsub = subscriber.pubsub()
    received: asyncio.Queue[Any] = asyncio.Queue()
    listener: asyncio.Task[None] | None = None

    async def _listen() -> None:
        async for raw in pubsub.listen():
            if raw["type"] == "message":
                await received.put(raw["data"])

    try:
        await pubsub.subscribe(channel)
        listener = asyncio.create_task(_listen())
        await asyncio.sleep(_IDLE_SECONDS)
        assert not listener.done(), f"the idle listener ended: {listener.exception()!r}"
        await publisher.publish(channel, b"after-idle")
        data = await asyncio.wait_for(received.get(), timeout=_DELIVERY_SECONDS)
        assert data == b"after-idle"
        assert not listener.done()
    finally:
        if listener is not None:
            listener.cancel()
            await asyncio.gather(listener, return_exceptions=True)
        await pubsub.aclose()  # type: ignore[no-untyped-call]
        await subscriber.aclose()
        await publisher.aclose()
