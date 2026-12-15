"""Transactional SQLite migration from shared activity history to source tables."""
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import Column, Engine, MetaData, Table, inspect, select, text

REVISION = "source_history_v2"


def _time(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def migrate(engine: Engine) -> None:
    from .main import Base, BrowserCaptureRecord, DesktopActivity, FileEvent, MediaSpanRecord, Segment

    if engine.dialect.name != "sqlite":
        raise ValueError("The database migration currently supports SQLite only")
    with engine.begin() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS core_schema_version (revision TEXT PRIMARY KEY)")
        if conn.execute(text("SELECT 1 FROM core_schema_version WHERE revision=:revision"), {"revision": REVISION}).first():
            return
        tables = set(inspect(conn).get_table_names())
        for old, new in (("folders", "virtualfolders"), ("folder_files", "virtualfolderfiles")):
            if old in tables and new in tables:
                raise RuntimeError(f"Both {old} and {new} exist; refusing ambiguous migration")
            if old in tables:
                conn.exec_driver_sql(f'ALTER TABLE "{old}" RENAME TO "{new}"')
                tables.remove(old)
                tables.add(new)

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
            "files": {"project_id": "INTEGER REFERENCES projects(id)", "index_status": "VARCHAR NOT NULL DEFAULT 'pending'", "last_error": "VARCHAR"},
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
