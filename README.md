# Discord reader for Claude

An [MCP](https://modelcontextprotocol.io) server that lets Claude read your Discord server's channels
when you ask it to, and post messages where your server admins allow it. Use it two ways:

- **Hosted:** add our URL to Claude and invite our bot. Nothing to run. *(Coming soon: link and bot invite.)*
- **Self-hosted:** run your own copy on AWS with your own bot. Same code, about 20 minutes to set up.

## How it keeps your server safe

- **Reads by default, posts only where allowed.** It can list servers, channels and threads, read
  messages and search recent history. It can post or reply only in channels where an admin has
  given the bot **Send Messages**. There's no code that edits, deletes, reacts, sends DMs or changes settings.
- **Posting is clearly labelled and can't ping.** Posts come from the bot and end with
  "Posted via Claude for @you". @everyone, @here, role and user mentions never notify anyone.
  Each person can post at most 10 times a minute, and make at most 60 read requests a minute.
  Claude asks you before each post, unless you have set this tool to always allow. Keep that approval on:
  a message Claude reads could try to trick it into posting.
- **You only see (and post) what you already could.** You sign in with Discord. For every request, the server
  works out your permissions from your roles and the channel's settings in Discord, at that moment.
  A channel is readable only if both you and the bot can see it and read its history, and you can post
  only where both you and the bot may send messages.
  Private threads and DMs are never readable.
- **Only approved servers.** A server gets nothing until the operator of that copy has approved it, even if
  the bot was added. Age-restricted servers and channels are skipped: never read or posted in.
  The operator can also block a person after a misuse report.
- **Server admins stay in control.** The bot sees only the channels an admin grants it.
  Kick the bot and access stops at once.
- **No message storage.** Messages go from Discord straight to Claude and are never written to disk.
  The only stored data is sign-in records (encrypted, removed after 30 days of no use; the database
  deletes expired records within a few days) and per-minute counters of how many reads and posts
  each person made (Discord user ID and a count only), plus the IDs of approved servers and blocked people.
  Logs hold IDs and counts, never message text or search terms.

What Claude does with the messages it reads is covered by your Claude plan's terms.
Discord doesn't allow its message content to be used for AI training, so if you're on a personal
Claude plan, turn off "Help improve Claude" in Claude's privacy settings.

## Tools

| Tool | What it does |
| - | - |
| `list_servers` | Servers you're in that also have the bot |
| `list_channels` | Channels in a server that both you and the bot can read |
| `list_threads` | Public threads or forum posts under a channel |
| `read_messages` | Up to 100 messages, oldest first, with paging |
| `get_message` | One message, for example the one a reply points to |
| `search_recent` | Text search over up to 1,000 recent messages (Discord gives bots no search API) |
| `post_message` | Post in a channel or public thread, or reply to a message (asks you first) |

## Known limits

- Posts come from the bot, so a channel's slow mode applies to the bot as a whole, not to each person.

## Use the hosted version

The hosted version is for people aged 18 or over, in servers we have approved.

1. **Ask for access** (server admin): email info@psychiatr.ai with your server ID and confirm you're an
   admin of that server. To copy the ID, turn on **Developer Mode** in Discord's **Advanced** settings,
   then right-click the server and choose **Copy Server ID**. We approve servers that aren't age-restricted
   or aimed at children, and that won't use the bot in channels with health or other sensitive information
   (see the [terms](docs/TERMS.md)). Until we approve it, a server gets nothing, even if the bot was added.
2. **Invite the bot** (server admin): open the invite link *(coming soon)*. It asks for no permissions.
3. **Pick channels** (server admin): in each channel or category Claude may read, open
   **Edit Channel > Permissions**, add the bot, and allow **View Channel** and **Read Message History**.
   To let people post there through Claude, also allow **Send Messages** (and **Send Messages in Threads**).
   Leave those off to keep a channel read-only.
4. **Add the connector** in Claude:
   - Team or Enterprise: an Owner goes to **Organization settings > Connectors > Add > Custom > Web**,
     enters the server URL, and chooses **Use Claude's published identity**.
   - Free, Pro or Max: **Customize > Connectors > Add custom connector**, same URL.
5. **Connect:** each person clicks **Connect** and signs in with Discord. The sign-in asks for your
   username and your list of servers, nothing else.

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
choose your server, then grant the bot **View Channel** and **Read Message History** on the channels
Claude may read (as in "Use the hosted version", step 3).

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
added to `--parameter-overrides`, and add `<FunctionUrl>/auth/callback` under **OAuth2 > Redirects**
in the Discord Developer Portal.

Your copy serves only servers you allow. Either set `AllowedGuildIds` (which becomes
`DISCORD_MCP_ALLOWED_GUILD_IDS`), or leave it empty and approve servers one by one (see
"Approve servers and block people" below).

### 5. Add it to Claude

Follow "Use the hosted version", steps 4 and 5, with `<FunctionUrl>/mcp` as the URL.

It runs on Lambda, DynamoDB on demand and one secret, so a small team's cost is about
$0.40 a month for the secret plus a few cents.

### Approve servers and block people

Run these with your own AWS credentials, with `AWS_REGION` set to the region you deployed to.
Changes take effect within a minute.

```bash
python scripts/approve_server.py approve 123456789012345678   # a server ID
python scripts/approve_server.py revoke 123456789012345678
python scripts/approve_server.py list
python scripts/approve_server.py block-user 123456789012345678  # a Discord user ID
python scripts/approve_server.py unblock-user 123456789012345678
python scripts/approve_server.py list-blocked
```

Before approving a server, check that the request came from one of its admins. When `AllowedGuildIds` is
set, that list is used instead, and approvals and blocks made with the script are ignored.

### See who is using it

The deploy creates a CloudWatch dashboard named `discord-mcp-usage`. It lists the servers using the
connector by server ID, with calls, people, denied calls and errors for each, plus daily totals and calls
per tool. Server names, message content and search terms are never logged, so they don't appear there.
Calls to servers you haven't approved, or that are age-restricted, count in the overall totals only.

## Settings

| Environment variable | Meaning |
| - | - |
| `DISCORD_CLIENT_ID` | Discord application ID |
| `DISCORD_MCP_BASE_URL` | Public URL of the server, no trailing slash |
| `DISCORD_MCP_ALLOWED_GUILD_IDS` | Optional comma-separated server IDs to serve. When empty, approve servers with `scripts/approve_server.py` |
| `DISCORD_MCP_TABLE` | DynamoDB table for sign-in records, approved servers and blocked people |
| `DISCORD_MCP_SECRET_ID` | Secrets Manager secret name (default `discord-mcp`) |

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e . pytest pytest-asyncio mypy "boto3-stubs[secretsmanager]"
pytest -q && mypy src
```

Tests use made-up IDs and a fake Discord. They never call Discord or AWS.

## Licence

MIT. See [LICENSE](LICENSE). Security reports: see [SECURITY.md](SECURITY.md).
Hosted service: [privacy policy](docs/PRIVACY.md) and [terms](docs/TERMS.md).
Anyone can [report a problem or misuse](docs/TERMS.md#report-a-problem-or-misuse) of the hosted service.
Not affiliated with Discord Inc. or Anthropic.
