"""ADR-2179: a dislocation recompiles a version that already has a stored Bundle, and the
recompile skips the loss-treatment check, so a stored version that the check would refuse still
runs. A version with no stored Bundle is refused first, never compiled without the check.

No database: `compile_bundle` is replaced by a recorder, and the version is a schema object.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

import app.worker.dislocation_handlers as handlers
from app.errors import PlatformError
from model_schema import BundleMetadata
from model_schema.rating import RatingVersion
from model_schema.refs import ArtifactRef


def _version(*, stored: bool) -> RatingVersion:
    bundle = (
        BundleMetadata(
            content_hash="sha256:" + "a" * 64,
            bytes=1,
            compiled_at=datetime(2026, 11, 22, tzinfo=UTC),
        )
        if stored
        else None
    )
    return RatingVersion.model_validate(
        {
            "id": str(uuid4()), "workspace_id": str(uuid4()), "slug": "probe", "version": 1,
            "status": "approved", "dataset_version_id": str(uuid4()),
            "model_ref": "model:probe-model@1", "created_at": "2026-11-22T12:00:00Z",
            "created_by": str(uuid4()), "updated_at": "2026-11-22T12:00:00Z",
            "algorithm_ref": "rating_algorithm:probe@1",
            "pins": {"rate_tables": [], "models": ["model:probe-model@1"], "reference_tables": [],
                     "custom_objectives": []},
            "model_reference_mode": "exact",
            "bundle": bundle.model_dump(mode="json") if bundle else None,
        }
    )


class _Base:
    async def resolve(self, ref: ArtifactRef) -> Any:  # pragma: no cover - never reached
        raise AssertionError("not resolved")


@pytest.mark.req("FR-240")
async def test_preload_skips_the_loss_treatment_check_for_a_stored_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An analysis site passes both analysis flags, as the census of analysis recompiles holds."""
    seen: list[dict[str, Any]] = []

    async def recorder(version: Any, resolver: Any, **kwargs: Any) -> None:
        seen.append(kwargs)

    monkeypatch.setattr(handlers, "compile_bundle", recorder)
    await handlers.preload(_Base(), [_version(stored=True)])  # type: ignore[arg-type]
    assert seen == [{"check_loss_treatment": False, "check_input_types": False}]


@pytest.mark.req("FR-240")
async def test_preload_refuses_a_version_with_no_stored_bundle_before_compiling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[Any] = []

    async def recorder(version: Any, resolver: Any, **kwargs: Any) -> None:
        calls.append(kwargs)

    monkeypatch.setattr(handlers, "compile_bundle", recorder)
    with pytest.raises(PlatformError) as refused:
        await handlers.preload(_Base(), [_version(stored=False)])  # type: ignore[arg-type]
    assert refused.value.code == "BUNDLE_COMPILE_FAILED"
    assert calls == []


@pytest.mark.req("FR-240")
async def test_the_exact_twin_refuses_a_version_with_no_stored_bundle_before_compiling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    calls: list[Any] = []

    async def recorder(version: Any, resolver: Any, **kwargs: Any) -> None:
        calls.append(kwargs)
        raise PlatformError("BUNDLE_COMPILE_FAILED", "the recompile ran", 500, "no precondition")

    monkeypatch.setattr(handlers, "compile_bundle", recorder)
    monkeypatch.setattr(
        handlers.rating_versions_service, "to_schema", lambda row: _version(stored=False)
    )
    monkeypatch.setattr(handlers, "WorkspaceResolver", lambda *args, **kwargs: _Base())
    with pytest.raises(PlatformError) as refused:
        await handlers._exact_twin(
            None,  # type: ignore[arg-type]
            SimpleNamespace(blob_store=None, database=None),  # type: ignore[arg-type]
            uuid4(),
            SimpleNamespace(slug="probe", version=1),  # type: ignore[arg-type]
        )
    assert refused.value.code == "BUNDLE_COMPILE_FAILED"
    assert refused.value.status_code == 409  # the precondition's, not the recompile's
    assert calls == []
