# Example: questions over email and Slack

[Back to the README](../README.md)

The test asked Hermes questions like *"What did Acme most recently ask us to resolve before signing, what did we tell them, and what's still open internally?"* over a year of email and Slack. Every request had 5 to 12 forwards quoting it.

The trick with quoted text is not to rely on ranking to find the reply. Search finds the request. Then SQL reads the messages that came after it, in date order, and the reply is one of them, no matter how many forwards quote the request. In our test Hermes found the request, our reply and the decision every time.

**1. Messages or threads?** Messages. Put one row per email or Slack message in one table, with the thread ID as a column. To read a thread, pick its rows and sort them by date. Attachments go in a second table, one row per chunk of text, with the ID of the message they came with. This works the same in Infino open source and Infino Cloud.

**2. People, companies and dates.** Keep them as plain columns. You don't need to pull out entities. Make the sender name, sender email and recipients searchable, so a name that's only in the sender field still matches. Find a company by its email domain or its deal channel. The thread ID, the reply-to ID, the channel and the attachment's message ID tie conversations together, and the sent date puts them in order.

**3. Quoted text?** Leave it in. When you read a thread in date order, a forward that repeats the request is one more message, and the short reply comes right after the request. We didn't strip any quotes in our test.

**4. Infino's job and the agent's job.** Infino stores the data, chunks and embeds it, indexes it, describes each table to the agent, runs search and SQL, returns a link with every row, and enforces permissions. The agent decides what to look for, reads the threads, works out which reply changed the status, and writes the answer. It never has to build its own index.

## Schema

```text
messages     message_id, source ('gmail' | 'slack'), thread_id, channel, subject,
             sender_name, sender_email, recipients, sent_at, body, in_reply_to,
             permalink, attachment_ids
attachments  attachment_id, message_id, thread_id, filename, mime, sent_at,
             text, permalink            -- one row per chunk of the text
```

This is the exact shape we loaded in the test. The attachment text was already extracted before the load, and Infino Cloud embedded both tables as they loaded. OCR, if you need it, stays in your pipeline.

## Query pattern

These are the queries Hermes ran in the test, trimmed a little. `{{q}}` is the question turned into a vector.

```sql
-- 1. Find the deal: keyword and meaning together, newest first
SELECT message_id, thread_id, channel, sender_email, sent_at, substr(body, 1, 400) AS body, permalink
FROM hybrid_search('messages', 'body', 'Acme resolve before signing', 'emb', {{q}}, 40)
ORDER BY sent_at DESC;

-- 2. Read the request and what answered it, in order
SELECT message_id, sender_name, sent_at, body, permalink
FROM messages WHERE thread_id = '<the request''s thread>' ORDER BY sent_at;

-- 3. The internal side: the deal channel from the request's date
SELECT message_id, sender_name, sent_at, body, permalink
FROM messages WHERE channel = '#deal-acme' AND sent_at >= '2026-11-25' ORDER BY sent_at;

-- 4. Anything later, from anyone at the customer
SELECT message_id, source, channel, sender_name, sent_at, substr(body, 1, 400) AS body, permalink
FROM messages
WHERE sent_at >= '2026-12-02' AND (sender_email ILIKE '%acme.com' OR body ILIKE '%acme%')
ORDER BY sent_at;
```

**A company-wide second brain.** That's what the Hermes plugin is for. Each person's Hermes saves their work to a shared team database as they go. Personal memory goes to a database only they can reach. Everyone gets their own key, and the platform only lets a key into the databases it was given (see [Permissions](permissions.md)). Company data like this email and Slack can sit in the same team database, so one search covers both.

**Infino open source or Infino Cloud?** Both run the same engine on the same tables. With Infino open source, you get hybrid search and SQL, and you handle chunking, embeddings and reranking yourself. Infino Cloud does those for you, writes a description of every table for the agent, returns a link with every row, and gives you team and personal databases with their own keys. Your data can stay in your own bucket.

At 6,700 messages, Hermes got the facts right with and without Infino, but only the Infino runs linked to their sources. The big differences in time and tool calls showed up at 700,000 messages.
