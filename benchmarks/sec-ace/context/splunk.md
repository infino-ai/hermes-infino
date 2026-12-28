# Splunk Boss of the SOC (BOTS) security logs, versions 1, 2 and 3

Security logs from three simulated companies, published by Splunk for its Boss of the SOC exercise (CC0). Each version is a separate environment and time period. Never join tables of different versions.

## How tables are named

`botsv<version>_<log type>`. The prefix is the Splunk index and the rest is the Splunk sourcetype: `index=botsv1 sourcetype=stream:http` is the table `botsv1_stream_http`. The exact original sourcetype is in the `sourcetype` column. Some tables hold several related sourcetypes:

- `*_wineventlog`: every Windows event log channel (Security, System, Application, AppLocker).
- `*_sysmon`: Microsoft Sysmon events. `event_id` 1 is process creation, 3 network connection, 7 image load, 11 file create, 13 registry value set.
- `*_perfmon`: Windows performance counters.
- `*_symantec_ep`: Symantec Endpoint Protection logs.
- `*_fortigate`: Fortinet firewall traffic, UTM and event logs.
- `*_web_access`: Apache and WebLogic access logs.
- `*_linux_audit`: Linux audit daemon.
- `*_other`: small sourcetypes that have no table of their own. Filter on `sourcetype`.

## Environments

- `botsv1`: Wayne Enterprises, August 2016. Its public website is imreallynotbatman.com. Two incidents: a website defacement and a ransomware infection on a workstation.
- `botsv2`: Frothly, a brewery, August 2017 (domain froth.ly). Includes MySQL, Windows, Linux, macOS, firewall, email and web logs.
- `botsv3`: Frothly, August 2018. Adds AWS (CloudTrail, VPC flow, ELB, S3, RDS), Microsoft 365, Azure AD, osquery, Code42 and Cisco ASA logs.

## Columns every table has

- `time`: event time, UTC.
- `host`: the machine that reported the event. `source`: the file or feed it came from. `sourcetype`: the Splunk sourcetype.
- `raw`: the full original event text. It always holds everything, including fields that have no column.

The other columns are fields taken from the event, in lower snake case: `src_ip`, `dest_ip`, `dest_port`, `uri_path`, `http_user_agent`, `command_line`, `parent_command_line`. Nested JSON names are joined with `_`: `userIdentity.userName` is `user_identity_user_name`. A field that held several values is a JSON array as text. Tables without extra columns (for example syslog) have only `raw`.

`stream_*` tables are network traffic captured from the wire, one row per flow or request. `stream_smtp` holds email, including subject, sender, recipients, body and attachment names. `stream_http` holds requests and responses, including form data and headers.

`botsv3_index_times` holds, for every version 3 event, when Splunk indexed it: `time` is the event's own time and `index_time` is when it was indexed (`_indextime` in Splunk). `host`, `source` and `sourcetype` are the same as in the event's own table.

## How to read the logs

### Every table

- `time` is when the event happened, in UTC. Convert before answering in another time zone.
- `raw` holds the whole original event. When no column has what you need, search `raw` before concluding it is not logged.
- The versions are separate environments. Never join or combine tables of different versions.
- A row is one logged event, not one user, file, machine or attack. Count distinct values when asked how many of those there are.
- A record with long text is stored as several rows, numbered from 0 in a `chunk` column. Where a table has one, add `chunk = 0` when you count or total records, and leave it out when you search the text.
- One machine appears under several names: a short name, a full domain name, an IP address, in upper or lower case. Compare names without case and match on the short name.
- The same action is often in several logs. Confirm an answer in a second log where one covers it, and trust the logs over what you remember.
- Report a logged value, such as a path, address, hash or file name, exactly as the log records it, with its punctuation and symbols. Do not expand, shorten or reword it.
- Give only the answer itself, in its shortest common form. Do not add a description, a second name, a product edition or anything in brackets. Name a company without endings such as Corp., Inc. or Ltd.
- Give the name of a person, machine, program, title or list, not its ID, number or code, unless the question asks for the ID. When only the ID is logged, look up the name it stands for.
- Give a number on its own, in the unit the question asks for.
- When the question says how to write the answer, that comes before these rules.
- Commands, mail bodies and form data can be base64 or URL encoded. Decode them before searching for plain text.

### `*_wineventlog`

- `event_code` says what happened: 4624 logon, 4625 failed logon, 4688 process started, 4689 process ended, 4720 account created, 4732 member added to a local group, 7045 service installed.
- An `event_code` has a meaning only within its channel. The channel is in `source`, such as WinEventLog:Security.

### `*_sysmon`

- `event_id` says what happened: 1 process started, 2 file creation time changed, 3 network connection, 5 process ended, 7 image loaded, 8 remote thread, 11 file created, 13 registry value set.
- `image` is the program and `command_line` how it was run. `parent_image` and `parent_command_line` are what started it. Follow a process by `process_guid`, since `process_id` is reused.
- `hashes` holds several hashes in one value, such as MD5=...,SHA256=.... Search inside it.

### `*_osquery_results`

- `name` is the scheduled query a row came from, and only that query's `columns_*` are filled. List the distinct `name` values first.
- `action` is `added` when a result appeared and `removed` when it went away. Use `added` or `snapshot` rows for what was present.
- A machine has several network interfaces, physical and virtual, each with its own address. Look at all of them before choosing one.

### `*_aws_cloudtrail`

- The caller is `user_identity_user_name`, and the key used is `user_identity_access_key_id`. An assumed role has no user name: use `user_identity_arn`.
- A call failed when `error_code` is set. A row without it succeeded. `error_message` says what was refused.
- `event_source` is the AWS service, `event_name` the call and `source_ipaddress` where it came from.

### `*_stream_tcp`, `*_stream_http`, `*_stream_dns`, `*_stream_smtp`, `*_stream_ip`, `*_stream_udp`

- `src_ip` is the client that opened the connection and `dest_ip` the server. `bytes_in` is sent by the client and `bytes_out` by the server.

### `*_stream_smtp`

- A row is one mail flow and can hold several messages, recipients or attachments. The addresses are in `sender_email` and `receiver_email`, attachment names in `attach_filename`, and the body in `content`.

### `*_stream_http`

- Report a web page as its full URL: scheme, host and path.
- `form_data` holds what a visitor submitted, and `http_referrer` is the page they came from.

### `*_symantec_ep`

- `begin` and `end` are when the activity happened. `time` is when it was reported, which can be later.

### `*_winregistry`

- `key_path` is the key, `data` its value, `process_image` the program that touched it and `registry_type` what it did.

### `botsv3_index_times`

- `index_time` is when Splunk stored an event and `time` when it happened. The delay is `index_time` minus `time`.
