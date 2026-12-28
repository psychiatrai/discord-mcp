# Privacy policy: hosted Discord connector for Claude and ChatGPT

*Effective date: 28 December 2026. Operator: psychiatrai ("we"). Contact: info@psychiatr.ai.*

An independent, open-source developer tool run by psychiatrai. It is not part of the psychiatrai mental-health
platform or any clinic on it, and has no access to their systems or patient records. It isn't meant for health
information. Not affiliated with Discord, Anthropic or OpenAI.

This policy covers only the hosted service at https://connectors.psychiatr.ai/discord. If you run your own copy, you're the operator.

## What the service does

When you ask your AI assistant (Claude or ChatGPT) about your Discord server, it calls this service. The service checks that you
can see the channel in Discord, fetches the messages from Discord and hands them straight to your assistant.
If you ask it to post, the service checks that you may send messages there and posts your text as the
bot, with a line saying it was posted via an AI assistant for you. That post then lives in Discord like any other message.

If a server adds the bot without asking for access, the bot posts up to two reminders in that server's system channel
before it leaves. They hold only a link to the Request access page and the date the bot leaves. When we approve a server, the bot
posts one notice there saying so, with the connector's address.

## What we collect and keep

| Data | Why | Where | How long |
| - | - | - | - |
| Your Discord user ID and sign-in tokens | To know it's you and check your Discord permissions | Encrypted in our database (AWS, United States) | Deleted within a few days after 30 days without use |
| Your AI assistant's OAuth client registration | So your assistant can sign you in | Same database | Deleted within a few days after 30 days without use |
| Usage counters: your Discord user ID and how many reads and posts you made this minute, and how many access requests you made today | To limit reading to 60 and posting to 10 in each clock minute, and access requests to 5 a day | Same database | Expire within 2 minutes (2 days for access requests); deleted within a few days after that |
| Slow mode: your Discord user ID, a channel ID and when you may post there again, only in channels with slow mode on | To apply the channel's slow mode to posts made through the bot | Same database | Expires with the wait; deleted within a few days after that |
| Access requests: server ID, server name, what the admin says the server is for, and request date | So we can review the request | Same database | Until we approve or decline it. Unanswered requests expire after 90 days and are deleted within a few days after that |
| Approved servers: server ID, server name and approval date | To know which servers may use the service | Same database | Until the approval is revoked |
| Unapproved servers the bot is in: server ID and the day the bot joined | So we can see which servers added the bot without asking for access | Same database | Replaced every day; expires after 3 days and is deleted within a few days after that |
| Notices the bot posts by itself (reminders to unapproved servers, and word of an approval): server ID, when the bot joined or the server was approved, the date and whether the notice was posted | So a server gets each notice only once | Same database | Expires after 14 days; deleted within a few days after that |
| Blocked people: Discord user ID and date, only after a misuse report or if we learn they're under 18 | To stop misuse | Same database | Until unblocked |
| Logs: for each call, the time, tool, outcome, server ID and your Discord user ID; also channel and posted-message IDs and message counts. For each access request, the time, server ID and your Discord user ID. Each time our team approves, declines or removes a server, or blocks or unblocks a person, the time, that server or user ID, and the Discord user ID of the team member. For the daily clean-up, the IDs of servers the bot left, or couldn't check, leave or remind. For approval notices, the server ID and whether the notice was posted | Usage totals per server, abuse checks, security and fixing errors | AWS CloudWatch | 30 days |
| Totals: number of calls by tool and outcome, with no user or server IDs | To see how the service is doing | AWS CloudWatch | Up to 15 months |

Message content and search terms are never logged, and neither are server names. Logs hold IDs only.

**Requesting access for a server:** when an admin signs in on the Request access page, we use their Discord
sign-in token for that one request, to check which servers they own or manage, and then drop it. We never
store it, and Discord expires it by itself. The page sets one cookie, which lasts up to 15 minutes, to keep that sign-in secure. Signing in from Claude or ChatGPT also sets
security cookies.
When a request comes in, we get an email notice that holds only the server ID. Your answer about what the server is for
is shown only to our team, and is deleted when we approve or decline the request. Please leave personal details out of it.

## What we don't keep

We don't store message content (including what you post), attachments, search terms or your list of servers. They pass through
the service's memory for one request and are then discarded. We don't use any of it to train AI models,
build profiles, advertise or sell anything, and we don't share it with anyone except the AI assistant you
asked to read it.

## Who else handles your data

- **Discord** is where the messages come from. Discord's own privacy policy applies there.
- **Anthropic (Claude) or OpenAI (ChatGPT)**, whichever you connect, receives the messages you ask it to read, under
  your own account there. You're responsible for what you ask it to read (see the [terms](TERMS.md)). That account's
  terms and privacy settings decide what happens next. Discord doesn't allow its message content to be used for AI
  training, so on a personal plan please turn off "Help improve Claude" in Claude, or "Improve the model for everyone"
  in ChatGPT.
- **Amazon Web Services** hosts the service and stores the encrypted sign-in records, in the United States.
  Requests first pass through Amazon CloudFront, usually at a location near whoever sends them, which may be outside
  the United States. We keep no copies or access logs there. Its firewall counts requests by IP address for a few
  minutes to block floods and addresses with a bad reputation on the sign-in and Request access pages. It keeps
  only totals, with no addresses or request samples.
  If you're in the EU, the UK or another country with transfer rules, your data goes to the US under AWS's
  data processing terms, which include the European Commission's standard contractual clauses and the UK addendum.

## Your choices

- **Stop access now:** remove the app under Discord **User Settings > Authorized Apps**. That cancels your
  sign-in with Discord, so the tokens we hold stop working. Disconnecting in Claude or ChatGPT stops it using the
  service, but on its own it may not cancel the sign-in. A server admin can remove the bot to stop access for everyone.
- **Your sign-in records:** these are encrypted and don't say whose they are, so we can't find one person's
  records to delete them early. Once you remove the app in Discord they're useless, and they're deleted on the
  schedule above.
- **Ask what we hold:** email info@psychiatr.ai with your Discord user ID. We can look up logs, usage counters
  and blocks by that ID. Single log entries can't be removed, but all logs are deleted after 30 days. We reply within 30 days. Depending on where you live (for example under the GDPR or the UK GDPR) you also
  have rights to access, correct, object and complain to your data-protection authority.
  To report misuse or a security issue, see [Report a problem or misuse](TERMS.md#report-a-problem-or-misuse).
- **Legal basis (GDPR):** providing the service you asked for (contract), and security logging
  (legitimate interests).

## Security incidents

If we learn that someone may have accessed Discord data through the service without permission, we tell
Discord and the affected server owners without undue delay.

## Children

The service is only for people aged 18 or over, and we don't approve servers aimed at children.
If you think someone under 18 is using it, email info@psychiatr.ai and we'll block them, which stops all
their access within about a minute. Their sign-in records are then deleted on the schedule above.

## Changes

We'll post changes here and update the date above. Big changes will also be announced in the repository.
