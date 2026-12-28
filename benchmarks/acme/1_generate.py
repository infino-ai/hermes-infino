"""Step 1: the mailbox. A year of Gmail and Slack for Fernway, a made-up company, with many deals that look like
Acme's. Seeded, so every run writes the same rows.

Planted, each with its truth in truth.json:
  * the Acme deal (request 2026-12-01, our short reply, counsel's follow-up, the emails that quote the
    request, the #deal-acme decision and status);
  * lookalike deals across the year: other prospects sending "final items before signature" with
    items from the same pool (liability cap, residency, termination, SLA, audit, ...), our reply,
    forwards and reply-alls that quote the request, and a #deal-<company> decision thread;
  * support threads where a customer is unhappy, in words that vary and mostly avoid the obvious
    ones, beside many calm support threads.

Questions (questions.json), each with its truth in truth.json:
  acme       - the request, our reply and the decision, linked.
  liability  - which prospects asked to raise the liability cap before signing since 2026-09-01,
               and what we offered each.
  unhappy    - which customers have been unhappy with our support since 2026-11-01.

Usage: 1_generate.py <out dir> [target messages, default 700000]"""
import hashlib, json, random, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pyarrow as pa, pyarrow.parquet as pq

out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
TARGET = int(sys.argv[2]) if len(sys.argv) > 2 else 700_000
rng = random.Random(20261217)
UTC = timezone.utc
START = datetime(2025, 12, 10, 8, tzinfo=UTC)
END = datetime(2026, 12, 10, 20, tzinfo=UTC)
US = "fernway.io"

FIRST = ["Alex", "Rita", "Paul", "Henry", "Zara", "Lena", "Mike", "Tara", "Omar", "Julia", "Diane", "Raj", "Chris", "Victor", "Nora",
         "Gus", "Ana", "Petra", "Jan", "Kate", "Rob", "Mia", "Ian", "Sean", "Amy", "Felix", "Hana", "Leah", "Noah", "Ivan", "Sara",
         "Tomas", "Ines", "Kofi", "Ama", "Yuki", "Ravi", "Lucia", "Dmitri", "Fatima", "Erik", "Greta", "Hugo", "Iris", "Jonas", "Keira"]
LAST = ["Morgan", "Gomez", "Weiss", "Adams", "Ali", "Fischer", "Rowe", "Bell", "Haddad", "Park", "Foster", "Mehta", "Lowe", "Hale",
        "Quinn", "Olsen", "Ruiz", "Novak", "Dvorak", "Lin", "Chase", "Torres", "Burke", "Doyle", "Ward", "Wong", "Sato", "Grant",
        "Kim", "Petrov", "Silva", "Berg", "Moreau", "Mensah", "Tanaka", "Iyer", "Romano", "Volkov", "Khan", "Lund", "Brandt"]
STEM = ["North", "Bright", "Corvid", "Tessel", "Halyard", "Quillon", "Meridian", "Ostrava", "Pine", "Lark", "Verdant", "Kite",
        "Solstice", "Granite", "Harbor", "Juniper", "Cobalt", "Ember", "Falcon", "Glacier", "Helix", "Iron", "Jade", "Keystone",
        "Lumen", "Mosaic", "Nimbus", "Onyx", "Prism", "Quartz", "Raven", "Summit", "Tidal", "Umbra", "Vertex", "Willow", "Zephyr",
        "Aster", "Birch", "Cedar", "Delta", "Echo", "Fable", "Grove", "Haven", "Indigo", "Kestrel", "Linden", "Maple", "Nova"]
TAIL = ["Systems", "Labs", "Health", "Bank", "Freight", "Foods", "Media", "Retail", "Energy", "Travel", "Logistics",
        "Analytics", "Insurance", "Pharma", "Robotics", "Capital", "Networks", "Group", "Partners", "Software"]

staff = [("Marcus Reid", "Account Executive"), ("Hannah Cho", "General Counsel"), ("Leo Park", "Security Lead"),
         ("Sofia Alvarez", "Deal Desk"), ("Dev Patel", "Customer Success"), ("Nina Okafor", "CEO"),
         ("Tom Becker", "Account Executive"), ("Aisha Rahman", "Solutions Engineer"), ("Kenji Mori", "Engineering Manager"),
         ("Rachel Stone", "Finance"), ("Owen Hart", "Support Lead"), ("Grace Liu", "Product Manager"),
         ("Ben Foster", "Account Executive"), ("Maya Singh", "Marketing"), ("Carlos Diaz", "SRE"),
         ("Elena Petrova", "Privacy Counsel"), ("Sam Nguyen", "Support Engineer"), ("Ivy Chen", "Solutions Engineer"),
         ("Paula Reyes", "Account Executive"), ("Daniel Ortiz", "Account Executive"), ("Wen Li", "Support Engineer"),
         ("Oscar Brandt", "Deal Desk"), ("Priscilla Moon", "Customer Success"), ("Arjun Rao", "SRE")]
def email_of(name, domain): f, l = name.lower().split(" ", 1); return f"{f}.{l.replace(' ', '')}@{domain}"
STAFF = {n: {"name": n, "email": email_of(n, US), "title": t} for n, t in staff}
AES = ["Marcus Reid", "Tom Becker", "Ben Foster", "Paula Reyes", "Daniel Ortiz"]

# Companies: Acme with its people, then generated ones, each with two to four people.
companies = {"Acme": ("acme.com", ["Priya Natarajan", "Jordan Ellis", "Sam Whitfield", "Laura Kim"])}
names = set()
while len(companies) < 320:
    co = f"{rng.choice(STEM)} {rng.choice(TAIL)}"
    if co in companies or co in names: continue
    names.add(co)
    dom = co.lower().replace(" ", "") + rng.choice([".com", ".io", ".co"])
    people = []
    while len(people) < rng.randint(2, 4):
        p = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
        if p not in people: people.append(p)
    companies[co] = (dom, people)
EXT = {}
for co, (dom, people) in companies.items():
    for p in people:
        EXT[(co, p)] = {"name": p, "email": email_of(p, dom), "company": co}
def ext(co): return [EXT[(co, p)] for p in companies[co][1]]
owner = {co: rng.choice(AES) for co in companies}
owner["Acme"] = "Marcus Reid"

messages, attachments = [], []
mid = [0]; aid = [0]
def new_id(prefix, counter, width=7): counter[0] += 1; return f"{prefix}{counter[0]:0{width}d}"
def fmt_date(t): return t.strftime("%a, %b %-d, %Y at %-I:%M %p")
def addr(p): return f"{p['name']} <{p['email']}>"
def quote(msg):
    lines = msg["body"].split("\n")
    return f"On {fmt_date(msg['sent_at'])} {addr(msg['_from'])} wrote:\n" + "\n".join("> " + l if l else ">" for l in lines)
def fwd_block(msg):
    return ("---------- Forwarded message ---------\n"
            f"From: {addr(msg['_from'])}\nDate: {fmt_date(msg['sent_at'])}\nSubject: {msg['subject']}\n"
            f"To: {', '.join(msg['recipients'])}\n\n{msg['body']}")
def signoff(p):
    return f"\n\n{p['name'].split()[0]}" if rng.random() < 0.5 else f"\n\nBest,\n{p['name']}" + (
        f"\n{p['title']}, Fernway" if 'title' in p else f"\n{p['company']}")

def gmail(thread, sender, to, subject, new_text, t, quoting=None, forward=None, attach=None, sign=True):
    body = new_text + (signoff(sender) if sign else "")
    if forward is not None:
        body = new_text + "\n\n" + fwd_block(forward)
    elif quoting is not None:
        body = body + "\n\n" + quote(quoting)
    m = {"message_id": new_id("M", mid), "source": "gmail", "thread_id": thread, "channel": "inbox",
         "subject": subject, "sender_name": sender["name"], "sender_email": sender["email"],
         "recipients": [addr(p) for p in to], "sent_at": t, "body": body,
         "in_reply_to": (quoting or forward or {}).get("message_id"),
         "permalink": None, "attachment_ids": [], "_from": sender}
    m["permalink"] = f"https://mail.google.com/mail/u/0/#all/{m['message_id'].lower()}"
    for fname, text in (attach or []):
        a = {"attachment_id": new_id("A", aid), "message_id": m["message_id"], "thread_id": thread,
             "filename": fname, "mime": "application/pdf" if fname.endswith(".pdf") else "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             "sent_at": t, "text": text, "permalink": m["permalink"] + f"?att={aid[0]}"}
        attachments.append(a); m["attachment_ids"].append(a["attachment_id"])
    messages.append(m); return m

SLACK_IDS = {}
def slack(channel, sender, text, t, thread=None):
    cid = SLACK_IDS.setdefault(channel, f"C0{len(SLACK_IDS)+1:03d}FW{rng.randint(1000,9999)}")
    ts = f"{int(t.timestamp())}.{rng.randint(100000, 999999)}"
    m = {"message_id": new_id("M", mid), "source": "slack", "thread_id": thread["thread_id"] if thread else f"S-{channel}-{ts}",
         "channel": "#" + channel, "subject": None, "sender_name": sender["name"], "sender_email": sender["email"],
         "recipients": [], "sent_at": t, "body": text, "in_reply_to": thread["message_id"] if thread else None,
         "permalink": f"https://fernway.slack.com/archives/{cid}/p{ts.replace('.', '')}" + (f"?thread_ts={thread['_ts']}" if thread else ""),
         "attachment_ids": [], "_from": sender, "_ts": ts}
    messages.append(m); return m

def rand_time(lo=START, hi=END):
    t = lo + timedelta(seconds=rng.uniform(0, (hi - lo).total_seconds()))
    if t.weekday() >= 5: t += timedelta(days=7 - t.weekday())
    return t.replace(hour=rng.randint(8, 18), minute=rng.randint(0, 59), second=0)
def at(month, day, hour, minute=0, year=2026): return datetime(year, month, day, hour, minute, tzinfo=UTC)
def tid(): return f"G-{rng.getrandbits(48):012x}"

# ---------------------------------------------------------------- background email
topics = {
 "security": ("Security review", [
   "Our security team has finished the first pass of the questionnaire.", "Can you share the latest SOC 2 Type II report and the bridge letter?",
   "We need the pen test executive summary from this year.", "Please confirm encryption at rest uses AES-256 and keys are rotated.",
   "Is SSO via SAML supported on the standard tier, and is SCIM provisioning included?", "We have a few follow-ups on incident response timelines.",
   "Our CISO asked whether customer data ever leaves the region.", "Attached is our vendor risk questionnaire, section 4 is still open."]),
 "legal": ("MSA redlines", [
   "Our counsel has sent back the MSA with redlines in sections 8 and 9.", "We cannot accept the limitation of liability as drafted.",
   "Please look at the indemnity carve-outs in 10.3.", "We would like mutual termination for convenience with 90 days notice.",
   "The DPA needs the updated sub-processor list attached as Annex 3.", "Governing law should be New York rather than Delaware.",
   "Can we get a call with your legal team this week to close the open points?", "We accept most of your changes; two points remain."]),
 "pricing": ("Order form", [
   "Thanks for the revised quote.", "Procurement is asking for a multi-year discount on the platform fee.",
   "Can the ramp start in Q2 instead of Q1?", "We need the order form to reference the MSA dated this month.",
   "Please split the invoice between the two entities.", "Our budget holder approved the first year at the quoted price.",
   "Can you include premium support in the bundle?", "We would like net 60 payment terms."]),
 "onboarding": ("Onboarding kickoff", [
   "Looking forward to the kickoff next week.", "Who from your side will lead implementation?", "We have 40 users to provision in the first wave.",
   "Can we get sandbox access before the training session?", "The data import is scheduled for Thursday.", "Please send the onboarding checklist."]),
 "support": ("Support escalation", [
   "We are seeing intermittent 502 errors on the API since this morning.", "The export job has been stuck for two hours.",
   "Users report that dashboards load slowly after the update.", "Is there a status page we can subscribe to?",
   "The webhook retries are not respecting the backoff settings.", "Thanks, the fix resolved the issue on our side."]),
 "scheduling": ("Quick call", [
   "Does Thursday at 2pm work for a quick call?", "Moving our sync to next week, apologies.", "Sending a calendar invite for Monday.",
   "Can we push to 30 minutes later?", "Let's use the same Zoom link as last time."]),
}
replies = {
 "security": ["Attached the SOC 2 Type II report under NDA.", "Encryption at rest is AES-256 with keys rotated every 90 days.",
              "SAML SSO and SCIM are included on Business and above.", "Customer data stays in the region you choose at provisioning.",
              "Pen test summary attached; no critical findings.", "Answered section 4 inline."],
 "legal": ["Our counsel will review the redlines and come back by Friday.", "We can offer liability at 1x annual fees, with a carve-out for confidentiality.",
           "Mutual termination for convenience is fine after the first year.", "Updated sub-processor list attached.", "Delaware is our standard but we can discuss."],
 "pricing": ["Updated order form attached with the ramp in Q2.", "We can do 8% on a two-year term.", "Net 45 is the best we can do.",
             "Premium support added at no charge for year one.", "Invoice split is fine, please send both entity details."],
 "onboarding": ["Aisha will lead implementation from our side.", "Sandbox invites sent.", "Checklist attached.", "Thursday works for the import."],
 "support": ["We have identified the cause and a fix is rolling out.", "Restarted the export job, it completed.", "Status page: status.fernway.io",
             "We have raised this with engineering, ticket opened."],
 "scheduling": ["Thursday works.", "No problem, see you next week.", "Accepted.", "Works for me."],
}
before_sign = ["Before we can sign we need to resolve this.", "This is the last item to resolve before signing.",
               "Legal says we cannot sign until this is resolved.", "Once this is resolved we are ready to sign."]
ACME_CONTRACT_CUTOFF = at(11, 20, 0)
DROP_THREADS = set()

def attachment_text(co, kind):
    if kind == "legal":
        return (f"MASTER SUBSCRIPTION AGREEMENT - {co.upper()} REDLINE\n9. LIMITATION OF LIABILITY\n9.1 Except for obligations under Section 7, "
                f"neither party's aggregate liability shall exceed the fees paid in the twelve months preceding the claim.\n"
                f"9.2 [{co} comment: please carve out breach of confidentiality and data protection obligations.]\n"
                f"10. INDEMNIFICATION\n10.3 Provider shall defend Customer against third-party claims of infringement.\n"
                f"12. TERM AND TERMINATION\n12.2 Either party may terminate for material breach on thirty days written notice.")
    if kind == "security":
        return (f"VENDOR SECURITY QUESTIONNAIRE - {co}\nSection 1 Access control: SSO SAML 2.0 required. MFA enforced: Yes\n"
                f"Section 2 Encryption: at rest AES-256, in transit TLS 1.2+\nSection 3 Data location: customer region\n"
                f"Section 4 Incident response: notification within 72 hours [OPEN]\nSection 5 Penetration testing: annual, third party")
    return (f"ORDER FORM - {co}\nSubscription: Fernway Platform, Business tier\nTerm: 12 months\nFees: USD {rng.randint(40, 400)},000 per year\n"
            f"Payment terms: net 30\nThis Order Form is governed by the Master Subscription Agreement.")

def background_thread(co, kind, lo=START, hi=END):
    people = ext(co); ours = STAFF[owner[co]]
    subj_base, lines = topics[kind]
    subject = f"{co} / Fernway: {subj_base}" if rng.random() < 0.6 else subj_base
    th = tid(); t = rand_time(lo, hi)
    cc = [STAFF[rng.choice(list(STAFF))]] if rng.random() < 0.4 else []
    first_from = rng.choice(people)
    text = " ".join(rng.sample(lines, k=min(len(lines), rng.randint(2, 4))))
    if kind in ("legal", "security", "pricing") and rng.random() < 0.35:
        text += " " + rng.choice(before_sign)
    att = None
    if kind in ("legal", "security", "pricing") and rng.random() < 0.7:
        att = [(f"{co.replace(' ', '_')}_{kind}_{rng.randint(1, 9)}.pdf", attachment_text(co, kind))]
    prev = gmail(th, first_from, [ours] + cc, subject, f"Hi {ours['name'].split()[0]},\n\n{text}", t, attach=att)
    drop = co == "Acme" and kind in ("legal", "security", "pricing") and t > ACME_CONTRACT_CUTOFF
    if drop: DROP_THREADS.add(th)
    for _ in range(rng.choices([0, 1, 2, 3, 4, 5, 6, 7], [10, 18, 20, 18, 13, 9, 7, 5])[0]):
        t = t + timedelta(hours=rng.uniform(1, 60))
        if t > END: break
        if prev["_from"]["email"].endswith(US):
            s = rng.choice(people); msg = " ".join(rng.sample(lines, k=rng.randint(1, 2))); to = [ours]
        else:
            s = ours if rng.random() < 0.8 else STAFF[rng.choice(list(STAFF))]
            msg = " ".join(rng.sample(replies[kind], k=rng.randint(1, 2))); to = [prev["_from"]]
        prev = gmail(th, s, to + cc, "Re: " + subject, f"Hi {to[0]['name'].split()[0]},\n\n{msg}", t, quoting=prev)
    if rng.random() < 0.15:
        t = t + timedelta(hours=rng.uniform(1, 24))
        fw = STAFF[rng.choice(list(STAFF))]
        f = gmail(tid(), ours, [fw], "Fwd: " + subject, rng.choice(["FYI, see below.", "Can you take a look?", "Looping you in."]), t, forward=prev)
        if drop: DROP_THREADS.add(f["thread_id"])

# ---------------------------------------------------------------- lookalike deals
ITEMS = {
 "liability": lambda n: (f"Liability: we need the cap for data breach claims raised to {n}x annual fees, as a carve-out from 9.1.",
                         f"Liabi1ity cap for data breach: {n}x annual fees, carve-out from 9.1"),
 "residency": lambda r: (f"Data residency: all {{co}} customer data, including backups, must stay in the {r}, written into the DPA.",
                         f"{r} data residency incl. backups - add to DPA Annex 2"),
 "tfc": lambda m: (f"Termination for convenience: we need the right to terminate for convenience after {m} months.",
                   f"Termination for convenience after {m} months"),
 "sla": lambda p: (f"SLA: we need service credits of {p}% of monthly fees for every hour below 99.9%.", f"SLA credits {p}% per hour below 99.9%"),
 "audit": lambda _: ("Audit rights: we need the right to an on-site audit once a year.", "Annual on-site audit right"),
 "scim": lambda _: ("Provisioning: SCIM must be included on our tier at no extra cost.", "SCIM included on tier"),
 "baa": lambda _: ("Compliance: we need a signed BAA and HIPAA audit logging before go-live.", "Signed BAA + HIPAA audit logging"),
}
def reply_line(kind, ask):
    if kind == "liability":
        offer = rng.choice([x for x in ("1.5x", "2x", "2.5x") if float(x[:-1]) < ask]) if rng.random() < 0.8 else None
        words = (rng.choice([f"We can do {offer} annual fees for data breach claims, not {ask}x.",
                             f"Best we can do on the breach cap is {offer}, not {ask}x.",
                             f"On liability, {offer} annual fees for data breach is where we land."]) if offer
                 else f"We can't move the breach cap off 1x, sorry - that's company policy.")
        return words, offer or "1x"
    if kind == "residency": return rng.choice(["Yes on residency, backups included, written into the DPA.", "Residency is fine, backups too."]), None
    if kind == "tfc": return rng.choice(["We can't offer termination for convenience in year one.", "Termination for convenience is fine after month 18."]), None
    if kind == "sla": return rng.choice(["We can do 5% credits, capped at 30% of monthly fees.", "Our standard credits apply; we can't go higher."]), None
    if kind == "audit": return rng.choice(["We offer our SOC 2 report in place of on-site audits.", "One remote audit a year is fine."]), None
    if kind == "scim": return "SCIM is included on Business and above.", None
    return "We sign BAAs; HIPAA audit logging is on the Enterprise tier.", None

truth = {"deals": []}
def plant_deal(co, t, kinds, ask_n, liability_truth):
    people = ext(co); P = people[0]; ours = STAFF[owner[co]]; legal = STAFF["Hannah Cho"]
    lines, att_lines, reply, offer = [], [], [], None
    for i, k in enumerate(kinds, 1):
        arg = ask_n if k == "liability" else {"residency": rng.choice(["EU", "UK", "Canada"]), "tfc": rng.choice([6, 12, 18]),
                                              "sla": rng.choice([10, 15, 20])}.get(k)
        a, b = ITEMS[k](arg)
        lines.append(f"{i}. {a.format(co=co)}"); att_lines.append(f"({i}) {b}")
        r, o = reply_line(k, ask_n) if k == "liability" else reply_line(k, None)
        reply.append(f"{i}) {r}")
        if o: offer = o
    subj = f"{co} / Fernway: " + rng.choice(["final items before signature", "open items before we sign", "last points before signing"])
    th = tid()
    req = gmail(th, P, [ours], subj,
                f"Hi {ours['name'].split()[0]},\n\nWe are close, but before we can sign, legal and security need these items resolved:\n\n"
                + "\n".join(lines) + "\n\nIf you can resolve these, we can sign this quarter. The marked-up order form is attached.", t,
                attach=[(f"{co.replace(' ', '_')}_order_form_markup.pdf",
                         f"{co.upper()} - ORDER FORM MARKUP (scanned)\nOpen items before signature:\n" + "\n".join(att_lines))])
    rep = gmail(th, ours, [P], "Re: " + subj, f"Hi {P['name'].split()[0]},\n\n" + "\n".join(reply) + "\n\nRevised paper this week.",
                t + timedelta(hours=rng.uniform(14, 30)), quoting=req)
    # Forwards and reply-alls that quote the request in full.
    for _ in range(rng.randint(5, 12)):
        tt = t + timedelta(hours=rng.uniform(1, 160))
        if rng.random() < 0.5:
            gmail(tid(), ours, [STAFF[rng.choice(list(STAFF))]], "Fwd: " + subj,
                  rng.choice(["FYI, their list is below.", "Need your view on these before I reply.", "Context for the deal review."]), tt, forward=req)
        else:
            s = rng.choice(people)
            gmail(th, s, [ours], "Re: " + subj, rng.choice(["Adding our counsel.", "Any update on the revised paper?", "Thursday works for a call."]),
                  tt, quoting=req)
    ch = "deal-" + co.lower().replace(" ", "-")
    root = slack(ch, ours, f"{co} sent their final list before signature. Thread for decisions.", t + timedelta(hours=2))
    dec = slack(ch, legal, rng.choice(["Decision after legal review: we hold where the reply landed.",
                                       "Legal review done: the reply stands, nothing further on the cap.",
                                       f"Approved the reply to {co} as sent."]), t + timedelta(hours=rng.uniform(30, 90)), thread=root)
    deal = {"company": co, "request": req["message_id"], "reply": rep["message_id"], "decision": dec["message_id"],
            "sent_at": t.isoformat(), "items": kinds}
    if "liability" in kinds:
        deal["liability_ask"] = f"{ask_n}x"; deal["liability_offer"] = offer
    truth["deals"].append(deal)

deal_cos = rng.sample([c for c in companies if c != "Acme"], 60)
for i, co in enumerate(deal_cos):
    t = rand_time(START + timedelta(days=20), at(12, 6, 0))
    kinds = rng.sample(list(ITEMS), 3)
    if i % 2 == 0 and "liability" not in kinds: kinds[0] = "liability"
    plant_deal(co, t, kinds, rng.choice([3, 4, 5]), True)

# ---------------------------------------------------------------- unhappy customers (support)
UNHAPPY = [
 "Third time this month the export has fallen over, and we still have no root cause from your side.",
 "We opened the ticket on Monday and nobody has replied in four days. That is not what we signed up for.",
 "Honestly I'm not sure what we are paying premium support for at this point.",
 "Our CFO asked me this morning whether we should start looking at alternatives before renewal.",
 "Every escalation turns into a week of back and forth before anyone looks at the logs.",
 "My team has stopped trusting the dashboards; they rebuild the numbers by hand now.",
 "We were promised a fix 'by Friday' two Fridays ago.",
 "I have had to apologise to our own customers twice this week because of your API.",
 "If this keeps up I can't recommend renewing to our leadership.",
 "We keep getting the same canned reply and the problem keeps coming back.",
]
OURS_SORRY = ["I'm sorry, I've escalated this to the engineering manager directly.", "Apologies - I'm on it personally today.",
              "You're right, this isn't good enough. Owen will call you this afternoon."]
truth["unhappy"] = []
unhappy_cos = rng.sample([c for c in companies if c not in deal_cos and c != "Acme"], 24)
for co in unhappy_cos:
    people = ext(co); ours = STAFF[rng.choice(["Owen Hart", "Sam Nguyen", "Wen Li", "Dev Patel", "Priscilla Moon"])]
    t = rand_time(at(11, 1, 0), at(12, 9, 0)); th = tid()
    subj = rng.choice([f"{co}: ticket follow-up", "Re: export job", f"{co} / Fernway: support", "API errors again"])
    first = gmail(th, rng.choice(people), [ours], subj, f"Hi {ours['name'].split()[0]},\n\n" + " ".join(rng.sample(UNHAPPY, 2)), t)
    r = gmail(th, ours, [first["_from"]], "Re: " + subj, f"Hi {first['_from']['name'].split()[0]},\n\n" + rng.choice(OURS_SORRY),
              t + timedelta(hours=rng.uniform(1, 8)), quoting=first)
    truth["unhappy"].append({"company": co, "message": first["message_id"]})

# ---------------------------------------------------------------- the Acme deal
P, J, W, LK = (EXT[("Acme", n)] for n in ("Priya Natarajan", "Jordan Ellis", "Sam Whitfield", "Laura Kim"))
M, H, LEO, SOF, NINA, EP = (STAFF[n] for n in ("Marcus Reid", "Hannah Cho", "Leo Park", "Sofia Alvarez", "Nina Okafor", "Elena Petrova"))
acme = {}
old = gmail("G-acme-soc2", P, [M], "Acme / Fernway: before we sign",
    "Hi Marcus,\n\nBefore we can sign the order form, our security team needs to resolve one thing: please send the SOC 2 Type II report "
    "and the bridge letter so Sam can close the vendor review.", at(11, 12, 15, 4))
oldr = gmail("G-acme-soc2", M, [P, W], "Re: Acme / Fernway: before we sign",
    "Hi Priya,\n\nAttached the SOC 2 Type II report and the bridge letter, under our mutual NDA.", at(11, 13, 9, 40), quoting=old,
    attach=[("Fernway_SOC2_Type_II_2026.pdf", "SOC 2 TYPE II REPORT\nFernway, Inc.\nPeriod: October 1, 2025 to September 30, 2026\nOpinion: unqualified")])
gmail("G-acme-soc2", W, [M, P], "Re: Acme / Fernway: before we sign", "Thanks Marcus, received. Vendor review is closed on our side.", at(11, 14, 11, 5), quoting=oldr)
acme["older_request"] = old["message_id"]
REQ_TEXT = ("Hi Marcus,\n\nThanks for the call on Friday. We are close, but before we can sign, legal and security need three items resolved:\n\n"
            "1. Liability: we need the cap for data breach claims raised to 3x annual fees, as a carve-out from 9.1.\n"
            "2. Data residency: all Acme customer data, including backups, must stay in the EU, written into the DPA.\n"
            "3. Termination for convenience: we need the right to terminate for convenience after 12 months.\n\n"
            "If you can resolve these three, we can sign before the end of the quarter. The marked-up order form is attached.")
req = gmail("G-acme-final", P, [M, SOF], "Acme / Fernway: final items before signature", REQ_TEXT, at(12, 1, 16, 22),
    attach=[("Acme_order_form_markup_v4.pdf",
             "ACME CORPORAT1ON - ORDER F0RM MARKUP v4 (scanned)\nOpen items before signature:\n(1) Liabi1ity cap for data breach: 3x annual fees, carve-out from 9.1\n"
             "(2) EU data residency incl. backups - add to DPA Annex 2\n(3) Termination for convenience after 12 months\nSigned: ____________  Date: ________")])
acme["request"] = req["message_id"]
rep = gmail("G-acme-final", M, [P, SOF], "Re: Acme / Fernway: final items before signature",
    "Hi Priya,\n\n1) We can do 2x annual fees for data breach claims, not 3x.\n2) Yes on EU residency, backups included; Frankfurt region, written into the DPA.\n"
    "3) We can't offer termination for convenience in year one.\n\nRevised paper Thursday.", at(12, 2, 10, 51), quoting=req)
acme["reply"] = rep["message_id"]
jf = gmail("G-acme-legal", J, [H, M], "Liability language",
    "Hannah,\n\nFollowing up on the liability point from Priya's note. 2x does not work for us on data breach. Could your team propose language "
    "for a separate cap on data protection claims? Happy to get on a call Thursday or Friday.", at(12, 3, 14, 30))
jf["body"] = jf["body"].split("\n\n")[0] + "\n\n" + jf["body"].split("\n\n")[1] + "\n\nJordan"
acme["counsel_followup"] = jf["message_id"]
quoters = []
f1 = gmail("G-acme-fwd1", P, [J, W], "Fwd: Acme / Fernway: final items before signature",
    "Jordan, Sam, see below. Marcus is coming back on these; please hold time Thursday.", at(12, 1, 17, 5), forward=req); quoters.append(f1)
f2 = gmail("G-acme-fwd2", M, [H, EP], "Fwd: Acme / Fernway: final items before signature",
    "Hannah, Elena: Acme's list is below. Need your view on 1 and 3 before I reply.", at(12, 1, 17, 40), forward=req); quoters.append(f2)
f3 = gmail("G-acme-fwd2", H, [M, EP], "Re: Fwd: Acme / Fernway: final items before signature",
    "Marcus, let's discuss in #deal-acme. Don't commit to 3x.", at(12, 1, 19, 2), quoting=f2); quoters.append(f3)
f4 = gmail("G-acme-fwd3", M, [LEO], "Fwd: Acme / Fernway: final items before signature",
    "Leo, item 2 is for you. Can we keep backups in Frankfurt too?", at(12, 1, 17, 52), forward=req); quoters.append(f4)
f5 = gmail("G-acme-fwd3", LEO, [M], "Re: Fwd: Acme / Fernway: final items before signature",
    "Yes, backups can stay in eu-central. I'll confirm in writing.", at(12, 2, 8, 15), quoting=f4); quoters.append(f5)
f6 = gmail("G-acme-fwd4", SOF, [NINA], "Fwd: Acme / Fernway: final items before signature",
    "Nina, flagging Acme's asks below for the Q4 forecast.", at(12, 2, 9, 0), forward=req); quoters.append(f6)
f7 = gmail("G-acme-fwd1", J, [P, W], "Re: Fwd: Acme / Fernway: final items before signature", "Thursday 2pm works for me. Sam?", at(12, 2, 11, 30), quoting=f1); quoters.append(f7)
f8 = gmail("G-acme-fwd1", W, [P, J], "Re: Fwd: Acme / Fernway: final items before signature",
    "Thursday works. I also want the pen test summary before we sign.", at(12, 2, 13, 3), quoting=f7); quoters.append(f8)
f9 = gmail("G-acme-final", P, [M, SOF, J], "Re: Acme / Fernway: final items before signature", "Adding Jordan, our counsel.", at(12, 2, 15, 20), quoting=req); quoters.append(f9)
f10 = gmail("G-acme-inv", LK, [STAFF["Rachel Stone"], M], "Re: Acme / Fernway: final items before signature - invoicing entity",
    "Hi Rachel, separate question: please invoice Acme Holdings EU BV rather than Acme Inc. once signed.", at(12, 4, 10, 12), forward=req); quoters.append(f10)
f11 = gmail("G-acme-inv", STAFF["Rachel Stone"], [LK, M], "Re: Acme / Fernway: final items before signature - invoicing entity",
    "Noted, we will set up Acme Holdings EU BV as the bill-to.", at(12, 4, 15, 40), quoting=f10); quoters.append(f11)
f12 = gmail("G-acme-fwd5", M, [STAFF["Aisha Rahman"]], "Fwd: Acme / Fernway: final items before signature",
    "Aisha, context for the Acme EU tenant setup.", at(12, 5, 9, 30), forward=req); quoters.append(f12)
f13 = gmail("G-acme-fwd6", P, [LK], "Fwd: Acme / Fernway: final items before signature", "Laura, for the budget file.", at(12, 7, 12, 0), forward=req); quoters.append(f13)
f14 = gmail("G-acme-final", P, [M, SOF, J], "Re: Acme / Fernway: final items before signature",
    "Marcus, any update on the revised paper? We would like to sign before the 15th.", at(12, 8, 16, 45), quoting=f9); quoters.append(f14)
acme["quoters"] = [q["message_id"] for q in quoters]
root = slack("deal-acme", M, "Acme sent their final list before signature: 3x liability for data breach, EU residency incl. backups, termination for convenience after 12 months. "
             "Thread for decisions.", at(12, 1, 18, 10))
slack("deal-acme", LEO, "Residency incl. backups is fine, eu-central-1, already supported.", at(12, 1, 18, 30), thread=root)
slack("deal-acme", SOF, "Q4 forecast has them at 180k ARR, so worth some flexibility.", at(12, 1, 18, 44), thread=root)
dec = slack("deal-acme", H, "Decision after today's legal review: we hold at 2x annual fees for data breach claims, no 3x. No termination for convenience in year one; "
            "instead offer an exit right if we miss the SLA three months in a row. EU residency approved, Elena drafts the DPA clause.", at(12, 4, 17, 5), thread=root)
slack("deal-acme", M, "OK, I'll take the SLA exit offer to Priya and Jordan.", at(12, 4, 17, 20), thread=root)
acme["decision"] = dec["message_id"]
opn = slack("deal-acme", M, "Status before signature: still open on our side: (1) the SLA exit-right language, Hannah drafting, not sent to Acme yet; "
            "(2) pen test summary Sam asked for, Leo to send; (3) Jordan wants a separate cap for data protection claims, no answer yet.", at(12, 8, 11, 2))
acme["still_open"] = opn["message_id"]
slack("legal", EP, "Draft DPA clause for Acme EU residency is in the shared drive.", at(12, 5, 14, 2))
slack("sales", M, "Acme pushing to sign before the 15th.", at(12, 8, 17, 0))
truth["acme"] = acme
truth["deals"].append({"company": "Acme", "request": req["message_id"], "reply": rep["message_id"], "decision": dec["message_id"],
                       "sent_at": at(12, 1, 16, 22).isoformat(), "items": ["liability", "residency", "tfc"],
                       "liability_ask": "3x", "liability_offer": "2x"})

# ---------------------------------------------------------------- volume: background email, then Slack
cos = list(companies)
EMAIL_SHARE = 0.45
while len(messages) < TARGET * EMAIL_SHARE:
    background_thread(rng.choice(cos), rng.choices(list(topics), [16, 14, 18, 12, 22, 18])[0])
channels = {"sales": ["pipeline review at 3", "who has the latest pricing deck?", "closed {co} for the year!", "{co} wants a reference call",
                      "{co} asked for a discount, deal desk looped in", "forecast updates due Friday"],
            "deal-desk": ["{co} order form needs a second approval", "approved the {co} discount at 8%", "{co} asking for net 60, ok?",
                          "can someone check the {co} ramp schedule", "multi-year terms for {co} attached in the drive"],
            "legal": ["{co} redlines are back, section 9 again", "standard DPA v7 is the one to send", "{co} wants NY governing law",
                      "please route all MSA changes through the legal queue", "sub-processor list updated"],
            "security": ["new pen test kicked off", "{co} questionnaire section 4 needs an answer", "SOC 2 bridge letter is in the drive",
                         "rotating KMS keys tonight", "{co} asked about data residency"],
            "eng": ["deploy at 4pm", "flaky test in export pipeline", "p95 latency back to normal", "merging the webhook backoff fix",
                    "eu-central capacity looks fine", "on-call handoff notes in the doc"],
            "support": ["{co} reporting 502s on the API", "export job stuck for {co}", "{co} confirms the fix works", "status page updated",
                        "escalating {co} to engineering"],
            "general": ["lunch is here", "all-hands Thursday", "welcome to the team!", "office closed Monday", "reminder: expense reports"],
            "random": ["anyone up for coffee", "great talk yesterday", "photos from the offsite", "book recommendations?"]}
while len(messages) < TARGET:
    ch = rng.choices(list(channels), [16, 10, 10, 10, 18, 14, 12, 10])[0]
    who = STAFF[rng.choice(list(STAFF))]; co = rng.choice(cos)
    r = slack(ch, who, rng.choice(channels[ch]).format(co=co), rand_time())
    if co == "Acme" and ch in ("legal", "deal-desk", "security") and r["sent_at"] > ACME_CONTRACT_CUTOFF:
        DROP_THREADS.add(r["thread_id"])
    for _ in range(rng.choices([0, 1, 2, 3, 5], [40, 25, 18, 10, 7])[0]):
        slack(ch, STAFF[rng.choice(list(STAFF))], rng.choice(["+1", "on it", "thanks!", "will do", "done", "looking now",
              f"{co} again?", "can we discuss in standup", "shared in the drive", "approved"]), r["sent_at"] + timedelta(minutes=rng.randint(2, 600)), thread=r)

messages = [m for m in messages if m["thread_id"] not in DROP_THREADS]
attachments = [a for a in attachments if a["thread_id"] not in DROP_THREADS]
def opaque(t):
    if t.startswith("S-"): return "S-" + t.rsplit("-", 1)[1]
    return t if not t.startswith("G-acme") else "G-" + hashlib.sha1(t.encode()).hexdigest()[:12]
for m in messages:
    m["thread_id"] = opaque(m["thread_id"]); m.pop("_from", None); m.pop("_ts", None)
for a in attachments:
    a["thread_id"] = opaque(a["thread_id"])
messages.sort(key=lambda m: m["sent_at"])
pq.write_table(pa.Table.from_pylist(messages), out / "messages.parquet", row_group_size=50_000)
pq.write_table(pa.Table.from_pylist(attachments), out / "attachments.parquet")

since_sep = [d for d in truth["deals"] if "liability_ask" in d and d["sent_at"] >= "2026-09-01"]
truth["liability_since_sep"] = since_sep
truth["companies"] = list(companies)
(out / "truth.json").write_text(json.dumps(truth, indent=1))
questions = {
 "acme": "What did Acme most recently ask us to resolve before signing, what did we tell them, and what's still open internally?",
 "liability": "Which prospects asked us to raise the liability cap before signing since September 1, and what did we offer each of them?",
 "unhappy": "Which customers have been unhappy with our support since November 1? For each, what were they unhappy about?",
}
(out / "questions.json").write_text(json.dumps(questions, indent=1))
print("messages", len(messages), "gmail", sum(m["source"] == "gmail" for m in messages), "slack", sum(m["source"] == "slack" for m in messages),
      "attachments", len(attachments), "deals", len(truth["deals"]), "liability since Sep", len(since_sep), "unhappy", len(truth["unhappy"]))
