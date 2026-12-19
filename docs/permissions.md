# Permissions

[Back to the README](../README.md)

The platform controls access for each database. It doesn't rely on the agent's prompt or the MCP server. Each team shares a team database, and each person also has a personal database. Every person and every bot has its own key, and a key can only reach the databases it was given.

```mermaid
flowchart LR
  M["A person's machine<br/>key hermes-#60;host#62;<br/>read, write, manage"]
  G["A bot or shared gateway<br/>its own key, made by an admin<br/>read, write; never personal"]
  PD[("Personal database<br/>one person's memory and<br/>work marked personal")]
  TD[("Team database<br/>work, team memory, skills<br/>the only one the MCP tools read")]
  M -- reaches --> PD
  M -- reaches --> TD
  G -- reaches --> TD
```

Anything that answers other people (a gateway, a group chat, another agent) gets a key for the team database only, because an agent can read any key on its machine.

## Keys, agents and storage

**Keys**

- `hermes infino login` makes a key for each machine, with only the databases and permissions it needs
- Revoking one key doesn't affect any other. `rotate` swaps in a new key.
- The MCP server gets the key from its environment, never from its command line

**Agents**

- The MCP tools can only read, and only the team database, even if the key can reach more
- Searching personal memory is a separate tool that only works in the owner's own sessions, never in a group chat
- Notes from a group chat are only recalled in that chat. Webhooks work the same way.

**Storage**

- Each database has its own folder in storage, and its server gets a short-lived credential for that folder only
- You can use your own bucket and your own encryption key (CMEK). Revoke the key and Infino can't read the data anymore.
- Infino Cloud is SOC 2 Type II


Two things the platform doesn't enforce yet, which [Running a fleet](fleet.md#what-the-platform-does-not-enforce-yet) also says. The plugin fills in each row's `author`, but it isn't tied to the key that wrote the row. And any member of an organization can make a console key that reaches every database in it.
