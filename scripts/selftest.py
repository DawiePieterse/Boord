#!/usr/bin/env python3
"""Self-test for the parts of this app where a wrong answer looks just as
plausible as a right one: the schema migration paths, the pre-migration
rollback copy, the bulk-import guards, and the first-run wizard's view of
how far a farm has got.

Runs against the server's OWN database, read-only: it never writes, so it
is safe to run on the live farm server to confirm an install is sound.
Anything that depends on the farm's specific numbers is asserted as an
invariant rather than a hardcoded figure, so this keeps working as seasons
are added.

This file used to be about three times this length. Most of it tested the
Risk indicator's arithmetic, the Harvest Forecast's projections, the stored
weather history and the Historical Harvest Data report - all of which left
for the Boord Owner app, now its own project outside this repository. Those
tests were deleted rather than moved, and are worth recovering from this
repo's history rather than rewriting.

Plain asserts, no pytest - this project deliberately carries no test
dependency.

Usage:
    backend/.venv/bin/python3 scripts/selftest.py
Exits non-zero if anything fails.
"""
import io
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime

BACKEND_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backend")
sys.path.insert(0, BACKEND_DIR)

from alembic import command  # noqa: E402
from alembic.autogenerate import compare_metadata  # noqa: E402
from alembic.migration import MigrationContext  # noqa: E402
from alembic.script import ScriptDirectory  # noqa: E402
from sqlalchemy import create_engine, inspect  # noqa: E402
from sqlmodel import Session, SQLModel, func, select  # noqa: E402

from fastapi import HTTPException, UploadFile  # noqa: E402

import backup  # noqa: E402
import migrate  # noqa: E402
import version  # noqa: E402
from db import DB_PATH, engine, legacy_schema_catch_up  # noqa: E402
from migrate import (BASELINE_REVISION, _baseline_database, _config,  # noqa: E402
                     current_revision, head_revision, run_migrations)
from models import (Block, HarvestRecord, SetupState,  # noqa: E402
                    Supplier, SystemSetting, Worker)
from routers.master_data import import_blocks  # noqa: E402
from routers.setup import build_setup_state  # noqa: E402

_passed = 0
_failed = []
_skipped = []


class Skip(Exception):
    """Raised by a check that cannot run against this particular database.

    Only for a genuinely absent precondition - a table the server has not
    created yet, say - never for an assertion that is inconvenient. Skips
    are counted and listed separately so they can't be mistaken for passes.
    """


def check(name, fn):
    global _passed
    try:
        fn()
    except Skip as exc:
        _skipped.append((name, str(exc)))
        print(f"  skip  {name}\n          {exc}")
    except Exception as exc:  # noqa: BLE001 - a failing check must not stop the run
        _failed.append((name, exc))
        print(f"  FAIL  {name}\n          {type(exc).__name__}: {exc}")
    else:
        _passed += 1
        print(f"  ok    {name}")


def section(title):
    print(f"\n{title}\n{'-' * len(title)}")


# ---------------------------------------------------------------------------
# Schema migrations
#
# Two kinds of check here. The ones that build a database do it in a
# temporary directory and throw it away - this suite is read-only against
# the server's own database and stays that way. The last two look at the
# live database, and only read.
#
# Worth having because the migration path is the one piece of this app that
# runs against a farm's only copy of its data, at the exact moment a release
# changes what that data looks like, on a machine nobody is watching.
# ---------------------------------------------------------------------------
def _table_shape(path):
    """The structure of every table in a SQLite file.

    Compared as structure rather than as CREATE TABLE text on purpose:
    Alembic emits foreign keys alphabetically and SQLModel.create_all emits
    them in the order the model declares them, so two identical schemas
    have different SQL. Column order is left out for the same reason.
    """
    insp = inspect(create_engine(f"sqlite:///{path}"))
    shape = {}
    for table in sorted(insp.get_table_names()):
        if table == "alembic_version":
            continue
        shape[table] = {
            "columns": {c["name"]: (str(c["type"]), c["nullable"]) for c in insp.get_columns(table)},
            "pk": tuple(sorted(insp.get_pk_constraint(table)["constrained_columns"])),
            "fks": sorted((tuple(f["constrained_columns"]), f["referred_table"],
                           tuple(f["referred_columns"])) for f in insp.get_foreign_keys(table)),
            "unique": sorted((u["name"], tuple(u["column_names"]))
                             for u in insp.get_unique_constraints(table)),
            "indexes": sorted((i["name"], tuple(i["column_names"]), bool(i["unique"]))
                              for i in insp.get_indexes(table)),
        }
    return shape


def _drift(target_engine):
    with target_engine.connect() as conn:
        return compare_metadata(MigrationContext.configure(conn), SQLModel.metadata)


def test_migrations_build_what_the_models_describe():
    """A new install gets its schema from the migrations, not from
    create_all - so the migrations have to produce exactly what create_all
    would have. If they ever stop agreeing, a fresh farm quietly gets a
    different database from an upgraded one, and the difference shows up as
    a "no such column" months later on whichever of the two nobody tested."""
    tmp = tempfile.mkdtemp()
    try:
        by_migration = os.path.join(tmp, "migrated.db")
        by_models = os.path.join(tmp, "created.db")
        run_migrations(create_engine(f"sqlite:///{by_migration}"), snapshot=False)
        SQLModel.metadata.create_all(create_engine(f"sqlite:///{by_models}"))

        migrated, created = _table_shape(by_migration), _table_shape(by_models)
        assert set(migrated) == set(created), (
            f"tables only one way builds: {set(migrated) ^ set(created)}")
        for table in migrated:
            assert migrated[table] == created[table], (
                f"{table} differs\n  migrations: {migrated[table]}\n"
                f"  models:     {created[table]}")
        assert not _drift(create_engine(f"sqlite:///{by_migration}")), (
            "a database built from the migrations does not match models.py - "
            "a migration is missing")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_a_database_from_before_migrations_is_caught_up_and_stamped():
    """The upgrade path every existing farm takes exactly once.

    Built here the way those databases were built - at the BASELINE shape,
    which is what a database that predates Alembic actually has, not
    today's - then damaged the way a farm several releases behind is
    damaged, a table and a column it never received. It has to come out at
    the newest revision, with the post-baseline migrations actually applied
    and its rows untouched. A farm that skipped four releases is the case
    this has to survive, not a farm that updates weekly.
    """
    tmp = tempfile.mkdtemp()
    try:
        path = os.path.join(tmp, "old.db")
        old_engine = create_engine(f"sqlite:///{path}")
        legacy_schema_catch_up(old_engine, _baseline_database())
        # Raw INSERTs, baseline columns only: the catch-up brings the database
        # to the BASELINE shape, which predates block.supplier_id and any
        # other column later migrations add - the ORM models describe today's
        # schema and would name columns this database does not have yet.
        con = sqlite3.connect(path)
        con.execute("INSERT INTO block (id, name, variety, trees, hectares, active) "
                    "VALUES ('15', 'Blok 15', 'Mauritius', 100, 1.5, 1)")
        con.execute("INSERT INTO worker (id, first_name, last_name, name, id_number, "
                    "bank, account, whatsapp_number, photo_filename, active) "
                    "VALUES ('001', 'Thandi', 'N', 'Thandi N', '', '', '', '8001015009087', '', 1)")
        # The office typed IDs into WhatsApp Number; 3f8a2c6d9e15 moves them
        # out and must leave a real cell number where it is.
        con.execute("INSERT INTO worker (id, first_name, last_name, name, id_number, "
                    "bank, account, whatsapp_number, photo_filename, active) "
                    "VALUES ('002', 'Sipho', 'D', 'Sipho D', '', '', '', '082 123 4567', '', 1)")
        con.commit()
        con.close()

        con = sqlite3.connect(path)
        con.execute("DROP TABLE setupstate")
        # supplier is empty here, so dropping a column off it damages the
        # schema without touching the rows the assertions below count. It
        # used to be adminuser.must_change_password, until the release that
        # removed accounts dropped that table out from under this fixture.
        con.execute("ALTER TABLE supplier DROP COLUMN is_own_farm")
        con.commit()
        con.close()

        assert current_revision(old_engine) is None, "a pre-Alembic database claimed a revision"
        run_migrations(old_engine, snapshot=False)

        assert current_revision(old_engine) == head_revision(), (
            "an existing farm database did not end up at the newest revision")
        insp = inspect(old_engine)
        assert insp.has_table("setupstate"), "a table the farm never received was not restored"
        assert "is_own_farm" in {c["name"] for c in insp.get_columns("supplier")}, \
            "a column the farm never received was not restored"
        assert not _drift(old_engine), (
            "an adopted database does not match models.py once it is up to date")
        with Session(old_engine) as s:
            assert s.exec(select(func.count()).select_from(Block)).one() == 1
            assert s.exec(select(func.count()).select_from(Worker)).one() == 2
            thandi, sipho = s.get(Worker, "001"), s.get(Worker, "002")
            assert (thandi.id_number, thandi.whatsapp_number) == ("8001015009087", ""), \
                "an ID number typed into WhatsApp Number was not moved to id_number"
            assert (sipho.id_number, sipho.whatsapp_number) == ("", "082 123 4567"), \
                "a real WhatsApp number was moved to id_number"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_the_catch_up_lands_exactly_on_the_baseline():
    """The catch-up is what a pre-Alembic farm gets instead of the baseline
    migration, and the database is stamped at the baseline immediately
    afterwards - so it has to arrive at the same schema the baseline
    migration would have built. Not a subset, not a superset.

    A superset is the failure that actually happened: while the catch-up
    worked off models.py it built TODAY's schema, and the first migration
    after the baseline then tried to add a column that was already there.
    That kills the update on exactly the farms furthest behind, and it
    could not happen until a migration finally added a column - which is to
    say, it would have been found on a farm rather than here.
    """
    tmp = tempfile.mkdtemp()
    try:
        baseline_path = os.path.join(tmp, "baseline.db")
        command.upgrade(_config(create_engine(f"sqlite:///{baseline_path}")), BASELINE_REVISION)

        caught_up_path = os.path.join(tmp, "caught_up.db")
        legacy_schema_catch_up(create_engine(f"sqlite:///{caught_up_path}"), _baseline_database())

        caught_up, baseline = _table_shape(caught_up_path), _table_shape(baseline_path)
        assert set(caught_up) == set(baseline), (
            f"tables only one of the two builds: {set(caught_up) ^ set(baseline)}")
        for table in baseline:
            assert caught_up[table] == baseline[table], (
                f"{table} differs\n  catch-up: {caught_up[table]}\n"
                f"  baseline: {baseline[table]}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_migrating_an_up_to_date_database_changes_nothing():
    """Startup runs migrations every time. All but the first must be a no-op."""
    tmp = tempfile.mkdtemp()
    try:
        path = os.path.join(tmp, "current.db")
        run_migrations(create_engine(f"sqlite:///{path}"), snapshot=False)
        before = _table_shape(path)
        run_migrations(create_engine(f"sqlite:///{path}"), snapshot=False)
        run_migrations(create_engine(f"sqlite:///{path}"), snapshot=False)
        assert _table_shape(path) == before, "re-running migrations altered the schema"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_baseline_is_still_the_root_revision():
    """BASELINE_REVISION is what pre-Alembic farms get stamped at. Pointed at
    anything other than the root, it would stamp an old farm as though
    migrations it never received had already run - and those migrations
    would then never run, silently."""
    script = ScriptDirectory.from_config(_config(engine))
    baseline = script.get_revision(BASELINE_REVISION)
    assert baseline is not None, f"{BASELINE_REVISION} is not in migrations/versions"
    assert baseline.down_revision is None, (
        f"the baseline {BASELINE_REVISION} is no longer the root revision "
        f"(it now follows {baseline.down_revision})")
    assert len(script.get_heads()) == 1, (
        f"the migration history has branched: {script.get_heads()} - farms would apply "
        f"whichever head Alembic happened to pick")


def test_pre_migration_snapshot_is_a_faithful_full_copy():
    """The copy taken before a migration is a rollback point: everything the
    live database had, at that moment, in one file somebody can put back.
    Rows, not just schema - a migration that goes wrong takes the data with
    it, and this copy is the only thing standing between that and a farm."""
    tmp = tempfile.mkdtemp()
    real_db, real_backups = backup.DB_PATH, backup.BACKUPS_DIR
    try:
        path = os.path.join(tmp, "farm.db")
        backup.DB_PATH = path
        backup.BACKUPS_DIR = os.path.join(tmp, "backups")
        os.makedirs(backup.BACKUPS_DIR)

        temp_engine = create_engine(f"sqlite:///{path}")
        run_migrations(temp_engine, snapshot=False)  # any populated database will do here
        with Session(temp_engine) as s:
            s.add(Block(id="15", name="Blok 15", variety="Mauritius", trees=100, hectares=1.5))
            for crate in range(48):
                s.add(HarvestRecord(uuid=f"selftest-{crate:02d}",
                                     timestamp=datetime(2025, 1, 1 + crate // 24, crate % 24),
                                     block_id="15", weight_kg=18.0, deduction_kg=0.0))
            s.commit()

        copy = backup.snapshot_before_migration("selftest")
        con = sqlite3.connect(copy)
        try:
            assert con.execute("SELECT count(*) FROM harvestrecord").fetchone()[0] == 48, \
                "the pre-migration copy dropped the harvest records"
            assert con.execute("SELECT count(*) FROM block").fetchone()[0] == 1
        finally:
            con.close()

        for i in range(5):
            backup.snapshot_before_migration(f"selftest{i}")
        kept = backup._pre_migration_filenames()
        assert len(kept) == backup.PRE_MIGRATION_KEEP, f"retention kept {len(kept)}: {kept}"
        assert backup._backup_filenames() == [], (
            "the nightly pruner can see the pre-migration copies - it would delete "
            "rollback points to make room for backups")
    finally:
        backup.DB_PATH, backup.BACKUPS_DIR = real_db, real_backups
        shutil.rmtree(tmp, ignore_errors=True)


def test_this_server_is_at_the_newest_revision():
    if not os.path.exists(DB_PATH):
        raise Skip("no database yet - start the server once")
    if not inspect(engine).has_table("alembic_version"):
        raise Skip("this database has not been migrated yet - start the server against "
                    "it once, which stamps it at the baseline, then re-run")
    current, head = current_revision(), head_revision()
    assert current == head, (
        f"this database is at {current} but the code here is at {head} - the server "
        f"has not been restarted since the update, so it is running new code against "
        f"an old schema")


def test_this_server_matches_the_models():
    """Read-only drift check on the live database. The same comparison
    migrate.py prints at startup, asserted here so it cannot scroll past
    unnoticed in a Scheduled Task's console."""
    if not inspect(engine).has_table("alembic_version"):
        raise Skip("this database has not been migrated yet")
    diff = _drift(engine)
    assert not diff, "the live schema does not match models.py: " + "; ".join(
        str(entry) for entry in diff)


# ---------------------------------------------------------------------------
# Master data imports
# ---------------------------------------------------------------------------
def test_replacing_all_blocks_with_an_empty_file_is_refused():
    """"Replace all" reads the uploaded file as the farm's new complete block
    list, so an empty one used to mean "the new list is empty" and retired
    every block the farm had - reporting {"imported": 0, "deactivated": 21},
    which reads as success. The template the wizard hands out is itself a
    headings-only file, so the mistake is one download and one upload away."""
    tmp = tempfile.mkdtemp()
    try:
        path = os.path.join(tmp, "blocks.db")
        temp_engine = create_engine(f"sqlite:///{path}")
        run_migrations(temp_engine, snapshot=False)
        with Session(temp_engine) as s:
            s.add(Block(id="15", name="Blok 15", variety="Mauritius", trees=100, hectares=1.5))
            s.add(Block(id="16", name="Blok 16", variety="Mauritius", trees=80, hectares=1.2))
            s.commit()

        headings_only = UploadFile(filename="blocks.csv",
                                    file=io.BytesIO(b"id,name,variety,trees,hectares,active\n"))
        with Session(temp_engine) as s:
            try:
                import_blocks(file=headings_only, replace=True, session=s, _admin=None)
            except HTTPException as e:
                assert e.status_code == 400, e.status_code
                assert "no data rows" in e.detail
            else:
                raise AssertionError("an empty file was accepted as the farm's new block list")

        with Session(temp_engine) as s:
            active = s.exec(select(func.count()).select_from(Block).where(Block.active == True)).one()  # noqa: E712
        assert active == 2, f"{2 - active} block(s) were retired by a file with nothing in it"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_importing_blocks_without_a_supplier_column_keeps_the_supplier():
    """A file with no supplier_id COLUMN must leave each block's supplier
    alone; only a column that is present and blank clears it.

    import_blocks rebuilds each row with session.merge, so reading an absent
    column as None silently unassigns every block the moment somebody
    re-imports the spreadsheet they exported before the field existed - which
    is every spreadsheet an established pack house already has. Nothing about
    the result looks wrong: the response still says imported, and the blocks
    are all still there.
    """
    tmp = tempfile.mkdtemp()
    try:
        path = os.path.join(tmp, "blocks.db")
        temp_engine = create_engine(f"sqlite:///{path}")
        run_migrations(temp_engine, snapshot=False)
        with Session(temp_engine) as s:
            s.add(Supplier(name="Mkhize Farms"))
            s.commit()
            supplier_id = s.exec(select(Supplier.id)).one()
            s.add(Block(id="15", name="Blok 15", supplier_id=supplier_id))
            s.commit()

        old_format = UploadFile(
            filename="blocks.csv",
            file=io.BytesIO(b"id,name,variety,trees,hectares,active\n15,Blok 15,Mauritius,100,1.5,true\n"))
        with Session(temp_engine) as s:
            import_blocks(file=old_format, replace=False, session=s, _admin=None)
        with Session(temp_engine) as s:
            assert s.get(Block, "15").supplier_id == supplier_id, \
                "a file with no supplier_id column unassigned the block's supplier"

        # ...and a column that IS there, left blank, still clears it.
        with_blank = UploadFile(
            filename="blocks.csv",
            file=io.BytesIO(b"id,name,variety,trees,hectares,supplier_id,active\n15,Blok 15,Mauritius,100,1.5,,true\n"))
        with Session(temp_engine) as s:
            import_blocks(file=with_blank, replace=False, session=s, _admin=None)
        with Session(temp_engine) as s:
            assert s.get(Block, "15").supplier_id is None, \
                "an explicitly blank supplier_id did not clear the block's supplier"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# First-run setup wizard state
#
# The one thing worth asserting against a live database: that this farm is
# NOT offered the wizard. Getting `required` wrong in that direction sits an
# established farm in front of an empty setup form instead of its own
# dashboard, and the check that prevents it deliberately does not trust a
# single flag - so it is worth testing on a real database rather than only
# on a contrived one.
# ---------------------------------------------------------------------------
def _require_setup_table():
    """SetupState is created at server startup (main.on_startup ->
    run_migrations). A database no server has opened since this
    release simply does not have it yet - that is not a failure, and on a
    live farm server, which by definition has started, it never happens."""
    if not inspect(engine).has_table("setupstate"):
        raise Skip("no setupstate table yet - start the server against this "
                    "database once, then re-run")


def test_setup_not_required_on_a_configured_farm():
    _require_setup_table()
    with Session(engine) as s:
        state = build_setup_state(s)
        settings = s.exec(select(SystemSetting)).first()

    if state["started_at"] and not state["completed_at"]:
        # The wizard is open and unfinished - on this farm, right now,
        # somebody is part way through it. Still being offered is correct
        # here, and is the whole reason started_at exists: step 1 writes the
        # farm name, so without it the remaining steps become unreachable on
        # the next page load. Assert that rather than reading a half-done
        # setup as a failure.
        assert state["required"] is True, "an unfinished setup wizard stopped being offered"
        return

    named = bool(settings and (settings.packhouse_name or "").strip())
    picked = state["harvest_records"] > 0
    if not (named or picked or state["completed_at"]):
        return  # a genuinely blank database - the wizard SHOULD be offered
    assert state["required"] is False, (
        f"this farm would be sent through the setup wizard "
        f"(named={named}, crates={state['harvest_records']}, "
        f"started={state['started_at']}, completed={state['completed_at']})")


def test_setup_state_reports_every_step():
    """Every step the wizard knows about has to come back with a verdict -
    a missing key reads as "not done" in the browser and silently reopens
    a step the farm has already finished."""
    _require_setup_table()
    with Session(engine) as s:
        state = build_setup_state(s)
    expected = {"identity", "location", "rate", "thresholds", "blocks",
                "workers", "devices"}
    assert set(state["steps"]) == expected, f"steps drifted: {set(state['steps'])}"
    for key, step in state["steps"].items():
        assert isinstance(step.get("done"), bool), f"{key} has no boolean 'done'"


def test_setup_state_writes_nothing():
    """build_setup_state only reads. It runs on every admin page load, and
    it must not be what creates the SetupState row - the absence of that row
    is exactly how a database that predates the wizard is recognised."""
    _require_setup_table()
    with Session(engine) as s:
        before = s.exec(select(func.count()).select_from(SetupState)).one()
    with Session(engine) as s:
        build_setup_state(s)
    with Session(engine) as s:
        after = s.exec(select(func.count()).select_from(SetupState)).one()
    assert before == after, f"SetupState rows changed: {before} -> {after}"


def test_a_locked_database_refuses_to_migrate():
    """migrate.py, run by hand, must refuse while something else has the
    database open.

    The real defence is stop_server.ps1 checking port 8000 is free, because
    the usual case is a uvicorn process outliving the launcher that started
    it. This is the backstop for what a port check cannot see - a second
    server started by hand - and it matters because the failure it prevents
    is silent: SQLite will let Alembic rewrite tables under a live reader,
    and the pre-migration copy is taken through the backup API, which
    coordinates with a live writer and succeeds. Nothing errors. The farm
    finds out later.
    """
    tmp = tempfile.mkdtemp()
    real_db = migrate.DB_PATH
    holder = None
    try:
        path = os.path.join(tmp, "farm.db")
        temp_engine = create_engine(f"sqlite:///{path}")
        run_migrations(temp_engine, snapshot=False)
        migrate.DB_PATH = path

        # Nothing holding it: the guard must stay out of the way.
        migrate._refuse_if_database_is_in_use()

        holder = sqlite3.connect(path, timeout=1)
        holder.execute("BEGIN EXCLUSIVE")
        try:
            migrate._refuse_if_database_is_in_use()
        except SystemExit as exc:
            assert exc.code == 1, f"refused with exit code {exc.code}, expected 1"
        else:
            raise AssertionError(
                "migrate.py did not refuse to run against a database another "
                "connection had locked")
    finally:
        if holder is not None:
            holder.rollback()
            holder.close()
        migrate.DB_PATH = real_db
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Version
#
# The server had no version at all until recently - the only one anywhere was
# the constant in frontend/shared/api.js, which describes what a browser
# loaded rather than what the server is serving. These checks are about the
# reporting staying true, not about the number itself: a version endpoint
# that quietly reports null is worse than none, because it looks like an
# answer.
# ---------------------------------------------------------------------------

def test_the_version_regex_still_matches_the_constant():
    """backend/version.py reads Boord.VERSION out of api.js with the same
    anchored expression scripts/release.sh greps with. Reformat that line -
    change the indentation, drop the trailing comma - and both stop matching
    at once: the release gate stops checking, and every farm reports a null
    version. Neither failure announces itself."""
    declared = version._declared_version()
    assert declared is not None, (
        f"could not read VERSION out of {version.API_JS} - the line no longer matches "
        f"the expression this and scripts/release.sh both depend on")
    assert declared.strip() == declared and declared, f"VERSION parsed as {declared!r}"


def test_the_declared_version_matches_the_checked_out_tag():
    """On a release checkout, api.js and the tag must agree. release.sh
    refuses to sign a tag where they do not, so a disagreement here means
    somebody moved the checkout by hand."""
    info = version.version_info()
    if info["state"] != "release":
        raise Skip(f"not on a release tag (state: {info['state']}) - nothing to compare")
    assert info["tag"].lstrip("v") == info["frontend_version"], (
        f"tag {info['tag']} but api.js says {info['frontend_version']}")
    assert info["matches"] is True


def test_version_info_survives_without_git():
    """Reported honestly rather than raised. The servers whose version you
    most want to read are the ones where something is already wrong, so this
    endpoint has to answer on a machine with no git, no tags, and a
    repository git refuses to read."""
    real_run, real_static = version._run_git, version._static
    try:
        version._run_git = lambda args: (False, "", "git not found on PATH")
        version._static = None
        info = version.version_info()
    finally:
        version._run_git, version._static = real_run, real_static

    for key in ("version", "tag", "describe", "state", "frontend_version", "matches",
                "git_error", "alembic_head", "alembic_current", "backups", "update"):
        assert key in info, f"{key} missing from version_info() when git is unavailable"
    assert info["state"] in ("reported", "unknown"), info["state"]
    assert info["frontend_version"] is not None, (
        "with no git, api.js is the only source left - it must still be read")


def test_the_reported_alembic_head_is_the_real_head():
    """The heartbeat sends head and current so a farm that never ran its
    migrations is visible from off-site. That only works if head is the
    genuine head rather than a copy that drifted."""
    info = version.version_info()
    assert info["alembic_head"] == head_revision(), (
        f"version_info reports head {info['alembic_head']}, migrate says {head_revision()}")


# ---------------------------------------------------------------------------
# Backups leaving the machine
#
# All in temporary folders, monkey-patching backup.py's module-level paths and
# putting them back in a finally - this suite never writes to the server's own
# data/backups.
#
# The property worth protecting is that the off-site copy can fail in every
# way a removable drive fails, and none of them may cost the farm its local
# backup or its nightly scheduler thread.
# ---------------------------------------------------------------------------

def _offsite_sandbox():
    """(tmp root, restore fn). Patches every path copy_offsite touches."""
    tmp = tempfile.mkdtemp()
    saved = (backup.BACKUPS_DIR, backup.COPY_DEST_FILE, backup.OFFSITE_STATE_PATH)
    backup.BACKUPS_DIR = os.path.join(tmp, "backups")
    backup.COPY_DEST_FILE = os.path.join(tmp, "backup_copy_to.txt")
    backup.OFFSITE_STATE_PATH = os.path.join(backup.BACKUPS_DIR, "last_offsite_copy.json")
    os.makedirs(backup.BACKUPS_DIR)

    def restore():
        backup.BACKUPS_DIR, backup.COPY_DEST_FILE, backup.OFFSITE_STATE_PATH = saved
        shutil.rmtree(tmp, ignore_errors=True)

    return tmp, restore


def _write_dest(path):
    with open(backup.COPY_DEST_FILE, "w", encoding="utf-8") as fh:
        fh.write("# where finished backups are copied\n")
        fh.write(path + "\n")


def _fake_archive(name="backup_20260101_000000.zip"):
    full = os.path.join(backup.BACKUPS_DIR, name)
    with open(full, "wb") as fh:
        fh.write(os.urandom(4096))
    return name, full


def test_no_destination_configured_is_not_a_failure():
    """Most installs will never set this. Not configured has to be silent and
    stateless - not an error, and not a state file that later reads as a
    failed copy."""
    _, restore = _offsite_sandbox()
    try:
        name, _ = _fake_archive()
        result = backup.copy_offsite(name)
        assert result == {"configured": False}, result
        assert not os.path.exists(backup.OFFSITE_STATE_PATH), (
            "an unconfigured install wrote an off-site state file")
        status = backup.offsite_status()
        assert status["configured"] is False and status["last"] is None
    finally:
        restore()


def test_a_missing_destination_never_raises():
    """The USB stick is unplugged. This is the normal case, not the strange
    one, and it must cost nothing: the local backup still happens, the
    scheduler thread survives, and the failure is recorded where somebody can
    see it rather than thrown."""
    tmp, restore = _offsite_sandbox()
    try:
        _write_dest(os.path.join(tmp, "not-plugged-in", "boord"))
        name, _ = _fake_archive()
        result = backup.copy_offsite(name)
        assert result["ok"] is False
        assert result["error"], "a missing destination recorded no reason"
        assert result["consecutive_failures"] == 1

        # And again - the count is what makes "failing every night since
        # April" different from "failed once".
        result = backup.copy_offsite(name)
        assert result["consecutive_failures"] == 2, result

        status = backup.offsite_status()
        assert status["configured"] is True
        assert status["problem"], "offsite_status did not report the missing folder"
    finally:
        restore()


def test_the_offsite_copy_is_byte_identical():
    """A copy that is not byte-for-byte the archive is not a backup. Also
    checks no .part survives: an interrupted copy left under the real name
    would be found by whoever is restoring, at the worst possible moment."""
    tmp, restore = _offsite_sandbox()
    try:
        dest = os.path.join(tmp, "offsite")
        os.makedirs(dest)
        _write_dest(dest)
        name, source = _fake_archive()

        result = backup.copy_offsite(name)
        assert result["ok"] is True, result

        with open(source, "rb") as fh:
            original = fh.read()
        with open(os.path.join(dest, name), "rb") as fh:
            copied = fh.read()
        assert original == copied, "the off-site copy is not byte-identical"
        assert [f for f in os.listdir(dest)] == [name], os.listdir(dest)

        # A destination this code does not own: it may add, never remove.
        theirs = os.path.join(dest, "someone-elses-file.txt")
        with open(theirs, "w", encoding="utf-8") as fh:
            fh.write("not ours")
        backup.copy_offsite(name)
        assert os.path.exists(theirs), "the off-site copy deleted a file it did not put there"
    finally:
        restore()


def test_a_destination_inside_the_repo_is_refused():
    """The two destinations that are certainly wrong, because they are not off
    the machine at all - and would show a green light for a copy that dies
    with the same disk."""
    for path, what in ((backup.BACKUPS_DIR, "the backups folder"),
                        (os.path.join(backup.REPO_ROOT, "data"), "inside the repo"),
                        (backup.REPO_ROOT, "the repo root")):
        assert backup._reject_destination(path), f"{what} was accepted as an off-site destination"

    # And a folder that is genuinely elsewhere is not refused for being one.
    elsewhere = tempfile.mkdtemp()
    try:
        assert backup._reject_destination(elsewhere) is None, (
            f"a folder outside the machine's Boord install was refused: {elsewhere}")
    finally:
        shutil.rmtree(elsewhere, ignore_errors=True)


# ---------------------------------------------------------------------------
# Admin access
#
# Boord has no login. What decides who sees Settings, payments, exports and
# every worker's contact details is the network a request arrives on: only
# Tailscale gets in - not the farm wifi, and as of this release not the
# server's own console either (backend/security.py).
#
# That makes these checks load-bearing in a way the old password never was.
# The Field and Pack House screens are still served to every phone on the farm
# wifi, so a guard silently dropped from one endpoint is not a locked door left
# ajar - it is worker PII on the LAN, with nothing in the UI to show for it.
# The route list below is asserted whole, in both directions, so adding an
# endpoint or dropping a guard fails here rather than passing quietly.
# ---------------------------------------------------------------------------
ADMIN_ONLY_ROUTES = {
    ("DELETE", "/api/blocks/{block_id}"),
    ("DELETE", "/api/devices/{device_id}"),
    ("DELETE", "/api/harvest-records/{record_uuid}"),
    ("DELETE", "/api/reports/market-invoices"),
    ("DELETE", "/api/suppliers/{supplier_id}"),
    ("DELETE", "/api/teams/{team_id}"),
    ("DELETE", "/api/workers/{worker_id}"),
    ("DELETE", "/api/auth/devices/{device_id}"),
    ("GET", "/api/auth/devices"),
    ("POST", "/api/auth/pairings"),
    ("PUT", "/api/auth/pin"),
    ("GET", "/api/backups"),
    ("GET", "/api/backups/offsite"),
    ("GET", "/api/backups/{filename}/download"),
    ("GET", "/api/blocks/export"),
    ("GET", "/api/dashboard/summary"),
    ("GET", "/api/devices"),
    ("GET", "/api/harvest-records/counts"),
    ("GET", "/api/lots/{lot_id}"),
    ("GET", "/api/payments"),
    ("GET", "/api/payments/export"),
    ("GET", "/api/planner/week"),
    ("GET", "/api/planner/preorders"),
    ("GET", "/api/planner/week/{week_start}/export.pdf"),
    ("GET", "/api/planner/week/{week_start}/export.xlsx"),
    ("GET", "/api/reports/block-harvest"),
    ("GET", "/api/reports/daily-harvest"),
    ("GET", "/api/reports/harvest-data"),
    ("GET", "/api/reports/harvesting-list"),
    ("GET", "/api/reports/in-transit-list"),
    ("GET", "/api/reports/juice"),
    ("GET", "/api/reports/delivery-notes"),
    ("GET", "/api/reports/litchi-wages"),
    ("GET", "/api/reports/market-mail"),
    ("GET", "/api/reports/market-notes"),
    ("GET", "/api/reports/market-packs"),
    ("GET", "/api/reports/market-sales"),
    ("GET", "/api/reports/market-summary"),
    ("GET", "/api/reports/pallets-stacked"),
    ("GET", "/api/reports/lot-receiving"),
    ("GET", "/api/reports/picking-notes"),
    ("GET", "/api/reports/received-list"),
    ("GET", "/api/reports/receivers"),
    ("GET", "/api/reports/team-picking-list"),
    ("GET", "/api/reports/transport-summary"),
    ("GET", "/api/reports/worker-harvest"),
    ("GET", "/api/setup/state"),
    ("GET", "/api/suppliers/{supplier_id}/billing"),
    ("GET", "/api/workers/export"),
    ("PATCH", "/api/harvest-records/{record_uuid}"),
    ("PATCH", "/api/lots/{lot_id}"),
    ("POST", "/api/backups"),
    ("POST", "/api/blocks"),
    ("POST", "/api/blocks/import"),
    ("POST", "/api/devices"),
    ("POST", "/api/payments/calculate"),
    ("POST", "/api/rate-settings"),
    ("POST", "/api/reports/market-mail/fetch"),
    ("POST", "/api/setup/complete"),
    ("POST", "/api/setup/start"),
    ("POST", "/api/suppliers"),
    ("POST", "/api/teams"),
    ("POST", "/api/workers"),
    ("POST", "/api/workers/import"),
    ("POST", "/api/workers/{worker_id}/photo"),
    ("PUT", "/api/planner/packs"),
    ("PUT", "/api/planner/preorders/{preorder_id}"),
    ("POST", "/api/planner/preorders"),
    ("DELETE", "/api/planner/preorders/{preorder_id}"),
    ("PUT", "/api/planner/week/{week_start}"),
    ("PUT", "/api/reports/market-notes/{note_uuid}"),
    ("PUT", "/api/reports/market-products"),
    ("PUT", "/api/system-settings"),
}


def _guarded_routes():
    """(method, path) for every route that depends on require_admin_client."""
    import main  # noqa: E402 - imported here so a broken app fails this check
    from security import require_admin_client  # noqa: E402

    found = set()
    for route in main.app.routes:
        dependant = getattr(route, "dependant", None)
        if dependant is None:
            continue
        if any(d.call is require_admin_client for d in dependant.dependencies):
            for method in set(route.methods) - {"HEAD", "OPTIONS"}:
                found.add((method, route.path))
    return found


def _request_from(host, http_host=None):
    """The smallest thing security.py will read from. It only touches
    request.client and the Host headers, so there is no need to stand up a
    server to ask it what it makes of an address."""
    from fastapi import Request  # noqa: E402

    headers = []
    if http_host is not None:
        headers.append((b"host", http_host.encode()))
    scope = {"type": "http", "method": "GET", "path": "/", "headers": headers}
    if host is not None:
        scope["client"] = (host, 54321)
    return Request(scope)


def _without_dev_loopback():
    """security.py reads DEV_LOOPBACK_ENV at call time, and run_preview.py sets
    it - so a developer running this suite after the preview server, in the same
    shell, would otherwise have every loopback assertion below silently invert."""
    import os  # noqa: E402
    from security import DEV_LOOPBACK_ENV  # noqa: E402

    return _EnvUnset(os, DEV_LOOPBACK_ENV)


class _EnvUnset:
    def __init__(self, os_module, name):
        self.os, self.name = os_module, name

    def __enter__(self):
        self.old = self.os.environ.pop(self.name, None)

    def __exit__(self, *exc):
        if self.old is not None:
            self.os.environ[self.name] = self.old


def test_every_admin_only_endpoint_is_still_guarded():
    missing = ADMIN_ONLY_ROUTES - _guarded_routes()
    assert not missing, (
        "these endpoints no longer require the admin network - anything on the "
        f"farm wifi can call them: {sorted(missing)}")


def test_nothing_new_slipped_behind_the_admin_guard():
    """The other direction, and not pedantry: the Field and Pack House screens
    call this same API from tablets that are NOT on the admin network, so an
    endpoint that quietly grows the guard breaks in the orchard rather than
    anywhere a developer is looking."""
    extra = _guarded_routes() - ADMIN_ONLY_ROUTES
    assert not extra, (
        "these endpoints became admin-only without this list being updated - "
        f"check that no Field or Pack House screen calls them: {sorted(extra)}")


def test_the_farm_wifi_cannot_reach_the_admin_app():
    from security import is_admin_client  # noqa: E402

    with _without_dev_loopback():
        for host in ("192.168.68.114", "192.168.68.1", "10.0.0.5", "172.16.4.9",
                     "41.13.7.22", "2c0f:f8f0::1"):
            assert not is_admin_client(_request_from(host)), \
                f"{host} was treated as the admin, and that is the farm wifi"


def test_a_forged_host_header_is_not_enough():
    """The .ts.net check is only ever a second signal on top of a loopback
    peer. A Host header costs nothing to fake, so on its own it must buy
    nothing - otherwise one curl from a picker's phone reads the payroll."""
    from security import is_admin_client  # noqa: E402

    with _without_dev_loopback():
        forged = _request_from("192.168.68.50",
                               http_host="bekfontein-server.taile32cb0.ts.net")
        assert not is_admin_client(forged), \
            "a Host header alone let the farm wifi into the Admin app"


def test_the_tailnet_can_reach_it():
    """Signal 1: uvicorn rewrote request.client from X-Forwarded-For, which it
    trusts only from loopback, so this is `tailscale serve` or a direct hit on
    the tailnet IP."""
    from security import is_admin_client  # noqa: E402

    with _without_dev_loopback():
        for host in ("100.64.0.1", "100.101.102.103", "fd7a:115c:a1e0::1234"):
            assert is_admin_client(_request_from(host)), \
                f"{host} was locked out of the Admin app"


def test_loopback_alone_is_not_the_admin_any_more():
    """The server's own console is refused like anywhere else. A loopback
    exemption is one that anybody with a remote desktop session to that laptop
    inherits, and AnyDesk is how this server is normally reached."""
    from security import is_admin_client  # noqa: E402

    with _without_dev_loopback():
        for host in ("127.0.0.1", "::1"):
            for http_host in (None, "localhost:8000", "127.0.0.1:8000"):
                assert not is_admin_client(_request_from(host, http_host)), \
                    f"the console got in as {host} with Host {http_host!r}"


def test_loopback_carrying_a_tailnet_host_still_gets_in():
    """Signal 2, and the reason this release cannot lock the farm out: if
    Tailscale ever stops sending X-Forwarded-For, its traffic arrives as plain
    loopback and signal 1 stops matching. The Host it asks for is what still
    tells it apart from somebody sitting at the console."""
    from security import is_admin_client  # noqa: E402

    with _without_dev_loopback():
        for http_host in ("bekfontein-server.taile32cb0.ts.net",
                          "bekfontein-server.taile32cb0.ts.net:443"):
            assert is_admin_client(_request_from("127.0.0.1", http_host)), \
                f"tailscale serve would have been refused with Host {http_host!r}"


def test_the_dev_escape_hatch_is_opt_in_and_off_by_default():
    """run_preview.py sets this so a developer's Mac, which has no Tailscale in
    front of it, can still open Admin. start_server.bat never does. If it ever
    started defaulting to on, the farm's console would silently be let back
    in."""
    import os  # noqa: E402
    from security import DEV_LOOPBACK_ENV, is_admin_client  # noqa: E402

    with _without_dev_loopback():
        assert not is_admin_client(_request_from("127.0.0.1", "localhost:8000"))
        os.environ[DEV_LOOPBACK_ENV] = "1"
        try:
            assert is_admin_client(_request_from("127.0.0.1", "localhost:8000")), \
                "run_preview.py could not open Admin - local development is broken"
        finally:
            os.environ.pop(DEV_LOOPBACK_ENV, None)


def test_a_request_with_no_peer_is_not_the_admin():
    """ASGI transports may omit the client entirely. Reading that as trusted
    would open the Admin app to everyone the moment anything at all sat in
    front of uvicorn."""
    from security import is_admin_client  # noqa: E402

    with _without_dev_loopback():
        assert not is_admin_client(_request_from(None))
        assert not is_admin_client(_request_from("not-an-ip-address"))


def _dashboard_only_file(text):
    """Point security.py at a throwaway dashboard_only.txt for one check."""
    import tempfile  # noqa: E402
    import security  # noqa: E402

    class _Swap:
        def __enter__(self):
            self.old = security.DASHBOARD_ONLY_FILE
            f = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False)
            f.write(text)
            f.close()
            security.DASHBOARD_ONLY_FILE = f.name

        def __exit__(self, *exc):
            os.unlink(security.DASHBOARD_ONLY_FILE)
            security.DASHBOARD_ONLY_FILE = self.old

    return _Swap()


def _admin_call(host, method, path):
    """None when require_admin_client lets the call through, else the status."""
    from fastapi import HTTPException, Request  # noqa: E402
    from security import require_admin_client  # noqa: E402

    scope = {"type": "http", "method": method, "path": path, "headers": [],
             "client": (host, 54321)}
    try:
        require_admin_client(Request(scope))
    except HTTPException as e:
        return e.status_code
    return None


MANAGER, OFFICE = "100.101.102.103", "100.64.0.1"
MANAGER_FILE = f"# the farm manager's phone\n{MANAGER}  # iPhone\nnot-an-ip\n\n"


def test_a_dashboard_only_device_gets_the_dashboard_and_nothing_else():
    """The whole guarded route list, both ways: what the Dashboard tab needs
    answers, and every other admin-only endpoint - payments, exports, Settings,
    every write - is refused. Asserted against ADMIN_ONLY_ROUTES so a new
    admin endpoint is closed to the manager unless somebody opens it."""
    from security import is_admin_client, is_tailnet_client  # noqa: E402

    needed = {("GET", "/api/setup/state"), ("GET", "/api/dashboard/summary")}
    with _without_dev_loopback(), _dashboard_only_file(MANAGER_FILE):
        manager = _request_from(MANAGER)
        assert is_tailnet_client(manager), "the manager could not load the Admin page"
        assert not is_admin_client(manager), \
            "the manager got the admin's worker list, contact details included"
        for method, path in sorted(needed):
            assert _admin_call(MANAGER, method, path) is None, \
                f"the Dashboard tab needs {method} {path} and it was refused"
        for method, path in sorted(ADMIN_ONLY_ROUTES):
            if method != "GET":
                assert _admin_call(MANAGER, method, path) == 403, \
                    f"a dashboard-only device was allowed to {method} {path}"
        for path in ("/api/payments", "/api/workers/export", "/api/backups",
                     "/api/reports/litchi-wages", "/api/devices"):
            assert _admin_call(MANAGER, "GET", path) == 403, \
                f"a dashboard-only device read {path}"


def test_the_dashboard_only_list_restricts_nobody_else():
    """It lists the restricted devices, so everything not on it - the office,
    and every device when the file is missing - is still the full admin."""
    from security import is_admin_client  # noqa: E402

    with _without_dev_loopback():
        with _dashboard_only_file(MANAGER_FILE):
            assert is_admin_client(_request_from(OFFICE))
            assert _admin_call(OFFICE, "PUT", "/api/system-settings") is None
            # Being on the list is not a way in from the farm wifi.
            assert _admin_call("192.168.68.50", "GET", "/api/dashboard/summary") == 403
        assert is_admin_client(_request_from(MANAGER)), \
            "with no dashboard_only.txt the manager's address should be an ordinary admin"


# ---------------------------------------------------------------------------
# Frontend app shell
#
# Each screen's service worker caches its shell - HTML, JS, CSS - and as of
# v3.4 refreshes the whole set together or not at all. Writing each file back
# on its own could leave a device holding one release's index.html beside
# another's app.js, and the failure that produces is not a degraded screen but
# a blank one: the older JavaScript reaches for an element the newer HTML does
# not have and throws before anything renders. That happened on a farm server
# on 2026-09-04 and read, from the outside, as the server being down.
#
# Refreshing atomically buys that safety at the cost of a new failure mode,
# which is what the first check below exists for: if any single SHELL entry
# cannot be fetched, refreshShell() commits nothing, and the screen is pinned
# to its installed shell forever. One typo'd path would freeze updates for
# every device, silently.
# ---------------------------------------------------------------------------
SERVICE_WORKERS = ("frontend/admin/service-worker.js",
                   "frontend/field/service-worker.js",
                   "frontend/packhouse/service-worker.js",
                   "frontend/service-worker.js")

SCREEN_ENTRY_POINTS = ("frontend/admin/app.js",
                       "frontend/field/app.js",
                       "frontend/packhouse/receiving.js")


# ---------------------------------------------------------------------------
# Deleted crates
#
# A crate deleted by the admin, or undone in the field, is a wage that must
# stay gone - and the field device is built to resend whatever it thinks never
# landed. Runs in a throwaway database, like the migration checks.
# ---------------------------------------------------------------------------
def test_a_deleted_crate_stays_deleted():
    from datetime import timezone  # noqa: E402
    from models import DeletedHarvestRecord, Lot, ReceivingRecord  # noqa: E402
    from routers.harvest_records import (HarvestRecordEdit, delete_harvest_record,  # noqa: E402
                                         edit_harvest_record)
    from routers.lots import LotIn, upsert_lot  # noqa: E402
    from routers.sync import FieldUndoBatch, HarvestSyncBatch, sync_harvest, undo_harvest  # noqa: E402

    tmp = tempfile.mkdtemp()
    try:
        eng = create_engine(f"sqlite:///{os.path.join(tmp, 't.db')}")
        run_migrations(eng, snapshot=False)
        now = datetime.now(timezone.utc)

        def crate(uuid, slip="S1"):
            return {"uuid": uuid, "timestamp": now, "worker_id": "001", "block_id": "1",
                    "weight_kg": 20.0, "device_id": "dev1", "slip_number": slip}

        def sync(*uuids, slip="S1"):
            sync_harvest(HarvestSyncBatch(records=[crate(u, slip) for u in uuids]), s)

        def lot(slip):
            return s.exec(select(Lot).where(Lot.slip_number == slip)).first()

        def dispatch():
            return upsert_lot(LotIn(slip_number="S1", timestamp=now, device_id="dev1",
                                    total_crates=2, total_kg=40, status="in_transit"), s)

        with Session(eng) as s:
            s.add_all([Worker(id="001"), Block(id="1"), Block(id="2"), Block(id="3", active=False)])
            s.commit()
            sync("a", "b", "c")

            # Field undo while picking - including a crate the undo beat to the server.
            assert undo_harvest(FieldUndoBatch(device_id="dev1", uuids=["c", "x"]), s) == {"refused": []}
            sync("c", "x")
            assert s.get(HarvestRecord, "c") is None and s.get(HarvestRecord, "x") is None, (
                "a replayed sync brought an undone crate back")
            assert s.get(DeletedHarvestRecord, "x"), "an undo that beat its crate left no tombstone"
            assert undo_harvest(FieldUndoBatch(device_id="dev2", uuids=["b"]), s)["refused"] == ["b"], (
                "a device undid another device's crate")

            dispatch()
            assert undo_harvest(FieldUndoBatch(device_id="dev1", uuids=["b"]), s)["refused"] == ["b"], (
                "the field undid a crate already on a truck")

            # Admin: block edit is validated and survives a replay.
            edit_harvest_record("a", HarvestRecordEdit(block_id="2"), s)
            try:
                edit_harvest_record("a", HarvestRecordEdit(block_id="3"), s)
                raise AssertionError("a crate was moved onto an inactive block")
            except HTTPException as exc:
                assert exc.status_code == 400
            sync("a")
            assert s.get(HarvestRecord, "a").block_id == "2", "a replay undid the admin's block edit"

            # Admin delete re-derives the lot, and neither a replay nor a stale
            # dispatch retry puts the crate or its kg back.
            assert delete_harvest_record("b", s)["lot"]["total_crates"] == 1
            sync("b")
            assert s.get(HarvestRecord, "b") is None, "a replayed sync brought a deleted crate back"
            assert dispatch().total_crates == 1, "a stale dispatch restored a deleted crate's totals"

            # The admin deleting a slip's last crate deletes the slip, and a
            # stale dispatch retry can't bring it back.
            s.add(ReceivingRecord(lot_id=lot("S1").id, timestamp=now))
            s.commit()
            assert delete_harvest_record("a", s)["lot"].get("deleted"), "emptied slip not reported deleted"
            assert lot("S1") is None, "a slip with no crates left was not deleted"
            assert not s.exec(select(ReceivingRecord)).all(), "the deleted slip's receiving row was left behind"
            dispatch()
            assert lot("S1") is None, "a stale dispatch re-created a deleted slip"

            # A field undo emptying the slip still being picked removes its
            # placeholder - and picking on into the same slip brings it back.
            sync("d", slip="S2")
            undo_harvest(FieldUndoBatch(device_id="dev1", uuids=["d"]), s)
            assert lot("S2") is None, "undoing the only crate left an empty placeholder slip"
            sync("e", slip="S2")
            assert lot("S2") is not None, "a crate on an undone-to-empty slip found no slip"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_the_empty_slip_cleanup_only_takes_emptied_slips():
    """Migration 9d4f1a6b2e70 deletes slips v3.13 left at 0 crates. It must
    take only slips that lost every crate to a delete - never a lot logged by
    hand at receiving, which never had crates in the first place."""
    tmp = tempfile.mkdtemp()
    try:
        eng = create_engine(f"sqlite:///{os.path.join(tmp, 't.db')}")
        cfg = _config(eng)
        command.upgrade(cfg, "5b2e9d71c3a4")
        with eng.begin() as conn:
            for lot_id, slip in ((1, "emptied"), (2, "manual"), (3, "partly")):
                conn.exec_driver_sql(
                    "INSERT INTO lot (id, slip_number, timestamp, driver, total_crates, total_kg, status,"
                    " notes, weather_condition) VALUES (?, ?, '2026-10-07', '', 0, 0, 'received', '', '')",
                    (lot_id, slip))
            conn.exec_driver_sql(
                "INSERT INTO receivingrecord (lot_id, timestamp, expected_crates, actual_crates, discrepancy,"
                " condition, waste_kg, notes, received_by) VALUES (1, '2026-10-07', 0, 0, 0, '', 0, '', ''),"
                " (2, '2026-10-07', 0, 5, 0, '', 0, '', '')")
            conn.exec_driver_sql(
                "INSERT INTO harvestrecord (uuid, timestamp, weight_kg, deduction_kg, lot_id, notes,"
                " weather_condition) VALUES ('kept', '2026-10-07', 20, 0, 3, '', '')")
            conn.exec_driver_sql(
                "INSERT INTO deletedharvestrecord (uuid, lot_id, deleted_at, deleted_by) VALUES"
                " ('gone1', 1, '2026-10-07', 'admin'), ('gone3', 3, '2026-10-07', 'admin')")
        command.upgrade(cfg, "head")
        with eng.connect() as conn:
            slips = {r[0] for r in conn.exec_driver_sql("SELECT slip_number FROM lot")}
            assert slips == {"manual", "partly"}, f"wrong slips survived the cleanup: {slips}"
            assert [r[0] for r in conn.exec_driver_sql("SELECT lot_id FROM receivingrecord")] == [2]
            tombs = dict(conn.exec_driver_sql("SELECT uuid, slip_number FROM deletedharvestrecord").all())
            assert tombs == {"gone1": "emptied", "gone3": "partly"}, f"tombstones lost their slip: {tombs}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_a_slip_sends_fewer_crates_than_were_picked_and_shows_its_blocks():
    from datetime import timezone  # noqa: E402
    from fastapi import HTTPException  # noqa: E402
    from routers.lots import LotIn, list_in_transit, upsert_lot  # noqa: E402
    from routers.sync import HarvestSyncBatch, sync_harvest  # noqa: E402

    tmp = tempfile.mkdtemp()
    try:
        eng = create_engine(f"sqlite:///{os.path.join(tmp, 't.db')}")
        run_migrations(eng, snapshot=False)
        now = datetime.now(timezone.utc)
        with Session(eng) as s:
            s.add_all([Worker(id="001"), Block(id="15"), Block(id="8a")])
            s.commit()
            sync_harvest(HarvestSyncBatch(records=[
                {"uuid": f"c{i}", "timestamp": now, "worker_id": "001", "block_id": b,
                 "weight_kg": 10.0, "device_id": "dev1", "slip_number": "S1"}
                for i, b in enumerate(("15", "15", "8a", "8a"))]), s)

            def send(n):
                return upsert_lot(LotIn(slip_number="S1", timestamp=now, device_id="dev1", total_crates=4,
                                        total_kg=40, transport_crates=n, status="in_transit"), s)

            for bad in (0, 5):
                try:
                    send(bad)
                    raise AssertionError(f"transport_crates={bad} was accepted")
                except HTTPException as e:
                    assert e.status_code == 400
            send(2)
            row = list_in_transit(session=s)[0]
            assert (row["total_crates"], row["transport_crates"]) == (4, 2), "picking count was overwritten"
            assert row["blocks"] == ["15", "8a"], f"slip lost its blocks: {row['blocks']}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Receiving and wages
#
# The two places a retry or a re-run is routine and used to change the
# answer: the gate confirming a receipt again after the Wi-Fi ate the first
# reply, and the office re-running Calculate Wages after correcting a crate.
# Throwaway databases, like the checks above.
# ---------------------------------------------------------------------------
def _farm(tmp):
    """A migrated throwaway database with one worker, one block and the
    pack house's own supplier. Returns (engine, own supplier id)."""
    eng = create_engine(f"sqlite:///{os.path.join(tmp, 't.db')}")
    run_migrations(eng, snapshot=False)
    with Session(eng) as s:
        own = Supplier(name="Own fruit", is_own_farm=True)
        s.add_all([Worker(id="001"), Block(id="1"), own])
        s.commit()
        s.refresh(own)
        return eng, own.id


def test_a_replayed_dispatch_cannot_undo_receiving():
    from datetime import timedelta, timezone  # noqa: E402
    from models import Lot, LotStatus, ReceivingRecord  # noqa: E402
    from routers.lots import ExternalLotIn, LotIn, create_external_lot, upsert_lot  # noqa: E402
    from routers.receiving import ReceivingRecordIn, confirm_receipt  # noqa: E402
    from routers.sync import HarvestSyncBatch, sync_harvest  # noqa: E402

    tmp = tempfile.mkdtemp()
    try:
        eng, own_id = _farm(tmp)
        now = datetime.now(timezone.utc)
        with Session(eng) as s:
            sync_harvest(HarvestSyncBatch(records=[
                {"uuid": f"c{i}", "timestamp": now, "worker_id": "001", "block_id": "1",
                 "weight_kg": 20.0, "device_id": "dev1", "slip_number": "S1"} for i in (1, 2)]), s)

            def dispatch():
                return upsert_lot(LotIn(slip_number="S1", timestamp=now, device_id="dev1", total_crates=2,
                                        total_kg=40, status="in_transit"), s)

            lot = dispatch()
            assert lot.status == LotStatus.in_transit

            # The gate confirms, the reply is lost, the clerk confirms again
            # with different numbers: the first receipt is the one that stands.
            first = confirm_receipt(ReceivingRecordIn(lot_id=lot.id, timestamp=now, expected_crates=2,
                                                      actual_crates=2, received_by="Sipho"), s)
            again = confirm_receipt(ReceivingRecordIn(lot_id=lot.id, timestamp=now + timedelta(minutes=5),
                                                      expected_crates=2, actual_crates=1, received_by="Sipho"), s)
            assert (again.id, again.actual_crates) == (first.id, 2), "a second confirmation was recorded"
            assert len(s.exec(select(ReceivingRecord)).all()) == 1, "a lot was received twice"
            received_at = s.get(Lot, lot.id).received_at
            assert received_at is not None

            # The tablet replays its queued dispatch after the truck was
            # checked in. Answered, but the lot stays received.
            replayed = dispatch()
            assert replayed.status == LotStatus.received, "a replayed dispatch put a received lot back in transit"
            assert s.get(Lot, lot.id).received_at == received_at, "a replayed dispatch moved received_at"

            # An external delivery needs real numbers, not a minus sign.
            for bad in ({"total_crates": 0, "total_kg": 10.0}, {"total_crates": 5, "total_kg": -1.0}):
                try:
                    create_external_lot(ExternalLotIn(supplier_id=own_id, **bad), s)
                    raise AssertionError(f"an external delivery of {bad} was accepted")
                except HTTPException as e:
                    assert e.status_code == 400
            assert create_external_lot(ExternalLotIn(supplier_id=own_id, total_crates=5, total_kg=100.0), s).id
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_a_received_slip_is_corrected_whole_and_a_replay_keeps_it():
    """The office corrects a received slip from one paper note - its block
    (every crate's), driver, times, the gate's numbers - and a tablet's
    replayed dispatch afterwards can no longer put the old values back."""
    from datetime import timedelta, timezone  # noqa: E402
    from models import Lot, LotStatus, ReceivingRecord  # noqa: E402
    from routers.lots import (ExternalLotIn, LotEdit, LotIn, create_external_lot,  # noqa: E402
                              edit_lot, get_lot, list_received, upsert_lot)
    from routers.receiving import ReceivingRecordIn, confirm_receipt  # noqa: E402
    from routers.sync import HarvestSyncBatch, sync_harvest  # noqa: E402

    tmp = tempfile.mkdtemp()
    try:
        eng, own_id = _farm(tmp)
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with Session(eng) as s:
            other = Supplier(name="Neighbour")
            s.add_all([Block(id="8a"), Block(id="9", active=False), other])
            s.commit()
            s.refresh(other)

            def crate(i):
                return {"uuid": f"c{i}", "timestamp": now, "worker_id": "001", "block_id": "1",
                        "weight_kg": 20.0, "device_id": "dev1", "slip_number": "S1"}

            def dispatch():
                return upsert_lot(LotIn(slip_number="S1", timestamp=now, device_id="dev1", driver="Piet",
                                        total_crates=2, total_kg=40, status="in_transit"), s)

            def refused(body, lot_id, why):
                try:
                    edit_lot(lot_id, body, s)
                    raise AssertionError(why)
                except HTTPException as e:
                    assert e.status_code == 400, why

            sync_harvest(HarvestSyncBatch(records=[crate(1), crate(2)]), s)
            lot = dispatch()
            # Not received yet: the field still owns it.
            refused(LotEdit(driver="Koos"), lot.id, "a slip in transit was corrected by the office")

            confirm_receipt(ReceivingRecordIn(lot_id=lot.id, timestamp=now, expected_crates=2,
                                              actual_crates=2, received_by="Sipho"), s)

            # Validation: unknown or retired block, unknown supplier, totals on
            # a slip that adds its crates up, a blank name at the gate.
            refused(LotEdit(block_id="99"), lot.id, "an unknown block was accepted")
            refused(LotEdit(block_id="9"), lot.id, "a slip was moved onto an inactive block")
            refused(LotEdit(supplier_id=999), lot.id, "an unknown supplier was accepted")
            refused(LotEdit(total_crates=5), lot.id, "typed totals were accepted on a slip with crates")
            refused(LotEdit(received_by="  "), lot.id, "the receiver's name was blanked")
            refused(LotEdit(transport_crates=3), lot.id, "more crates sent than picked")

            later = now + timedelta(hours=2)
            result = edit_lot(lot.id, LotEdit(
                block_id="8a", driver="Koos", supplier_id=other.id, timestamp=now - timedelta(hours=1),
                received_at=later, transport_crates=1, notes="written up wrong",
                expected_crates=2, actual_crates=1, condition="Wet", waste_kg=3.25,
                received_by="Elsa", receiving_notes="one crate short"), s)
            assert result["blocks"] == ["8a"], f"the slip's crates were not moved: {result['blocks']}"
            assert all(c.block_id == "8a" and c.edited_at for c in result["crates"]), (
                "a moved crate was left unstamped - a replay would move it back")
            saved = s.get(Lot, lot.id)
            assert (saved.driver, saved.supplier_id, saved.transport_crates, saved.notes) == (
                "Koos", other.id, 1, "written up wrong")
            assert saved.received_at == later.replace(tzinfo=None), "received_at was not moved"
            assert saved.timestamp == (now - timedelta(hours=1)).replace(tzinfo=None)
            assert saved.edited_at is not None and saved.edited_by == "admin"
            receipt = result["receiving"]
            assert (receipt.actual_crates, receipt.discrepancy, receipt.condition, receipt.waste_kg,
                    receipt.received_by, receipt.notes) == (1, -1, "Wet", 3.2, "Elsa", "one crate short")
            assert receipt.timestamp == saved.received_at, "the receipt's time and received_at drifted apart"
            assert get_lot(lot.id, s)["receiving"].id == receipt.id, "get_lot does not return the receipt"

            # The tablet replays its dispatch (driver Piet, the old time) and
            # the crates with their old block: the correction stands.
            replayed = dispatch()
            assert replayed.status == LotStatus.received
            sync_harvest(HarvestSyncBatch(records=[crate(1), crate(2)]), s)
            s.expire_all()
            saved = s.get(Lot, lot.id)
            assert saved.driver == "Koos", "a replayed dispatch put the old driver back"
            assert saved.timestamp == (now - timedelta(hours=1)).replace(tzinfo=None), (
                "a replayed dispatch put the old dispatch time back")
            assert saved.supplier_id == other.id, "a replayed dispatch put the old supplier back"
            assert saved.transport_crates == 1
            row = next(r for r in list_received(session=s) if r["id"] == lot.id)
            assert row["blocks"] == ["8a"], "a replayed sync moved the crates back to the old block"

            # An external delivery has no crates: its typed totals are what
            # the office corrects, and there is no block to move.
            ext = create_external_lot(ExternalLotIn(supplier_id=other.id, total_crates=5, total_kg=100.0), s)
            confirm_receipt(ReceivingRecordIn(lot_id=ext.id, timestamp=now, expected_crates=5,
                                              actual_crates=5, received_by="Sipho"), s)
            refused(LotEdit(block_id="8a"), ext.id, "a block was set on a slip with no crates")
            refused(LotEdit(total_kg=-1.0), ext.id, "a negative delivery was accepted")
            edited = edit_lot(ext.id, LotEdit(total_crates=6, total_kg=120.04), s)["lot"]
            assert (edited.total_crates, edited.total_kg) == (6, 120.0)
            assert len(s.exec(select(ReceivingRecord)).all()) == 2, "a correction wrote a second receipt"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_rerunning_wages_takes_back_what_a_correction_took_away():
    from datetime import timezone  # noqa: E402
    from models import Payment, RateSetting  # noqa: E402
    from routers.harvest_records import HarvestRecordEdit, edit_harvest_record  # noqa: E402
    from routers.payments import calculate_payments  # noqa: E402
    from routers.sync import HarvestSyncBatch, sync_harvest  # noqa: E402
    from timeutil import to_local  # noqa: E402

    tmp = tempfile.mkdtemp()
    try:
        eng, own_id = _farm(tmp)
        now = datetime.now(timezone.utc)
        day = to_local(now).date()
        with Session(eng) as s:
            other = Supplier(name="Neighbour")
            s.add(other)
            s.commit()
            s.refresh(other)
            s.add_all([Worker(id="002", supplier_id=own_id), Worker(id="003", supplier_id=other.id),
                       RateSetting(effective_date=day, default_rate_per_kg=3.0)])
            s.get(Worker, "001").supplier_id = own_id
            s.commit()
            sync_harvest(HarvestSyncBatch(records=[
                {"uuid": "a", "timestamp": now, "worker_id": "001", "block_id": "1", "weight_kg": 20.0,
                 "device_id": "dev1", "slip_number": "S1"},
                {"uuid": "c", "timestamp": now, "worker_id": "003", "block_id": "1", "weight_kg": 10.0,
                 "device_id": "dev2", "slip_number": "S2"}]), s)

            def sheet(supplier_id=None):
                return {p.worker_id: p.amount_due for p in calculate_payments(day, day, supplier_id, s)}

            def stored():
                return {p.worker_id: p.amount_due for p in s.exec(select(Payment)).all()}

            assert sheet() == {"001": 60.0, "003": 30.0}
            # The office moves 001's only crate onto 002 and, as the Dashboard
            # tells it to, re-runs Calculate Wages - for its own farm only.
            edit_harvest_record("a", HarvestRecordEdit(worker_id="002"), s)
            assert sheet(own_id) == {"002": 60.0}
            assert stored() == {"002": 60.0, "003": 30.0}, (
                "the old worker's row stayed on the wage sheet, or the other supplier's was taken off")
            assert sheet() == {"002": 60.0, "003": 30.0}
            assert stored() == {"002": 60.0, "003": 30.0}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_a_zero_wage_rate_is_refused():
    from models import RateSetting  # noqa: E402
    from routers.master_data import RateSettingIn, create_rate_setting  # noqa: E402

    tmp = tempfile.mkdtemp()
    try:
        eng, _ = _farm(tmp)
        today = datetime.now().date()
        with Session(eng) as s:
            for bad in (dict(default_rate_per_kg=0), dict(default_rate_per_kg=-2.5),
                        dict(rate_type="per_crate_tier", tier_rates_json="{}"),
                        dict(rate_type="per_crate_tier", tier_rates_json="not json"),
                        dict(rate_type="per_crate_tier", tier_rates_json='{"1": 0, "2": 3.5}')):
                try:
                    create_rate_setting(RateSettingIn(effective_date=today, **bad), s)
                    raise AssertionError(f"a wage rate of {bad} was saved")
                except HTTPException as e:
                    assert e.status_code == 400
            create_rate_setting(RateSettingIn(effective_date=today, default_rate_per_kg=3.5), s)
            create_rate_setting(RateSettingIn(effective_date=today, rate_type="per_crate_tier",
                                              tier_rates_json='{"1": 2.5, "1.5": 3.5}'), s)
            assert len(s.exec(select(RateSetting)).all()) == 2, "a good rate was refused"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Markets & Transport
#
# What a market paid is money the farm reports on: the sums from a typed-in
# statement must come out the same as the paper ones. A throwaway boord.db
# and a throwaway packhouse.db with one delivery note.
# ---------------------------------------------------------------------------
def test_a_market_statement_sums_to_what_the_market_paid():
    import json  # noqa: E402
    from routers import reports  # noqa: E402

    tmp = tempfile.mkdtemp()
    saved_path, saved_reports = reports.PACKHOUSE_DB_PATH, reports.REPORTS_DIR
    try:
        ph = sqlite3.connect(os.path.join(tmp, "packhouse.db"))
        ph.execute("CREATE TABLE deliverynote (uuid TEXT, note_no INTEGER, receiver TEXT, transporter TEXT, "
                   "loaded_on TEXT, pallets TEXT, removed INTEGER)")
        pallet = {"market_name": "Local", "lines": [{"packaging_name": "Pre-pac", "carton_kg": 2.0, "cartons": 10},
                                                    {"packaging_name": "4.5kg XL", "carton_kg": 4.5, "cartons": 4}]}
        ph.execute("INSERT INTO deliverynote VALUES ('n1', 7, 'Dapper\nJoburg', 'HFR', '2026-10-20', ?, 0)",
                   (json.dumps([pallet, pallet]),))
        ph.commit()
        ph.close()
        reports.PACKHOUSE_DB_PATH = os.path.join(tmp, "packhouse.db")

        eng = create_engine(f"sqlite:///{os.path.join(tmp, 't.db')}")
        run_migrations(eng, snapshot=False)
        with Session(eng) as s:
            day = datetime(2026, 10, 20).date()
            note = reports._market_notes(day, day, s)[0]
            assert (note["receiver"], note["market"], note["pallets"], note["sent"]) == ("Dapper", "Local", 2, 28)
            assert not note["entered"] and note["net"] == 0

            reports.save_market_statement("n1", reports.MarketStatementIn(
                lines=[{"pack": "Pre-pac", "sold": 18, "price": 100}, {"pack": "4.5kg XL", "sold": None, "price": 300}],
                commission=150, deductions=20, bank_cost=30, transport_cost=1000), s)
            note = reports._market_notes(day, day, s)[0]
            # 18 x R100 sold; the 4.5kg line has a price but no sales yet.
            assert note["gross"] == 1800 and note["net"] == 1600 and note["sold"] == 18, note
            assert note["kg_sold"] == 36 and note["kg_sent"] == 76, note
            assert reports._money(note)[6:] == [88.89, 44.44], "net R/carton and R/kg"
    finally:
        reports.PACKHOUSE_DB_PATH = saved_path
        shutil.rmtree(tmp, ignore_errors=True)


def test_the_delivery_notes_report_shows_each_pack_and_its_size():
    """The office asked: the season's Delivery Notes sheet must say what went,
    2kg XXL and Pre-pac, not just how many cartons. One row per pack per note,
    the size in a column of its own so the sheet can be sorted by it."""
    import json  # noqa: E402
    from routers import reports  # noqa: E402

    assert reports._pack_and_size("2kg XXL") == ("2kg", "XXL")
    assert reports._pack_and_size("Rhino 4.5 kg XL") == ("Rhino 4.5 kg", "XL")
    assert reports._pack_and_size("Pre-pac") == ("Pre-pac", "")

    tmp = tempfile.mkdtemp()
    saved_path, saved_response = reports.PACKHOUSE_DB_PATH, reports._xlsx_response
    try:
        ph = sqlite3.connect(os.path.join(tmp, "packhouse.db"))
        ph.execute("CREATE TABLE deliverynote (uuid TEXT, note_no INTEGER, loaded_on TEXT, offloaded_on TEXT, "
                   "receiver TEXT, transporter TEXT, seal_no TEXT, cooled_to REAL, target_receiver TEXT, "
                   "pallets TEXT, made_by_name TEXT, removed INTEGER)")
        p1 = {"uuid": "a", "pallet_ref": "101", "market_name": "Local",
              "lines": [{"packaging_name": "2kg XXL", "carton_kg": 2.0, "cartons": 100},
                        {"packaging_name": "Pre-pac", "carton_kg": 0.48, "cartons": 50}]}
        p2 = {"uuid": "b", "pallet_ref": "102", "market_name": "Local",
              "lines": [{"packaging_name": "2kg XXL", "carton_kg": 2.0, "cartons": 80}]}
        ph.execute("INSERT INTO deliverynote VALUES ('n1', 7, '2026-10-20', '2026-10-21', 'Dapper\nJoburg', "
                   "'HFR', '', 8, '', ?, 'Jan', 0)", (json.dumps([p1, p2]),))
        ph.execute("INSERT INTO deliverynote VALUES ('j1', 1, '2026-10-20', '2026-10-21', 'Onderberg', "
                   "'HFR', '', 8, '', '[]', 'Jan', 0)")
        ph.commit()
        ph.close()
        reports.PACKHOUSE_DB_PATH = os.path.join(tmp, "packhouse.db")
        got = {}
        reports._xlsx_response = lambda headers, rows, *a: got.update(headers=headers, rows=rows)

        day = datetime(2026, 10, 20).date()
        reports.delivery_notes_report(day, day)
        rows = [dict(zip(got["headers"], r)) for r in got["rows"]]
        packs = [(r["Note No"], r["Packaging"], r["Size"], r["Pallets"], r["Cartons"], r["Kg"], r["Pallet Refs"])
                 for r in rows]
        # By load date, then note number: the juice note (1) comes first.
        assert packs == [(1, "", "", 0, 0, 0, ""), (7, "2kg", "XXL", 2, 180, 360.0, "101, 102"),
                         (7, "Pre-pac", "", 1, 50, 24.0, "101")], packs
        assert rows[1]["Market"] == "Local" and rows[1]["Receiver"] == "Dapper, Joburg"

        # A supplier picked lists only its notes. These two predate Packhouse's
        # supplier_id, so they are the farm's own (id 1 here).
        saved_own = reports.get_own_supplier_id
        reports.get_own_supplier_id = lambda session: 1
        try:
            reports.delivery_notes_report(day, day, 1, None)
            assert len(got["rows"]) == 3
            reports.delivery_notes_report(day, day, 2, None)
            assert got["rows"] == []
        finally:
            reports.get_own_supplier_id = saved_own
        notes = [{"note_no": 1, "supplier_id": None}, {"note_no": 2, "supplier_id": 1},
                 {"note_no": 3, "supplier_id": 2}]
        assert [n["note_no"] for n in reports._notes_of_supplier(notes, 1, 1)] == [1, 2]
        assert [n["note_no"] for n in reports._notes_of_supplier(notes, 2, 1)] == [3]
    finally:
        reports.PACKHOUSE_DB_PATH, reports._xlsx_response = saved_path, saved_response
        shutil.rmtree(tmp, ignore_errors=True)


# An invoice as pypdf's layout mode reads a Johannesburg market pps_invoice:
# the same labels and spacing, made-up figures. {paid} and {nett} let a test
# make a part-payment or break the arithmetic.
_INVOICE = """   DAPPER AGENCIES (PTY) LTD
BEKFONTEIN BOERDERY (EDMS) BPK (25142)
   TAX INVOICE
   {invoice}
DATE: 21-OCT-26   PRODUCER D/NOTE: 7
{payment}   ARRIVE DATE: 20/OCT/2026 01:33
GRN NO: 15708492   SALESPERSON: SOMEONE (433)
PRODUCT: LICH, BX020, THREE MONTH RED, CL 1, XL, *, *   AGENT COMMISSION: 7.5%
QTY DESTR:   0   QTY D/GRADED:   0   QTY PAID/SOLD:   -{paid}   QTY C/F:   0
MKT COMM EXCL:   50.00   AGT COMM EXCL:   75.00   COMM VAT:   18.75   GRN INCOME:   1,000.00
GRN NO: 15708500   SALESPERSON: SOMEONE (433)
PRODUCT: LICH, PTB005, THREE MONTH RED, CL 1, *, 4, *   AGENT COMMISSION: 7.5%
QTY DESTR:   0   QTY D/GRADED:   0   QTY PAID/SOLD:   -2   QTY C/F:   0
MKT COMM EXCL:   55.00   AGT COMM EXCL:   82.50   COMM VAT:   20.63   GRN INCOME:   1,100.00
DEDUCTION DETAILS   AMOUNT   VAT   TOTAL
Market Commission   -105.00   -15.75   -120.75
Agent Commission   -157.50   -23.63   -181.13
Bank Charges   -22.80   -3.42   -26.22
DEDUCTION TOTAL:   -285.30   -42.80   -328.10
   SUM TOTAL SALES:   2,100.00
   SUM TOTAL DEDUCTIONS:   -328.10
   NETT INCOME:   {nett}
 Printed On 23/10/2026 09:31   Batch Page pps_invoice | Version 1.31 of 2
"""


# Onderberg's juice payment advice as pypdf gives it, shaped on a real one:
# two loads, R4/kg paid twice, a 2% levy and another 0.3%.
_ONDERBERG = """Onderberg Verwerkingskooperasie Beperk
HEREWITH THE PAYMENT ADVICE FOR FRUIT DELIVERED:
NO   DATE   DELIVERED KG   LITCHI   TOTAL KG   ROTTEN   DELIVERY NOTE   R 4,000.00   R 4,000.00   TOTAL RAND
170677   03-Dec-25   2310   2310   2,310   0%   J-0008   R 9,240.00   R 9,240.00   R 18,480.00
170990   10-Dec-25   3816   3339   3,339   13%   1306   R 13,356.00   R 13,356.00   R {row2}
   5,649   5,649   R 22,596.00   R 22,596.00   R 45,192.00
DEDUCTIONS   QTY   RATE
SALGA Member Levy   45,192   (2% of fruit cost)   R 903.84
   R 135.58
VAT   R -
   R 1,039.42
PAYMENT 30 DAYS AFTER DELIVERY - 31 JANUARY 2026   R 21,556.58
"""


# Boere Trust's account sale as pypdf's layout mode reads it, shaped on BT405246:
# two GRNs, part payment, bank charges under the costs. {nett} breaks the sums.
_ACCOUNT_SALE = """AGENT VAT REGISTRATION NUMBER: 4250103472
                               TAX INVOICE
                                  BT405246       ACCOUNT SALES NO :     405246
PRODUCER : 097120 BEKFONTEIN BDY (LAUGHING WATERS) DATE : 21/10/2026  Page:  1
           MALALANE                              DELIVERY NOTE NO :     205350
           1320                                             REFNO :       1324
Vat Reg No : 4020133783                             DATE RECEIVED : 16/10/2026
MARKET GRN : 20535001   QUANTITY RECEIVED :   33    QUANTITY B/F :     33
PRODUCT : LITM    NJ10     T2 LITCHI THIRD MONTH RED     SMAN : FRANCO / MARK
DATE        PRICES           AVER.PRICE  MARKET AVG      QUANTITY        VALUE
----          ------         ----------  ----------      --------     --------
19/10/2026 550.00 - 550.00       550.00      550.00              33     18150.00
                             ----------                  --------     --------
                                 550.00                        33     18150.00
QUANTITY OUTSTANDING :    0          AGENT COMM % : 7.50
MARKET GRN : 20535002   QUANTITY RECEIVED :   120    QUANTITY B/F :     93
PRODUCT : LITM    B220     T2 LITCHI THIRD MONTH RED     SMAN : FRANCO / MARK
----          ------         ----------  ----------      --------     --------
19/10/2026 180.00 - 180.00       180.00      180.00               2       360.00
20/10/2026 180.00 - 180.00       180.00      180.00               4       720.00
                             ----------                  --------     --------
                                 180.00                         6      1080.00
QUANTITY OUTSTANDING :   87          AGENT COMM % : 7.50
               **  PART PAYMENT  **        ** TOTAL SOLD **    39
DEDUCTION              AMOUNT  VAT (INPUT)    TOTAL
MARKET FEES            961.50      144.23    1105.73  GROSS AMOUNT   19230.00
SMS DEDUCTION FE        00.39       00.06      00.45  LESS COST       2764.78
AGENT COMMISSION      1442.25      216.35    1658.60
                   ----------  ----------   --------  SUB TOTAL      16465.22
                      2404.14      360.64    2764.78
BANK CHARGES            11.57        1.74      13.31  BANK CHARGES      13.31
                      2415.71      362.38    2778.09              -----------
                   ----------  ----------   --------  NETT AMOUNT    {nett}
TOTAL SOLD      :    66
"""


# Dapper's daily sales report as pypdf's layout mode reads it, the figures of
# the one of 3 November 2026: three notes still at the market, one of them
# numbered B-21352 by mistake for 1352, one product wrapping onto a second
# line. {total_row_gross} breaks the second note's sums.
_DAILY_SALES = """                                             DAPPER AGENCIES (PTY) LTD
                                DAILY SALES REPORT 2026/11/03 - 2026/11/03
            TO: BEKFONTEIN BOERDERY (EDMS) BPK (25142)



      Summary per product
                                                                                                                      Qty
      Product                                              Sold         Price sold         Total sales            Unsold
      LICH TM PTB005 CL 1 4                                  67             411.19           27 550.00                194
      LICH TM BX020 CL 1 XL                                 103             160.78           16 560.00                  64
      Total for LICH                                       170              259.47          44 110.00                 258

      Total:                                               170                              44 110.00                 258

                Codes for sale: 1 - Market sale                  2 - Overdraft sale              3 - Proxy sale (Agents card)
                                4 - Shortage sale                5 - Salvage sale                6 - Discards

Summary of D/Note: 1331 received on 2026/10/24 Market ref: 6438605
Salesperson:  SOMEONE
                                                     Qty           Qty           Qty            Grn                          Qty
Grn nr        Product                         Received       Discards           Sold       Average          Gross        Unsold
15718060      LICH TM PTB005 CL 1 4                 152              0             77       513.64     39 550.00              75
Total:                                              152              0             77       513.64     39 550.00              75

No sales

Summary of D/Note: B-21352 received on 2026/10/31 Market ref: 6442880
Salesperson:  SOMEONE
                                                     Qty           Qty           Qty            Grn                          Qty
Grn nr        Product                         Received       Discards           Sold       Average          Gross        Unsold
15732215      LICH TM PTB005 CL 1 4                   81             0             49       461.22     22 600.00              32
15732218      LICH TM BX020 CL 1                      16             0             16       160.00       2 560.00              0
              XXL
15732221      LICH TM BX020 CL 1 XL                 116              0           116        160.00     18 560.00               0
Total:                                              213              0           181        241.55     {total_row_gross}              32

Detail of sales                                                                                              Price
Grn nr        Product                              Code          Detail        Sales           Sold       per unit         Total
2026/11/03
15732215      LICH TM PTB005 CL 1 4                    1         10 @         400.00          10 @         400.00      4 000.00
15732221      LICH TM BX020 CL 1 XL                    1         23 @         160.00          23 @         160.00      3 680.00
                                                                               Total:         33 @         232.73      7 680.00

Summary of D/Note: B-21356 received on 2026/11/03 Market ref: 6444264
Salesperson:  SOMEONE
                                                     Qty           Qty           Qty            Grn                          Qty
Grn nr        Product                         Received       Discards           Sold       Average          Gross        Unsold
15736986      LICH TM PTB005 CL 1 4                 144              0             57       413.16     23 550.00              87
15736991      LICH TM BX020 CL 1 XL                 144              0             80       161.00     12 880.00              64
Total:                                              288              0           137        265.91     36 430.00            151

Detail of sales                                                                                              Price
Grn nr        Product                              Code          Detail        Sales           Sold       per unit         Total
2026/11/03
15736986      LICH TM PTB005 CL 1 4                    1         42 @         400.00
                                                       1         15 @         450.00          57 @         413.16     23 550.00
15736991      LICH TM BX020 CL 1 XL                    1         78 @         160.00
                                                       1          2 @         200.00          80 @         161.00     12 880.00
                                                                               Total:       137 @          265.91     36 430.00








                                                                                                              Page 1 of
"""


def test_the_daily_sales_report_is_read_note_by_note():
    import market_mail  # noqa: E402
    notes, refused = market_mail.parse_daily_sales(_DAILY_SALES.format(total_row_gross="43 720.00"))
    assert refused == [], refused
    assert [(n["note_label"], n["note_no"], n["received"], n["sold"], n["unsold"], n["gross"]) for n in notes] == [
        ("1331", "1331", 152, 77, 75, 39550.0), ("B-21352", "21352", 213, 181, 32, 43720.0),
        ("B-21356", "21356", 288, 137, 151, 36430.0)], notes
    assert str(notes[0]["report_date"]) == "2026-11-03" and str(notes[1]["received_on"]) == "2026-10-31"
    assert notes[0]["agent"] == "DAPPER AGENCIES (PTY) LTD" and notes[1]["market_ref"] == "6442880"
    # The wrapped description is put back together, and today's sales detail
    # under a note is not read as more GRNs.
    assert [ln["product"] for ln in notes[1]["lines"]] == [
        "LICH TM PTB005 CL 1 4", "LICH TM BX020 CL 1 XXL", "LICH TM BX020 CL 1 XL"], notes[1]["lines"]
    # A note that doesn't add up is refused on its own; the others still come in.
    notes, refused = market_mail.parse_daily_sales(_DAILY_SALES.format(total_row_gross="43 730.00"))
    assert [n["note_label"] for n in notes] == ["1331", "B-21356"] and [r[0] for r in refused] == ["B-21352"]


# Boere Trust's Sales Details as pypdf's layout mode reads it, shaped on the
# 007144 runs of 12 Nov 2026: {total} is the summary's sold and value, and
# {extra} a second consignment on the note.
_BT_SALES = """    FARMER NO. : 007144              FROM    : BOERE TRUST
    BEKFONTEIN BDY                   RUN ON  : {run}
FARMER : 007144 BEKFONTEIN BDY - SALES DETAILS    2026/11/12 06:25:09 PAGE 1
PAID SALES SUMMARY FOR 11 Nov 2026  TO  11 Nov 2026      Run on 12/11/2026 06:25:38 AM
PRODUCT                                     SOLD    SOLD   SALES VALUE  UNSOLD
LITCHI MAURITIUS  NJ 1KG T1                    7  400.00       2800.00       0
TOTAL                                         {total}       250
CONSIGNO : 20552101    07 Nov 2026  REFNO: 3054*B-21364 SALESMAN: 205 FRANCO / MARK
             LITCHI MAURITIUS  NJ 1KG T1
 DATE         SALES        PRICE        VALUE QTYDEL  QTYSLD  QTYDIS  QTYONH
 11 Nov 2026      7       400.00      2800.00
 DAYS TOTAL       7       400.00      2800.00
 CUM TOTAL       12       406.67      4880.00     12      12       0       0
  REMARK : X4PKT
{extra}"""
_BT_EXTRA = """CONSIGNO : 20552103    07 Nov 2026  REFNO: 3054*B-21364 SALESMAN: 205 FRANCO / MARK
             LITCHI MAURITIUS  B7 1.8KG T1
 DATE         SALES        PRICE        VALUE QTYDEL  QTYSLD  QTYDIS  QTYONH
              -----     --------     --------
 DAYS TOTAL       0         0.00         0.00
 CUM TOTAL        {sold}                      0.00     47       {sold}       0      {onh}
"""


def test_boere_trust_sales_details_fill_the_note_and_keep_sold_out_packs():
    """B21361 never reached the Markets tab: Boere Trust's Sales Details
    wasn't read at all. REFNO with the farm's code in front finds the note,
    the run's date is the report's, a day that doesn't add up is refused, and
    a pack the next run leaves out (sold out) keeps its figures."""
    import json  # noqa: E402
    import market_mail  # noqa: E402
    from models import MarketDailySale  # noqa: E402

    text = _BT_SALES.format(run="12 Nov 2026 06:25", total="7  400.00       2800.00", extra=_BT_EXTRA.format(sold=0, onh=47))
    notes, refused = market_mail.parse_bt_sales(text)
    assert refused == [] and len(notes) == 1, (notes, refused)
    n = notes[0]
    assert (n["agent"], n["note_label"], n["note_no"], str(n["report_date"])) == (
        "Boere Trust", "B-21364", "21364", "2026-11-12"), n
    assert (n["received"], n["sold"], n["unsold"], n["gross"]) == (59, 12, 47, 4880.0), n
    assert [ln["product"] for ln in n["lines"]] == ["LITCHI MAURITIUS NJ 1KG T1", "LITCHI MAURITIUS B7 1.8KG T1"]
    try:
        market_mail.parse_bt_sales(_BT_SALES.format(run="12 Nov 2026 06:25", total="8  400.00       3200.00", extra=""))
        raise AssertionError("a day that doesn't add up must be refused")
    except ValueError:
        pass

    tmp = tempfile.mkdtemp()
    try:
        eng = create_engine(f"sqlite:///{os.path.join(tmp, 't.db')}")
        run_migrations(eng, snapshot=False)
        with Session(eng) as s:
            assert market_mail.save_daily_sale(n, s)
            # The next run: the NJ pack sold out yesterday and isn't listed;
            # the B7 pack sold 5. Its consignment block is the only one.
            def run(when, sold, onh):
                text = _BT_SALES.format(run=when, total="0  0.00  0.00", extra="")
                (sale,), _ = market_mail.parse_bt_sales(text.split("CONSIGNO")[0] + _BT_EXTRA.format(sold=sold, onh=onh))
                return sale
            assert market_mail.save_daily_sale(run("13 Nov 2026 11:06", 5, 42), s)
            row = s.get(MarketDailySale, ("Boere Trust", "21364"))
            assert (row.sold, row.unsold, row.received) == (17, 42, 59), (row.sold, row.unsold)
            assert len(json.loads(row.lines)) == 2
            # That day's 06:25 run read after its 11:06 one (Gmail's order)
            # must not wind the B7 pack back to 2 sold.
            assert market_mail.save_daily_sale(run("13 Nov 2026 06:25", 2, 45), s)
            row = s.get(MarketDailySale, ("Boere Trust", "21364"))
            assert (row.sold, row.unsold) == (17, 42), (row.sold, row.unsold)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_the_daily_sales_report_fills_the_markets_tab_until_the_invoice():
    """What the office asked for: the daily report's sold and unsold on the
    Markets tab, counted in the totals, but never as money paid. A later
    report replaces an earlier one and never the other way; a Final Payment
    invoice takes over; B-21352 finds note 1352."""
    import json  # noqa: E402
    import market_mail  # noqa: E402
    from models import MarketProduct  # noqa: E402
    from routers import reports  # noqa: E402

    tmp = tempfile.mkdtemp()
    saved_path, saved_reports = reports.PACKHOUSE_DB_PATH, reports.REPORTS_DIR
    try:
        ph = sqlite3.connect(os.path.join(tmp, "packhouse.db"))
        ph.execute("CREATE TABLE deliverynote (uuid TEXT, note_no INTEGER, receiver TEXT, transporter TEXT, "
                   "loaded_on TEXT, pallets TEXT, removed INTEGER)")
        pallet = {"market_name": "Local", "lines": [{"packaging_name": "Pre-pac", "carton_kg": 2.0, "cartons": 81},
                                                    {"packaging_name": "1kg XL", "carton_kg": 1.1, "cartons": 132}]}
        ph.execute("INSERT INTO deliverynote VALUES ('n1', 1352, 'Dapper', 'HFR', '2026-10-30', ?, 0)",
                   (json.dumps([pallet]),))
        ph.commit()
        ph.close()
        reports.PACKHOUSE_DB_PATH = os.path.join(tmp, "packhouse.db")

        eng = create_engine(f"sqlite:///{os.path.join(tmp, 't.db')}")
        run_migrations(eng, snapshot=False)
        notes, _ = market_mail.parse_daily_sales(_DAILY_SALES.format(total_row_gross="43 720.00"))
        day = datetime(2026, 10, 30).date()
        with Session(eng) as s:
            for sale in notes:
                assert market_mail.save_daily_sale(sale, s)
            s.merge(MarketProduct(product="LICH TM PTB005 CL 1 4", pack="Pre-pac"))
            s.merge(MarketProduct(product="LICH TM BX020 CL 1 XL", pack="1kg XL"))
            s.commit()
            note = reports._market_notes(day, day, s)[0]
            assert note["provisional"] and not note["entered"], note
            assert (note["sent"], note["sold"], note["gross"]) == (213, 181, 43720.0), note
            # Sold, but none of it paid: Net Paid stays nothing.
            assert (note["unpaid"], note["net"]) == (43720.0, 0), note
            assert note["daily"]["note_label"] == "B-21352", note["daily"]
            # The XXL line isn't matched to a pack yet: it counts on its own.
            assert {pk["pack"]: pk["sold"] for pk in note["packs"]} == {
                "Pre-pac": 49, "1kg XL": 116, "LICH TM BX020 CL 1 XXL": 16}, note["packs"]

            # An older report arriving late doesn't wind the note back.
            older = dict(notes[1], report_date=datetime(2026, 11, 1).date(), sold=10)
            assert not market_mail.save_daily_sale(older, s)
            assert reports._market_notes(day, day, s)[0]["sold"] == 181

            # Saving the transport from the greyed form keeps the market's
            # figures, rather than freezing them as a typed statement.
            reports.save_market_statement("n1", reports.MarketStatementIn(
                lines=[{"pack": "Pre-pac", "sold": 49, "price": 461.22}], commission=99, transport_cost=1500,
                keep_sales=True), s)
            note = reports._market_notes(day, day, s)[0]
            assert note["provisional"] and note["transport_cost"] == 1500 and note["commission"] == 0, note

            # A part payment: paid money is the invoice's, the rest of the
            # daily report's gross is still unpaid.
            inv = market_mail.parse_invoice(_INVOICE.format(invoice="5800001/1", payment="Partial Payment #1",
                                                            paid="1", nett="1,771.90"))
            market_mail.save_invoice(dict(inv, note_no="21352"), s)
            note = reports._market_notes(day, day, s)[0]
            assert note["provisional"] and note["unpaid"] == round(43720 - inv["gross"], 2), note
            assert note["net"] == inv["net"] and note["paid_sold"] == 3, note
            assert round(note["gross"] - note["unpaid"] - note["commission"] - note["deductions"]
                         - note["bank_cost"], 2) == note["net"], note

            # The final invoice settles it: the daily figures stand down.
            fin = market_mail.parse_invoice(_INVOICE.format(invoice="5800001/2", payment="Final Payment",
                                                            paid="1", nett="1,771.90"))
            market_mail.save_invoice(dict(fin, note_no="1352"), s)
            note = reports._market_notes(day, day, s)[0]
            assert not note["provisional"] and note["unpaid"] == 0 and note["sold"] == 6, note
    finally:
        reports.PACKHOUSE_DB_PATH = saved_path
        shutil.rmtree(tmp, ignore_errors=True)


def test_a_boere_trust_account_sale_is_read_and_added_up():
    import market_mail  # noqa: E402
    inv = market_mail.parse_account_sale(_ACCOUNT_SALE.format(nett="16451.91"))
    assert (inv["invoice_no"], inv["note_no"], inv["payment"]) == ("BT405246", "1324", "Part Payment"), inv
    assert inv["agent"] == "Boere Trust" and str(inv["invoice_date"]) == "2026-10-21", inv
    assert (inv["commission"], inv["deductions"], inv["bank_cost"]) == (1658.6, 1106.18, 13.31), inv
    assert [(ln["product"], ln["sold"]) for ln in inv["lines"]] == [
        ("LITM NJ10 T2 LITCHI THIRD MONTH RED", 33), ("LITM B220 T2 LITCHI THIRD MONTH RED", 6)], inv["lines"]
    try:
        market_mail.parse_account_sale(_ACCOUNT_SALE.format(nett="16541.91"))
        raise AssertionError("an account sale that doesn't add up was read")
    except ValueError:
        pass


def test_one_bad_email_does_not_stop_the_inbox():
    """One email the handler cannot cope with (a zip Python can't open, a
    database error) must not end the pass: everything behind it in the inbox
    still gets read and labelled, the bad one is left unlabelled to be tried
    again, and the Reports tab is told which message it was. A fake Gmail
    with two messages; nothing here touches the network or the live
    database."""
    import market_mail  # noqa: E402
    from email.message import EmailMessage  # noqa: E402

    def raw(subject):
        m = EmailMessage()
        m["From"] = "sales@dapper.co.za"
        m["Subject"] = subject
        m.set_content("invoice attached")
        return m.as_bytes()

    class FakeImap:
        labelled = []

        def __init__(self, *args, **kwargs):
            pass

        def login(self, *args):
            pass

        def select(self, *args):
            pass

        def logout(self):
            pass

        def uid(self, cmd, *args):
            if cmd == "SEARCH":
                return "OK", [b"1 2"]
            if cmd == "FETCH":
                return "OK", [(b"", raw("boom" if args[0] == b"1" else "fine"))]
            FakeImap.labelled.append(args[0])  # STORE
            return "OK", []

    def handle(msg, cfg, session):
        if msg["Subject"] == "boom":
            raise RuntimeError("That compression method is not supported")
        return ["Skipped \"fine\" from sales@dapper.co.za: no PDF attached"]

    tmp = tempfile.mkdtemp()
    saved = (market_mail.imaplib.IMAP4_SSL, market_mail._handle_message, market_mail.read_config,
             market_mail.MAIL_DIR, market_mail.STATUS_PATH)
    try:
        market_mail.imaplib.IMAP4_SSL = FakeImap
        market_mail._handle_message = handle
        market_mail.read_config = lambda: {"address": "farm@example.com", "app_password": "x",
                                           "senders": ["dapper.co.za"]}
        market_mail.MAIL_DIR = tmp
        market_mail.STATUS_PATH = os.path.join(tmp, "status.json")
        status = market_mail.fetch_once()
        assert FakeImap.labelled == [b"2"], f"wrong messages labelled done: {FakeImap.labelled}"
        assert status["last_error"] == "", f"one bad email failed the whole pass: {status['last_error']}"
        assert any('Failed "boom"' in line and "RuntimeError" in line for line in status["log"]), status["log"]
        assert any('Skipped "fine"' in line for line in status["log"]), "the message behind the bad one was not read"
        assert market_mail.read_status()["log"] == status["log"], "the status file was not written"
    finally:
        (market_mail.imaplib.IMAP4_SSL, market_mail._handle_message, market_mail.read_config,
         market_mail.MAIL_DIR, market_mail.STATUS_PATH) = saved
        shutil.rmtree(tmp, ignore_errors=True)


def test_onderbergs_juice_advice_is_one_invoice_per_load():
    import market_mail  # noqa: E402
    loads = market_mail.parse_onderberg(_ONDERBERG.format(row2="26,712.00"))
    assert [(i["invoice_no"], i["note_no"], i["payment"]) for i in loads] == [
        ("OB-170677", "J-0008", "Juice"), ("OB-170990", "J-1306", "Juice, 13% rotten")], loads
    assert [i["lines"][0]["sold"] for i in loads] == [2310, 3339], loads
    assert str(loads[1]["invoice_date"]) == "2025-12-10", loads
    # The levies shared by rand, every cent of them on some load.
    assert round(sum(i["deductions"] for i in loads), 2) == 1039.42, loads
    assert round(sum(i["net"] for i in loads), 2) == 44152.58, loads
    try:
        market_mail.parse_onderberg(_ONDERBERG.format(row2="26,713.00"))
        raise AssertionError("an advice that doesn't add up was read")
    except ValueError:
        pass


def test_an_emailed_market_invoice_is_read_checked_and_added_up():
    import json  # noqa: E402
    import market_mail  # noqa: E402
    from routers import reports  # noqa: E402

    def invoice(no, payment="Final Payment", paid=10, nett="1,771.90"):
        return _INVOICE.format(invoice=no, payment=payment, paid=paid, nett=nett)

    inv = market_mail.parse_invoice(invoice("1/1", "Partial Payment #1"))
    assert (inv["invoice_no"], inv["note_no"], inv["payment"]) == ("1/1", "7", "Partial Payment #1"), inv
    assert inv["agent"] == "DAPPER AGENCIES (PTY) LTD" and str(inv["invoice_date"]) == "2026-10-21", inv
    assert (inv["commission"], inv["bank_cost"], inv["gross"], inv["net"]) == (301.88, 26.22, 2100.0, 1771.9), inv
    assert [ln["sold"] for ln in inv["lines"]] == [10, 2], inv["lines"]
    try:
        market_mail.parse_invoice(invoice("1/2", nett="1,871.90"))
        raise AssertionError("an invoice that doesn't add up was read")
    except ValueError:
        pass

    tmp = tempfile.mkdtemp()
    saved_path, saved_reports = reports.PACKHOUSE_DB_PATH, reports.REPORTS_DIR
    try:
        ph = sqlite3.connect(os.path.join(tmp, "packhouse.db"))
        ph.execute("CREATE TABLE deliverynote (uuid TEXT, note_no INTEGER, receiver TEXT, transporter TEXT, "
                   "loaded_on TEXT, pallets TEXT, removed INTEGER, bins TEXT DEFAULT '[]')")
        pallet = {"market_name": "Local", "lines": [{"packaging_name": "2kg XL", "carton_kg": 2.0, "cartons": 30}]}
        ph.execute("INSERT INTO deliverynote VALUES ('n7', 7, 'Dapper', 'HFR', '2026-10-20', ?, 0, '[]')",
                   (json.dumps([pallet]),))
        # A juice note: bins and crates, no pallets.
        ph.execute("INSERT INTO deliverynote VALUES ('j8', 8, 'Onderberg', 'Self', '2026-10-20', '[]', 0, ?)",
                   (json.dumps([{"container": "bin", "bin_no": 88, "empty_kg": 37, "full_kg": 503},
                                {"bin_no": 89, "empty_kg": 33, "full_kg": 529},
                                {"container": "crate", "bin_no": 1, "empty_kg": 2, "full_kg": 20},
                                {"container": "crate", "bin_no": 2, "count": 10, "full_kg": 20}]),))
        ph.commit()
        ph.close()
        reports.PACKHOUSE_DB_PATH = os.path.join(tmp, "packhouse.db")

        eng = create_engine(f"sqlite:///{os.path.join(tmp, 't.db')}")
        run_migrations(eng, snapshot=False)
        with Session(eng) as s:
            assert market_mail.save_invoice(inv, s)
            assert not market_mail.save_invoice(inv, s), "the same invoice was filed twice"
            market_mail.save_invoice(market_mail.parse_invoice(invoice("1/2")), s)
            for load in market_mail.parse_onderberg(_ONDERBERG.format(row2="26,712.00")):
                market_mail.save_invoice(load, s)
            reports.save_market_product(reports.MarketProductIn(
                product="LICH, BX020, THREE MONTH RED, CL 1, XL, *, *", pack="2kg XL"), s)
            day = datetime(2026, 10, 20).date()
            note, juice = reports._market_notes(day, day, s)
            assert (note["market"], juice["market"]) == ("Local", "Juice"), (note, juice)
            # Two part-payments, one product matched to the pack on the
            # pallet and one not: it still counts, on a line of its own.
            assert (note["gross"], note["net"], note["commission"]) == (4200.0, 3543.8, 603.76), note
            xl = [pk for pk in note["packs"] if pk["pack"] == "2kg XL"][0]
            assert (xl["sent"], xl["sold"], xl["price"]) == (30, 20, 100.0), xl
            assert any(pk.get("unmapped") and pk["sold"] == 4 for pk in note["packs"]), note["packs"]
            assert len(note["invoices"]) == 2
            # Juice note 8 takes Onderberg's J-0008 load, not fruit note 8's.
            assert ([i["invoice_no"] for i in juice["invoices"]], juice["gross"]) == (["OB-170677"], 18480.0), juice
            # Its bins and crates are its lines, as cartons are a fruit note's.
            sent = {pk["pack"]: (pk["sent"], round(pk["sent"] * pk["carton_kg"], 1)) for pk in juice["packs"]}
            # A crate batch is its count of crates at full_kg each.
            assert (sent["Bins"], sent["Crates"]) == ((2, 962), (11, 218)), sent
            # The Juice report: that note only, by receiver.
            import openpyxl
            reports.REPORTS_DIR = tmp

            def xlsx_rows(resp):
                ws = openpyxl.load_workbook(io.BytesIO(resp.body)).active
                return [[c for c in r] for r in ws.iter_rows(values_only=True)]
            rows = xlsx_rows(reports.juice_report(day, day, "", None, s))
            assert rows[1][:9] == ["Onderberg", "2026-10-20", "J-0008", "Self", 2, 962, 11, 218, 1180], rows
            assert [r[0] for r in rows[2:]] == ["Onderberg total", "Total"], rows
            assert len(xlsx_rows(reports.juice_report(day, day, "Dapper", None, s))) == 1
    finally:
        reports.PACKHOUSE_DB_PATH, reports.REPORTS_DIR = saved_path, saved_reports
        shutil.rmtree(tmp, ignore_errors=True)


def _repo_file(relative):
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), relative)


def _shell_entries(worker_path):
    """The SHELL array's paths, read out of the worker's source."""
    source = open(_repo_file(worker_path)).read()
    start = source.index("const SHELL = [")
    body = source[start:source.index("];", start)]
    return re.findall(r'"([^"]+)"', body)


def test_every_shell_file_a_worker_lists_actually_exists():
    for worker in SERVICE_WORKERS:
        base = os.path.dirname(_repo_file(worker))
        for entry in _shell_entries(worker):
            resolved = os.path.normpath(os.path.join(base, entry))
            if entry.endswith("/"):
                resolved = os.path.join(resolved, "index.html")
            assert os.path.exists(resolved), (
                f"{worker} caches {entry!r}, which is not on disk. Since v3.4 the "
                f"shell refreshes all-or-nothing, so one unfetchable entry pins "
                f"every device to its installed copy and no update ever lands.")


def test_the_shell_refreshes_all_or_nothing():
    """The property itself, asserted against the source: a shell file is never
    written back on its own. Restoring the per-file `cache.put` would bring
    back the blank screen without failing anything else. The caching logic
    lives once in shared/sw-core.js; each screen's worker only declares its
    cache name and shell list, then loads the core."""
    core = "frontend/shared/sw-core.js"
    source = open(_repo_file(core)).read()
    assert "refreshShell" in source, f"{core} lost its atomic shell refresh"
    assert "shellFileChanged" in source, f"{core} no longer checks whether the shell moved"
    for worker in SERVICE_WORKERS[:3]:
        source = open(_repo_file(worker)).read()
        assert 'importScripts("../shared/sw-core.js")' in source, f"{worker} does not load sw-core.js"
        assert "../shared/sw-core.js" in _shell_entries(worker), (
            f"{worker} does not cache sw-core.js, so it cannot start offline")


def test_every_screen_starts_through_the_boot_guard():
    """Boord.boot turns a failure during startup into a message and an Update
    button. Called directly, init() throwing paints nothing at all - which is
    the worst way to tell a picker in an orchard that anything is wrong."""
    for screen in SCREEN_ENTRY_POINTS:
        source = open(_repo_file(screen)).read()
        assert "Boord.boot(init)" in source, f"{screen} does not start through Boord.boot"
        assert not re.search(r"^init\(\);", source, re.M), (
            f"{screen} still calls init() directly somewhere - a throw there is a "
            f"blank screen")


def test_the_boot_guard_is_actually_in_the_shared_library():
    source = open(_repo_file("frontend/shared/api.js")).read()
    for name in ("boot(init)", "_bootFailed", "_reinstall"):
        assert name in source, f"shared/api.js is missing {name}"



# ---------------------------------------------------------------------------
# Paired devices: the second way in (backend/device_auth.py, pairing.py).
#
# A device the office has paired carries a signed cookie and no longer needs
# Tailscale, and the Cloudflare Tunnel is the road it arrives by. Two things
# are held down here. That the cookie opens exactly what its role says and
# nothing more. And that the tunnel - whose connector reaches us over
# loopback, as `tailscale serve` does - did not turn the Tailscale check's own
# signals into something a stranger on the internet can type.
#
# Everything is driven through the real app (middleware included) from a
# chosen peer, against a throwaway folder: the farm's own secret, PIN and
# device list are never read or written.
# ---------------------------------------------------------------------------
VIA_TUNNEL = {"cf-ray": "8a1b2c3d4e5f-JNB", "cf-connecting-ip": "41.13.200.7"}
FARM_WIFI = ("192.168.68.20", 54321)
TUNNEL_PEER = ("127.0.0.1", 54321)   # the connector runs on the farm PC


class _PairingSandbox:
    """A farm that has paired nothing yet, in a temporary folder."""

    def __enter__(self):
        import os, tempfile  # noqa: E402
        import device_auth, pairing  # noqa: E402
        self.os, self.pairing, self.name = os, pairing, device_auth.AUTH_DIR_ENV
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get(self.name)
        os.environ[self.name] = self.tmp.name
        self._reset()
        return self.tmp.name

    def _reset(self):
        self.pairing._codes.clear()
        self.pairing._wrong_pins = 0
        self.pairing._locked_until = 0.0

    def __exit__(self, *exc):
        self._reset()
        if self.old is None:
            self.os.environ.pop(self.name, None)
        else:
            self.os.environ[self.name] = self.old
        self.tmp.cleanup()


def _call(method, path, headers=None, peer=TUNNEL_PEER, body=None, cookie=None):
    """One request through the whole app. Returns (status, headers, text)."""
    import asyncio, json  # noqa: E402
    import main  # noqa: E402

    raw = json.dumps(body).encode() if body is not None else b""
    sent = dict(headers or {})
    if body is not None:
        sent["content-type"] = "application/json"
    if cookie:
        sent["cookie"] = cookie
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": method, "path": path, "raw_path": path.encode(), "query_string": b"",
             "root_path": "", "scheme": "https", "server": ("boord.example", 443),
             "headers": [(k.lower().encode(), v.encode()) for k, v in sent.items()]}
    if peer is not None:
        scope["client"] = peer
    messages = []

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    async def send(message):
        messages.append(message)

    asyncio.run(main.app(scope, receive, send))
    start = next(m for m in messages if m["type"] == "http.response.start")
    got = {}
    for key, value in start["headers"]:
        got[key.decode().lower()] = value.decode()
    text = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return start["status"], got, text.decode("utf-8", "replace")


def _cookie_from(headers):
    """The Cookie header a browser would send back after this response."""
    return headers["set-cookie"].split(";")[0]


def _signed(role, **extra):
    """A cookie this (sandboxed) farm signed, without going through pairing."""
    import time  # noqa: E402
    import device_auth, pairing  # noqa: E402

    payload = dict({"id": "dev-" + role, "role": role, "exp": int(time.time()) + 10 * 24 * 3600}, **extra)
    return device_auth.COOKIE_NAME + "=" + device_auth.sign(payload, pairing._secret())


def test_the_internet_gets_nothing_without_a_pairing():
    """On the farm wifi Field and Pack House are open; getting onto that wifi
    takes standing on the farm. The tunnel is reachable by anybody with the
    address, so there an unpaired device gets the two pairing pages and what
    draws them - not a crate, not a worker's name, not the device list."""
    with _PairingSandbox():
        for page in ("/", "/field/", "/packhouse/", "/admin/", "/photos/x.jpg", "/login-not-really/"):
            status, headers, _ = _call("GET", page, VIA_TUNNEL)
            assert (status, headers.get("location")) == (303, "/login/"), (page, status)
        for method, path in (("GET", "/api/devices/setup-options"), ("POST", "/api/sync"),
                             ("GET", "/api/workers"), ("GET", "/api/auth/devices"),
                             ("GET", "/api/version")):
            status, _, text = _call(method, path, VIA_TUNNEL)
            assert status == 403 and "not paired" in text, (method, path, status, text)
        for page in ("/login/", "/pair/", "/shared/api.js", "/shared/styles.css"):
            assert _call("GET", page, VIA_TUNNEL)[0] == 200, page
        assert _call("GET", "/api/auth/state", VIA_TUNNEL)[0] == 200
        # What Android needs to put a screen on the home screen, which it
        # fetches without the cookie - and nothing that merely looks like it.
        for screen in ("admin", "field", "packhouse"):
            for name in ("manifest.json", "icons/icon-192.png", "icons/icon-512.png"):
                assert _call("GET", "/%s/%s" % (screen, name), VIA_TUNNEL)[0] == 200, (screen, name)
        for path in ("/admin/app.js", "/admin/icons/../app.js", "/admin/manifest.json/x", "/field/icons/"):
            assert _call("GET", path, VIA_TUNNEL)[0] == 303, path


def test_the_farm_wifi_is_exactly_as_it_was():
    """No cookie, no Cloudflare headers: Field still opens, Admin is still
    refused with the Tailscale message. Nothing was taken away."""
    with _PairingSandbox(), _without_dev_loopback():
        assert _call("GET", "/field/", peer=FARM_WIFI)[0] == 200
        status, _, text = _call("GET", "/admin/", peer=FARM_WIFI)
        assert status == 403 and "Tailscale" in text
        assert _call("GET", "/admin/", peer=("100.64.0.1", 54321))[0] == 200


def test_the_tunnel_is_not_a_way_round_the_tailscale_check():
    """The forgery this section exists for. From loopback a .ts.net name is
    what `tailscale serve` looks like, and a tailnet peer address is what
    uvicorn makes of X-Forwarded-For - and through the tunnel a stranger
    chooses both. Neither opens Admin, and the dev escape hatch does not
    reach through either."""
    import os  # noqa: E402
    from security import DEV_LOOPBACK_ENV  # noqa: E402

    with _PairingSandbox(), _without_dev_loopback():
        for forged in ({"host": "boord.example.ts.net"}, {"x-forwarded-host": "boord.example.ts.net"}):
            assert _call("GET", "/admin/", dict(VIA_TUNNEL, **forged))[0] == 303, forged
            assert _call("GET", "/api/payments", dict(VIA_TUNNEL, **forged))[0] == 403, forged
        assert _call("GET", "/admin/", VIA_TUNNEL, peer=("100.64.0.1", 54321))[0] == 303
        os.environ[DEV_LOOPBACK_ENV] = "1"
        try:
            assert _call("GET", "/admin/", VIA_TUNNEL)[0] == 303
        finally:
            del os.environ[DEV_LOOPBACK_ENV]


def test_the_admin_pin_signs_a_device_in_once():
    import pairing  # noqa: E402

    with _PairingSandbox() as folder, _without_dev_loopback():
        # Before a PIN exists nothing signs in, and nothing has been written:
        # a farm that never uses this has no secret lying in data/.
        status, _, text = _call("POST", "/api/auth/login", VIA_TUNNEL, body={"pin": "anything"})
        assert status == 403 and "No admin PIN" in text
        assert os.listdir(folder) == []

        try:
            pairing.set_pin("123")
        except ValueError:
            pass
        else:
            raise AssertionError("a three-character PIN was accepted")
        pairing.set_pin("1234")       # four is the least the office may choose
        pairing.set_pin("litchi-2026")
        assert "litchi" not in open(os.path.join(folder, pairing.PIN_FILE)).read(), "the PIN is stored in the clear"

        assert _call("POST", "/api/auth/login", VIA_TUNNEL, body={"pin": "wrong-pin"})[0] == 403
        status, headers, _ = _call("POST", "/api/auth/login", VIA_TUNNEL, body={"pin": "litchi-2026"})
        assert status == 200
        for attribute in ("HttpOnly", "Secure", "SameSite=lax", "Max-Age=34560000"):
            assert attribute in headers["set-cookie"], attribute
        admin = _cookie_from(headers)

        # And that cookie is the admin, from the internet, with no Tailscale.
        assert _call("GET", "/admin/", VIA_TUNNEL, cookie=admin)[0] == 200
        status, _, text = _call("GET", "/api/auth/devices", VIA_TUNNEL, cookie=admin)
        assert status == 200 and '"this_device":true' in text.replace(" ", "")
        assert _call("GET", "/api/auth/state", VIA_TUNNEL, cookie=admin)[2].count('"admin":true') == 1


def test_wrong_pins_shut_the_door_for_everybody_for_a_while():
    """Counted for the farm, not per address: there is one PIN, and the
    internet has as many addresses as an attacker cares to use. While it is
    shut even the right PIN is refused - otherwise the lock would only slow
    down the guesses that were wrong anyway."""
    import pairing  # noqa: E402

    with _PairingSandbox():
        pairing.set_pin("litchi-2026")
        for _ in range(pairing.MAX_WRONG_PINS):
            assert not pairing.check_pin("guess", now=1000.0)
        assert not pairing.check_pin("litchi-2026", now=1001.0)
        assert pairing.seconds_locked_out(now=1001.0) > 0
        assert pairing.check_pin("litchi-2026", now=1000.0 + pairing.LOCKOUT_SECONDS + 1)

        pairing._locked_until = 0.0
        for _ in range(pairing.MAX_WRONG_PINS):
            _call("POST", "/api/auth/login", VIA_TUNNEL, body={"pin": "guess"})
        status, _, text = _call("POST", "/api/auth/login", VIA_TUNNEL, body={"pin": "litchi-2026"})
        assert status == 429 and "Too many" in text


def test_a_field_pairing_opens_field_and_pack_house_and_never_admin():
    import pairing  # noqa: E402

    with _PairingSandbox(), _without_dev_loopback():
        try:
            pairing.new_pairing_code("root", "sneaky")
        except ValueError:
            pass
        else:
            raise AssertionError("a pairing code was issued for a role that does not exist")

        code = pairing.new_pairing_code("field", "Station 2 tablet")
        # Opening the link pairs nothing: WhatsApp fetches it for a preview.
        assert _call("GET", "/pair/", VIA_TUNNEL)[0] == 200
        assert pairing._codes, "the code was spent by a GET"

        status, headers, _ = _call("POST", "/api/auth/pair", VIA_TUNNEL, body={"code": code})
        assert status == 200
        field = _cookie_from(headers)
        # Once. The same link forwarded on pairs nobody else.
        assert _call("POST", "/api/auth/pair", VIA_TUNNEL, body={"code": code})[0] == 403

        for page in ("/", "/field/", "/packhouse/"):
            assert _call("GET", page, VIA_TUNNEL, cookie=field)[0] == 200, page
        assert _call("GET", "/admin/", VIA_TUNNEL, cookie=field)[0] == 303
        status, _, text = _call("GET", "/api/payments", VIA_TUNNEL, cookie=field)
        assert status == 401 and "PIN" in text
        assert _call("PUT", "/api/auth/pin", VIA_TUNNEL, cookie=field, body={"pin": "mine-now-123"})[0] == 401
        assert [d["label"] for d in pairing.paired_devices()] == ["Station 2 tablet"]

        # A code nobody used in time is nobody's.
        stale = pairing.new_pairing_code("field", "", now=0.0)
        assert pairing.redeem_pairing_code(stale, now=pairing.PAIRING_CODE_SECONDS + 1.0) is None


def test_a_dashboard_pairing_is_the_farm_managers_view_and_nothing_else():
    """The same guarded route list as the Tailscale dashboard-only file, both
    ways - but decided by the pairing, so it fails closed: this phone has the
    dashboard because the office gave it that, not because a line is missing
    from a file."""
    from security import _DASHBOARD_ONLY_ROUTES  # noqa: E402

    with _PairingSandbox(), _without_dev_loopback():
        manager = _signed("dashboard")
        assert _call("GET", "/admin/", VIA_TUNNEL, cookie=manager)[0] == 200
        for method, path in sorted(ADMIN_ONLY_ROUTES - _DASHBOARD_ONLY_ROUTES):
            concrete = path.replace("{", "").replace("}", "")
            status, _, text = _call(method, concrete, VIA_TUNNEL, cookie=manager)
            assert status == 403 and "dashboard-only" in text, (method, path, status)
        status, _, text = _call("GET", "/api/auth/state", VIA_TUNNEL, cookie=manager)
        assert '"role":"dashboard"' in text.replace(" ", "") and '"admin":false' in text.replace(" ", "")


def test_an_admin_link_makes_an_admin_and_only_an_admin_can_make_one():
    """The office person's phone is added by link, so they never learn the
    PIN. The link gives exactly what the PIN gives - full Admin, and no way
    to make an owner - and a field or dashboard device cannot ask for one."""
    import json  # noqa: E402
    import pairing  # noqa: E402

    with _PairingSandbox(), _without_dev_loopback():
        ask = {"role": "admin", "label": "Office phone"}
        for lesser in ("field", "dashboard"):
            assert _call("POST", "/api/auth/pairings", VIA_TUNNEL, body=ask, cookie=_signed(lesser))[0] in (401, 403)
        assert _call("POST", "/api/auth/pairings", VIA_TUNNEL, body=ask)[0] in (401, 403)

        status, _, text = _call("POST", "/api/auth/pairings", VIA_TUNNEL, body=ask, cookie=_signed("admin"))
        assert status == 200
        code = json.loads(text)["code"]
        office = _cookie_from(_call("POST", "/api/auth/pair", VIA_TUNNEL, body={"code": code})[1])
        assert pairing.paired_devices()[0]["role"] == "admin"
        assert _call("GET", "/admin/", VIA_TUNNEL, cookie=office)[0] == 200
        assert _call("GET", "/api/auth/devices", VIA_TUNNEL, cookie=office)[0] == 200
        # Still not the owner: it can neither change the PIN (and lock the
        # office out) nor make an owner. Nor can a device that typed the PIN.
        for admin in (office, _signed("admin")):
            status, _, text = _call("PUT", "/api/auth/pin", VIA_TUNNEL, cookie=admin, body={"pin": "mine-now-123"})
            assert status == 403 and "Only the owner" in text
        assert _call("PUT", "/api/auth/pin", VIA_TUNNEL, cookie=_signed("owner"), body={"pin": "owners-new-1"})[0] == 200
        assert _call("PUT", "/api/auth/pin", body={"pin": "from-tailscale"}, peer=("100.64.0.1", 54321))[0] == 200
        owner_ask = {"role": "owner", "label": "x"}
        assert _call("POST", "/api/auth/pairings", VIA_TUNNEL, body=owner_ask, cookie=office)[0] == 403
        # The link is spent: forwarded on, it pairs nobody else.
        assert _call("POST", "/api/auth/pair", VIA_TUNNEL, body={"code": code})[0] == 403


def test_only_an_owner_can_make_an_owner():
    """The owner's pairing opens Boord Owner and Boord Notes, which the admin
    PIN deliberately does not. So a device that merely knows the PIN must not
    be able to mint one in Settings, or to take the owner's away. Tailscale
    can: it has always opened both apps, so nothing is given away there."""
    import json  # noqa: E402
    import pairing  # noqa: E402

    office_on_tailscale = ("100.64.0.1", 54321)
    with _PairingSandbox(), _without_dev_loopback():
        admin = _signed("admin")
        ask = {"role": "owner", "label": "Andre's phone"}
        status, _, text = _call("POST", "/api/auth/pairings", VIA_TUNNEL, body=ask, cookie=admin)
        assert status == 403 and "Only the owner" in text
        assert '"can_pair_owner":false' in _call("GET", "/api/auth/state", VIA_TUNNEL, cookie=admin)[2].replace(" ", "")

        status, _, text = _call("POST", "/api/auth/pairings", body=ask, peer=office_on_tailscale)
        assert status == 200
        headers = _call("POST", "/api/auth/pair", VIA_TUNNEL, body={"code": json.loads(text)["code"]})[1]
        owner = _cookie_from(headers)

        # The owner is everything the admin is, from the internet...
        assert _call("GET", "/admin/", VIA_TUNNEL, cookie=owner)[0] == 200
        status, _, text = _call("GET", "/api/auth/devices", VIA_TUNNEL, cookie=owner)
        assert status == 200 and json.loads(text)[0]["role"] == "owner"
        # ...and can bring in the next owner without Tailscale.
        assert _call("POST", "/api/auth/pairings", VIA_TUNNEL, body=ask, cookie=owner)[0] == 200

        owner_id = pairing.paired_devices()[0]["id"]
        status, _, text = _call("DELETE", "/api/auth/devices/" + owner_id, VIA_TUNNEL, cookie=admin)
        assert status == 403 and "Only the owner" in text
        assert _call("GET", "/admin/", VIA_TUNNEL, cookie=owner)[0] == 200
        assert _call("DELETE", "/api/auth/devices/" + owner_id, VIA_TUNNEL, cookie=owner)[0] == 200
        assert _call("GET", "/admin/", VIA_TUNNEL, cookie=owner)[0] == 303


def test_a_cookie_is_believed_only_when_this_farm_signed_it():
    import time  # noqa: E402
    import device_auth, pairing  # noqa: E402

    with _PairingSandbox() as folder, _without_dev_loopback():
        good = _signed("admin")
        assert _call("GET", "/admin/", VIA_TUNNEL, cookie=good)[0] == 200
        name = device_auth.COOKIE_NAME + "="
        expired = name + device_auth.sign({"id": "x", "role": "admin", "exp": int(time.time()) - 1}, pairing._secret())
        other_farm = name + device_auth.sign({"id": "x", "role": "admin", "exp": int(time.time()) + 999}, b"y" * 40)
        promoted = name + _signed("admin").split("=", 1)[1].split(".")[0] + "." + _signed("field").split(".")[1]
        for label, bad in (("expired", expired), ("another farm's", other_farm), ("edited", promoted),
                           ("junk", name + "a.b"), ("empty", name)):
            assert _call("GET", "/admin/", VIA_TUNNEL, cookie=bad)[0] == 303, label

        # An emptied secret file must sign nothing: HMAC under "" is a
        # signature anybody can make for themselves.
        open(os.path.join(folder, device_auth.SECRET_FILE), "w").close()
        forged = name + device_auth.sign({"id": "x", "role": "admin", "exp": int(time.time()) + 999}, b"")
        assert _call("GET", "/admin/", VIA_TUNNEL, cookie=forged)[0] == 303


def test_a_lost_phone_is_removed_alone():
    import pairing  # noqa: E402

    with _PairingSandbox(), _without_dev_loopback():
        cookies = {}
        for label in ("Station 1", "Station 2"):
            code = pairing.new_pairing_code("field", label)
            cookies[label] = _cookie_from(_call("POST", "/api/auth/pair", VIA_TUNNEL, body={"code": code})[1])
        lost = next(d for d in pairing.paired_devices() if d["label"] == "Station 1")

        status, _, _ = _call("DELETE", "/api/auth/devices/" + lost["id"], cookie=_signed("admin"), headers=VIA_TUNNEL)
        assert status == 200
        assert _call("GET", "/field/", VIA_TUNNEL, cookie=cookies["Station 1"])[0] == 303
        assert _call("GET", "/field/", VIA_TUNNEL, cookie=cookies["Station 2"])[0] == 200
        assert [d["label"] for d in pairing.paired_devices()] == ["Station 2"]
        assert _call("DELETE", "/api/auth/devices/" + lost["id"], cookie=_signed("admin"), headers=VIA_TUNNEL)[0] == 404


def test_one_sign_in_covers_the_farms_whole_domain_and_is_renewed_in_use():
    """The Domain comes from a file the farm writes once, never from the Host
    header, and is carried signed so any app can renew it. A cookie a month
    old gets a full term again; a fresh one is left alone."""
    import time  # noqa: E402
    import device_auth, pairing  # noqa: E402

    with _PairingSandbox() as folder:
        assert "Domain" not in _call("POST", "/api/auth/pair", VIA_TUNNEL, body={
            "code": pairing.new_pairing_code("field", "")})[1]["set-cookie"]

        with open(os.path.join(folder, pairing.COOKIE_DOMAIN_FILE), "w") as f:
            f.write(".Bekfontein.example   # the farm's own domain\n")
        headers = _call("POST", "/api/auth/pair", dict(VIA_TUNNEL, host="evil.example"),
                        body={"code": pairing.new_pairing_code("field", "")})[1]
        assert "Domain=bekfontein.example" in headers["set-cookie"]

        fresh = _cookie_from(headers)
        assert "set-cookie" not in _call("GET", "/field/", VIA_TUNNEL, cookie=fresh)[1]
        ageing = _signed("field", dom="bekfontein.example")       # ten days left
        renewed = _call("GET", "/field/", VIA_TUNNEL, cookie=ageing)[1]["set-cookie"]
        assert "Domain=bekfontein.example" in renewed
        payload = device_auth.verify(renewed.split(";")[0].split("=", 1)[1])
        assert payload["id"] == "dev-field" and payload["exp"] > time.time() + 399 * 24 * 3600


# ---------------------------------------------------------------------------
# Planner arithmetic (backend/planner.py): weeks, seasons, the spread of a
# block's kg over its picking days, and the short-or-surplus balance. All
# plain numbers; the database and the sibling apps' files never come into it.
# ---------------------------------------------------------------------------

def test_planner_weeks_are_iso_mondays_and_the_season_label_holds_past_new_year():
    import planner  # noqa: E402
    from datetime import date  # noqa: E402

    assert planner.monday_of(date(2026, 10, 30)) == date(2026, 10, 26)   # a Friday
    assert planner.monday_of(date(2026, 10, 26)) == date(2026, 10, 26)   # already Monday
    # A season anchored on 1 October, labelled by the year it starts in: the
    # first week of January is still the 2026 season.
    assert planner.season_year_for(date(2027, 1, 3), 10, 1) == 2026
    assert planner.season_year_for(date(2026, 10, 1), 10, 1) == 2026
    assert planner.season_year_for(date(2026, 9, 30), 10, 1) == 2025
    start, end = planner.season_bounds(2026, 10, 1)
    assert (start, end) == (date(2026, 10, 1), date(2027, 9, 30))
    weeks = planner.season_weeks(2026, 10, 1)
    assert weeks[0] == date(2026, 9, 28) and all(w.weekday() == 0 for w in weeks)
    assert weeks[-1] <= end < weeks[-1] + __import__("datetime").timedelta(days=7)
    # 29 February in a non-leap year slides to 1 March rather than crashing.
    assert planner.season_bounds(2026, 2, 29)[0] == date(2026, 3, 1)


def test_planner_blocks_sort_naturally():
    import planner  # noqa: E402

    ids = ["10a", "7", "8b", "8a", "15", "10b"]
    assert sorted(ids, key=planner.block_sort_key) == ["7", "8a", "8b", "10a", "10b", "15"]
    # The reports sort by display name, whose number isn't at the start; a
    # name with no number goes last.
    names = ["Block 9", "Block 8b-EC", "Block 8a-EC", "Block 7", "Block 35", "Block 19b-Mauritius",
             "Block 19a-EC", "Spare", "Block 10b"]
    assert sorted(names, key=planner.block_sort_key) == [
        "Block 7", "Block 8a-EC", "Block 8b-EC", "Block 9", "Block 10b", "Block 19a-EC",
        "Block 19b-Mauritius", "Block 35", "Spare"]


def test_planner_packs_sort_prepac_then_by_carton_size():
    import planner  # noqa: E402

    names = ["2kg XL", "1kg L", "Rhino 4.5 kg XL", "Pre-pac", "1kg XXL", "Juice bin", "10kg bulk"]
    assert sorted(names, key=planner.pack_sort_key) == [
        "Pre-pac", "1kg L", "1kg XXL", "2kg XL", "Rhino 4.5 kg XL", "10kg bulk", "Juice bin"]


def test_planner_spread_rebalances_the_untouched_days():
    import planner  # noqa: E402

    # Three days, nothing typed: an equal share each.
    assert planner.spread(300, [0, 1, 2], {}) == {0: 100.0, 1: 100.0, 2: 100.0}
    # Tuesday typed at 150: Monday and Wednesday share the other 150.
    assert planner.spread(300, [0, 1, 2], {1: 150}) == {0: 75.0, 1: 150.0, 2: 75.0}
    # Typed figures beyond what is available leave the others at 0, never negative.
    assert planner.spread(100, [0, 1], {0: 120}) == {0: 120.0, 1: 0.0}
    # Every day typed: the total is simply their sum.
    assert planner.spread(100, [0, 1], {0: 40, 1: 70}) == {0: 40.0, 1: 70.0}
    # A typed figure for a day no longer ticked is ignored; days outside the week too.
    assert planner.spread(100, [3, 9], {0: 50}) == {3: 100.0}
    assert planner.spread(0, [], {}) == {}


def test_planner_figures_are_whole_numbers():
    """Kg, cartons, pallets and percentages all come out whole: the office
    plans in whole kg, and the screen, the sheet and the PDF agree."""
    import planner  # noqa: E402

    assert planner.spread(100, [0, 1, 2], {}) == {0: 33, 1: 33, 2: 33}
    view = _planner_view()
    view["blocks"][0]["ytd_kg"] = 100.4
    view["plan_deliveries"] = {"1": {"Pre-pac": 7}}    # 7 x 0.48 = 3.36 kg
    d = planner.derive(view)
    b17 = next(b for b in d["blocks"] if b["block_id"] == "17")
    assert b17["remaining_kg"] == 100 and b17["per_day"] == {"0": 50, "1": 50}
    toro = next(r for r in d["receivers"] if r["id"] == 1)
    assert toro["kg"] == 3 and d["delivery_kg"] == 3
    for value in (d["harvest_kg"], d["deliverable_kg"], d["balance_kg"], d["loss_pct"], *d["day_totals"]):
        assert float(value).is_integer(), value


def test_planner_percentages_and_loss_never_divide_by_nothing():
    import planner  # noqa: E402

    assert planner.pct(50, 200) == 25 and planner.pct(1, 3) == 33
    assert planner.pct(50, None) is None and planner.pct(50, 0) is None
    assert planner.loss_pct(1000, 850) == 15 and planner.loss_pct(1000, 834) == 17
    assert planner.loss_pct(0, 0) is None
    # A note loaded for last week's picking can make the share negative early on;
    # it is reported, not hidden.
    assert planner.loss_pct(100, 120) == -20.0


def _planner_view():
    return {
        "blocks": [
            {"block_id": "17", "estimate_kg": 200.0, "ytd_kg": 100.0, "last_week_kg": 40.0,
             "on": True, "available_kg": None, "days": [0, 1], "fixed": {}},
            {"block_id": "7", "estimate_kg": 500.0, "ytd_kg": 100.0, "last_week_kg": 0.0,
             "on": True, "available_kg": 200.0, "days": [0, 1, 2, 3], "fixed": {"0": 80}},
            {"block_id": "3", "estimate_kg": 300.0, "ytd_kg": 0.0, "last_week_kg": 0.0,
             "on": False, "available_kg": None, "days": [0], "fixed": {}},
            {"block_id": "9", "estimate_kg": None, "ytd_kg": 20.0, "last_week_kg": 20.0,
             "on": True, "available_kg": 50.0, "days": [4], "fixed": {}},
        ],
        "packs": [{"name": "Pre-pac", "carton_kg": 0.48, "cartons_per_pallet": 1000, "units_per_carton": 1},
                  {"name": "1kg XXL", "carton_kg": 1.1, "cartons_per_pallet": 0}],
        "receivers": [{"id": 1, "name": "Toro", "group": "eu"}, {"id": 2, "name": "AgriLink", "group": "usa"}],
        "plan_deliveries": {"1": {"Pre-pac": 500, "1kg XXL": 100}, "2": {"1kg XXL": 50}},
        "loss": {"season_pct": 15.0, "override_pct": None},
    }


def test_planner_derive_adds_up_the_week():
    import planner  # noqa: E402

    d = planner.derive(_planner_view())
    by_id = {b["block_id"]: b for b in d["blocks"]}
    # Block 17: nothing saved, so available defaults to what remains (200 - 100),
    # split over Monday and Tuesday.
    assert by_id["17"]["remaining_kg"] == 100.0 and by_id["17"]["remaining_pct"] == 50.0
    assert by_id["17"]["available_kg"] == 100.0 and by_id["17"]["per_day"] == {"0": 50.0, "1": 50.0}
    assert by_id["17"]["ytd_pct"] == 50.0 and by_id["17"]["last_week_pct"] == 20.0
    # Block 7: 200 available, Monday typed at 80, the other three share 120.
    assert by_id["7"]["per_day"] == {"0": 80.0, "1": 40.0, "2": 40.0, "3": 40.0}
    assert by_id["7"]["total_kg"] == 200.0 and by_id["7"]["available_pct"] == 50.0
    # Block 3 is off: no days, nothing in the totals. Block 9 has no estimate:
    # no remaining or percentages, but its typed 50 kg still counts.
    assert by_id["3"]["per_day"] == {} and by_id["3"]["total_kg"] == 0
    assert by_id["9"]["remaining_kg"] is None and by_id["9"]["ytd_pct"] is None
    assert by_id["9"]["per_day"] == {"4": 50.0}
    assert d["harvest_kg"] == 350.0
    assert d["day_totals"] == [130.0, 90.0, 40.0, 40.0, 50.0, 0.0, 0.0]
    # Deliveries: cartons x carton kg; pallets counted whole and rounded up:
    # 500 of a 1000-carton pack is one pallet on the truck, a receiver with
    # no cartons of it has none. 1kg XXL has no cartons per pallet typed, so
    # it takes as many 1.1 kg cartons as make ~1000 kg (909): 100 is a pallet.
    toro = next(r for r in d["receivers"] if r["id"] == 1)
    assert toro["cartons"] == 600 and toro["kg"] == 350.0
    assert toro["cells"]["Pre-pac"]["pallets"] == 1 and toro["cells"]["1kg XXL"]["pallets"] == 1
    agrilink = next(r for r in d["receivers"] if r["id"] == 2)
    assert agrilink["cells"]["Pre-pac"]["pallets"] == 0 and agrilink["pallets"] == 1
    assert d["delivery_cartons"] == 650 and d["delivery_kg"] == 405.0 and d["delivery_pallets"] == 3
    assert planner.cartons_per_pallet({"carton_kg": 1.1}) == 909
    assert planner.cartons_per_pallet({"carton_kg": 0.48, "units_per_carton": 4}) == 521
    assert planner.cartons_per_pallet({"carton_kg": 4.5, "cartons_per_pallet": 240}) == 240
    assert planner.cartons_per_pallet({"carton_kg": 0}) == 0
    assert d["pack_totals"]["1kg XXL"]["cartons"] == 150
    # 15% loss on 350 kg picked leaves 298 kg (whole kg, 297.5 rounded) to
    # deliver against 405 kg planned: short.
    assert d["loss_pct"] == 15 and d["deliverable_kg"] == 298
    assert d["balance_kg"] == -107


def test_planner_pallets_are_whole_and_rounded_up():
    import planner  # noqa: E402

    view = _planner_view()
    view["packs"] = [{"name": "Pre-pac", "carton_kg": 0.48, "cartons_per_pallet": 1500, "units_per_carton": 1}]
    view["plan_deliveries"] = {"1": {"Pre-pac": 20}, "2": {"Pre-pac": 3001}}
    d = planner.derive(view)
    by_id = {r["id"]: r for r in d["receivers"]}
    assert by_id[1]["pallets"] == 1      # 20 cartons: a pallet all the same
    assert by_id[2]["pallets"] == 3      # 3001: two full and one with a carton on it
    assert d["pack_totals"]["Pre-pac"]["pallets"] == 4 and d["delivery_pallets"] == 4


def test_planner_prepac_cartons_hold_four_punnets():
    """Packhouse counts Pre-pac in punnets (its carton_kg, 0.48, is the
    punnet); the office plans in cartons of four. Kg follows the punnets,
    pallets the cartons, and Packhouse's delivered counts read back as
    cartons."""
    import planner  # noqa: E402
    from routers.planner import default_units_per_carton  # noqa: E402

    view = _planner_view()
    view["packs"] = [{"name": "Pre-pac", "carton_kg": 0.48, "cartons_per_pallet": 300, "units_per_carton": 4}]
    view["plan_deliveries"] = {"1": {"Pre-pac": 500}}
    d = planner.derive(view)
    toro = next(r for r in d["receivers"] if r["id"] == 1)
    assert toro["cells"]["Pre-pac"] == {"cartons": 500, "units": 2000, "kg": 960.0, "pallets": 2,
                                        "po": None, "from_po": False}
    assert d["delivery_kg"] == 960.0 and d["delivery_cartons"] == 500
    assert planner.units_to_cartons(2000, 4) == 500 and planner.units_to_cartons(10, 4) == 2
    assert planner.units_to_cartons(17, 1) == 17
    assert default_units_per_carton("Pre-pac") == 4 and default_units_per_carton("Prepac 0.48") == 4
    assert default_units_per_carton("1kg XXL") == 1


def test_planner_typed_loss_overrides_the_season_share():
    import planner  # noqa: E402

    view = _planner_view()
    view["loss"] = {"season_pct": 15.0, "override_pct": 0.0}
    d = planner.derive(view)
    assert d["loss_pct"] == 0.0 and d["deliverable_kg"] == 350.0 and d["balance_kg"] == -55.0
    view["loss"] = {"season_pct": None, "override_pct": None}
    assert planner.derive(view)["loss_pct"] == 0.0


def test_planner_tables_are_built_from_the_same_derived_figures():
    """The sheet and the PDF draw the rows these two functions return, so a
    block that is off stays out of both, and the totals row is the derived
    week - not a second sum done in the export."""
    import planner  # noqa: E402
    from routers.planner import _delivery_rows, _grand_rows, _harvest_rows  # noqa: E402

    view = _planner_view()
    for b in view["blocks"]:
        b.setdefault("name", "Block " + b["block_id"])
        b.setdefault("actual", [0.0] * 7)
    view["delivered"] = {"1": {"Pre-pac": {"ytd": 2000, "last_week": 300}}}
    view["derived"] = planner.derive(view)
    headers, rows, total = _harvest_rows(view)
    assert len(headers) == len(total) == 17 and all(len(r) == 17 for r in rows)
    assert [r[0] for r in rows] == ["Block 17", "Block 7", "Block 9"]
    assert total[-1] == 350.0 and total[9:16] == [130.0, 90.0, 40.0, 40.0, 50.0, 0.0, 0.0]
    headers, rows, total = _delivery_rows(view)
    # The receiver's totals come right after its name, then the packs.
    assert headers[2:8] == ["Cartons", "Kg", "Pallets", "Pre-pac YTD", "Pre-pac last wk", "Pre-pac this wk"]
    toro = next(r for r in rows if r[1] == "Toro")
    assert toro[2:5] == [600, 350.0, 2] and toro[5:8] == [2000, 300, 500]
    assert total[2:5] == [650, 405.0, 3]   # 1kg XXL at ~1000 kg a pallet
    grand = dict((label.split(" (")[0], value) for label, value in _grand_rows(view))
    assert grand["Short kg"] == 107 and grand["Deliverable kg"] == 298
    # The PDF's compact tables: block, the days and the total, blocks with
    # nothing planned left out; this week's cartons only; no loss source.
    headers, rows, total = _harvest_rows(view, compact=True)
    assert headers == ["Block", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun", "Total kg"]
    assert [r[0] for r in rows] == ["Block 17", "Block 7", "Block 9"] and total[-1] == 350
    view["blocks"][0]["days"] = []          # block 17 planned for no day: off the PDF, still on the sheet
    view["derived"] = planner.derive(view)
    assert [r[0] for r in _harvest_rows(view, compact=True)[1]] == ["Block 7", "Block 9"]
    assert [r[0] for r in _harvest_rows(view)[1]] == ["Block 17", "Block 7", "Block 9"]
    headers, rows, total = _delivery_rows(view, compact=True)
    assert headers == ["Market", "Receiver", "Cartons", "Kg", "Pallets", "Pre-pac", "1kg XXL"]
    assert next(r for r in rows if r[1] == "Toro")[2:] == [600, 350, 2, 500, 100] and total[2:] == [650, 405, 3, 500, 150]
    assert [label for label, _ in _grand_rows(view, compact=True)][1] == "Juice and loss %"
    # A receiver unticked for the week counts for nothing and leaves both exports.
    next(r for r in view["receivers"] if r["name"] == "Toro")["on"] = False
    view["derived"] = planner.derive(view)
    for compact in (False, True):
        assert "Toro" not in [r[1] for r in _delivery_rows(view, compact)[1]]
    assert view["derived"]["delivery_cartons"] == 50


def test_planner_preorders_fill_what_was_not_typed():
    """A pre-order fills its receiver's cartons for the week until the
    office types over it (0 included); the PDF says which is which."""
    import planner  # noqa: E402
    from routers.planner import _delivery_rows  # noqa: E402

    view = _planner_view()
    view["plan_deliveries"] = {}
    view["preorders"] = {"1": {"Pre-pac": {"cartons": 720, "targets": [{"name": "Sweet Seasons", "cartons": 720, "day": "2026-11-16"}]}},
                         "2": {"Pre-pac": {"cartons": 300, "targets": [{"name": "Solfruit", "cartons": 300, "day": "2026-11-17"}]}}}
    view["derived"] = d = planner.derive(view)
    cell = next(r for r in d["receivers"] if r["id"] == 1)["cells"]["Pre-pac"]
    assert cell["cartons"] == 720 and cell["from_po"] and cell["po"] == 720
    pdf_cells = lambda: [str(v) for row in _delivery_rows(view, compact=True)[1] for v in row]  # noqa: E731
    assert "720 PO" in pdf_cells()
    view["plan_deliveries"] = {"1": {"Pre-pac": 900}, "2": {"Pre-pac": 0}}
    view["derived"] = d = planner.derive(view)
    cells = {r["id"]: r["cells"]["Pre-pac"] for r in d["receivers"]}
    assert cells[1]["cartons"] == 900 and not cells[1]["from_po"]
    assert cells[2]["cartons"] == 0 and not cells[2]["from_po"]
    assert "900 (PO 720)" in pdf_cells() and "0 (PO 300)" in pdf_cells()
    # A receiver whose market field doesn't say USA is still grouped USA by its name.
    from routers.planner import receiver_group  # noqa: E402
    assert receiver_group({"name": "Agrilink USA Sea", "market": "Sea"}) == "usa"
    assert receiver_group({"name": "Agrilink", "market": "EU Air"}) == "eu"
    assert receiver_group({"name": "Boeretrust", "market": "Tshwane Mark"}) == "local"


def test_the_updater_starts_the_new_file_after_the_checkout():
    """cmd reads a batch file off the disk as it runs, so once the checkout has
    replaced the updater it must start the new file from the top, as the last
    thing in that block: anything after it would be read at a stale byte of
    the new file (Kudde v0.12 ended "failed" that way, the server never
    restarted). And pip runs through the venv's python, because Scripts\\pip.exe
    is blocked on the farm PC."""
    with open(os.path.join(BACKEND_DIR, "..", "update_server.bat"), encoding="utf-8") as fh:
        text = fh.read()
    assert re.search(r'git checkout --force "!NEWTAG!"\n.*?\n    "%~f0" %\* --checked-out\n\)\n', text, re.S)
    assert '"%%~A"=="--checked-out"' in text, "a second time round must stop"
    assert not re.search(r"^pip install", text, re.M)


def main():
    print("Boord self-test")
    print("=" * 60)

    section("Schema migrations")
    for fn in (test_migrations_build_what_the_models_describe,
               test_a_database_from_before_migrations_is_caught_up_and_stamped,
               test_the_catch_up_lands_exactly_on_the_baseline,
               test_migrating_an_up_to_date_database_changes_nothing,
               test_baseline_is_still_the_root_revision,
               test_pre_migration_snapshot_is_a_faithful_full_copy,
               test_this_server_is_at_the_newest_revision,
               test_this_server_matches_the_models,
               test_a_locked_database_refuses_to_migrate):
        check(fn.__name__, fn)

    section("Version")
    for fn in (test_the_version_regex_still_matches_the_constant,
               test_the_declared_version_matches_the_checked_out_tag,
               test_version_info_survives_without_git,
               test_the_reported_alembic_head_is_the_real_head,
               test_the_updater_starts_the_new_file_after_the_checkout):
        check(fn.__name__, fn)

    section("Master data imports")
    for fn in (test_replacing_all_blocks_with_an_empty_file_is_refused,
               test_importing_blocks_without_a_supplier_column_keeps_the_supplier):
        check(fn.__name__, fn)

    section("Deleted crates")
    for fn in (test_a_deleted_crate_stays_deleted,
               test_the_empty_slip_cleanup_only_takes_emptied_slips,
               test_a_slip_sends_fewer_crates_than_were_picked_and_shows_its_blocks):
        check(fn.__name__, fn)

    section("Receiving and wages")
    for fn in (test_a_replayed_dispatch_cannot_undo_receiving,
               test_a_received_slip_is_corrected_whole_and_a_replay_keeps_it,
               test_rerunning_wages_takes_back_what_a_correction_took_away,
               test_a_zero_wage_rate_is_refused):
        check(fn.__name__, fn)

    section("Markets & Transport")
    for fn in (test_a_market_statement_sums_to_what_the_market_paid,
               test_the_delivery_notes_report_shows_each_pack_and_its_size,
               test_an_emailed_market_invoice_is_read_checked_and_added_up,
               test_onderbergs_juice_advice_is_one_invoice_per_load,
               test_a_boere_trust_account_sale_is_read_and_added_up,
               test_one_bad_email_does_not_stop_the_inbox,
               test_the_daily_sales_report_is_read_note_by_note,
               test_boere_trust_sales_details_fill_the_note_and_keep_sold_out_packs,
               test_the_daily_sales_report_fills_the_markets_tab_until_the_invoice):
        check(fn.__name__, fn)

    section("Backups")
    for fn in (test_no_destination_configured_is_not_a_failure,
               test_a_missing_destination_never_raises,
               test_the_offsite_copy_is_byte_identical,
               test_a_destination_inside_the_repo_is_refused):
        check(fn.__name__, fn)

    section("Frontend app shell")
    for fn in (test_every_shell_file_a_worker_lists_actually_exists,
               test_the_shell_refreshes_all_or_nothing,
               test_every_screen_starts_through_the_boot_guard,
               test_the_boot_guard_is_actually_in_the_shared_library):
        check(fn.__name__, fn)

    section("Admin access")
    for fn in (test_every_admin_only_endpoint_is_still_guarded,
               test_nothing_new_slipped_behind_the_admin_guard,
               test_the_farm_wifi_cannot_reach_the_admin_app,
               test_a_forged_host_header_is_not_enough,
               test_the_tailnet_can_reach_it,
               test_loopback_alone_is_not_the_admin_any_more,
               test_loopback_carrying_a_tailnet_host_still_gets_in,
               test_the_dev_escape_hatch_is_opt_in_and_off_by_default,
               test_a_request_with_no_peer_is_not_the_admin,
               test_a_dashboard_only_device_gets_the_dashboard_and_nothing_else,
               test_the_dashboard_only_list_restricts_nobody_else):
        check(fn.__name__, fn)

    section("Paired devices")
    for fn in (test_the_internet_gets_nothing_without_a_pairing,
               test_the_farm_wifi_is_exactly_as_it_was,
               test_the_tunnel_is_not_a_way_round_the_tailscale_check,
               test_the_admin_pin_signs_a_device_in_once,
               test_wrong_pins_shut_the_door_for_everybody_for_a_while,
               test_a_field_pairing_opens_field_and_pack_house_and_never_admin,
               test_an_admin_link_makes_an_admin_and_only_an_admin_can_make_one,
               test_a_dashboard_pairing_is_the_farm_managers_view_and_nothing_else,
               test_only_an_owner_can_make_an_owner,
               test_a_cookie_is_believed_only_when_this_farm_signed_it,
               test_a_lost_phone_is_removed_alone,
               test_one_sign_in_covers_the_farms_whole_domain_and_is_renewed_in_use):
        check(fn.__name__, fn)

    section("Planner")
    for fn in (test_planner_weeks_are_iso_mondays_and_the_season_label_holds_past_new_year,
               test_planner_blocks_sort_naturally,
               test_planner_spread_rebalances_the_untouched_days,
               test_planner_figures_are_whole_numbers,
               test_planner_percentages_and_loss_never_divide_by_nothing,
               test_planner_derive_adds_up_the_week,
               test_planner_pallets_are_whole_and_rounded_up,
               test_planner_prepac_cartons_hold_four_punnets,
               test_planner_typed_loss_overrides_the_season_share,
               test_planner_tables_are_built_from_the_same_derived_figures,
               test_planner_preorders_fill_what_was_not_typed):
        check(fn.__name__, fn)

    section("Setup state")
    for fn in (test_setup_not_required_on_a_configured_farm,
               test_setup_state_reports_every_step,
               test_setup_state_writes_nothing):
        check(fn.__name__, fn)

    print("\n" + "=" * 60)
    if _skipped:
        print(f"SKIPPED: {len(_skipped)}")
        for name, why in _skipped:
            print(f"  - {name}: {why}")
    if _failed:
        print(f"FAILED: {len(_failed)} of {_passed + len(_failed)} checks")
        for name, exc in _failed:
            print(f"  - {name}: {type(exc).__name__}: {exc}")
        return 1
    print(f"PASSED: all {_passed} checks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
