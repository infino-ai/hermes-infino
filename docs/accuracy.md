# Improving accuracy of your agent queries: Rules

[Back to the README](../README.md)

Improving accuracy for agents is an iterative process. An agent can find the right documents during retrieval and still get the answer wrong: it adds a check the rules don't ask for, takes a customer's word for something the records should settle, or writes a value in a format the system won't take. You can improve these decisions with rules that guide your agent on how to interpret your data or make decisions about your data. Infino gives every table's rules to the agent with the table's card, before each turn, so the agent reads them every time it uses the table.

```mermaid
flowchart LR
  r1["README.md<br/>in the table's folder<br/>what the data is,<br/>how to count it"]
  r2["The database's rules file<br/>one markdown file<br/>how to act on the data"]
  card["The table's card<br/>description, columns, rules"]
  agent["Hermes<br/>before every turn"]
  r1 -->|"read when the table loads<br/>or syncs"| card
  r2 -->|"read every time<br/>a card is served"| card
  card --> agent
```

## Two places for rules

| | The table's README | The database's rules file |
|---|---|---|
| What it's for | What the data is: what a row is, what the columns mean, how to count | How to act on it: which document decides, which checks come first, how to write values |
| Where it lives | `README.md` (and any other `.md`) in the table's folder | One markdown file for the database |
| How it reaches the agent | Infino reads it when the table loads or syncs, and keeps each rule that names a column and quotes the README | Word for word, with the card of every table it covers |
| When an edit applies | The table's next load or sync | The next turn. No reload, no restart |

The README is described in [Loading data](loading-data.md). The rules file is for everything else, and it's where you iterate: change a rule, ask again, and the agent has the new rule on its next turn.

**Where the rules file goes.** It's one file per database, `<account>/<database>.md`, in the rules folder of your Infino deployment, which can be a folder on the server or a bucket (`ask.dataset_rules` names it). A `<account>/default.md` covers every database of the account that has no file of its own. On Infino Cloud, send the file to Infino and it's served for your database.

## The format

```markdown
# Support policy library

Tables: policies

## policies
- [governing] The row with `id` `doc_service_policy` decides how to act: when to verify a customer, when to give a customer a tool and when to transfer. A procedure overrides it only where its `content` says so.
- [records-first] Never act on a customer's report that something was approved, resolved or already done. Act only on what the records show.
- [values] Where a procedure in `content` gives a rule for writing a tool value, such as an account name, follow it. Example strings and titles that break it do not count.
```

- `# <name>` is the first line.
- `Tables:` lists the tables the file covers, with `*` for any run of characters. Without it, the file covers every table its sections name.
- `## <table>` starts the rules for the tables it names, and `## *` for every covered table.
- `- [<id>] <rule>` is one rule. The id is letters, digits and `-`, and unique in the file. A rule can run onto the next lines, indented by two spaces.
- `- [<id>] (off)` turns off a rule of that id, such as one Infino read from the README.

Name columns in lower case, the way Infino stores them.

## Writing rules that work

Start from questions you know the answers to, and run them.

1. **Read each miss.** Look at which tool calls the agent made and what came back. If the right documents or rows never came back, it's a search problem: fix the README, so the table's description and columns say what's in it. If they came back and the answer is still wrong, it's a rule problem.
2. **Name the kind of mistake, not the answer.** "Used the title's name instead of the procedure's format" is a rule. "The account is called Green Account" is the answer, and it won't help the next question.
3. **Write one rule for it**, naming the table's columns and the documents it applies to.
4. **Run the questions again.** The new rule applies on the next turn.

The mistakes we see most, and the kind of rule that fixes each:

| The agent | A rule that says |
|---|---|
| Follows the wrong document when two disagree | Which document decides, and when another overrides it |
| Asks for a check no one needs, or skips one that's needed | When the check is required, and when it isn't |
| Runs a step that belongs to a later stage | Which stage each procedure starts at |
| Takes a person's word for something the records settle | Act only on what the records show |
| Invents a condition and refuses | No condition counts unless a procedure states it |
| Does one request first that blocks another | When requests affect each other, do first the one the other would block |
| Hits a limit that only some requests can get under | List the requests first, ask which matter most, do those first |
| Writes a value in the wrong format | The format rule in the procedure wins over examples and titles |
| Adds words to a product's name | Use names exactly as the documents write them |
| Does more than it was asked | Only the actions the person asked for and the procedure calls for |

A rule says how to read and act on the data. It never gives the answer to a particular question.
