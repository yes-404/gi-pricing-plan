"""The compose deployment path's shape (WK-674 Slice 4; FR-434, FR-435, FR-415, FD-1211).

These tests read `deploy/docker-compose.yml` and need no Docker. They hold the *shape* the
runtime tests rely on: `api` does not need `worker`, migrations are their own one-shot step,
the worker has a memory backstop, and `api` has one too and restarts unless stopped on
purpose. The runtime proofs (NFR-534 serving with no worker, NFR-531 rolling N-1 to N) are in
`test_deploy_stack_runtime.py`.

`yaml` is imported directly: PyYAML is a runtime dependency of `uvicorn[standard]`, which
`backend/pyproject.toml` declares, so it is present wherever this suite runs.
"""

from __future__ import annotations

import copy
import pathlib
import re
import sys
from typing import Any

import annotated_types
import pytest
import yaml
from backend.tests.deploy_stack_helpers import one_beat_problems, own_postgres_owner_url

from app.api.body_limit import MIB
from app.config import Environment, Settings
from app.platform.jobs import DEFAULT_QUEUE_FOR_KIND
from app.worker.celery_app import RELAY_QUEUE

COMPOSE = pathlib.Path(__file__).resolve().parents[2] / "deploy" / "docker-compose.yml"


def _load() -> dict[str, Any]:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))


def _needs(services: dict[str, Any], name: str) -> set[str]:
    """Every service `name` transitively starts, through `depends_on`."""
    seen: set[str] = set()
    todo = [name]
    while todo:
        deps = services[todo.pop()].get("depends_on") or {}
        for dep in deps:
            if dep not in seen:
                seen.add(dep)
                todo.append(dep)
    return seen


def _runs_alembic(service: dict[str, Any]) -> bool:
    command = service.get("command") or []
    words = command.split() if isinstance(command, str) else command
    return any("alembic" in word for word in words)


def api_needs_no_worker(compose: dict[str, Any]) -> list[str]:
    """FR-434 / NFR-534: `api` starts, and keeps serving, with `worker` absent."""
    services = compose["services"]
    workers = set(_celery_workers(compose))
    return [f"api needs {name}" for name in sorted(_needs(services, "api") & workers)]


def migrations_are_their_own_step(compose: dict[str, Any]) -> list[str]:
    """FR-435: one one-shot service migrates; `api` waits for it; nothing else migrates."""
    services = compose["services"]
    problems = []
    migrate = services.get("migrate", {})
    if not _runs_alembic(migrate):
        problems.append("migrate does not run alembic")
    if migrate.get("restart") != "no":
        problems.append("migrate is not one-shot (restart must be 'no')")
    gate = (services["api"].get("depends_on") or {}).get("migrate", {})
    if gate.get("condition") != "service_completed_successfully":
        problems.append("api does not wait for migrate to complete successfully")
    problems += [
        f"{name} runs alembic"
        for name, svc in services.items()
        if name != "migrate" and _runs_alembic(svc)
    ]
    return problems


def _celery_workers(compose: dict[str, Any]) -> dict[str, list[str]]:
    """Every service whose command runs `celery -A app.worker.entrypoint worker`."""
    found: dict[str, list[str]] = {}
    for name, svc in compose["services"].items():
        command = svc.get("command") or []
        words = command.split() if isinstance(command, str) else list(command)
        if "celery" in words and "worker" in words:
            found[name] = words
    return found


def _queues_of(words: list[str]) -> set[str] | None:
    """The comma-split argument after `--queues`, or None when the command has none."""
    if "--queues" not in words:
        return None
    return set(words[words.index("--queues") + 1].split(","))


def worker_has_a_memory_backstop(compose: dict[str, Any]) -> list[str]:
    """FR-415 (PL-8022 DP-Q1 (b)): at least one worker exists and EVERY worker has a limit."""
    workers = _celery_workers(compose)
    problems = [] if workers else ["no worker service runs celery"]
    problems += [
        f"{name} has no mem_limit"
        for name in sorted(workers)
        if not compose["services"][name].get("mem_limit")
    ]
    return problems


def api_restarts_and_has_a_memory_limit(compose: dict[str, Any]) -> list[str]:
    """#2067 (decided 2026-12-07): `api` restarts after an abnormal end, but not after a stop
    made on purpose (`roll-api.sh` stops the old replicas, then removes them), so the policy is
    `unless-stopped`. It runs under a memory limit that an environment variable overrides, as
    the workers' limits are."""
    api = compose["services"]["api"]
    problems: list[str] = []
    if api.get("restart") != "unless-stopped":
        problems.append(f"api restart is {api.get('restart')!r}, not 'unless-stopped'")
    limit = api.get("mem_limit")
    if not limit:
        problems.append("api has no mem_limit")
    elif not re.fullmatch(r"\$\{GIP_API_MEM_LIMIT:-\d+[kmg]\}", str(limit)):
        problems.append(f"api mem_limit is {limit!r}, not ${{GIP_API_MEM_LIMIT:-<n>[kmg]}}")
    return problems


def routed_queues() -> set[str]:
    """Every pool the routing table names, read from the table at call time (PL-8022 E4.2)."""
    return {q.value for q in DEFAULT_QUEUE_FOR_KIND.values()}


def consumed_queues(compose: dict[str, Any]) -> set[str]:
    """The union of `--queues` over every celery worker service."""
    consumed: set[str] = set()
    for words in _celery_workers(compose).values():
        consumed |= _queues_of(words) or set()
    return consumed


def every_routed_queue_is_consumed(compose: dict[str, Any]) -> list[str]:
    """FR-415 / PL-8022 E4.2 + E4.4: consumed >= routed | {RELAY_QUEUE}; derived, not listed."""
    problems = [
        f"worker service {name} names no --queues"
        for name, words in sorted(_celery_workers(compose).items())
        if _queues_of(words) is None
    ]
    expected = routed_queues() | {RELAY_QUEUE.value}
    return problems + [
        f"queue {q} is routed to and never consumed"
        for q in sorted(expected - consumed_queues(compose))
    ]


def each_worker_consumes_one_pool(compose: dict[str, Any]) -> list[str]:
    """FR-405 (PL-8022 DP-Q1 (b)): one service per pool, so each pool is sized independently."""
    return [
        f"worker service {name} consumes {len(queues)} queues"
        for name, words in sorted(_celery_workers(compose).items())
        if len(queues := _queues_of(words) or set()) > 1
    ]


def one_image_three_roles(compose: dict[str, Any]) -> list[str]:
    services = compose["services"]
    names = ["api", "migrate", *_celery_workers(compose)]
    images = {services[n].get("image") for n in names}
    return [] if len(images) == 1 else [f"{'/'.join(names)} use {len(images)} images"]


def api_declares_its_worker_count(compose: dict[str, Any]) -> list[str]:
    """PL-1766 D5.13 (DP-S5-Q2 (a)): the `api` service sets `WEB_CONCURRENCY` itself, so the
    process count N per container is declared in compose, not left to uvicorn's default, and
    the image's `CMD` is untouched (uvicorn reads the variable)."""
    api = compose["services"]["api"]
    declared = (api.get("environment") or {}).get("WEB_CONCURRENCY")
    problems: list[str] = []
    if declared is None:
        problems.append("api does not set WEB_CONCURRENCY")
    elif not str(declared).startswith("${") and not str(declared).isdigit():
        problems.append(f"api WEB_CONCURRENCY is {declared!r}, not an integer or an interpolation")
    if any("--workers" in str(w) for w in api.get("command") or []):
        problems.append("api passes --workers: the count must come from WEB_CONCURRENCY alone")
    return problems


def _beat_words(compose: dict[str, Any]) -> list[str]:
    command = compose["services"].get("scheduler", {}).get("command") or []
    return command.split() if isinstance(command, str) else list(command)


def scheduler_is_under_the_app_profile(compose: dict[str, Any]) -> list[str]:
    """FR-432 / FR-413: a `scheduler` service exists, and only the `app` profile starts it."""
    scheduler = compose["services"].get("scheduler")
    if scheduler is None:
        return ["no service named scheduler"]
    if "app" not in (scheduler.get("profiles") or []):
        return ["scheduler is not under the app profile"]
    return []


def scheduler_runs_beat_from_the_one_image(compose: dict[str, Any]) -> list[str]:
    """FR-432 / FR-413 / FR-406: `scheduler` runs `celery -A app.worker.entrypoint beat` from
    `api`'s image (ported from SL-1689's c80009ad)."""
    scheduler = compose["services"].get("scheduler")
    if scheduler is None:
        return ["no service named scheduler"]
    problems = []
    if scheduler.get("image") != compose["services"]["api"].get("image"):
        problems.append("scheduler does not use api's image")
    words = _beat_words(compose)
    if words[:4] != ["celery", "-A", "app.worker.entrypoint", "beat"]:
        problems.append(f"scheduler command is {words!r}, not celery ... beat")
    return problems


def scheduler_keeps_its_schedule_file_under_tmp(compose: dict[str, Any]) -> list[str]:
    """FR-432 / FR-413: the image's cwd is not writable by the container user, so beat must be
    given `--schedule <path under /tmp>`. S1c's ledger, section S1c-5, setup fault 2: the first
    `scheduler` start exited 1 with `Permission denied: 'celerybeat-schedule'`."""
    if "scheduler" not in compose["services"]:
        return ["no service named scheduler"]
    words = _beat_words(compose)
    if "--schedule" not in words:
        return ["scheduler names no --schedule file"]
    at = words.index("--schedule") + 1
    path = words[at] if at < len(words) else ""
    return (
        [] if path.startswith("/tmp/") else [f"scheduler --schedule is {path!r}, not under /tmp/"]
    )


def scheduler_is_one_process(compose: dict[str, Any]) -> list[str]:
    """FR-413: the tick is "a single periodic Celery beat task"; two beats relay twice."""
    scheduler = compose["services"].get("scheduler", {})
    copies = max((scheduler.get("deploy") or {}).get("replicas", 1), scheduler.get("scale", 1))
    return (
        [f"scheduler runs {copies} copies; two beats relay the outbox twice"] if copies > 1 else []
    )


def scheduler_starts_after_its_dependencies(compose: dict[str, Any]) -> list[str]:
    """It reads the schema and talks to Redis, as `worker` does, so waits for both."""
    deps = compose["services"].get("scheduler", {}).get("depends_on") or {}
    problems = []
    if (deps.get("migrate") or {}).get("condition") != "service_completed_successfully":
        problems.append("scheduler does not wait for migrate to complete")
    if (deps.get("redis") or {}).get("condition") != "service_healthy":
        problems.append("scheduler does not wait for redis to be healthy")
    return problems


FRONTEND_DOCKERFILE = "deploy/frontend.Dockerfile"
FRONTEND_NGINX = COMPOSE.parent / "frontend.nginx.conf"
ROOT_DOCKERIGNORE = COMPOSE.parents[1] / ".dockerignore"


def frontend_is_built_from_its_dockerfile(compose: dict[str, Any]) -> list[str]:
    """FR-432: `frontend` exists under `app` and is built from `deploy/frontend.Dockerfile`."""
    frontend = compose["services"].get("frontend")
    if frontend is None:
        return ["no service named frontend"]
    problems = []
    if "app" not in (frontend.get("profiles") or []):
        problems.append("frontend is not under the app profile")
    build = frontend.get("build")
    dockerfile = build.get("dockerfile") if isinstance(build, dict) else None
    if dockerfile != FRONTEND_DOCKERFILE:
        problems.append(f"frontend dockerfile is {dockerfile!r}, not {FRONTEND_DOCKERFILE}")
    if "lb" not in (frontend.get("depends_on") or {}):
        problems.append("frontend does not depend on lb")
    ports = [str(p) for p in frontend.get("ports") or []]
    if not any(p.startswith("127.0.0.1:${GIP_WEB_PORT:-5173}:") for p in ports):
        problems.append("frontend does not publish ${GIP_WEB_PORT:-5173} on 127.0.0.1")
    return problems


def nginx_conf_problems(conf: str) -> list[str]:
    problems = []
    if "location /api/" not in conf or "lb:8000" not in conf:
        problems.append("the nginx conf has no /api/ proxy block to lb:8000")
    if "try_files" not in conf or "/index.html" not in conf:
        problems.append("the nginx conf has no history fallback to index.html")
    return problems


def frontend_proxies_api_to_lb(_compose: dict[str, Any]) -> list[str]:
    """FR-432: the browser stays same-origin: `/api/` goes to `lb:8000`, read from the conf."""
    if not FRONTEND_NGINX.exists():
        return [f"{FRONTEND_NGINX.name} does not exist"]
    return nginx_conf_problems(FRONTEND_NGINX.read_text(encoding="utf-8"))


def backend_image_context_still_excludes_the_frontend(_compose: dict[str, Any]) -> list[str]:
    """Guard (green at base and head): the frontend image brings `frontend/` in through its own
    ignore file, never by widening the backend image's root `.dockerignore`."""
    lines = {ln.strip() for ln in ROOT_DOCKERIGNORE.read_text(encoding="utf-8").splitlines()}
    return [
        f"the root .dockerignore no longer excludes {x}"
        for x in ("frontend", "docs")
        if x not in lines
    ]


CHECKS = [
    api_needs_no_worker,
    migrations_are_their_own_step,
    worker_has_a_memory_backstop,
    every_routed_queue_is_consumed,
    each_worker_consumes_one_pool,
    one_image_three_roles,
    api_declares_its_worker_count,
    api_restarts_and_has_a_memory_limit,
    scheduler_is_under_the_app_profile,
    scheduler_runs_beat_from_the_one_image,
    scheduler_keeps_its_schedule_file_under_tmp,
    scheduler_is_one_process,
    scheduler_starts_after_its_dependencies,
    frontend_is_built_from_its_dockerfile,
    frontend_proxies_api_to_lb,
    backend_image_context_still_excludes_the_frontend,
]


@pytest.mark.req("FR-434")
@pytest.mark.req("NFR-534")
def test_api_does_not_depend_on_the_worker() -> None:
    assert api_needs_no_worker(_load()) == []


@pytest.mark.req("FR-435")
@pytest.mark.req("NFR-531")
def test_migrations_are_a_separate_one_shot_step_that_api_waits_for() -> None:
    assert migrations_are_their_own_step(_load()) == []


@pytest.mark.req("FR-415")
@pytest.mark.req("FR-412")
def test_the_worker_service_carries_a_memory_limit() -> None:
    assert worker_has_a_memory_backstop(_load()) == []


def test_the_api_restarts_unless_stopped_and_carries_a_memory_limit() -> None:
    assert api_restarts_and_has_a_memory_limit(_load()) == []


@pytest.mark.req("FR-415")
def test_every_routed_queue_is_consumed() -> None:
    assert consumed_queues(_load()) >= routed_queues() | {RELAY_QUEUE.value}, (
        every_routed_queue_is_consumed(_load())
    )


@pytest.mark.req("FR-405")
def test_each_worker_service_consumes_one_pool() -> None:
    assert each_worker_consumes_one_pool(_load()) == []


@pytest.mark.req("FR-415")
def test_the_consumed_set_is_derived_from_the_table_not_copied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hard-coded expected set cannot name a pool the table gained after it was written."""

    class _Phantom:
        value = "phantom"

    from app.platform.jobs import JobKind

    table: dict[Any, Any] = {**DEFAULT_QUEUE_FOR_KIND, JobKind.BLOB_GC: _Phantom()}
    monkeypatch.setattr(sys.modules[__name__], "DEFAULT_QUEUE_FOR_KIND", table)
    assert "queue phantom is routed to and never consumed" in every_routed_queue_is_consumed(
        _load()
    )


@pytest.mark.req("FR-415")
def test_the_relay_queue_is_asserted_even_when_no_kind_routes_to_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DP-Q2 (a): route every kind to `compute` and drop `default` from the workers.

    The routed-only form (b) passes on this input; the relay-aware form (a) names `default`.
    """
    from app.platform.jobs import JobQueue

    moved = dict.fromkeys(DEFAULT_QUEUE_FOR_KIND, JobQueue.COMPUTE)
    monkeypatch.setattr(sys.modules[__name__], "DEFAULT_QUEUE_FOR_KIND", moved)
    compose = copy.deepcopy(_load())
    _drop_queue_everywhere(compose, "default")
    assert routed_queues() <= consumed_queues(compose), "form (b) is meant to pass here"
    assert "queue default is routed to and never consumed" in every_routed_queue_is_consumed(
        compose
    )


@pytest.mark.req("FR-434")
def test_api_worker_and_migrate_are_one_image() -> None:
    assert one_image_three_roles(_load()) == []


@pytest.mark.req("NFR-489")
def test_api_declares_its_worker_count_through_web_concurrency() -> None:
    assert api_declares_its_worker_count(_load()) == []


@pytest.mark.req("FR-432")
@pytest.mark.req("FR-413")
@pytest.mark.req("FR-406")
def test_the_scheduler_exists_under_the_app_profile() -> None:
    assert scheduler_is_under_the_app_profile(_load()) == []


@pytest.mark.req("FR-432")
@pytest.mark.req("FR-413")
@pytest.mark.req("FR-406")
def test_the_scheduler_runs_beat_from_the_one_image() -> None:
    assert scheduler_runs_beat_from_the_one_image(_load()) == []


@pytest.mark.req("FR-432")
@pytest.mark.req("FR-413")
@pytest.mark.req("FR-406")
def test_the_scheduler_keeps_its_beat_schedule_file_under_tmp() -> None:
    assert scheduler_keeps_its_schedule_file_under_tmp(_load()) == []


@pytest.mark.req("FR-432")
@pytest.mark.req("FR-413")
def test_the_scheduler_is_one_process() -> None:
    assert "scheduler" in _load()["services"], "no service named scheduler"
    assert scheduler_is_one_process(_load()) == []


@pytest.mark.req("FR-432")
def test_the_scheduler_waits_for_migrate_and_redis() -> None:
    assert scheduler_starts_after_its_dependencies(_load()) == []


@pytest.mark.req("FR-432")
def test_the_frontend_is_built_from_its_dockerfile_behind_lb() -> None:
    assert frontend_is_built_from_its_dockerfile(_load()) == []


@pytest.mark.req("FR-432")
def test_the_frontend_proxies_api_to_lb_and_falls_back_to_the_spa() -> None:
    assert frontend_proxies_api_to_lb(_load()) == []


@pytest.mark.req("FR-432")
def test_the_backend_image_context_still_excludes_the_frontend() -> None:
    """A guard, not a red-first check: green at the base and at the head."""
    assert backend_image_context_still_excludes_the_frontend(_load()) == []


@pytest.mark.req("FR-434")
@pytest.mark.req("FR-435")
def test_the_default_up_is_still_only_the_backing_services() -> None:
    """The path is behind the `app` profile: the default `up` claims nothing it cannot run."""
    services = _load()["services"]
    default = {n for n, s in services.items() if not s.get("profiles")}
    assert default == {"postgres", "redis", "minio"}


# -- broken-input proofs: each check names the break it exists to catch --------------------


def _break_api_imports_worker(c: dict[str, Any]) -> None:
    c["services"]["api"]["depends_on"]["worker-compute"] = {"condition": "service_started"}


def _break_api_migrates_at_start(c: dict[str, Any]) -> None:
    c["services"]["api"]["command"] = ["sh", "-c", "alembic upgrade head && uvicorn app.main:app"]


def _break_migrate_not_awaited(c: dict[str, Any]) -> None:
    del c["services"]["api"]["depends_on"]["migrate"]


def _break_no_memory_limit(c: dict[str, Any]) -> None:
    for name in _celery_workers(c):
        del c["services"][name]["mem_limit"]
        break


def _break_api_without_restart(c: dict[str, Any]) -> None:
    del c["services"]["api"]["restart"]


def _break_api_restarts_always(c: dict[str, Any]) -> None:
    c["services"]["api"]["restart"] = "always"


def _break_api_without_memory_limit(c: dict[str, Any]) -> None:
    del c["services"]["api"]["mem_limit"]


def _break_api_memory_limit_not_overridable(c: dict[str, Any]) -> None:
    c["services"]["api"]["mem_limit"] = "3g"


def _break_api_without_web_concurrency(c: dict[str, Any]) -> None:
    del c["services"]["api"]["environment"]["WEB_CONCURRENCY"]


def _break_api_passes_workers_flag(c: dict[str, Any]) -> None:
    c["services"]["api"]["command"] = ["uvicorn", "app.main:create_app", "--workers", "4"]


def _drop_queue_everywhere(c: dict[str, Any], queue: str) -> None:
    for name, words in _celery_workers(c).items():
        queues = (_queues_of(words) or set()) - {queue}
        words[words.index("--queues") + 1] = ",".join(sorted(queues))
        c["services"][name]["command"] = words


def _break_drop_io_consumer(c: dict[str, Any]) -> None:
    _drop_queue_everywhere(c, "io")


def _break_drop_scoring_consumer(c: dict[str, Any]) -> None:
    _drop_queue_everywhere(c, "scoring")


def _break_worker_consumes_two_pools(c: dict[str, Any]) -> None:
    name = next(iter(_celery_workers(c)))
    words = _celery_workers(c)[name]
    words[words.index("--queues") + 1] = "compute,scoring"
    c["services"][name]["command"] = words


def _break_frontend_missing(c: dict[str, Any]) -> None:
    del c["services"]["frontend"]


def _break_frontend_other_dockerfile(c: dict[str, Any]) -> None:
    c["services"]["frontend"]["build"]["dockerfile"] = "deploy/Dockerfile"


def _break_frontend_on_every_interface(c: dict[str, Any]) -> None:
    c["services"]["frontend"]["ports"] = ["${GIP_WEB_PORT:-5173}:80"]


@pytest.mark.req("FR-434")
@pytest.mark.req("FR-435")
@pytest.mark.req("FR-415")
@pytest.mark.req("FR-432")
@pytest.mark.req("NFR-489")
@pytest.mark.parametrize(
    ("breaker", "check"),
    [
        (_break_api_imports_worker, api_needs_no_worker),
        (_break_api_migrates_at_start, migrations_are_their_own_step),
        (_break_migrate_not_awaited, migrations_are_their_own_step),
        (_break_no_memory_limit, worker_has_a_memory_backstop),
        (_break_drop_io_consumer, every_routed_queue_is_consumed),
        (_break_drop_scoring_consumer, every_routed_queue_is_consumed),
        (_break_worker_consumes_two_pools, each_worker_consumes_one_pool),
        (_break_api_without_web_concurrency, api_declares_its_worker_count),
        (_break_api_passes_workers_flag, api_declares_its_worker_count),
        (_break_api_without_restart, api_restarts_and_has_a_memory_limit),
        (_break_api_restarts_always, api_restarts_and_has_a_memory_limit),
        (_break_api_without_memory_limit, api_restarts_and_has_a_memory_limit),
        (_break_api_memory_limit_not_overridable, api_restarts_and_has_a_memory_limit),
        (_break_frontend_missing, frontend_is_built_from_its_dockerfile),
        (_break_frontend_other_dockerfile, frontend_is_built_from_its_dockerfile),
        (_break_frontend_on_every_interface, frontend_is_built_from_its_dockerfile),
    ],
)
def test_each_check_goes_red_on_the_break_it_exists_for(breaker: Any, check: Any) -> None:
    broken = copy.deepcopy(_load())
    breaker(broken)
    assert check(broken), f"{check.__name__} stayed green on {breaker.__name__}"


@pytest.mark.req("FR-437")
def test_the_reference_keycloak_is_marked_as_the_deployers_to_operate() -> None:
    """FR-437: documented, in production mode, no default credential, accountability stated."""
    folder = COMPOSE.parent / "keycloak"
    readme = (folder / "README.md").read_text(encoding="utf-8")
    assert "operate it, you" in readme
    assert "accountable" in readme
    reference = yaml.safe_load((folder / "docker-compose.yml").read_text(encoding="utf-8"))
    service = reference["services"]["keycloak"]
    assert service["command"] == ["start"], "the reference runs production mode, not start-dev"
    assert "ports" not in service, "the reference publishes no port; the proxy fronts it"
    for key in ("KC_DB_PASSWORD", "KC_BOOTSTRAP_ADMIN_PASSWORD"):
        assert ":?" in service["environment"][key], f"{key} must be required, not defaulted"


def _ps(*rows: tuple[str, str, str]) -> list[dict[str, str]]:
    """`docker compose ps --format json` rows: (Service, State, Command)."""
    return [{"Service": svc, "State": state, "Command": cmd} for svc, state, cmd in rows]


_BEAT = '"celery -A app.worker.entrypoint beat --schedule /tmp/celerybeat-schedule"'
_WORKER = '"celery -A app.worker.entrypoint worker --queues default"'


@pytest.mark.req("FR-432")
@pytest.mark.req("FR-413")
def test_one_beat_is_exactly_one_running_scheduler_container() -> None:
    ok = _ps(("scheduler", "running", _BEAT), ("worker-default", "running", _WORKER))
    assert one_beat_problems(ok) == []


@pytest.mark.req("FR-432")
@pytest.mark.req("FR-413")
@pytest.mark.parametrize(
    "rows",
    [
        # two scheduler containers
        _ps(("scheduler", "running", _BEAT), ("scheduler", "running", _BEAT)),
        # the service plus a one-off beat container (the old fixture's shape)
        _ps(("scheduler", "running", _BEAT), ("worker-default", "running", _BEAT)),
        # no beat at all
        _ps(("worker-default", "running", _WORKER)),
        # a stopped scheduler is not a running one
        _ps(("scheduler", "exited", _BEAT)),
    ],
)
def test_one_beat_goes_red_on_a_double_or_absent_beat(rows: list[dict[str, str]]) -> None:
    assert one_beat_problems(rows)


@pytest.mark.req("FR-432")
def test_provisioning_refuses_the_shared_postgres_port_and_names_the_projects_own() -> None:
    """The runtime helpers run DDL (migrate, provision-app-role) against a URL they build from the
    project's mapped port. 5432 is the shared stack's published port, so it is refused before any
    DDL; an ephemeral port is the project's own (F2, condition (i))."""
    with pytest.raises(ValueError, match="shared"):
        own_postgres_owner_url(5432)
    assert own_postgres_owner_url(49211).endswith("@127.0.0.1:49211/gipricing")


_NGINX_CONFS = ("lb.conf", "frontend.nginx.conf")
_BODY_SIZE = re.compile(r"^\s*client_max_body_size\s+(\d+)([kKmMgG]?)\s*;", re.MULTILINE)
_UNITS = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}


def _client_max_body_size(text: str) -> int | None:
    found = _BODY_SIZE.search(text)
    return int(found[1]) * _UNITS[found[2].lower()] if found else None


@pytest.mark.req("FR-450")
@pytest.mark.parametrize("conf", _NGINX_CONFS)
def test_the_proxy_does_not_undercut_the_request_body_limit(conf: str) -> None:
    """nginx answers first with an HTML 413 above its own default of 1 MiB (FD-1802)."""
    path = COMPOSE.parent / conf
    limit = Settings(environment=Environment.LOCAL, version="test").max_upload_body_mib * MIB
    size = _client_max_body_size(path.read_text(encoding="utf-8"))
    assert size is not None, f"deploy/{conf} sets no client_max_body_size"
    assert size >= limit + MIB, f"deploy/{conf}: {size} is under the API limit {limit} + 1 MiB"


@pytest.mark.req("FR-450")
@pytest.mark.parametrize("conf", _NGINX_CONFS)
def test_the_proxy_does_not_undercut_the_default_request_body_limit_at_its_maximum(
    conf: str,
) -> None:
    """The default limit's setting is bounded so that no value of it lets nginx answer first."""
    bounds = Settings.model_fields["max_request_body_mib"].metadata
    maximum = next(b.le for b in bounds if isinstance(b, annotated_types.Le))
    size = _client_max_body_size((COMPOSE.parent / conf).read_text(encoding="utf-8"))
    assert size is not None, f"deploy/{conf} sets no client_max_body_size"
    assert size >= maximum * MIB + MIB, f"deploy/{conf}: {size} is under {maximum} MiB + 1 MiB"


def test_the_body_size_check_reads_a_directive_and_not_a_comment() -> None:
    assert _client_max_body_size("client_max_body_size 65m;") == 65 * 1024**2
    assert _client_max_body_size("# client_max_body_size 65m;") is None
    assert _client_max_body_size("server { }") is None


@pytest.mark.req("FR-432")
@pytest.mark.parametrize(
    "conf",
    [
        "server { location / { try_files $uri /index.html; } }",
        "server { location /api/ { proxy_pass http://lb:8000; } }",
    ],
)
def test_the_nginx_check_goes_red_on_a_conf_missing_a_limb(conf: str) -> None:
    assert nginx_conf_problems(conf)
