# Security policy

Please report vulnerabilities privately through GitHub: **Security > Report a vulnerability** on this repository.
Don't open a public issue, and don't include real Discord messages or tokens in a report.

We aim to reply within 5 working days and to fix confirmed issues in the hosted service within 14 days.
If a problem could have exposed someone's Discord data, we tell Discord and the affected server owners,
as Discord's Developer Terms require.

## What we treat as security bugs

- Reading a channel, thread or server you can't see in Discord yourself
- Posting where you or the bot aren't allowed to send messages, posting without the "Posted via an AI assistant" line,
  or a post that pings anyone
- Any way to make the server edit, delete, react, send DMs or change anything else in Discord
  (the daily clean-up leaving unapproved servers is the one built-in exception)
- Any way to make the bot leave an approved server
- Message content, search terms or tokens appearing in logs or storage
- Sign-in flaws: token theft, redirect tricks, consent bypass
