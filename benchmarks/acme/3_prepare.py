"""Step 3: the mailbox in the two forms the test uses.

  data/tables/<table>/   for Infino: the table's Parquet and its README (tables/<table>/README.md), one folder per table
  data/files/mailbox/    for Hermes on its own: one text file per message and per attachment, a header then the text
      gmail/<thread_id>/<sent_at>_<message_id>.txt
      slack/<channel>/<sent_at>_<message_id>.txt
      attachments/<message_id>_<attachment_id>_<filename>.txt

Usage: 3_prepare.py <dir with messages.parquet and attachments.parquet (2_plant.py's joined dir)>"""
import os
import shutil
import sys
from pathlib import Path

import pyarrow.parquet as pq

src = Path(sys.argv[1])
here = Path(__file__).resolve().parent
tables, files = here / "data" / "tables", here / "data" / "files" / "mailbox"

for table in ("messages", "attachments"):
    folder = tables / table
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copy(src / f"{table}.parquet", folder / f"{table}.parquet")
    shutil.copy(here / "tables" / table / "README.md", folder / "README.md")
    print(f"{table}: {pq.ParquetFile(folder / f'{table}.parquet').metadata.num_rows} rows -> {folder}")


def stamp(sent_at):
    return str(sent_at)[:19].replace(" ", "T").replace(":", "")


def write(path, header, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        for k, v in header.items():
            if v not in (None, "", "None", "[]"):
                f.write(f"{k}: {v}\n")
        f.write("\n" + (text or "") + "\n")


if files.exists():
    shutil.rmtree(files)
n = 0
for r in pq.read_table(src / "messages.parquet").to_pylist():
    where = f"slack/{r['channel'].lstrip('#')}" if r["source"] == "slack" else f"gmail/{r['thread_id']}"
    header = {"Message-Id": r["message_id"], "Source": r["source"], "Thread": r["thread_id"], "Channel": r["channel"],
              "Subject": r["subject"], "From": f"{r['sender_name']} <{r['sender_email']}>", "To": r["recipients"],
              "Date": r["sent_at"], "In-Reply-To": r["in_reply_to"], "Permalink": r["permalink"],
              "Attachments": r["attachment_ids"]}
    write(f"{files}/{where}/{stamp(r['sent_at'])}_{r['message_id']}.txt", header, r["body"])
    n += 1
for r in pq.read_table(src / "attachments.parquet").to_pylist():
    header = {"Attachment-Id": r["attachment_id"], "Message-Id": r["message_id"], "Thread": r["thread_id"],
              "Filename": r["filename"], "Type": r["mime"], "Date": r["sent_at"], "Permalink": r["permalink"]}
    write(f"{files}/attachments/{r['message_id']}_{r['attachment_id']}_{r['filename'].replace('/', '_')}.txt", header, r["text"])
    n += 1
print(f"{n} files -> {files}")
