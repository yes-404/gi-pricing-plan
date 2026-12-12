"""Every Redis client the platform builds states its timeouts and retry policy (`07` FR-422).

A Redis client left to the library's defaults behaves as the installed version decides. Two of
ours depend on a default being what it is today: the scoring rate limiter on there being no
retry (RL-1347 rule 5's "about 100 ms" is two 50 ms timeouts, once), and the deployment-switch
subscriber on there being no read timeout (an idle subscription must keep listening). So every
client is built by `platform.redis_client.build`, which takes each setting with no default.

Nothing here reaches a Redis server: a client and its connection are built and their settings
read, and a connect is refused by a closed port or held by a stand-in for the socket connect.
"""

from __future__ import annotations

import ast
import asyncio
import socket
from pathlib import Path
from typing import Any

import pytest
import redis.exceptions
from redis.asyncio.connection import Connection

from app.platform import deployment_switch, diff_cache, rate_limit, redis_client, tenancy

_ROOT = Path(__file__).resolve().parents[2]
_SRC = _ROOT / "backend" / "src"
_BUILDER = _SRC / "app" / "platform" / "redis_client.py"
_URL = "redis://127.0.0.1:1/12"

#: The callables that make a Redis client. Only the builder may call them.
_CLIENT_MAKERS = frozenset({"from_url", "Redis", "StrictRedis"})


def _client_constructions() -> list[str]:
    """Each call in `backend/src` of a callable that makes a Redis client, as `path:line`."""
    found: list[str] = []
    for path in sorted(_SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            if name in _CLIENT_MAKERS:
                found.append(f"{path.relative_to(_ROOT)}:{node.lineno}")
    return found


@pytest.mark.req("FR-422")
def test_only_the_builder_makes_a_redis_client() -> None:
    builder = str(_BUILDER.relative_to(_ROOT))
    outside = [site for site in _client_constructions() if not site.startswith(builder + ":")]
    assert outside == [], f"a Redis client made outside {builder}: {outside}"


def _broker_client(url: str) -> Any:
    make = getattr(tenancy, "_broker_client", None)
    assert make is not None, "tenancy builds its broker client inline, not by `_broker_client`"
    return make(url)


def _diff_cache_client(url: str) -> Any:
    return diff_cache.DiffCache.from_url(url)._client


#: Each client, and the settings it must state: (socket_timeout, socket_connect_timeout,
#: retries, health_check_interval). The values are today's on redis 6.4.0; this change states
#: them and changes none.
_EXPECTED = {
    "rate limiter": (rate_limit.build_redis_client, (0.05, 0.05, 0, 0)),
    "deployment switch": (deployment_switch.build_switch_client, (None, 5, 0, 30)),
    "tenancy check": (_broker_client, (None, None, 0, 0)),
    "diff cache": (_diff_cache_client, (None, None, 0, 0)),
}


@pytest.mark.req("FR-422")
@pytest.mark.parametrize("client_name", sorted(_EXPECTED))
def test_each_redis_client_states_its_timeouts_and_retries(client_name: str) -> None:
    make, (socket_timeout, connect_timeout, retries, health_check) = _EXPECTED[client_name]
    client = make(_URL)
    kwargs = client.connection_pool.connection_kwargs
    stated = {"socket_timeout", "socket_connect_timeout", "retry", "health_check_interval"}
    left = sorted(stated - kwargs.keys())
    assert left == [], f"{client_name} leaves {left} to the library"
    assert kwargs["socket_timeout"] == socket_timeout
    assert kwargs["socket_connect_timeout"] == connect_timeout
    assert kwargs["health_check_interval"] == health_check
    connection = client.connection_pool.make_connection()
    assert connection.retry.get_retries() == retries


def _closed_port() -> int:
    """A local port with nothing listening on it: bound by the system, then released."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
    return port


@pytest.mark.req("FR-422")
@pytest.mark.parametrize("failure", ["refused", "connect timeout"])
async def test_a_failed_socket_connect_is_not_retried(
    failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On redis-py 6.4.0 a retry repeats the command, and a reconnect with its handshake inside a
    retried command is repeated with it; the socket connect itself and a command's first
    connection are not retried. So a client built with 3 retries makes ONE connect attempt when
    the connect is refused, and one when it times out, and ends with redis-py's error by name.

    This holds the library's behaviour that `07` FR-422 states, for the next client version
    (#2085) to be checked against."""
    attempts = 0
    connect = Connection._connect

    async def _counted(self: Connection) -> None:
        nonlocal attempts
        attempts += 1
        await connect(self)  # type: ignore[no-untyped-call]

    monkeypatch.setattr(Connection, "_connect", _counted)
    expected: type[redis.exceptions.RedisError] = redis.exceptions.ConnectionError
    if failure == "connect timeout":

        async def _never_connects(*_: Any, **__: Any) -> Any:
            await asyncio.sleep(10)

        monkeypatch.setattr(asyncio, "open_connection", _never_connects)
        expected = redis.exceptions.TimeoutError
    client = redis_client.build(
        f"redis://127.0.0.1:{_closed_port()}/12",
        socket_timeout=0.05,
        socket_connect_timeout=0.05,
        retries=3,
        health_check_interval=0,
    )
    connection = client.connection_pool.make_connection()  # type: ignore[no-untyped-call]
    assert connection.retry.get_retries() == 3
    try:
        async with asyncio.timeout(2):
            with pytest.raises(expected):
                await client.ping()
    finally:
        await client.aclose()
    assert attempts == 1, f"{failure}: the connect was attempted {attempts} times with 3 retries"
