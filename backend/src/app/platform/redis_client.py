"""The one place a Redis client is made (`07` FR-422, #2086).

A Redis client left to the library's defaults behaves as the installed version decides, and two
of ours depend on a default: the scoring rate limiter on there being no retry (RL-1347 rule 5),
and the deployment-switch subscriber on there being no read timeout. So `build` takes every
setting a client's behaviour depends on, each keyword-only with no default: a caller cannot
leave one to the library. Each caller keeps its values as constants beside its own builder.
"""

from __future__ import annotations

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

__all__ = ["build"]


def build(
    url: str,
    *,
    socket_timeout: float | None,
    socket_connect_timeout: float | None,
    retries: int,
    health_check_interval: int,
) -> Redis:
    """A client for `url` with every timeout, the retry count and the health check stated.

    `retries` is the number of retries of a command after the first attempt, with no backoff
    between them: a retry repeats the command, and a reconnect with its handshake inside a
    retried command is repeated with it; the socket connect itself and a command's first
    connection are not retried. `None` for a timeout means no limit.
    """
    client: Redis = Redis.from_url(
        url,
        socket_timeout=socket_timeout,
        socket_connect_timeout=socket_connect_timeout,
        retry=Retry(NoBackoff(), retries),
        health_check_interval=health_check_interval,
    )
    return client
