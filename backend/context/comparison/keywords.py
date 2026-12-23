# Comparison file — Recep baseline at 1ccd7bf. Run against a separate test database only.
"""Content keyword extraction using bounded approximate TF-IDF statistics and caching."""
import math
import re
from collections import Counter
from sqlalchemy import select, delete
from hashlib import sha256
from backend.database.main import RuntimeState

STOP = set("the a an and or of to in is are was for with this that from on as it be by at we you your import return self def class none true false bir ve bu için ile".split())

STOP.update("about above after again against all am any because been before being below between both but can could did do does doing down during each few further had has have having he her here hers herself him himself his how if into its itself just me more most my myself no nor not now off once only other our ours ourselves out over own same she should so some such than their theirs them themselves then there these they those through too under until up very were what when where which while who whom why will would".split())
STOP.update("ama ancak bile çok daha de da değil gibi hem hiç ise kadar ki mi mı mu mü nasıl ne neden o olan olarak onu onlar sonra şu tüm ya yani veya".split())

MAX_CACHE = 512
MAX_VOCABULARY = 12000
MAX_TERMS_PER_DOCUMENT = 256


def enrich(db, items, rows, *, persist=True):
    payloads = {}
    for table, group in (("desktop_activities", rows.desktop), ("file_events", rows.files)):
        for row in group:
            payloads[(table, row["id"])] = row.get("data") or {}
    for row in [*getattr(rows, "enrich", []), *rows.captures]:
        data = row.get("data") or {}
        payloads[("browser_captures", row["id"])] = data.get("data", data)
    # Bounded FIFO cache. Persist order so restarts keep the same eviction policy.
    order_row = db.get(RuntimeState, "keywords:v1:order")
    order = list(order_row.value) if order_row else list(db.scalars(
        select(RuntimeState.key).where(RuntimeState.key.startswith("keywords:v1:"),
                                      RuntimeState.key != "keywords:v1:corpus",
                                      RuntimeState.key != "keywords:v1:order").order_by(RuntimeState.key)))
    if persist and len(order) > MAX_CACHE:
        db.execute(delete(RuntimeState).where(RuntimeState.key.in_(order[:-MAX_CACHE])))
        order = order[-MAX_CACHE:]
    state = db.get(RuntimeState, "keywords:v1:corpus")
    corpus = dict(state.value) if state else {"n": 0, "df": {}}
    corpus["df"] = dict(Counter(corpus["df"]).most_common(MAX_VOCABULARY))
    # Periodic decay keeps counters bounded and adapts to changes in vocabulary.
    if corpus["n"] >= 4096:
        corpus["n"] //= 2
        corpus["df"] = {word: max(1, count // 2) for word, count in corpus["df"].items()}
    for item in items:
        data = getattr(item, "content", None) or payloads.get(item.refs[0], {})
        text = "\n".join(data[k][:24000] for k in
                         ("content", "body", "abstract", "description", "transcript", "text", "accessible_text")
                         if isinstance(data.get(k), str))[:24000]
        if not text.strip():
            continue
        key = "keywords:v1:" + sha256(text.encode()).hexdigest()
        cached = db.get(RuntimeState, key)
        if cached:
            terms = cached.value
        elif not persist:
            continue
        else:
            words = re.findall(r"[^\W\d_][\w]{2,40}", text.casefold())
            counts = Counter(w for w in words if w not in STOP and len(w) < 40)
            counts = Counter(dict(counts.most_common(MAX_TERMS_PER_DOCUMENT)))
            corpus["n"] += 1
            for word in counts:
                if word in corpus["df"] or len(corpus["df"]) < MAX_VOCABULARY:
                    corpus["df"][word] = corpus["df"].get(word, 0) + 1
            terms = sorted(counts, key=lambda w: (
                -(1 + math.log(counts[w])) *
                (1 + math.log((1 + corpus["n"]) / (1 + corpus["df"].get(w, 0)))), w))[:16]
            order.append(key)
            if len(order) > MAX_CACHE:
                stale = order.pop(0)
                db.execute(delete(RuntimeState).where(RuntimeState.key == stale))
            db.add(RuntimeState(key=key, value=terms))
            db.flush()
        if terms:
            item.text += "\nKeywords: " + ", ".join(terms)
            item.weak = False
            item.identity = sha256((item.identity + key).encode()).hexdigest()
    if persist:
        db.merge(RuntimeState(key="keywords:v1:corpus", value=corpus))
        db.merge(RuntimeState(key="keywords:v1:order", value=order))
