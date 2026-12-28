"""Turn Splunk's Boss of the SOC logs into Parquet tables, without running Splunk.

Splunk stores an index as buckets, and each bucket keeps its original events in rawdata/journal.gz.
read_bucket() reads the events back out and checks the counts against the bucket's own totals.
fields() then splits one event into columns, by log type. The full original event stays in `raw`.

The journal format follows github.com/fionera/splunker (Apache-2.0).
"""
import collections, glob, gzip, html, json, os, re, struct
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

BATCH = 50_000
BASE = ["time", "host", "source", "sourcetype"]
UTC_MS = pa.timestamp("ms", tz="UTC")

# ---------------------------------------------------------------- reading a bucket

HOST, SOURCE, SOURCETYPE = 3, 4, 5           # the three name lists a journal keeps
EXTRA = [1, 0, 1, 2, 2, 0, 2, 3, 1, 1, 1, 2, 3, 0, 2, 0]  # values that follow each metadata key
CHUNK, KEEP = 256 << 20, 64 << 20


def read_bucket(path):
    """Yield (time, index_time, host, source, sourcetype, raw) for every event in a bucket."""
    f = gzip.open(f"{path}/rawdata/journal.gz", "rb")
    data = f.read(CHUNK)
    done, p = len(data) < CHUNK, 0
    names = {HOST: [], SOURCE: [], SOURCETYPE: []}
    active, time, index_base = [0, 0, 0], 0, 0
    seen = collections.defaultdict(lambda: [0, None, None])

    def number(p):  # a variable-length integer
        value = shift = 0
        while True:
            byte = data[p]
            p += 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value, p
            shift += 7

    while True:
        if not done and len(data) - p < KEEP:
            more = f.read(CHUNK)
            done, data, p = len(more) < CHUNK, data[p:] + more, 0
        if p >= len(data):
            break
        op = data[p]
        p += 1
        if op == 0:
            continue
        if op in (3, 4, 5, 6):  # a new host, source, sourcetype or other name
            size, p = number(p)
            if op != 6:
                names[op].append(data[p:p + size].decode("utf-8", "replace").split("::", 1)[1])
            p += size
        elif op == 9:
            size, p = number(p)
            p += size
        elif op == 10:  # a slice header, with the base of the index times that follow
            index_base = struct.unpack_from("<i", data, p + 2)[0]
            p += 6
        elif 17 <= op <= 31:  # which host, source, sourcetype and time apply from here
            for bit, slot in ((8, 0), (4, 1), (2, 2)):
                if op & bit:
                    active[slot], p = number(p)
            if op & 1:
                time = struct.unpack_from("<i", data, p)[0]
                p += 4
        elif op in (1, 2) or 32 <= op <= 43:  # an event
            size, p = number(p)
            end, tail = p + size, 0
            if op & 4:
                tail, p = number(p)
            if not op & 1:
                p += 20
            p += 8
            header = []
            for _ in range(4):
                value, p = number(p)
                header.append(value)
            count, p = number(p)
            for _ in range(count):
                key, p = number(p)
                for _ in range(1 if op <= 2 else EXTRA[(key << 2 if op < 36 else key) & 15]):
                    _, p = number(p)
            p += tail
            if p > end:
                raise ValueError(f"{path}: an event runs past its end")
            raw, p = data[p:end].decode("utf-8", "replace"), end
            sourcetype = names[SOURCETYPE][active[2] - 1]
            s = seen[sourcetype]
            s[0] += 1
            s[1] = time if s[1] is None else min(s[1], time)
            s[2] = time if s[2] is None else max(s[2], time)
            index_time = (index_base + header[2]) & 0xFFFFFFFF
            yield time * 1000, index_time * 1000, names[HOST][active[0] - 1], names[SOURCE][active[1] - 1], sourcetype, raw
        else:
            raise ValueError(f"{path}: unknown record {op}")

    # Splunk keeps the number of events, the earliest and the latest per sourcetype. They have to match.
    expected = {}
    for line in open(f"{path}/SourceTypes.data", errors="replace").read().split("\n")[1:]:
        c = line.split("\t")
        if len(c) > 4:
            expected[c[1].split("::", 1)[1]] = [int(c[2]), int(c[3]), int(c[4])]
    if expected != dict(seen):
        raise ValueError(f"{path}: the events read don't match Splunk's own totals")


# ---------------------------------------------------------------- which table an event goes to

# Sourcetypes with a table of their own. The small ones left over share the `other` table.
OWN_TABLE = set("""
suricata WinRegistry stream:dns stream:tcp stream:ip stream:smb stream:ldap stream:icmp stream:snmp stream:mapi
stream:http stream:sip stream:dhcp stream:arp stream:udp stream:mysql stream:smtp stream:ftp stream:irc stream:igmp
iis nessus:scan collectd who web_ping ms:o365:management mysql:transaction:stats mysql:connection:stats
mysql:transaction:details mysql:server:stats mysql:variables mysql:instance:stats mysql:tableStatus mysql:status
WinHostMon pan:traffic pan:system ps top iostat cpu bandwidth vmstat linux_secure openPorts interfaces protocol netstat
osquery_info osquery_results osquery_warning osquery:results osquery:info osquery:warning Unix:UserAccounts
Unix:ListeningPorts Unix:Service weblogic_stdout Script:ListeningPorts apache_error syslog code42:security code42:api
code42:computer code42:org code42:user aws:rds:audit aws:rds:error aws:cloudtrail aws:description aws:config:rule
aws:cloudwatchlogs aws:cloudwatchlogs:vpcflow aws:cloudwatch aws:cloudwatch:guardduty aws:elb:accesslogs
aws:s3:accesslogs ms:aad:signin ms:aad:audit cisco:asa amazon-ssm-agent-too_small ms:o365:reporting:messagetrace
o365:management:activity dmesg cloud-init
""".split())


def table_of(sourcetype):
    s = sourcetype.lower()
    if s.startswith(("wineventlog", "xmlwineventlog")):
        return "sysmon" if "sysmon" in s else "wineventlog"
    if s.startswith("perfmon"):
        return "perfmon"
    if s.startswith("symantec:ep"):
        return "symantec_ep"
    if s.startswith("fgt_"):
        return "fortigate"
    if s in ("access_combined", "weblogic_access_combined"):
        return "web_access"
    if s in ("linux_audit", "auditd"):
        return "linux_audit"
    return re.sub(r"\W+", "_", s).strip("_") if sourcetype in OWN_TABLE else "other"


# ---------------------------------------------------------------- splitting an event into fields

PAIR = re.compile(r"""([A-Za-z_][\w.\-]*)=(?:"((?:[^"\\]|\\.)*)"|'([^']*)'|([^\s,"]*))""")
PAIR_LINE = re.compile(r"(?m)^([A-Za-z_][\w \-]*)=(.*?)\r?$")
SECTION = re.compile(r"^([A-Z][\w ()/\-]+):\s*$")
ITEM = re.compile(r"^\s*([A-Z][\w ()/\-]+):[\t ]+(\S.*?)\s*$")
XML_DATA = re.compile(r"<Data Name='([^']+)'>(.*?)</Data>", re.S)
XML_SYSTEM = re.compile(r"<(EventID|Computer|Task|Level|EventRecordID)[^>]*>([^<]*)<")
XML_TIME = re.compile(r"SystemTime='([^']+)'")
WEB = re.compile(r'^(\S+) \S+ (\S+) \[([^\]]+)\] "(\S+) (\S+)[^"]*" (\d+) (\S+)(?: "([^"]*)" "([^"]*)")?')
WEB_FIELDS = "client_ip user request_time method uri status bytes referer user_agent".split()
ASA = re.compile(r"%ASA-(\d)-(\d+): (.*)")
ASA_FLOW = re.compile(r"(\w+) (?:src |for )?([\w-]+):([\d.]+)/(\d+).*? (?:dst |to )([\w-]+):([\d.]+)/(\d+)")
ASA_FIELDS = "src_interface src_ip src_port dest_interface dest_ip dest_port".split()
ELB = re.compile(r'^(\S+) (\S+) (\S+) ([\d.]+):(\d+) (\S+) (\S+) (\S+) (\S+) (\S+) (\S+) (\d+) (\d+) "(\S+) (\S+)[^"]*" "([^"]*)"')
ELB_FIELDS = """scheme request_time elb client_ip client_port target request_processing_time target_processing_time
response_processing_time elb_status target_status bytes_received bytes_sent method uri user_agent""".split()
PAN_FIELDS = """future_use receive_time serial log_type subtype future_use2 generated_time src_ip dest_ip nat_src_ip
nat_dest_ip rule src_user dest_user app vsys src_zone dest_zone inbound_if outbound_if log_action future_use3 session_id
repeat_count src_port dest_port nat_src_port nat_dest_port flags protocol action bytes bytes_sent bytes_received packets
start_time elapsed_secs category""".split()
VPC_FIELDS = """version account_id interface_id src_ip dest_ip src_port dest_port protocol packets bytes start_time
end_time action log_status""".split()
IIS_FIELDS = """log_date log_time server_ip method uri_path uri_query server_port user client_ip user_agent referer
status substatus win32_status time_taken_ms""".split()


def flatten(value, prefix, out, depth=0):
    for k, v in value.items():
        name = prefix + k
        if isinstance(v, dict):
            if depth < 4:
                flatten(v, name + ".", out, depth + 1)
            else:
                out[name] = json.dumps(v, ensure_ascii=False)
        elif isinstance(v, list):
            single = len(v) == 1 and not isinstance(v[0], (dict, list))
            out[name] = str(v[0]) if single else json.dumps(v, ensure_ascii=False)
        elif isinstance(v, bool):
            out[name] = "true" if v else "false"
        elif v is not None:
            out[name] = str(v)


def fields(sourcetype, raw):
    s, out, text = sourcetype.lower(), {}, raw.lstrip()
    if text[:1] == "{":
        try:
            flatten(json.loads(text), "", out)
            return out
        except ValueError:
            return {}
    if s.startswith("xmlwin"):
        out.update(XML_SYSTEM.findall(raw))
        if m := XML_TIME.search(raw):
            out["event_time"] = m[1]
        out.update((k, html.unescape(v)) for k, v in XML_DATA.findall(raw))
        return out
    if s.startswith("wineventlog"):
        head, _, message = raw.partition("Message=")
        out.update(PAIR_LINE.findall(head))
        lines = message.split("\n")
        out["message"], section = lines[0].strip(), ""
        for line in lines[1:]:
            line = line.rstrip("\r")
            if m := SECTION.match(line):
                section = m[1] + " "
            elif m := ITEM.match(line):
                out.setdefault((section if line[:1] in " \t" else "") + m[1], m[2])
        return out
    if s.startswith(("perfmon:", "winregistry", "winhostmon")):
        return {k: v.strip('"') for k, v in PAIR_LINE.findall(raw)}
    if "access_combined" in s:
        if m := WEB.match(raw):
            out = dict(zip(WEB_FIELDS, m.groups()))
            out["uri_path"] = out["uri"].split("?")[0]
        return {k: v for k, v in out.items() if v is not None}
    if s == "pan:traffic":
        i = raw.find(" 1,")
        return dict(zip(PAN_FIELDS, raw[i + 1:].split(","))) if i >= 0 else {}
    if s == "aws:cloudwatchlogs:vpcflow":
        parts = raw.split()
        return dict(zip(VPC_FIELDS, parts)) if len(parts) == len(VPC_FIELDS) else {}
    if s == "iis":
        parts = raw.split()
        return dict(zip(IIS_FIELDS, parts)) if len(parts) == len(IIS_FIELDS) else {}
    if s == "aws:elb:accesslogs":
        m = ELB.match(raw)
        return dict(zip(ELB_FIELDS, m.groups())) if m else {}
    if s == "perfmonmk:process":
        return {}
    if s == "collectd":
        parts = raw.split()
        return {"metric": parts[0], "value": parts[1]} if len(parts) == 3 else {}
    if s == "cisco:asa":
        if m := ASA.search(raw):
            out = {"severity": m[1], "message_id": m[2], "message": m[3]}
            if flow := ASA_FLOW.search(m[3]):
                out.update(zip(ASA_FIELDS, flow.groups()[1:]))
            out["action"] = m[3].split()[0]
        return out
    if s.startswith("symantec"):
        for part in raw.split(","):
            k, colon, v = part.partition(": ")
            if colon and k.strip() and len(k) < 40:
                out.setdefault(k.strip(), v.strip())
        return out
    if s not in ("syslog", "linux_secure"):  # everything else: key=value pairs
        for k, a, b, c in PAIR.findall(raw):
            v = a or b or c
            if k not in out:
                out[k] = v
            elif v not in out[k].split(" | ") and len(out[k]) <= 400:
                out[k] += " | " + v
        if len(out) < 3 and "audit" not in s:
            return {}
    return out


def column_name(field):
    """userIdentity.userName -> user_identity_user_name"""
    n = re.sub(r"\W+", "_", re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", field))
    n = re.sub(r"_+", "_", n).strip("_").lower()[:60] or "field"
    if n in BASE or n == "raw":
        return n + "_field"
    return "f_" + n if n[0].isdigit() else n


# ---------------------------------------------------------------- writing the tables

def split_bucket(job):
    """One bucket -> one Parquet part per table and batch, every field as text."""
    version, path, parts = job
    tag, counts, names, batch, number = os.path.basename(path), collections.Counter(), {}, [], 0

    def write(table, columns):
        os.makedirs(f"{parts}/{version}_{table}", exist_ok=True)
        pq.write_table(pa.table(columns), f"{parts}/{version}_{table}/{tag}-{number:05d}.parquet", compression="zstd")

    def flush():
        nonlocal batch, number
        groups = collections.defaultdict(list)
        for event in batch:
            groups[table_of(event[4])].append(event)
        for table, events in groups.items():
            columns = {}
            if table != "other":
                for row, event in enumerate(events):
                    for field, value in fields(event[4], event[5]).items():
                        if field not in names:
                            names[field] = column_name(field)
                        columns.setdefault(names[field], [None] * len(events))[row] = value
            time, _, host, source, sourcetype, raw = zip(*events)
            text = lambda v: pa.array(v, pa.string())
            write(table, {"time": pa.array(time, UTC_MS), "host": text(host), "source": text(source),
                          "sourcetype": text(sourcetype), **{n: text(v) for n, v in sorted(columns.items())}, "raw": text(raw)})
            counts[f"{version}_{table}"] += len(events)
        if version == "botsv3":  # some of its questions ask when Splunk indexed an event
            time, index_time, host, source, sourcetype, _ = zip(*batch)
            write("index_times", {"time": pa.array(time, UTC_MS), "index_time": pa.array(index_time, UTC_MS),
                                  "host": host, "source": source, "sourcetype": sourcetype})
        batch, number = [], number + 1

    for event in read_bucket(path):
        batch.append(event)
        if len(batch) == BATCH:
            flush()
    if batch:
        flush()
    return counts


WHOLE = r"^-?(0|[1-9]\d{0,17})$"
DECIMAL = r"^-?(0|[1-9]\d{0,14})(\.\d{1,15})?$"
MAX_COLUMNS = 250  # the rarest fields beyond this stay in `raw` only


def finish_table(job):
    """A table's parts -> its final files. A column becomes a number only when every value in it is one."""
    folder, out = job
    table, files = os.path.basename(folder), sorted(glob.glob(folder + "/*.parquet"))
    if table.endswith("_index_times"):
        schema = pq.read_schema(files[0])
    else:
        filled, whole, decimal = collections.Counter(), {}, {}
        for f in files:
            t = pq.read_table(f)
            for c in t.column_names:
                if c in BASE or c == "raw":
                    continue
                values = t[c].drop_null()
                filled[c] += len(values)
                if len(values):
                    whole[c] = whole.get(c, True) and pc.all(pc.match_substring_regex(values, WHOLE)).as_py()
                    decimal[c] = decimal.get(c, True) and pc.all(pc.match_substring_regex(values, DECIMAL)).as_py()
        kind = lambda c: pa.int64() if whole[c] else pa.float64() if decimal[c] else pa.string()
        columns = sorted(c for c, n in filled.most_common(MAX_COLUMNS) if n)
        if len(filled) > MAX_COLUMNS:
            print(f"{table}: {len(filled) - MAX_COLUMNS} rare fields have no column and are only in `raw`", flush=True)
        schema = pa.schema([("time", UTC_MS), *((c, pa.string()) for c in BASE[1:]),
                            *((c, kind(c)) for c in columns), ("raw", pa.string())])
    os.makedirs(f"{out}/{table}", exist_ok=True)
    writer, file, in_file, rows = None, 0, 0, 0
    for f in files:
        t = pq.read_table(f)
        t = pa.table([t[c.name].cast(c.type) if c.name in t.column_names else pa.nulls(t.num_rows, c.type) for c in schema],
                     schema=schema)
        if writer is None:
            writer = pq.ParquetWriter(f"{out}/{table}/{file:04d}.parquet", schema, compression="zstd")
        writer.write_table(t)
        rows, in_file = rows + t.num_rows, in_file + t.num_rows
        if in_file >= 1_500_000:
            writer.close()
            writer, file, in_file = None, file + 1, 0
    if writer:
        writer.close()
    return table, rows
