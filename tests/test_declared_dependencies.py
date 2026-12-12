"""#1791: a package declares every third-party distribution its source imports directly.

An import that works only because another dependency happens to bring the module in breaks the
day that dependency drops it, and no `pyproject.toml` says so. The checker is a function of
source text and the declared dependency list, so the broken-input case runs the same code as the
real tree. Scope is each package's own `src`; its tests use the package's dependencies, and a
script has no package. Out of scope, and not found by this check: an import made through
`importlib` or `__import__`, and a name that only a plugin mechanism loads. An import under
`if TYPE_CHECKING:` is a type-checker import (a stub package, for one) and is not a runtime
dependency. No `@pytest.mark.req` marker: the rule is the repository's own, not a numbered
requirement.
"""

from __future__ import annotations

import ast
import pathlib
import re
import sys
import tomllib

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent

#: `(pyproject, source root)` of every workspace package whose source this checks.
PACKAGES = (
    ("packages/model-schema/pyproject.toml", "packages/model-schema/src"),
    ("packages/pricing-core/pyproject.toml", "packages/pricing-core/src"),
    ("backend/pyproject.toml", "backend/src"),
)

#: Import names that are the workspace's own code, never a declared distribution.
FIRST_PARTY = frozenset({"app", "model_schema", "pricing_core"})

#: Imported by `pricing-core` and `backend` as a hard dependency of `model-schema`, the contract
#: package both of them already depend on, and declared there. Declaring it a second time in each
#: would also satisfy this check; that is a choice for the maintainer (see the pull request).
DECLARED_BY_MODEL_SCHEMA = frozenset({"pydantic"})

#: Distribution names whose import name is not the distribution name with `-` as `_`.
IMPORT_NAMES = {
    "interpret-core": "interpret",
    "prometheus-client": "prometheus_client",
    "pyjwt": "jwt",
    "python-multipart": "multipart",
    "scikit-learn": "sklearn",
    "zen-engine": "zen",
}


def _distribution(requirement: str) -> str:
    return re.split(r"[\s\[<>=!~;(]", requirement.strip(), maxsplit=1)[0].lower().replace("_", "-")


def declared_imports(pyproject_text: str) -> set[str]:
    """The import names the project's `dependencies` make available."""
    requirements = tomllib.loads(pyproject_text)["project"]["dependencies"]
    return {
        IMPORT_NAMES.get(name, name.replace("-", "_"))
        for name in (_distribution(r) for r in requirements)
    }


def _is_type_checking(test: ast.expr) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def imported_modules(source: str) -> set[str]:
    """The top-level module of every absolute runtime import in `source`, at any depth."""
    names: set[str] = set()
    pending: list[ast.AST] = [ast.parse(source)]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.If) and _is_type_checking(node.test):
            pending.extend(node.orelse)
            continue
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
        pending.extend(ast.iter_child_nodes(node))
    return names


def undeclared(pyproject_text: str, sources: dict[str, str]) -> dict[str, list[str]]:
    """`{module: [files]}` for every import that is not stdlib, first-party or declared."""
    allowed = (
        declared_imports(pyproject_text)
        | FIRST_PARTY
        | DECLARED_BY_MODEL_SCHEMA
        | set(sys.stdlib_module_names)
    )
    found: dict[str, list[str]] = {}
    for filename, source in sorted(sources.items()):
        for module in sorted(imported_modules(source) - allowed):
            found.setdefault(module, []).append(filename)
    return found


def test_an_import_that_no_dependency_declares_is_reported() -> None:
    pyproject = '[project]\ndependencies = ["polars>=1.9", "pydantic-core>=2.0"]\n'
    sources = {
        "a.py": "import polars as pl\nfrom pydantic_core import ValidationError\n",
        "b.py": "import os\nfrom model_schema import x\nfrom . import sibling\n",
        "c.py": "def f():\n    import numpy as np\n    return np\n",
        "d.py": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import mypy_boto3_s3\n",
    }
    assert undeclared(pyproject, sources) == {"numpy": ["c.py"]}


def test_a_distribution_whose_import_name_differs_is_matched_through_the_table() -> None:
    pyproject = '[project]\ndependencies = ["scikit-learn>=1.5,<2", "pyjwt[crypto]>=2.9"]\n'
    sources = {"a.py": "import sklearn\nimport jwt\n"}
    assert undeclared(pyproject, sources) == {}


@pytest.mark.parametrize(("pyproject", "src"), PACKAGES)
def test_every_package_declares_what_its_source_imports(pyproject: str, src: str) -> None:
    sources = {
        str(path.relative_to(ROOT)): path.read_text(encoding="utf-8")
        for path in sorted((ROOT / src).rglob("*.py"))
    }
    assert sources, f"no source under {src}"
    found = undeclared((ROOT / pyproject).read_text(encoding="utf-8"), sources)
    assert found == {}, {m: files[:3] for m, files in found.items()}
