"""Transactional SQLite migrations, applied in order and recorded in `core_schema_version`.

source_history_v2: shared activity history -> source tables (desktop, browser, file, media).
context_flow_v3:   segments may exist without a context (unassigned) and carry what the context
                   pipeline needs (anchor, centroid, assignment); activity rows no longer repeat the
                   segment's context through a composite foreign key; contexts get a status and a
                   name source.
"""
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import Column, Engine, MetaData, Table, inspect, select, text
from sqlalchemy.dialects import sqlite
from sqlalchemy.schema import CreateIndex, CreateTable

REVISION = "source_history_v2"
CONTEXT_FLOW_REVISION = "context_flow_v3"
# Rebuilt by context_flow_v3; SQLite cannot drop a constraint or a NOT NULL in place.
CONTEXT_FLOW_TABLES = ("contexts", "segments", "desktop_activities", "file_events", "browser_captures")


def _time(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


RUNTIME_REVISION = "file_links_and_review_v4"
REMINDERS_REVISION = "reminders_v5"
INSIGHTS_REVISION = "insights_v6"
FULLTEXT_REVISION = "fulltext_v7"
FILES_OUT_REVISION = "files_out_of_contexts_v8"
CHUNK_TEXTS_REVISION = "chunk_texts_v9"
REMINDERS_SOURCES_REVISION = "reminders_sources_v10"
REMINDERS_TABLES = ("reminders", "reminder_suggestions")
FOLDER_TABLES = ("folder_files", "virtualfolderfiles", "virtual_folder_files",
                 "folders", "virtualfolders", "virtual_folders")


def _backup(engine: Engine) -> None:
    # Use SQLite backup, including committed WAL pages. Fail closed on any error.
    with engine.connect() as conn:
        tables = set(inspect(conn).get_table_names())
        if not tables or (not tables.intersection(FOLDER_TABLES) and "core_schema_version" in tables
                and conn.exec_driver_sql("SELECT 1 FROM core_schema_version WHERE revision=?",
                                         (CONTEXT_FLOW_REVISION,)).first()):
            return
        path = conn.exec_driver_sql("PRAGMA database_list").first()[2]
        if not path:  # ephemeral SQLite
            return
        dest = Path(f"{path}.before-v4-{uuid4().hex}.db")
        dest.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(dest)) as backup:
            conn.connection.driver_connection.backup(backup)
            if backup.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RuntimeError(f"Invalid database backup {dest}")


def migrate(engine: Engine) -> None:
    from .main import Base
    if engine.dialect.name != "sqlite":
        raise ValueError("The database migration currently supports SQLite only")
    _backup(engine)
    _remove_retired_tables(engine)
    _migrate_source_history(engine)
    _migrate_context_flow(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        if not conn.exec_driver_sql("SELECT 1 FROM core_schema_version WHERE revision=?", (RUNTIME_REVISION,)).first():
            Base.metadata.create_all(conn)
            columns = {col["name"] for col in inspect(conn).get_columns("links")}
            for name, kind in {"decision": "TEXT NOT NULL DEFAULT 'accepted'", "explanation": "TEXT",
                               "source_hash": "TEXT", "target_hash": "TEXT", "source_chunk": "INTEGER",
                               "target_chunk": "INTEGER"}.items():
                if name not in columns:
                    conn.exec_driver_sql(f'ALTER TABLE links ADD COLUMN "{name}" {kind}')
            for table in FOLDER_TABLES:
                conn.exec_driver_sql(f'DROP TABLE IF EXISTS "{table}"')
            if conn.exec_driver_sql("PRAGMA foreign_key_check").first():
                raise RuntimeError("Broken references during runtime migration")
            conn.exec_driver_sql("INSERT INTO core_schema_version VALUES (?)", (RUNTIME_REVISION,))
    _migrate_reminders(engine)
    _migrate_insights(engine)
    _migrate_fulltext(engine)
    _migrate_files_out_of_contexts(engine)
    _migrate_chunk_texts(engine)
    _migrate_reminders_sources(engine)
    _migrate_ownership(engine)
    Base.metadata.create_all(engine, tables=[Base.metadata.tables[t] for t in ("conversations", "messages")])
    revision = "goal_review_v12"
    with engine.connect() as conn:
        if conn.exec_driver_sql("SELECT 1 FROM core_schema_version WHERE revision=?", (revision,)).first():
            return
        tables = [name for name in CONTEXT_FLOW_TABLES[1:] if "'model'" not in conn.exec_driver_sql(
            "SELECT sql FROM sqlite_master WHERE name=?", (name,)).scalar_one()]
    if tables:
        _copy_database(engine, "before-goal-review")
    _rebuild_schema(engine, revision, tables)


def _migrate_ownership(engine: Engine) -> None:
    revision = "link_ownership_v11"
    with engine.connect() as conn:
        schema = inspect(conn)
        rebuild = [name for name in ("files", "contexts")
                   if any(col["name"] == "project_id" for col in schema.get_columns(name))]
        legacy = schema.has_table("projects") or rebuild or not any(
            col["name"] == "created_by" for col in schema.get_columns("links"))
        if not legacy and conn.exec_driver_sql(
                "SELECT 1 FROM core_schema_version WHERE revision=?", (revision,)).first():
            return
    if legacy:
        _copy_database(engine, "before-link-ownership")
    _rebuild_schema(engine, revision, rebuild, ownership=True)


def _remove_retired_tables(engine: Engine) -> None:
    """Remove retired activity-vector and recap storage, without touching source history.

    This is idempotent so opening an older database cannot recreate the retired tables.
    No additional schema revision is required for the optional legacy tables.
    """
    retired = ("evidence", "descriptions", "recaps")
    with engine.connect() as conn:
        present = set(inspect(conn).get_table_names()).intersection(retired)
    if present:
        _copy_database(engine, "before-legacy-cleanup")
    with engine.begin() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        for table in retired:
            conn.exec_driver_sql(f'DROP TABLE IF EXISTS "{table}"')
        if "runtime_state" in inspect(conn).get_table_names():
            conn.exec_driver_sql("DELETE FROM runtime_state WHERE key = 'recaps'")
        if conn.exec_driver_sql("PRAGMA foreign_key_check").first():
            raise RuntimeError("Broken references during legacy cleanup")


def _migrate_reminders(engine: Engine) -> None:
    """Additive reminders_v5 migration: adds `reminders` and `reminder_suggestions`."""
    from .main import Base

    with engine.begin() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        if conn.exec_driver_sql("SELECT 1 FROM core_schema_version WHERE revision=?", (REMINDERS_REVISION,)).first():
            return
        Base.metadata.create_all(conn)
        if conn.exec_driver_sql("PRAGMA foreign_key_check").first():
            raise RuntimeError("Broken references during reminders migration")
        conn.exec_driver_sql("INSERT INTO core_schema_version VALUES (?)", (REMINDERS_REVISION,))


def _migrate_insights(engine: Engine) -> None:
    """Additive insights_v6 migration: adds `summaries` and `insights`."""
    from .main import Base

    with engine.begin() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        if conn.exec_driver_sql("SELECT 1 FROM core_schema_version WHERE revision=?", (INSIGHTS_REVISION,)).first():
            return
        Base.metadata.create_all(conn)
        if conn.exec_driver_sql("PRAGMA foreign_key_check").first():
            raise RuntimeError("Broken references during insights migration")
        conn.exec_driver_sql("INSERT INTO core_schema_version VALUES (?)", (INSIGHTS_REVISION,))


def _migrate_fulltext(engine: Engine) -> None:
    """fulltext_v7: contentless FTS5 tables for keyword search (backend/embedding/fulltext.py).
    Where SQLite is older than 3.43 nothing is created or recorded, so a later SQLite adds them."""
    from backend.embedding import fulltext

    if not fulltext.AVAILABLE:
        return
    with engine.begin() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        if conn.exec_driver_sql("SELECT 1 FROM core_schema_version WHERE revision=?", (FULLTEXT_REVISION,)).first():
            return
        fulltext.create(conn)
        conn.exec_driver_sql("INSERT INTO core_schema_version VALUES (?)", (FULLTEXT_REVISION,))


def _copy_database(engine: Engine, tag: str) -> None:
    """A checked copy next to the database (SQLite backup API, committed WAL pages included)."""
    with engine.connect() as conn:
        path = conn.exec_driver_sql("PRAGMA database_list").first()[2]
        if not path:  # ephemeral SQLite
            return
        dest = Path(f"{path}.{tag}-{uuid4().hex}.db")
        dest.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(dest)) as backup:
            conn.connection.driver_connection.backup(backup)
            if backup.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RuntimeError(f"Invalid database backup {dest}")


def _migrate_files_out_of_contexts(engine: Engine) -> None:
    """files_out_of_contexts_v8: file events (the watcher indexing, moving, deleting files) leave
    segments and contexts and become noise, as new ones do (backend/context/items.py). Segments
    made of file events only are removed with their summaries; mixed segments stay. Contexts left
    without segments are removed by the next pipeline run if provisional. A copy is kept first."""
    with engine.connect() as conn:
        if conn.exec_driver_sql("SELECT 1 FROM core_schema_version WHERE revision=?", (FILES_OUT_REVISION,)).first():
            return
        changes = conn.exec_driver_sql(
            "SELECT 1 FROM file_events WHERE segment_id IS NOT NULL OR context_id IS NOT NULL LIMIT 1").first()
    if changes:
        _copy_database(engine, "before-files-out")
    with engine.begin() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        if conn.exec_driver_sql("SELECT 1 FROM core_schema_version WHERE revision=?", (FILES_OUT_REVISION,)).first():
            return
        only_files = [row[0] for row in conn.exec_driver_sql(
            "SELECT s.id FROM segments s WHERE EXISTS (SELECT 1 FROM file_events f WHERE f.segment_id = s.id) "
            "AND NOT EXISTS (SELECT 1 FROM desktop_activities d WHERE d.segment_id = s.id) "
            "AND NOT EXISTS (SELECT 1 FROM browser_captures b WHERE b.segment_id = s.id)")]
        conn.exec_driver_sql(
            "UPDATE file_events SET segment_id = NULL, context_id = NULL, assignment_status = 'unassigned', "
            "assignment_method = NULL, assignment_reason = 'noise: file event', assignment_model = NULL, "
            "assignment_error = NULL, assignment_revision = assignment_revision + 1 "
            "WHERE assignment_method IS NULL OR assignment_method != 'user'")
        for segment_id in only_files:
            user_owned = conn.exec_driver_sql(
                "SELECT 1 FROM segments WHERE id=? AND assignment_method='user' "
                "UNION SELECT 1 FROM file_events WHERE segment_id=? AND assignment_method='user' LIMIT 1",
                (segment_id, segment_id)).first()
            if user_owned:
                continue
            conn.exec_driver_sql("UPDATE media_spans SET segment_id = NULL WHERE segment_id = ?", (segment_id,))
            conn.exec_driver_sql("DELETE FROM summaries WHERE scope = 'segment' AND ref_id = ?", (segment_id,))
            conn.exec_driver_sql("DELETE FROM segments WHERE id = ?", (segment_id,))
        if conn.exec_driver_sql("PRAGMA foreign_key_check").first():
            raise RuntimeError("Broken references while taking file events out of contexts")
        conn.exec_driver_sql("INSERT INTO core_schema_version VALUES (?)", (FILES_OUT_REVISION,))


def _migrate_chunk_texts(engine: Engine) -> None:
    """chunk_texts_v9: chunk text kept with the index, so search no longer re-reads (and re-OCRs) files
    (backend/embedding/fulltext.py). Filled for indexed files by the backfill when watching starts."""
    from backend.embedding import fulltext

    with engine.begin() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        if conn.exec_driver_sql("SELECT 1 FROM core_schema_version WHERE revision=?", (CHUNK_TEXTS_REVISION,)).first():
            return
        conn.exec_driver_sql(fulltext.CREATE_TEXTS)
        conn.exec_driver_sql("INSERT INTO core_schema_version VALUES (?)", (CHUNK_TEXTS_REVISION,))


def _migrate_reminders_sources(engine: Engine) -> None:
    """reminders_sources_v10: rebuild `reminders` and `reminder_suggestions` so `source_kind`
    CHECK constraints allow 'calendar' and 'course', preserving every existing row and FK."""
    from .main import Base

    with engine.connect() as conn:
        if conn.exec_driver_sql(
            "SELECT 1 FROM core_schema_version WHERE revision=?", (REMINDERS_SOURCES_REVISION,),
        ).first():
            return
        table_sql = {
            name: sql or ""
            for name, sql in conn.exec_driver_sql(
                "SELECT name, sql FROM sqlite_master WHERE type='table' AND name IN ('reminders','reminder_suggestions')"
            )
        }
        has_rows = any(
            conn.exec_driver_sql(f'SELECT 1 FROM "{name}" LIMIT 1').first() is not None
            for name in table_sql
        )
        needs_backup = bool(table_sql) and (
            has_rows or any("'calendar'" not in sql or "'course'" not in sql for sql in table_sql.values())
        )
    if needs_backup:
        _copy_database(engine, "before-reminder-sources")

    raw = engine.raw_connection()
    connection = raw.driver_connection
    previous = connection.isolation_level
    # Disable foreign keys while rebuilding `reminders` so dropping it does not trigger
    # ON DELETE SET NULL on `reminder_suggestions.reminder_id`.
    connection.isolation_level = None
    try:
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute("BEGIN IMMEDIATE")
        try:
            applied = connection.execute(
                "SELECT 1 FROM core_schema_version WHERE revision=?", (REMINDERS_SOURCES_REVISION,),
            ).fetchone()
            if not applied:
                for name in REMINDERS_TABLES:
                    _rebuild(connection, Base.metadata.tables[name], revision=REMINDERS_SOURCES_REVISION)
                broken = connection.execute("PRAGMA foreign_key_check").fetchall()
                if broken:
                    raise RuntimeError(f"{REMINDERS_SOURCES_REVISION} would leave broken references: {broken[:5]}")
                connection.execute(
                    "INSERT INTO core_schema_version(revision) VALUES (?)", (REMINDERS_SOURCES_REVISION,),
                )
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise
    finally:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.isolation_level = previous
        raw.close()


def _migrate_source_history(engine: Engine) -> None:
    from .main import Base, BrowserCaptureRecord, DesktopActivity, FileEvent, MediaSpanRecord, Segment

    if engine.dialect.name != "sqlite":
        raise ValueError("The database migration currently supports SQLite only")
    with engine.begin() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS core_schema_version (revision TEXT PRIMARY KEY)")
        if conn.execute(text("SELECT 1 FROM core_schema_version WHERE revision=:revision"), {"revision": REVISION}).first():
            return
        tables = set(inspect(conn).get_table_names())
        archived: list[str] = []
        for old in ("activities", "browser_receipts", "focus_spans", "media_spans", "file_events", "segments"):
            if old not in tables:
                continue
            archive = "legacy_" + old
            if archive in tables:
                raise RuntimeError(f"{archive} already exists; refusing to overwrite history")
            conn.exec_driver_sql(f'ALTER TABLE "{old}" RENAME TO "{archive}"')
            archived.append(archive)
            # Historical identifiers must not retain live foreign keys that block deletion.
            original = Table(archive, MetaData(), autoload_with=conn)
            detached = Table(archive + "_copy", MetaData(), *(Column(column.name, column.type,
                             primary_key=column.primary_key, nullable=column.nullable) for column in original.columns))
            detached.create(conn)
            columns = ",".join('"' + column.name.replace('"', '""') + '"' for column in original.columns)
            conn.exec_driver_sql(f'INSERT INTO "{detached.name}" ({columns}) SELECT {columns} FROM "{archive}"')
            conn.exec_driver_sql(f'DROP TABLE "{archive}"')
            conn.exec_driver_sql(f'ALTER TABLE "{detached.name}" RENAME TO "{archive}"')

        Base.metadata.create_all(conn)
        for table, additions in {
            "files": {"index_status": "VARCHAR NOT NULL DEFAULT 'pending'", "last_error": "VARCHAR"},
            "chunks": {"page": "INTEGER", "heading": "VARCHAR", "section_index": "INTEGER", "start_char": "INTEGER", "end_char": "INTEGER"},
        }.items():
            columns = {c["name"] for c in inspect(conn).get_columns(table)}
            for name, definition in additions.items():
                if name not in columns:
                    conn.exec_driver_sql(f'ALTER TABLE "{table}" ADD COLUMN "{name}" {definition}')

        def rows(table: str) -> list[dict[str, Any]]:
            if table not in archived:
                return []
            return [dict(row) for row in conn.execute(select(Table(table, MetaData(), autoload_with=conn))).mappings()]

        valid_files = set(conn.execute(text("SELECT id FROM files")).scalars())
        valid_contexts = set(conn.execute(text("SELECT id FROM contexts")).scalars())
        segments = {}
        for row in rows("legacy_segments"):
            if row["context_id"] not in valid_contexts:
                raise RuntimeError("A legacy segment references a missing context")
            segments[row["id"]] = row["context_id"]
            conn.execute(Segment.__table__.insert().values(
                id=row["id"], context_id=row["context_id"], started_at=_time(row["started_at"]),
                ended_at=_time(row.get("ended_at")), status=row.get("status") or ("closed" if row.get("ended_at") else "active"),
                summary=row.get("summary"), decisions=row.get("decisions") or [], unfinished_work=row.get("unfinished_work") or []))

        def assignment(row: dict[str, Any]) -> dict[str, Any]:
            segment_id = row.get("segment_id")
            context_id = row.get("context_id")
            if segment_id in segments:
                if context_id is not None and context_id != segments[segment_id]:
                    segment_id = None
                else:
                    context_id = segments[segment_id]
            else:
                segment_id = None
            if context_id not in valid_contexts:
                context_id = None
                segment_id = None
            status = row.get("classification_status", "pending")
            return dict(context_id=context_id, segment_id=segment_id,
                        assignment_status=("assigned" if context_id is not None else "unassigned") if status == "classified" else ("error" if status == "failed" else "pending"),
                        assignment_reason="legacy_unassigned" if status == "classified" and context_id is None else None,
                        assignment_scores=row.get("classification_scores") or [],
                        assignment_error=row.get("classification_error"),
                        assignment_method="classifier" if status == "classified" else None)

        legacy = rows("legacy_activities")
        resources = {r["id"]: dict(r) for r in conn.execute(select(Base.metadata.tables["browser_resources"])).mappings()}
        browser_history: dict[str, dict[str, Any]] = {}
        for row in legacy:
            record = row.get("data") or {}
            payload = record.get("payload", record)
            source = row.get("source") or record.get("source") or ("browser" if row.get("browser_resource_id") else "desktop")
            capture_id = row.get("capture_id") or record.get("id") or str(uuid4())
            if source == "browser":
                browser_history[capture_id] = row
                continue
            if source == "file":
                path = payload.get("path") or record.get("path") or ""
                file_id = row.get("file_id") or payload.get("file_id")
                conn.execute(FileEvent.__table__.insert().values(
                    capture_id=capture_id, file_id=file_id if file_id in valid_files else None,
                    type=row["type"], occurred_at=_time(row["occurred_at"]), path=path,
                    old_path=payload.get("old_path"), data=record, **assignment(row)))
            else:
                file_id = row.get("file_id")
                conn.execute(DesktopActivity.__table__.insert().values(
                    id=row["id"], capture_id=capture_id, platform=payload.get("platform", "unknown"),
                    application=row.get("application"), window_title=payload.get("window_title"),
                    file_id=file_id if file_id in valid_files else None, type=row["type"],
                    started_at=_time(row["occurred_at"]), ended_at=_time(row.get("ended_at")), data=record, **assignment(row)))

        captured = set()
        for row in rows("legacy_browser_receipts"):
            identifier = row["event_id"]
            resource = resources.get(row["resource_id"])
            if resource is None:
                raise RuntimeError("A browser receipt references a missing resource")
            history = browser_history.get(identifier, {})
            record = history.get("data") or {}
            payload = record.get("payload", record)
            metadata = {k: v for k, v in payload.items() if k != "data"}
            conn.execute(BrowserCaptureRecord.__table__.insert().values(
                id=identifier, resource_id=row["resource_id"], payload_hash=row["payload_hash"],
                occurred_at=_time(history.get("occurred_at") or (resource["occurred_at"] if resource["event_id"] == identifier else row["received_at"])),
                received_at=_time(row["received_at"]), data=metadata, **assignment(history)))
            captured.add(identifier)
        # Some older installations recorded browser observations before delivery receipts existed.
        for identifier, row in browser_history.items():
            if identifier in captured:
                continue
            if row.get("browser_resource_id") not in resources:
                raise RuntimeError("A browser observation cannot be mapped to an existing resource")
            record = row.get("data") or {}
            payload = record.get("payload", record)
            from hashlib import sha256
            import json
            digest = sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            conn.execute(BrowserCaptureRecord.__table__.insert().values(
                id=identifier, resource_id=row["browser_resource_id"], payload_hash=digest,
                occurred_at=_time(row["occurred_at"]), data={k: v for k, v in payload.items() if k != "data"}, **assignment(row)))

        for row in rows("legacy_file_events"):
            conn.execute(FileEvent.__table__.insert().values(
                capture_id="recep-file-" + str(row["id"]), file_id=row.get("file_id") if row.get("file_id") in valid_files else None,
                type=row.get("type") or row["status"], occurred_at=_time(row["occurred_at"]), path=row["path"],
                old_path=row.get("old_path"), data=row))
        # The indexed file a focus span's window showed, by path.
        file_ids = {path: file_id for file_id, path in conn.execute(text("SELECT id, path FROM files"))}
        for row in rows("legacy_focus_spans"):
            conn.execute(DesktopActivity.__table__.insert().values(
                capture_id="recep-focus-" + str(row["id"]), platform=row["platform"], application=row["app_name"],
                window_title=row.get("window_title"), type=row.get("kind") or "active",
                file_id=file_ids.get(row.get("document_path")), started_at=_time(row["started_at"]),
                ended_at=_time(row["ended_at"]), data=row))
        for row in rows("legacy_media_spans"):
            conn.execute(MediaSpanRecord.__table__.insert().values(
                platform=row["platform"], application=row.get("app_name") or row.get("application"),
                title=row.get("title"), artist=row.get("artist"), started_at=_time(row["started_at"]),
                ended_at=_time(row["ended_at"]), data=row))

        conn.exec_driver_sql("UPDATE files SET index_status='pending' WHERE index_status='indexed' AND id IN (SELECT file_id FROM chunks WHERE section_index IS NULL OR start_char IS NULL OR end_char IS NULL)")
        # Keep nonempty original tables as a lossless archive, including arbitrary JSON and historical IDs.
        for archive in archived:
            if not conn.exec_driver_sql(f'SELECT count(*) FROM "{archive}"').scalar_one():
                conn.exec_driver_sql(f'DROP TABLE "{archive}"')
        conn.execute(text("INSERT INTO core_schema_version(revision) VALUES (:revision)"), {"revision": REVISION})


def _migrate_context_flow(engine: Engine) -> None:
    _rebuild_schema(engine, CONTEXT_FLOW_REVISION, CONTEXT_FLOW_TABLES)


def _rebuild_schema(engine, revision, tables, *, ownership=False):
    from .main import Base

    raw = engine.raw_connection()
    connection = raw.driver_connection
    previous = connection.isolation_level
    # Foreign keys must be off while tables are rebuilt: dropping `segments` with them on would run
    # ON DELETE SET NULL on every row that points to a segment. The pragma only works outside a
    # transaction, so this step controls its transaction itself.
    connection.isolation_level = None
    try:
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute("CREATE TABLE IF NOT EXISTS core_schema_version (revision TEXT PRIMARY KEY)")
            applied = connection.execute("SELECT 1 FROM core_schema_version WHERE revision=?",
                                         (revision,)).fetchone()
            if not applied or ownership:
                for name in tables:
                    seq = connection.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (name,)).fetchone()
                    _rebuild(connection, Base.metadata.tables[name], revision)
                    if seq:
                        connection.execute("UPDATE sqlite_sequence SET seq=max(seq,?) WHERE name=?", (seq[0], name))
                if ownership:
                    connection.execute("DROP TABLE IF EXISTS projects")
                    if "created_by" not in {r[1] for r in connection.execute("PRAGMA table_info(links)")}:
                        connection.execute("ALTER TABLE links ADD COLUMN created_by TEXT NOT NULL DEFAULT 'User' "
                                           "CHECK(created_by IN ('AI','User'))")
                        connection.execute("UPDATE links SET created_by='AI' WHERE decision='suggested'")
                broken = connection.execute("PRAGMA foreign_key_check").fetchall()
                if broken:
                    raise RuntimeError(f"{revision} would leave broken references: {broken[:5]}")
                connection.execute("INSERT OR IGNORE INTO core_schema_version(revision) VALUES (?)", (revision,))
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise
    finally:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.isolation_level = previous
        raw.close()


# Values the old schema allowed but the new one does not.
_CONVERSIONS = {
    ("contexts", "status"): "CASE WHEN status IN ('provisional','active','archived') THEN status ELSE 'active' END",
}


def _rebuild(connection: Any, table: Table, revision: str = CONTEXT_FLOW_REVISION) -> None:
    """Recreate `table` from the current model and copy every row over (SQLite's documented procedure:
    create the new table, copy, drop the old one, rename the new one)."""
    dialect = sqlite.dialect()
    existing = [row[1] for row in connection.execute(f'PRAGMA table_info("{table.name}")')]
    if not existing:
        return  # created by create_all in source_history_v2 already in its current form
    temporary = f"{table.name}__{revision}"
    ddl = str(CreateTable(table).compile(dialect=dialect)).strip()
    ddl, replaced = re.subn(rf'^CREATE TABLE "?{re.escape(table.name)}"? ', f'CREATE TABLE "{temporary}" ', ddl, count=1)
    if not replaced:
        raise RuntimeError(f"Unexpected DDL for {table.name}")
    connection.execute(ddl)
    columns = [column.name for column in table.columns if column.name in existing]
    targets = ", ".join(f'"{name}"' for name in columns)
    sources = ", ".join(_CONVERSIONS.get((table.name, name), f'"{name}"') for name in columns)
    before = connection.execute(f'SELECT count(*) FROM "{table.name}"').fetchone()[0]
    connection.execute(f'INSERT INTO "{temporary}" ({targets}) SELECT {sources} FROM "{table.name}"')
    connection.execute(f'DROP TABLE "{table.name}"')
    connection.execute(f'ALTER TABLE "{temporary}" RENAME TO "{table.name}"')
    for index in sorted(table.indexes, key=lambda index: index.name or ""):
        connection.execute(str(CreateIndex(index).compile(dialect=dialect)))
    after = connection.execute(f'SELECT count(*) FROM "{table.name}"').fetchone()[0]
    if before != after:
        raise RuntimeError(f"{revision} copied {after} of {before} rows of {table.name}")
