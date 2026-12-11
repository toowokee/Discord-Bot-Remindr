import logging
import os
import re
from datetime import datetime, timedelta, timezone as dt_timezone

import discord
from discord import app_commands
from discord.ext import tasks
from dotenv import load_dotenv

try:
    import zoneinfo
except ImportError:
    from backports import zoneinfo

import dateparser

import database
import errors

load_dotenv()
log = logging.getLogger(__name__)



DURATION_RE = re.compile(r"^(\d+)\s*([mhd])$", re.IGNORECASE)
UNITS = {"m": "minutes", "h": "hours", "d": "days"}

MAX_REMINDERS_PER_USER = 25
MAX_REMINDER_MESSAGE = 1024

TEXT_COMMANDS = {
    ".commands": "Show the list of commands",
    ".christmas": "Countdown to Christmas",
}


def parse_duration(value: str) -> timedelta | None:
    m = DURATION_RE.match(value.strip())
    if m:
        n, unit = int(m.group(1)), m.group(2).lower()
        return timedelta(**{UNITS[unit]: n})
    
    dt = dateparser.parse(value, settings={'PREFER_DATES_FROM': 'future'})
    if dt:
        now = datetime.now()
        if dt.tzinfo:
            now = now.astimezone(dt.tzinfo)
        if dt > now:
            return dt - now
            
    return None


def parse_repeat_interval(value: str) -> timedelta | None:
    m = DURATION_RE.fullmatch(value.strip())
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2).lower()
    if n == 0:
        return None
    return timedelta(**{UNITS[unit]: n})


def utcnow() -> datetime:
    return datetime.now(dt_timezone.utc)


def resolve_tz(user_id: int) -> dt_timezone | zoneinfo.ZoneInfo:
    name = database.get_user_timezone(user_id)
    if name:
        try:
            return zoneinfo.ZoneInfo(name)
        except Exception:
            pass
    return dt_timezone.utc

def build_target_mentions(targets_str: str | None) -> str:
    if not targets_str:
        return ""
    parts = []
    for entry in targets_str.split(","):
        entry = entry.strip()
        if entry.startswith("role:"):
            parts.append(f"<@&{entry[5:]}>")
        elif entry.startswith("user:"):
            parts.append(f"<@{entry[5:]}>")
    return " ".join(parts)


def reminder_embed(rows: list, title: str = "Your Reminders") -> discord.Embed:
    embed = discord.Embed(title=title, color=0x5865F2)
    for r in rows:
        due = datetime.fromisoformat(r["due_at"]).replace(tzinfo=dt_timezone.utc)
        ts = "⚠️ overdue" if due <= utcnow() else discord.utils.format_dt(due, style="R")
        label = f"{r['id']} — {ts}"
        if r["snooze_count"]:
            label += f" *(snoozed {r['snooze_count']}×)*"
        if r["recur"]:
            label += f" 🔁 every {r['recur']}"
        body = r["message"]
        if r["targets"]:
            body += f"\n*Also notifying: {build_target_mentions(r['targets'])}*"
        embed.add_field(name=label, value=body, inline=False)
    embed.set_footer(text=f"{len(rows)} active reminder{'s' if len(rows) != 1 else ''}")
    return embed


def commands_embed(tree: app_commands.CommandTree) -> discord.Embed:
    slash_lines = [
        f"`/{cmd.name}` — {cmd.description}"
        for cmd in sorted(tree.get_commands(), key=lambda c: c.name)
    ]
    text_lines = [f"`{trigger}` — {desc}" for trigger, desc in TEXT_COMMANDS.items()]

    embed = discord.Embed(title="Available Commands", color=0x5865F2)
    embed.add_field(name="Slash Commands", value="\n".join(slash_lines), inline=False)
    embed.add_field(name="Text Commands", value="\n".join(text_lines), inline=False)
    embed.set_footer(text=f"{len(slash_lines)} slash commands, {len(text_lines)} text commands")
    return embed


class ReminderPaginator(discord.ui.View):
    def __init__(self, rows: list, user_id: int):
        super().__init__(timeout=300)
        self.rows = rows
        self.user_id = user_id
        self.page = 0
        self.max_page = max(0, (len(rows) - 1) // 5)
        self._update_buttons()

    def _update_buttons(self):
        self.prev_btn.disabled = self.page == 0
        self.next_btn.disabled = self.page == self.max_page

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("Not your reminders.", ephemeral=True)
            return
        self.page -= 1
        self._update_buttons()
        await interaction.response.edit_message(embed=reminder_embed(self.rows[self.page*5:(self.page+1)*5]), view=self)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("Not your reminders.", ephemeral=True)
            return
        self.page += 1
        self._update_buttons()
        await interaction.response.edit_message(embed=reminder_embed(self.rows[self.page*5:(self.page+1)*5]), view=self)





class ReminderBot(discord.Client):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self) -> None:
        database.init_db()
        errors.register(self.tree)
        self._register_commands()
        self._check_reminders.start()

    async def on_ready(self) -> None:
        await self.tree.sync()
        log.info("Logged in as %s (id=%d)", self.user, self.user.id)
        await self.change_presence(activity=discord.Activity(
            type=discord.ActivityType.watching,
            name="for /remind",
        ))

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot:
            return

        content = message.content.strip().lower()

        if content == ".commands":
            await message.channel.send(embed=commands_embed(self.tree))
            return



        if content != ".christmas":
            return

        tz = resolve_tz(message.author.id)
        now = utcnow().astimezone(tz)
        target = now.replace(month=12, day=25, hour=0, minute=0, second=0, microsecond=0)
        if now.date() > target.date():
            target = target.replace(year=target.year + 1)

        if now.date() == target.date():
            embed = discord.Embed(description="🎄 It's Christmas! Merry Christmas!", color=0xC8102E)
            await message.channel.send(embed=embed)
            return

        delta = target - now
        days, rem = divmod(int(delta.total_seconds()), 86400)
        hours, minutes = divmod(rem // 60, 60)

        parts = []
        if days:
            parts.append(f"{days} day{'s' if days != 1 else ''}")
        if hours:
            parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
        parts.append(f"{minutes} minute{'s' if minutes != 1 else ''}")
        if len(parts) > 1:
            countdown = ", ".join(parts[:-1]) + f" and {parts[-1]}"
        else:
            countdown = parts[0]

        embed = discord.Embed(description=f" **{countdown}** until Christmas!🎄", color=0xC8102E)
        await message.channel.send(embed=embed)

    def _register_commands(self) -> None:

        @self.tree.command(description="Configure the bot for this server (admin only)")
        @app_commands.describe(fallback_channel="Channel used when a reminder DM can't be sent")
        @app_commands.default_permissions(administrator=True)
        @app_commands.checks.has_permissions(administrator=True)
        @app_commands.guild_only()
        async def setup(
            interaction: discord.Interaction,
            fallback_channel: discord.TextChannel,
        ) -> None:
            database.set_fallback_channel(interaction.guild_id, fallback_channel.id)
            await interaction.response.send_message(
                f"Done. Failed DMs will fall back to {fallback_channel.mention}.",
                ephemeral=True,
            )

        @self.tree.command(description="Set your timezone for accurate reminder times")
        @app_commands.describe(tz="IANA timezone name, e.g. America/New_York or Europe/London")
        async def timezone(interaction: discord.Interaction, tz: str) -> None:
            try:
                zoneinfo.ZoneInfo(tz)
            except (zoneinfo.ZoneInfoNotFoundError, KeyError):
                await interaction.response.send_message(
                    f"Unknown timezone `{tz}`. Use an IANA name like `America/New_York`, "
                    "`Europe/London`, or `Asia/Tokyo`.",
                    ephemeral=True,
                )
                return
            database.set_user_timezone(interaction.user.id, tz)
            await interaction.response.send_message(
                f"Got it — your timezone is now set to **{tz}**. "
                "Future reminders will show times in your local zone.",
                ephemeral=True,
            )

        @self.tree.command(description="Set a reminder (e.g. /remind 10m Take a break)")
        @app_commands.describe(
            when="How long from now: 10m, 2h, 1d",
            message="What to remind you about",
            repeat="Repeat interval: 1h, 1d, 7d, etc. Leave blank for a one-time reminder.",
            mention="Extra @user or @role to ping alongside you (optional)",
        )
        async def remind(
            interaction: discord.Interaction,
            when: str,
            message: str,
            repeat: str | None = None,
            mention: str | None = None,
        ) -> None:
            delta = parse_duration(when)
            if not delta:
                await interaction.response.send_message(
                    "Invalid time — use `<n>m`, `<n>h`, or `<n>d` (e.g. `30m`, `2h`, `1d`).",
                    ephemeral=True,
                )
                return

            if len(message) > MAX_REMINDER_MESSAGE:
                await interaction.response.send_message(
                    f"Reminder message is too long (maximum {MAX_REMINDER_MESSAGE} characters).",
                    ephemeral=True,
                )
                return

            if repeat and not parse_repeat_interval(repeat):
                await interaction.response.send_message(
                    "Invalid repeat interval — same format as `when` (e.g. `1d`, `12h`).",
                    ephemeral=True,
                )
                return

            existing = database.get_user_reminders(interaction.user.id)
            if len(existing) >= MAX_REMINDERS_PER_USER:
                await interaction.response.send_message(
                    f"You're at the limit of {MAX_REMINDERS_PER_USER} active reminders. "
                    "Delete some with `/delete` first.",
                    ephemeral=True,
                )
                return

            targets: list[str] = []
            if mention:
                for role_id in re.findall(r"<@&(\d+)>", mention):
                    targets.append(f"role:{role_id}")
                for user_id_str in re.findall(r"<@!?(\d+)>", mention):
                    targets.append(f"user:{user_id_str}")

            due_at = utcnow() + delta
            reminder_id = database.add_reminder(
                user_id=interaction.user.id,
                guild_id=getattr(interaction.guild, "id", None),
                channel_id=interaction.channel_id,
                message=message,
                due_at=due_at,
                recur=repeat,
                targets=targets or None,
            )

            ts = discord.utils.format_dt(due_at.astimezone(dt_timezone.utc), style="R")
            desc = f"⏰ I'll ping you {ts}.\n\n> {message}"
            if repeat:
                desc += f"\n\n🔁 Repeats every **{repeat}**"
            if targets:
                mentions_preview = build_target_mentions(",".join(targets))
                desc += f"\n👥 Also notifying: {mentions_preview}"

            embed = discord.Embed(description=desc, color=0x57F287)
            embed.set_footer(text=f"Reminder {reminder_id} • cancel anytime with /delete {reminder_id}")
            await interaction.response.send_message(embed=embed, ephemeral=True)

        @self.tree.command(name="remindgroup", description="Remind a role or set of users in a channel")
        @app_commands.describe(
            when="How long from now: 10m, 2h, 1d",
            message="What to remind everyone about",
            role="Role to ping (optional)",
            extra_user="An additional user to mention (optional)",
        )
        @app_commands.guild_only()
        async def remindgroup(
            interaction: discord.Interaction,
            when: str,
            message: str,
            role: discord.Role | None = None,
            extra_user: discord.Member | None = None,
        ) -> None:
            delta = parse_duration(when)
            if not delta:
                await interaction.response.send_message(
                    "Invalid time — use `<n>m`, `<n>h`, or `<n>d`.",
                    ephemeral=True,
                )
                return

            if len(message) > MAX_REMINDER_MESSAGE:
                await interaction.response.send_message(
                    f"Reminder message is too long (maximum {MAX_REMINDER_MESSAGE} characters).",
                    ephemeral=True,
                )
                return

            existing = database.get_user_reminders(interaction.user.id)
            if len(existing) >= MAX_REMINDERS_PER_USER:
                await interaction.response.send_message(
                    f"You're at the limit of {MAX_REMINDERS_PER_USER} reminders.",
                    ephemeral=True,
                )
                return

            targets: list[str] = []
            if role:
                targets.append(f"role:{role.id}")
            if extra_user:
                targets.append(f"user:{extra_user.id}")

            due_at = utcnow() + delta
            reminder_id = database.add_reminder(
                user_id=interaction.user.id,
                guild_id=interaction.guild_id,
                channel_id=interaction.channel_id,
                message=message,
                due_at=due_at,
                targets=targets or None,
            )

            ts = discord.utils.format_dt(due_at.astimezone(dt_timezone.utc), style="R")
            mentions_preview = build_target_mentions(",".join(targets)) if targets else "no extra mentions"
            embed = discord.Embed(
                description=(
                    f"⏰ Group reminder set for {ts}.\n\n"
                    f"> {message}\n\n"
                    f"👥 Will ping: you + {mentions_preview}"
                ),
                color=0x5865F2,
            )
            embed.set_footer(text=f"Reminder {reminder_id}")
            await interaction.response.send_message(embed=embed, ephemeral=True)

        @self.tree.command(description="List your active reminders")
        async def reminders(interaction: discord.Interaction) -> None:
            rows = database.get_user_reminders(interaction.user.id)
            if not rows:
                await interaction.response.send_message("No active reminders.", ephemeral=True)
                return
            if len(rows) > 5:
                view = ReminderPaginator(rows, interaction.user.id)
                await interaction.response.send_message(embed=reminder_embed(rows[:5]), view=view, ephemeral=True)
            else:
                await interaction.response.send_message(embed=reminder_embed(rows), ephemeral=True)

        @self.tree.command(description="Edit an existing reminder")
        @app_commands.describe(
            id="Reminder ID to edit",
            when="New time (leave blank to keep current)",
            message="New message (leave blank to keep current)",
            repeat="New repeat interval (leave blank to keep current)",
        )
        async def edit(
            interaction: discord.Interaction,
            id: int,
            when: str | None = None,
            message: str | None = None,
            repeat: str | None = None,
        ) -> None:
            row = database.get_reminder(id, interaction.user.id)
            if not row:
                await interaction.response.send_message(f"No reminder {id} found.", ephemeral=True)
                return

            new_message = message if message is not None else row["message"]
            new_recur = repeat if repeat is not None else row["recur"]
            
            due_at = datetime.fromisoformat(row["due_at"])
            if when:
                delta = parse_duration(when)
                if not delta:
                    await interaction.response.send_message("Invalid time.", ephemeral=True)
                    return
                due_at = utcnow() + delta

            if message is not None and len(new_message) > MAX_REMINDER_MESSAGE:
                await interaction.response.send_message(
                    f"Reminder message is too long (maximum {MAX_REMINDER_MESSAGE} characters).",
                    ephemeral=True,
                )
                return

            if new_recur and not parse_repeat_interval(new_recur):
                await interaction.response.send_message("Invalid repeat interval.", ephemeral=True)
                return

            database.edit_reminder(id, interaction.user.id, new_message, due_at, new_recur)
            await interaction.response.send_message(f"Reminder {id} updated.", ephemeral=True)

        @self.tree.command(description="Delete a reminder by ID")
        @app_commands.describe(id="Reminder ID shown in /reminders")
        async def delete(interaction: discord.Interaction, id: int) -> None:
            if database.delete_reminder(id, interaction.user.id):
                await interaction.response.send_message(f"Reminder {id} deleted.", ephemeral=True)
            else:
                await interaction.response.send_message(
                    f"No reminder {id} found (or it's not yours).",
                    ephemeral=True,
                )

        @self.tree.command(name="clear", description="Delete ALL of your reminders at once")
        async def clear(interaction: discord.Interaction) -> None:
            count = database.clear_user_reminders(interaction.user.id)
            if count:
                await interaction.response.send_message(
                    f"Cleared {count} reminder{'s' if count != 1 else ''}.",
                    ephemeral=True,
                )
            else:
                await interaction.response.send_message("No active reminders to clear.", ephemeral=True)

    @tasks.loop(seconds=5)
    async def _check_reminders(self) -> None:
        due_rows = database.get_due_reminders(utcnow())
        for row in due_rows:
            delivered = await self._deliver(row)
            if not delivered:
                continue
            if row["recur"]:
                delta = parse_repeat_interval(row["recur"])
                if delta:
                    new_due = utcnow() + delta
                    database.reschedule_recurring(row["id"], new_due)
            else:
                database.delete_reminder(row["id"], row["user_id"])

    @_check_reminders.before_loop
    async def _before_check(self) -> None:
        await self.wait_until_ready()

    @_check_reminders.error
    async def _check_error(self, error: Exception) -> None:
        log.exception("Error in reminder loop: %s", error)

    async def _deliver(self, row: dict) -> bool:
        ping = f"<@{row['user_id']}>"
        extra_mentions = build_target_mentions(row["targets"])
        if extra_mentions:
            ping += f" {extra_mentions}"
        
        embed = discord.Embed(
            title="⏰ Reminder",
            description=row["message"],
            color=0x5865F2,
            timestamp=utcnow()
        )
        
        footer_text = f"Reminder {row['id']}"
        if row["recur"]:
            footer_text += f" • Repeats every {row['recur']}"
            
        embed.set_footer(text=footer_text)

        try:
            user = self.get_user(row["user_id"]) or await self.fetch_user(row["user_id"])
            log.info("Delivering reminder %d to user %d (%s)", row["id"], row["user_id"], user)
            await user.send(content=ping, embed=embed)
            log.info("Reminder %d delivered successfully", row["id"])
            return True
        except discord.Forbidden:
            log.warning("Forbidden — user %d has DMs disabled", row["user_id"])
            if row["guild_id"]:
                fallback_id = database.get_fallback_channel(row["guild_id"])
                if fallback_id:
                    guild = self.get_guild(row["guild_id"])
                    if guild:
                        channel = guild.get_channel(fallback_id)
                        if channel:
                            try:
                                await channel.send(
                                    content=f"*(DM failed for <@{row['user_id']}>)* {ping}",
                                    embed=embed,
                                )
                                return True
                            except discord.HTTPException as e:
                                log.warning(
                                    "HTTPException delivering reminder %d to fallback channel: %s",
                                    row["id"],
                                    e,
                                )
        except discord.HTTPException as e:
            log.warning("HTTPException delivering reminder %d: %s", row["id"], e)
        except Exception as e:
            log.exception("Unexpected error delivering reminder %d: %s", row["id"], e)
        return False


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )
    token = os.environ.get("DISCORD_TOKEN")
    if not token:
        raise SystemExit("DISCORD_TOKEN is not set. Copy .env.example to .env and fill it in.")
    ReminderBot().run(token, log_handler=None)


if __name__ == "__main__":
    main()
