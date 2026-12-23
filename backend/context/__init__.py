"""From recorded activity to segments and contexts (main_plan.md section 6, "Proposed flow").

items:    recorded rows -> clean items (text to embed, rule anchors, links back to their rows)
flow:     sessions, threads inside a session (segments), and context recommendations
review:   check questionable activities, then let the model choose a long-running goal
pipeline: one run over the database: new rows and the open session's segments
queries:  what the desktop app lists, and the user's edits (rename, confirm, merge, move)
job:      the background runner inside the recording backend
"""
