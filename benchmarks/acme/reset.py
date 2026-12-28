"""Drop the plugin's own tables in the database, so a run never reads an earlier run's memory or sessions.
The mailbox tables are left as they are.
Usage: reset.py   (with INFINO_URL, INFINO_API_KEY and INFINO_DATABASE set)"""
import os

import infino

PLUGIN_TABLES = ["memory", "memory_history", "conversations", "traces", "skills", "forgotten"]

url, db = os.environ["INFINO_URL"].rstrip("/"), os.environ["INFINO_DATABASE"]
c = infino.connect(f"{url}/{db}", api_key=os.environ["INFINO_API_KEY"])
have = set(c.list_tables())
for t in PLUGIN_TABLES:
    if t in have:
        c.drop_table(t)
        print("dropped", t)
