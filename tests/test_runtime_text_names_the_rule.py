"""Runtime text names the rule it enforces and never cites a section number of `CLAUDE.md`.

Section numbers of that file move. A string that names one (a validation message a person
reads, a reason a table carries, a line a script prints) goes wrong without any code
changing, and nothing notices. A comment or a docstring may cite a section: a reader of the
source sees it beside the code it explains. This test reads the string constants of the
source trees and of `scripts/`, never a comment, and refuses a constant that names the file
and a section sign within twenty characters of each other.
"""

from __future__ import annotations

import ast
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
TREES = ("backend/src", "packages/model-schema/src", "packages/pricing-core/src", "scripts")
CITATION = re.compile(r"CLAUDE\.md.{0,20}§ ?[0-9]+|§ ?[0-9]+.{0,20}CLAUDE\.md", re.DOTALL)


def _docstring_nodes(tree: ast.AST) -> set[int]:
    """Ids of the string constants that are a module, class or function docstring."""
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                found.add(id(first.value))
    return found


def citing_strings(root: pathlib.Path) -> list[str]:
    """`path:line` of each non-docstring string constant under `root` that cites a section."""
    hits: list[str] = []
    for tree_name in TREES:
        for path in sorted((root / tree_name).rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            docstrings = _docstring_nodes(tree)
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Constant)
                    and isinstance(node.value, str)
                    and id(node) not in docstrings
                    and CITATION.search(node.value)
                ):
                    hits.append(f"{path.relative_to(root)}:{node.lineno}")
    return hits


def test_no_string_constant_cites_a_section_of_the_contributor_file() -> None:
    assert citing_strings(ROOT) == []


def test_the_scan_sees_a_planted_citation_and_no_docstring_or_comment(
    tmp_path: pathlib.Path,
) -> None:
    """Broken input: a planted string is reported; a docstring and a comment read as clean."""
    planted = tmp_path / "scripts"
    planted.mkdir()
    (planted / "clean.py").write_text(
        '"""Cites `CLAUDE.md` §7 in a docstring."""\n'
        "# and `CLAUDE.md` §2 in a comment\n"
        "def f() -> str:\n"
        '    """CLAUDE.md §5 here too."""\n'
        '    return "money is integer minor units"\n',
        encoding="utf-8",
    )
    for name in TREES[:-1]:
        (tmp_path / name).mkdir(parents=True)
    assert citing_strings(tmp_path) == []
    (planted / "bad.py").write_text('MESSAGE = "see CLAUDE.md §7"\n', encoding="utf-8")
    assert citing_strings(tmp_path) == ["scripts/bad.py:1"]
