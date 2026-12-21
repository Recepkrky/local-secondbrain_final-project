"""Render the actual SQLite schema or an isolated, fully migrated implementation schema.

No ORM models are copied here. Live mode uses a read-only SQLite connection.
Implemented mode runs migrations only in an in-memory database.
"""
import argparse
from pathlib import Path
import sqlite3

from sqlalchemy import MetaData, create_engine

from backend.database.main import DATABASE_PATH, initialize_database


def schema_metadata(database: Path = DATABASE_PATH, *, schema: str = "live") -> MetaData:
    if schema == "live":
        database = database.expanduser().resolve()
        if not database.is_file():
            raise FileNotFoundError(database)
        uri = database.as_uri() + "?mode=ro"
        engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True))
    elif schema == "implemented":
        engine = create_engine("sqlite://")
        initialize_database(engine)
    else:
        raise ValueError("Choose live or implemented schema")
    try:
        metadata = MetaData()
        metadata.reflect(bind=engine)
        return metadata
    finally:
        engine.dispose()


def visualize_database(output_path: Path = Path("/tmp/core-database-schema.svg"), *,
                       database: Path = DATABASE_PATH, schema: str = "live") -> None:
    from eralchemy import render_er
    metadata = schema_metadata(database, schema=schema)
    dot = render_er(metadata, None, mode="dot", sort_mode="original")
    if isinstance(dot, bytes):
        dot = dot.decode()
    # Keep every table and relationship. The old script hid a real segment/context edge.
    output_path = output_path.expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.suffix == ".dot":
        output_path.write_text(dot)
    else:
        from graphviz import Source
        fmt = output_path.suffix.lstrip(".")
        if fmt not in {"svg", "png", "pdf"}:
            raise ValueError("Choose an .svg, .png, .pdf or .dot output")
        output_path.write_bytes(Source(dot).pipe(format=fmt))
    print(f"Rendered {len(metadata.tables)} tables from {schema} schema into {output_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("/tmp/core-database-schema.svg"))
    parser.add_argument("--database", type=Path, default=DATABASE_PATH)
    parser.add_argument("--schema", choices=("live", "implemented"), default="live")
    args = parser.parse_args()
    visualize_database(args.output, database=args.database, schema=args.schema)
