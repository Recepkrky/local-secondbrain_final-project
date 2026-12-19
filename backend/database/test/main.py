"""Render metadata for the source-history schema; never opens the application DB."""
import argparse
from pathlib import Path
from eralchemy import render_er
from backend.database.main import Base


def visualize_database(output_path: Path = Path("/tmp/core-database-schema.svg")) -> None:
    from graphviz import Source
    dot = render_er(Base, None, mode="dot", sort_mode="original").decode()
    dot = dot.replace('graph [rankdir=LR];', 'graph [rankdir=LR, bgcolor="white", pad="0.4", fontname="Helvetica", fontsize=19, labelloc=t, label="CORE — IMPLEMENTED SOURCE-SPECIFIC SCHEMA\"];')
    dot = dot.replace('CELLBORDER="1" CELLPADDING="4"', 'CELLBORDER="1" COLOR="#c2cddd" CELLPADDING="5"')
    dot = dot.replace('<TR><TD><B><FONT POINT-SIZE="16">', '<TR><TD BGCOLOR="#163b70"><B><FONT COLOR="white" POINT-SIZE="16">')
    seen: set[str] = set()
    lines: list[str] = []
    for line in dot.splitlines():
        if line.startswith('"segments":"context_id" -- '):
            continue
        if ' -- ' in line:
            key = line.split(' [', 1)[0]
            if key in seen:
                continue
            seen.add(key)
            if line.startswith('"files":"id" -- "links":'):
                line = line.replace('headlabel=<<FONT>1</FONT>>', 'headlabel=<<FONT>0..N</FONT>>')
        lines.append(line)
    source = "\n".join(lines)
    output_path.write_bytes(source.encode() if output_path.suffix == ".dot" else Source(source).pipe(format=output_path.suffix.lstrip(".")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Render the schema without touching the application database")
    parser.add_argument("--output", type=Path, default=Path("/tmp/core-database-schema.svg"))
    visualize_database(parser.parse_args().output)
