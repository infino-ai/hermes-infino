# messages

Every email and Slack message at Fernway, a software company, over a year. One row is one message.

- `source` is `gmail` or `slack`.
- `thread_id` is the Gmail thread, or the Slack thread a message belongs to.
- `channel` is the Slack channel, such as `#deal-acme`. It's `inbox` for email.
- `subject` is empty for Slack.
- `recipients` lists who an email went to. It's empty for Slack.
- `sent_at` is in UTC.
- `in_reply_to` is the `message_id` of the message this one replies to or forwards, or of the Slack message that starts its thread.
- `permalink` is the message's link in Gmail or Slack.
- `attachment_ids` are the message's rows in `attachments`.
