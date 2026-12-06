"""The one read of a pinned artifact's stored payload in the compile and load paths (FR-240).

A payload that no longer validates, or is not there, is refused under one owned code,
`STORED_ARTIFACT_PAYLOAD_INVALID`: the message names the artifact whose payload it is and the
fields at fault, and never a stored value (NFR-499). The platform answers it 409 on every route
and, at load, as a load-guard refusal (`03` FR-240, FR-267).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ValidationError

from pricing_core.safe_error import CodedError, safe_error_detail

STORED_PAYLOAD_INVALID = "STORED_ARTIFACT_PAYLOAD_INVALID"

def validated[M: BaseModel](model: type[M], payload: object, *, artifact: object) -> M:
    """`model.model_validate(payload)`, or the owned refusal naming `artifact`."""
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        raise CodedError(
            f"{STORED_PAYLOAD_INVALID}: the stored payload of {artifact} does not validate as "
            f"{model.__name__}: {safe_error_detail(exc)} (FR-240)"
        ) from None


def stored_payload(payloads: Mapping[str, Any], ref: object) -> Any:
    """`payloads[str(ref)]`, or the owned refusal when a bundle does not carry it."""
    try:
        return payloads[str(ref)]
    except KeyError:
        raise CodedError(
            f"{STORED_PAYLOAD_INVALID}: the stored bundle does not carry the payload of {ref} "
            "(FR-240)"
        ) from None
