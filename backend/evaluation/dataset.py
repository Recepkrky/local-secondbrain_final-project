"""Fictional work diary. Only events.jsonl is passed to the replay worker."""
from collections import Counter
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from random import Random
from uuid import UUID

from backend.debug import require_debug

# A goal spans multiple, sometimes unrelated-looking tasks. Each row describes one task.
TASKS = [
    ("Core", "core", "retrieval.py|vectors.py|test_search.py", "FAISS indexes explained",
     "Normalize the document vectors before adding them to IndexFlatIP. The inner product then ranks results by cosine similarity. Check recall against an exact search before switching to IVF.",
     "Search latency", "Can you profile the query on the laptop? The second search is quick but the first takes twelve seconds."),
    ("Core", "core", "spans.py|receiver.py|test_browser.py", "Reliable delivery from a service worker",
     "The extension may be suspended during a fetch. Persist pending events in the outbox and retry with the same delivery identifier. A receipt should survive a browser restart.",
     "Re: duplicate tabs", "I can reproduce it when I switch back to Firefox. I attached a trace from the Linux collector."),
    ("Erasmus", "Documents", "Course equivalencies.xlsx|Learning Agreement.docx|Transcript.pdf", "Credit transfer guide",
     "The host department publishes ECTS credits separately for lectures and laboratory hours. Obtain the coordinator signature before submitting the course selection.",
     "Course approval", "The database course is unavailable this fall. Could you add distributed systems to the learning agreement and send it again?"),
    ("Erasmus", "Documents", "Porto rentals.ods|Residence application.pdf|Lease agreement.docx", "Living in Porto on a grant",
     "Ask the landlord whether utilities are included in the rent. Check the metro route to campus before paying a deposit for a shared room.",
     "Waiting list update", "A single room just opened up in the student residence. Please send the signed contract and a copy of your acceptance letter."),
    ("Robot", "rover", "odometry.py|pose_graph.cpp|lidar.yaml", "Loop closure in visual SLAM",
     "Wheel slip introduces drift on turns. Match new camera frames against stored keyframes, then reject false loop closures with geometric verification before optimizing the trajectory.",
     "Lab booking", "The hallway is free after lunch. Can you rerun the bag with the wheel encoder disconnected?"),
    ("Robot", "rover", "policy.py|train.py|dataset.py", "Vision language action policies",
     "A transformer predicts gripper actions from camera frames and a language instruction. Test on unseen objects and record failures when the wrist camera is occluded.",
     "Gripper demo", "We need a successful pick with the blue mug. The arm still closes a few centimeters too early."),
    ("ML course", "ml-lab", "train.py|dataset.py|report.ipynb", "Avoiding data leakage",
     "Split the dataset by patient before running augmentation. Random image splits inflate validation accuracy because adjacent scans are nearly identical. Report macro F1 and the confusion matrix.",
     "Assignment submission", "Show training and test results in separate tables for the classification assignment. Remember to attach the source code."),
    ("ML course", "ml-lab", "retrieval.py|vectors.py|report.ipynb", "Evaluating dense retrieval",
     "Compute recall at ten against the relevance judgments. Compare the FAISS index with a sparse BM25 baseline and analyze queries for which neither system retrieves a relevant passage.",
     "Lab rubric", "The retrieval assignment needs an ablation table. Please explain the difference between precision and recall in your own words."),
    ("Novel", "Drafts", "Chapter 4.md|Characters.txt|Outline.docx", "Writing believable dialogue",
     "Read the scene aloud. Replace exposition with a disagreement between the siblings. A character who avoids the question can reveal more than a direct answer.",
     "Workshop notes", "Why does Ada return to the station? Show the letter from her father earlier to explain her motivation."),
    ("Internship", "Documents", "CV.pdf|Cover letter.docx|Applications.ods", "Technical interview practice",
     "Explain the constraints before writing code. Start with a simple solution and discuss the time complexity. Prepare an example of debugging a production incident.",
     "Interview availability", "Thank you for applying for the summer engineering position. Could you pick a slot for a short call next week?"),
    ("Family history", "Archive", "Family tree.ods|Civil records.pdf|1938 letters.txt", "Reading old civil records",
     "Compare the birth register with the household census. Surnames changed between records and village boundaries moved. Keep the original spelling next to each transcription.",
     "Old photographs", "I found two photos in Grandma’s trunk marked Rize 1938. I will ask my aunt to confirm their names."),
    ("Budget", "Documents", "Budget.ods|Statement.pdf|Expenses.csv", "Planning monthly expenses",
     "Separate recurring bills from one-off purchases. Reconcile the bank statement against the spreadsheet and reserve a small amount for unexpected repairs.",
     "Card statement", "I was billed twice for a subscription. Could you send the transaction number and receipt for the dispute?"),
]
ERRANDS = [
    ("Pharmacy opening hours", "Can you pick up the prescription before eight tonight?"),
    ("Your train has changed", "The departure platform has changed. Please use the north entrance."),
    ("Parcel pickup code", "Your package is waiting at the branch. Please bring your ID."),
    ("Appointment confirmed", "Your dentist appointment is confirmed for Friday morning."),
    ("Ticket transfer", "I transferred the concert ticket through the app. Can you confirm the link?"),
    ("Water shutoff", "Planned maintenance will affect our street tomorrow morning. Fill a few bottles tonight."),
    ("Spare key", "I left a spare key with the neighbor. Let me know when you get home."),
    ("Return approved", "Drop the parcel off at the counter. The refund will appear after inspection."),
]
# Additional notebook entries are sampled separately from repeated reference material.
NOTES = [
    ("Profiling cold starts", "Loading the index from disk dominates startup. Keep the tokenizer alive between requests."),
    ("Failure report", "Closing the tab before the acknowledgement causes two receipts. Check the extension storage transaction."),
    ("Coordinator meeting", "Course codes have changed. We need a signed syllabus from the faculty to complete the application."),
    ("Room shortlist", "The room by Trindade is noisy but furnished. Compare the deposit with the university residence."),
    ("Corridor experiment", "Reflective glass produces false lidar returns. Exclude the left wall when matching scans."),
    ("Demonstrations", "The joint angles are timestamped before the image arrives. Align the action sequences before training."),
    ("Validation results", "False positives rise on darker scans. Try adjusting the classification threshold on the development set."),
    ("Ranking errors", "Exact product codes disappear in dense search. Include an example where the lexical baseline wins."),
    ("Second draft", "The train departs at night. Let Ada hear her brother before she tears up the ticket."),
    ("Phone screen", "Prepare a short explanation of the cache bug and ask whether interns can work remotely."),
    ("Archive visit", "Grandpa has different birth dates in two registers. Search under the old village name too."),
    ("Reconciliation", "The missing transfer was posted on Monday. Move the utility bill to the next statement period."),
]
START = datetime(2026, 10, 1, 6, tzinfo=timezone.utc)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def capture(rng, when, adapter, title, body, key, sent=False):
    slug = sha256(key.encode()).hexdigest()[:16]
    url, kind, data = {
        "gmail": ("mail.google.com/mail/u/0/#inbox/" + slug, "email_send_clicked" if sent else "email_viewed",
                  dict(subject=title, body=body)),
        "youtube": ("www.youtube.com/watch?v=" + slug[:11], "video_watched",
                    dict(videoTitle=title, channelName="Open Seminar", description=body)),
        "medium": ("medium.com/@fieldnotes/" + slug, "article_viewed", dict(title=title, content=body)),
        "google_docs": ("docs.google.com/document/d/" + slug + "/edit", "document_viewed",
                        dict(title=title, content=body)),
    }[adapter]
    url = "https://" + url
    return dict(schemaVersion=1, id=str(UUID(int=rng.getrandbits(128), version=4)),
                mainType="event" if sent else "item", itemId=None if sent else sha256(url.encode()).hexdigest(),
                adapter=adapter, type=kind, url=url, title=title, data=data,
                occurredAt=when.strftime("%Y-%m-%dT%H:%M:%S.000Z"))


def generate(folder, seed=526):
    require_debug()
    rng = Random(seed)
    events, truth = [], {}
    counts = Counter()

    def emit(at, source, payload, label):
        key = str(len(events))
        events.append(dict(key=key, at=int(at.timestamp()), source=source, payload=payload))
        truth[key] = label
        counts[source] += 1

    for day in range(30):
        for slot in range(3):
            session = day * 3 + slot
            now = START + timedelta(days=day, hours=slot * 5, minutes=rng.randrange(28))
            main = session % len(TASKS) if session < 12 else rng.randrange(len(TASKS))
            other = {0: 7, 5: 6, 2: 9}.get(main, (main + rng.randrange(1, len(TASKS))) % len(TASKS))
            switches = rng.randrange(92, 115)
            for i in range(switches):
                task = other if 35 <= i < 60 else main
                goal, folder_name, files, article, content, subject, body = TASKS[task]
                action = str(len(events))
                purpose = f"{session}/{task}"
                scenario = "resume" if i >= 60 else "work"
                duration = min(190, max(2, int(rng.lognormvariate(3.35, 1.05))))
                path = browser = None
                kind = "active"
                roll = rng.random()
                if i == 12 or (i not in (0, 5, 13) and roll < .045):
                    title, message = rng.choice(ERRANDS)
                    duration = rng.randint(2, 4)
                    browser = capture(rng, now, "gmail", title, message, action, sent=i == 12)
                    goal, purpose, scenario = None, action, "brief_email"
                elif i == 5 or (i not in (0, 13) and roll < .24):
                    adapter = "youtube" if i == 5 else rng.choice(["medium", "youtube", "gmail", "google_docs"])
                    title, message = (subject, body) if adapter == "gmail" else (article, content)
                    if adapter == "google_docs":
                        title, message = NOTES[task]
                        if day % 2:
                            title = "Meeting notes"
                        message = f"{now:%d/%m} — {message}\n{body}"
                    browser = capture(rng, now, adapter, title, message, str(task) + adapter + (str(day) if adapter == "google_docs" else ""))
                    scenario = "tutorial" if adapter == "youtube" else "reading"
                    duration = rng.randint(10, 155)
                elif i not in (0, 13) and roll < .36:
                    app = "firefox_firefox"
                    title = rng.choice(["Weather tomorrow", "Ferry timetable", "Pasta recipe",
                                        "Basketball score", "Metro line map", "Coffee shops nearby"]) + " - Firefox"
                    goal, purpose, scenario = None, action, "one_off"
                elif i not in (0, 13) and roll < .44:
                    app, title = rng.choice([("Desktop", "desktop"), ("xdg-desktop-portal-gnome", "Select File"),
                                             ("Core", "Core"), ("Desktop", None)])
                    if title is None:
                        kind = "idle"
                    goal, purpose, scenario = None, None, "noise"
                elif i not in (0, 13) and roll < .50:
                    app, title = rng.choice([("Terminal", "~"), ("Code", "Untitled-1"), ("Firefox", "New Tab")])
                    goal, purpose, scenario = None, None, "ambiguous"
                else:
                    file = rng.choice(files.split("|"))
                    directory = "/home/deniz/Documents/" + folder_name
                    if file.endswith((".py", ".cpp", ".yaml", ".ipynb")):
                        app = rng.choice(["code_code", "Code", "com.mitchellh.ghostty"])
                        title = (f"{file} - {folder_name} - Visual Studio Code" if app != "com.mitchellh.ghostty"
                                 else f"deniz@laptop: {directory}")
                    else:
                        app = "Evince" if file.endswith(".pdf") else "LibreOffice"
                        title = f"{file} - {app}"
                    if rng.random() < .35 and app != "com.mitchellh.ghostty":
                        path = directory + "/" + file
                label = dict(action=action, goal=goal, segment=purpose, scenario=scenario)
                if browser:
                    app = rng.choice(["firefox_firefox", "Google-chrome", "Firefox", "Google Chrome"])
                    title += " - " + ("Firefox" if "firefox" in app.lower() else "Google Chrome")
                    arrival = now + timedelta(seconds=rng.choice([1, 1, 2, 3, 9]))
                    emit(arrival, "browser", browser, label)
                    if rng.random() < .045:
                        emit(arrival + timedelta(seconds=12), "browser", browser, dict(label, retry=True))
                end = now + timedelta(seconds=duration)
                emit(end, "desktop", dict(platform="linux", app_name=app, app_id=None, window_title=title,
                     document_path=path, started_at=now.isoformat(), ended_at=end.isoformat(),
                     end_reason="resume" if kind == "idle" else "switch", kind=kind), label)
                now = end
    folder.mkdir(parents=True, exist_ok=False)
    # Simulate delayed browser delivery after a suspended extension reconnects.
    for day in (3, 16, 25):
        cutoff = int((START + timedelta(days=day, hours=10)).timestamp())
        for event in events:
            if event["source"] == "browser" and cutoff - 36000 <= event["at"] < cutoff:
                event["at"] = cutoff
    events.sort(key=lambda e: e["at"])
    for name, rows in [("events", events), ("truth", [dict(key=k, **v) for k, v in truth.items()])]:
        with (folder / (name + ".jsonl")).open("w") as stream:
            for row in rows:
                print(json.dumps(row, ensure_ascii=False), file=stream)
    manifest = dict(seed=seed, days=30, counts=counts, goals=sorted({t[0] for t in TASKS}),
                    hashes={p.name: digest(p) for p in sorted(folder.glob("*.jsonl"))})
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return manifest
