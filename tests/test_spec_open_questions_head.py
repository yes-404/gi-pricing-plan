"""Each spec's section 10 opens by saying its rows are the live record (#1899).

`docs/open-questions.md` is a frozen record (`scripts/_frozen.py`, ADR-2136), so a spec's
section 10 must not say its rows are mirrored into it: a reader would take the frozen file for
the current status. The check is on the first line under the heading only; older rows keep their
own history. Every spec under `docs/specs/` that has a section 10 is checked. No
`@pytest.mark.req` marker: the rule is the repository's own, not a numbered requirement.
"""

from __future__ import annotations

import pathlib
import re

import pytest

SPEC_DIR = pathlib.Path(__file__).resolve().parent.parent / "docs" / "specs"
HEADING = re.compile(r"^## 10\. Open questions", re.IGNORECASE)
SPECS = sorted(
    p
    for p in SPEC_DIR.glob("*.md")
    if any(HEADING.match(x) for x in p.read_text(encoding="utf-8").splitlines())
)


def head_line(spec_text: str) -> str:
    """The first non-blank line under `## 10. Open questions`, or `""` if there is none."""
    lines = spec_text.splitlines()
    start = next((i for i, line in enumerate(lines) if HEADING.match(line)), None)
    if start is None:
        return ""
    return next((line for line in lines[start + 1 :] if line.strip()), "")


def head_line_problems(spec_text: str) -> list[str]:
    line = head_line(spec_text).lower()
    problems = []
    if "mirrored" in line:
        problems.append("it still says the rows are mirrored")
    if "frozen" not in line:
        problems.append("it does not say the register is frozen")
    elif re.search(r"\bnot\s+frozen\b|\bunfrozen\b", line):
        problems.append("it says the register is not frozen")
    return problems


def test_a_head_line_that_says_mirrored_is_reported() -> None:
    text = "## 10. Open questions\n\nMirrored into [`open-questions.md`](../open-questions.md).\n"
    assert head_line_problems(text) == [
        "it still says the rows are mirrored",
        "it does not say the register is frozen",
    ]


def test_a_lowercase_mirrored_line_is_reported() -> None:
    text = "## 10. Open questions\n\nThe rows are mirrored into the register, which is frozen.\n"
    assert head_line_problems(text) == ["it still says the rows are mirrored"]


def test_a_line_that_says_not_frozen_is_reported() -> None:
    text = "## 10. Open questions\n\nThe register is not frozen.\n"
    assert head_line_problems(text) == ["it says the register is not frozen"]


def test_a_head_line_that_says_frozen_passes() -> None:
    text = "## 10. Open questions\n\nThe register `docs/open-questions.md` is frozen.\n\n| ID |\n"
    assert head_line_problems(text) == []


def test_a_spec_that_is_not_numbered_with_a_leading_zero_is_still_found(
    tmp_path: pathlib.Path,
) -> None:
    (tmp_path / "10-extra.md").write_text(
        "## 10. Open questions\n\nMirrored in x.\n", encoding="utf-8"
    )
    found = [
        p
        for p in tmp_path.glob("*.md")
        if any(HEADING.match(x) for x in p.read_text(encoding="utf-8").splitlines())
    ]
    assert [p.name for p in found] == ["10-extra.md"]
    assert head_line_problems(found[0].read_text(encoding="utf-8"))


def test_every_numbered_spec_is_checked() -> None:
    assert [p.name[:2] for p in SPECS][:8] == ["00", "01", "02", "03", "04", "05", "06", "07"]


@pytest.mark.parametrize("spec", SPECS, ids=lambda p: p.name)
def test_every_spec_section_10_opens_by_saying_the_register_is_frozen(
    spec: pathlib.Path,
) -> None:
    assert head_line_problems(spec.read_text(encoding="utf-8")) == [], head_line(
        spec.read_text(encoding="utf-8")
    )
