"""Every column of a Custom Objective's definition is held by its own test (`02` FR-163).

The database function `custom_objectives_definition_immutable()` refuses an update that
changes any column that makes up the definition. A column dropped from the function's list
must make a test fail, so each of the eleven has an update that changes that column alone and
expects the function's own refusal.

The list below is the definition's fields in the shared contract (`CustomObjective`), less the
fields that are lifecycle, derived or request-time; it is **not** read from the function: a list
read from the function would shrink with it, and the tests would pass on exactly the fault they
are for. `test_the_definition_columns_are_the_contract_definition_fields` holds the list against
the contract, and `test_the_function_guards_exactly_the_definition_columns` holds the function
against the list, each naming the column that differs.

The rows are written with SQL, not through the application's writer, as in
`test_custom_objectives_expression.py`: the trigger is the layer under test.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from backend.tests.test_custom_objectives_expression import _insert, _refused
from sqlalchemy import text

from app.db.session import Database
from model_schema import CustomObjective

#: The eleven columns the function guards, each with the row it is changed on and the one
#: assignment that changes it. A `template` row for `template` (an `expression` row names no
#: template); the `kind` and `template` updates also break the arm CHECK, so only the
#: function's own message, asserted below, tells the refusal of the function from the CHECK's.
_TEMPLATE_ROW: dict[str, Any] = {
    "kind": "template",
    "template": "poisson",
    "bound_symbols": None,
    "parameters": None,
    "loss": None,
}
_DEFINITION_UPDATES: dict[str, tuple[dict[str, Any], str]] = {
    "slug": ({}, "slug = slug || '-changed'"),
    "version": ({}, "version = 2"),
    "kind": ({}, "kind = 'template'"),
    "template": (_TEMPLATE_ROW, "template = 'gamma'"),
    "params": ({}, "params = '{\"p\": 1.5}'::jsonb"),
    "applicability": ({}, "applicability = '{}'::jsonb"),
    "hessian_strategy": ({}, "hessian_strategy = 'abs'"),
    "hessian_min": ({}, "hessian_min = 0.5"),
    "bound_symbols": ({}, "bound_symbols = '[\"y\"]'::jsonb"),
    "parameters": ({}, "parameters = '[]'::jsonb"),
    "loss": ({}, "loss = 'y + f'"),
}
_DEFINITION_COLUMNS = tuple(_DEFINITION_UPDATES)

#: The contract's fields that are not definition: the identity, the lifecycle and its
#: evidence, the platform's derived block, the free-text description and the request-time count.
_NOT_DEFINITION = frozenset(
    {
        "id",
        "status",
        "description",
        "certificate_id",
        "approval_request_id",
        "derived",
        "usage_count",
    }
)

_REFUSAL = "a Custom Objective's definition is immutable (02 FR-163): UPDATE rejected"


@pytest.mark.req("FR-163")
def test_the_definition_columns_are_the_contract_definition_fields() -> None:
    """A field added to the contract is either a definition column (and gets its test here)
    or is named in `_NOT_DEFINITION`: a new field cannot pass unlooked at."""
    contract = set(CustomObjective.model_fields) - _NOT_DEFINITION
    assert contract == set(_DEFINITION_COLUMNS), (
        f"in the contract and not listed here: {sorted(contract - set(_DEFINITION_COLUMNS))}; "
        f"listed here and not in the contract: {sorted(set(_DEFINITION_COLUMNS) - contract)}"
    )
    assert len(_DEFINITION_COLUMNS) == 11


@pytest.mark.req("FR-163")
async def test_the_function_guards_exactly_the_definition_columns(database: Database) -> None:
    """The columns the function compares equal the list above, both ways."""
    async with database.unit_of_work() as session:
        source = (
            await session.execute(
                text(
                    "SELECT prosrc FROM pg_proc "
                    "WHERE proname = 'custom_objectives_definition_immutable'"
                )
            )
        ).scalar_one()
    condition = source.split("THEN", 1)[0]
    guarded = set(re.findall(r"NEW\.(\w+) IS DISTINCT FROM OLD\.\1", condition))
    assert guarded == set(_DEFINITION_COLUMNS), (
        f"guarded and not listed: {sorted(guarded - set(_DEFINITION_COLUMNS))}; "
        f"listed and not guarded: {sorted(set(_DEFINITION_COLUMNS) - guarded)}"
    )


@pytest.mark.req("FR-163")
@pytest.mark.parametrize("column", _DEFINITION_COLUMNS)
async def test_changing_one_definition_column_is_refused_by_the_function(
    database: Database, workspace_id: Any, column: str
) -> None:
    row_over, assignment = _DEFINITION_UPDATES[column]
    row_id = await _insert(database, workspace_id, **row_over)
    message = await _refused(
        database, f"UPDATE custom_objectives SET {assignment} WHERE id = :id", id=row_id
    )
    assert _REFUSAL in message
