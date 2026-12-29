# The Infino tools

[Back to the README](../README.md)


Hermes runs the [Infino MCP server](https://github.com/infino-ai/infino-mcp), started with `hermes infino mcp` from the `mcp_servers.infino` entry in `config.yaml`. Every tool's name starts with `infino_`, and none of them writes. Which ones there are depends on whether you're signed in:

- **Not signed in:** `infino_find`, `infino_read`, `infino_sql`, `infino_keyword_search`, `infino_semantic_search`, `infino_hybrid_search`, `infino_token_match`, `infino_exact_match`, `infino_count`, `infino_list_tables` and `infino_describe_table`, over the database on your machine. Memories are searched by meaning with `infino_hybrid_search` or `infino_semantic_search` on the `memory` table: a memory's vector is kept in a table of its own (`memory_vectors`), which the server pairs with `memory`. Only `memory` has vectors on your machine, so a search by meaning names it. `infino_read` gives a session's text back by its `session_id`. Rows the plugin writes while the server runs are read by the next call.
- **Signed in:** `infino_find` and the search, match, count, SQL and listing tools above, over your team's database in the cloud, and more on an account with Infino Cloud's agent tools ([below](#which-accounts-get-which-tools)). `memory`, `memory_history` and `skills` are searched by meaning where the account has embeddings; `conversations` and `traces` only if they were made with `INFINO_EMBED_TRANSCRIPTS=on`. The tools read only that database, whatever else your key can see.

In both modes:

- `infino_find` looks in every full-text column of a table: in `conversations`, a message's `content` and a tool's result (`tool_result`). Each match says which column held the words (`matched_in`).
- `infino_keyword_search`, `infino_token_match` and `infino_count` read one column. A call names it: in `conversations`, `content` for what was said and `tool_result` for what a tool returned. The server picks one when a call names none.
- `infino_hybrid_search` on a table without vectors ranks by keyword alone, and its result says so (`ranking: "keyword"`, and a `note`). `infino_semantic_search` is refused there.

The plugin tells the model which tables have vectors on this install, so it knows when a search by meaning is one, and what the text columns hold.

`infino_exact_match` needs a full-text indexed column: `content` and `tool_result` in `conversations`, `content` in `memory` and `memory_history`, `name` and `result` in `traces`, `description` and `content` in `skills`. Filter any other column, such as `author`, with `infino_sql`. A whole session is read back with `infino_sql` too:

```sql
SELECT seq, chunk, role, content, tool_name, tool_args, tool_result FROM conversations WHERE session_id = '<session id>' ORDER BY seq, chunk
```

### Which accounts get which tools

Signed in, the server asks Infino Cloud once, as it starts, whether the account has the agent tools on.

- **With the agent tools: 17 tools.** The nine base tools (`infino_keyword_search`, `infino_semantic_search`, `infino_hybrid_search`, `infino_token_match`, `infino_exact_match`, `infino_count`, `infino_sql`, `infino_list_tables` and `infino_describe_table`), and `infino_ask`, `infino_find`, `infino_join_keys`, `infino_describe_columns`, `infino_hydrate_status`, `infino_table_card`, `infino_validate` and `infino_cite`. A table that has not been optimized since it was made has no card yet (Infino Cloud answers 404 for it), so `infino_join_keys` finds no keys for it and `infino_describe_columns` has only its schema to go by.
- **Without them:** the nine base tools and `infino_find`. What takes the agent tools is not offered: `infino_ask`, `infino_join_keys`, `infino_describe_columns` and `infino_hydrate_status`.

Every `infino_sql`, `infino_keyword_search`, `infino_semantic_search` and `infino_hybrid_search` call the agent makes asks for each row's own link (`links: true`), which the plugin adds before the call runs. Over a table whose rows each have a link (a message's permalink, a page's URL) every row then comes back with it, so the answer cites each row as a link. A call that sets `links` itself is left as it is.

Either way no table is fixed: the server's instructions and tool descriptions cover every table of the database it reaches, so data your team keeps there beside the plugin's tables (a mailbox, tickets, documents) is routed to the right search, by meaning and through Infino Cloud's grader included. A call names the table it reads. `infino_read` is listed only where the server finds a table that holds documents, and none of the plugin's tables does in the cloud; on an account without the agent tools the server does not look at the other tables, so it may be listed there and still has nothing to read. A session is read with the `infino_sql` statement above.

The agent tools are a setting of your account on Infino Cloud, and Infino turns it on. New Infino Cloud accounts have it on by default as of December 2026; for an older account, ask Infino.

The server is started with `INFINO_MCP_READ_ONLY=1` and, signed in, `INFINO_MCP_SCOPE=database`. The launcher sets these itself, after everything else in the environment, so a setting in the `env` block can't widen them. It also starts the server with `INFINO_MCP_ASK=1`, so `infino_ask` is offered wherever the account has the agent tools; that one is a default, and `INFINO_MCP_ASK: "0"` in the block turns it off. The server's other settings can be added to the block.

The local database is written by the plugin with one release of the Infino engine and read by the server with a later one. The server only reads it. The server embeds a question for a search by meaning with the same model the plugin uses (all-MiniLM-L6-v2), on this machine's database and on a cloud table this machine embeds for. Its files are kept in `~/.hermes/cache/infino/embedding-model`, linked to the copy the plugin downloaded, so the server downloads nothing, and it starts loading the model as it starts wherever it will embed: on this machine's database, and on an account whose cloud tables this machine embeds for. On an account the cloud embeds for, the server never loads or downloads the model.

The Infino tools search the team database. Your personal data is searched with `infino_personal_search`, a tool of the plugin's own: keyword search over your personal memory, conversations and traces. The agent has it in your own sessions, and on a profile marked personal, but never in a group chat or on a shared profile. Once a session uses it, that session's conversation and traces stay personal. A memory the session saves still follows the memory rule: it's the team's unless it's about one person.

The API key reaches the server through its environment, never its command line. Hermes doesn't pass an MCP server's instructions to the model, so the plugin puts them in the system prompt, followed by its own note on the tables' columns and vectors.

Hermes's tool search shows the model only the name and first sentence of each MCP tool until the model asks for more. The installer turns it off, so the model has the Infino tools' full descriptions up front. On an install made by hand:

```bash
hermes config set tools.tool_search.enabled off
```
