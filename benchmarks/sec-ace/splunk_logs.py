"""Turn Splunk's Boss of the SOC logs into Parquet tables, without running Splunk.

Splunk stores an index as buckets, and each bucket keeps its original events in rawdata/journal.gz.
read_bucket() reads the events back out and checks the counts against the bucket's own totals.
splunk_fields.rows() then splits each event into its fields, by log type, and every field becomes a column.

The journal format follows github.com/fionera/splunker (Apache-2.0).
"""
import collections, decimal, glob, gzip, json, os, re, struct
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from splunk_fields import rows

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

def table_of(sourcetype):
    """One table per sourcetype, except for families that share one format and are read together."""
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
    return re.sub(r"\W+", "_", s).strip("_")


# ---------------------------------------------------------------- writing the tables

def text(value):
    """A field's value as text: a list (a field that repeats, or the values of a list of objects) as JSON."""
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def split_bucket(job):
    """One bucket -> one Parquet part per table and batch. A part's columns are named by the fields as the events
    name them, every value as text; finish_table() names and types the final columns. A big bucket is split by
    several jobs at once: each reads the whole bucket and splits every `shards`-th event from `shard`."""
    version, path, parts, shard, shards = job
    tag, counts, batch, number = f"{os.path.basename(path)}.{shard}", collections.Counter(), [], 0

    def write(table, columns):
        os.makedirs(f"{parts}/{version}_{table}", exist_ok=True)
        pq.write_table(pa.table(columns), f"{parts}/{version}_{table}/{tag}-{number:05d}.parquet", compression="zstd")

    def flush():
        nonlocal batch, number
        groups = collections.defaultdict(list)
        for event in batch:
            groups[table_of(event[4])].append(event)
        for table, events in groups.items():
            meta, columns, n = {c: [] for c in BASE}, {}, 0
            for time, _, host, source, sourcetype, raw in events:
                try:
                    found = rows(sourcetype, raw)
                except ValueError as e:
                    why = f"can't be split ({re.sub(r'[0-9]+', '#', str(e))[:100]})"
                    if not counts[sourcetype, why]:
                        counts[sourcetype, why + f", such as {raw[:300]!r}"] += 1
                    counts[sourcetype, why] += 1
                    continue
                counts[f"{version}_{table}", "events"] += 1
                for row in found:
                    for c, v in zip(BASE, (time, host, source, sourcetype)):
                        meta[c].append(v)
                    for field, value in row.items():
                        columns.setdefault(field, [None] * n)
                        columns[field].append(text(value))
                    n += 1
                    for v in columns.values():
                        if len(v) < n:
                            v.append(None)
            counts[f"{version}_{table}", "rows"] += n
            write(table, {"time": pa.array(meta["time"], UTC_MS),
                          **{c: pa.array(meta[c], pa.string()) for c in BASE[1:]},
                          **{FIELD + f: pa.array(v, pa.string()) for f, v in columns.items()}})
        if version == "botsv3":  # some of its questions ask when Splunk indexed an event
            time, index_time, host, source, sourcetype, _ = zip(*batch)
            write("index_times", {"time": pa.array(time, UTC_MS), "index_time": pa.array(index_time, UTC_MS),
                                  "host": host, "source": source, "sourcetype": sourcetype})
            counts[f"{version}_index_times", "events"] += len(batch)
            counts[f"{version}_index_times", "rows"] += len(batch)
        batch, number = [], number + 1

    for i, event in enumerate(read_bucket(path)):
        if i % shards != shard:
            continue
        batch.append(event)
        if len(batch) == BATCH:
            flush()
    if batch:
        flush()
    return counts


FIELD = "field:"  # marks an event's field among a part's columns, apart from Splunk's own time, host, source, sourcetype


def snake(field):
    """userIdentity.userName -> user_identity_user_name, % Processor Time -> pct_processor_time"""
    n = field.replace("%", " pct ")
    n = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", n)
    n = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", n)
    n = re.sub(r"[^A-Za-z0-9]+", "_", n).strip("_").lower() or "field"
    return "f_" + n if n[0].isdigit() else n


def column_names(fields):
    """Each field's column. Names are the field's in lower snake case. A field named like one of Splunk's own
    columns (time, host, source, sourcetype) gets `event_` in front. Fields whose names come out the same, such as
    `SrcIP` and `src_ip`, are told apart by a number: `src_ip`, `src_ip_2`, in the order of the fields' names."""
    taken, names = set(BASE), {}
    for f in sorted(fields, key=lambda f: (snake(f), f)):
        n = snake(f)
        if n in BASE:
            n = "event_" + n
        base, i = n, 1
        while n in taken:
            i += 1
            n = f"{base}_{i}"
        taken.add(n)
        names[f] = n
    return names


WHOLE = r"^-?(0|[1-9]\d{0,17})$"
DECIMAL = r"^-?(0|[1-9]\d*)(\.\d+)?([eE][-+]?\d+)?$"  # no leading zero: `0409` or `0000000013` stays text


def exact_float(value):
    """Whether a float64 holds this number exactly: the float written back is the same number."""
    return decimal.Decimal(repr(float(value))) == decimal.Decimal(value)


def finish_table(job):
    """A table's parts -> its final files, with every field its own column. A column becomes a number only when
    every value in it is one, and a decimal only when every value fits a float64 exactly. Returns the table, its rows, and the original name of each field's column."""
    folder, out = job
    table, files = os.path.basename(folder), sorted(glob.glob(folder + "/*.parquet"))
    if table.endswith("_index_times"):
        schema, rename = pq.read_schema(files[0]), {}
    else:
        whole, decimal = {}, {}
        for f in files:
            t = pq.read_table(f)
            for c in t.column_names:
                if not c.startswith(FIELD):
                    continue
                values = t[c].drop_null()
                whole.setdefault(c, True)
                decimal.setdefault(c, True)
                if len(values):
                    whole[c] = whole[c] and pc.all(pc.match_substring_regex(values, WHOLE)).as_py()
                    decimal[c] = decimal[c] and pc.all(pc.match_substring_regex(values, DECIMAL)).as_py()
        for c in [c for c in decimal if decimal[c] and not whole[c]]:  # every value must fit a float64 exactly
            decimal[c] = all(exact_float(v) for f in files if c in pq.read_schema(f).names
                             for v in pq.read_table(f, columns=[c])[c].drop_null().to_pylist())
        names = column_names([c[len(FIELD):] for c in whole])
        rename = {FIELD + f: n for f, n in names.items()}
        kind = lambda c: pa.int64() if whole[c] else pa.float64() if decimal[c] else pa.string()
        schema = pa.schema([("time", UTC_MS), *((c, pa.string()) for c in BASE[1:]),
                            *sorted(((rename[c], kind(c)) for c in whole), key=lambda x: x[0])])
    back = {v: k for k, v in rename.items()}
    os.makedirs(f"{out}/{table}", exist_ok=True)
    writer, file, in_file, rows_out = None, 0, 0, 0
    for f in files:
        t = pq.read_table(f)
        t = pa.table([t[back.get(c.name, c.name)].cast(c.type) if back.get(c.name, c.name) in t.column_names
                      else pa.nulls(t.num_rows, c.type) for c in schema], schema=schema)
        if writer is None:
            writer = pq.ParquetWriter(f"{out}/{table}/{file:04d}.parquet", schema, compression="zstd")
        writer.write_table(t)
        rows_out, in_file = rows_out + t.num_rows, in_file + t.num_rows
        if in_file >= 1_500_000:
            writer.close()
            writer, file, in_file = None, file + 1, 0
    if writer:
        writer.close()
    return table, rows_out, {n: f for f, n in names.items()} if rename else {}
