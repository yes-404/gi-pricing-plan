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

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
TREES = (
    "backend/src",
    "backend/migrations",
    "packages/model-schema/src",
    "packages/pricing-core/src",
    "scripts",
    "examples",
)
#: Files the live scan reads today: 247 over the four first trees. A renamed tree or a wrong
#: root makes `rglob` return nothing, and a scan of nothing would pass for ever.
SCANNED_FLOOR = 100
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


def source_files(root: pathlib.Path) -> list[pathlib.Path]:
    """Every `.py` file under the named trees of `root`; a tree that is not there is an error."""
    files: list[pathlib.Path] = []
    for tree_name in TREES:
        assert (root / tree_name).is_dir(), f"{tree_name} is not a directory under {root}"
        files.extend(sorted((root / tree_name).rglob("*.py")))
    return files


def citing_strings(root: pathlib.Path) -> list[str]:
    """`path:line` of each non-docstring string constant under `root` that cites a section."""
    hits: list[str] = []
    for path in source_files(root):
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
    assert len(source_files(ROOT)) > SCANNED_FLOOR
    assert citing_strings(ROOT) == []


def test_the_scan_sees_a_planted_citation_and_no_docstring_or_comment(
    tmp_path: pathlib.Path,
) -> None:
    """Broken input: a planted string is reported; a docstring and a comment read as clean."""
    for name in TREES:
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / "scripts" / "clean.py").write_text(
        '"""Cites `CLAUDE.md` §7 in a docstring."""\n'
        "# and `CLAUDE.md` §2 in a comment\n"
        "def f() -> str:\n"
        '    """CLAUDE.md §5 here too."""\n'
        '    return "money is integer minor units"\n',
        encoding="utf-8",
    )
    assert citing_strings(tmp_path) == []
    (tmp_path / "scripts" / "bad.py").write_text('MESSAGE = "see CLAUDE.md §7"\n', encoding="utf-8")
    assert citing_strings(tmp_path) == ["scripts/bad.py:1"]


def test_a_missing_tree_is_an_error_not_an_empty_scan(tmp_path: pathlib.Path) -> None:
    """Broken input: a root with no trees would scan nothing and report nothing."""
    with pytest.raises(AssertionError, match="is not a directory"):
        citing_strings(tmp_path)
