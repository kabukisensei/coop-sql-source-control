from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

import pytest

from coop_sqlsc.objects import batches

SAMPLE = Path(__file__).parent / "sql" / "sample_db.sql"


@pytest.fixture(autouse=True)
def _isolate_git_discovery(tmp_path_factory, monkeypatch):
    """Keep an enclosing checkout out of Git's search, even when TMPDIR is in a repo.

    Repositories and stray .git folders created under tmp_path remain visible.
    """
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path_factory.getbasetemp().parent))


def run_script(conn, text: str) -> None:
    cur = conn.cursor()
    for batch in batches(text):
        cur.execute(batch)


@pytest.fixture(scope="session")
def server():
    """A live SQL Server: SQLSC_TEST_SERVER=host,port with SQLSC_PASSWORD for `sa`."""
    host = os.environ.get("SQLSC_TEST_SERVER")
    if not host or not os.environ.get("SQLSC_PASSWORD"):
        pytest.skip("set SQLSC_TEST_SERVER and SQLSC_PASSWORD to run integration tests")
    return host


@pytest.fixture
def make_db(server):
    """Creates empty databases for one test and drops them afterwards."""
    import pyodbc

    from coop_sqlsc.connect import pick_driver

    driver = pick_driver(pyodbc.drivers())
    master = pyodbc.connect(
        f"Driver={{{driver}}};Server={server};Database=master;UID=sa;PWD={os.environ['SQLSC_PASSWORD']};"
        "Encrypt=yes;TrustServerCertificate=yes;",
        autocommit=True,
    )
    created: list[str] = []

    def factory(script: str | None = None, *, collation: str | None = None) -> str:
        name = f"sqlsc_test_{uuid.uuid4().hex[:8]}"
        collate = ""
        if collation:
            if not re.fullmatch(r"[A-Za-z0-9_]+", collation):
                raise ValueError(f"invalid collation {collation!r}")
            collate = f" COLLATE {collation}"
        master.cursor().execute(f"CREATE DATABASE [{name}]{collate}")
        created.append(name)
        if script:
            conn = pyodbc.connect(
                f"Driver={{{driver}}};Server={server};Database={name};UID=sa;"
                f"PWD={os.environ['SQLSC_PASSWORD']};Encrypt=yes;TrustServerCertificate=yes;",
                autocommit=True,
            )
            run_script(conn, script)
            conn.close()
        return name

    yield factory
    for name in created:
        master.cursor().execute(f"ALTER DATABASE [{name}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE")
        master.cursor().execute(f"DROP DATABASE [{name}]")
    master.close()


def connect(server: str, database: str):
    import pyodbc

    from coop_sqlsc.connect import pick_driver

    return pyodbc.connect(
        f"Driver={{{pick_driver(pyodbc.drivers())}}};Server={server};Database={database};UID=sa;"
        f"PWD={os.environ['SQLSC_PASSWORD']};Encrypt=yes;TrustServerCertificate=yes;",
        autocommit=True,
    )


@pytest.fixture(autouse=True)
def _default_layout():
    """The active file layout is process-wide (one repo per sqlsc run); a test that read a
    `schema` repo must not leave it for the next."""
    from coop_sqlsc import layout

    yield
    layout.use_layout(layout.TYPE_LAYOUT)


@pytest.fixture(autouse=True)
def _init_folder_of_older_tests(request, monkeypatch):
    """`sqlsc init` names a new repo's scripts folder after its database. The tests written
    before that run `init` with no --folder and then look in `database/`; for them init
    still chooses `database`, exactly as if each had passed `--folder database`, so what
    they check has not moved. A module that tests the naming itself sets
    `INIT_NAMES_THE_FOLDER = True` and gets the real choice (see test_init_folder.py)."""
    if getattr(request.module, "INIT_NAMES_THE_FOLDER", False):
        return
    from coop_sqlsc import config

    monkeypatch.setattr(config, "folder_for_init", lambda *args, **kwargs: config.OLD_FOLDER)
