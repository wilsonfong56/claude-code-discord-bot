#!/usr/bin/env python3
"""
Discord Approval Bot + Chat Interface for Claude Code

Two features:
1. Permission approvals — Claude Code hook POSTs here, bot sends Approve/Deny buttons
2. Chat — any message you send in the channel gets piped to `claude -p` and the
   response is sent back, so you can talk to Claude from your phone.

Usage:
    export DISCORD_APPROVAL_BOT_TOKEN="your-bot-token"
    export DISCORD_APPROVAL_CHANNEL_ID="your-channel-id"
    python3 bot.py
"""

import asyncio
import fcntl
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import discord
from aiohttp import web

CLAUDE_DIR = Path.home() / ".claude"
PROJECTS_DIR = CLAUDE_DIR / "projects"
STATE_FILE = CLAUDE_DIR / "hooks" / "discord_approval" / "state.json"
APPROVE_FLAG = CLAUDE_DIR / "hooks" / "discord_approval" / "discord_approve.flag"

# ── Configuration ──────────────────────────────────────────────────────
TOKEN = os.environ.get("DISCORD_APPROVAL_BOT_TOKEN", "")
CHANNEL_ID = int(os.environ.get("DISCORD_APPROVAL_CHANNEL_ID", "0"))
PORT = int(os.environ.get("APPROVAL_BOT_PORT", "9271"))
TIMEOUT = int(os.environ.get("APPROVAL_TIMEOUT", "300"))  # seconds
CLAUDE_PATH = os.environ.get("CLAUDE_PATH", "claude")
DEFAULT_DIR = os.environ.get("CLAUDE_WORK_DIR", os.path.expanduser("~"))


# ── Approval buttons ──────────────────────────────────────────────────
class ApprovalView(discord.ui.View):
    def __init__(self, future: asyncio.Future):
        super().__init__(timeout=TIMEOUT)
        self.future = future
        self.resolved = False

    @discord.ui.button(label="Approve", style=discord.ButtonStyle.green)
    async def approve(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.resolved:
            return
        self.resolved = True
        if not self.future.done():
            self.future.set_result(True)
        embed = interaction.message.embeds[0] if interaction.message.embeds else None
        if embed:
            embed.color = 0x2ECC71
            embed.set_footer(text=f"Approved at {datetime.now().strftime('%H:%M:%S')}")
        await interaction.response.edit_message(embed=embed, view=None)

    @discord.ui.button(label="Deny", style=discord.ButtonStyle.red)
    async def deny(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.resolved:
            return
        self.resolved = True
        if not self.future.done():
            self.future.set_result(False)
        embed = interaction.message.embeds[0] if interaction.message.embeds else None
        if embed:
            embed.color = 0xE74C3C
            embed.set_footer(text=f"Denied at {datetime.now().strftime('%H:%M:%S')}")
        await interaction.response.edit_message(embed=embed, view=None)

    async def on_timeout(self):
        if not self.resolved and not self.future.done():
            self.future.set_result(False)


# ── Bot ────────────────────────────────────────────────────────────────
class ApprovalBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents)
        self.web_runner = None
        self.work_dir = DEFAULT_DIR
        self.session_id = None
        self.active_proc = None
        self._output_task = None
        self._load_state()

    # ── State persistence ──────────────────────────────────────────────
    def _load_state(self):
        """Load persisted session_id and work_dir from disk."""
        if STATE_FILE.exists():
            try:
                data = json.loads(STATE_FILE.read_text())
                self.session_id = data.get("session_id")
                saved_dir = data.get("work_dir")
                if saved_dir and os.path.isdir(saved_dir):
                    self.work_dir = saved_dir
            except (json.JSONDecodeError, OSError):
                pass

    def _save_state(self):
        """Persist session_id and work_dir to disk."""
        try:
            STATE_FILE.write_text(json.dumps({
                "session_id": self.session_id,
                "work_dir": self.work_dir,
            }))
        except OSError:
            pass

    # ── Session listing ────────────────────────────────────────────────
    @staticmethod
    def _list_sessions(limit=20):
        """Scan ~/.claude/projects/ for recent sessions, return sorted list."""
        sessions = []
        if not PROJECTS_DIR.is_dir():
            return sessions
        for jsonl in PROJECTS_DIR.glob("*/*.jsonl"):
            sid = jsonl.stem
            project_dir = jsonl.parent.name  # e.g. -Users-wilsonfong-Desktop-Finance
            # Derive a human-readable project name from the dir name
            parts = project_dir.split("-")
            # Skip the leading empty part and username, take the rest
            project_name = "/".join(parts[3:]) if len(parts) > 3 else project_dir
            if not project_name:
                project_name = "~"

            mtime = jsonl.stat().st_mtime
            # Read the first user message as a summary
            summary = ""
            try:
                with open(jsonl) as f:
                    for line in f:
                        try:
                            entry = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if entry.get("type") != "user":
                            continue
                        msg = entry.get("message", {})
                        content = msg.get("content", "")
                        if isinstance(content, list):
                            # Extract text from content blocks
                            for block in content:
                                if isinstance(block, dict) and block.get("type") == "text":
                                    content = block["text"]
                                    break
                            else:
                                content = str(content)
                        if isinstance(content, str) and content.strip():
                            summary = content.strip()
                            break
            except OSError:
                pass

            if len(summary) > 80:
                summary = summary[:77] + "..."
            if not summary:
                summary = "(no message)"

            sessions.append({
                "id": sid,
                "project": project_name,
                "summary": summary,
                "mtime": mtime,
                "timestamp": datetime.fromtimestamp(mtime).strftime("%b %d %H:%M"),
            })

        sessions.sort(key=lambda s: s["mtime"], reverse=True)
        return sessions[:limit]

    async def on_ready(self):
        print(f"Bot ready: {self.user} (ID: {self.user.id})")
        print(f"Approval channel: {CHANNEL_ID}")
        print(f"Default directory: {self.work_dir}")
        await self._start_http()

    # ── HTTP server for hook communication ─────────────────────────────
    async def _start_http(self):
        app = web.Application()
        app.router.add_post("/approve", self._handle_approve)
        app.router.add_get("/health", self._handle_health)
        self.web_runner = web.AppRunner(app)
        await self.web_runner.setup()
        site = web.TCPSite(self.web_runner, "127.0.0.1", PORT)
        await site.start()
        print(f"HTTP server: http://127.0.0.1:{PORT}")

    async def _handle_health(self, request):
        return web.json_response({"status": "ok"})

    async def _handle_approve(self, request):
        try:
            data = await request.json()
        except json.JSONDecodeError:
            return web.json_response({"approved": False, "error": "bad json"}, status=400)

        tool = data.get("tool", "Unknown")
        details = data.get("details", "")

        channel = self.get_channel(CHANNEL_ID)
        if not channel:
            return web.json_response(
                {"approved": False, "error": f"Channel {CHANNEL_ID} not found"},
                status=500,
            )

        # Build embed
        embed = discord.Embed(
            title="Claude Code Permission Request",
            color=0xFFA500,
            timestamp=datetime.now(timezone.utc),
        )
        embed.add_field(name="Tool", value=f"`{tool}`", inline=False)

        if len(details) > 1000:
            details = details[:997] + "..."
        embed.add_field(name="Details", value=f"```\n{details}\n```", inline=False)

        loop = asyncio.get_running_loop()
        future = loop.create_future()
        view = ApprovalView(future)

        await channel.send(embed=embed, view=view)

        try:
            approved = await asyncio.wait_for(future, timeout=TIMEOUT)
        except asyncio.TimeoutError:
            approved = False

        return web.json_response({"approved": approved})

    # ── Chat: forward Discord messages to claude -p ────────────────────
    async def on_message(self, message):
        # Ignore bots and messages outside the approval channel
        if message.author.bot:
            return
        if message.channel.id != CHANNEL_ID:
            return

        prompt = message.content.strip()
        if not prompt:
            return

        # !cd <path> — change working directory
        if prompt.startswith("!cd "):
            new_dir = os.path.expanduser(prompt[4:].strip())
            if not os.path.isabs(new_dir):
                new_dir = os.path.join(self.work_dir, new_dir)
            new_dir = os.path.realpath(new_dir)
            if os.path.isdir(new_dir):
                self.work_dir = new_dir
                self._save_state()
                await message.reply(f"Working directory changed to `{new_dir}`")
            else:
                await message.reply(f"Directory not found: `{new_dir}`")
            return

        # !pwd — show current working directory
        if prompt == "!pwd":
            await message.reply(f"Working directory: `{self.work_dir}`")
            return

        # !approve on/off — toggle Discord approvals for terminal sessions
        if prompt == "!approve on":
            APPROVE_FLAG.touch()
            await message.reply("Discord approvals **enabled**. Terminal permission requests will be sent here.")
            return
        if prompt == "!approve off":
            APPROVE_FLAG.unlink(missing_ok=True)
            await message.reply("Discord approvals **disabled**. Terminal uses normal approval prompts.")
            return
        if prompt == "!approve":
            status = "on" if APPROVE_FLAG.exists() else "off"
            await message.reply(f"Discord approvals are **{status}**. Use `!approve on` or `!approve off` to toggle.")
            return

        # !new — start a fresh conversation
        if prompt == "!new":
            self.session_id = None
            self._save_state()
            await message.reply("Started a new conversation.")
            return

        # !sessions [count] — list recent sessions
        if prompt == "!sessions" or prompt.startswith("!sessions "):
            arg = prompt[9:].strip()
            limit = int(arg) if arg.isdigit() else 15
            sessions = self._list_sessions(limit=limit)
            if not sessions:
                await message.reply("No sessions found.")
                return
            lines = []
            for i, s in enumerate(sessions, 1):
                marker = " **← current**" if s["id"] == self.session_id else ""
                lines.append(
                    f"`{i:>2}.` `{s['id'][:8]}` {s['timestamp']}  "
                    f"**{s['project']}** — {s['summary']}{marker}"
                )
            header = f"**Recent Sessions** (showing {len(sessions)})\n"
            body = "\n".join(lines)
            text = header + body
            if len(text) > 1950:
                text = text[:1950] + "\n..."
            await message.reply(text)
            return

        # !resume <number or id> — switch to a session
        if prompt.startswith("!resume "):
            arg = prompt[8:].strip()
            if not arg:
                await message.reply("Usage: `!resume <number>` (from `!sessions` list) or `!resume <session-id>`")
                return
            # If it's a small number, treat as index into sessions list
            if arg.isdigit() and int(arg) <= 100:
                idx = int(arg) - 1
                sessions = self._list_sessions(limit=100)
                if idx < 0 or idx >= len(sessions):
                    await message.reply(f"Invalid number. Use `!sessions` to see available sessions (1-{len(sessions)}).")
                    return
                chosen = sessions[idx]
                self.session_id = chosen["id"]
                self._save_state()
                await message.reply(
                    f"Resumed session `{chosen['id'][:8]}` "
                    f"(**{chosen['project']}** — {chosen['summary']})"
                )
            else:
                # Treat as session ID (full or partial)
                sessions = self._list_sessions(limit=200)
                matches = [s for s in sessions if s["id"].startswith(arg)]
                if len(matches) == 1:
                    chosen = matches[0]
                    self.session_id = chosen["id"]
                    self._save_state()
                    await message.reply(
                        f"Resumed session `{chosen['id'][:8]}` "
                        f"(**{chosen['project']}** — {chosen['summary']})"
                    )
                elif len(matches) > 1:
                    await message.reply(f"Ambiguous ID `{arg}` — matches {len(matches)} sessions. Be more specific.")
                else:
                    await message.reply(f"No session found matching `{arg}`.")
            return

        # !help — show available commands
        if prompt == "!help":
            await message.reply(
                "**Commands:**\n"
                "`!cd <path>` — change working directory\n"
                "`!pwd` — show current working directory\n"
                "`!new` — start a fresh conversation\n"
                "`!sessions [N]` — list recent sessions (default 15)\n"
                "`!resume <#|id>` — resume a session by number or ID\n"
                "`!cat <file>` — upload a file so you can read it\n"
                "`!ls [path]` — list files in a directory\n"
                "`!run <command>` — run a shell command directly (no AI)\n"
                "`!start <command>` — start an interactive process\n"
                "`!stop` — kill the interactive process\n"
                "`!rm <file>` — delete a file\n"
                "`!approve on/off` — toggle Discord approvals for terminal sessions\n"
                "`!help` — show this message\n\n"
                "When an interactive process is running, your messages "
                "are sent as input to it. Use `!stop` to end it.\n\n"
                "Otherwise, messages are sent to Claude Code. "
                "It remembers the conversation until you say `!new`.\n"
                "Session state persists across bot restarts."
            )
            return

        # !cat <file> — send file as Discord attachment
        if prompt.startswith("!cat "):
            filepath = os.path.expanduser(prompt[5:].strip())
            if not os.path.isabs(filepath):
                filepath = os.path.join(self.work_dir, filepath)
            if not os.path.isfile(filepath):
                await message.reply(f"File not found: `{filepath}`")
                return
            try:
                await message.reply(
                    f"`{filepath}`",
                    file=discord.File(filepath, filename=os.path.basename(filepath)),
                )
            except Exception as e:
                await message.reply(f"Error: {e}")
            return

        # !ls [path] — list directory contents
        if prompt == "!ls" or prompt.startswith("!ls "):
            dirpath = prompt[3:].strip() if len(prompt) > 3 else ""
            if not dirpath:
                dirpath = self.work_dir
            else:
                dirpath = os.path.expanduser(dirpath)
                if not os.path.isabs(dirpath):
                    dirpath = os.path.join(self.work_dir, dirpath)
            if not os.path.isdir(dirpath):
                await message.reply(f"Directory not found: `{dirpath}`")
                return
            entries = sorted(os.listdir(dirpath))
            listing = "\n".join(
                f"{'📁' if os.path.isdir(os.path.join(dirpath, e)) else '📄'} {e}"
                for e in entries
                if not e.startswith(".")
            )
            if not listing:
                listing = "(empty)"
            await message.reply(f"**`{dirpath}`**\n```\n{listing[:1800]}\n```")
            return

        # !rm <file> — delete a file
        if prompt.startswith("!rm "):
            filepath = os.path.expanduser(prompt[4:].strip())
            if not os.path.isabs(filepath):
                filepath = os.path.join(self.work_dir, filepath)
            if not os.path.exists(filepath):
                await message.reply(f"Not found: `{filepath}`")
                return
            if os.path.isdir(filepath):
                await message.reply(f"That's a directory. Use `!rmdir` if you really want to delete it.")
                return
            try:
                os.remove(filepath)
                await message.reply(f"Deleted `{filepath}`")
            except Exception as e:
                await message.reply(f"Error: {e}")
            return

        # !run <command> — run a shell command directly, no AI
        if prompt.startswith("!run "):
            cmd = prompt[5:].strip()
            if not cmd:
                await message.reply("Usage: `!run <command>`")
                return
            try:
                proc = await asyncio.create_subprocess_shell(
                    cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    cwd=self.work_dir,
                )
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=60)
                output = stdout.decode().strip()
                if not output:
                    output = f"(no output, exit code {proc.returncode})"
                elif proc.returncode != 0:
                    output = f"{output}\n\n(exit code {proc.returncode})"
            except asyncio.TimeoutError:
                proc.kill()
                output = "Command timed out (60s limit)"
            except Exception as e:
                output = f"Error: {e}"

            if len(output) <= 1900:
                await message.reply(f"```\n{output}\n```")
            else:
                # Send as file attachment if too long
                with open("/tmp/discord_cmd_output.txt", "w") as f:
                    f.write(output)
                await message.reply(
                    f"Output too long ({len(output)} chars):",
                    file=discord.File("/tmp/discord_cmd_output.txt", filename="output.txt"),
                )
            return

        # !start <command> — start an interactive process
        if prompt.startswith("!start "):
            if self.active_proc and self.active_proc.returncode is None:
                await message.reply("A process is already running. Use `!stop` first.")
                return
            cmd = prompt[7:].strip()
            if not cmd:
                await message.reply("Usage: `!start <command>`")
                return
            try:
                self.active_proc = await asyncio.create_subprocess_shell(
                    cmd,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    cwd=self.work_dir,
                    env={**os.environ, "PYTHONUNBUFFERED": "1"},
                )
                await message.reply(f"Started `{cmd}`. Your messages are now sent as input. Use `!stop` to end.")
                self._output_task = asyncio.create_task(
                    self._read_proc_output(message.channel)
                )
            except Exception as e:
                await message.reply(f"Error: {e}")
                self.active_proc = None
            return

        # !stop — kill the interactive process
        if prompt == "!stop":
            if not self.active_proc or self.active_proc.returncode is not None:
                await message.reply("No process is running.")
                return
            self.active_proc.kill()
            await message.reply("Process killed.")
            self.active_proc = None
            return

        # If an interactive process is running, send message as stdin
        if self.active_proc and self.active_proc.returncode is None:
            try:
                self.active_proc.stdin.write(prompt.encode() + b"\n")
                await self.active_proc.stdin.drain()
            except Exception as e:
                await message.reply(f"Process error: {e}")
                self.active_proc = None
            return

        # Show typing indicator while Claude works
        async with message.channel.typing():
            try:
                cmd = [
                    CLAUDE_PATH, "-p", prompt,
                    "--allowedTools", "Read,Write,Edit,Glob,Grep,Bash,NotebookEdit",
                    "--output-format", "json",
                ]
                if self.session_id:
                    cmd.extend(["--resume", self.session_id])

                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=self.work_dir,
                    env={
                        **{k: v for k, v in os.environ.items() if k != "CLAUDECODE"},
                        "CLAUDE_FROM_DISCORD": "1",
                    },
                )
                stdout, stderr = await proc.communicate()
                raw = stdout.decode().strip()
                err = stderr.decode().strip()

                # Parse JSON output to get response and session ID
                try:
                    data = json.loads(raw)
                    response = data.get("result", "")
                    sid = data.get("session_id", "")
                    if sid:
                        self.session_id = sid
                        self._save_state()
                except json.JSONDecodeError:
                    response = raw

                if not response and err:
                    response = f"stderr:\n```\n{err[:1500]}\n```"
                if proc.returncode != 0 and not response:
                    response = f"claude exited with code {proc.returncode}"
            except FileNotFoundError:
                response = "Error: `claude` CLI not found. Set CLAUDE_PATH env var."
            except Exception as e:
                response = f"Error: {e}"

        if not response:
            response = "(no output)"

        # Discord has a 2000 char limit — split into chunks
        if len(response) <= 2000:
            await message.reply(response)
        else:
            chunks = [response[i : i + 1990] for i in range(0, len(response), 1990)]
            for i, chunk in enumerate(chunks):
                if i == 0:
                    await message.reply(chunk)
                else:
                    await message.channel.send(chunk)

    async def _read_proc_output(self, channel):
        """Background task: reads stdout from the interactive process and sends to Discord."""
        buffer = ""
        proc = self.active_proc
        while True:
            try:
                data = await asyncio.wait_for(
                    proc.stdout.read(4096), timeout=0.5
                )
                if not data:
                    # EOF — process closed stdout, drain is done
                    break
                buffer += data.decode(errors="replace")
            except asyncio.TimeoutError:
                # No new data in 0.5s — flush whatever we have
                if buffer:
                    while len(buffer) > 1900:
                        await channel.send(f"```\n{buffer[:1900]}\n```")
                        buffer = buffer[1900:]
                    await channel.send(f"```\n{buffer}\n```")
                    buffer = ""
        # Flush remaining buffer after EOF
        if buffer:
            while len(buffer) > 1900:
                await channel.send(f"```\n{buffer[:1900]}\n```")
                buffer = buffer[1900:]
            if buffer:
                await channel.send(f"```\n{buffer}\n```")
        await proc.wait()
        await channel.send(f"*Process ended (exit code {proc.returncode})*")
        self.active_proc = None

    async def close(self):
        if self.web_runner:
            await self.web_runner.cleanup()
        await super().close()


def main():
    # Prevent multiple instances using a lock file
    lock_path = CLAUDE_DIR / "hooks" / "discord_approval" / "bot.lock"
    lock_file = open(lock_path, "w")
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Another bot instance is already running. Exiting.")
        sys.exit(0)
    lock_file.write(str(os.getpid()))
    lock_file.flush()

    if not TOKEN:
        print("Error: Set DISCORD_APPROVAL_BOT_TOKEN environment variable")
        sys.exit(1)
    if not CHANNEL_ID:
        print("Error: Set DISCORD_APPROVAL_CHANNEL_ID environment variable")
        sys.exit(1)

    bot = ApprovalBot()
    bot.run(TOKEN)


if __name__ == "__main__":
    main()
