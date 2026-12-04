"""`scripts/bench-compiled-for.py`: its calls bind to the real signature, and its alternating
condition (#1947) takes the two refs in turn through the one slot it is given.

The script is not imported by anything else the suite runs, so a signature change in the app
would fail it at runtime unseen. No database or object store is touched here.
"""

from __future__ import annotations

import ast
import importlib.util
import inspect
import pathlib
from typing import Any

import pytest

from app.api.score import _compiled_for

SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "bench-compiled-for.py"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("bench_compiled_for", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_bench_compiled_for_calls_bind_to_the_real_signature() -> None:
    calls = [
        node
        for node in ast.walk(ast.parse(SCRIPT.read_text()))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_compiled_for"
    ]
    assert len(calls) >= 3, "the script's three conditions each call _compiled_for"
    signature = inspect.signature(_compiled_for)
    for call in calls:
        signature.bind(
            *[object() for _ in call.args],
            **{kw.arg: object() for kw in call.keywords if kw.arg},
        )


async def test_the_alternating_condition_takes_the_two_refs_in_turn_through_one_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load()
    seen: list[tuple[int, str]] = []

    async def fake(_db: Any, _blobs: Any, slot: Any, *, ref: str, **_kw: Any) -> None:
        seen.append((id(slot), ref))

    monkeypatch.setattr(module, "_compiled_for", fake)
    slot = object()
    samples = await module._time_alternating(
        None, None, slot, workspace_id=None, refs=("a", "b"), n=5
    )
    assert len(samples) == 5
    assert [ref for _, ref in seen] == ["a", "b", "a", "b", "a"]
    assert {slot_id for slot_id, _ in seen} == {id(slot)}
