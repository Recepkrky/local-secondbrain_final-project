"""Bounded, cached TF-IDF enrichment using distinct content across batches."""
import math
import re
from collections import Counter
from hashlib import sha256
from backend.database.main import RuntimeState

STOP = set("the a an and or of to in is are was for with this that from on as it be by at we you your import return self def class none true false bir ve bu için ile".split())


def enrich(db, items, rows):
    payloads = {}
    for table, group in (("desktop_activities", rows.desktop), ("file_events", rows.files)):
        for row in group:
            payloads[(table, row["id"])] = row.get("data") or {}
    for row in rows.captures:
        data = row.get("data") or {}
        payloads[("browser_captures", row["id"])] = data.get("data", data)
    state = db.get(RuntimeState, "keywords:v1:corpus")
    corpus = dict(state.value) if state else {"n": 0, "df": {}}
    corpus["df"] = dict(corpus["df"])
    for item in items:
        data = payloads.get(item.refs[0], {})
        text = "\n".join(data[k][:24000] for k in
                         ("content", "body", "abstract", "description", "transcript", "text", "accessible_text")
                         if isinstance(data.get(k), str))[:24000]
        if not text.strip():
            continue
        key = "keywords:v1:" + sha256(text.encode()).hexdigest()
        cached = db.get(RuntimeState, key)
        if cached:
            terms = cached.value
        else:
            words = re.findall(r"[^\W\d_][\w]{2,40}", text.casefold())
            counts = Counter(w for w in words if w not in STOP and len(w) < 40)
            corpus["n"] += 1
            for word in counts:
                corpus["df"][word] = corpus["df"].get(word, 0) + 1
            terms = sorted(counts, key=lambda w: (
                -(1 + math.log(counts[w])) *
                (1 + math.log((1 + corpus["n"]) / (1 + corpus["df"][w]))), w))[:16]
            db.add(RuntimeState(key=key, value=terms))
            db.flush()
        if terms:
            item.text += "\nKeywords: " + ", ".join(terms)
            item.weak = False
            item.identity = sha256((item.identity + key).encode()).hexdigest()
    db.merge(RuntimeState(key="keywords:v1:corpus", value=corpus))
