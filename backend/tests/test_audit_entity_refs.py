"""An artifact subject's audit `entity_ref` is its `ArtifactRef`, `{type}:{slug}@{version}`.

FR-369.

A census over the source: every `entity_ref=` that names an artifact type (`ARTIFACT_TYPES`) is an
f-string whose literal ends in `@{...}`, that interpolates no identifier (a name ending `_id` or
`.id` is a uuid, which matches the slug grammar and so *parses* as an `ArtifactRef` without being
the subject's own ref), and that carries no fallback such as `slug or '?'`. The subjects that are
not artifacts (`validation_report:`, `profile:`, `backtest:`, ...) keep the scoped form.

`ALLOWED` is empty; an entry is a decision, not a convenience. Stored events keep the refs they
were written with (FR-370): nothing here rewrites a row.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from model_schema.refs import ARTIFACT_TYPES

SRC = pathlib.Path(__file__).resolve().parents[1] / "src"

#: Writers that may keep a form that is not the artifact's own `ArtifactRef`, as "path:line".
#: Empty by decision.
ALLOWED: dict[str, str] = {}


def _literal_type(value: ast.expr) -> str | None:
    """The artifact type an `entity_ref` value starts with, or None for any other subject."""
    if isinstance(value, ast.JoinedStr) and value.values:
        head = value.values[0]
        text = head.value if isinstance(head, ast.Constant) and isinstance(head.value, str) else ""
    elif isinstance(value, ast.Constant) and isinstance(value.value, str):
        text = value.value
    else:
        return None
    prefix, separator, _ = text.partition(":")
    return prefix if separator and prefix in ARTIFACT_TYPES else None


def _is_identifier(node: ast.expr) -> bool:
    """A name or attribute that ends `_id` or `.id`: a uuid, never a slug."""
    for part in ast.walk(node):
        if isinstance(part, ast.Name) and (part.id == "id" or part.id.endswith("_id")):
            return True
        if isinstance(part, ast.Attribute) and (part.attr == "id" or part.attr.endswith("_id")):
            return True
    return False


def _is_text(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _has_fallback(node: ast.expr) -> bool:
    """A fallback to a text constant: `slug or '?'` or `slug if row else '?'`."""
    return any(
        (isinstance(part, ast.BoolOp) and any(_is_text(v) for v in part.values))
        or (isinstance(part, ast.IfExp) and (_is_text(part.body) or _is_text(part.orelse)))
        for part in ast.walk(node)
    )


def writers_not_in_artifact_form(tree: ast.AST) -> list[tuple[int, str]]:
    """`(line, reason)` for each artifact-type `entity_ref=` that is not `{type}:{slug}@{v}`."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.keyword) or node.arg != "entity_ref":
            continue
        value = node.value
        if _literal_type(value) is None:
            continue
        line = value.lineno
        if not isinstance(value, ast.JoinedStr):
            found.append((line, "a literal with no version"))
            continue
        has_version = any(
            isinstance(v, ast.Constant) and isinstance(v.value, str) and "@" in v.value
            for v in value.values
        )
        if not has_version:
            found.append((line, "no `@version`"))
            continue
        for part in value.values:
            if not isinstance(part, ast.FormattedValue):
                continue
            if _is_identifier(part.value):
                found.append((line, "interpolates an identifier, not the slug"))
                break
            if _has_fallback(part.value):
                found.append((line, "has a fallback value"))
                break
    return found


def _census() -> list[str]:
    offenders: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for line, reason in writers_not_in_artifact_form(tree):
            key = f"{path.relative_to(SRC.parent.parent)}:{line}"
            if key not in ALLOWED:
                offenders.append(f"{key} ({reason})")
    return offenders


@pytest.mark.req("FR-369")
def test_every_artifact_entity_ref_in_the_source_is_the_subjects_artifact_ref() -> None:
    offenders = _census()
    assert not offenders, f"{len(offenders)} writer(s) break the form: " + "; ".join(offenders)


@pytest.mark.req("FR-369")
def test_the_allowed_list_is_empty() -> None:
    assert ALLOWED == {}, "an entry is a decision: say who decided it and where"


# --- the census bites: each is run on a planted source --------------------------------------


def _plant(source: str) -> list[tuple[int, str]]:
    return writers_not_in_artifact_form(ast.parse(source))


@pytest.mark.req("FR-369")
@pytest.mark.parametrize(
    ("source", "reason"),
    [
        ('f(entity_ref=f"model:{model_id}@1")', "interpolates an identifier, not the slug"),
        (
            'f(entity_ref=f"dataset_version:{version.id}@{n}")',
            "interpolates an identifier, not the slug",
        ),
        ('f(entity_ref=f"dataset:{slug}")', "no `@version`"),
        ('f(entity_ref=f"dataset_version:{slug or \'?\'}@{n}")', "has a fallback value"),
        (
            'f(entity_ref=f"dataset_version:{d.slug if d else \'?\'}@{n}")',
            "has a fallback value",
        ),
    ],
)
def test_a_planted_writer_is_reported(source: str, reason: str) -> None:
    assert [r for _, r in _plant(source)] == [reason]


@pytest.mark.req("FR-369")
@pytest.mark.parametrize(
    "source",
    [
        'f(entity_ref=f"dataset:{slug}@1")',
        'f(entity_ref=f"dataset_version:{slug}@{version}")',
        'f(entity_ref=f"validation_report:{report.id}")',
        'f(entity_ref=f"blob:gc@1")',
        'f(entity_ref=f"environment:{slug}")',
    ],
)
def test_the_artifact_form_and_the_scoped_subjects_pass(source: str) -> None:
    assert _plant(source) == []
