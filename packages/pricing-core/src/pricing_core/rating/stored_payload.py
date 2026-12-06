"""The one read of a pinned artifact's stored payload in the compile and load paths (FR-240).

A payload that no longer validates, or is not there, is refused under one owned code,
`STORED_ARTIFACT_PAYLOAD_INVALID`: the message names the artifact whose payload it is and the
fields at fault, and never a stored value (NFR-499). The platform answers it 409 on every route
and, at load, as a load-guard refusal (`03` FR-240, FR-267).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, cast

from pydantic import TypeAdapter, ValidationError

from pricing_core.safe_error import CodedError, safe_error_detail

STORED_PAYLOAD_INVALID = "STORED_ARTIFACT_PAYLOAD_INVALID"

#: The shape of an artifact reference (`type:slug@version`), the widest slug alphabet.
_REFERENCE = re.compile(r"[a-z_]+:[a-z0-9][a-z0-9_-]{1,62}@[1-9][0-9]*")


def artifact_name(artifact: object) -> str:
    """The artifact's name for a refusal: a well-formed reference as it is, anything else (a
    stored dictionary key or a stored node's reference string can be any text) as a fixed
    phrase, so no stored value is printed (NFR-499)."""
    text = str(artifact)
    return text if _REFERENCE.fullmatch(text) else "a stored artifact"


def validated[M](
    model: type[M] | TypeAdapter[M],
    payload: object,
    *,
    artifact: object,
    name: str | None = None,
    as_json: bool = False,
) -> M:
    """`model.model_validate(payload)` (the adapter's `validate_python`; `model_validate_json`
    when `as_json`, for a stored blob), or the owned refusal naming `artifact`. `name` is the
    shape's name for an adapter, whose union has none."""
    try:
        if isinstance(model, TypeAdapter):
            return model.validate_python(payload)
        schema = cast(Any, model)
        if as_json:
            return cast(M, schema.model_validate_json(payload))
        return cast(M, schema.model_validate(payload))
    except ValidationError as exc:
        shape = name or getattr(model, "__name__", "its shape")
        raise CodedError(
            f"{STORED_PAYLOAD_INVALID}: "
            f"the stored payload of {artifact_name(artifact)} does not validate as "
            f"{shape}: {safe_error_detail(exc)} (FR-240)"
        ) from None


def stored_payload(payloads: Mapping[str, Any], ref: object) -> Mapping[str, Any]:
    """`payloads[str(ref)]`, or the owned refusal when a bundle does not carry it as an object."""
    try:
        payload = payloads[str(ref)]
    except KeyError:
        payload = None
    if not isinstance(payload, Mapping):
        raise CodedError(
            f"{STORED_PAYLOAD_INVALID}: "
            f"the stored bundle does not carry the payload of {artifact_name(ref)} "
            "(FR-240)"
        ) from None
    return payload


def stored_field(payload: object, field: str, *, artifact: object) -> Any:
    """`payload[field]`, or the owned refusal when the stored payload of `artifact` is not an
    object or does not carry the field."""
    if not isinstance(payload, Mapping) or field not in payload:
        raise CodedError(
            f"{STORED_PAYLOAD_INVALID}: "
            f"the stored payload of {artifact_name(artifact)} does not carry "
            f"{field!r} (FR-240)"
        ) from None
    return payload[field]


def stored_fit_result(payloads: Mapping[str, Any], ref: object) -> Mapping[str, Any]:
    """The fit result of the pinned model `ref`, or the owned refusal when the stored payload
    does not carry it as an object (a string, a list and a null are refused alike)."""
    fit_result = stored_field(stored_payload(payloads, ref), "fit_result", artifact=ref)
    if not isinstance(fit_result, Mapping):
        raise CodedError(
            f"{STORED_PAYLOAD_INVALID}: "
            f"the stored payload of {artifact_name(ref)} does not carry 'fit_result' "
            "as an object (FR-240)"
        ) from None
    return fit_result
