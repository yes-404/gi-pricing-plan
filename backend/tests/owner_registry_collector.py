"""A pytest plugin, loaded only by `-p`, that writes what a collection found: each item's node id
and the fixtures pytest computed for it (`item.fixturenames`, the transitive closure, autouse
included). `test_conftest_db_login_role.py` runs it in a subprocess, collect-only, to check
`OWNER_FIXTURE_USERS` against the tests that take `owner_database`, with no database.

Not a test module and not a conftest: nothing imports it unless `-p` names it. The output path
is `OWNER_REGISTRY_COLLECT_OUT`; without it the plugin writes nothing.
"""

from __future__ import annotations

import json
import os

import pytest


def pytest_collection_finish(session: pytest.Session) -> None:
    out = os.environ.get("OWNER_REGISTRY_COLLECT_OUT")
    if not out:
        return
    items = [
        {"nodeid": item.nodeid, "fixturenames": sorted(getattr(item, "fixturenames", ()))}
        for item in session.items
    ]
    with open(out, "w", encoding="utf-8") as f:
        json.dump(items, f)
