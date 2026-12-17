# Your Infino account and API keys

[Back to the README](../README.md)

Without an account, everything stays on your machine. Sign in to share memory with your team: the plugin syncs to a team database everyone on the team uses, and to a personal database of your own.

## Signing in

```bash
hermes infino login
```

`login` asks how you want to sign in:

1. **Log in with an existing Infino account.** Give your email and password. `login` makes an API key for this machine and saves it. Leave the email empty to paste an API key you already have instead.
2. **Create a new Infino account.** Give your email. Infino mails you a link where you choose a password; then come back to the terminal and press Enter, and `login` signs you in as above.

`login` never creates an account unless you choose to. Before it creates or sends anything, it shows what it will upload and asks you to agree. Then it uploads what this machine has kept so far, and from then on each new memory, conversation, trace and skill as it happens. Your machine keeps its own copy.

The same choices as flags, for scripts:

```bash
hermes infino login --email dana@example.com          # an existing account (asks for the password)
hermes infino login --new-account                     # a new account
hermes infino login --api-key-file KEY --yes          # a key you have; --yes agrees to the upload
hermes infino login --team-database support-team      # a team database other than hermes-team
```

An alternate URL for the Infino cloud platform, such as a private VPC or on-premises deployment, can be specified with `--url $URL`.

### Signing in on several computers

Run `hermes infino login` on each one. Each machine gets its own key, and every machine you sign in on finds the same personal database.

### What the key `login` makes can do

Signed in with your email and password, `login` makes a key named `hermes-<host>` (this machine's host name) with exactly the access the plugin needs:

| | |
| --- | --- |
| **Databases** | The team database and your personal database, and no other. On a profile that [answers other people](#on-a-profile-that-answers-other-people), the team database alone |
| **Capabilities** | `read` and `write` rows, and `manage`: make those databases and their tables (your personal database on the first sign-in, the team's tables on the first sync) |

The key is shown once by the platform. `login` saves it in `$HERMES_HOME/infino/credentials.json`, readable only by you.

Your personal database is named after the team database and your account, such as `hermes-team-personal-3f9a1c2e8b7d4a6f0c5e9b1d2a7f3c8e`, so it is never anyone else's. To name it yourself, add `--personal-database <name>`; to keep personal data on this machine only, add `--no-personal-database`. If it can't be created, you are still signed in, and personal data stays on your machine.

### On a profile that answers other people

A profile answers people other than you once it serves a gateway (unless it is set `INFINO_PERSONAL_PROFILE=on`), a group chat, a room several people share or a message from another agent, or once Hermes saves a note about someone else in its `USER.md`. Its agent can read any key kept on the machine, and use it. So on such a profile, `login` makes a key that reaches the team database alone, and personal data stays on the machine. It refuses `--personal-database` and `INFINO_PERSONAL_DATABASE` there, and a key file whose key reaches any database besides the team's.

A profile that signed in before it first answered someone else may hold a key that reaches your personal database. The plugin's log then says so, `hermes infino status` shows a `key` line saying it reaches too much, and `login` stops. Run `hermes infino logout`, which revokes that key, then `hermes infino login`. For a key set as `INFINO_API_KEY`, replace it with one that reaches the team database alone, and unset `INFINO_PERSONAL_DATABASE`. Keep your personal memory on a profile only you talk to.

## Making a key yourself

If you sign in to Infino with Google or GitHub, you have no password for `login` to use. Make a key in the Infino console instead, at [platform.infino.ws/keys](https://platform.infino.ws/keys):

1. **Name** it after the machine, such as `hermes-laptop`.
2. **Capabilities:** leave `read`, `write` and `manage` on.
3. **Databases:** the key must reach the team database **and** your personal database, or setup fails when it makes the personal one. Pick a name for your personal database, such as `dana-personal`, and give the key the pattern `hermes-team|dana-personal` (the team database's name, `|`, your personal database's name). The pattern must match a database's whole name.
4. Save the key to a file, and sign in with it and the same personal database:

```bash
hermes infino login --api-key-file ~/infino.key --personal-database dana-personal
```

A key limited to the team database alone also works if you add `--no-personal-database`: your personal memory then stays on this machine.

Signing in with a key file notes, on this machine, the personal database the key signed in with: the one `--personal-database` named, or else the one `login` made for it. Signing in again with the same key and no `--personal-database`, after a `logout`, uses that database again; a different key gets a new one, because it may be another person's. Password sign-in doesn't need this: it names your personal database from your account.

### The key file

The file `--api-key-file` reads holds the key alone, on one line: the `inf_...` string the console showed, with nothing around it (no quotes, no `INFINO_API_KEY=`, no JSON). Whitespace around it is ignored.

### The sign-in file

`login` writes `$HERMES_HOME/infino/credentials.json` (owner read and write only). It is JSON:

```json
{
  "url": "https://api.platform.infino.ws",
  "team_database": "hermes-team",
  "personal_database": "hermes-team-personal-3f9a1c2e8b7d4a6f0c5e9b1d2a7f3c8e",
  "api_key": "inf_...",
  "key_name": "hermes-laptop",
  "email": "dana@example.com",
  "consented_at_ms": 1764950400000
}
```

`key_name` and `email` are there only when `login` made the key. You never need to edit this file: `logout` removes it.

## Signing out

```bash
hermes infino logout
```

`logout` asks for your password and revokes the key `login` made, so it stops working, then removes the sign-in from this machine. Add `--keep-key` to sign out without revoking it. Without a terminal, `logout` signs out and says the key still works.

What this machine keeps stays in `$HERMES_HOME/infino`, and anything not in the cloud yet goes up when you sign in again. A running Hermes keeps everything on this machine within half a minute.

## Rotating the key

```bash
hermes infino rotate
```

`rotate` asks for your password and replaces the key with a new one, with the same name and the same reach, and saves it. You stay signed in: a running Hermes's memory and recall use the new key within half a minute. Its Infino tools read the key once, when they start, so they use the new key after Hermes restarts (`hermes gateway restart`, then open chats again). The old key keeps working for a day (the platform's grace window): restart Hermes within the day. `--now` revokes the old key at once, so the Infino tools of a running Hermes stop working until it restarts. You can also rotate a key in the console; then sign out and in again with the new one.

## When the config or `.env` sets these

If a URL, team database, personal database or key is set in the config block or `.env`, it takes precedence over a sign-in (see [Settings](settings.md)). `login` uses the team and personal database set there. If one of those settings differs from what `login` would use, `login` stops before it creates or sends anything, and names the variable and where it's set. A personal database set to the team database counts as not set. A URL must start with `https://` or `http://`. `logout` and `rotate` act only on a sign-in `login` saved; a key set in the config or `.env` is changed where it is set.

To add a personal database later without signing in again, run `hermes config set INFINO_PERSONAL_DATABASE <name>`, with a name that's yours alone. The next sync creates it, or uses it as it is if a database by that name already exists. A Hermes that's already running uses it after a restart.

A running Hermes picks up a sign-in within half a minute. The Infino tools switch to the cloud when Hermes restarts. Until then they search your machine's copy, which has everything too.
