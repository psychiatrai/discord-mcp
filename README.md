# Unofficial Discord MCP (by psychiatrai)

An independent, open-source developer tool run by psychiatrai. It is not part of the psychiatrai mental-health
platform or any clinic on it, and has no access to their systems or patient records. It isn't meant for health
information. Not affiliated with Discord, Anthropic or OpenAI.

> **Ask for access before you connect.** The hosted connector works only in Discord servers we have approved. Someone who
> owns or manages the server asks on the [Request access](https://connectors.psychiatr.ai/discord/request-access) page.
> Adding the bot isn't enough: until we approve the server, the connector does nothing there, and the bot leaves after
> about 7 days, after up to two reminders in the server. If you run your own copy, you choose the servers yourself.

An unofficial [MCP](https://modelcontextprotocol.io) server that lets Claude, ChatGPT or another MCP client read your Discord server's channels
when you ask it to, and post messages where your server admins allow it. Use it two ways:

- **Hosted:** [request access](https://connectors.psychiatr.ai/discord/request-access) for your server, invite our bot,
  then add `https://connectors.psychiatr.ai/discord/mcp` to Claude or ChatGPT. Nothing to run. See [Use the hosted version](#use-the-hosted-version).
- **Self-hosted:** run your own copy on AWS with your own bot. Same code, about 20 minutes to set up.

## How it keeps your server safe

- **Reads by default, posts only where allowed.** It can list servers, channels and threads, read
  messages and search recent history. It can post or reply only in channels where an admin has
  given the bot itself **Send Messages**. What @everyone may do doesn't count. There's no code that edits, deletes, reacts, sends DMs or changes settings. By itself, the bot does only two
  other things: it leaves servers that weren't approved within 7 days, and it posts its own short notices in the server's
  system channel, where it can: up to two reminders to request access, and one when the server is approved. They ping nobody.
- **Posting is clearly labelled and can't ping.** Posts come from the bot and end with
  "Posted via an AI assistant for @you". @everyone, @here, role and user mentions never notify anyone.
  A post with any line that starts "Posted via", even disguised in the common ways, is refused, so nobody can fake that line.
  Each person can make at most 10 posts and 60 read requests in each clock minute.
  Claude and ChatGPT ask you before each post, unless you have set this tool to always allow. Keep that approval on:
  a message your assistant reads could try to trick it into posting.
- **You only see (and post) what you already could.** You sign in with Discord. For every request, the server
  works out your permissions from your roles and the channel's settings in Discord, at that moment.
  A channel is readable only if both you and the bot can see it and read its history, and you can post
  only where both you and the bot may send messages.
  Private threads and DMs are never readable.
- **Only approved servers.** A server gets nothing until the operator of that copy has approved it, even if
  the bot was added. Age-restricted channels, and servers Discord marks as age-restricted or explicit, are skipped: never read or posted in.
  Attachments and cards that Discord's scanning marks as explicit, gore or self-harm are left out too. Discord doesn't tell bots why something
  is restricted, and can't flag what nobody has labelled, so admins must also keep the bot out of unlabelled channels like that.
  The operator can also block a person after a misuse report.
- **Server admins stay in control.** Like any member, the bot can read the channels that everyone can read. Admins can
  deny it **View Channel** anywhere, and it can't see private channels unless an admin adds it.
  Kick the bot and access stops at once.
- **No message storage.** Messages go from Discord straight to your AI assistant and are never written to disk.
  The only stored data is sign-in records (encrypted, removed after 30 days of no use; the database
  deletes expired records within a few days) and short-lived counters of how many reads, posts
  and access requests each person made (Discord user ID and a count only), plus the IDs and names of servers that asked for
  access or were approved, what the admin said a server is for (deleted with the request: when it's answered, or after 90 days), the IDs of blocked people, and slow-mode waits (Discord user ID, channel ID and end time). Logs hold IDs and counts, never message text or search terms.

**You're responsible for what your AI assistant reads on your account.** Messages you ask it to read go to Anthropic
(Claude) or OpenAI (ChatGPT) under your own account there. We leave out what Discord marks as age-restricted, explicit, gore or self-harm, but can't catch what
nobody has marked. Don't use the connector on channels with content that breaks
[Anthropic's Usage Policy](https://www.anthropic.com/legal/aup) or
[OpenAI's Usage Policies](https://openai.com/policies/usage-policies/): either company can limit, suspend or close accounts
it believes broke its policy. Each person sees this notice before they connect.

What your assistant does with the messages it reads is covered by your Claude or ChatGPT plan's terms.
Discord doesn't allow its message content to be used for AI training, so if you're on a personal
plan, turn off "Help improve Claude" in Claude's privacy settings, or "Improve the model for everyone" in ChatGPT's.

## Tools

| Tool | What it does |
| - | - |
| `list_servers` | Servers you're in that also have the bot |
| `list_channels` | Channels in a server that both you and the bot can read |
| `list_threads` | Public threads or forum posts under a channel |
| `read_messages` | Up to 100 messages, oldest first, with paging. Includes the text of cards (embeds) posted by bots |
| `get_message` | One message, for example the one a reply points to |
| `search_recent` | Text search over up to 1,000 recent messages, including cards (Discord gives bots no search API). If Discord limits us midway, it returns what it found and says the search is incomplete |
| `post_message` | Post in a channel or public thread, or reply to a message (asks you first) |

## Known limits

- Discord's slow mode doesn't apply to bots, so the connector applies it itself: each person waits the channel's
  (or thread's) slow-mode time between their posts through Claude. As in Discord, people with **Bypass Slowmode**
  (and the owner and administrators) don't wait. Posts a person makes directly in Discord don't count towards that wait.

## Use the hosted version

The hosted version is for people aged 18 or over, in servers we have approved. Start with step 1: until your server is
approved, you can sign in, but the connector has nothing to show you.

| What | Link |
| - | - |
| Connector URL (add this to Claude or ChatGPT) | `https://connectors.psychiatr.ai/discord/mcp` |
| Request access for a server | <https://connectors.psychiatr.ai/discord/request-access> |
| Invite the bot | <https://discord.com/oauth2/authorize?client_id=1582784273948221603&scope=bot&permissions=0> |

1. **Request access** (server admin): open the [Request access](https://connectors.psychiatr.ai/discord/request-access)
   page and sign in with Discord. We check with Discord that you own the server or have **Manage Server** or
   **Administrator** there, and list only those servers. Pick one, say in a few words what it's for, and tick the three declarations: it isn't
   age-restricted and the bot won't see adult content, gore, gambling or regulated goods, it isn't aimed at children,
   and the bot won't be let into channels with health or other sensitive information (see the [terms](docs/TERMS.md)).
   We approve requests by hand; open the page again to see the status. Until we approve it, a server gets nothing,
   even if the bot was added. If the bot is added and the server isn't approved within 7 days, the bot leaves; add it
   again once it's approved.
2. **Invite the bot** (server admin): open the [invite link](https://discord.com/oauth2/authorize?client_id=1582784273948221603&scope=bot&permissions=0)
   and pick your server. It asks for no permissions.
3. **Pick channels** (server admin): the bot starts with what **@everyone** can do, so it can already read every
   channel that's open to everyone. For each channel or category, open **Edit Channel > Permissions** and add the bot:
   - To keep the bot out, deny **View Channel**. Do this straight after inviting it, for anything with health, adult
     or other sensitive content.
   - To let it into a private channel, allow **View Channel** and **Read Message History**.
   - To let people post there through the connector, allow **Send Messages** (and **Send Messages in Threads**). Posting
     stays off until you do, even if @everyone can send messages.
4. **Add the connector** (see below), then each person **connects** and signs in with Discord. The sign-in asks
   for your username and your list of servers, nothing else.

### Add it to Claude

- **Free, Pro or Max:** open [Customize > Connectors](https://claude.ai/customize/connectors), click **+ Add**, then
  **Add custom connector**. Enter the connector URL and click **Continue**. Claude fills in the name
  (**Unofficial Discord MCP**) and picks **OAuth** with **Claude's OAuth client (CIMD)**. Click **Add**, then
  **Connect**.
- **Team or Enterprise:** an Owner opens [Organization settings > Connectors](https://claude.ai/admin-settings/connectors),
  clicks **Add**, hovers over **Custom** and picks **Web**, then continues as above. Each member then clicks
  **Connect** on their own [connectors page](https://claude.ai/customize/connectors).
- In a chat, turn it on with **+ > Connectors**. Claude asks before each post unless you chose **Allow always**.

### Add it to ChatGPT

Custom MCP servers work on chatgpt.com in a browser, not in the phone apps. On Business (formerly Team), Enterprise
and Edu, only workspace owners and admins can add them. Pro accounts get the reading tools only.

- **Business, Enterprise or Edu (admin):** open the [Admin console](https://admin.openai.com), pick the workspace and
  open **Plugins > Add > Create MCP plugin**. If the form shows **Enable developer mode to create a custom MCP
  plugin**, click **Enable developer mode** first, or **Create** stays disabled. Set the name to
  **Unofficial Discord MCP**, the server URL to the connector URL and authentication to **OAuth**. Leave
  **Advanced authentication settings** as they are: ChatGPT reads them from the server and uses **Client Identifier
  Metadata Document (CIMD)**. Tick **I understand and want to continue**, click **Create**, then make it
  **Available for installation** under **Plugins**.
- **Your own account:** open [chatgpt.com/plugins](https://chatgpt.com/plugins), click **+**, then
  **Add custom MCP server**, with the same name, URL and **OAuth**. Tick the risk box, click **Create as a plugin**,
  then install it.
- If the form has a **Description** box, tell your team which servers it covers, for example: "Read and post in our
  Discord server. Other servers must request access first."
- Each person signs in with Discord when they install it. In a chat, type **@** and pick the plugin. ChatGPT keeps a
  copy of the tool list, so after an update an admin presses **Refresh** and publishes again.

### Other MCP apps

Any MCP client that supports OAuth can use the connector URL. Apps that look servers up by host name can find it
too: see [Discovery](#discovery).

## Discovery

MCP apps can find the connector from its host name alone, following the
[MCP Server Cards](https://modelcontextprotocol.io/seps/2127-mcp-server-cards) extension:

- `https://HOST/.well-known/ai-catalog.json` lists the server and points to its card.
- `<server URL>/server-card`, for example `https://connectors.psychiatr.ai/discord/mcp/server-card`, gives its name,
  description and the URL to connect to.

Both are public, hold no user data and set no cookies. [`server.json`](server.json) is the entry for the
[MCP Registry](https://registry.modelcontextprotocol.io). Keep its `version` in step with `pyproject.toml` and
`discovery.py` (a test checks this). Self-hosters don't need to change it: their own copy's catalog and card use their
own URL.

## Self-host on AWS

You need an AWS account, the AWS SAM CLI and Python 3.13.

### 1. Create a Discord app

1. In the [Discord Developer Portal](https://discord.com/developers/applications), click **New Application**.
2. **General Information:** copy the **Application ID**.
3. **Bot:** click **Reset Token** and keep the token for step 3. Turn **Public Bot** off if only your
   server should use it. Under **Privileged Gateway Intents**, turn on **Message Content Intent** only.
   Discord returns empty message text without it. Apps with under 10,000 users can turn it on themselves.
4. **OAuth2:** click **Reset Secret** and keep the client secret for step 3.

### 2. Invite the bot and pick channels

Open `https://discord.com/oauth2/authorize?client_id=APPLICATION_ID&scope=bot&permissions=0`,
choose your server, then choose where the bot may read and post (as in "Use the hosted version", step 3).

### 3. Store the secrets in AWS Secrets Manager

Create a secret named `discord-mcp` with this JSON:

```json
{
  "bot_token": "<bot token>",
  "client_secret": "<OAuth2 client secret>",
  "jwt_signing_key": "<run: openssl rand -hex 32>",
  "storage_encryption_key": "<run: python3 -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'>"
}
```

Never put these in code, `template.yaml` or CI variables.

### 4. Deploy

```bash
./build.sh
sam deploy --template-file template.yaml --stack-name discord-mcp --capabilities CAPABILITY_IAM \
  --resolve-s3 --region us-east-1 \
  --parameter-overrides DiscordClientId=APPLICATION_ID AllowedGuildIds=YOUR_SERVER_ID
```

The output shows `FunctionUrl`. Deploy again with `BaseUrl=<FunctionUrl without the trailing slash>`
added to `--parameter-overrides`. Then, in the Discord Developer Portal under **OAuth2 > Redirects**, add both:

- `BASE_URL/auth/callback` (people connecting from Claude or ChatGPT)
- `BASE_URL/request-access/callback` (admins using the Request access page)

`BASE_URL` is the same value you set as `BaseUrl`.

Your copy serves only servers you allow. Either set `AllowedGuildIds` (which becomes
`DISCORD_MCP_ALLOWED_GUILD_IDS`), or leave it empty and approve servers one by one (see
"Approve servers and block people" below). The Request access page exists only when it's empty.
Either way, a daily job (`discord-mcp-cleanup`) makes the bot leave any server that still isn't allowed
7 days after the bot joined it. It runs at 05:00 UTC. When servers are approved one by one, it also posts up to two
reminders with the Request access link in a server that hasn't asked: one within about a day of the bot joining and one
about two days before it leaves. They go to the server's system channel, and only if @everyone can post there.
When you approve a server on the operator page, the bot says so in the same channel, straight away or, if it's added
later, at the next daily run within 7 days of the approval. If the bot joined your server more than 7 days before
you deploy, allow the server before the first run. If you revoke a server later, the bot leaves at the next
run, because the 7 days count from when it joined.

To approve servers, block people and see usage on a web page, clear `AllowedGuildIds` by passing
`'AllowedGuildIds=""'` (SAM keeps the old value if you leave it out), and approve your own server soon after, before the
next daily clean-up. Also set `OperatorUserIds` to your Discord user ID (in Discord, turn on
**Developer Mode**, right-click your name and choose **Copy User ID**; separate several with commas). The output
then shows `AdminUrl`. Deploy again with `AdminBaseUrl=<AdminUrl without the trailing slash>`, and add
`ADMIN_BASE_URL/callback` to the Discord redirects. Only those accounts can use the page, so turn on two-factor
sign-in for them. The page exists only when `AllowedGuildIds` is empty.
AWS makes a separate signing key for the page, in its own secret (about $0.40 a month more).

To get an email when an admin requests access, also set `OperatorEmail=you@example.com`. AWS then sends
that address a subscription email: open it and click **Confirm subscription**, or no notices arrive.
The notice holds only the server ID. The same address gets an email when the connector crashes, returns server errors,
is turned away by the account's Lambda limit or fails 5 tool calls in 15 minutes, and when the daily clean-up or the
operator page fails. That's a second subscription, so confirm both emails. Each person can make 5 requests a day, and people you've blocked can't
make any. Without `OperatorEmail`, check `list-requests` yourself.

To use your own host name, such as `connectors.example.com`, deploy in us-east-1:

1. In AWS Certificate Manager (us-east-1), request a public certificate for the host and add the DNS record it
   shows. Wait until it says **Issued**.
   In a new AWS account, CloudFront may refuse to create anything until AWS Support has verified the account.
   Opening that case is free.
2. Deploy with `CustomDomain=connectors.example.com CertificateArn=<its ARN>`. `BaseUrl` and `AdminBaseUrl` aren't
   needed any more: `BASE_URL` is now `https://connectors.example.com/discord`, and the operator page is at
   `https://connectors.example.com/discord/admin`.
3. Add a CNAME record for the host that points at the `DomainTarget` output.
4. Add the new callback URLs to the Discord redirects. Anyone already connected has to connect again with the new URL.

CloudFront then passes on only the connector's own paths and cookies, so cookies from other sites on your domain never
reach it. It keeps no access logs and caches only the two public discovery documents, for an hour.
An AWS WAF firewall limits each IP address to 100 loads of the sign-in, consent, Request access and operator pages and
20 app registrations in 5 minutes, and blocks addresses on AWS's bad-reputation list there. The MCP endpoint isn't
limited by address, because Claude and ChatGPT reach it from shared servers. CloudFront also sends a secret header
(made by AWS, in its own secret) that both functions check, so nobody can skip the firewall by calling the function
URLs directly. The firewall costs about $8 a month plus $0.60 per million requests. CloudFront's free flat-rate plan
didn't accept this firewall when we tried it in December 2026.
A small Lambda@Edge function also restores the `WWW-Authenticate` header that Lambda function URLs rename, so Claude
and ChatGPT detect the sign-in method by themselves. It runs only for `/discord/mcp`, has no permissions and writes no
logs, and costs about $0.60 per million calls. Without a custom domain, choose **OAuth** by hand when you add the
connector. Lambda@Edge copies take a few hours to clear after the function leaves the distribution, so if deleting the
stack fails on it, wait and delete the stack again.

### 5. Add it to Claude or ChatGPT

Follow [Add it to Claude](#add-it-to-claude) or [Add it to ChatGPT](#add-it-to-chatgpt) with `<FunctionUrl>/mcp` as
the URL, or the `ConnectorUrl` output if you set `CustomDomain`.

The DynamoDB table is kept if you delete the stack, so sign-ins and approvals aren't lost by accident. To
deploy the stack again afterwards, first delete the `discord-mcp-oauth` table or import it into the new stack.

It runs on Lambda, DynamoDB on demand and one secret (two with the operator page), so a small team's cost is about
$0.40 a month for each secret plus a few cents. A schedule wakes the server every 4 minutes (about 11,000 calls a
month, within Lambda's free tier), because Claude and ChatGPT give up checking a new connector's sign-in if the first
answer waits for a cold start.

### Approve servers and block people

If you set `OperatorUserIds`, open `AdminUrl`, sign in with Discord. You can approve or decline
requests (each shows what the admin said the server is for), remove approved servers, block or unblock people, and see usage. It also lists servers that added the bot
without asking for access, by server ID and join date, as of the last daily clean-up. The script below does the same, except usage and that list,
and a server approved with it is told at the next daily run instead of straight away.

Run these with your own AWS credentials, with `AWS_REGION` set to the region you deployed to.
Changes take effect within a minute.

```bash
python scripts/approve_server.py list-requests                # servers waiting for an answer
python scripts/approve_server.py approve 123456789012345678   # a server ID
python scripts/approve_server.py decline 123456789012345678   # drop the request
python scripts/approve_server.py list                         # approved servers
python scripts/approve_server.py revoke 123456789012345678
python scripts/approve_server.py block-user 123456789012345678  # a Discord user ID
python scripts/approve_server.py unblock-user 123456789012345678
python scripts/approve_server.py list-blocked
```

`approve` copies the server's name from its request, so `list` shows which ID is which. The page has already
checked that the request came from someone who manages the server. If you approve a server that didn't use
the page, check that yourself, and add `--name "Server name"` if you want a name in the list.
When `AllowedGuildIds` is set, that list is used instead, and approvals and blocks made with the script are ignored.

### See who is using it

The operator page has a **Usage** section. If you don't have the page, the deploy creates a CloudWatch dashboard named
`discord-mcp-usage` instead, where limits and invalid requests aren't counted as denied. Both list the servers using the
connector by server ID, with calls, people, denied calls and errors for each, plus daily totals and calls
per tool. Per-server figures come from the logs, so they go back 30 days. Server names, message content and search terms are never logged. The page adds server names from your approvals list.
Calls to servers you haven't approved, or that are age-restricted, count in the overall totals only.

## Settings

| Environment variable | Meaning |
| - | - |
| `DISCORD_CLIENT_ID` | Discord application ID |
| `DISCORD_MCP_BASE_URL` | Public URL of the server, no trailing slash. May include a path, such as `/discord` |
| `DISCORD_MCP_ALLOWED_GUILD_IDS` | Optional comma-separated server IDs to serve. When empty, approve servers with `scripts/approve_server.py` |
| `DISCORD_MCP_TABLE` | DynamoDB table for sign-in records, access requests, approved servers and blocked people |
| `DISCORD_MCP_REQUESTS_TOPIC_ARN` | Optional SNS topic for access request notices (the deploy sets it) |
| `DISCORD_MCP_ADMIN_BASE_URL` | Optional public URL of the operator page, no trailing slash |
| `DISCORD_MCP_OPERATOR_USER_IDS` | Discord user IDs that may use the operator page |
| `DISCORD_MCP_USAGE_LOG_GROUP` | Log group the operator page counts usage from (the deploy sets it) |
| `DISCORD_MCP_CLEANUP_FUNCTION` | Clean-up function the operator page asks to tell a server it was approved (the deploy sets it) |
| `DISCORD_MCP_ADMIN_KEY_SECRET_ID` | Secret holding the operator page's own signing key (the deploy makes it) |
| `DISCORD_MCP_SECRET_ID` | Secrets Manager secret name (default `discord-mcp`) |

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install --require-hashes -r requirements.txt
pip install --no-deps -e .
pip install pytest pytest-asyncio mypy "boto3-stubs[secretsmanager]" cfn-lint
pytest -q && mypy src && cfn-lint template.yaml
```

`requirements.txt` pins the exact versions that are tested and deployed. To update it, run
`uv pip compile pyproject.toml --universal --python-version 3.13 --generate-hashes -o requirements.txt`.

Tests use made-up IDs and a fake Discord. They never call Discord or AWS.

## Licence

MIT. See [LICENSE](LICENSE). Security reports: see [SECURITY.md](SECURITY.md).
Hosted service: [privacy policy](docs/PRIVACY.md) and [terms](docs/TERMS.md).
Anyone can [report a problem or misuse](docs/TERMS.md#report-a-problem-or-misuse) of the hosted service.
