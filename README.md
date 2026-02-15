# Claude Code Discord Bot

Control [Claude Code](https://docs.anthropic.com/en/docs/claude-code) from Discord. Two features in one bot:

1. **Permission Approvals** — When Claude Code wants to run a tool (edit a file, run a command, etc.), the bot sends an Approve/Deny button to your Discord channel. Approve from your phone while Claude works on your machine.
2. **Chat Interface** — Send messages in your Discord channel and they get piped to Claude Code. Talk to Claude from anywhere.

## Setup

### 1. Create a Discord Bot

1. Go to the [Discord Developer Portal](https://discord.com/developers/applications)
2. Create a new application and add a bot
3. Enable **Message Content Intent** under Bot settings
4. Invite the bot to your server with these permissions: Send Messages, Read Message History, Embed Links, Attach Files
5. Copy the bot token

### 2. Get Your Channel ID

1. Enable Developer Mode in Discord (Settings > Advanced > Developer Mode)
2. Right-click the channel you want the bot to use and click "Copy Channel ID"

### 3. Install

```bash
git clone https://github.com/YOUR_USERNAME/claude-code-discord-bot.git
cd claude-code-discord-bot
pip install -r requirements.txt
```

### 4. Configure

```bash
cp .env.example .env
# Edit .env with your bot token and channel ID
```

### 5. Run

```bash
export $(cat .env | xargs)
python3 bot.py
```

### 6. Hook into Claude Code (for permission approvals)

Add this to your `~/.claude/settings.json`:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "type": "command",
        "command": "python3 /path/to/hook.py"
      }
    ]
  }
}
```

Then toggle approvals from Discord with `!approve on`.

### Auto-start on macOS (optional)

A LaunchAgent plist template is included. To use it:

1. Edit `com.claude.discord-approval.plist` — fill in the paths and credentials
2. Copy it to `~/Library/LaunchAgents/`
3. Load it:

```bash
launchctl load ~/Library/LaunchAgents/com.claude.discord-approval.plist
```

## Discord Commands

| Command | Description |
|---|---|
| `!help` | Show all commands |
| `!cd <path>` | Change working directory |
| `!pwd` | Show current working directory |
| `!new` | Start a fresh Claude conversation |
| `!sessions [N]` | List recent sessions |
| `!resume <#\|id>` | Resume a session by number or ID |
| `!cat <file>` | Upload a file to Discord |
| `!ls [path]` | List directory contents |
| `!rm <file>` | Delete a file |
| `!run <command>` | Run a shell command directly (no AI) |
| `!start <command>` | Start an interactive process |
| `!stop` | Kill the interactive process |
| `!approve on/off` | Toggle Discord approvals for terminal sessions |

Any other message is sent to Claude Code as a prompt. The conversation persists until you say `!new`. Session state survives bot restarts.

## Environment Variables

| Variable | Required | Default | Description |
|---|---|---|---|
| `DISCORD_APPROVAL_BOT_TOKEN` | Yes | — | Discord bot token |
| `DISCORD_APPROVAL_CHANNEL_ID` | Yes | — | Discord channel ID |
| `APPROVAL_BOT_PORT` | No | `9271` | HTTP port for hook communication |
| `APPROVAL_TIMEOUT` | No | `300` | Seconds before approval times out |
| `CLAUDE_PATH` | No | `claude` | Path to Claude Code CLI |
| `CLAUDE_WORK_DIR` | No | `~` | Default working directory |
