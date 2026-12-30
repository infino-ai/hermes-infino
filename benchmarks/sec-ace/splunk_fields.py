"""Split one Splunk event into its fields, by log type.

    rows(sourcetype, raw) -> [ {field: value}, ... ]

Most events give one row. An event that is a table of command output (ps, netstat, df, PerfmonMk and the like) gives one
row per line of the table, as Splunk's own multikv does.

Every sourcetype in the three BOTS datasets has a splitter here. A sourcetype without one, or an event its splitter
can't read, raises, so nothing reaches a table unsplit. check(raw, rows) says what of an event no field holds.
"""
import csv, html, io, json, re
import xml.etree.ElementTree as ET


class Unreadable(ValueError):
    pass


# ---------------------------------------------------------------- JSON and XML

def flatten(value, name, out):
    """Every leaf of a JSON value becomes a field, named by its path: {"a": {"b": 1}} gives a.b = 1.
    A list of objects becomes one field per path, holding the values of every item in order: [{"k": 1}, {"k": 2}]
    gives k = [1, 2], with null where an item lacks the path, so the items stay aligned across fields."""
    if isinstance(value, dict):
        if not value and name:
            out[name] = "{}"
        for k, v in value.items():
            flatten(v, f"{name}.{k}" if name else k, out)
    elif isinstance(value, list):
        if value and all(isinstance(v, dict) for v in value):
            items = []
            for v in value:
                one = {}
                flatten(v, "", one)
                items.append(one)
            for path in dict.fromkeys(p for one in items for p in one):
                out[f"{name}.{path}"] = [one.get(path) for one in items]
        else:
            out[name] = value
    else:
        out[name] = value


def json_rows(raw):
    out = {}
    flatten(json.loads(raw), "", out)
    return [out]


XML_NS = re.compile(r"^\{[^}]*\}")


def xml_rows(raw):
    """A Windows XML event: every element and attribute of System and RenderingInfo, and every Data of EventData,
    named the way Splunk's Windows add-on names them (EventData's Data by their Name)."""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise Unreadable(f"XML: {e}")
    out = {}

    def tag(e):
        return XML_NS.sub("", e.tag)

    def walk(e, prefix):
        for k, v in e.attrib.items():
            out[f"{prefix}{tag(e)}.{XML_NS.sub('', k)}" if prefix or tag(e) not in ("Event",) else XML_NS.sub("", k)] = v
        children = list(e)
        if not children and e.text and e.text.strip():
            out[prefix + tag(e)] = e.text
        for c in children:
            walk(c, prefix + tag(e) + ".")

    for part in root:
        name = tag(part)
        if name == "System":
            for e in part:
                t = tag(e)
                if e.text and e.text.strip():
                    out[t] = e.text
                for k, v in e.attrib.items():
                    out[f"{t}.{k}" if t not in ("TimeCreated",) else k] = v
                for c in e:
                    walk(c, t + ".")
        elif name == "EventData":
            for i, d in enumerate(part):
                key = d.attrib.get("Name") or f"Data{i + 1}"
                out[key] = d.text or ""
        else:
            walk(part, "")
    return [out]


def xml_doc_rows(raw):
    """Any other XML document: every element by its path."""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise Unreadable(f"XML: {e}")
    out = {}

    def walk(e, prefix):
        name = prefix + e.tag
        for k, v in e.attrib.items():
            out[f"{name}.{k}"] = v
        if e.text and e.text.strip():
            out[name] = e.text.strip()
        for c in e:
            walk(c, name + ".")

    walk(root, "")
    return [out]


# ---------------------------------------------------------------- key=value

KEY = r"[A-Za-z_@%][\w.@%/\-]*"
INLINE_KEY = re.compile(rf"(?:(?<=^)|(?<=[\s,;])|(?<=\"))({KEY})=")
QUOTE_END = re.compile(rf"[\s,;]*(?:$|{KEY}=)")  # what may follow the quote that closes a value


def unquote(v):
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def kv_inline(text, out=None):
    """key=value pairs on one line, separated by spaces or commas. A quoted value runs to its closing quote and may
    hold anything; an unquoted one runs to the next ` key=`. Text before the first key is returned as the lead."""
    out = {} if out is None else out
    starts = [m for m in INLINE_KEY.finditer(text)]
    if not starts:
        return out, text.strip()
    lead = text[:starts[0].start()].strip()
    i = 0
    pos = starts[0].start()
    while pos < len(text):
        m = INLINE_KEY.match(text, pos) if text[pos:pos + 1] not in " ,;" else None
        if not m:
            pos += 1
            continue
        key, vstart = m.group(1), m.end()
        q = text[vstart:vstart + 1]
        if q in "\"'":
            j = vstart + 1
            while j < len(text):
                if text[j] == "\\" and q == '"':
                    j += 2
                    continue
                if text[j] == q and QUOTE_END.match(text, j + 1):
                    break
                j += 1
            value, pos = text[vstart + 1:j], j + 1
        else:
            nxt = INLINE_KEY.search(text, vstart)
            # the value ends where the next key starts, less the separators before it
            end = nxt.start() if nxt else len(text)
            while nxt and end > vstart and text[end - 1] not in " ,;\"":
                nxt = INLINE_KEY.search(text, nxt.end())
                end = nxt.start() if nxt else len(text)
            value, pos = text[vstart:end].rstrip(" ,;"), end
        add(out, key, value)
    return out, lead


def add(out, key, value):
    """A field that repeats in one event holds all its values, as a list."""
    if key in out:
        old = out[key]
        out[key] = (old if isinstance(old, list) else [old]) + [value]
    else:
        out[key] = value


def kv_lines(lines, out=None):
    """One key=value per line. The value is the rest of the line, less one pair of surrounding quotes."""
    out = {} if out is None else out
    rest, key, value = [], None, None

    def close():
        if key is not None:
            add(out, key, unquote(value))
    for line in lines:
        line = line.rstrip("\r")
        k, eq, v = line.partition("=")
        open_quote = key is not None and value[:1] == '"' and not (len(value) > 1 and value.endswith('"'))
        if eq and not open_quote and re.fullmatch(r"[A-Za-z_@%][\w .@%/()\-]*", k.strip()):
            close()
            key, value = k.strip(), v
        elif key is not None and (open_quote or line.strip()):
            value += "\n" + line  # the value of the line before goes on
        elif line.strip():
            rest.append(line)
    close()
    return out, rest


# ---------------------------------------------------------------- Windows event logs in text

WIN_SECTION = re.compile(r"^([^\t:][^:]*):\s*$")
WIN_ITEM = re.compile(r"^(\t*)([^\t:][^:\t]*?): *\t+(.*?)\s*$")
# A name and value split by spaces is a field only when the name is a label: up to four words, starting with a
# letter. A sentence ending in a colon, a numbered list line (`1: ...`) or a path (`HKLM:\...`) is prose.
WIN_LABEL = re.compile(r"^(\t*) *([A-Za-z][\w ()/-]*?) *: +(?!\\)(\S.*?)\s*$")


def win_item(line):
    if m := WIN_ITEM.match(line):
        return m
    if (m := WIN_LABEL.match(line)) and len(m[2].split()) <= 4:
        return m


def wineventlog_rows(raw):
    """The header lines are key=value. Message= is the event's message text, kept whole as Message. Within it, each
    `Name:<tab>value` or `Label: value` line is also its own field, named by its section and its name: `New Logon:` then
    `<tab>Account Name:<tab>bob` gives `New Logon.Account Name` = bob. Splunk's Windows add-on extracts the same."""
    head, sep, message = raw.partition("\nMessage=")
    if not sep:
        raise Unreadable("no Message=")
    lines = head.split("\n")
    out = {"EventTime": lines[0].strip()}
    key = None
    for line in lines[1:]:
        k, eq, v = line.partition("=")
        if eq and re.fullmatch(r"[A-Za-z_][\w]*", k):
            key = k
            add(out, k, v.rstrip("\r"))
        elif key is None:
            raise Unreadable(f"header line without =: {line!r}")
        else:  # the value of the line before goes on
            out[key] += "\n" + line.rstrip("\r")
    out["Message"] = message
    section = ""
    for line in message.replace("\r\n", "\n").split("\n"):
        if m := WIN_SECTION.match(line):
            section = m[1].strip() + "."
        elif m := win_item(line):
            add(out, (section if m[1] else "") + m[2].strip(), m[3])
        elif not line.strip():
            continue
        elif not line.startswith("\t"):
            section = ""
    return [out]


# ---------------------------------------------------------------- tables of command output

def table_rows(raw, header=None):
    """Command output as a table: a header line, then one row per line. A line with one value per column is read
    in order. Any other line (a value holding spaces, an empty cell) has each value put under the header it lines
    up with: left-aligned columns start at their header, right-aligned ones end at it."""
    lines = raw.replace("\r", "").split("\n")
    while lines and not lines[-1].strip():
        lines.pop()
    if header is None:
        if not lines:
            raise Unreadable("empty table")
        head, body = lines[0], lines[1:]
    else:
        head, body = header, lines
    cols = [(m.group(), m.start(), m.end()) for m in re.finditer(r"\S+", head)]
    names = [c[0] for c in cols]
    rows = []
    for line in body:
        if not line.strip():
            continue
        tokens = [(m.start(), m.end()) for m in re.finditer(r"\S+", line)]
        if len(tokens) == len(cols):
            cells = [line[a:b] for a, b in tokens]
        else:
            spans = [None] * len(cols)
            last = 0
            for a, b in tokens:
                i = min(range(last, len(cols)), key=lambda i: min(abs(a - cols[i][1]), abs(b - cols[i][2])))
                spans[i] = (spans[i][0], b) if spans[i] else (a, b)
                last = i
            cells = [line[sp[0]:sp[1]] if sp else None for sp in spans]
        rows.append(dict(zip(names, cells)))
    return rows or [dict.fromkeys(names)]


def key_value_table(raw):
    """A two-column KEY VALUE table: one row, each KEY its own field."""
    lines = raw.replace("\r", "").strip("\n").split("\n")
    out = {}
    for line in lines[1:]:
        if line.strip():
            k, _, v = line.strip().partition(" ")
            add(out, k, v.strip())
    return [out]


# ---------------------------------------------------------------- syslog and other line formats

SYSLOG_TIME = r"[A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d"
SYSLOG = re.compile(rf"^(?P<timestamp>{SYSLOG_TIME}) (?:(?P<hostname>\S+) )?(?P<process>[^\s\[\]:]+)(?:\[(?P<pid>\d+)\])?: ?(?P<message>.*)$", re.S)


def syslog_rows(raw):
    """`Mon DD HH:MM:SS host process[pid]: message`. Some writers leave out the host. Some, such as Cisco's
    Network Visibility Module, put key="value" pairs after the host instead of a process."""
    m = SYSLOG.match(raw)
    if m:
        return [{k: v for k, v in m.groupdict().items() if v is not None}]
    out, body = syslog_header(raw)
    out, lead = kv_inline(body, out)
    if lead or len(out) < 3:
        raise Unreadable("not syslog")
    return [out]


def syslog_header(raw):
    """`Mon DD HH:MM:SS host ` and the rest: the header network devices put in front of their own format."""
    m = re.match(rf"^({SYSLOG_TIME}) (\S+)\s+(.*)$", raw, re.S)
    if not m:
        raise Unreadable("no syslog header")
    return {"syslog_timestamp": m[1], "syslog_host": m[2]}, m[3]


def regex_rows(pattern):
    rx = re.compile(pattern, re.S)

    def split(raw):
        m = rx.match(raw)
        if not m:
            raise Unreadable(f"doesn't match {pattern[:60]}")
        return [{k: v for k, v in m.groupdict().items() if v is not None}]
    return split


def fields_rows(names, sep=None, quote=None, strip_quotes=True):
    """Values by position, named as the format's documentation names them."""
    def split(raw):
        text = raw.strip()
        if quote:
            values = next(csv.reader([text], delimiter=sep or " ", quotechar=quote, skipinitialspace=sep is None))
        else:
            values = text.split(sep)
        if len(values) != len(names):
            raise Unreadable(f"{len(values)} values for {len(names)} fields")
        return [{n: (None if v in ("",) else v) for n, v in zip(names, values)}]
    return split


def shell_words(text):
    """Space-separated values, where a value in double quotes or brackets may hold spaces."""
    return [a or b or c for a, b, c in re.findall(r'"((?:[^"\\]|\\.)*)"|\[([^\]]*)\]|(\S+)', text)]


def words_rows(names):
    def split(raw):
        values = shell_words(raw.strip())
        if len(values) != len(names):
            raise Unreadable(f"{len(values)} values for {len(names)} fields")
        return [dict(zip(names, values))]
    return split


# ---------------------------------------------------------------- JSON as Splunk Stream and osquery write it

UNESCAPED_END = re.compile(r'(?<!\\)\\"(?=,"[A-Za-z_][\w.@-]*":|\}$)')
ESCAPE = re.compile(r'\\(["\\/bfnrt]|u[0-9a-fA-F]{4})?')


def lenient_json_rows(raw):
    """Some JSON events aren't strictly valid: Splunk Stream writes `\\x` and other escapes JSON doesn't have, and
    an osquery event can hold two objects. A lone backslash is read as itself, and each object is its own row."""
    text, rows, pos = raw.strip(), [], 0
    decoder = json.JSONDecoder(strict=False)
    try:
        json.loads(text, strict=False)
    except ValueError:
        text = ESCAPE.sub(lambda m: m[0] if m[1] else "\\\\", text)
        # a value that ends in a backslash Stream didn't escape: the backslash ends the value, the quote closes it
        text = UNESCAPED_END.sub(r'\\\\"', text)
    while pos < len(text):
        value, end = decoder.raw_decode(text, pos)
        out = {}
        flatten(value, "", out)
        rows.append(out)
        pos = end
        while pos < len(text) and text[pos] in " \t\r\n":
            pos += 1
    return rows


# ---------------------------------------------------------------- Windows text logs with key=value lines

def timestamp_then_kv_lines(raw):
    lines = raw.replace("\r\n", "\n").split("\n")
    out, rest = kv_lines(lines[1:], {"timestamp": lines[0].strip()})
    if rest:
        raise Unreadable(f"line without =: {rest[0]!r}")
    return [out]


def kv_lines_rows(raw):
    out, rest = kv_lines(raw.replace("\r\n", "\n").split("\n"))
    if rest:
        raise Unreadable(f"line without =: {rest[0]!r}")
    return [out]


def active_directory_rows(raw):
    """Splunk's AD monitor: a timestamp line, then key=value lines grouped under section names such as `Names:`."""
    lines = raw.replace("\r\n", "\n").split("\n")
    out = {"timestamp": lines[0].strip()}
    for line in lines[1:]:
        s = line.strip()
        if not s or (("=" not in s) and (s.endswith(":") or line[:1] not in "\t ")):
            continue  # a section name
        k, eq, v = s.partition("=")
        if not eq:
            raise Unreadable(f"line without =: {line!r}")
        add(out, k, v)
    return [out]


def installed_apps_rows(raw):
    """One row per application: each starts with a timestamp line and `Installed application enumerated from
    "<key>"`, then its registry values as key=value lines. An event can start inside a record Splunk split off."""
    rows = []
    for block in re.split(r"\n\s*\n", raw.replace("\r\n", "\n").strip("\n")):
        lines = [l for l in block.split("\n") if l.strip()]
        out = {}
        if lines and re.match(r"^\d[\d/\- :.]+$", lines[0].strip()):
            out["timestamp"] = lines.pop(0).strip()
        if lines and (m := re.match(r'^Installed application enumerated from "(.*)"$', lines[0].strip())):
            out["registry_key"] = m[1]
            lines.pop(0)
        out, rest = kv_lines(lines, out)
        for line in rest:  # the end of a value whose start is in the record before, as Splunk split it
            add(out, "continued", line)
        rows.append(out)
    return rows


def perfmonmk_rows(raw):
    """Splunk's multikv perfmon: a timestamp line and key=value lines, then a tab-separated table, one row per
    instance."""
    lines = raw.replace("\r\n", "\n").split("\n")
    head = {"timestamp": lines[0].strip()}
    i = 1
    while i < len(lines) and "\t" not in lines[i]:
        k, eq, v = lines[i].partition("=")
        if not eq:
            raise Unreadable(f"line without =: {lines[i]!r}")
        head[k] = v
        i += 1
    names = lines[i].rstrip("\t").split("\t") if i < len(lines) else []
    rows = []
    for line in lines[i + 1:]:
        if not line.strip():
            continue
        cells = line.rstrip("\t").split("\t")
        if len(cells) != len(names):
            raise Unreadable(f"{len(cells)} values for {len(names)} columns")
        rows.append({**head, **dict(zip(names, cells))})
    return rows or [head]


# ---------------------------------------------------------------- network devices

PAN_START = """future_use_1 receive_time serial_number type subtype future_use_2 generated_time source_ip destination_ip
nat_source_ip nat_destination_ip rule_name source_user destination_user application virtual_system source_zone
destination_zone inbound_interface outbound_interface log_action future_use_3 session_id repeat_count source_port
destination_port nat_source_port nat_destination_port flags protocol action""".split()
PAN = {  # PAN-OS 7 syslog fields, in Palo Alto's order and names
    "TRAFFIC": PAN_START + """bytes bytes_sent bytes_received packets start_time elapsed_time category future_use_4
sequence_number action_flags source_location destination_location future_use_5 packets_sent packets_received""".split(),
    "THREAT": PAN_START + """url_or_filename threat_id category severity direction sequence_number action_flags
source_location destination_location future_use_4 content_type pcap_id file_digest cloud""".split(),
    "SYSTEM": """future_use_1 receive_time serial_number type subtype future_use_2 generated_time virtual_system event_id
object future_use_3 future_use_4 module severity description sequence_number action_flags""".split(),
}


def pan_rows(raw):
    out, body = syslog_header(raw)
    values = next(csv.reader([body.strip()]))
    names = PAN.get(values[3] if len(values) > 3 else "")
    if not names or len(values) != len(names):
        raise Unreadable(f"PAN {values[3] if len(values) > 3 else '?'} with {len(values)} fields")
    out.update((n, v if v != "" else None) for n, v in zip(names, values))
    return [out]


def fortigate_rows(raw):
    out, body = syslog_header(raw)
    out, lead = kv_inline(body, out)
    if lead:
        raise Unreadable(f"text before the first key: {lead!r}")
    return [out]


ENDPOINT = r"(?P<{0}_interface>[^\s:]+):(?P<{0}_ip>[^\s/]+)(?:/(?P<{0}_port>[^\s(]+))?"
ASA = {  # the variables of the message IDs in the data, as Cisco's syslog reference words each message
    "106001": rf"Inbound (?P<protocol>\S+) connection denied from (?P<src_ip>[^\s/]+)/(?P<src_port>\d+) to (?P<dest_ip>[^\s/]+)/(?P<dest_port>\d+) flags (?P<tcp_flags>.*?) on interface (?P<interface>\S+)",
    "106015": rf"Deny (?P<protocol>\S+) \(no connection\) from (?P<src_ip>[^\s/]+)/(?P<src_port>\d+) to (?P<dest_ip>[^\s/]+)/(?P<dest_port>\d+) flags (?P<tcp_flags>.*?) +on interface (?P<interface>\S+?)\.?",
    "106023": rf"Deny (?P<protocol>\S+) src {ENDPOINT.format('src')} dst {ENDPOINT.format('dest')}(?: \(type (?P<icmp_type>\d+), code (?P<icmp_code>\d+)\))? by access-group \"(?P<access_group>[^\"]*)\" \[(?P<hash>[^\]]*)\]",
    "302013": rf"Built (?P<direction>inbound|outbound) (?P<protocol>TCP) connection (?P<connection_id>\d+) for {ENDPOINT.format('src')} \((?P<src_mapped_ip>[^\s/]+)/(?P<src_mapped_port>\d+)\)(?: \((?P<src_user>[^)]*)\))? to {ENDPOINT.format('dest')} \((?P<dest_mapped_ip>[^\s/]+)/(?P<dest_mapped_port>\d+)\)(?: \((?P<dest_user>[^)]*)\))?",
    "302015": rf"Built (?P<direction>inbound|outbound) (?P<protocol>UDP) connection (?P<connection_id>\d+) for {ENDPOINT.format('src')} \((?P<src_mapped_ip>[^\s/]+)/(?P<src_mapped_port>\d+)\)(?: \((?P<src_user>[^)]*)\))? to {ENDPOINT.format('dest')} \((?P<dest_mapped_ip>[^\s/]+)/(?P<dest_mapped_port>\d+)\)(?: \((?P<dest_user>[^)]*)\))?",
    "302014": rf"Teardown (?P<protocol>TCP) connection (?P<connection_id>\d+) for {ENDPOINT.format('src')}(?: \((?P<src_user>[^)]*)\))? to {ENDPOINT.format('dest')}(?: \((?P<dest_user>[^)]*)\))? duration (?P<duration>\S+) bytes (?P<bytes>\d+)(?: (?P<reason>.*))?",
    "302016": rf"Teardown (?P<protocol>UDP) connection (?P<connection_id>\d+) for {ENDPOINT.format('src')}(?: \((?P<src_user>[^)]*)\))? to {ENDPOINT.format('dest')}(?: \((?P<dest_user>[^)]*)\))? duration (?P<duration>\S+) bytes (?P<bytes>\d+)(?: \((?P<user>[^)]*)\))?",
    "305011": rf"Built (?P<translation_type>dynamic|static) (?P<protocol>\S+) translation from {ENDPOINT.format('src')}(?: \((?P<src_user>[^)]*)\))? to {ENDPOINT.format('dest')}",
    "305012": rf"Teardown (?P<translation_type>dynamic|static) (?P<protocol>\S+) translation from {ENDPOINT.format('src')}(?: \((?P<src_user>[^)]*)\))? to {ENDPOINT.format('dest')} duration (?P<duration>\S+)",
    "710003": rf"(?P<protocol>\S+) access denied by ACL from (?P<src_ip>[^\s/]+)/(?P<src_port>\d+) to (?P<dest_interface>[^\s:]+):(?P<dest_ip>[^\s/]+)/(?P<dest_port>\S+)",
    "302010": r"(?P<connections_in_use>\d+) in use, (?P<connections_most_used>\d+) most used",
    "725001": r"Starting SSL handshake with (?P<peer_type>client|server) (?P<interface>[^\s:]+):(?P<ip>[^\s/]+)/(?P<port>\d+)(?: to (?P<dest_ip>[^\s/]+)/(?P<dest_port>\d+))? for (?P<ssl_version>\S+) session\.?",
    "725002": r"Device completed SSL handshake with (?P<peer_type>client|server) (?P<interface>[^\s:]+):(?P<ip>[^\s/]+)/(?P<port>\d+)(?: to (?P<dest_ip>[^\s/]+)/(?P<dest_port>\d+))?(?: for (?P<ssl_version>\S+) session)?\.?",
    "725003": r"SSL (?P<peer_type>client|server) (?P<interface>[^\s:]+):(?P<ip>[^\s/]+)/(?P<port>\d+)(?: to (?P<dest_ip>[^\s/]+)/(?P<dest_port>\d+))? request to resume previous session\.?",
    "725007": r"SSL session with (?P<peer_type>client|server) (?P<interface>[^\s:]+):(?P<ip>[^\s/]+)/(?P<port>\d+)(?: to (?P<dest_ip>[^\s/]+)/(?P<dest_port>\d+))? terminated\.?",
}
ASA = {k: re.compile("^" + v + r"\s*$") for k, v in ASA.items()}


def asa_rows(raw):
    out, body = syslog_header(raw)
    m = re.match(r"^%ASA-(\d)-(\d+): (.*)$", body, re.S)
    if not m:
        raise Unreadable("no %ASA- message")
    out.update(severity=m[1], message_id=m[2], message=m[3])
    if m[2] in ASA:
        v = ASA[m[2]].match(m[3])
        if not v:
            raise Unreadable(f"ASA {m[2]} worded differently")
        out.update({k: x for k, x in v.groupdict().items() if x is not None})
    return [out]


# ---------------------------------------------------------------- Symantec Endpoint Protection

def L(label, name):  # a value written as `Label: value`
    return (label + ": ", name)


SEP = {  # the fields of each SEPM syslog log type in order. None: a value written without its label.
    "agent": [(None, "event_time"), L("Site", "site"), L("Server", "server"), L("Domain", "domain"),
              (None, "event_description"), (None, "host_name"), (None, "user_name"), (None, "user_domain")],
    "agt_system": [(None, "event_time"), (None, "severity"), (None, "host_name"), L("Category", "category"),
                   (None, "event_source"), (None, "event_description")],
    "agt_system+size": [(None, "event_time"), (None, "severity"), (None, "host_name"), L("Category", "category"),
                        (None, "event_source"), (None, "event_description"), ("  Size (bytes): ", "size_bytes")],
    "scm_system": [(None, "event_time"), (None, "severity"), L("Site", "site"), L("Server", "server"),
                   (None, "event_description")],
    "packet": [(None, "event_time"), (None, "host_name"), L("Local", "local_host_ip"), L("Local", "local_port"),
               L("Remote", "remote_host_ip"), L("Remote", "remote_host_name"), L("Remote", "remote_port"),
               (None, "direction"), L("Application", "application"), L("Action", "action")],
    "traffic": [(None, "event_time"), (None, "severity"), (None, "host_name"), L("Local", "local_host_ip"),
                L("Local", "local_port"), L("Local", "local_host_mac"), L("Remote", "remote_host_ip"),
                L("Remote", "remote_host_name"), L("Remote", "remote_port"), L("Remote", "remote_host_mac"),
                (None, "protocol"), (None, "direction"), L("Begin", "begin"), L("End", "end"),
                L("Occurrences", "occurrences"), L("Application", "application"), L("Rule", "rule"),
                L("Location", "location"), L("User", "user"), L("Domain", "domain"), L("Action", "action")],
    "security": [(None, "event_time"), (None, "severity"), (None, "host_name"), (None, "event_description"),
                 L("Local", "local_host_ip"), L("Local", "local_host_mac"), L("Remote", "remote_host_name"),
                 L("Remote", "remote_host_ip"), L("Remote", "remote_host_mac"), (None, "direction"),
                 (None, "protocol"), (None, "intrusion_id"), L("Begin", "begin"), L("End", "end"),
                 L("Occurrences", "occurrences"), L("Application", "application"), L("Location", "location"),
                 L("User", "user"), L("Domain", "domain"), ("Local Port ", "local_port"), ("Remote Port ", "remote_port"),
                 L("CIDS Signature ID", "cids_signature_id"), L("CIDS Signature string", "cids_signature_string"),
                 L("CIDS Signature SubID", "cids_signature_subid"), L("Intrusion URL", "intrusion_url"),
                 L("Intrusion Payload URL", "intrusion_payload_url")],
    "behavior": [(None, "event_time"), (None, "severity"), (None, "host_name"), (None, "action"),
                 (None, "description"), (None, "api"), L("Begin", "begin"), L("End", "end"), L("Rule", "rule"),
                 (None, "caller_process_id"), (None, "caller_process_name"), (None, "caller_return_address"),
                 (None, "caller_return_module_name"), (None, "parameter"), L("User", "user"), L("Domain", "domain"),
                 L("Action Type", "action_type"), L("File size (bytes)", "file_size_bytes"), L("Device ID", "device_id")],
    "scan": [(None, "event_time"), L("Scan ID", "scan_id"), L("Begin", "begin"), L("End", "end"), (None, "status"),
             L("Duration (seconds)", "duration_seconds"), L("User1", "user1"), L("User2", "user2"),
             (None, "scan_start_message"), (None, "scan_complete_message"), L("Command", "command"),
             L("Threats", "threats"), L("Infected", "infected"), L("Total files", "total_files"),
             L("Omitted", "omitted"), L("Computer", "computer"), L("IP Address", "ip_address"), L("Domain", "domain"),
             L("Group", "group"), L("Server", "server")],
}
# version 3 adds the file's hashes after the host name, and an IP address to the behavior log
SEP["traffic+hash"] = SEP["traffic"][:3] + [L("SHA-256", "sha256"), L("MD-5", "md5")] + SEP["traffic"][3:]
SEP["security+hash"] = (SEP["security"][:3] + [L("SHA-256", "sha256"), L("MD-5", "md5")] + SEP["security"][3:11]
                        + [L("Intrusion ID", "intrusion_id")] + SEP["security"][12:])
SEP["behavior+ip"] = SEP["behavior"][:3] + [(None, "ip_address")] + SEP["behavior"][3:]
SEP_RISK_UNLABELED = ["event_time", "event", "file_path", "field_15", "field_36", "field_40"]


def sep_rows(sourcetype, raw):
    kind = sourcetype.split(":")[2]
    quote = "'" if kind == "scan" else '"'
    parts = next(csv.reader([raw.rstrip("\r\n")], quotechar=quote))
    if kind == "risk":  # almost every value is labelled: the labels are the names
        out, unlabeled = {}, iter(SEP_RISK_UNLABELED)
        for p in parts:
            m = re.match(r"^([A-Za-z][\w ()\-./]*?): (.*)$|^([A-Za-z][\w ()\-./]*?):$", p)
            if m:
                add(out, m[1] or m[3], m[2] or "")
            else:
                name = next(unlabeled, None)
                if name is None:
                    raise Unreadable("more unlabelled values than known")
                out[name] = p
        return [out]
    candidates = [k for k in SEP if k == kind or k.startswith(kind + "+")]
    for key in candidates:
        if (out := sep_match(SEP[key], parts)) is not None:
            return [out]
    raise Unreadable(f"Symantec {kind}: {len(parts)} values fit no known layout")


def sep_match(schema, parts):
    def value(entry, p):
        label, name = entry
        if label is None:
            return name, p
        if p.startswith(label) or p == label.rstrip():
            return name, p[len(label):]
        return None
    if len(parts) == len(schema):
        pairs = [value(e, p) for e, p in zip(schema, parts)]
        if all(pairs):
            return {n: v for n, v in pairs}
    if len(parts) < len(schema):  # the end of an event whose start Splunk split off: align from the right
        tail = schema[len(schema) - len(parts):]
        pairs = [value(e, p) for e, p in zip(tail[1:], parts[1:])]
        if all(pairs):
            label, name = tail[0]
            first = parts[0][len(label):] if label and parts[0].startswith(label) else parts[0]
            return {name: first, **{n: v for n, v in pairs}}
        pairs = [value(e, p) for e, p in zip(schema, parts)]  # the start of an event whose end was cut off
        if all(pairs):
            return {n: v for n, v in pairs}
    return None


# ---------------------------------------------------------------- Linux

def audit_rows(raw):
    """Linux audit records: `type=X msg=audit(<time>:<serial>): key=value ...`. The values of a nested
    msg='...' are fields too. Older kernels write the word `user` before the pairs of user records."""
    m = re.match(r"^type=(\S+) msg=audit\((.+?):(\d+)\) ?: ?(?:user )?(.*)$", raw.strip(), re.S)
    if not m:
        if m := re.match(r"^type=(\S+) msg=(.*)$", raw.strip(), re.S):  # a record the kernel couldn't name
            return [{"type": m[1], "msg": m[2]}]
        raise Unreadable("not an audit record")
    out = {"type": m[1], "audit_time": m[2], "serial": m[3]}
    out, lead = kv_inline(m[4], out)
    if lead and (avc := re.fullmatch(r"avc:\s+(\w+)\s+\{\s*([^}]*?)\s*\}\s+for", lead)):
        out.update(avc=avc[1], permissions=avc[2])
    elif lead:
        raise Unreadable(f"text before the first key: {lead!r}")
    inner = out.pop("msg", None)
    if inner is not None:
        nested, lead = kv_inline(inner)
        if lead:
            out["msg"] = lead
        for k, v in nested.items():
            add(out, f"msg.{k}" if k in out else k, v)
    return [out]


UNIX_DATE = r"[A-Z][a-z]{2} [A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d [A-Z]{2,5} \d{4}"


def date_then_kv(date):
    rx = re.compile(rf"^(?P<timestamp>{date})\s+(?P<rest>.*)$", re.S)

    def split(raw):
        m = rx.match(raw.strip())
        out, lead = kv_inline(m["rest"], {"timestamp": m["timestamp"]}) if m else kv_inline(raw.strip())
        if lead:
            raise Unreadable(f"text before the first key: {lead!r}")
        return [out]
    return split


def kv_only(raw):
    out, lead = kv_inline(raw.strip())
    if lead:
        raise Unreadable(f"text before the first key: {lead!r}")
    return [out]


def ssm_rows(raw):
    """Amazon SSM agent: `date time LEVEL [name=value] [Component] message`."""
    m = re.match(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) ([A-Z]+) (.*)$", raw, re.S)
    if not m:
        raise Unreadable("not an SSM agent line")
    out, rest = {"timestamp": m[1], "level": m[2]}, m[3]
    while b := re.match(r"^\[([^\]]*)\] ?", rest):
        k, eq, v = b[1].partition("=")
        add(out, k, v) if eq and re.fullmatch(r"\w+", k) else add(out, "component", b[1])
        rest = rest[b.end():]
    out["message"] = rest
    return [out]


def dpkg_rows(raw):
    m = re.match(r"^(\S+ \S+) (\S+) (.*)$", raw.strip())
    if not m:
        raise Unreadable("not a dpkg line")
    out, words = {"timestamp": m[1], "action": m[2]}, m[3].split(" ")
    names = {"status": ["state", "package", "installed_version"], "startup": ["startup_type", "command"]}.get(
        m[2], ["package", "installed_version", "available_version"])
    if len(words) != len(names):
        raise Unreadable(f"dpkg {m[2]}: {len(words)} values")
    out.update(zip(names, words))
    return [out]


def time_rows(raw):
    """The *nix add-on's time.sh: the date, one line per NTP server asked, and ntpdate's own line."""
    lines = [l for l in raw.replace("\r", "").split("\n") if l.strip()]
    head = {"date": lines[0]}
    rows = []
    for line in lines[1:]:
        if m := re.match(r"^server (\S+), stratum (\S+), offset (\S+), delay (\S+)$", line):
            rows.append(dict(zip(["server", "stratum", "offset", "delay"], m.groups())))
        elif m := re.match(r"^(\d+ \w{3} [\d:]+) ntpdate\[(\d+)\]: (.*)$", line):
            head.update(ntpdate_time=m[1], ntpdate_pid=m[2], ntpdate_message=m[3])
        else:
            raise Unreadable(f"time.sh line: {line!r}")
    return [{**head, **r} for r in rows] or [head]


def apt_history_rows(raw):
    out = {}
    for line in raw.replace("\r", "").split("\n"):
        if line.strip():
            k, sep, v = line.partition(": ")
            if not sep:
                raise Unreadable(f"line without ': ': {line!r}")
            add(out, k, v)
    return [out]


def weblogic_rows(raw):
    """WebLogic's server log, `####<Timestamp> <Severity> <Subsystem> <Machine Name> <Server Name> <Thread ID>
    <User ID> <Transaction ID> <Diagnostic Context ID> <Raw Time Value> <Supplemental Attributes> <Message ID>
    <Message Text>`, and its standard out, `<Timestamp> <Severity> <Subsystem> <Message ID> <Message Text>`, as
    Oracle documents them. The JVM writes its garbage collection lines to the same standard out."""
    text = raw.rstrip()
    if text.startswith("####<"):
        names, pos = """timestamp severity subsystem machine_name server_name thread_id user_id transaction_id
        diagnostic_context_id raw_time supplemental_attributes message_id message""".split(), 4
    elif text.startswith("<"):
        names, pos = "timestamp severity subsystem message_id message".split(), 0
    elif m := re.match(r"^(\d{4}-\d\d-\d\dT[\d:.]+[+-]\d{4}): (.*)$", text, re.S):
        return [{"timestamp": m[1], "message": m[2]}]
    else:
        return [{"message": text}]  # the end of a message Splunk split off
    values = []
    while pos < len(text) and len(values) < len(names) - 1:
        if text[pos] != "<":
            raise Unreadable("expected <")
        depth, j = 0, pos
        while j < len(text):
            depth += {"<": 1, ">": -1}.get(text[j], 0)
            if depth == 0:
                break
            j += 1
        values.append(text[pos + 1:j])
        pos = j + 1
        while pos < len(text) and text[pos] == " ":
            pos += 1
    rest = text[pos:]
    if not rest.startswith("<"):
        raise Unreadable("no message")
    values.append(rest[1:-1] if rest.endswith(">") else rest[1:])
    return [dict(zip(names, values))]


def glog_rows(raw):
    """Google's log format, which osquery writes: `[IWEF]mmdd hh:mm:ss.uuuuuu threadid file:line] message`. An event
    can hold several lines, and a log file's first event starts with its header lines."""
    rows, head = [], {}
    for line in raw.replace("\r", "").split("\n"):
        if m := re.match(GLOG, line):
            rows.append({**head, **m.groupdict()})
        elif m := re.match(r"^(Log file created at|Running on machine|Log line format): (.*)$", line):
            head[m[1]] = m[2]
        elif rows:
            rows[-1]["message"] += "\n" + line
        elif line.strip():
            raise Unreadable(f"glog line: {line!r}")
    return rows or [head]


def bootstrap_rows(raw):
    """The bootstrap log: syslog lines, and the output of the package installs it ran."""
    if m := re.match(r"^Log (started|ended): (.*)$", raw.strip()):
        return [{f"log_{m[1]}": m[2]}]
    try:
        return syslog_rows(raw)
    except Unreadable:
        return [{"output": raw}]


def config_file_rows(raw):
    """osquery's config file, read in pieces. A piece that is a whole JSON document (it allows // comments) gets
    its settings as fields. A piece Splunk cut out of the middle of the file is text, and is kept as `content`."""
    text = re.sub(r"(?m)^\s*//.*$", "", raw)
    try:
        return lenient_json_rows(text)
    except ValueError:
        return [{"content": raw}]


# ---------------------------------------------------------------- web servers and AWS

def split_request(out):
    """`GET /path HTTP/1.1` is three fields. A request line that isn't three words, as attacks send, stays whole."""
    parts = (out.get("request") or "").split(" ")
    if len(parts) == 3:
        out.pop("request")
        out.update(method=parts[0], uri=parts[1], protocol=parts[2])
    return out


def access_rows(raw):
    """Apache: the combined format, and the vhost format of other_vhosts_access.log. The vhost format has four values
    the combined one lacks, at positions 8, 13, 14 and 15: they have no name in the log, so they are named by place."""
    w = shell_words(raw.strip())
    if len(w) == 9:
        names = "client_ip ident user timestamp request status bytes referer user_agent".split()
    elif len(w) == 15:
        names = """client_ip server_name ident user server_port timestamp request field_8 status bytes referer
        user_agent field_13 field_14 field_15""".split()
    else:
        raise Unreadable(f"{len(w)} values")
    return [split_request(dict(zip(names, w)))]


IIS = """date time s_ip cs_method cs_uri_stem cs_uri_query s_port cs_username c_ip cs_user_agent cs_referer sc_status
sc_substatus sc_win32_status time_taken""".split()  # IIS's W3C default fields


def positional(names, words=str.split, fragments=False, post=None):
    """Values by position, named as the format's documentation names them. With `fragments`, an event that holds
    only the end of a line (Splunk split the line in two) has its values aligned from the right."""
    def split(raw):
        values = words(raw.strip())
        if len(values) == len(names):
            out = dict(zip(names, values))
        elif fragments and 0 < len(values) < len(names):
            out = dict(zip(names[len(names) - len(values):], values))
        else:
            raise Unreadable(f"{len(values)} values for {len(names)} fields")
        out = {k: (None if v == "" else v) for k, v in out.items()}
        return [post(out) if post else out]
    return split


def split_endpoints(out):
    for k in ("client", "target"):
        v = out.pop(f"{k}:port", None)
        if v not in (None, "-"):
            out[f"{k}_ip"], _, out[f"{k}_port"] = v.rpartition(":")
        elif v is not None:
            out[f"{k}_ip"] = v
    return split_request(out)


ELB = """type time elb client:port target:port request_processing_time target_processing_time response_processing_time
elb_status_code target_status_code received_bytes sent_bytes request user_agent ssl_cipher ssl_protocol
target_group_arn trace_id domain_name chosen_cert_arn matched_rule_priority request_creation_time actions_executed
redirect_url""".split()  # an Application Load Balancer's access log, in AWS's order
S3 = """bucket_owner bucket time remote_ip requester request_id operation key request_uri http_status error_code
bytes_sent object_size total_time turn_around_time referer user_agent version_id""".split()
VPC = """version account_id interface_id srcaddr dstaddr srcport dstport protocol packets bytes start end action
log_status""".split()
ROUTE53 = """version query_timestamp hosted_zone_id query_name query_type response_code protocol edge_location
resolver_ip edns_client_subnet""".split()
RDS_AUDIT = "timestamp serverhost username host connectionid queryid operation database object retcode".split()


def rds_audit_words(text):
    return next(csv.reader([text], quotechar="'", escapechar="\\", doublequote=False))


def s3_post(out):
    return split_request(out)


# ---------------------------------------------------------------- which splitter reads which sourcetype

GLOG = r"^(?P<severity>[IWEF])(?P<date>\d{4}) (?P<time>[\d:.]+)\s+(?P<thread_id>\d+) (?P<file>[^:\s]+):(?P<line>\d+)\] (?P<message>.*)$"
MYSQL_LOG = r"^(?P<timestamp>\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?Z?|\d{6} [ \d]\d:\d\d:\d\d) (?:(?P<thread_id>\d+) )?\[(?P<level>\w+)\] (?P<message>.*)$"
DATE_TIME = r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:[.,]\d+)?|\d\d/\d\d/\d{4} +\d?\d:\d\d:\d\d(?:\.\d+)?|\d{4}-\d\d-\d\dT[\d:.]+[+-]\d\d:\d\d"

SPLITTERS = {
    "access_combined": access_rows,
    "activedirectory": active_directory_rows,
    "alternatives": regex_rows(r"^(?P<program>\S+) (?P<timestamp>\S+ \S+): (?P<message>.*)$"),
    "amazon-ssm-agent": ssm_rows, "amazon-ssm-agent-too_small": ssm_rows, "errors": ssm_rows, "errors-too_small": ssm_rows,
    "apache_error": regex_rows(r"^\[(?P<timestamp>[^\]]+)\] \[(?P<level>[^\]]+)\](?: \[client (?P<client>[^\]]+)\])? (?P<message>.*)$"),
    "auditd": audit_rows, "linux_audit": audit_rows,
    "aws:cloudwatchlogs": positional(ROUTE53),
    "aws:cloudwatchlogs:vpcflow": positional(VPC),
    "aws:elb:accesslogs": positional(ELB, shell_words, post=split_endpoints),
    "aws:rds:audit": positional(RDS_AUDIT, rds_audit_words),
    "aws:rds:error": regex_rows(MYSQL_LOG), "mysql:errorlog": regex_rows(MYSQL_LOG),
    "mysqld-8": regex_rows(MYSQL_LOG), "error-too_small": regex_rows(MYSQL_LOG),
    "aws:s3:accesslogs": positional(S3, shell_words, post=s3_post),
    "bash_history": lambda raw: [{"command": raw}],
    "bootstrap": bootstrap_rows, "cron-too_small": syslog_rows, "maillog-too_small": syslog_rows,
    "linux_secure": syslog_rows, "syslog": syslog_rows, "cloud-init": syslog_rows,
    "cisco:asa": asa_rows,
    "cloud-init-output": lambda raw: [{"output": raw}],
    "collectd": positional(["metric", "value", "unix_time"]),
    "config_file": config_file_rows,
    "dmesg": regex_rows(r"^(?:\[\s*(?P<uptime>[\d.]+)\] )?(?P<message>.*)$"),  # no uptime: a line's end
    "dpkg": dpkg_rows,
    "ess_content_importer": xml_doc_rows,
    "hardware": key_value_table,
    "history-2": apt_history_rows,
    "iis": positional(IIS, fragments=True),
    "linux:selinuxconfig": date_then_kv(UNIX_DATE),
    "localhost-5": regex_rows(r"^(?P<timestamp>\S+ \S+) (?P<level>[A-Z]+) \[(?P<thread>[^\]]+)\] (?P<logger>\S+) (?P<message>.*)$"),
    "msad:nt6:health": date_then_kv(DATE_TIME), "msad:nt6:siteinfo": date_then_kv(DATE_TIME),
    "out-3": regex_rows(r"^(?P<timestamp>\S+ \S+)\s+(?P<level>[A-Z]+) \((?P<logger>[^:)]+):(?P<line>\d+)\) - (?P<message>.*)$"),
    "osquery:info": glog_rows, "osquery:warning": glog_rows, "osquery_info": glog_rows, "osquery_warning": glog_rows,
    "pan:system": pan_rows, "pan:threat": pan_rows, "pan:traffic": pan_rows,
    "perfmonmk:process": perfmonmk_rows,
    "powershell:scriptexecutionsummary": kv_lines_rows,
    "script:getendpointinfo": date_then_kv(DATE_TIME), "script:listeningports": date_then_kv(DATE_TIME),
    "script:installedapps": installed_apps_rows,
    "time": time_rows,
    "web_ping": kv_only,
    "weblogic_access_combined": positional("date time cs_method ctx_ecid ctx_rid cs_uri sc_status bytes".split(),
                                           lambda t: t.split("\t")),
    "weblogic_stdout": weblogic_rows,
    "windowsupdatelog": positional("timestamp pid tid component message".split(), lambda t: t.split("\t")),
    "winhostmon": kv_lines_rows,
    "winregistry": timestamp_then_kv_lines,
    "yum-too_small": regex_rows(rf"^(?P<timestamp>{SYSLOG_TIME}) (?P<action>\w+): (?P<package>.*)$"),
    # command output, one row per line
    "bandwidth": table_rows, "cpu": table_rows, "interfaces": table_rows, "iostat": table_rows,
    "protocol": table_rows, "vmstat": table_rows, "netstat": table_rows,
    "df": table_rows, "lastlog": table_rows, "lsof": table_rows, "package": table_rows, "ps": table_rows,
    "top": table_rows, "who": table_rows, "userswithloginprivs": table_rows,
    # each line is its own event, the header too
    "openports": lambda raw: table_rows(raw if raw.split() == ["Proto", "Port"] else "Proto   Port\n" + raw),
}
for _st in ("mysql:connection:stats mysql:database mysql:instance:stats mysql:server:stats mysql:status "
            "mysql:table_io_waits_summary_by_index_usage mysql:tablestatus mysql:transaction:details "
            "mysql:transaction:stats mysql:user mysql:variables").split():
    SPLITTERS[_st] = date_then_kv(DATE_TIME)
for _st in "unix:listeningports unix:service unix:sshdconfig unix:update unix:uptime unix:useraccounts unix:version".split():
    SPLITTERS[_st] = date_then_kv(UNIX_DATE)


def rows(sourcetype, raw):
    s = sourcetype.lower()
    if raw.lstrip()[:1] == "{" and s != "config_file":
        return lenient_json_rows(raw)
    if s.startswith("xmlwineventlog"):
        return xml_rows(raw)
    if s.startswith("wineventlog"):
        return wineventlog_rows(raw)
    if s.startswith("perfmon:"):
        return timestamp_then_kv_lines(raw)
    if s.startswith("symantec:ep:"):
        return sep_rows(s, raw)
    if s.startswith("fgt_"):
        return fortigate_rows(raw)
    if s in SPLITTERS:
        return SPLITTERS[s](raw)
    raise Unreadable(f"no splitter for sourcetype {sourcetype}")


# ---------------------------------------------------------------- what no field holds

FORMAT_WORDS = set("""msg audit ASA user Installed application enumerated from server stratum offset delay ntpdate
Local Remote Port to for connection duration bytes src dst by access group Built Teardown translation Inbound denied
flags on interface Deny no connection ACL in use most used Starting SSL handshake with Device completed session request
resume previous terminated type code KEY VALUE Names Object Details Event Additional""".lower().split())
WORD = re.compile(r"[A-Za-z]+|[0-9]+")


def leftover(raw, event_rows):
    """The words of an event that are in no field's name or value, less the format's own words. Empty when every
    word of the event is in a field."""
    words = set()
    for r in event_rows:
        for k, v in r.items():
            words.update(WORD.findall(k.lower()))
            for x in v if isinstance(v, list) else [v]:
                if x not in (None, ""):
                    words.update(WORD.findall(str(x).lower()))
    for schema in SEP.values():
        for label, _ in schema:
            if label:
                words.update(WORD.findall(label.lower()))
    return " ".join(w for w in dict.fromkeys(WORD.findall(raw.lower())) if w not in words and w not in FORMAT_WORDS)
