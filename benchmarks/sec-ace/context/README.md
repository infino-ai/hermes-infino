# Security logs

Logs from two sources:

- **Splunk's Boss of the SOC**, in the tables `botsv1_*`, `botsv2_*` and `botsv3_*`: three simulated companies, one table per log type.
- **34 separate investigations**, in the tables `hunt_*`, `chain_*`, `network_flows` and `mailbox`: one table each.

Each company and each investigation is its own network, machines and time period. Never join or combine tables across them.

A table loaded from a bucket has the bucket's name in front: `hunt_01` from the bucket `my-bucket` is `my_bucket_hunt_01`.

## Splunk tables

`botsv<version>_<log type>`. The prefix is the Splunk index and the rest is the Splunk sourcetype: `index=botsv1 sourcetype=stream:http` is the table `botsv1_stream_http`. The exact original sourcetype is in the `sourcetype` column. Some tables hold several related sourcetypes:

- `*_wineventlog`: every Windows event log channel (Security, System, Application, AppLocker).
- `*_sysmon`: Microsoft Sysmon events. `event_id` 1 is process creation, 3 network connection, 7 image load, 11 file create, 13 registry value set.
- `*_perfmon`: Windows performance counters.
- `*_symantec_ep`: Symantec Endpoint Protection logs.
- `*_fortigate`: Fortinet firewall traffic, UTM and event logs.
- `*_web_access`: Apache and WebLogic access logs.
- `*_linux_audit`: Linux audit daemon.
- `*_stream_*`: network traffic captured from the wire, one row per flow or request.
- `*_stream_smtp`: email, including subject, sender, recipients, body and attachment names.
- `*_stream_http`: web requests and responses, including form data and headers.
- `botsv3_index_times`: for every version 3 event, when Splunk indexed it. `time` is the event's own time and `index_time` is when it was indexed (`_indextime` in Splunk). `host`, `source` and `sourcetype` are the same as in the event's own table.

### Companies

- `botsv1`: Wayne Enterprises, August 2016. Its public website is imreallynotbatman.com. Two incidents: the Po1s0n1vy group defacing the website, and a Cerber ransomware infection on a workstation.
- `botsv2`: Frothly, a brewery, August 2017 (domain froth.ly). Includes MySQL, Windows, Linux, macOS, firewall, email and web logs. The incident: spearphishing, then lateral movement inside the network.
- `botsv3`: Frothly, August 2018. Adds AWS (CloudTrail, VPC flow, ELB, S3, RDS), Microsoft 365, Azure AD, osquery, Code42 and Cisco ASA logs. The incidents are in AWS: cryptomining, abuse of S3 storage and a compromised IAM account.

### Columns every Splunk table has

- `time`: event time, UTC.
- `host`: the machine that reported the event. `source`: the file or feed it came from. `sourcetype`: the Splunk sourcetype.

Every other column is one field of the event, named as the log names it, in lower snake case: `src_ip`, `dest_ip`, `uri_path`, `command_line`, `parent_command_line`. Nested names are joined with `_`: `userIdentity.userName` is `user_identity_user_name`. A field named `time`, `host`, `source` or `sourcetype` has `event_` in front: `event_host`. A field that holds several values, or repeats in one event, is a JSON array as text. Each kind of event fills only its own columns.

Tables of command output (`*_ps`, `*_top`, `*_netstat`, `*_df`, `*_lsof`, `*_who`, `botsv3_perfmon` and the like) have one row per line of the output, as Splunk's multikv reads them, so one run of the command is several rows with the same `time` and `host`.

## Investigation tables

- `hunt_01` to `hunt_26`: Windows event logs from one small network each, collected while one attack behaviour was carried out. Channels include Security, Sysmon, PowerShell and System.
- `chain_01` to `chain_06`: logs of a longer attack with several stages.
- `network_flows`: network flows measured by CICFlowMeter, one row per flow, with a `label` column.
- `mailbox`: a company mailbox, one row per email.

### Columns of the Windows logs

`channel` is the Windows log an event came from and `eventid` the kind of event within it. `message` is the full event text. The other columns are the values parsed from it, and each kind of event fills only its own.

Column names in Infino are in lower case. The original log file writes them as the logging software did: `channel` is `Channel` there, `eventid` is `EventID`, `message` is `Message` and `timestamp` is `@timestamp`. Where the original has two columns that differ only in case, one of them has a number at the end in Infino, such as `version_2`.

## How to read the logs

### Every table

- A row is one logged event, not one user, file, machine or attack. Count distinct values when asked how many of those there are.
- One machine appears under several names: a short name, a full domain name, an IP address, in upper or lower case. Compare names without case and match on the short name.
- The same action is often in several logs. Confirm an answer in a second log where one covers it, and trust the logs over what you remember.
- Report a logged value, such as a path, address, hash, file name or a line of a file, exactly as the log records it: every character from the start, with its punctuation and symbols. Do not expand, shorten or reword it.
- Give one answer, the answer itself, unless the question asks for several. Do not add a description, an explanation, a second name, a product edition or anything in brackets.
- Give a name whole, as its owner writes it, not the short form a log, a URL or a file name uses for it: a release's full codename, a company's full name. Leave off endings such as Corp., Inc. or Ltd.
- Give the name of a person, machine, program, title or list, not its ID, number or code, unless the question asks for the ID. When only the ID is logged, look up the name it stands for.
- Give a number on its own, in the unit the question asks for.
- When the question says how to write the answer, that comes before these rules.
- Commands, mail bodies and form data can be base64 or URL encoded. Decode them before searching for plain text.
- A long text is stored as several rows, numbered in `chunk`, and `start_line` and `end_line` say which of its lines each row holds. A text over 60 lines is cut into windows of 60 lines that start every 50 lines. A row whose `start_line` is lower than the previous row's `end_line` starts a new window, and its lines from `start_line` to that `end_line` repeat ones already counted: leave them out when you measure a whole text, such as its length. A row whose `start_line` equals the previous row's `end_line` is the next piece of the same line and repeats nothing.

### `botsv1_*`, `botsv2_*`, `botsv3_*`

- `time` is when the event happened, in UTC. Cut days in UTC, unless the question asks for another time zone.
- Give a time of day in the local time of the machine that logged the event, not UTC, unless the question names a time zone. `time` is UTC: find the machine's offset from a log that records its local time, and convert.
- The versions are separate environments. Never join or combine tables of different versions.

### `*_wineventlog`

- `message` is the event's whole Message text. Each `Name: value` line in it is also its own column, named by its section and name: `Account Name` under `New Logon:` is `new_logon_account_name`. A line of prose or a numbered list line stays in `message` only.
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
- `event_source` is the AWS service, `event_name` the call and `source_ip_address` where it came from.

### `*_stream_*`

- `src_ip` is the client that opened the connection and `dest_ip` the server. `bytes_in`, where present, is sent by the client and `bytes_out` by the server.
- For total traffic, sum `bytes`, where present. It already holds `bytes_in` plus `bytes_out`, so never add those to it.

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

### `hunt_*`, `chain_*`

- The original log file has its own column names: `timestamp` is `@timestamp` there. In a query meant to run on the original file, use its names.
- A MITRE ATT&CK tactic is the goal a technique serves. First identify the technique, then give a tactic MITRE ATT&CK lists for that exact technique. Do not give a tactic MITRE does not list for it, even if the attack as a whole had another goal.
- The initial access technique is how the attacker first got into the network, and is one MITRE lists under Initial Access (TA0001). A user opening the file is User Execution, which belongs to Execution, not Initial Access.
- Each table is its own investigation on its own network. Never combine tables.
- A row is one Windows event. `eventid` says what kind and has a meaning only within its `channel`, so filter on both. `message`, where present, holds the full event text and its first line says what happened.
- To count processes that started, keep the rows where `channel` is 'Microsoft-Windows-Sysmon/Operational' and `eventid` = 1. A process ended where `eventid` = 5 in the same channel.
- The Security log records process starts too, where `channel` is 'Security' and `eventid` = 4688. Count from one of the two channels, never both, or a process can count twice.
- Count processes by distinct `processguid`, where present. Windows reuses the numbers in `processid`.
- `timestamp` and `utctime` are in UTC. `eventtime`, where present, is the machine's local time, hours behind UTC, so do not compare it with them.
- An "Operational" event ID means the `channel` Microsoft-Windows-Sysmon/Operational, unless the question names another log, such as PowerShell or WMI-Activity.
- `hostname` is the machine the event happened on. `host`, where present, can be the server that collected it.
- Each kind of event fills only its own columns. List the `channel` and `eventid` pairs with counts first, then read the columns the relevant kind fills.
- Paths, program names and accounts vary in upper and lower case. Compare them in lower case.
- Most events are normal background activity. Look for the program, target and access that do not fit it, and check them in the log before naming a technique.
- Name the MITRE ATT&CK technique for what the log shows being done, with the sub-technique where one fits. Answer a technique or a tactic with its ID only, such as T1059.003 or TA0002, not its name or a description.
- A detection query filters on `channel`, `eventid` and the values that set the attack apart from normal activity. Run it and check that it returns the attack events and not most of the log.

### `network_flows`

- A row is one network flow. `label` is `Benign` or the name of the attack.
- The table has 500 flows. Its other 80 columns are numeric measurements of each flow.

### `mailbox`

- A row is one email, with the columns `id`, `from_addr`, `from_domain`, `subject`, `reply_to`, `x_mailer` and `body`. There are 20,137 emails.
- `from_domain` is the sender's domain and `reply_to` where an answer goes. A `reply_to` domain that differs from `from_domain` is a sign of spoofing.
- Phishing senders imitate a known company's domain with swapped or added characters.
- Typosquatting here means every domain that imitates a known brand's: a misspelled brand, such as a digit for a letter (`micr0soft-verify.com`), and a correctly spelled brand with a word added (`github-security.org`). Count both when a question asks about typosquatting.
- An `x_mailer` of PHPMailer or a bulk mail client, and an urgent subject line, are signs of phishing.

## What each investigation holds

- `chain_01`: 2020-05-02T02:55:26 to 2020-05-02T03:28:20. Machines: nashua.dmevals.local, newyork.dmevals.local, scranton.dmevals.local, utica.dmevals.local. Main logs: Microsoft-Windows-Sysmon/Operational, Security, security, Microsoft-Windows-PowerShell/Operational, Windows PowerShell.
- `chain_02`: 2020-05-02T07:54:05 to 2020-05-02T08:29:23. Machines: nashua.dmevals.local, newyork.dmevals.local, scranton.dmevals.local, utica.dmevals.local. Main logs: Microsoft-Windows-Sysmon/Operational, Windows PowerShell, Microsoft-Windows-PowerShell/Operational, Security, security.
- `chain_03`: 2021-08-02T13:05:32 to 2021-08-02T13:32:54. Main logs: Security.
- `chain_04`: 2022-05-13T08:54:06 to 2022-05-13T08:54:11. Main logs: Microsoft-Windows-Sysmon/Operational.
- `chain_05`: 2023-08-15T09:53:46 to 2023-08-15T10:07:54. Machines: mkt01.pandalab.com. Main logs: Microsoft-Windows-Sysmon/Operational, Microsoft-Windows-PowerShell/Operational, Security, Windows PowerShell, Application.
- `chain_06`: 2019-05-12T12:58:22 to 2019-05-14T23:47:44. Machines: acct001.shire.com, hfdc01.shire.com, hr001.shire.com, it001.shire.com. Main logs: Microsoft-Windows-Sysmon/Operational, Windows PowerShell, Security, Microsoft-Windows-PowerShell/Operational, System.
- `hunt_01`: 2020-06-10T02:50:56 to 2020-06-10T02:52:56. Machines: mordordc.mordor.local, workstation5.mordor.local, workstation6.mordor.local. Main logs: Microsoft-Windows-Sysmon/Operational, Security, Microsoft-Windows-WMI-Activity/Operational, System.
- `hunt_02`: 2020-09-21T22:58:30 to 2020-09-21T22:59:53. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6.theshire.local. Main logs: Windows PowerShell, Microsoft-Windows-PowerShell/Operational, Microsoft-Windows-Sysmon/Operational, Security, security.
- `hunt_03`: 2020-09-21T17:09:44 to 2020-09-21T17:13:25. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6.theshire.local. Main logs: Windows PowerShell, Microsoft-Windows-PowerShell/Operational, Microsoft-Windows-Sysmon/Operational, Security, security.
- `hunt_04`: 2020-09-20T21:08:28 to 2020-09-20T21:10:07. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6, workstation6.theshire.local. Main logs: Microsoft-Windows-Sysmon/Operational, security, Windows PowerShell, Microsoft-Windows-PowerShell/Operational, Security.
- `hunt_05`: 2020-07-22T04:00:48 to 2020-07-22T04:05:03. Machines: mordordc.mordor.local, workstation5.mordor.local, workstation6.mordor.local. Main logs: Microsoft-Windows-Sysmon/Operational, Security, Microsoft-Windows-PowerShell/Operational, Windows PowerShell, Microsoft-Windows-WMI-Activity/Operational.
- `hunt_06`: 2020-10-22T18:32:43 to 2020-10-22T18:34:01. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6.theshire.local, workstation7.theshire.local. Main logs: Windows PowerShell, Microsoft-Windows-PowerShell/Operational, Microsoft-Windows-Sysmon/Operational, Security, Microsoft-Windows-WMI-Activity/Operational.
- `hunt_07`: 2020-09-04T20:09:40 to 2020-09-04T20:10:49. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6.theshire.local. Main logs: Microsoft-Windows-Sysmon/Operational, Security, Windows PowerShell, Microsoft-Windows-PowerShell/Operational, Microsoft-Windows-WMI-Activity/Operational.
- `hunt_08`: 2020-08-07T14:32:25 to 2020-08-07T14:35:26. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6.theshire.local. Main logs: Windows PowerShell, Microsoft-Windows-PowerShell/Operational, Security, Microsoft-Windows-Sysmon/Operational, Microsoft-Windows-WMI-Activity/Operational.
- `hunt_09`: 2020-09-20T21:08:28 to 2020-09-20T21:10:07. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6, workstation6.theshire.local. Main logs: Microsoft-Windows-Sysmon/Operational, security, Windows PowerShell, Microsoft-Windows-PowerShell/Operational, Security.
- `hunt_10`: 2019-12-25T04:52:02 to 2019-12-25T04:53:55. Machines: acct001.shire.com, file001.shire.com, hfdc01.shire.com, hr001.shire.com, it001.shire.com. Main logs: Microsoft-Windows-Sysmon/Operational, security, Windows PowerShell, Microsoft-Windows-PowerShell/Operational, Security.
- `hunt_11`: 2019-05-18T20:36:46 to 2019-05-18T20:37:58. Machines: hfdc01.shire.com, hr001.shire.com, it001.shire.com. Main logs: Microsoft-Windows-Sysmon/Operational, Security, Windows PowerShell, Microsoft-Windows-PowerShell/Operational, Microsoft-Windows-Windows Firewall With Advanced Security/Firewall.
- `hunt_12`: 2020-10-09T22:30:01 to 2020-10-09T22:32:56. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6.theshire.local. Main logs: Microsoft-Windows-Sysmon/Operational, Security, System, Windows PowerShell, Microsoft-Windows-WMI-Activity/Operational.
- `hunt_13`: 2020-09-22T08:37:48 to 2020-09-22T08:39:44. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6.theshire.local. Main logs: Microsoft-Windows-Sysmon/Operational, security, Security, Microsoft-Windows-TaskScheduler/Operational, Microsoft-Windows-TerminalServices-RemoteConnectionManager/Operational.
- `hunt_14`: 2020-09-22T06:16:00 to 2020-09-22T06:18:48. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6.theshire.local. Main logs: Microsoft-Windows-Sysmon/Operational, Windows PowerShell, Microsoft-Windows-PowerShell/Operational, security, Security.
- `hunt_15`: 2020-09-20T16:16:09 to 2020-09-20T16:18:21. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6, workstation6.theshire.local. Main logs: Microsoft-Windows-Sysmon/Operational, Windows PowerShell, security, Microsoft-Windows-PowerShell/Operational, Security.
- `hunt_16`: 2020-09-02T01:43:31 to 2020-09-02T01:46:53. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6.theshire.local. Main logs: Microsoft-Windows-Sysmon/Operational, Security, Microsoft-Windows-PowerShell/Operational, Windows PowerShell, Microsoft-Windows-WMI-Activity/Operational.
- `hunt_17`: 2020-10-09T21:33:19 to 2020-10-09T21:36:51. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6.theshire.local. Main logs: Microsoft-Windows-Sysmon/Operational, Security, Microsoft-Windows-PowerShell/Operational, Windows PowerShell, Microsoft-Windows-WMI-Activity/Operational.
- `hunt_18`: 2020-09-22T08:11:18 to 2020-09-22T08:12:47. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6.theshire.local. Main logs: Microsoft-Windows-Sysmon/Operational, Windows PowerShell, Microsoft-Windows-PowerShell/Operational, security, Security.
- `hunt_19`: 2020-09-20T16:16:09 to 2020-09-20T16:18:21. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6, workstation6.theshire.local. Main logs: Microsoft-Windows-Sysmon/Operational, Windows PowerShell, security, Microsoft-Windows-PowerShell/Operational, Security.
- `hunt_20`: 2020-09-22T18:53:04 to 2020-09-22T18:54:15. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6.theshire.local. Main logs: Microsoft-Windows-Sysmon/Operational, security, Security.
- `hunt_21`: 2020-09-22T08:11:18 to 2020-09-22T08:12:47. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6.theshire.local. Main logs: Microsoft-Windows-Sysmon/Operational, Windows PowerShell, Microsoft-Windows-PowerShell/Operational, security, Security.
- `hunt_22`: 2019-05-18T20:19:19 to 2019-05-18T20:20:44. Machines: hfdc01.shire.com, hr001.shire.com, it001.shire.com. Main logs: Microsoft-Windows-Sysmon/Operational, Security, Windows PowerShell, Microsoft-Windows-PowerShell/Operational, Microsoft-Windows-WMI-Activity/Operational.
- `hunt_23`: 2020-09-04T20:43:07 to 2020-09-04T20:49:42. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6.theshire.local. Main logs: Microsoft-Windows-Sysmon/Operational, security, Security, Windows PowerShell, Microsoft-Windows-PowerShell/Operational.
- `hunt_24`: 2020-08-07T18:32:07 to 2020-08-07T18:33:58. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6.theshire.local. Main logs: Windows PowerShell, Microsoft-Windows-PowerShell/Operational, Microsoft-Windows-Sysmon/Operational, Security, Microsoft-Windows-WMI-Activity/Operational.
- `hunt_25`: 2020-09-21T04:14:38 to 2020-09-21T04:16:01. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6, workstation6.theshire.local. Main logs: Security, Microsoft-Windows-Sysmon/Operational, Windows PowerShell, Microsoft-Windows-PowerShell/Operational, security.
- `hunt_26`: 2020-10-12T22:32:48 to 2020-10-12T22:35:43. Machines: mordordc.theshire.local, workstation5.theshire.local, workstation6.theshire.local. Main logs: Microsoft-Windows-Sysmon/Operational, Security, security, System.
