# Security investigation logs

Logs from 34 separate security investigations. Each table is one investigation with its own network, machines and time period. Never join or combine tables.

## Tables

- `hunt_01` to `hunt_26`: Windows event logs from one small network each, collected while one attack behaviour was carried out. Channels include Security, Sysmon, PowerShell and System.
- `chain_01` to `chain_06`: logs of a longer attack with several stages.
- `network_flows`: network flows measured by CICFlowMeter, one row per flow, with a `Label` column.
- `mailbox`: a company mailbox, one row per email.

## How to read the Windows logs

Field names are the ones the logging software wrote. `Channel` is the Windows log an event came from and `EventID` the kind of event within it. `Message` is the full event text. The other columns are the values parsed from it, and each kind of event fills only its own. Column names are case-sensitive, so quote them in SQL: `"EventID"`, `"@timestamp"`.

## How to read the logs

### Every table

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

### `hunt_*`, `chain_*`

- A MITRE ATT&CK tactic is the goal a technique serves. First identify the technique, then give a tactic MITRE ATT&CK lists for that exact technique. Do not give a tactic MITRE does not list for it, even if the attack as a whole had another goal.
- The initial access technique is how the attacker first got into the network, and is one MITRE lists under Initial Access (TA0001). A user opening the file is User Execution, which belongs to Execution, not Initial Access.
- Each table is its own investigation on its own network. Never combine tables.
- A row is one Windows event. `EventID` says what kind and has a meaning only within its `Channel`. `Message` holds the full event text and its first line says what happened.
- An "Operational" event ID means the `Channel` Microsoft-Windows-Sysmon/Operational, unless the question names another log, such as PowerShell or WMI-Activity.
- `Hostname` is the machine the event happened on. `host`, where present, can be the server that collected it.
- Each kind of event fills only its own columns. List the `Channel` and `EventID` pairs with counts first, then read the columns the relevant kind fills.
- Follow a process by its GUID, since process numbers are reused.
- Paths, program names and accounts vary in upper and lower case. Compare them in lower case.
- Most events are normal background activity. Look for the program, target and access that do not fit it, and check them in the log before naming a technique.
- Name the MITRE ATT&CK technique for what the log shows being done, with the sub-technique where one fits.
- A detection query filters on `Channel`, `EventID` and the values that set the attack apart from normal activity. Run it and check that it returns the attack events and not most of the log.

### `network_flows`

- A row is one network flow. `Label` is `Benign` or the name of the attack.

### `mailbox`

- A row is one email. `from_domain` is the sender's domain and `reply_to` where an answer goes. Phishing senders imitate a known company's domain with swapped or added characters.

## What each table holds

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
