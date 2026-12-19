"""Talk to the backend by hand: starts the server, sends requests, prints every message.

Run from the project root:  python -m backend.server.client [server options, e.g. --no-tracking]

    status                     search <text> [k]          files [limit]   (indexed files)
    ask <question>             (an answer from your files by the local LLM, with sources)
    events [limit]             activity [limit]           media [limit]   (Spotify, Music)
    now   (playing right now)  pause / resume / quit
    <method> [JSON params]     e.g. files.list {"status": "failed"}
"""

import json
import subprocess
import sys
from itertools import count
from threading import Thread
from typing import Any

SHORTCUTS: dict[str, str] = {
    "files": "files.list", "events": "files.recent", "activity": "activity.recent", "media": "media.recent", "now": "media.now",
    "pause": "tracking.pause", "resume": "tracking.resume", "quit": "shutdown",
}


def request(line: str) -> tuple[str, dict[str, Any]]:
    command, _, rest = line.strip().partition(" ")
    rest = rest.strip()
    if rest.startswith("{"):
        return SHORTCUTS.get(command, command), json.loads(rest)
    if command == "ask":
        return "ask", {"query": rest}
    if command == "search":
        words: list[str] = rest.split()
        if len(words) > 1 and words[-1].isdigit():
            return "search", {"query": " ".join(words[:-1]), "k": int(words[-1])}
        return "search", {"query": rest}
    if command in {"files", "events", "activity", "media"} and rest:
        return SHORTCUTS[command], {"limit": int(rest)}
    return SHORTCUTS.get(command, command), {}


def show(process: subprocess.Popen) -> None:
    for line in process.stdout:
        print(json.dumps(json.loads(line), ensure_ascii=False, indent=2), flush=True)


def main() -> None:
    process: subprocess.Popen = subprocess.Popen(
        [sys.executable, "-m", "backend.server.main", *sys.argv[1:]],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1,
    )
    printer: Thread = Thread(target=show, args=(process,), daemon=True)
    printer.start()
    print(__doc__.split("\n\n", 2)[2], flush=True)

    ids = count(1)
    try:
        for line in sys.stdin:
            if not line.strip():
                continue
            try:
                method, params = request(line)
            except ValueError as error:
                print(f"could not read that: {error}", file=sys.stderr)
                continue
            process.stdin.write(json.dumps({"id": next(ids), "method": method, "params": params}) + "\n")
            process.stdin.flush()
            if method == "shutdown":
                break
    except KeyboardInterrupt:
        pass
    finally:
        if process.poll() is None:
            process.stdin.close()  # end of input stops the server too
        process.wait()
        printer.join(timeout=2)


if __name__ == "__main__":
    main()
