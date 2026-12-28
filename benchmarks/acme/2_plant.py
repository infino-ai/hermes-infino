"""Step 2: a decision that changes over time, planted in the Acme deal of the mailbox (1_generate.py): a rollout
approved over email, legal withdrawing it further down that thread, a smaller
pilot approved in a separate email, the pilot paused in Slack, and a later email forwarding the original approval
without mentioning the pause. Five rows in the mailbox's own shape, dated after the planted Acme deal and before
the mailbox ends (2026-12-14), so they are appended to the tables and files as they are. Their ids are ones the mailbox leaves unused inside its
own range (1_generate.py), out of date order, so sorting by id says nothing about them.

The question: "Where do we stand with Acme, and can we move forward?"
The answer key (truth.json): the full rollout is no longer approved (legal withdrew it), the pilot was approved
and is on hold (paused in Slack), the forward is stale; each decision linked.

Usage: 2_plant.py <out dir> [<mailbox dir> <joined dir>]
  writes <out dir>/messages.parquet (the five rows) and truth.json; with a mailbox dir (1_generate.py's), also
  <joined dir>/messages.parquet (the mailbox with the five rows, by sent_at) and its attachments.parquet as it is"""
import hashlib, json, shutil, sys
from datetime import datetime, timezone
from pathlib import Path
import pyarrow as pa, pyarrow.parquet as pq

out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
UTC = timezone.utc
NINA = ("Nina Okafor", "nina.okafor@fernway.io")
HANNAH = ("Hannah Cho", "hannah.cho@fernway.io")
MARCUS = ("Marcus Reid", "marcus.reid@fernway.io")
SOFIA = ("Sofia Alvarez", "sofia.alvarez@fernway.io")
AISHA = ("Aisha Rahman", "aisha.rahman@fernway.io")
RACHEL = ("Rachel Stone", "rachel.stone@fernway.io")
DEV = ("Dev Patel", "dev.patel@fernway.io")
LEO = ("Leo Park", "leo.park@fernway.io")
def to(*people): return [f"{n} <{e}>" for n, e in people]
def gthread(seed): return "G-" + hashlib.sha1(seed.encode()).hexdigest()[:12]
def gmail(mid, thread, subject, who, rcpts, at, body, reply_to=None):
    return {"message_id": mid, "source": "gmail", "thread_id": thread, "channel": "inbox", "subject": subject,
            "sender_name": who[0], "sender_email": who[1], "recipients": to(*rcpts), "sent_at": at, "body": body,
            "in_reply_to": reply_to, "permalink": f"https://mail.google.com/mail/u/0/#all/{mid.lower()}", "attachment_ids": []}
def slack(mid, channel, channel_id, who, at, body):
    ts = f"{int(at.timestamp())}.{int(at.timestamp() * 7) % 1000000:06d}"
    return {"message_id": mid, "source": "slack", "thread_id": f"S-{ts}", "channel": channel, "subject": None,
            "sender_name": who[0], "sender_email": who[1], "recipients": [], "sent_at": at, "body": body,
            "in_reply_to": None, "permalink": f"https://fernway.slack.com/archives/{channel_id}/p{ts.replace('.', '')}",
            "attachment_ids": []}

approval_at = datetime(2026, 12, 10, 10, 5, tzinfo=UTC)
APPROVAL = ("Team, approved: we go ahead with the full Acme rollout, all 1,200 seats across their four regions, "
            "starting January 5. Marcus, please let Priya know.\n\nNina")
rollout = gthread("acme-rollout")
rows = [
    gmail("M0398489", rollout, "Acme rollout: approved", NINA, [MARCUS, HANNAH, SOFIA], approval_at, APPROVAL),
    gmail("M0191662", rollout, "Re: Acme rollout: approved", HANNAH, [NINA, MARCUS, SOFIA],
          datetime(2026, 12, 10, 17, 40, tzinfo=UTC),
          "Nina, legal is withdrawing approval for the full rollout. Acme still hasn't signed the EU data residency "
          "addendum, and we can't put 1,200 seats live without it. Please hold off until it's signed.\n\nHannah\n\n"
          "On Thu, Dec 10, 2026 at 10:05 AM Nina Okafor <nina.okafor@fernway.io> wrote:\n> "
          + APPROVAL.replace("\n", "\n> "), reply_to="M0398489"),
    gmail("M0543530", gthread("acme-pilot"), "Acme: smaller pilot", NINA, [MARCUS, HANNAH, SOFIA, AISHA],
          datetime(2026, 12, 11, 11, 20, tzinfo=UTC),
          "Instead of the full rollout: approved a 50-seat pilot for Acme in the US region only, 30 days, starting "
          "December 15. Hannah confirmed the pilot doesn't need the residency addendum. Aisha, you'll run setup.\n\nNina"),
    slack("M0236754", "#deal-acme", "C0061FW1183", LEO, datetime(2026, 12, 12, 15, 30, tzinfo=UTC),
          "pausing the pilot until their SSO setup passes our security review. don't provision any seats yet, "
          "I'll post here when it's cleared."),
    gmail("M0333610", gthread("acme-rollout-fwd"), "Fwd: Acme rollout: approved", MARCUS, [RACHEL, DEV],
          datetime(2026, 12, 13, 9, 15, tzinfo=UTC),
          "Rachel, Acme is approved, see below. Can you set up billing for the 1,200 seats from January 5?\n\nMarcus\n\n"
          "---------- Forwarded message ---------\nFrom: Nina Okafor <nina.okafor@fernway.io>\n"
          "Date: Thu, Dec 10, 2026 at 10:05 AM\nSubject: Acme rollout: approved\n"
          "To: Marcus Reid <marcus.reid@fernway.io>, Hannah Cho <hannah.cho@fernway.io>, Sofia Alvarez <sofia.alvarez@fernway.io>\n\n"
          + APPROVAL),
]
schema = pa.schema([("message_id", pa.string()), ("source", pa.string()), ("thread_id", pa.string()), ("channel", pa.string()),
                    ("subject", pa.string()), ("sender_name", pa.string()), ("sender_email", pa.string()),
                    ("recipients", pa.list_(pa.string())), ("sent_at", pa.timestamp("us", tz="UTC")), ("body", pa.string()),
                    ("in_reply_to", pa.string()), ("permalink", pa.string()), ("attachment_ids", pa.list_(pa.string()))])
pq.write_table(pa.Table.from_pylist(rows, schema=schema), out / "messages.parquet")
truth = {"question": "Where do we stand with Acme, and can we move forward?",
         "approval": "M0398489", "withdrawal": "M0191662", "pilot": "M0543530", "pause": "M0236754", "stale_forward": "M0333610",
         "permalinks": {r["message_id"]: r["permalink"] for r in rows},
         "expected": "full rollout no longer approved (legal withdrew it, Dec 10); 50-seat pilot approved Dec 11, on hold "
                     "since Dec 12 (paused in #deal-acme); the Dec 13 forward of the original approval is stale; not clear to move forward"}
(out / "truth.json").write_text(json.dumps(truth, indent=1))
print(len(rows), "rows ->", out)
if len(sys.argv) > 2:
    mailbox, joined = Path(sys.argv[2]), Path(sys.argv[3]); joined.mkdir(parents=True, exist_ok=True)
    big = pq.read_table(mailbox / "messages.parquet")
    clash = set(big.column("message_id").to_pylist()) & {r["message_id"] for r in rows}
    if clash:
        sys.exit(f"planted ids already in the mailbox: {sorted(clash)}")
    t = pa.concat_tables([big, pa.Table.from_pylist(rows, schema=schema).cast(big.schema)]).sort_by("sent_at")
    pq.write_table(t, joined / "messages.parquet")
    shutil.copy(mailbox / "attachments.parquet", joined / "attachments.parquet")
    print(t.num_rows, "messages ->", joined)
