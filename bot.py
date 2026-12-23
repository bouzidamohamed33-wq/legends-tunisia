import asyncio
import bisect
import io
import json
import os
import random
import re
import sys
import threading
import time
from datetime import timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import discord
from discord import app_commands
from discord.abc import Messageable
from discord.ext import commands, tasks
from dotenv import load_dotenv

from welcome_card import build_welcome_card, AVATAR_SIZE, AVATAR_POSITION, FONT_SIZE
from punishment_card import LABELS as PUNISHMENT_LABELS, build_punishment_card
from level_up_card import build_level_up_card
from level_up_gif import build_level_up_gif
from rank_gif import build_rank_gif
from voice_panel_gif import build_voice_panel_gif

import gc

# Each animated GIF (level-up, rank, voice panel) peaks at ~240 MB while rendering.
# Two or more at once went over Render Free's 512 MB and the instance was killed
# (restart -> full startup -> Discord rate limits). Render them one at a time:
# the others simply wait their turn, nothing is skipped.
_GIF_RENDER_SLOTS = asyncio.Semaphore(max(1, int(os.getenv("GIF_RENDER_CONCURRENCY", "1"))))


def _one_gif_at_a_time(build):
    async def wrapper(*args, **kwargs):
        async with _GIF_RENDER_SLOTS:
            try:
                return await build(*args, **kwargs)
            finally:
                gc.collect()

    return wrapper


build_level_up_gif = _one_gif_at_a_time(build_level_up_gif)
build_rank_gif = _one_gif_at_a_time(build_rank_gif)
build_voice_panel_gif = _one_gif_at_a_time(build_voice_panel_gif)

load_dotenv()


def _env_channel_id(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw or raw.lower() in ("0", "none", "false"):
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise SystemExit(f"Invalid {name}={raw!r} — must be a numeric Discord channel ID.") from exc


TOKEN = os.getenv("DISCORD_TOKEN")
if not TOKEN:
    raise SystemExit("Missing DISCORD_TOKEN. Copy .env.example to .env and add your bot token.")

CREATE_CHANNEL_ID = _env_channel_id("CREATE_CHANNEL_ID", 1517870390968582155)

SUPPORT_CHANNEL_ID = _env_channel_id("SUPPORT_CHANNEL_ID", 1518020513174130769)

VERIFICATION_1_ID = _env_channel_id("VERIFICATION_1_ID", 1517597478378143937)
VERIFICATION_2_ID = _env_channel_id("VERIFICATION_2_ID", 1517666468593143940)
VERIFY_PANEL_CHANNEL_ID = _env_channel_id("VERIFY_PANEL_CHANNEL_ID", 1538183656563155034)  # ✅ Verify button panel lives here
VERIFY_RESULT_CHANNEL_ID = _env_channel_id("VERIFY_RESULT_CHANNEL_ID", 1538183182199955606)  # verification audit log
STAFF_ROLE_ID = 1517586424306598140
TRIAL_STAFF_ROLE_ID = 1536024113892687892  # Trial Staff — treated the same as Staff everywhere
MODERATION_ROLE_ID = 1534781116722974772  # Moderation team — support/tickets, treated the same as Staff everywhere

NOT_VERIFIED_ROLE_ID = 1517593118399139840
WELCOME_CHANNEL_ID = 1511674200543199333

# Roles auto-assigned when a member joins the server
NEW_MEMBER_ROLE_IDS = [
    1523437275768291400,
    1523437226330030270,
    1523437146739052604,
    1523441776331853844,
    1523441832095252564,
]
JOIN_AUTO_ROLE_IDS = [NOT_VERIFIED_ROLE_ID, *NEW_MEMBER_ROLE_IDS]

BOY_ROLE_ID = 1517606739812417647  # also the "Male Verified" role given by the Verify Panel
GIRL_ROLE_ID = 1517606871064776804  # also the "Female Verified" role given by the Verify Panel

# Support: user HAS any of these roles → no alert (staff/support team)
SUPPORT_NOTIFY_ROLE_IDS = [
    1511828976732209252,
    1517587986756141226,
    1518010456030183465,
    1518229368261054647,
    1518010188685246464,
    1517605837252853951,
    1517586424306598140,
    TRIAL_STAFF_ROLE_ID,
    MODERATION_ROLE_ID,
]

# Full staff list: Staff + Trial Staff + Moderation, treated identically everywhere (tickets,
# punishment panel, room permissions, staff alerts). Add more staff role IDs here.
STAFF_ROLE_IDS = [
    STAFF_ROLE_ID,
    TRIAL_STAFF_ROLE_ID,
    MODERATION_ROLE_ID,
]

GIVEAWAY_CHANNEL_ID = 1518721917312434197
GIVEAWAY_ADMIN_ROLE_ID = 1511828976732209252
BAN_TIMEOUT_IMMUNE_ROLE_IDS = [GIVEAWAY_ADMIN_ROLE_ID]

# Trap channel: whoever writes here is banned on the spot (Head Admin role = GIVEAWAY_ADMIN_ROLE_ID
# is immune through BAN_TIMEOUT_IMMUNE_ROLE_IDS) and the usual punishment card is posted.
AUTO_BAN_CHANNEL_ID = 1569842436921102426
AUTO_BAN_REASON = "Automatic ban: Sending messages in this channel is prohibited. No exceptions"

TICKET_PANEL_CHANNEL_ID = 1534182107310719037
TICKET_LOG_CHANNEL_ID = 1522527871887998987
TICKET_CATEGORY_ID = 1523436013337448638
_env_ticket_cat = os.getenv("TICKET_CATEGORY_ID", "").strip()
if _env_ticket_cat and _env_ticket_cat not in ("0", "none", "false"):
    TICKET_CATEGORY_ID = int(_env_ticket_cat)

TICKET_EMOJI_SUPPORT = discord.PartialEmoji(name="51395", id=1523430687493984417)
TICKET_EMOJI_REPORT = discord.PartialEmoji(name="51795", id=1523430684150988894)
TICKET_EMOJI_BUGS = discord.PartialEmoji(name="51796", id=1523430685740630026)

TICKET_CATEGORIES = {
    "support": {
        "label": "Support",
        "emoji": TICKET_EMOJI_SUPPORT,
        "description": "General help and questions",
        "button_style": discord.ButtonStyle.primary,
    },
    "report": {
        "label": "Report",
        "emoji": TICKET_EMOJI_REPORT,
        "description": "Report a user or rule break",
        "button_style": discord.ButtonStyle.danger,
    },
    "bugs": {
        "label": "Bugs",
        "emoji": TICKET_EMOJI_BUGS,
        "description": "Report a bug or technical issue",
        "button_style": discord.ButtonStyle.secondary,
    },
}

TICKET_PANEL_TITLE = "🎫 Support Tickets"
TICKET_TOPIC_PREFIX = "legends-ticket:"

PUNISHMENT_LOG_CHANNEL_ID = 1522676265381793876

BOT_VOICE_CHANNEL_ID = 1533639367590019183

VOICE_LEVEL_SKIP_CHANNEL_IDS = frozenset({
    CREATE_CHANNEL_ID,
    SUPPORT_CHANNEL_ID,
    VERIFICATION_1_ID,
    VERIFICATION_2_ID,
    BOT_VOICE_CHANNEL_ID,
})
BOT_CHAT_CHANNEL_ID = int(os.getenv("BOT_CHAT_CHANNEL_ID", "1518023858765168771"))
BOT_CHAT_MESSAGE = os.getenv("BOT_CHAT_MESSAGE", "")
BOT_BUILD_ID = "2026-12-23-no-crash-loop"

LEVEL_LOG_CHANNEL_ID = 1517921554510385242
LEVEL_MINUTES_BASE = 5           # levels 1..LEVEL_EASY_CAP: level N costs 5*N min
LEVEL_EASY_CAP = 15              # up to here the curve is the old gentle one
LEVEL_100_TARGET_HOURS = 600     # voice hours to hit level 100 (~5 months at ~4h/day)
LEVEL_HARD_EXPONENT = 1.5        # >1 = each level past the cap costs more than the last
MAX_VOICE_LEVEL = 1000
LEVELS_BACKUP_CHANNEL_ID = _env_channel_id(
    "LEVELS_BACKUP_CHANNEL_ID", BOT_CHAT_CHANNEL_ID
)
LEVELS_BACKUP_HOURS = max(1.0, float(os.getenv("LEVELS_BACKUP_HOURS", "1")))
LEVELS_BACKUP_MARKER = "LEGENDS_LEVELS_BACKUP"
LEVELS_BACKUP_FILENAME = "levels_database.json"
LEVELS_BACKUP_KEEP = max(1, int(os.getenv("LEVELS_BACKUP_KEEP", "5")))
LEVELS_RESTORE_FROM_DISCORD = os.getenv("LEVELS_RESTORE_FROM_DISCORD", "true").lower() in (
    "1",
    "true",
    "yes",
)

# Warnings backup — same Render-safe pattern as levels (local disk is wiped on redeploy).
WARNINGS_BACKUP_CHANNEL_ID = _env_channel_id(
    "WARNINGS_BACKUP_CHANNEL_ID", BOT_CHAT_CHANNEL_ID
)
WARNINGS_BACKUP_HOURS = max(1.0, float(os.getenv("WARNINGS_BACKUP_HOURS", "1")))
WARNINGS_BACKUP_MARKER = "LEGENDS_WARNINGS_BACKUP"
WARNINGS_BACKUP_FILENAME = "warnings_database.json"
WARNINGS_BACKUP_KEEP = max(1, int(os.getenv("WARNINGS_BACKUP_KEEP", "5")))
WARNINGS_RESTORE_FROM_DISCORD = os.getenv("WARNINGS_RESTORE_FROM_DISCORD", "true").lower() in (
    "1",
    "true",
    "yes",
)


def _env_role_id(name: str, default: int = 0) -> int:
    raw = os.getenv(name, "").strip()
    if not raw or raw.lower() in ("0", "none", "false"):
        return default
    try:
        return int(raw)
    except ValueError:
        print(f"Invalid {name}={raw!r} — must be a numeric Discord role ID.")
        return default


# Voice level → role ID. Edit IDs here (0 = disabled).
# Developer Mode → Roles → right-click role → Copy ID
LEVEL_ROLE_MILESTONES: dict[int, int] = {
    5: 1526536541273460777,   # Level 5 role ID
    10: 1518012453001232526,   # Level 10 role ID
    15: 1530604085898903693,   # Level 15 role ID
    20: 1518012596824047677,   # Level 20 role ID
    30: 1518012707553546421,  # Level 30 role ID
    40: 1518012815116468284,  # Level 40 role ID
    50: 1518012943940325406 ,  # Level 50 role ID
    60: 1518805640594850002,  # Level 60 role ID
    70: 1518805913530535987,  # Level 70 role ID
    80: 1518806076009746543,  # Level 80 role ID
    90: 1518806185896185936,  # Level 90 role ID
    100: 1518806344373637271,  # Level 100 role ID
}
# Optional: Render env LEVEL_ROLE_10=… overrides the value above when set.
for _lvl in LEVEL_ROLE_MILESTONES:
    _env_rid = _env_role_id(f"LEVEL_ROLE_{_lvl}")
    if _env_rid:
        LEVEL_ROLE_MILESTONES[_lvl] = _env_rid

BOT_CHAT_KEEPALIVE_MINUTES = max(5.0, float(os.getenv("BOT_CHAT_KEEPALIVE_MINUTES", "30")))
EMPTY_ROOM_CLEANUP_MINUTES = max(5.0, float(os.getenv("EMPTY_ROOM_CLEANUP_MINUTES", "10")))
PUNISHMENT_POST_CAP = max(1, int(os.getenv("PUNISHMENT_POST_CAP", "5")))
WELCOME_POST_CAP = max(1, int(os.getenv("WELCOME_POST_CAP", "5")))
SYNCROLES_MEMBER_DELAY = max(0.0, float(os.getenv("SYNCROLES_MEMBER_DELAY", "0.35")))
GUILD_INIT_STEP_DELAY = max(0.0, float(os.getenv("GUILD_INIT_STEP_DELAY", "0.4")))

# Server default: chat/voice-text notifications only on @mentions (not every message)
SET_DEFAULT_NOTIFICATIONS_ONLY_MENTIONS = os.getenv(
    "SET_DEFAULT_NOTIFICATIONS_ONLY_MENTIONS", "true"
).lower() in ("1", "true", "yes")

def _start_background_tasks():
    if not bot_chat_keepalive_task.is_running():
        bot_chat_keepalive_task.start()
    if not empty_temp_rooms_cleanup_task.is_running():
        empty_temp_rooms_cleanup_task.start()
    if not update_voice_levels_task.is_running():
        update_voice_levels_task.start()
    if not levels_backup_task.is_running():
        levels_backup_task.start()
    if not warnings_backup_task.is_running():
        warnings_backup_task.start()


intents = discord.Intents.default()
intents.voice_states = True
intents.guilds = True
intents.message_content = True
intents.members = True

COMMAND_PREFIX = "!"
bot = commands.Bot(command_prefix=COMMAND_PREFIX, intents=intents, status=discord.Status.dnd)
_startup_done = False
_punishment_post_count = 0
_punishment_post_bucket = 0
_welcome_post_count = 0
_welcome_post_bucket = 0


# ---------------------------------------------------------------------------
# Global block circuit breaker.
# When Discord / Cloudflare blocks the whole bot ("exceeding global rate limits",
# error code 0), EVERY request sent during the block counts as another invalid
# request and keeps the ban going. So while blocked, nothing leaves the bot:
# requests fail locally with a 429 right away. When the wait is over, exactly one
# request is let through as a probe; if it works, everything resumes.
# Join-to-create rooms asked for during a block are queued and created as soon as
# the block lifts (see _retry_join_to_create_when_unblocked).
# ---------------------------------------------------------------------------
DISCORD_BLOCK_MIN_SECONDS = max(30.0, float(os.getenv("DISCORD_BLOCK_MIN_SECONDS", "60")))
DISCORD_BLOCK_MAX_SECONDS = max(
    DISCORD_BLOCK_MIN_SECONDS, float(os.getenv("DISCORD_BLOCK_MAX_SECONDS", "600"))
)
_discord_block_until = 0.0  # time.monotonic() deadline; 0 = not blocked
_discord_block_wait = 0.0  # current back-off, doubles while the block lasts
_discord_probe_in_flight = False
_discord_blocked_skips = 0


class _FakeBlockedResponse:
    status = 429
    reason = "Blocked locally (Discord global block)"
    headers: dict = {}


class DiscordBlockedLocally(discord.HTTPException):
    """Raised instead of sending a request while Discord has the bot globally blocked."""

    def __init__(self, remaining: float):
        super().__init__(_FakeBlockedResponse(), "global block active, request not sent")
        self.retry_after = max(1.0, remaining)


def _discord_block_remaining() -> float:
    if not _discord_block_until:
        return 0.0
    return max(0.0, _discord_block_until - time.monotonic())


def discord_api_blocked() -> bool:
    """True while a global block is active or its probe has not come back yet."""
    return bool(_discord_block_until) and (
        _discord_block_remaining() > 0 or _discord_probe_in_flight
    )


def _is_global_block(exc: discord.HTTPException) -> bool:
    if exc.status != 429 or isinstance(exc, DiscordBlockedLocally):
        return False
    text = str(getattr(exc, "text", "") or "").lower()
    code = getattr(exc, "code", None)
    return "global rate limit" in text or "cloudflare" in text or "1015" in text or code == 0


def _retry_after_header(exc: discord.HTTPException) -> float:
    try:
        return float(exc.response.headers.get("Retry-After") or 0)
    except Exception:
        return 0.0


def _install_global_block_guard(client: commands.Bot) -> None:
    http = client.http
    original_request = http.request

    async def guarded_request(route, **kwargs):
        global _discord_block_until, _discord_block_wait, _discord_probe_in_flight
        global _discord_blocked_skips
        is_probe = False
        if _discord_block_until:
            remaining = _discord_block_remaining()
            if remaining > 0 or _discord_probe_in_flight:
                _discord_blocked_skips += 1
                raise DiscordBlockedLocally(remaining or 5.0)
            _discord_probe_in_flight = True
            is_probe = True
        try:
            result = await original_request(route, **kwargs)
        except discord.HTTPException as exc:
            if _is_global_block(exc):
                if _discord_block_wait:
                    _discord_block_wait = min(_discord_block_wait * 2, DISCORD_BLOCK_MAX_SECONDS)
                else:
                    _discord_block_wait = DISCORD_BLOCK_MIN_SECONDS
                wait = max(_discord_block_wait, _retry_after_header(exc))
                _discord_block_until = time.monotonic() + wait
                print(
                    f"Discord GLOBAL block detected ({route.method} {route.path}). "
                    f"Pausing all requests for {wait:.0f}s (join-to-create is queued)."
                )
            elif is_probe:
                _end_global_block()  # API answered (even with an error): not blocked anymore
            raise
        finally:
            if is_probe:
                _discord_probe_in_flight = False
        if is_probe:
            _end_global_block()
        return result

    http.request = guarded_request


def _end_global_block() -> None:
    global _discord_block_until, _discord_block_wait, _discord_blocked_skips
    if not _discord_block_until:
        return
    print(
        f"Discord global block lifted — resuming ({_discord_blocked_skips} requests were held back)."
    )
    _discord_block_until = 0.0
    _discord_block_wait = 0.0
    _discord_blocked_skips = 0
    try:
        if bot.is_ready():
            asyncio.get_running_loop().create_task(_resync_voice_nick_emojis_after_block())
    except RuntimeError:
        pass


_install_global_block_guard(bot)


async def _await_rate_limit(exc: discord.HTTPException, *, label: str) -> None:
    wait = float(getattr(exc, "retry_after", 5) or 5) + 0.5
    print(f"{label}: rate limited, waiting {wait:.1f}s")
    await asyncio.sleep(wait)


def _should_post_punishment() -> bool:
    global _punishment_post_count, _punishment_post_bucket
    bucket = int(time.time() // 60)
    if bucket != _punishment_post_bucket:
        _punishment_post_bucket = bucket
        _punishment_post_count = 0
    if _punishment_post_count >= PUNISHMENT_POST_CAP:
        return False
    _punishment_post_count += 1
    return True


def _should_post_welcome() -> bool:
    global _welcome_post_count, _welcome_post_bucket
    bucket = int(time.time() // 60)
    if bucket != _welcome_post_bucket:
        _welcome_post_bucket = bucket
        _welcome_post_count = 0
    if _welcome_post_count >= WELCOME_POST_CAP:
        return False
    _welcome_post_count += 1
    return True


async def _api_call_with_retry(coro_factory, *, label: str, attempts: int = 3):
    last_exc = None
    for attempt in range(attempts):
        try:
            return await coro_factory()
        except discord.HTTPException as exc:
            last_exc = exc
            # Global block: waiting and retrying would only extend it — give up now.
            if isinstance(exc, DiscordBlockedLocally) or _is_global_block(exc):
                raise
            if exc.status == 429 and attempt < attempts - 1:
                await _await_rate_limit(exc, label=label)
                continue
            raise
    if last_exc:
        raise last_exc

owners = {}
room_kinds = {}
room_nsfw_enabled: dict[int, bool] = {}
owner_transfer_tasks = {}
OWNER_ABSENCE_SECONDS = 60
locked_rooms = set()
# channel_id -> member ids the owner trusted: they can join the room even when it is locked.
room_trusted: dict[int, set[int]] = {}
_join_create_in_progress: set[int] = set()

DATA_DIR = Path("data")
LEVELS_DB_FILE = DATA_DIR / "levels_database.json"
LEGACY_LEVELS_DB_FILE = Path("levels_database.json")
bot_chat_messages = {}
ticket_counters: dict[int, int] = {}
open_tickets_by_user: dict[int, int] = {}
ticket_channels: dict[int, dict] = {}
WARNINGS_FILE = str(DATA_DIR / "warnings_database.json")
user_warnings: dict[int, int] = {}
user_levels: dict[int, dict] = {}
MAX_WARNS_BEFORE_MUTE = 3

WARN_1_ROLE_ID = 1523000242491097208
WARN_2_ROLE_ID = 1523000417758347274
CHAT_MUTE_ROLE_ID = 1523473905237495839
VOICE_MUTE_ROLE_ID = 1523000899692138668
WARN_3_ROLE_IDS = (CHAT_MUTE_ROLE_ID, VOICE_MUTE_ROLE_ID)
WARN_EARLY_ROLE_IDS = (WARN_1_ROLE_ID, WARN_2_ROLE_ID)
WARN_3_MUTE_DURATION = timedelta(days=1)

active_giveaways: dict[int, asyncio.Event] = {}
chat_mute_expiry_tasks: dict[int, asyncio.Task] = {}
current_giveaway_view = None

# Old lounge room emojis — still recognised in existing room names (new rooms use ROOM_EMOJIS).
LOUNGE_ROOM_EMOJIS = [
    "🎙️", "🍘", "🍡", "⚡", "🌪️", "🍁", "🎃", "🍩", "🍫", "🌹", "🍧", "🍜", "🍛", "🍝", "🗽",
]
LOUNGE_ROOM_NAME_PREFIX = "🎙️|"
# Rooms used to end with ✓ / ✘ in their name. The open/locked state now lives in the voice channel
# status (under the room name): it has no rename limit, so it changes the instant Lock/Unlock is
# pressed. New rooms have no suffix; old rooms that still have one are recognised and cleaned.
LOUNGE_ROOM_NAME_SUFFIX = " ✓"
LOUNGE_ROOM_LOCKED_SUFFIX = " ✘"
LOUNGE_ROOM_SUFFIXES = (LOUNGE_ROOM_NAME_SUFFIX, LOUNGE_ROOM_LOCKED_SUFFIX)
ROOM_STATUS_OPEN = "🔓 Open ✓"
ROOM_STATUS_LOCKED = "🔒 Locked ✘"
ROOM_STATUS_HINT = (
    " (I cannot show 🔒/🔓 under the room name — give me the **Set Voice Channel Status** permission.)"
)
NSFW_ROOM_NAME_PREFIX = "🔞"


def _strip_legacy_room_mark(name: str) -> str:
    """Drop the old trailing ' ✓' / ' ✘' of rooms created before the status existed."""
    name = name.rstrip()
    for suffix in LOUNGE_ROOM_SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)].rstrip()
    return name


def format_lounge_room_name(member_name: str, emoji: str | None = None) -> str:
    emoji = emoji or random.choice(ROOM_EMOJIS)
    return f"{emoji}|{member_name}"[:100]


JOIN_TO_CREATE_CHANNELS = {
    CREATE_CHANNEL_ID: {
        "name": "{member}",
        "title": "HUB CENTRAL INTERFACE",
        "kind": "lounge",
    },
    SUPPORT_CHANNEL_ID: {
        "name": "Support | {member}",
        "title": "SUPPORT ROOM",
        "kind": "support",
    },
}


def _list_guild_category_ids(guild: discord.Guild) -> str:
    if not guild.categories:
        return "(no categories visible to bot)"
    return ", ".join(f"{cat.name}={cat.id}" for cat in guild.categories)


def _log_join_to_create_startup(guild: discord.Guild) -> None:
    labels = {
        CREATE_CHANNEL_ID: "Create Lounge",
        SUPPORT_CHANNEL_ID: "Support",
    }
    for hub_id, label in labels.items():
        channel = guild.get_channel(hub_id)
        if isinstance(channel, discord.VoiceChannel):
            cat = channel.category.name if channel.category else "NO CATEGORY"
            print(f"Join-to-create hub OK: {label} → {channel.name} ({hub_id}) category={cat}")
        elif channel is None:
            print(
                f"WARNING: Join-to-create hub MISSING: {label} channel id {hub_id} "
                f"not found in {guild.name}. Set CREATE_CHANNEL_ID (etc.) in env if the channel was recreated."
            )
        else:
            print(f"WARNING: Join-to-create hub {label} ({hub_id}) is not a voice channel.")


async def _notify_join_create_failure(member: discord.Member, message: str) -> None:
    if discord_api_blocked():
        return  # the DM could not be sent anyway, and trying extends the block
    try:
        await _api_call_with_retry(
            lambda: member.send(
                embed=discord.Embed(
                    title="Could not create your voice room",
                    description=message,
                    color=discord.Color.red(),
                )
            ),
            label=f"Join-to-create failure DM to {member.id}",
        )
    except discord.Forbidden:
        pass
    except discord.HTTPException as exc:
        print(f"Join-to-create failure DM to {member.id} failed: {exc}")


# One random emoji per join-to-create room (picked from this list when the room is
# created). Everyone inside the room wears it on both sides of their nickname
# ("🔥 Name 🔥") and it is also used in the lounge room name. When a member leaves
# the room, their nickname goes back to normal.
ROOM_EMOJIS = [
    "🔥", "⚡", "💥", "☄️", "🌋", "✨", "💫", "🌟",
    "🌙", "🌑", "🌕", "🪐", "🚀", "👽", "🛸", "⭐",
    "👑", "💎", "💍", "🏆", "🥇", "💰", "🤑", "🪙",
    "🌸", "🌺", "🌻", "🌹", "🌷", "🍀", "🌴", "🍁",
    "🍄", "🌿", "🌵", "🌼", "🪷", "🌳", "🐉", "🐲",
    "🦋", "🦇", "🐺", "🦊", "🐼", "🐸", "🐍", "🦈",
    "🐬", "🦁", "🐯", "🐻", "🦄", "🐧", "🎮", "🕹️",
    "👾", "🎯", "🏹", "⚔️", "🛡️", "🎲", "❤️", "🧡",
    "💛", "💚", "💙", "💜", "🖤", "🤍", "🤎", "🩷",
    "🩵", "💖", "💗", "💓", "💝", "🎧", "🎵", "🎶",
    "🎼", "🎤", "🎹", "🎸", "🥁", "🌈", "🌪️", "❄️",
    "☀️", "🌧️", "⛈️", "🌊", "🌬️", "🍓", "🍒", "🍉",
    "🍇", "🍍", "🥑", "🍕", "🍭", "♠️", "♥️", "♦️",
    "♣️", "🔮", "🧿", "☯️", "♾️", "🎭", "🎪", "🎡",
    "🎆", "🎇", "🪄", "🧸", "🎀", "🪽", "🪼", "🦚",
    "🪸", "🧩", "🔱", "💠", "🔔",
]
VOICE_NICK_MAX_LEN = 32  # Discord nickname limit (UTF-16 units)
VOICE_NICK_FILE = DATA_DIR / "voice_nick_emojis.json"
# member_id -> {"guild_id": int, "emoji": str, "nick": str, "original": str | None}
# "original" is the server nickname before the emoji (None = had no nickname),
# "nick" is the exact nickname the bot set.
voice_nick_state: dict[int, dict] = {}
# temp room channel_id -> the emoji of that room
room_emojis: dict[int, str] = {}
_voice_nick_locks: dict[int, asyncio.Lock] = {}
_voice_nick_skip_logged: set[int] = set()
# member_id -> {"nicks": [nicknames the bot set recently], "original": original nickname}.
# Kept after the restore (memory only): Discord's cached nickname can lag behind and still show an
# older wrapped one, which must be recognised as ours (never wrapped again, never left behind).
_voice_nick_last: dict[int, dict] = {}


def _truncate_utf16(text: str, limit: int) -> str:
    out = []
    used = 0
    for ch in text:
        size = 2 if ord(ch) > 0xFFFF else 1
        if used + size > limit:
            break
        out.append(ch)
        used += size
    return "".join(out)


def _voice_nick_text(emoji: str, base: str) -> str:
    """'🔥 Name 🔥' — the name is cut so the whole nickname fits Discord's limit."""
    emoji_len = len(emoji.encode("utf-16-le")) // 2
    available = max(1, VOICE_NICK_MAX_LEN - emoji_len * 2 - 2)
    name = _truncate_utf16(base, available).rstrip() or "?"
    return f"{emoji} {name} {emoji}"


def _load_voice_emoji_state() -> None:
    voice_nick_state.clear()
    room_emojis.clear()
    if not VOICE_NICK_FILE.is_file():
        return
    try:
        with open(VOICE_NICK_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if "members" in raw or "rooms" in raw:
            members, rooms = raw.get("members", {}), raw.get("rooms", {})
        else:  # first version of the file: only members, no rooms
            members, rooms = raw, {}
        for key, value in members.items():
            voice_nick_state[int(key)] = {
                "guild_id": int(value["guild_id"]),
                "emoji": str(value["emoji"]),
                "nick": value.get("nick"),
                "original": value.get("original"),
            }
        for key, value in rooms.items():
            room_emojis[int(key)] = str(value)
        print(f"Loaded {len(voice_nick_state)} voice-emoji nickname record(s), {len(room_emojis)} room emoji(s).")
    except Exception as exc:
        print(f"Could not load voice-emoji state: {exc}")
        voice_nick_state.clear()
        room_emojis.clear()


def _save_voice_emoji_state() -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "members": {str(k): v for k, v in voice_nick_state.items()},
            "rooms": {str(k): v for k, v in room_emojis.items()},
        }
        with open(VOICE_NICK_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except Exception as exc:
        print(f"Voice-emoji state save failed: {exc}")


def _can_edit_member_nick(member: discord.Member) -> bool:
    guild = member.guild
    me = guild.me
    if me is None or not me.guild_permissions.manage_nicknames:
        return False
    if member.id == guild.owner_id:
        return False
    return member.top_role < me.top_role


def _member_room_emoji(guild: discord.Guild, member_id: int) -> str | None:
    """Emoji of the temp room the member is in right now (None if not in one)."""
    member = guild.get_member(member_id)
    if member is None or member.voice is None or member.voice.channel is None:
        return None
    return room_emojis.get(member.voice.channel.id)


def _nick_is_ours(state: dict, current: str | None, member_id: int) -> bool:
    """True if the member's nickname is one the bot set (the cached nickname can lag behind)."""
    nick_set = state.get("nick")
    if current == nick_set or current == state.get("original"):
        return True
    if current in _voice_nick_last.get(member_id, {}).get("nicks", ()):
        return True  # stale cache still showing an earlier nickname of ours
    if _unwrap_with_emoji(current, state["emoji"]) is not None:
        return True  # wrapped with the emoji we put on (Discord may normalise the exact text)
    return nick_set is None and bool(current) and current.startswith(f"{state['emoji']} ")


def _unwrap_with_emoji(nick: str | None, emoji: str) -> str | None:
    """'🔥 Name 🔥' -> 'Name' when it is wrapped with exactly this emoji; else None."""
    if not nick:
        return None
    prefix, suffix = f"{emoji} ", f" {emoji}"
    if len(nick) > len(prefix) + len(suffix) and nick.startswith(prefix) and nick.endswith(suffix):
        return nick[len(prefix):-len(suffix)].strip() or None
    return None


def _unwrap_room_nick(nick: str | None) -> str | None:
    """'🔥 Name 🔥' -> 'Name' (same room emoji on both sides); None if the nickname is not wrapped."""
    for emoji in ROOM_EMOJIS:
        inner = _unwrap_with_emoji(nick, emoji)
        if inner is not None:
            return inner
    return None


def _room_emoji_from_name(channel_name: str) -> str | None:
    """Lounge rooms are named '<emoji>|Name ✓' — read the room emoji back after a restart."""
    name = _strip_nsfw_room_prefix(channel_name)
    for emoji in ROOM_EMOJIS:
        if name.startswith(f"{emoji}|"):
            return emoji
    return None


def _adopt_wrapped_nicks(channel, emoji: str) -> int:
    """After a restart the saved state is gone (no persistent disk): re-learn who wears this room's emoji."""
    adopted = 0
    for member in channel.members:
        if member.bot or member.id in voice_nick_state:
            continue
        inner = _unwrap_with_emoji(member.nick, emoji)
        if inner is None:
            continue
        original = None if inner in (member.global_name, member.name) else inner
        voice_nick_state[member.id] = {
            "guild_id": channel.guild.id,
            "emoji": emoji,
            "nick": member.nick,
            "original": original,
        }
        adopted += 1
    if adopted:
        _save_voice_emoji_state()
    return adopted


def _fully_unwrap_nick(nick: str | None) -> str | None:
    """Strip every emoji wrap, so a nickname that got wrapped twice is healed too."""
    while True:
        inner = _unwrap_room_nick(nick)
        if inner is None:
            return nick
        nick = inner


def _member_base_name(member: discord.Member) -> str:
    """The member's real name for room names and nicknames — never the emoji-wrapped one."""
    state = voice_nick_state.get(member.id)
    if state is not None and _nick_is_ours(state, member.nick, member.id):
        name = state.get("original") or member.global_name or member.name
    else:
        name = member.nick or member.global_name or member.name
    return _fully_unwrap_nick(name) or member.name


async def _restore_voice_nick(guild: discord.Guild, member_id: int) -> None:
    """Put the member's normal nickname back (caller holds the member lock)."""
    state = voice_nick_state.get(member_id)
    if state is None:
        return
    member = guild.get_member(member_id)
    # Only touch the nickname if it is still ours (do not undo a manual rename).
    if member is not None and _nick_is_ours(state, member.nick, member_id) and _can_edit_member_nick(member):
        original = state.get("original")
        try:
            await _api_call_with_retry(
                lambda: member.edit(nick=original, reason="Left the join-to-create room"),
                label=f"Voice emoji nickname restore for {member_id}",
            )
        except discord.Forbidden:
            print(f"Voice emoji restore forbidden for {member} (Manage Nicknames / role hierarchy).")
        except discord.HTTPException as exc:
            print(f"Voice emoji restore failed for {member}: {exc}")
    voice_nick_state.pop(member_id, None)
    _save_voice_emoji_state()


async def _apply_voice_nick_emoji(member: discord.Member, emoji: str) -> None:
    """Show the room emoji on both sides of the member's nickname. Never raises."""
    if member.bot:
        return
    lock = _voice_nick_locks.setdefault(member.id, asyncio.Lock())
    try:
        async with lock:
            state = voice_nick_state.get(member.id)
            current = member.nick
            last = _voice_nick_last.get(member.id)
            if state is not None and _nick_is_ours(state, current, member.id):
                if state["emoji"] == emoji and current == state.get("nick"):
                    return  # already wearing this room's emoji
                original = state.get("original")  # moved to another room: keep the real original
            elif last is not None and current in last["nicks"]:
                # The cache still shows a wrapped nickname we removed a moment ago
                # (gateway update not here yet) — never wrap it a second time.
                original = last["original"]
            else:
                original = current  # first time, or they renamed themselves meanwhile
                inner = _unwrap_room_nick(current)
                if inner is not None and _unwrap_room_nick(inner) is not None:
                    original = _fully_unwrap_nick(current)  # wrapped twice by an old bug — heal it
            if not _can_edit_member_nick(member):
                if member.id not in _voice_nick_skip_logged:
                    _voice_nick_skip_logged.add(member.id)
                    print(
                        f"Voice emoji skipped for {member}: bot cannot edit this nickname "
                        "(needs Manage Nicknames, role above the member, member is not the owner)."
                    )
                return
            # Build from the real name, so emojis never stack (🌙 🔥 Name 🔥 🌙).
            base = _fully_unwrap_nick(original) or member.global_name or member.name
            new_nick = _voice_nick_text(emoji, base)
            try:
                await _api_call_with_retry(
                    lambda: member.edit(nick=new_nick, reason="Joined a join-to-create room"),
                    label=f"Voice emoji nickname for {member.id}",
                )
            except discord.Forbidden:
                print(f"Voice emoji forbidden for {member} (Manage Nicknames / role hierarchy).")
                return
            except discord.HTTPException as exc:
                print(f"Voice emoji nickname failed for {member}: {exc}")
                return
            voice_nick_state[member.id] = {
                "guild_id": member.guild.id,
                "emoji": emoji,
                "nick": new_nick,
                "original": original,
            }
            record = _voice_nick_last.setdefault(member.id, {"nicks": [], "original": original})
            record["original"] = original
            record["nicks"] = (record["nicks"] + [new_nick])[-8:]
            _save_voice_emoji_state()
            # They may have left the room while the edit was in flight — undo right away.
            if _member_room_emoji(member.guild, member.id) is None:
                await _restore_voice_nick(member.guild, member.id)
    except Exception as exc:
        print(f"Voice emoji apply unexpected error for {member}: {exc}")


async def _remove_voice_nick_emoji(guild: discord.Guild, member_id: int) -> None:
    """Restore the member's normal nickname. Never raises."""
    if member_id not in voice_nick_state:
        return
    lock = _voice_nick_locks.setdefault(member_id, asyncio.Lock())
    try:
        async with lock:
            await _restore_voice_nick(guild, member_id)
    except Exception as exc:
        print(f"Voice emoji remove unexpected error for {member_id}: {exc}")


async def _update_voice_nick_for_state_change(member: discord.Member, before, after) -> None:
    """Called on every voice state change: wear the room emoji inside a room, drop it outside."""
    if member.bot or before.channel == after.channel:
        return
    if discord_api_blocked():
        return  # fixed by _resync_voice_nick_emojis_after_block once Discord answers again
    # Look at where the member is RIGHT NOW, not at what this event says: events are handled
    # concurrently, and a newer one may already have moved them into a freshly created room
    # (otherwise the hub event could strip the emoji the new room just gave them).
    emoji = _member_room_emoji(member.guild, member.id)
    if emoji:
        await _apply_voice_nick_emoji(member, emoji)
        return
    # Anywhere that is not a room (including the join-to-create hub): the emoji comes off.
    # A new room puts a fresh one on once the member lands in it.
    await _remove_voice_nick_emoji(member.guild, member.id)


async def _sync_voice_nick_emojis(guild: discord.Guild) -> None:
    """On startup: forget rooms that no longer exist and clean emojis left behind."""
    stale_rooms = [room_id for room_id in room_emojis if bot.get_channel(room_id) is None]
    for room_id in stale_rooms:
        room_emojis.pop(room_id, None)
    if stale_rooms:
        _save_voice_emoji_state()
    for member_id, state in list(voice_nick_state.items()):
        if state["guild_id"] != guild.id:
            continue
        if _member_room_emoji(guild, member_id) is None:
            await _remove_voice_nick_emoji(guild, member_id)


JOIN_CREATE_RETRY_WINDOW_SECONDS = 1800  # keep trying for a member waiting in a hub this long
_join_create_retry_tasks: dict[int, asyncio.Task] = {}


def _queue_join_to_create_retry(member, trigger_channel, *, started: float | None = None) -> None:
    existing = _join_create_retry_tasks.get(member.id)
    if existing is not None and not existing.done():
        return
    started = started if started is not None else time.monotonic()
    print(
        f"Join-to-create queued for {member} in {trigger_channel.name}: Discord is rate limiting, "
        f"room will be created as soon as it lifts (~{_discord_block_remaining():.0f}s)."
    )
    _join_create_retry_tasks[member.id] = asyncio.create_task(
        _retry_join_to_create_when_unblocked(member.guild.id, member.id, trigger_channel.id, started)
    )


async def _retry_join_to_create_when_unblocked(
    guild_id: int, member_id: int, trigger_channel_id: int, started: float
) -> None:
    """Create the room once Discord accepts requests again, if the member is still waiting."""
    try:
        while time.monotonic() - started < JOIN_CREATE_RETRY_WINDOW_SECONDS:
            # Grows slowly with time waited, so a stubborn 429 is never hammered.
            backoff = min(60.0, 3.0 + (time.monotonic() - started) / 10)
            await asyncio.sleep(max(backoff, _discord_block_remaining() + 0.5))
            if _discord_probe_in_flight:
                continue
            guild = bot.get_guild(guild_id)
            member = guild.get_member(member_id) if guild else None
            if member is None or member.voice is None or member.voice.channel is None:
                return  # left voice: nothing to create
            if member.voice.channel.id != trigger_channel_id:
                return  # moved somewhere else (or already in a room)
            if _discord_block_remaining() > 0:
                continue
            _join_create_retry_tasks.pop(member_id, None)
            await _create_join_to_create_room(
                member, member.voice.channel, _queued_since=started
            )
            return
        print(f"Join-to-create retry for {member_id} gave up after {JOIN_CREATE_RETRY_WINDOW_SECONDS}s.")
    except Exception as exc:
        print(f"Join-to-create retry error for {member_id}: {exc}")
    finally:
        if _join_create_retry_tasks.get(member_id) is asyncio.current_task():
            _join_create_retry_tasks.pop(member_id, None)


async def _resync_voice_nick_emojis_after_block() -> None:
    """After a global block: put room emojis on / take them off for changes missed meanwhile."""
    try:
        await asyncio.sleep(10)  # queued join-to-create rooms go first
        for guild in bot.guilds:
            await _sync_voice_nick_emojis(guild)  # emojis of people who left their room
            for room_id, emoji in list(room_emojis.items()):
                channel = guild.get_channel(room_id)
                if not isinstance(channel, discord.VoiceChannel):
                    continue
                for member in list(channel.members):
                    if discord_api_blocked():
                        return  # blocked again: the next unblock runs this again
                    if member.bot:
                        continue
                    await _apply_voice_nick_emoji(member, emoji)  # no-op when already right
                    await asyncio.sleep(1.0)
    except Exception as exc:
        print(f"Voice emoji resync after block failed: {exc}")


async def _create_join_to_create_room(member, trigger_channel, *, _queued_since: float | None = None):
    """Create a private sub-room when a member joins a join-to-create voice channel."""
    if member.bot or member.id in _join_create_in_progress:
        return
    if discord_api_blocked():
        # Discord has the bot blocked right now: queue it instead of failing.
        _queue_join_to_create_retry(member, trigger_channel, started=_queued_since)
        return

    config = JOIN_TO_CREATE_CHANNELS.get(trigger_channel.id)
    if not config:
        return

    guild = member.guild
    me = guild.me
    if me is None:
        print(f"Join-to-create skipped for {member}: bot member not cached in guild.")
        return

    missing_perms = [
        name
        for name, allowed in (
            ("Manage Channels", me.guild_permissions.manage_channels),
            ("Move Members", me.guild_permissions.move_members),
            ("Connect", me.guild_permissions.connect),
        )
        if not allowed
    ]
    if missing_perms:
        msg = (
            f"I need **{'**, **'.join(missing_perms)}** on this server to create your room.\n"
            "Ask staff to fix the bot role permissions and try again."
        )
        print(f"Join-to-create blocked for {member} in {trigger_channel.name}: missing {missing_perms}")
        await _notify_join_create_failure(member, msg)
        return

    _join_create_in_progress.add(member.id)
    new_channel = None
    try:
        # Take the real name FIRST (never the emoji-wrapped nickname), then wait until the old
        # room emoji is off their nickname before building the new room — so emojis can never
        # stack (🌙 🔥 Name 🔥 🌙). The new emoji goes on once they land in the new room.
        clean_name = _member_base_name(member)
        await _remove_voice_nick_emoji(guild, member.id)

        category = trigger_channel.category
        everyone_role = guild.default_role
        staff_roles = _get_staff_roles(guild)
        boy_role = guild.get_role(BOY_ROLE_ID)
        girl_role = guild.get_role(GIRL_ROLE_ID)

        overwrites = {
            everyone_role: discord.PermissionOverwrite(view_channel=False, connect=False, send_messages=False),
        }

        if config["kind"] == "lounge":
            if boy_role:
                overwrites[boy_role] = discord.PermissionOverwrite(
                    view_channel=True, connect=True, speak=True, send_messages=True
                )
            if girl_role:
                overwrites[girl_role] = discord.PermissionOverwrite(
                    view_channel=True, connect=True, speak=True, send_messages=True
                )
        elif config["kind"] in ("support", "verification"):
            for staff_role in staff_roles:
                overwrites[staff_role] = discord.PermissionOverwrite(
                    view_channel=True,
                    connect=True,
                    speak=True,
                    send_messages=True,
                    move_members=True,
                )

        overwrites[member] = discord.PermissionOverwrite(
            view_channel=True,
            connect=True,
            speak=True,
            send_messages=True,
            manage_channels=True,
        )

        overwrites[me] = discord.PermissionOverwrite(
            view_channel=True,
            connect=True,
            send_messages=True,
            manage_channels=True,
            manage_messages=True,
            read_message_history=True,
        )

        room_emoji = random.choice(ROOM_EMOJIS)
        if config["kind"] == "lounge":
            channel_name = format_lounge_room_name(clean_name, room_emoji)
        else:
            channel_name = config["name"].format(member=clean_name)

        new_channel = await guild.create_voice_channel(
            name=channel_name[:100],
            category=category,
            overwrites=overwrites,
            reason=f"Temp {config['kind']} room for {member}",
        )
        cat_name = getattr(category, "name", "none") if category else "none"
        print(
            f"Temp room created: {new_channel.name} ({new_channel.id}) "
            f"for {member} via hub {trigger_channel.name} ({trigger_channel.id}) → category {cat_name}"
        )
        owners[new_channel.id] = member.id
        room_kinds[new_channel.id] = config["kind"]
        room_nsfw_enabled[new_channel.id] = False
        room_emojis[new_channel.id] = room_emoji
        _save_voice_emoji_state()

        try:
            await member.move_to(new_channel)
        except (discord.Forbidden, discord.HTTPException) as exc:
            print(f"Join-to-create move failed for {member} → {new_channel.name}: {exc}")
            await _notify_join_create_failure(
                member,
                (
                    f"Your room **{new_channel.name}** was created, but I could not move you into it.\n"
                    "Please join it manually from the voice channel list."
                ),
            )

        if config["kind"] == "lounge":
            asyncio.create_task(_set_room_status(new_channel, locked=False))

        # The nickname emoji is applied by on_voice_state_update once the member
        # lands in the new room (see _update_voice_nick_for_state_change).
        await _send_room_control_panel(new_channel, member, kind=config["kind"])
    except discord.Forbidden as exc:
        print(f"Join-to-create forbidden for {member} in {trigger_channel.name}: {exc}")
        await _notify_join_create_failure(
            member,
            (
                "I do not have permission to create your room in this category.\n"
                "Move the **bot role above** member roles and grant **Manage Channels** + **Move Members**."
            ),
        )
    except discord.HTTPException as exc:
        print(f"Join-to-create HTTP error for {member} in {trigger_channel.name}: {exc.status} {exc.text}")
        if exc.status == 429 and new_channel is None:
            # Rate limited before the room existed: retry automatically, no failure DM.
            _queue_join_to_create_retry(member, trigger_channel, started=_queued_since)
            return
        await _notify_join_create_failure(
            member,
            f"Discord rejected the room creation (`HTTP {exc.status}`). Try again in a moment.",
        )
    except Exception as exc:
        print(f"Join-to-create unexpected error for {member} in {trigger_channel.name}: {exc}")
        await _notify_join_create_failure(
            member,
            "Something went wrong while creating your room. Staff have been notified in the bot logs.",
        )
    finally:
        _join_create_in_progress.discard(member.id)


ROOM_RENAME_LIMIT = 2  # Discord allows 2 channel name changes ...
ROOM_RENAME_WINDOW = 600.0  # ... per 10 minutes, per channel
_room_name_sync_tasks: dict[int, asyncio.Task] = {}
_room_name_pending: dict[int, str] = {}  # name the owner asked for, applied as soon as Discord allows
_room_name_edit_times: dict[int, list[float]] = {}
_room_name_blocked_until: dict[int, float] = {}
_room_name_own_edits: dict[int, str] = {}


def _note_room_name_change(channel_id: int) -> None:
    now = time.monotonic()
    times = [t for t in _room_name_edit_times.get(channel_id, []) if now - t < ROOM_RENAME_WINDOW]
    times.append(now)
    _room_name_edit_times[channel_id] = times


def _room_name_wait_seconds(channel_id: int) -> float:
    """How long until Discord lets this room be renamed again (0 = now)."""
    now = time.monotonic()
    times = [t for t in _room_name_edit_times.get(channel_id, []) if now - t < ROOM_RENAME_WINDOW]
    _room_name_edit_times[channel_id] = times
    wait = 0.0
    if len(times) >= ROOM_RENAME_LIMIT:
        wait = times[-ROOM_RENAME_LIMIT] + ROOM_RENAME_WINDOW - now + 2.0
    wait = max(wait, _room_name_blocked_until.get(channel_id, 0.0) - now)
    return max(0.0, wait)


async def _set_room_name(channel, name: str, *, reason: str) -> None:
    """Every room rename goes through here, so it is counted against Discord's rename limit."""
    _room_name_own_edits[channel.id] = name
    try:
        await channel.edit(name=name, reason=reason)
    except BaseException:
        if _room_name_own_edits.get(channel.id) == name:
            _room_name_own_edits.pop(channel.id, None)
        raise
    _note_room_name_change(channel.id)


def _desired_room_name(channel) -> str | None:
    """Name the owner asked for (Rename / 18+), or None when nothing is waiting to be applied."""
    pending = _room_name_pending.get(channel.id)
    return pending[:100] if pending is not None else None


async def _room_name_sync_loop(channel_id: int) -> None:
    try:
        # Waiting for Discord to allow a rename never counts as an attempt: after a restart the bot
        # does not know how many renames were just used, and Discord can block for up to 10 minutes.
        deadline = time.monotonic() + 1800
        renames_done = 0
        while renames_done < 8 and time.monotonic() < deadline:
            channel = bot.get_channel(channel_id)
            if not isinstance(channel, discord.VoiceChannel):
                return
            desired = _desired_room_name(channel)
            if desired is None:
                return
            if channel.name == desired:
                _room_name_pending.pop(channel_id, None)
                return
            wait = _room_name_wait_seconds(channel_id)
            if wait > 0:
                # Wait here, NOT inside discord.py's rate-limit handling (that would block every
                # other edit of this channel), then re-read the wanted name.
                await asyncio.sleep(wait)
                continue
            try:
                await asyncio.wait_for(
                    _set_room_name(channel, desired, reason="Room renamed by its owner"),
                    timeout=30,
                )
            except discord.NotFound:
                return
            except asyncio.TimeoutError:
                # Discord's limit is stricter than ours (e.g. renames made in the Discord app).
                _room_name_blocked_until[channel_id] = time.monotonic() + 60
                continue
            except discord.HTTPException as exc:
                print(f"Room name update failed for {channel.name}: {exc.status} {exc.text}")
                if exc.status != 429:
                    _room_name_pending.pop(channel_id, None)
                    return
                _room_name_blocked_until[channel_id] = time.monotonic() + float(
                    getattr(exc, "retry_after", 0) or 60
                )
                continue
            renames_done += 1
            await asyncio.sleep(2)  # let the gateway update the cached name, then re-check
    except Exception as exc:
        print(f"Room name sync error for {channel_id}: {exc}")
    finally:
        if _room_name_sync_tasks.get(channel_id) is asyncio.current_task():
            _room_name_sync_tasks.pop(channel_id, None)


def _schedule_room_name_sync(channel_id: int) -> asyncio.Task:
    """Make the room name show its real state / wanted name in the background."""
    task = _room_name_sync_tasks.get(channel_id)
    if task is not None and not task.done():
        return task  # the running task re-checks the latest state itself
    task = asyncio.create_task(_room_name_sync_loop(channel_id))
    _room_name_sync_tasks[channel_id] = task
    return task


async def _queue_room_rename(channel, typed_name: str) -> tuple[str, bool]:
    """Rename a room the way the owner typed it. Returns (final name, applied right now?)."""
    base = typed_name.strip()
    room_emoji = room_emojis.get(channel.id)
    if room_emoji and room_kinds.get(channel.id) == "lounge":
        base = f"{room_emoji}|{base}"  # keep the room emoji, like on creation (also lets a restart recognise the room)
    if _channel_has_nsfw_label(_room_name_pending.get(channel.id, channel.name)):
        base = f"{NSFW_ROOM_NAME_PREFIX}{base}"
    _room_name_pending[channel.id] = base
    final = _desired_room_name(channel) or base[:100]
    task = _schedule_room_name_sync(channel.id)
    if _room_name_wait_seconds(channel.id) > 0:
        return final, False
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=20)
    except asyncio.TimeoutError:
        return final, False
    current = bot.get_channel(channel.id)
    return final, current is not None and current.name == final


_room_status_warned = False


async def _set_room_status(channel, *, locked: bool) -> bool:
    """Show open/locked under the room name (the voice channel status).

    The status has no rename limit, so it changes the instant the owner presses Lock/Unlock.
    Only lounge rooms have one. Never raises; False = it could not be set."""
    global _room_status_warned
    if room_kinds.get(channel.id, "lounge") != "lounge":
        return True
    try:
        await channel.edit(
            status=ROOM_STATUS_LOCKED if locked else ROOM_STATUS_OPEN,
            reason="Room open/locked state",
        )
        return True
    except discord.Forbidden:
        if not _room_status_warned:
            _room_status_warned = True
            print("Cannot set the voice channel status: give the bot the 'Set Voice Channel Status' permission.")
    except (discord.HTTPException, TypeError) as exc:
        print(f"Room status update failed for {channel.id}: {exc}")
    return False


async def _set_room_locked(channel, *, locked: bool):
    """Lock = @everyone + Boy/Girl cannot connect; Staff + room owner can.

    Returns False when the open/locked status could not be shown (missing permission)."""
    guild = channel.guild

    if locked:
        everyone = guild.default_role
        everyone_ow = channel.overwrites_for(everyone)
        everyone_ow.connect = False
        await channel.set_permissions(everyone, overwrite=everyone_ow)

        for role in _lounge_access_roles(guild):
            role_ow = channel.overwrites_for(role)
            role_ow.connect = False
            await channel.set_permissions(role, overwrite=role_ow)

        for staff_role in _get_staff_roles(guild):
            await channel.set_permissions(
                staff_role,
                view_channel=True,
                connect=True,
                speak=True,
            )

        owner_id = owners.get(channel.id)
        if owner_id:
            owner = guild.get_member(owner_id)
            if owner:
                await channel.set_permissions(
                    owner,
                    view_channel=True,
                    connect=True,
                    speak=True,
                    send_messages=True,
                    manage_channels=True,
                )

        locked_rooms.add(channel.id)
    else:
        locked_rooms.discard(channel.id)
        await _restore_room_join_permissions(channel, guild)
    # Open/locked shows in the voice status — never in the name, so Lock/Unlock cost no rename.
    return await _set_room_status(channel, locked=locked)


def _lounge_access_roles(guild):
    return [r for rid in (BOY_ROLE_ID, GIRL_ROLE_ID) if (r := guild.get_role(rid))]


def _room_locked_now(channel, guild) -> bool:
    """Real lock state of a lounge room: the permissions are the truth (Boy/Girl cannot connect).

    Rooms from before the status existed may still carry ✘ in their name (used when there are no roles)."""
    roles = _lounge_access_roles(guild)
    if roles:
        return all(channel.overwrites_for(role).connect is False for role in roles)
    return channel.name.rstrip().endswith(LOUNGE_ROOM_LOCKED_SUFFIX)


async def _restore_room_join_permissions(channel, guild):
    """Restore default lounge join perms after unlock."""
    kind = room_kinds.get(channel.id, "lounge")
    if kind != "lounge":
        return

    everyone = guild.default_role
    muted = channel.id in room_muted
    await channel.set_permissions(
        everyone,
        view_channel=False,
        connect=False,
        send_messages=False,
        speak=False if muted else None,
    )
    for role in _lounge_access_roles(guild):
        await channel.set_permissions(
            role,
            view_channel=channel.id not in room_hidden,
            connect=True,
            speak=not muted,
            send_messages=True,
        )


def _strip_nsfw_room_prefix(channel_name: str) -> str:
    if channel_name.startswith(NSFW_ROOM_NAME_PREFIX):
        return channel_name[len(NSFW_ROOM_NAME_PREFIX) :]
    return channel_name


def _channel_has_nsfw_label(channel_name: str) -> bool:
    return channel_name.startswith(NSFW_ROOM_NAME_PREFIX)


def _bot_can_rename(channel) -> bool:
    me = channel.guild.me
    return me is not None and channel.permissions_for(me).manage_channels


def _toggle_room_nsfw_label(channel) -> tuple[bool, str]:
    """Toggle the 🔞 prefix on the room name; the room name queue puts it on the channel.

    Returns (label is now on, the name the room gets).
    """
    current = _room_name_pending.get(channel.id)
    if current is None:
        current = _strip_legacy_room_mark(channel.name) if room_kinds.get(channel.id) == "lounge" else channel.name
    enabled = not _channel_has_nsfw_label(current)
    plain = _strip_nsfw_room_prefix(current)
    base = f"{NSFW_ROOM_NAME_PREFIX}{plain}" if enabled else plain
    room_nsfw_enabled[channel.id] = enabled
    _room_name_pending[channel.id] = base
    _schedule_room_name_sync(channel.id)
    return enabled, _desired_room_name(channel) or base[:100]


PANEL_EMOJI_LOCK = discord.PartialEmoji(name="50376", id=1518983212066668675)
PANEL_EMOJI_UNLOCK = discord.PartialEmoji(name="50375", id=1518983208224559214)
PANEL_EMOJI_RENAME = discord.PartialEmoji(name="50377", id=1518983214511820850)
PANEL_EMOJI_KICK = discord.PartialEmoji(name="50378", id=1518983216575414292)
PANEL_EMOJI_LEVEL = discord.PartialEmoji(name="50379", id=1518983219372884038)
PANEL_EMOJI_CROWN = discord.PartialEmoji(name="50399", id=1519035786002038915)

PANEL_EMOJI_FALLBACKS = {
    "lock": "🔒",
    "unlock": "🔓",
    "rename": "📝",
    "kick": "👞",
    "level": "📊",
    "transfer": "👑",
}


PANEL_EMOJI_CUSTOM = {
    "lock": PANEL_EMOJI_LOCK,
    "unlock": PANEL_EMOJI_UNLOCK,
    "rename": PANEL_EMOJI_RENAME,
    "kick": PANEL_EMOJI_KICK,
    "level": PANEL_EMOJI_LEVEL,
    "transfer": PANEL_EMOJI_CROWN,
}


def _get_panel_emojis(_guild=None):
    """Always use server custom emoji IDs; fallback only if Discord rejects the send."""
    return dict(PANEL_EMOJI_CUSTOM)


def _build_room_panel_embed(member, channel, kind="lounge"):
    description = (
        f"👑 • **Owner:** {member.mention}\n"
        f"🔊 • **Channel:** {channel.mention}\n\n"
        f"📋 • **Status:** Fully functional. Use the buttons below to manage your channel."
    )
    if kind == "support":
        description += "\n\n🛡️ • **Staff:** Staff members can join this room to help you."
    elif kind == "verification":
        description += "\n\n🛡️ • **Staff:** Please wait — a staff member will join to verify you."

    embed = discord.Embed(
        title="➕ Temporary Voice Control Panel",
        description=description,
        color=discord.Color.red(),
    )
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.set_footer(text=f"ID: {member.id} • Temp Voice System")
    return embed


def _cancel_owner_transfer(channel_id: int):
    task = owner_transfer_tasks.pop(channel_id, None)
    if task and not task.done():
        task.cancel()


async def _apply_owner_permissions(
    channel,
    old_owner_id: int,
    new_owner: discord.Member,
    *,
    revoke_old_owner: bool = False,
):
    """Give the new owner owner rights.

    revoke_old_owner=True removes the old owner's personal overwrite entirely (used when
    they left and did not come back in time), so they only keep what their roles allow."""
    guild = channel.guild
    member_overwrite = discord.PermissionOverwrite(
        view_channel=True,
        connect=True,
        speak=True,
        send_messages=True,
    )
    owner_overwrite = discord.PermissionOverwrite(
        view_channel=True,
        connect=True,
        speak=True,
        send_messages=True,
        manage_channels=True,
    )
    old_member = guild.get_member(old_owner_id)
    if old_member:
        if revoke_old_owner:
            await channel.set_permissions(
                old_member, overwrite=None, reason="Room owner left for too long — access removed"
            )
        else:
            await channel.set_permissions(old_member, overwrite=member_overwrite)
    await channel.set_permissions(new_owner, overwrite=owner_overwrite)


async def _transfer_room_ownership(
    channel: discord.VoiceChannel,
    new_owner: discord.Member,
    *,
    former_owner_id: int | None = None,
    transfer_reason: str = "auto",
):
    former_owner_id = former_owner_id or owners.get(channel.id)
    _cancel_owner_transfer(channel.id)
    owners[channel.id] = new_owner.id
    room_trusted.get(channel.id, set()).discard(new_owner.id)
    if former_owner_id:
        await _apply_owner_permissions(
            channel,
            former_owner_id,
            new_owner,
            revoke_old_owner=(transfer_reason != "manual"),
        )
    else:
        await channel.set_permissions(
            new_owner, view_channel=True, connect=True, speak=True, send_messages=True, manage_channels=True
        )
    room_auto_locked.discard(channel.id)
    if channel.id in room_muted:
        await _set_room_muted(channel, True)  # the new owner is the one who can speak
    if transfer_reason == "manual":
        _room_event(channel.id, "🔁", f"{new_owner.mention} got the room from <@{former_owner_id}>", refresh=False)
    elif transfer_reason == "claim":
        _room_event(channel.id, "👑", f"{new_owner.mention} claimed the room", refresh=False)
    else:
        _room_event(channel.id, "👑", f"{new_owner.mention} became the owner (the owner left)", refresh=False)
    kind = room_kinds.get(channel.id, "lounge")
    await _send_room_control_panel(channel, new_owner, kind=kind)
    if transfer_reason == "manual":
        notice = f"👑 {new_owner.mention} is now the room owner (transferred by the previous owner)."
    elif transfer_reason == "claim":
        notice = f"👑 {new_owner.mention} claimed the room — the owner had left."
    else:
        notice = (
            f"👑 {new_owner.mention} is now the room owner "
            f"(previous owner did not return within {OWNER_ABSENCE_SECONDS}s "
            "and lost their access to this room)."
        )
    try:
        await channel.send(notice)
    except discord.HTTPException:
        pass


async def _owner_absence_countdown(guild_id: int, channel_id: int, former_owner_id: int):
    try:
        await asyncio.sleep(OWNER_ABSENCE_SECONDS)
    except asyncio.CancelledError:
        return

    owner_transfer_tasks.pop(channel_id, None)
    guild = bot.get_guild(guild_id)
    if not guild:
        return
    channel = guild.get_channel(channel_id)
    if not channel or channel_id not in owners:
        return
    if owners.get(channel_id) != former_owner_id:
        return

    former = guild.get_member(former_owner_id)
    if former and former.voice and former.voice.channel and former.voice.channel.id == channel_id:
        return

    candidates = [m for m in channel.members if not m.bot and m.id != former_owner_id]
    if not candidates:
        return

    new_owner = random.choice(candidates)
    await _transfer_room_ownership(channel, new_owner, former_owner_id=former_owner_id)


def _schedule_owner_transfer(channel: discord.VoiceChannel, former_owner_id: int):
    if room_kinds.get(channel.id) != "lounge":
        return
    _cancel_owner_transfer(channel.id)
    task = asyncio.create_task(
        _owner_absence_countdown(channel.guild.id, channel.id, former_owner_id)
    )
    owner_transfer_tasks[channel.id] = task


async def _send_legacy_room_panel(channel, owner, embed=None, *, kind="lounge"):
    """The classic embed + buttons panel (used only if the new panel cannot be sent)."""
    if embed is None:
        embed = _build_room_panel_embed(owner, channel, kind)

    guild = channel.guild
    view = ControlPanelView(channel.id, emojis=_get_panel_emojis(guild))
    bot.add_view(view)

    try:
        await channel.send(
            content=f"{owner.mention} — open **chat** here to use the panel below.",
            embed=embed,
            view=view,
        )
    except discord.Forbidden:
        print(f"Cannot send control panel in {channel.name}: missing Send Messages permission")
        try:
            await owner.send(
                embed=discord.Embed(
                    title="Room created",
                    description=(
                        f"Your room **{channel.name}** is ready, but I could not post the control panel.\n"
                        "Move my bot role **above** other roles and give **Send Messages** in voice channels.\n"
                        f"Then use `{COMMAND_PREFIX}panel` inside the room chat to repost it."
                    ),
                    color=discord.Color.orange(),
                )
            )
        except discord.Forbidden:
            pass
    except discord.HTTPException as exc:
        print(f"Control panel send failed in {channel.name}: {exc.text}")
        fallback_view = ControlPanelView(channel.id, emojis=PANEL_EMOJI_FALLBACKS)
        bot.add_view(fallback_view)
        try:
            await channel.send(
                content=f"{owner.mention} — open **chat** here to use the panel below.",
                embed=embed,
                view=fallback_view,
            )
        except discord.HTTPException as retry_exc:
            print(f"Control panel fallback send failed in {channel.name}: {retry_exc.text}")



# ==================================================
# Temp voice control panel — "Voice Command Center" (Components V2 + animated banner)
# ==================================================
# The panel is one message in the room's text chat: the animated Soul Society banner
# (voice_panel_gif.py), quick-action buttons, Auto-Lock / Anti-Raid toggles, the
# "More controls..." menu and the recent activity. It is edited in place whenever the
# room changes. Buttons/menu are DynamicItems (custom_id "tv:<action>:<channel id>" /
# "tvm:<channel id>"), so they keep working after a restart without re-registering.

TUNIS_TZ = timezone(timedelta(hours=1))  # Tunisia: UTC+1 all year
PANEL_ACCENT = 0xE0283C
PANEL_BANNER_NAME = "voice_panel.gif"
PANEL_REFRESH_DELAY = 1.5        # seconds: several changes in a row → one panel edit
ROOM_ACTIVITY_MAX = 60           # entries kept per room (the panel shows the last 5)
ANTI_RAID_DEFAULT_DAYS = 7
ANTI_RAID_MAX_DAYS = 365
ANTI_RAID_FLOOD_JOINS = 5        # this many joins ...
ANTI_RAID_FLOOD_WINDOW = 15.0    # ... within this many seconds locks the room

room_panel_messages: dict[int, int] = {}          # voice channel id -> panel message id
room_blocked: dict[int, set[int]] = {}            # never allowed in, even when unlocked
room_hidden: set[int] = set()
room_muted: set[int] = set()                      # only the owner can speak
room_auto_lock: set[int] = set()                  # Auto-Lock switched on
room_auto_locked: set[int] = set()                # locked by Auto-Lock (re-opened when the owner is back)
room_anti_raid: dict[int, int] = {}               # Anti-Raid on: minimum account age in days
room_activity: dict[int, list[tuple[float, str]]] = {}
room_time_spent: dict[int, dict[int, float]] = {}  # finished visits, seconds per member
room_join_started: dict[int, dict[int, float]] = {}  # members in the room now: join time
room_text_channels: dict[int, int] = {}           # voice channel id -> its private text channel id
_room_join_burst: dict[int, list[float]] = {}
_panel_refresh_tasks: dict[int, asyncio.Task] = {}
_panel_refresh_dirty: set[int] = set()
_panel_banner_keys: dict[int, tuple] = {}

REGION_LABELS = {
    None: "Auto",
    "rotterdam": "Rotterdam",
    "us-east": "US East",
    "us-central": "US Central",
    "us-south": "US South",
    "us-west": "US West",
    "brazil": "Brazil",
    "india": "India",
    "japan": "Japan",
    "hongkong": "Hong Kong",
    "singapore": "Singapore",
    "south-korea": "South Korea",
    "southafrica": "South Africa",
    "sydney": "Sydney",
}
BITRATE_CHOICES_KBPS = (8, 16, 32, 48, 64, 96, 128, 192, 256, 320, 384)

MENU_OPTIONS = [
    ("region", "Region", "Pick the voice server location", "🌍"),
    ("bitrate", "Bitrate", "Audio quality for this room", "🎚️"),
    ("activity", "Activity log", "Everything that happened in this room", "📜"),
    ("permissions", "Permissions", "Who is let in, kept out, and the room's access", "🔑"),
    ("usertime", "User activity", "Time each member spent here", "📊"),
    ("clone", "Clone room", "Same settings, new room, and moves you there", "📑"),
    ("reset", "Reset room", "Back to the server defaults", "🔄"),
    ("mute", "Mute room", "Only you can speak", "🔇"),
    ("invite", "Invite link", "A one-hour invite to this room", "🔗"),
    ("textcreate", "Create text channel", "A private text channel for this room", "💬"),
    ("textdelete", "Delete text channel", "Remove the linked text channel", "🗑️"),
    ("delete", "Delete room", "Close this room for everyone", "⛔"),
]


def _is_room_staff(member) -> bool:
    return isinstance(member, discord.Member) and (
        member.guild_permissions.manage_guild or _member_has_any_role(member, STAFF_ROLE_IDS)
    )


def _room_humans(channel) -> list:
    return [m for m in channel.members if not m.bot]


def _room_event(channel_id: int, emoji: str, text: str, *, refresh: bool = True) -> None:
    """Add a line to the room's activity log (and update the panel)."""
    log = room_activity.setdefault(channel_id, [])
    log.append((time.time(), f"{emoji} {text}"))
    del log[:-ROOM_ACTIVITY_MAX]
    if refresh:
        _schedule_panel_refresh(channel_id)


def _room_display_name(channel) -> str:
    """Room name without the 🔞 label and the '<emoji>|' of lounge rooms."""
    name = _desired_room_name(channel) or channel.name
    name = _strip_legacy_room_mark(_strip_nsfw_room_prefix(name))
    if room_kinds.get(channel.id) == "lounge" and "|" in name[:6]:
        name = name.split("|", 1)[1]
    return name.strip() or channel.name


def _format_seconds(seconds: float) -> str:
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def _panel_banner_info(channel, owner) -> dict:
    cid = channel.id
    limit = channel.user_limit or 0
    name = _room_display_name(channel)
    created = channel.created_at.astimezone(TUNIS_TZ).strftime("%I:%M %p").lstrip("0")
    region = channel.rtc_region
    region = getattr(region, "value", region)
    return {
        "owner": owner.display_name if owner else "Nobody",
        "channel": name,
        "channel_name": name,
        "privacy": "Locked" if cid in locked_rooms else "Public",
        "members": f"{len(_room_humans(channel))} / {limit if limit else '∞'}",
        "created": created,
        "limit": str(limit) if limit else "None",
        "region": REGION_LABELS.get(region, str(region).replace("-", " ").title()),
        "bitrate": f"{channel.bitrate // 1000} kbps",
        "visibility": "Hidden" if cid in room_hidden else "Visible",
        "nsfw": "On" if room_nsfw_enabled.get(cid) else "Off",
    }


def _banner_key(info: dict, owner) -> tuple:
    return tuple(sorted(info.items())) + ((str(owner.display_avatar.url) if owner else ""),)


async def _render_panel_banner(owner, info: dict):
    if owner is None:
        return None
    try:
        data = await build_voice_panel_gif(owner, info)
        return discord.File(data, filename=PANEL_BANNER_NAME)
    except Exception as exc:
        print(f"Voice panel banner failed: {exc}")
        return None


class TempVoiceButton(discord.ui.DynamicItem[discord.ui.Button], template=r"tv:(?P<action>[a-z_]+):(?P<cid>[0-9]+)"):
    def __init__(self, action: str, channel_id: int, *, label=None, emoji=None,
                 style: discord.ButtonStyle = discord.ButtonStyle.secondary):
        super().__init__(
            discord.ui.Button(label=label, emoji=emoji, style=style, custom_id=f"tv:{action}:{channel_id}")
        )
        self.action = action
        self.channel_id = channel_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["action"], int(match["cid"]))

    async def callback(self, interaction: discord.Interaction):
        await _tv_dispatch(interaction, self.action, self.channel_id)


class TempVoiceMenu(discord.ui.DynamicItem[discord.ui.Select], template=r"tvm:(?P<cid>[0-9]+)"):
    def __init__(self, channel_id: int, *, muted: bool = False):
        options = []
        for value, label, description, emoji in MENU_OPTIONS:
            if value == "mute" and muted:
                label, description, emoji = "Unmute room", "Everyone can speak again", "🔊"
            options.append(discord.SelectOption(label=label, value=value, description=description, emoji=emoji))
        super().__init__(
            discord.ui.Select(
                placeholder="More controls...",
                min_values=1,
                max_values=1,
                options=options,
                custom_id=f"tvm:{channel_id}",
            )
        )
        self.channel_id = channel_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["cid"]))

    async def callback(self, interaction: discord.Interaction):
        values = getattr(self.item, "values", None) or (interaction.data or {}).get("values") or []
        if not values:
            return await interaction.response.defer()
        await _tv_dispatch(interaction, f"menu_{values[0]}", self.channel_id)
        # Re-draw the panel so the menu shows "More controls..." again (picking the
        # same option twice in a row would otherwise do nothing).
        _schedule_panel_refresh(self.channel_id)


def _recent_activity_text(channel_id: int) -> str:
    entries = room_activity.get(channel_id, [])[-5:]
    lines = [f"<t:{int(ts)}:t> {text}" for ts, text in reversed(entries)]
    return "### 🕒 Recent activity\n" + ("\n".join(lines) if lines else "-# Nothing yet.")


def _build_panel_view(channel, owner, *, has_banner: bool = True) -> discord.ui.LayoutView:
    cid = channel.id
    grey, blue = discord.ButtonStyle.secondary, discord.ButtonStyle.primary
    red, green = discord.ButtonStyle.danger, discord.ButtonStyle.success
    locked, hidden = cid in locked_rooms, cid in room_hidden

    def button(action, label, emoji, style=grey):
        return TempVoiceButton(action, cid, label=label, emoji=emoji, style=style)

    rows = [
        [button("lock", "Lock", "🔒", blue if locked else grey),
         button("unlock", "Unlock", "🔓", grey if locked else blue),
         button("limit", "Limit", "👥")],
        [button("rename", "Rename", "✏️"), button("access", "Access", "🤝")],
        [button("block", "Block", "⛔"), button("kick", "Kick", "👢"), button("transfer", "Transfer", "🔁")],
        [button("claim", "Claim", "👑"),
         button("hide", "Show" if hidden else "Hide", "🙈" if hidden else "👁️", blue if hidden else grey)],
        [button("clear", "Clear Chat", "🗑️", red), button("nsfw", "18+ Mode", "🔞", red)],
    ]

    humans = len(_room_humans(channel))
    created_ts = int(channel.created_at.timestamp())
    owner_text = owner.mention if owner else "nobody"
    container = discord.ui.Container(accent_colour=PANEL_ACCENT)
    if has_banner:
        container.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(f"attachment://{PANEL_BANNER_NAME}")))
    container.add_item(discord.ui.TextDisplay(
        f"Owner {owner_text} · created <t:{created_ts}:R> · {humans} in the room"
    ))
    container.add_item(discord.ui.TextDisplay("### ⚡ Quick actions\n-# Fast • simple • effective"))
    for row in rows:
        container.add_item(discord.ui.ActionRow(*row))
    container.add_item(discord.ui.Separator())
    container.add_item(discord.ui.TextDisplay("### 🎛️ Advanced controls"))

    auto_on = cid in room_auto_lock
    container.add_item(discord.ui.Section(
        discord.ui.TextDisplay("**🔐 Auto-Lock**\n-# Locks the room while its owner is away"),
        accessory=button("autolock", "On" if auto_on else "Off", None, green if auto_on else grey),
    ))
    days = room_anti_raid.get(cid)
    if days is None:
        raid_text = "Stops join floods and brand-new accounts"
    elif days == 0:
        raid_text = "Stops join floods"
    else:
        raid_text = f"Stops join floods and accounts newer than {days} day{'s' if days != 1 else ''}"
    container.add_item(discord.ui.Section(
        discord.ui.TextDisplay(f"**🛡️ Anti-Raid**\n-# {raid_text}"),
        accessory=button("antiraid", "On" if days is not None else "Off", None, green if days is not None else grey),
    ))
    container.add_item(discord.ui.ActionRow(TempVoiceMenu(cid, muted=cid in room_muted)))
    container.add_item(discord.ui.Separator())
    container.add_item(discord.ui.TextDisplay(_recent_activity_text(cid)))
    container.add_item(discord.ui.TextDisplay("-# Temp Voice • Soul Society"))

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(container)
    return view


def _is_voice_panel_message(message) -> bool:
    return bool(
        bot.user
        and message.author.id == bot.user.id
        and getattr(message.flags, "components_v2", False)
    )


async def _find_room_panel_message(channel):
    """The panel message id (looked up in the chat after a restart)."""
    mid = room_panel_messages.get(channel.id)
    if mid:
        return mid
    try:
        async for message in channel.history(limit=50):
            if _is_voice_panel_message(message):
                room_panel_messages[channel.id] = message.id
                return message.id
    except discord.HTTPException:
        pass
    return None


async def _refresh_room_panel(channel) -> None:
    mid = await _find_room_panel_message(channel)
    if not mid:
        return
    owner = channel.guild.get_member(owners.get(channel.id) or 0)
    info = _panel_banner_info(channel, owner)
    key = _banner_key(info, owner)
    message = channel.get_partial_message(mid)
    try:
        if key != _panel_banner_keys.get(channel.id):
            banner = await _render_panel_banner(owner, info)
            view = _build_panel_view(channel, owner, has_banner=banner is not None)
            await message.edit(view=view, attachments=[banner] if banner else [])
            _panel_banner_keys[channel.id] = key
        else:
            await message.edit(view=_build_panel_view(channel, owner))  # banner unchanged: keep it
    except discord.NotFound:
        room_panel_messages.pop(channel.id, None)
        _panel_banner_keys.pop(channel.id, None)
    except discord.HTTPException as exc:
        print(f"Voice panel update failed in {channel.id}: {exc.status} {exc.text}")


async def _panel_refresh_loop(channel_id: int) -> None:
    try:
        while channel_id in _panel_refresh_dirty:
            await asyncio.sleep(PANEL_REFRESH_DELAY)
            _panel_refresh_dirty.discard(channel_id)
            channel = bot.get_channel(channel_id)
            if not isinstance(channel, discord.VoiceChannel) or not _is_tracked_temp_room(channel_id):
                return
            await _refresh_room_panel(channel)
    except Exception as exc:
        print(f"Voice panel refresh error for {channel_id}: {exc}")
    finally:
        _panel_refresh_dirty.discard(channel_id)
        if _panel_refresh_tasks.get(channel_id) is asyncio.current_task():
            _panel_refresh_tasks.pop(channel_id, None)


def _schedule_panel_refresh(channel_id: int) -> None:
    _panel_refresh_dirty.add(channel_id)
    task = _panel_refresh_tasks.get(channel_id)
    if task is not None and not task.done():
        return  # the running loop picks the change up
    _panel_refresh_tasks[channel_id] = asyncio.create_task(_panel_refresh_loop(channel_id))


async def _send_room_control_panel(channel, owner, embed=None, *, kind="lounge"):
    """Post the Voice Command Center panel in the voice channel text chat (replaces the old one)."""
    old_id = room_panel_messages.pop(channel.id, None)
    if old_id:
        try:
            await channel.get_partial_message(old_id).delete()
        except discord.HTTPException:
            pass
    if not room_activity.get(channel.id):
        _room_event(channel.id, "🆕", f"{owner.mention} created the room", refresh=False)

    try:
        info = _panel_banner_info(channel, owner)
        banner = await _render_panel_banner(owner, info)
        view = _build_panel_view(channel, owner, has_banner=banner is not None)
        kwargs = {"view": view, "allowed_mentions": discord.AllowedMentions(users=[owner], roles=False, everyone=False)}
        if banner:
            kwargs["file"] = banner
        message = await channel.send(**kwargs)
        room_panel_messages[channel.id] = message.id
        if banner:
            _panel_banner_keys[channel.id] = _banner_key(info, owner)
        return
    except discord.Forbidden:
        pass  # the old panel below reports the missing permission
    except Exception as exc:
        print(f"Voice Command Center panel failed in {channel.name}: {exc} — sending the classic panel")
    await _send_legacy_room_panel(channel, owner, embed, kind=kind)


# ---------- button / menu handlers ----------
async def _tv_reply(interaction: discord.Interaction, text: str) -> None:
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True)
    else:
        await interaction.response.send_message(text, ephemeral=True)


async def _tv_dispatch(interaction: discord.Interaction, action: str, channel_id: int) -> None:
    guild = interaction.guild
    channel = guild.get_channel(channel_id) if guild else None
    if not isinstance(channel, discord.VoiceChannel):
        return await _tv_reply(interaction, "This room no longer exists.")
    if action == "claim":
        return await _tv_claim(interaction, channel)
    if interaction.user.id != owners.get(channel_id):
        return await _tv_reply(
            interaction,
            "Only the room owner can use these controls. If the owner left, join the room and press **Claim**.",
        )
    handler = _TV_HANDLERS.get(action)
    if handler is None:
        return await _tv_reply(interaction, "This control is not available anymore.")
    try:
        await handler(interaction, channel)
    except discord.Forbidden:
        await _tv_reply(interaction, "I am missing a permission for that (check **Manage Channels** / **Move Members**).")
    except discord.HTTPException as exc:
        await _tv_reply(interaction, f"Discord refused that action. ({exc.text or exc.status})")


async def _tv_lock(interaction, channel, locked: bool):
    await interaction.response.defer(ephemeral=True)
    status_ok = await _set_room_locked(channel, locked=locked)
    room_auto_locked.discard(channel.id)
    word = "locked" if locked else "unlocked"
    _room_event(channel.id, "🔒" if locked else "🔓", f"{interaction.user.mention} {word} the room")
    if locked:
        text = ("Room locked — **@everyone** cannot join. Only **Staff**, the room owner "
                "and **Trusted** members can connect.")
    else:
        text = "Room unlocked — others can join again."
    await interaction.followup.send(text + ("" if status_ok else ROOM_STATUS_HINT), ephemeral=True)


class RoomLimitModal(discord.ui.Modal, title="Member limit"):
    limit = discord.ui.TextInput(label="Max members (0 = no limit)", placeholder="0 - 99", max_length=2)

    def __init__(self, channel):
        super().__init__()
        self.channel = channel

    async def on_submit(self, interaction: discord.Interaction):
        value = self.limit.value.strip()
        if not value.isdigit() or not 0 <= int(value) <= 99:
            return await interaction.response.send_message("Type a number from **0** to **99**.", ephemeral=True)
        number = int(value)
        try:
            await self.channel.edit(user_limit=number, reason=f"Limit set by room owner {interaction.user}")
        except discord.HTTPException as exc:
            return await interaction.response.send_message(f"Could not change the limit. ({exc.text})", ephemeral=True)
        shown = f"**{number}** members" if number else "**no limit**"
        _room_event(self.channel.id, "👥", f"{interaction.user.mention} set the limit to {shown}")
        await interaction.response.send_message(f"Member limit set to {shown}.", ephemeral=True)


class AntiRaidModal(discord.ui.Modal, title="Anti-Raid"):
    days = discord.ui.TextInput(
        label="Block accounts younger than (days)",
        placeholder="7  (0 = only stop join floods)",
        default=str(ANTI_RAID_DEFAULT_DAYS),
        max_length=3,
    )

    def __init__(self, channel):
        super().__init__()
        self.channel = channel

    async def on_submit(self, interaction: discord.Interaction):
        value = self.days.value.strip()
        if not value.isdigit() or int(value) > ANTI_RAID_MAX_DAYS:
            return await interaction.response.send_message(
                f"Type a number of days from **0** to **{ANTI_RAID_MAX_DAYS}**.", ephemeral=True
            )
        days = int(value)
        room_anti_raid[self.channel.id] = days
        age = f"accounts newer than **{days}** day{'s' if days != 1 else ''} are kicked out, " if days else ""
        _room_event(self.channel.id, "🛡️", f"{interaction.user.mention} turned Anti-Raid on")
        await interaction.response.send_message(
            f"🛡️ Anti-Raid is on: {age}and {ANTI_RAID_FLOOD_JOINS} joins within "
            f"{int(ANTI_RAID_FLOOD_WINDOW)}s lock the room. Trusted members and staff are never stopped.",
            ephemeral=True,
        )


class BlockSelect(discord.ui.UserSelect):
    """Owner picks members: not blocked yet → blocked (and disconnected), already blocked → unblocked."""

    def __init__(self, channel):
        self.channel = channel
        super().__init__(placeholder="Choose members to block / unblock...", min_values=1, max_values=10)

    async def callback(self, interaction: discord.Interaction):
        channel = interaction.guild.get_channel(self.channel.id)
        if not channel:
            return await interaction.response.send_message("Room no longer exists.", ephemeral=True)
        if interaction.user.id != owners.get(channel.id):
            return await interaction.response.send_message("Only the room owner can block members.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        blocked = room_blocked.setdefault(channel.id, set())
        added, removed, skipped, failed = [], [], [], []
        for picked in self.values:
            member = picked if isinstance(picked, discord.Member) else interaction.guild.get_member(picked.id)
            if member is None or member.bot or member.id == interaction.user.id or _is_room_staff(member):
                skipped.append(getattr(picked, "display_name", str(picked)))
                continue
            current = channel.overwrites_for(member)
            is_blocked = member.id in blocked or (current.connect is False and current.view_channel is False)
            try:
                if is_blocked:
                    await channel.set_permissions(member, overwrite=None, reason=f"Unblocked by {interaction.user}")
                    blocked.discard(member.id)
                    removed.append(member.mention)
                else:
                    await channel.set_permissions(
                        member, view_channel=False, connect=False, reason=f"Blocked by room owner {interaction.user}"
                    )
                    blocked.add(member.id)
                    room_trusted.get(channel.id, set()).discard(member.id)
                    if member.voice and member.voice.channel and member.voice.channel.id == channel.id:
                        await member.move_to(None, reason=f"Blocked from the room by {interaction.user}")
                    added.append(member.mention)
            except discord.HTTPException as exc:
                failed.append(f"{member.mention} ({exc.text or exc.status})")
        if added:
            _room_event(channel.id, "⛔", f"{interaction.user.mention} blocked {', '.join(added)}")
        if removed:
            _room_event(channel.id, "✅", f"{interaction.user.mention} unblocked {', '.join(removed)}")
        lines = []
        if added:
            lines.append("⛔ Blocked (can never join this room): " + ", ".join(added))
        if removed:
            lines.append("✅ Unblocked: " + ", ".join(removed))
        if skipped:
            lines.append("⚠️ Skipped (yourself, bots, staff or not in the server): " + ", ".join(skipped))
        if failed:
            lines.append("⚠️ Could not update: " + ", ".join(failed))
        await interaction.followup.send("\n".join(lines) or "Nothing changed.", ephemeral=True)


class BlockView(discord.ui.View):
    def __init__(self, channel):
        super().__init__(timeout=120)
        self.add_item(BlockSelect(channel))


def _blocked_list_text(channel) -> str:
    ids = room_blocked.get(channel.id) or set()
    return ("Blocked now: " + ", ".join(f"<@{mid}>" for mid in sorted(ids))) if ids else "Nobody is blocked."


async def _set_room_hidden(channel, hidden: bool) -> None:
    guild = channel.guild
    for role in _lounge_access_roles(guild):
        overwrite = channel.overwrites_for(role)
        overwrite.view_channel = not hidden
        await channel.set_permissions(role, overwrite=overwrite, reason="Room hidden/shown by its owner")
    if hidden:
        for staff_role in _get_staff_roles(guild):
            overwrite = channel.overwrites_for(staff_role)
            overwrite.view_channel = True
            overwrite.connect = True
            await channel.set_permissions(staff_role, overwrite=overwrite)
        room_hidden.add(channel.id)
    else:
        room_hidden.discard(channel.id)


async def _set_room_muted(channel, muted: bool) -> None:
    guild = channel.guild
    targets = [guild.default_role, *_lounge_access_roles(guild)]
    for target in targets:
        overwrite = channel.overwrites_for(target)
        if muted:
            overwrite.speak = False
        else:
            overwrite.speak = None if target == guild.default_role else True
        await channel.set_permissions(target, overwrite=overwrite, reason="Room muted/unmuted by its owner")
    owner = guild.get_member(owners.get(channel.id) or 0)
    if owner:
        overwrite = channel.overwrites_for(owner)
        overwrite.speak = True
        await channel.set_permissions(owner, overwrite=overwrite)
    if muted:
        room_muted.add(channel.id)
    else:
        room_muted.discard(channel.id)


async def _tv_simple(interaction, channel, action: str):
    """The quick actions that only need the room and the owner."""
    user = interaction.user
    cid = channel.id
    if action == "limit":
        return await interaction.response.send_modal(RoomLimitModal(channel))
    if action == "rename":
        return await interaction.response.send_modal(RenameModal(channel))
    if action == "access":
        return await interaction.response.send_message(
            "Pick members to **trust** — they can join your room even when it is locked.\n"
            "Pick someone already trusted to **remove** them.\n" + _trusted_list_text(channel),
            view=TrustedView(channel),
            ephemeral=True,
        )
    if action == "block":
        return await interaction.response.send_message(
            "Pick members to **block** — they can never join your room and are disconnected now.\n"
            "Pick someone already blocked to **unblock** them.\n" + _blocked_list_text(channel),
            view=BlockView(channel),
            ephemeral=True,
        )
    if action == "kick":
        if not [m for m in _room_humans(channel) if m.id != user.id]:
            return await _tv_reply(interaction, "There is no one else in the room to kick.")
        return await interaction.response.send_message(
            "Choose who to disconnect:", view=KickView(channel, user.id), ephemeral=True
        )
    if action == "transfer":
        if not [m for m in _room_humans(channel) if m.id != user.id]:
            return await _tv_reply(interaction, "There is no one else in the room to transfer ownership to.")
        return await interaction.response.send_message(
            "Choose who gets ownership:", view=TransferOwnerView(channel, user.id), ephemeral=True
        )
    if action == "hide":
        hidden = cid not in room_hidden
        await interaction.response.defer(ephemeral=True)
        await _set_room_hidden(channel, hidden)
        _room_event(cid, "🙈" if hidden else "👁️", f"{user.mention} {'hid' if hidden else 'showed'} the room")
        return await interaction.followup.send(
            "Room hidden — only you, **Trusted** members and **Staff** can see it." if hidden
            else "Room visible again in the channel list.",
            ephemeral=True,
        )
    if action == "clear":
        await interaction.response.defer(ephemeral=True)
        panel_id = room_panel_messages.get(cid)
        try:
            deleted = await channel.purge(
                limit=500, check=lambda m: m.id != panel_id, reason=f"Chat cleared by room owner {user}"
            )
        except discord.Forbidden:
            return await interaction.followup.send(
                "I cannot delete messages here (give me **Manage Messages**).", ephemeral=True
            )
        _room_event(cid, "🧹", f"{user.mention} cleared the chat ({len(deleted)} messages)")
        return await interaction.followup.send(f"Deleted **{len(deleted)}** messages.", ephemeral=True)
    if action == "nsfw":
        await interaction.response.defer(ephemeral=True)
        if not _bot_can_rename(channel):
            return await interaction.followup.send("I cannot rename this room (check **Manage Channels**).", ephemeral=True)
        enabled, new_name = _toggle_room_nsfw_label(channel)
        _room_event(cid, "🔞", f"{user.mention} turned 18+ Mode {'on' if enabled else 'off'}")
        return await interaction.followup.send(
            f"🔞 **18+** {'label added' if enabled else 'label removed'} — room name: **{new_name}**", ephemeral=True
        )
    if action == "autolock":
        if cid in room_auto_lock:
            room_auto_lock.discard(cid)
            _room_event(cid, "🔐", f"{user.mention} turned Auto-Lock off")
            return await _tv_reply(interaction, "Auto-Lock is off.")
        room_auto_lock.add(cid)
        _room_event(cid, "🔐", f"{user.mention} turned Auto-Lock on")
        return await _tv_reply(
            interaction,
            "🔐 Auto-Lock is on: when you leave the room it locks, and it opens again when you come back.",
        )
    if action == "antiraid":
        if cid in room_anti_raid:
            room_anti_raid.pop(cid, None)
            _room_event(cid, "🛡️", f"{user.mention} turned Anti-Raid off")
            return await _tv_reply(interaction, "Anti-Raid is off.")
        return await interaction.response.send_modal(AntiRaidModal(channel))


async def _tv_claim(interaction, channel):
    user = interaction.user
    cid = channel.id
    owner_id = owners.get(cid)
    if owner_id == user.id:
        return await _tv_reply(interaction, "You already own this room.")
    if not (user.voice and user.voice.channel and user.voice.channel.id == cid):
        return await _tv_reply(interaction, "Join the room first, then press **Claim**.")
    owner = channel.guild.get_member(owner_id) if owner_id else None
    if owner and owner.voice and owner.voice.channel and owner.voice.channel.id == cid:
        return await _tv_reply(interaction, f"{owner.mention} is still in the room — only an empty owner seat can be claimed.")
    await interaction.response.defer(ephemeral=True)
    await _transfer_room_ownership(channel, user, former_owner_id=owner_id, transfer_reason="claim")
    await interaction.followup.send("👑 You now own this room.", ephemeral=True)


class _ChoiceSelect(discord.ui.Select):
    def __init__(self, placeholder, options, on_pick):
        super().__init__(placeholder=placeholder, min_values=1, max_values=1, options=options)
        self.on_pick = on_pick

    async def callback(self, interaction: discord.Interaction):
        await self.on_pick(interaction, self.values[0])


def _choice_view(placeholder, options, on_pick) -> discord.ui.View:
    view = discord.ui.View(timeout=120)
    view.add_item(_ChoiceSelect(placeholder, options, on_pick))
    return view


def _owner_still(interaction, channel) -> bool:
    return interaction.user.id == owners.get(channel.id) and interaction.guild.get_channel(channel.id) is not None


async def _tv_menu_region(interaction, channel):
    current = getattr(channel.rtc_region, "value", channel.rtc_region)

    async def pick(inter, value):
        if not _owner_still(inter, channel):
            return await inter.response.send_message("Only the room owner can change this.", ephemeral=True)
        region = None if value == "auto" else value
        await channel.edit(rtc_region=region, reason=f"Region set by room owner {inter.user}")
        label = REGION_LABELS.get(region, value)
        _room_event(channel.id, "🌍", f"{inter.user.mention} set the region to **{label}**")
        await inter.response.edit_message(content=f"🌍 Region set to **{label}**.", view=None)

    options = [
        discord.SelectOption(label=label, value=key or "auto", default=(key == current))
        for key, label in REGION_LABELS.items()
    ]
    await interaction.response.send_message(
        "Pick the voice server location:", view=_choice_view("Region...", options, pick), ephemeral=True
    )


async def _tv_menu_bitrate(interaction, channel):
    max_kbps = int(channel.guild.bitrate_limit // 1000)
    current = channel.bitrate // 1000

    async def pick(inter, value):
        if not _owner_still(inter, channel):
            return await inter.response.send_message("Only the room owner can change this.", ephemeral=True)
        await channel.edit(bitrate=int(value) * 1000, reason=f"Bitrate set by room owner {inter.user}")
        _room_event(channel.id, "🎚️", f"{inter.user.mention} set the bitrate to **{value} kbps**")
        await inter.response.edit_message(content=f"🎚️ Bitrate set to **{value} kbps**.", view=None)

    options = [
        discord.SelectOption(label=f"{kbps} kbps", value=str(kbps), default=(kbps == current))
        for kbps in BITRATE_CHOICES_KBPS
        if kbps <= max_kbps
    ]
    await interaction.response.send_message(
        f"Pick the audio quality (this server allows up to **{max_kbps} kbps**):",
        view=_choice_view("Bitrate...", options, pick),
        ephemeral=True,
    )


async def _tv_menu_activity(interaction, channel):
    entries = room_activity.get(channel.id, [])
    lines = [f"<t:{int(ts)}:t> {text}" for ts, text in reversed(entries)]
    text = "\n".join(lines) or "Nothing happened yet."
    while len(text) > 1900:
        lines.pop()
        text = "\n".join(lines) + "\n…"
    await _tv_reply(interaction, f"### 📜 Activity log — {_room_display_name(channel)}\n{text}")


async def _tv_menu_permissions(interaction, channel):
    cid = channel.id
    trusted = room_trusted.get(cid) or set()
    blocked = room_blocked.get(cid) or set()
    days = room_anti_raid.get(cid)
    raid = "Off" if days is None else (f"On (accounts under {days} days)" if days else "On (join floods)")
    text = (
        f"### 🔑 Permissions — {_room_display_name(channel)}\n"
        f"**👑 Owner:** <@{owners.get(cid)}>\n"
        f"**🔒 Privacy:** {'Locked' if cid in locked_rooms else 'Open'} · "
        f"**👁️ Visibility:** {'Hidden' if cid in room_hidden else 'Visible'} · "
        f"**🎙️ Voice:** {'Only the owner can speak' if cid in room_muted else 'Everyone can speak'}\n"
        f"**🤝 Trusted (can join when locked):** {', '.join(f'<@{m}>' for m in sorted(trusted)) or 'Nobody'}\n"
        f"**⛔ Blocked (never allowed in):** {', '.join(f'<@{m}>' for m in sorted(blocked)) or 'Nobody'}\n"
        f"**🔐 Auto-Lock:** {'On' if cid in room_auto_lock else 'Off'} · **🛡️ Anti-Raid:** {raid}\n"
        f"**👥 Limit:** {channel.user_limit or 'None'} · **🛡️ Staff** can always join."
    )
    await _tv_reply(interaction, text)


def _room_time_totals(channel_id: int) -> dict[int, float]:
    totals = dict(room_time_spent.get(channel_id, {}))
    now = time.time()
    for member_id, started in room_join_started.get(channel_id, {}).items():
        totals[member_id] = totals.get(member_id, 0.0) + now - started
    return totals


async def _tv_menu_usertime(interaction, channel):
    totals = sorted(_room_time_totals(channel.id).items(), key=lambda kv: kv[1], reverse=True)[:20]
    here = {m.id for m in channel.members}
    lines = [
        f"`{i}.` <@{mid}> — **{_format_seconds(sec)}**{' 🟢' if mid in here else ''}"
        for i, (mid, sec) in enumerate(totals, start=1)
    ]
    await _tv_reply(
        interaction,
        f"### 📊 User activity — {_room_display_name(channel)}\n"
        + ("\n".join(lines) if lines else "Nobody yet.")
        + "\n-# 🟢 = in the room now",
    )


async def _tv_menu_clone(interaction, channel):
    await interaction.response.defer(ephemeral=True)
    owner = interaction.user
    cid = channel.id
    new = await channel.clone(reason=f"Room cloned by its owner {owner}")
    region = getattr(channel.rtc_region, "value", channel.rtc_region)
    try:
        await new.edit(rtc_region=region, bitrate=channel.bitrate, user_limit=channel.user_limit)
    except discord.HTTPException:
        pass
    nid = new.id
    kind = room_kinds.get(cid, "lounge")
    owners[nid] = owner.id
    room_kinds[nid] = kind
    room_nsfw_enabled[nid] = room_nsfw_enabled.get(cid, False)
    if room_emojis.get(cid):
        room_emojis[nid] = room_emojis[cid]
        _save_voice_emoji_state()
    room_trusted[nid] = set(room_trusted.get(cid, set()))
    room_blocked[nid] = set(room_blocked.get(cid, set()))
    for flags in (locked_rooms, room_hidden, room_muted, room_auto_lock):
        if cid in flags:
            flags.add(nid)
    if cid in room_anti_raid:
        room_anti_raid[nid] = room_anti_raid[cid]
    if kind == "lounge":
        asyncio.create_task(_set_room_status(new, locked=nid in locked_rooms))
    _room_event(nid, "📑", f"{owner.mention} cloned **{_room_display_name(channel)}**", refresh=False)
    moved = False
    if owner.voice and owner.voice.channel and owner.voice.channel.id == cid:
        try:
            await owner.move_to(new, reason="Moved to the cloned room")
            moved = True
        except discord.HTTPException:
            pass
    await _send_room_control_panel(new, owner, kind=kind)
    _room_event(cid, "📑", f"{owner.mention} cloned the room to {new.mention}")
    await interaction.followup.send(
        f"📑 Done — your new room is {new.mention}" + (" and you were moved there." if moved else "."),
        ephemeral=True,
    )


def _default_room_name(channel, owner) -> str | None:
    kind = room_kinds.get(channel.id, "lounge")
    base = _member_base_name(owner)
    if kind == "lounge":
        return format_lounge_room_name(base, room_emojis.get(channel.id))
    for config in JOIN_TO_CREATE_CHANNELS.values():
        if config["kind"] == kind:
            return config["name"].format(member=base)[:100]
    return None


async def _tv_menu_reset(interaction, channel):
    await interaction.response.defer(ephemeral=True)
    guild = channel.guild
    owner = interaction.user
    cid = channel.id
    keep = {owner.id, guild.me.id}
    for target in list(channel.overwrites):
        if isinstance(target, discord.Member) and target.id not in keep:
            await channel.set_permissions(target, overwrite=None, reason="Room reset by its owner")
    room_trusted.pop(cid, None)
    room_blocked.pop(cid, None)
    room_auto_lock.discard(cid)
    room_auto_locked.discard(cid)
    room_anti_raid.pop(cid, None)
    if cid in room_muted:
        await _set_room_muted(channel, False)
    room_hidden.discard(cid)
    await _set_room_locked(channel, locked=False)
    await channel.edit(user_limit=0, bitrate=64000, rtc_region=None, reason="Room reset by its owner")
    room_nsfw_enabled[cid] = False
    default_name = _default_room_name(channel, owner)
    if default_name and default_name != channel.name:
        _room_name_pending[cid] = default_name
        _schedule_room_name_sync(cid)
    _room_event(cid, "🔄", f"{owner.mention} reset the room")
    await interaction.followup.send(
        "🔄 Room reset: open, visible, no limit, 64 kbps, auto region, nobody trusted or blocked"
        + (f", name back to **{default_name}**." if default_name else "."),
        ephemeral=True,
    )


async def _tv_menu_mute(interaction, channel):
    muted = channel.id not in room_muted
    await interaction.response.defer(ephemeral=True)
    await _set_room_muted(channel, muted)
    _room_event(channel.id, "🔇" if muted else "🔊", f"{interaction.user.mention} {'muted' if muted else 'unmuted'} the room")
    await interaction.followup.send(
        "🔇 Room muted — only you can speak." if muted else "🔊 Room unmuted — everyone can speak again.",
        ephemeral=True,
    )


async def _tv_menu_invite(interaction, channel):
    invite = await channel.create_invite(max_age=3600, unique=True, reason=f"Invite by room owner {interaction.user}")
    _room_event(channel.id, "🔗", f"{interaction.user.mention} created an invite link")
    await _tv_reply(interaction, f"🔗 Invite for one hour: {invite.url}")


def _room_text_channel(channel):
    tid = room_text_channels.get(channel.id)
    text = channel.guild.get_channel(tid) if tid else None
    if tid and text is None:
        room_text_channels.pop(channel.id, None)
    return text


TEXT_MEMBER_OVERWRITE = dict(view_channel=True, send_messages=True, read_message_history=True)


async def _tv_menu_textcreate(interaction, channel):
    existing = _room_text_channel(channel)
    if existing:
        return await _tv_reply(interaction, f"This room already has a text channel: {existing.mention}")
    await interaction.response.defer(ephemeral=True)
    guild = channel.guild
    allowed = discord.PermissionOverwrite(**TEXT_MEMBER_OVERWRITE)
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        guild.me: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True, manage_channels=True, manage_messages=True
        ),
    }
    for role in _get_staff_roles(guild):
        overwrites[role] = allowed
    for member_id in {*(m.id for m in _room_humans(channel)), *(room_trusted.get(channel.id) or ()), owners.get(channel.id)}:
        member = guild.get_member(member_id or 0)
        if member:
            overwrites[member] = allowed
    name = re.sub(r"[^a-z0-9\-]+", "-", _room_display_name(channel).lower()).strip("-") or "room"
    text = await guild.create_text_channel(
        name=f"{name}-chat"[:90],
        category=channel.category,
        overwrites=overwrites,
        topic=f"Private chat of the voice room {channel.name}",
        reason=f"Text channel for the room of {interaction.user}",
    )
    room_text_channels[channel.id] = text.id
    _room_event(channel.id, "💬", f"{interaction.user.mention} created {text.mention}")
    await interaction.followup.send(
        f"💬 Created {text.mention} — members of the room see it while they are inside.", ephemeral=True
    )


async def _tv_menu_textdelete(interaction, channel):
    text = _room_text_channel(channel)
    if text is None:
        return await _tv_reply(interaction, "This room has no text channel.")
    await interaction.response.defer(ephemeral=True)
    room_text_channels.pop(channel.id, None)
    await text.delete(reason=f"Deleted by room owner {interaction.user}")
    _room_event(channel.id, "🗑️", f"{interaction.user.mention} deleted the room's text channel")
    await interaction.followup.send("🗑️ Text channel deleted.", ephemeral=True)


class DeleteRoomConfirmView(discord.ui.View):
    def __init__(self, channel):
        super().__init__(timeout=30)
        self.channel = channel

    @discord.ui.button(label="Yes, delete the room", style=discord.ButtonStyle.danger, emoji="⛔")
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not _owner_still(interaction, self.channel):
            return await interaction.response.send_message("Only the room owner can delete it.", ephemeral=True)
        await interaction.response.edit_message(content="⛔ Deleting the room…", view=None)
        await _delete_temp_voice_channel(self.channel, reason=f"Deleted by its owner {interaction.user}")

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content="Cancelled — the room stays.", view=None)


async def _tv_menu_delete(interaction, channel):
    await interaction.response.send_message(
        f"Delete **{channel.name}**? Everyone inside is disconnected. This cannot be undone.",
        view=DeleteRoomConfirmView(channel),
        ephemeral=True,
    )


_TV_HANDLERS = {
    "lock": lambda i, c: _tv_lock(i, c, True),
    "unlock": lambda i, c: _tv_lock(i, c, False),
    **{
        name: (lambda n: (lambda i, c: _tv_simple(i, c, n)))(name)
        for name in ("limit", "rename", "access", "block", "kick", "transfer", "hide", "clear", "nsfw",
                     "autolock", "antiraid")
    },
    "menu_region": _tv_menu_region,
    "menu_bitrate": _tv_menu_bitrate,
    "menu_activity": _tv_menu_activity,
    "menu_permissions": _tv_menu_permissions,
    "menu_usertime": _tv_menu_usertime,
    "menu_clone": _tv_menu_clone,
    "menu_reset": _tv_menu_reset,
    "menu_mute": _tv_menu_mute,
    "menu_invite": _tv_menu_invite,
    "menu_textcreate": _tv_menu_textcreate,
    "menu_textdelete": _tv_menu_textdelete,
    "menu_delete": _tv_menu_delete,
}


# ---------- joins / leaves ----------
async def _tv_on_join(member, channel) -> None:
    cid = channel.id
    now = time.time()
    owner_id = owners.get(cid)
    is_owner = member.id == owner_id
    if not is_owner and not _is_room_staff(member) and member.id not in room_trusted.get(cid, set()):
        days = room_anti_raid.get(cid)
        if days is not None:
            age_days = (discord.utils.utcnow() - member.created_at).total_seconds() / 86400
            if days and age_days < days:
                try:
                    await member.move_to(None, reason=f"Anti-Raid: account younger than {days} days")
                    age = int(age_days)
                    _room_event(cid, "🛡️", f"Anti-Raid removed {member.mention} (account {age} day{'s' if age != 1 else ''} old)")
                    return
                except discord.HTTPException:
                    pass
            burst = [t for t in _room_join_burst.get(cid, []) if now - t < ANTI_RAID_FLOOD_WINDOW] + [now]
            _room_join_burst[cid] = burst
            if len(burst) >= ANTI_RAID_FLOOD_JOINS and cid not in locked_rooms:
                try:
                    await _set_room_locked(channel, locked=True)
                    _room_event(cid, "🛡️", "Anti-Raid locked the room (join flood)")
                except discord.HTTPException:
                    pass

    came_back = member.id in room_time_spent.get(cid, {})
    room_join_started.setdefault(cid, {})[member.id] = now
    text = _room_text_channel(channel)
    if text is not None and not is_owner:
        try:
            await text.set_permissions(member, **TEXT_MEMBER_OVERWRITE)
        except discord.HTTPException:
            pass
    if is_owner:
        if cid in room_auto_locked:
            room_auto_locked.discard(cid)
            try:
                await _set_room_locked(channel, locked=False)
                _room_event(cid, "🔐", "Auto-Lock opened the room — the owner is back", refresh=False)
            except discord.HTTPException:
                pass
        if came_back:
            _room_event(cid, "📥", f"{member.mention} (owner) came back")
        else:
            _schedule_panel_refresh(cid)
    else:
        _room_event(cid, "📥", f"{member.mention} joined")


async def _tv_on_leave(member, channel) -> None:
    cid = channel.id
    started = room_join_started.get(cid, {}).pop(member.id, None)
    spent = room_time_spent.setdefault(cid, {})
    spent[member.id] = spent.get(member.id, 0.0) + (time.time() - started if started else 0.0)
    if not _room_humans(channel):
        return  # empty: the room is deleted right after
    is_owner = member.id == owners.get(cid)
    text = _room_text_channel(channel)
    if text is not None and not is_owner and member.id not in room_trusted.get(cid, set()):
        try:
            await text.set_permissions(member, overwrite=None)
        except discord.HTTPException:
            pass
    if is_owner and cid in room_auto_lock and cid not in locked_rooms:
        try:
            await _set_room_locked(channel, locked=True)
            room_auto_locked.add(cid)
            _room_event(cid, "🔐", "Auto-Lock locked the room — the owner is away", refresh=False)
        except discord.HTTPException:
            pass
    _room_event(cid, "📤", f"{member.mention} left")


async def _tv_voice_update(member, before, after) -> None:
    if member.bot:
        return
    left = before.channel if before.channel and (not after.channel or after.channel.id != before.channel.id) else None
    joined = after.channel if after.channel and (not before.channel or before.channel.id != after.channel.id) else None
    if left is not None and _is_tracked_temp_room(left.id):
        await _tv_on_leave(member, left)
    if joined is not None and _is_tracked_temp_room(joined.id):
        await _tv_on_join(member, joined)


def _clear_voice_panel_state(channel_id: int) -> None:
    for store in (room_panel_messages, room_blocked, room_anti_raid, room_activity, room_time_spent,
                  room_join_started, _room_join_burst, _panel_banner_keys):
        store.pop(channel_id, None)
    for flags in (room_hidden, room_muted, room_auto_lock, room_auto_locked, _panel_refresh_dirty):
        flags.discard(channel_id)
    task = _panel_refresh_tasks.pop(channel_id, None)
    if task is not None and not task.done() and task is not asyncio.current_task():
        task.cancel()


# Staff who have DMs closed: every DM to them is a 403, and Discord / Cloudflare count
# repeated 401/403/429 answers as "invalid requests" — too many of those gets the whole
# bot (its IP) banned with "Too Many Requests". Remember them and stop trying for a while.
STAFF_DM_CLOSED_RETRY_SECONDS = 6 * 3600
_staff_dm_closed_until: dict[int, float] = {}
# Same alert (same user, same kind) within this window is sent only once: someone hopping
# in and out of Support / Verification must not fire a DM to every staff member each time.
STAFF_ALERT_COOLDOWN_SECONDS = max(0.0, float(os.getenv("STAFF_ALERT_COOLDOWN_SECONDS", "300")))
STAFF_ALERT_DM_GAP_SECONDS = max(0.35, float(os.getenv("STAFF_ALERT_DM_GAP_SECONDS", "1.0")))
_staff_alert_last_sent: dict[str, float] = {}
_staff_alert_lock = asyncio.Lock()


async def _notify_roles_members(guild, role_ids, embed, *, dedupe_key: str | None = None):
    now = time.monotonic()
    if dedupe_key is not None:
        last = _staff_alert_last_sent.get(dedupe_key)
        if last is not None and now - last < STAFF_ALERT_COOLDOWN_SECONDS:
            return
        _staff_alert_last_sent[dedupe_key] = now
        if len(_staff_alert_last_sent) > 2000:
            cutoff = now - STAFF_ALERT_COOLDOWN_SECONDS
            for key in [k for k, t in _staff_alert_last_sent.items() if t < cutoff]:
                _staff_alert_last_sent.pop(key, None)

    # One alert fan-out at a time, so two alerts never DM the staff list in parallel.
    async with _staff_alert_lock:
        notified = set()
        for role_id in role_ids:
            role = guild.get_role(role_id)
            if not role:
                continue
            for role_member in role.members:
                if role_member.bot or role_member.id in notified:
                    continue
                notified.add(role_member.id)
                if _staff_dm_closed_until.get(role_member.id, 0) > time.monotonic():
                    continue
                try:
                    await _api_call_with_retry(
                        lambda rm=role_member: rm.send(embed=embed),
                        label=f"Staff alert DM to {role_member.id}",
                        attempts=2,
                    )
                except discord.Forbidden:
                    _staff_dm_closed_until[role_member.id] = (
                        time.monotonic() + STAFF_DM_CLOSED_RETRY_SECONDS
                    )
                except discord.HTTPException as exc:
                    print(f"Staff alert DM to {role_member.id} failed: {exc}")
                    if exc.status == 429:
                        # Still limited after the retry: stop this fan-out instead of
                        # hammering Discord with more DMs that will also be refused.
                        return
                # Gap between DMs so a big staff list doesn't burst past
                # Discord's global rate limit in one shot.
                await asyncio.sleep(STAFF_ALERT_DM_GAP_SECONDS)


def _notify_staff_in_background(guild, embed, *, dedupe_key: str | None = None) -> None:
    """Fire the staff DM alert without blocking the event that triggered it."""

    async def _run():
        try:
            await _notify_roles_members(guild, STAFF_ROLE_IDS, embed, dedupe_key=dedupe_key)
        except Exception as exc:
            print(f"Staff alert failed: {exc}")

    asyncio.create_task(_run())


def _member_has_any_role(member, role_ids):
    member_role_ids = {r.id for r in member.roles}
    return any(rid in member_role_ids for rid in role_ids)


def _get_staff_roles(guild: discord.Guild):
    """Resolve STAFF_ROLE_IDS (Staff, Trial Staff, ...) to Role objects that exist in the guild."""
    return [r for rid in STAFF_ROLE_IDS if (r := guild.get_role(rid))]


def _get_giveaway_guild():
    channel = bot.get_channel(GIVEAWAY_CHANNEL_ID)
    return channel.guild if channel else None


def _is_giveaway_admin(member):
    return _member_has_any_role(member, [GIVEAWAY_ADMIN_ROLE_ID])


async def _assign_join_roles(member: discord.Member) -> None:
    roles_to_add = []
    for role_id in JOIN_AUTO_ROLE_IDS:
        role = member.guild.get_role(role_id)
        if role and role not in member.roles:
            roles_to_add.append(role)
    if not roles_to_add:
        return
    try:
        await member.add_roles(*roles_to_add, reason="New member auto-role")
        names = ", ".join(role.name for role in roles_to_add)
        print(f"Given join roles to {member.name}: {names}")
    except Exception as e:
        print(f"Failed to give join roles to {member.name}: {e}")


async def _assign_missing_roles(member: discord.Member, roles: list[discord.Role], *, reason: str) -> int:
    roles_to_add = [role for role in roles if role not in member.roles]
    if not roles_to_add:
        return 0
    await member.add_roles(*roles_to_add, reason=reason)
    return len(roles_to_add)


def _get_guild_roles_by_ids(guild: discord.Guild, role_ids: list[int]) -> list[discord.Role]:
    return [role for role_id in role_ids if (role := guild.get_role(role_id))]


def _bot_role_assignment_issue(guild: discord.Guild, roles: list[discord.Role]) -> str | None:
    me = guild.me
    if not me or not me.guild_permissions.manage_roles:
        return "El bot ma 3andhouch **Manage Roles**."
    blocked = [role for role in roles if role.position >= me.top_role.position]
    if blocked:
        names = ", ".join(role.name for role in blocked)
        return (
            f"Role mta3 el bot (**{me.top_role.name}**) ta7t: **{names}**.\n"
            "Sa7eh el hierarchy: role el bot lezem ykon **fo9** el roles hedhouma."
        )
    return None


async def _fetch_human_members(guild: discord.Guild) -> list[discord.Member]:
    members = []
    async for member in guild.fetch_members(limit=None):
        if not member.bot:
            members.append(member)
    return members


def _get_bot_chat_channel(guild):
    if BOT_CHAT_CHANNEL_ID:
        channel = guild.get_channel(BOT_CHAT_CHANNEL_ID)
        if channel:
            return channel
    return discord.utils.get(guild.text_channels, name="bot-chat")


async def _apply_guild_notification_settings(guild, *, force=False):
    """Set guild default notifications to @mentions only (Manage Server required)."""
    if not SET_DEFAULT_NOTIFICATIONS_ONLY_MENTIONS and not force:
        return False, f"Auto setup is off. Use `{COMMAND_PREFIX}setnotifications` or enable `SET_DEFAULT_NOTIFICATIONS_ONLY_MENTIONS`."

    if guild.default_notifications == discord.NotificationLevel.only_mentions:
        return True, "Server notifications are already set to **@mentions only**."

    if not guild.me.guild_permissions.manage_guild:
        return False, "I need **Manage Server** permission to change this setting."

    try:
        await guild.edit(
            default_notifications=discord.NotificationLevel.only_mentions,
            reason="Legends bot: default chat notifications to @mentions only",
        )
        print(f"Set {guild.name} default notifications to @mentions only")
        return True, "Server default notifications updated to **@mentions only**."
    except discord.Forbidden:
        return False, "I cannot edit server settings (missing permission)."
    except discord.HTTPException as exc:
        return False, f"Discord API error: {exc.text}"


async def _refresh_bot_chat_welcome_message(guild):
    channel = _get_bot_chat_channel(guild)
    if not channel:
        return

    message_id = bot_chat_messages.get(guild.id)
    if message_id:
        try:
            await _api_call_with_retry(
                lambda: channel.fetch_message(message_id),
                label="Bot chat fetch",
            )
            return
        except discord.NotFound:
            bot_chat_messages.pop(guild.id, None)
        except discord.Forbidden:
            return
        except discord.HTTPException as exc:
            if exc.status == 429:
                print("Bot chat keepalive skipped (rate limited).")
            return

    chat_text = (BOT_CHAT_MESSAGE or "welcome to Bot-Chat")[:2000]
    try:
        message = await _api_call_with_retry(
            lambda: channel.send(chat_text),
            label="Bot chat send",
        )
        bot_chat_messages[guild.id] = message.id
    except discord.HTTPException as exc:
        if exc.status == 429:
            print("Bot chat welcome send skipped (rate limited).")


def _ticket_topic(user_id: int, category_key: str) -> str:
    return f"{TICKET_TOPIC_PREFIX}uid={user_id};cat={category_key}"


def _parse_ticket_topic(topic: str | None) -> dict | None:
    if not topic or not topic.startswith(TICKET_TOPIC_PREFIX):
        return None
    payload = topic[len(TICKET_TOPIC_PREFIX) :]
    data = {}
    for part in payload.split(";"):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        data[key] = value
    if "uid" not in data or "cat" not in data:
        return None
    try:
        data["uid"] = int(data["uid"])
    except ValueError:
        return None
    return data


def _sanitize_ticket_slug(name: str, *, max_len: int = 18) -> str:
    cleaned = re.sub(r"[^a-z0-9-]", "", name.lower().replace(" ", "-"))
    return (cleaned[:max_len] or "user")


def _resolve_ticket_category(guild: discord.Guild) -> discord.CategoryChannel | None:
    """Resolve ticket category — same pattern as the reference ticket bot."""
    category_id = TICKET_CATEGORY_ID
    category = guild.get_channel(category_id)
    if isinstance(category, discord.CategoryChannel):
        return category
    category = discord.utils.get(guild.categories, id=category_id)
    if category:
        return category
    return None


def _ticket_channel_name(member: discord.Member, category_key: str) -> str:
    slug = _sanitize_ticket_slug(member.name, max_len=24)
    return f"ticket-{category_key}-{slug}"[:100]


def _find_open_ticket_channel(
    guild: discord.Guild,
    member: discord.Member,
    category: discord.CategoryChannel,
    *,
    category_key: str,
) -> discord.TextChannel | None:
    if member.id in open_tickets_by_user:
        existing = guild.get_channel(open_tickets_by_user[member.id])
        if isinstance(existing, discord.TextChannel):
            return existing

    channel_name = _ticket_channel_name(member, category_key)
    return discord.utils.get(guild.text_channels, name=channel_name, category=category)


def _is_ticket_text_channel(channel: discord.abc.GuildChannel) -> bool:
    if not isinstance(channel, discord.TextChannel):
        return False
    if channel.id in ticket_channels:
        return True
    if _parse_ticket_topic(channel.topic):
        return True
    if TICKET_CATEGORY_ID and channel.category_id == TICKET_CATEGORY_ID:
        return channel.name.startswith("ticket-")
    return False


def _is_ticket_staff(member: discord.Member) -> bool:
    if member.guild_permissions.manage_guild:
        return True
    return _member_has_any_role(member, STAFF_ROLE_IDS)


def _get_ticket_panel_channel(guild: discord.Guild):
    if TICKET_PANEL_CHANNEL_ID:
        channel = guild.get_channel(TICKET_PANEL_CHANNEL_ID)
        if channel:
            return channel
    return None


async def _log_ticket_message_to_staff(message: discord.Message):
    """Notify staff log channel when a user writes in a ticket (reference bot behavior)."""
    if not isinstance(message.channel, discord.TextChannel) or not message.guild:
        return
    if message.channel.category_id != TICKET_CATEGORY_ID:
        return
    if _is_ticket_staff(message.author):
        return

    history = [msg async for msg in message.channel.history(limit=20)]
    user_messages = [msg for msg in history if msg.author == message.author]
    if len(user_messages) == 1:
        await message.channel.send("Oki la74a taw ijik chkon ya7ki ma3ak")

    log_channel = message.guild.get_channel(TICKET_LOG_CHANNEL_ID)
    if not log_channel:
        return

    preview = message.content[:500] if message.content else "(attachment/embed)"
    role_mentions = " ".join(role.mention for role in _get_staff_roles(message.guild))
    try:
        await log_channel.send(
            f"🔔 {role_mentions} **[Ticket - {message.author.name}]** "
            f"fil chat `{message.channel.name}`:\n> {preview}"
        )
    except discord.HTTPException as exc:
        print(f"Ticket staff log failed: {exc}")


def _get_staff_ticket_roles(guild: discord.Guild):
    role_ids = {*STAFF_ROLE_IDS, *SUPPORT_NOTIFY_ROLE_IDS}
    roles = []
    seen = set()
    for role_id in role_ids:
        if role_id in seen:
            continue
        seen.add(role_id)
        role = guild.get_role(role_id)
        if role:
            roles.append(role)
    return roles


def _ticket_emoji_display(emoji) -> str:
    if isinstance(emoji, discord.PartialEmoji):
        return str(emoji)
    return str(emoji) if emoji else ""


def _build_ticket_panel_embed() -> discord.Embed:
    lines = "\n".join(
        f"{_ticket_emoji_display(cat['emoji'])} **{cat['label']}** — {cat['description']}"
        for cat in TICKET_CATEGORIES.values()
    )
    return discord.Embed(
        title=TICKET_PANEL_TITLE,
        description=(
            "Need help? Open a private ticket using one of the buttons below.\n"
            "Staff will respond as soon as possible.\n\n"
            f"{lines}"
        ),
        color=discord.Color.from_rgb(88, 101, 242),
    ).set_footer(text="One open ticket per member • Legends Tunisia")


def _build_ticket_welcome_embed(
    member: discord.Member,
    category_key: str,
    *,
    ticket_number: int,
) -> discord.Embed:
    category = TICKET_CATEGORIES[category_key]
    return discord.Embed(
        title=f"{_ticket_emoji_display(category['emoji'])} {category['label']} Ticket #{ticket_number:04d}",
        description=(
            f"Hello {member.mention}!\n\n"
            "Please describe your issue in as much detail as possible. "
            "A staff member will assist you shortly.\n\n"
            "When you are done, use **Close Ticket** below."
        ),
        color=discord.Color.green(),
    ).set_footer(text=f"Opened by {member} • {category['label']}")


def _register_ticket_channel(channel: discord.TextChannel, user_id: int, category_key: str):
    open_tickets_by_user[user_id] = channel.id
    ticket_channels[channel.id] = {
        "user_id": user_id,
        "category": category_key,
    }


def _unregister_ticket_channel(channel_id: int):
    info = ticket_channels.pop(channel_id, None)
    if info:
        open_tickets_by_user.pop(info["user_id"], None)


def _next_ticket_number(guild_id: int) -> int:
    ticket_counters[guild_id] = ticket_counters.get(guild_id, 0) + 1
    return ticket_counters[guild_id]


def _can_manage_ticket(member: discord.Member, ticket_owner_id: int) -> bool:
    if member.id == ticket_owner_id:
        return True
    if member.guild_permissions.manage_channels:
        return True
    return _member_has_any_role(member, [*STAFF_ROLE_IDS, *SUPPORT_NOTIFY_ROLE_IDS])


async def _create_text_ticket(interaction: discord.Interaction, category_key: str):
    if category_key not in TICKET_CATEGORIES:
        return await interaction.response.send_message("Unknown ticket category.", ephemeral=True)

    if not interaction.guild:
        return await interaction.response.send_message("Tickets only work inside a server.", ephemeral=True)

    member = interaction.user
    if member.id in open_tickets_by_user:
        existing = interaction.guild.get_channel(open_tickets_by_user[member.id])
        if existing:
            return await interaction.response.send_message(
                f"You already have an open ticket: {existing.mention}",
                ephemeral=True,
            )
        open_tickets_by_user.pop(member.id, None)

    await interaction.response.defer(ephemeral=True)

    guild = interaction.guild
    category = _resolve_ticket_category(guild)
    if not category:
        return await interaction.followup.send(
            "❌ Ticket category not found. Check `TICKET_CATEGORY_ID` in bot.py.",
            ephemeral=True,
        )

    existing_channel = _find_open_ticket_channel(guild, member, category, category_key=category_key)
    if existing_channel:
        return await interaction.followup.send(
            f"⚠️ 3andek ticket ma7loul men 9bal hna: {existing_channel.mention}",
            ephemeral=True,
        )

    ticket_number = _next_ticket_number(guild.id)
    category_meta = TICKET_CATEGORIES[category_key]
    channel_name = _ticket_channel_name(member, category_key)

    staff_roles = _get_staff_roles(guild)
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False, read_messages=False),
        member: discord.PermissionOverwrite(
            view_channel=True,
            read_messages=True,
            send_messages=True,
            read_message_history=True,
            attach_files=True,
            embed_links=True,
        ),
    }
    for staff_role in staff_roles:
        overwrites[staff_role] = discord.PermissionOverwrite(
            view_channel=True,
            read_messages=True,
            send_messages=True,
            read_message_history=True,
            attach_files=True,
            embed_links=True,
            manage_messages=True,
        )
    if guild.me:
        overwrites[guild.me] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            manage_channels=True,
            manage_messages=True,
        )

    try:
        ticket_channel = await guild.create_text_channel(
            name=channel_name,
            category=category,
            overwrites=overwrites,
            topic=_ticket_topic(member.id, category_key),
            reason=f"Ticket opened by {member} ({category_key})",
        )
    except discord.Forbidden:
        return await interaction.followup.send(
            "❌ El Bot ma 3andouch permission `Manage Channels`!",
            ephemeral=True,
        )
    except discord.HTTPException as exc:
        return await interaction.followup.send(
            f"Could not create your ticket right now. ({exc.text})",
            ephemeral=True,
        )

    _register_ticket_channel(ticket_channel, member.id, category_key)

    close_view = TicketCloseView(ticket_channel.id)
    bot.add_view(close_view)

    ping_parts = [member.mention, *(role.mention for role in staff_roles)]
    await ticket_channel.send(
        " ".join(ping_parts),
        embed=_build_ticket_welcome_embed(member, category_key, ticket_number=ticket_number),
        view=close_view,
    )

    log_channel = guild.get_channel(TICKET_LOG_CHANNEL_ID)
    if log_channel:
        try:
            role_mentions = " ".join(role.mention for role in staff_roles)
            await log_channel.send(
                f"🔔 {role_mentions} **Ticket jdid** — {member.mention} "
                f"({category_meta['label']}) → {ticket_channel.mention}"
            )
        except discord.HTTPException as exc:
            print(f"Ticket open log failed: {exc}")

    alert = discord.Embed(
        title=f"NEW {category_meta['label'].upper()} TICKET",
        description=(
            f"**User:** {member.mention} (`{member.name}`)\n"
            f"**Category:** {category_meta['emoji']} {category_meta['label']}\n"
            f"**Channel:** {ticket_channel.mention}"
        ),
        color=discord.Color.orange(),
    )
    _notify_staff_in_background(guild, alert)

    await interaction.followup.send(
        f"✅ T7al ticket jdid hna: {ticket_channel.mention}",
        ephemeral=True,
    )


async def _close_text_ticket(
    interaction: discord.Interaction,
    channel: discord.TextChannel,
    *,
    reason: str = "Closed",
):
    info = ticket_channels.get(channel.id) or _parse_ticket_topic(channel.topic)
    if isinstance(info, dict) and "user_id" in info:
        owner_id = info["user_id"]
    elif isinstance(info, dict) and "uid" in info:
        owner_id = info["uid"]
    else:
        owner_id = None

    if owner_id is None:
        return await interaction.response.send_message("This is not an active ticket channel.", ephemeral=True)

    if not _can_manage_ticket(interaction.user, owner_id):
        return await interaction.response.send_message(
            "Only the ticket owner or staff can close this ticket.",
            ephemeral=True,
        )

    await interaction.response.defer(ephemeral=True)
    _unregister_ticket_channel(channel.id)

    closer = interaction.user.display_name
    try:
        await channel.send(
            embed=discord.Embed(
                title="Ticket Closed",
                description=f"Closed by {interaction.user.mention}\n**Reason:** {reason}",
                color=discord.Color.red(),
            )
        )
    except discord.HTTPException as exc:
        print(f"Ticket close notice failed: {exc}")

    # Confirm to the closer BEFORE deleting the channel — an ephemeral followup
    # sent after the channel is gone fails with "Unknown Channel" (10003) and
    # crashes this callback every time (the button looked broken, even though
    # the channel itself got deleted fine).
    try:
        await interaction.followup.send("Ticket closed.", ephemeral=True)
    except discord.HTTPException as exc:
        print(f"Ticket close confirmation failed: {exc}")

    try:
        await channel.delete(reason=f"Ticket closed by {closer}: {reason}")
    except discord.Forbidden:
        print(f"Cannot delete ticket channel {channel.id}: missing Manage Channels permission")
    except discord.HTTPException as exc:
        print(f"Could not delete ticket channel {channel.id}: {exc.text}")


async def _log_ticket_setup(guild: discord.Guild):
    category = _resolve_ticket_category(guild)
    if category:
        print(f"TICKETS ready: category **{category.name}** ({category.id})")
    else:
        print(
            f"TICKETS MISCONFIGURED: category {TICKET_CATEGORY_ID} not found. "
            f"Visible categories: {_list_guild_category_ids(guild)}"
        )


async def _ensure_ticket_panel(guild: discord.Guild):
    channel = _get_ticket_panel_channel(guild)
    if not channel:
        return

    try:
        async for message in channel.history(limit=25):
            if message.author.id != bot.user.id:
                continue
            if not message.embeds:
                continue
            title = message.embeds[0].title or ""
            if title in (TICKET_PANEL_TITLE, "🎟️ Support Ticket"):
                return
    except discord.Forbidden:
        return

    embed = discord.Embed(
        title="🎟️ Support Ticket",
        description=(
            "Choose a category below to open a private ticket.\n"
            "Staff will respond as soon as possible."
        ),
        color=discord.Color.from_rgb(43, 45, 49),
    )
    embed.set_image(url="https://i.imgur.com/07cNK6S.png")
    await channel.send(embed=embed, view=TicketPanelView())


async def _register_existing_ticket_channels(guild: discord.Guild):
    max_number = ticket_counters.get(guild.id, 0)
    for channel in guild.text_channels:
        info = _parse_ticket_topic(channel.topic)
        if not info:
            continue

        ticket_channels[channel.id] = {
            "user_id": info["uid"],
            "category": info["cat"],
        }
        open_tickets_by_user[info["uid"]] = channel.id
        bot.add_view(TicketCloseView(channel.id))

        match = re.search(r"-(\d{4})$", channel.name)
        if match:
            max_number = max(max_number, int(match.group(1)))

    if max_number:
        ticket_counters[guild.id] = max(ticket_counters.get(guild.id, 0), max_number)


# Game roles — replace role_id with real Discord role IDs (Developer mode → copy ID)
# Set role_id to 0 to skip a game until you add the ID.
GAME_EMOJI_FREE_FIRE = discord.PartialEmoji(name="images", id=1557720897815847012)
GAME_EMOJI_RUST = discord.PartialEmoji(name="50406", id=1519076379709145200)
GAME_EMOJI_COD = discord.PartialEmoji(name="50407", id=1519076378195005510)
GAME_EMOJI_BRAWLHALLA = discord.PartialEmoji(name="9133brawlhallagame", id=1557720773295345714)
GAME_EMOJI_CSGO = discord.PartialEmoji(name="50411", id=1519077036306599997)
GAME_EMOJI_FORTNITE = discord.PartialEmoji(name="224588fortnite", id=1557720910637703249)
GAME_EMOJI_VALORANT = discord.PartialEmoji(name="50413", id=1519077791759335504)
GAME_EMOJI_LOL = discord.PartialEmoji(name="50414", id=1519078256836346087)
GAME_EMOJI_MINECRAFT = discord.PartialEmoji(name="50415", id=1519078254689124682)

GAME_ROLES = [
    {"label": "Free Fire", "role_id": 1518285374068232273, "emoji": GAME_EMOJI_FREE_FIRE, "description": "Click to select Free Fire"},
    {"label": "Rust", "role_id": 1518285498903166986, "emoji": GAME_EMOJI_RUST, "description": "Click to select Rust"},
    {"label": "Call of duty", "role_id": 1518285558089121842, "emoji": GAME_EMOJI_COD, "description": "Click to select Call of duty"},
    # GTA V: no custom emoji in the Developer Portal yet — upload one and swap the 🚗 for a PartialEmoji.
    {"label": "GTA V", "role_id": 1518285631657082932, "emoji": "🚗", "description": "Click to select GTA V"},
    {"label": "Brawlhalla", "role_id": 1518286791382274211, "emoji": GAME_EMOJI_BRAWLHALLA, "description": "Click to select Brawlhalla"},
    {"label": "CS GO", "role_id": 1518286667360763914, "emoji": GAME_EMOJI_CSGO, "description": "Click to select CS GO"},
    {"label": "Fortnite", "role_id": 1518286698277240912, "emoji": GAME_EMOJI_FORTNITE, "description": "Click to select Fortnite"},
    {"label": "Valorant", "role_id": 1518270987882201168, "emoji": GAME_EMOJI_VALORANT, "description": "Click to select Valorant"},
    {"label": "League of Legends", "role_id": 1518285800201257031, "emoji": GAME_EMOJI_LOL, "description": "Click to select League of Legends"},
    {"label": "Minecraft", "role_id": 1518285836532056286, "emoji": GAME_EMOJI_MINECRAFT, "description": "Click to select Minecraft"},
]


def _active_game_roles():
    return [g for g in GAME_ROLES if g.get("role_id", 0)]


STATUS_EMOJI_SINGLE = discord.PartialEmoji(name="2654heartbroken", id=1557725372001558578)
STATUS_EMOJI_TAKEN = discord.PartialEmoji(name="516754lovereact", id=1557725355027206155)

# Single-choice role panels (pick one): picking a role removes the others of the same panel.
STATUS_ROLES = [
    {"key": "single", "label": "Single", "role_id": 1557728890841993367, "emoji": STATUS_EMOJI_SINGLE, "description": "Click if you're single"},
    {"key": "taken", "label": "Taken", "role_id": 1557729284326686780, "emoji": STATUS_EMOJI_TAKEN, "description": "Click if you're taken"},
]

AGE_EMOJI = discord.PartialEmoji(name="age", id=1557734834812616824)

AGE_ROLES = [
    {"key": "under_18", "label": "18-", "role_id": 1557733032356479077, "emoji": AGE_EMOJI, "description": "Click if you're under 18"},
    {"key": "18_25", "label": "18-25", "role_id": 1557733251752263811, "emoji": AGE_EMOJI, "description": "Click if you're 18 to 25"},
    {"key": "25_35", "label": "25-35", "role_id": 1557733521722703922, "emoji": AGE_EMOJI, "description": "Click if you're 25 to 35"},
    {"key": "35_plus", "label": "35+", "role_id": 1557733652408959059, "emoji": AGE_EMOJI, "description": "Click if you're 35 or older"},
]


class TransferOwnerSelect(discord.ui.Select):
    def __init__(self, channel, owner_id: int):
        self.channel = channel
        self.owner_id = owner_id
        options = [
            discord.SelectOption(label=member.display_name, value=str(member.id), emoji=PANEL_EMOJI_CROWN)
            for member in channel.members
            if not member.bot and member.id != owner_id
        ]
        if not options:
            options = [
                discord.SelectOption(label="No other members in the room", value="none", disabled=True)
            ]

        super().__init__(
            placeholder="Select the new room owner...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        if self.values[0] == "none":
            return await interaction.response.send_message(
                "There is no one else in the room to transfer ownership to.",
                ephemeral=True,
            )

        if interaction.user.id != owners.get(self.channel.id):
            return await interaction.response.send_message(
                "Only the room owner can transfer ownership.",
                ephemeral=True,
            )

        member_id = int(self.values[0])
        new_owner = interaction.guild.get_member(member_id)
        if not new_owner or not new_owner.voice or new_owner.voice.channel.id != self.channel.id:
            return await interaction.response.send_message(
                "That user is no longer in your room.",
                ephemeral=True,
            )

        await _transfer_room_ownership(
            self.channel,
            new_owner,
            former_owner_id=interaction.user.id,
            transfer_reason="manual",
        )
        await interaction.response.send_message(
            f"Ownership transferred to **{new_owner.display_name}**.",
            ephemeral=True,
        )


class TransferOwnerView(discord.ui.View):
    def __init__(self, channel, owner_id: int):
        super().__init__(timeout=60)
        self.add_item(TransferOwnerSelect(channel, owner_id))


class KickSelect(discord.ui.Select):
    def __init__(self, channel, owner_id: int):
        self.channel = channel
        self.owner_id = owner_id
        options = [
            discord.SelectOption(label=member.display_name, value=str(member.id), emoji="👞")
            for member in channel.members
            if not member.bot and member.id != owner_id
        ]
        if not options:
            options = [
                discord.SelectOption(label="No other members in the room", value="none", disabled=True)
            ]

        super().__init__(
            placeholder="Select who to disconnect...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        if self.values[0] == "none":
            return await interaction.response.send_message(
                "There is no one else in the room to kick.",
                ephemeral=True,
            )

        if interaction.user.id != owners.get(self.channel.id):
            return await interaction.response.send_message(
                "Only the room owner can kick members.",
                ephemeral=True,
            )

        member_id = int(self.values[0])
        target = interaction.guild.get_member(member_id)
        if not target or not target.voice or not target.voice.channel or target.voice.channel.id != self.channel.id:
            return await interaction.response.send_message(
                "That user is no longer in your room.",
                ephemeral=True,
            )

        try:
            await target.move_to(None, reason=f"Kicked from room by {interaction.user}")
        except discord.Forbidden:
            return await interaction.response.send_message(
                "I do not have permission to disconnect that member (check **Move Members**).",
                ephemeral=True,
            )
        except discord.HTTPException as exc:
            return await interaction.response.send_message(
                f"Could not disconnect that member. ({exc.text})",
                ephemeral=True,
            )

        _room_event(self.channel.id, "👢", f"{interaction.user.mention} kicked {target.mention}")
        await interaction.response.send_message(
            f"Disconnected **{target.display_name}** from the room.",
            ephemeral=True,
        )


class KickView(discord.ui.View):
    def __init__(self, channel, owner_id: int):
        super().__init__(timeout=60)
        self.add_item(KickSelect(channel, owner_id))


# Trusted = only allowed to join the voice room (Discord needs view_channel to connect).
# Speaking / chatting stays whatever the member's roles allow.
TRUSTED_OVERWRITE = dict(view_channel=True, connect=True)


class TrustedSelect(discord.ui.UserSelect):
    """Owner picks server members: not trusted yet → trusted, already trusted → removed."""

    def __init__(self, channel):
        self.channel = channel
        super().__init__(
            placeholder="Choose members to trust / untrust...",
            min_values=1,
            max_values=10,
        )

    async def callback(self, interaction: discord.Interaction):
        channel = interaction.guild.get_channel(self.channel.id)
        if not channel:
            return await interaction.response.send_message("Room no longer exists.", ephemeral=True)
        if interaction.user.id != owners.get(channel.id):
            return await interaction.response.send_message(
                "Only the room owner can manage trusted members.", ephemeral=True
            )

        await interaction.response.defer(ephemeral=True)
        trusted = room_trusted.setdefault(channel.id, set())
        added, removed, skipped, failed = [], [], [], []
        for picked in self.values:
            member = picked if isinstance(picked, discord.Member) else interaction.guild.get_member(picked.id)
            if member is None or member.bot or member.id == interaction.user.id:
                skipped.append(getattr(picked, "display_name", str(picked)))
                continue
            # Also count a personal "can connect" overwrite as trusted, so a bot restart
            # (which empties room_trusted) still lets the owner remove people.
            current = channel.overwrites_for(member)
            is_trusted = member.id in trusted or (
                current.connect is True and not current.manage_channels
            )
            try:
                if is_trusted:
                    await channel.set_permissions(
                        member, overwrite=None, reason=f"Untrusted by room owner {interaction.user}"
                    )
                    trusted.discard(member.id)
                    removed.append(member.mention)
                else:
                    await channel.set_permissions(
                        member,
                        reason=f"Trusted by room owner {interaction.user}",
                        **TRUSTED_OVERWRITE,
                    )
                    trusted.add(member.id)
                    added.append(member.mention)
            except discord.HTTPException as exc:
                failed.append(f"{member.mention} ({exc.text or exc.status})")

        if added:
            _room_event(channel.id, "🤝", f"{interaction.user.mention} trusted {', '.join(added)}")
        if removed:
            _room_event(channel.id, "🤝", f"{interaction.user.mention} untrusted {', '.join(removed)}")
        lines = []
        if added:
            lines.append("✅ Trusted (can join even when locked): " + ", ".join(added))
        if removed:
            lines.append("❌ No longer trusted: " + ", ".join(removed))
        if skipped:
            lines.append("⚠️ Skipped (yourself, bots or not in the server): " + ", ".join(skipped))
        if failed:
            lines.append("⚠️ Could not update (check **Manage Channels**): " + ", ".join(failed))
        await interaction.followup.send("\n".join(lines) or "Nothing changed.", ephemeral=True)


class TrustedView(discord.ui.View):
    def __init__(self, channel):
        super().__init__(timeout=120)
        self.add_item(TrustedSelect(channel))


def _trusted_list_text(channel) -> str:
    ids = room_trusted.get(channel.id) or set()
    if not ids:
        return "Nobody is trusted yet."
    return "Trusted now: " + ", ".join(f"<@{mid}>" for mid in sorted(ids))


class RenameModal(discord.ui.Modal, title="Change Room Name"):
    channel_name = discord.ui.TextInput(label="New Room Name", placeholder="Enter channel name...", max_length=30, required=True)

    def __init__(self, channel):
        super().__init__()
        self.channel = channel

    async def on_submit(self, interaction: discord.Interaction):
        fresh = interaction.guild.get_channel(self.channel.id) or self.channel
        # Keep the 🔞 label through a rename instead of silently dropping it —
        # a plain text rename shouldn't undo the owner's 18+ toggle.
        typed = self.channel_name.value.strip()
        if not typed:
            return await interaction.response.send_message("Please enter a room name.", ephemeral=True)

        await interaction.response.defer(ephemeral=True)
        if not _bot_can_rename(fresh):
            return await interaction.followup.send(
                "I cannot rename this room (check **Manage Channels**).",
                ephemeral=True,
            )
        try:
            # Applied at once; if Discord is blocking renames it follows by itself.
            final_name, _applied = await _queue_room_rename(fresh, typed)
        except Exception as exc:
            print(f"Room rename failed for {fresh.id}: {exc}")
            return await interaction.followup.send(f"Could not rename the room: {exc}", ephemeral=True)
        _room_event(fresh.id, "✏️", f"{interaction.user.mention} renamed the room to **{final_name}**")
        await interaction.followup.send(f"Room name set to: **{final_name}**", ephemeral=True)


class ControlPanelView(discord.ui.View):
    def __init__(self, channel_id: int, emojis=None):
        super().__init__(timeout=None)
        self.channel_id = channel_id
        emojis = emojis or PANEL_EMOJI_FALLBACKS

        lock_btn = discord.ui.Button(
            label="Lock",
            style=discord.ButtonStyle.secondary,
            emoji=emojis["lock"],
            custom_id=f"legends:lock:{channel_id}",
            row=0,
        )
        lock_btn.callback = self.lock_button
        self.add_item(lock_btn)

        unlock_btn = discord.ui.Button(
            label="Unlock",
            style=discord.ButtonStyle.secondary,
            emoji=emojis["unlock"],
            custom_id=f"legends:unlock:{channel_id}",
            row=0,
        )
        unlock_btn.callback = self.unlock_button
        self.add_item(unlock_btn)

        rename_btn = discord.ui.Button(
            label="Rename",
            style=discord.ButtonStyle.secondary,
            emoji=emojis["rename"],
            custom_id=f"legends:rename:{channel_id}",
            row=0,
        )
        rename_btn.callback = self.rename_button
        self.add_item(rename_btn)

        kick_btn = discord.ui.Button(
            label="Kick",
            style=discord.ButtonStyle.secondary,
            emoji=emojis["kick"],
            custom_id=f"legends:kick:{channel_id}",
            row=1,
        )
        kick_btn.callback = self.kick_button
        self.add_item(kick_btn)

        transfer_btn = discord.ui.Button(
            label="Transfer",
            style=discord.ButtonStyle.secondary,
            emoji=PANEL_EMOJI_CROWN,
            custom_id=f"legends:transfer:{channel_id}",
            row=1,
        )
        transfer_btn.callback = self.transfer_button
        self.add_item(transfer_btn)

        trusted_btn = discord.ui.Button(
            label="Trusted",
            style=discord.ButtonStyle.secondary,
            emoji="👥",
            custom_id=f"legends:trusted:{channel_id}",
            row=1,
        )
        trusted_btn.callback = self.trusted_button
        self.add_item(trusted_btn)

        level_btn = discord.ui.Button(
            label="Check Level",
            style=discord.ButtonStyle.secondary,
            emoji=emojis["level"],
            custom_id=f"legends:level:{channel_id}",
            row=2,
        )
        level_btn.callback = self.check_level_button
        self.add_item(level_btn)

        nsfw_btn = discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            emoji="🔞",
            custom_id=f"legends:nsfw:{channel_id}",
            row=2,
        )
        nsfw_btn.callback = self.nsfw_button
        self.add_item(nsfw_btn)

    def _get_channel(self, interaction: discord.Interaction):
        return interaction.guild.get_channel(self.channel_id)

    async def lock_button(self, interaction: discord.Interaction):
        channel = self._get_channel(interaction)
        if not channel:
            return await interaction.response.send_message("Room no longer exists.", ephemeral=True)
        if interaction.user.id != owners.get(self.channel_id):
            return await interaction.response.send_message("Only the room creator can use these controls.", ephemeral=True)

        # Answer Discord right away (3 s limit) — locking takes several API calls.
        await interaction.response.defer(ephemeral=True)
        try:
            status_ok = await _set_room_locked(channel, locked=True)
        except discord.HTTPException as exc:
            return await interaction.followup.send(f"Could not lock the room. ({exc.text})", ephemeral=True)
        await interaction.followup.send(
            "Room locked — **@everyone** cannot join. Only **Staff**, the room owner "
            "and **Trusted** members can connect."
            + ("" if status_ok else ROOM_STATUS_HINT),
            ephemeral=True,
        )

    async def unlock_button(self, interaction: discord.Interaction):
        channel = self._get_channel(interaction)
        if not channel:
            return await interaction.response.send_message("Room no longer exists.", ephemeral=True)
        if interaction.user.id != owners.get(self.channel_id):
            return await interaction.response.send_message("Only the room creator can use these controls.", ephemeral=True)

        await interaction.response.defer(ephemeral=True)
        try:
            status_ok = await _set_room_locked(channel, locked=False)
        except discord.HTTPException as exc:
            return await interaction.followup.send(f"Could not unlock the room. ({exc.text})", ephemeral=True)
        await interaction.followup.send(
            "Room unlocked — others can join again." + ("" if status_ok else ROOM_STATUS_HINT),
            ephemeral=True,
        )

    async def rename_button(self, interaction: discord.Interaction):
        channel = self._get_channel(interaction)
        if not channel:
            return await interaction.response.send_message("Room no longer exists.", ephemeral=True)
        if interaction.user.id != owners.get(self.channel_id):
            return await interaction.response.send_message("Only the room creator can use these controls.", ephemeral=True)
        await interaction.response.send_modal(RenameModal(channel))

    async def kick_button(self, interaction: discord.Interaction):
        channel = self._get_channel(interaction)
        if not channel:
            return await interaction.response.send_message("Room no longer exists.", ephemeral=True)
        if interaction.user.id != owners.get(self.channel_id):
            return await interaction.response.send_message("Only the room creator can use these controls.", ephemeral=True)
        await interaction.response.send_message(
            "Choose who to disconnect:", view=KickView(channel, interaction.user.id), ephemeral=True
        )

    async def transfer_button(self, interaction: discord.Interaction):
        channel = self._get_channel(interaction)
        if not channel:
            return await interaction.response.send_message("Room no longer exists.", ephemeral=True)
        if interaction.user.id != owners.get(self.channel_id):
            return await interaction.response.send_message(
                "Only the room owner can use these controls.",
                ephemeral=True,
            )

        others = [m for m in channel.members if not m.bot and m.id != interaction.user.id]
        if not others:
            return await interaction.response.send_message(
                "There is no one else in the room to transfer ownership to.",
                ephemeral=True,
            )

        await interaction.response.send_message(
            "Choose who gets ownership:",
            view=TransferOwnerView(channel, interaction.user.id),
            ephemeral=True,
        )

    async def trusted_button(self, interaction: discord.Interaction):
        channel = self._get_channel(interaction)
        if not channel:
            return await interaction.response.send_message("Room no longer exists.", ephemeral=True)
        if interaction.user.id != owners.get(self.channel_id):
            return await interaction.response.send_message(
                "Only the room owner can use these controls.", ephemeral=True
            )
        await interaction.response.send_message(
            "Pick members to **trust** — they can join your room even when it is locked.\n"
            "Pick someone already trusted to **remove** them.\n"
            + _trusted_list_text(channel),
            view=TrustedView(channel),
            ephemeral=True,
        )

    async def check_level_button(self, interaction: discord.Interaction):
        embed = _format_level_embed(interaction.user)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    async def nsfw_button(self, interaction: discord.Interaction):
        channel = self._get_channel(interaction)
        if not channel:
            return await interaction.response.send_message("Room no longer exists.", ephemeral=True)
        if interaction.user.id != owners.get(self.channel_id):
            return await interaction.response.send_message("Only the room creator can use these controls.", ephemeral=True)

        await interaction.response.defer(ephemeral=True)

        if not _bot_can_rename(channel):
            return await interaction.followup.send(
                "I cannot rename this room (check **Manage Channels**).",
                ephemeral=True,
            )
        try:
            enabled, new_name = _toggle_room_nsfw_label(channel)
        except Exception as exc:
            print(f"NSFW toggle failed for {self.channel_id}: {exc}")
            return await interaction.followup.send(f"Could not update room: {exc}", ephemeral=True)

        if enabled:
            msg = f"🔞 **18+** label added — room name: **{new_name}**"
        else:
            msg = f"🔞 **18+** label removed — room name: **{new_name}**"
        await interaction.followup.send(msg, ephemeral=True)




class GameRoleSelect(discord.ui.Select):
    def __init__(self):
        active = _active_game_roles()
        if not active:
            options = [
                discord.SelectOption(
                    label="No roles configured",
                    value="none",
                    description="Admin: set role_id in GAME_ROLES",
                    emoji="⚠️",
                )
            ]
            super().__init__(
                placeholder="Select your roles",
                min_values=0,
                max_values=1,
                options=options,
                custom_id="legends_game_role_picker",
                disabled=True,
            )
            return

        options = [
            discord.SelectOption(
                label=g["label"],
                value=str(g["role_id"]),
                description=g.get("description", f"Get the {g['label']} role"),
                emoji=g.get("emoji"),
            )
            for g in active[:25]
        ]
        super().__init__(
            placeholder="Select your roles",
            min_values=0,
            max_values=len(options),
            options=options,
            custom_id="legends_game_role_picker",
        )

    async def callback(self, interaction: discord.Interaction):
        if self.values == ["none"]:
            return await interaction.response.send_message("Roles not configured yet.", ephemeral=True)

        await interaction.response.defer(ephemeral=True)

        member = interaction.user
        guild = interaction.guild
        all_game_ids = {g["role_id"] for g in _active_game_roles()}
        selected_ids = {int(v) for v in self.values}

        game_roles = {
            role for rid in all_game_ids if (role := guild.get_role(rid)) is not None
        }
        new_roles = [role for role in member.roles if role not in game_roles]
        for rid in selected_ids:
            role = guild.get_role(rid)
            if role:
                new_roles.append(role)

        try:
            await member.edit(roles=new_roles, reason="Game role picker")
        except discord.Forbidden:
            return await interaction.followup.send(
                "I cannot assign these roles. Move my bot role **above** the game roles.",
                ephemeral=True,
            )
        except discord.HTTPException as exc:
            return await interaction.followup.send(
                f"Could not update roles right now. Try again in a moment. ({exc.text})",
                ephemeral=True,
            )

        if selected_ids:
            names = ", ".join(f"**{guild.get_role(rid).name}**" for rid in selected_ids if guild.get_role(rid))
            msg = f"Roles updated: {names}"
        else:
            msg = "All game roles removed."

        await interaction.followup.send(msg, ephemeral=True)


class GiveawayView(discord.ui.View):
    def __init__(self, timeout=None):
        super().__init__(timeout=timeout)
        self.participants = set()
        self.kicked_users = set()

    @discord.ui.button(label="🎉 Join Giveaway", style=discord.ButtonStyle.primary, custom_id="giveaway_join")
    async def join_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id in self.kicked_users:
            await interaction.response.send_message(
                "❌ Ma tnajemch tcharrek fi hal giveaway, rak tna7it menha!",
                ephemeral=True,
            )
            return

        if interaction.user.id in self.participants:
            await interaction.response.send_message("Enti m9ayed deja fi hal giveaway!", ephemeral=True)
        else:
            self.participants.add(interaction.user.id)
            await interaction.response.send_message(
                "✅ Rak 9ayedt m3ana fil giveaway! Bonne chance! 🎉",
                ephemeral=True,
            )

    @discord.ui.button(label="👀 Chkoun Charek", style=discord.ButtonStyle.secondary, custom_id="giveaway_list")
    async def list_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if len(self.participants) == 0:
            await interaction.response.send_message("😢 Mezel 7ad ma charek fi hal giveaway!", ephemeral=True)
        else:
            participants_list = ", ".join(f"<@{p}>" for p in self.participants)
            await interaction.response.send_message(
                f"👥 **Eli charkou lkol ({len(self.participants)}):**\n{participants_list}",
                ephemeral=True,
            )


class GameRolePickerView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(GameRoleSelect())


class SingleChoiceRoleSelect(discord.ui.Select):
    """Menu where only one role of `role_defs` can be held: picking one removes the others."""

    def __init__(self, role_defs, placeholder: str, custom_id: str, noun: str):
        self.role_defs = role_defs
        self.noun = noun
        options = [
            discord.SelectOption(
                label=r["label"],
                value=r["key"],
                description=r["description"],
                emoji=r["emoji"],
            )
            for r in role_defs
        ]
        super().__init__(
            placeholder=placeholder,
            min_values=0,
            max_values=1,
            options=options,
            custom_id=custom_id,
        )

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)

        member = interaction.user
        guild = interaction.guild
        roles_by_key = {r["key"]: guild.get_role(r["role_id"]) for r in self.role_defs}

        selected = self.values[0] if self.values else None
        chosen = roles_by_key.get(selected)
        if selected and chosen is None:
            return await interaction.followup.send(
                f"This {self.noun} role doesn't exist yet. Ask an admin to create it.",
                ephemeral=True,
            )

        to_remove = [r for key, r in roles_by_key.items() if r and key != selected and r in member.roles]
        to_add = [chosen] if chosen and chosen not in member.roles else []

        try:
            if to_remove:
                await member.remove_roles(*to_remove, reason=f"{self.noun} role picker")
            if to_add:
                await member.add_roles(*to_add, reason=f"{self.noun} role picker")
        except discord.Forbidden:
            return await interaction.followup.send(
                f"I cannot assign these roles. Move my bot role **above** the {self.noun} roles.",
                ephemeral=True,
            )
        except discord.HTTPException as exc:
            return await interaction.followup.send(
                f"Could not update your {self.noun} right now. Try again in a moment. ({exc.text})",
                ephemeral=True,
            )

        if chosen:
            msg = f"{self.noun.capitalize()} updated: **{chosen.name}**"
        else:
            msg = f"{self.noun.capitalize()} removed."
        await interaction.followup.send(msg, ephemeral=True)


class StatusRolePickerView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(
            SingleChoiceRoleSelect(STATUS_ROLES, "Select your status", "legends_status_role_picker", "status")
        )


class AgeRolePickerView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(
            SingleChoiceRoleSelect(AGE_ROLES, "Select your age", "legends_age_role_picker", "age")
        )


class TicketOpenButton(discord.ui.Button):
    def __init__(self, category_key: str, category: dict):
        super().__init__(
            label=category["label"],
            emoji=category.get("emoji"),
            style=category.get("button_style", discord.ButtonStyle.secondary),
            custom_id=f"legends_ticket_open:{category_key}",
        )
        self.category_key = category_key

    async def callback(self, interaction: discord.Interaction):
        await _create_text_ticket(interaction, self.category_key)


class TicketPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        for key, category in TICKET_CATEGORIES.items():
            self.add_item(TicketOpenButton(key, category))


class TicketCloseView(discord.ui.View):
    def __init__(self, channel_id: int):
        super().__init__(timeout=None)
        self.channel_id = channel_id
        close_btn = discord.ui.Button(
            label="Close Ticket",
            emoji="🔒",
            style=discord.ButtonStyle.danger,
            custom_id=f"legends_ticket_close:{channel_id}",
        )
        close_btn.callback = self.close_button
        self.add_item(close_btn)

    async def close_button(self, interaction: discord.Interaction):
        channel = interaction.guild.get_channel(self.channel_id) if interaction.guild else None
        if not isinstance(channel, discord.TextChannel):
            return await interaction.response.send_message(
                "This ticket channel no longer exists.",
                ephemeral=True,
            )
        await _close_text_ticket(interaction, channel, reason="Closed from panel")


_JOIN_TO_CREATE_HUB_IDS = frozenset(JOIN_TO_CREATE_CHANNELS.keys())


_LOUNGE_NAME_EMOJIS = tuple(dict.fromkeys([*LOUNGE_ROOM_EMOJIS, *ROOM_EMOJIS]))


def _temp_room_kind_from_name(channel_name: str) -> str | None:
    name = _strip_nsfw_room_prefix(channel_name)
    if any(name.startswith(f"{emoji}|") for emoji in _LOUNGE_NAME_EMOJIS) and name.endswith(LOUNGE_ROOM_SUFFIXES):
        return "lounge"
    if name.endswith("'s Lounge"):
        return "lounge"
    if name.startswith("Support | "):
        return "support"
    if name.startswith("Verify | "):
        return "verification"
    return None


def _temp_room_kind_from_channel(channel) -> str | None:
    """Kind of a bot-made temp room, from its name (and, for new-style lounge names, its owner)."""
    kind = _temp_room_kind_from_name(channel.name)
    if kind is not None:
        return kind
    # New lounge rooms are just '<emoji>|Name' (no ✓/✘). That name alone is not enough to trust:
    # require the owner overwrite too (a member with Manage Channels) — a permanent channel never has one.
    name = _strip_nsfw_room_prefix(channel.name)
    if any(name.startswith(f"{emoji}|") for emoji in _LOUNGE_NAME_EMOJIS) and any(
        isinstance(target, discord.Member) and not target.bot and overwrite.manage_channels
        for target, overwrite in channel.overwrites.items()
    ):
        return "lounge"
    return None


def _is_tracked_temp_room(channel_id: int) -> bool:
    return channel_id in owners or channel_id in room_kinds


def _clear_temp_room_tracking(channel_id: int):
    _cancel_owner_transfer(channel_id)
    _clear_voice_panel_state(channel_id)
    owners.pop(channel_id, None)
    room_kinds.pop(channel_id, None)
    room_nsfw_enabled.pop(channel_id, None)
    locked_rooms.discard(channel_id)
    room_trusted.pop(channel_id, None)
    if room_emojis.pop(channel_id, None) is not None:
        _save_voice_emoji_state()
    sync_task = _room_name_sync_tasks.pop(channel_id, None)
    if sync_task is not None and not sync_task.done():
        sync_task.cancel()
    _room_name_pending.pop(channel_id, None)
    _room_name_edit_times.pop(channel_id, None)
    _room_name_blocked_until.pop(channel_id, None)
    _room_name_own_edits.pop(channel_id, None)


def _infer_room_owner(channel: discord.VoiceChannel) -> discord.Member | None:
    for target, overwrite in channel.overwrites.items():
        if isinstance(target, discord.Member) and not target.bot and overwrite.manage_channels:
            return target
    humans = [m for m in channel.members if not m.bot]
    return humans[0] if humans else None


async def _delete_temp_voice_channel(channel: discord.VoiceChannel, *, reason: str):
    channel_id = channel.id
    text_id = room_text_channels.pop(channel_id, None)
    _clear_temp_room_tracking(channel_id)
    try:
        await channel.delete(reason=reason)
    except discord.HTTPException as exc:
        print(f"Failed to delete temp room {channel.name}: {exc.text}")
    text_channel = channel.guild.get_channel(text_id) if text_id else None
    if text_channel is not None:
        try:
            await text_channel.delete(reason="Its voice room was deleted")
        except discord.HTTPException as exc:
            print(f"Failed to delete the text channel of room {channel.name}: {exc.text}")


async def _purge_empty_temp_rooms(guild, *, reason: str = "Empty temp voice room cleanup"):
    """Delete empty bot-managed temp voice rooms."""
    skip_ids = _JOIN_TO_CREATE_HUB_IDS | {BOT_VOICE_CHANNEL_ID}
    deleted_ids = set()

    for channel_id in set(owners) | set(room_kinds):
        if channel_id in skip_ids:
            continue
        channel = guild.get_channel(channel_id)
        if channel is None:
            _clear_temp_room_tracking(channel_id)
            continue
        if len(channel.members) == 0:
            await _delete_temp_voice_channel(channel, reason=reason)
            deleted_ids.add(channel_id)
            print(f"Deleted empty tracked temp room: {channel.name}")

    scanned_categories = set()
    for hub_id in _JOIN_TO_CREATE_HUB_IDS:
        hub = guild.get_channel(hub_id)
        if not hub or not hub.category:
            continue
        category = hub.category
        if category.id in scanned_categories:
            continue
        scanned_categories.add(category.id)

        for voice_channel in category.voice_channels:
            if voice_channel.id in skip_ids or voice_channel.id in deleted_ids:
                continue

            kind = _temp_room_kind_from_channel(voice_channel)
            if kind is None:
                continue

            if len(voice_channel.members) == 0:
                await _delete_temp_voice_channel(voice_channel, reason=reason)
                print(f"Deleted empty temp room: {voice_channel.name}")


async def _cleanup_and_register_temp_rooms(guild):
    """On startup: delete empty temp voice rooms; re-track occupied ones."""
    await _purge_empty_temp_rooms(
        guild,
        reason="Empty temp voice room cleanup after bot restart",
    )

    skip_ids = _JOIN_TO_CREATE_HUB_IDS | {BOT_VOICE_CHANNEL_ID}
    scanned_categories = set()

    for hub_id in _JOIN_TO_CREATE_HUB_IDS:
        hub = guild.get_channel(hub_id)
        if not hub or not hub.category:
            continue
        category = hub.category
        if category.id in scanned_categories:
            continue
        scanned_categories.add(category.id)

        for voice_channel in category.voice_channels:
            if voice_channel.id in skip_ids:
                continue

            kind = _temp_room_kind_from_channel(voice_channel)
            if kind is None:
                continue

            if len(voice_channel.members) == 0:
                continue

            owner = _infer_room_owner(voice_channel)
            if owner:
                owners[voice_channel.id] = owner.id
            room_kinds[voice_channel.id] = kind
            room_nsfw_enabled[voice_channel.id] = voice_channel.name.startswith(NSFW_ROOM_NAME_PREFIX)
            room_join_started[voice_channel.id] = {m.id: time.time() for m in voice_channel.members if not m.bot}
            # The panel buttons only work while their view is registered with the bot. That happens
            # when a room is created, so after every restart/redeploy the panels of rooms that already
            # exist were dead ("This interaction failed") — register them again.
            try:
                bot.add_view(ControlPanelView(voice_channel.id, emojis=_get_panel_emojis(guild)))
            except Exception as exc:
                print(f"Could not re-register the control panel of {voice_channel.name}: {exc}")
            if kind == "lounge":
                # Restore the lock state after a restart from the permissions and show it in the status.
                locked = _room_locked_now(voice_channel, guild)
                if locked:
                    locked_rooms.add(voice_channel.id)
                asyncio.create_task(_set_room_status(voice_channel, locked=locked))
                # Rooms made before the status existed still end with ✓/✘: drop it (one rename).
                plain_name = _strip_legacy_room_mark(voice_channel.name)
                if plain_name != voice_channel.name.rstrip():
                    _room_name_pending[voice_channel.id] = plain_name
                    _schedule_room_name_sync(voice_channel.id)
                # The room emoji and who wears it are not saved anywhere that survives a
                # redeploy — read them back from the room name and the members' nicknames.
                room_emoji = room_emojis.get(voice_channel.id) or _room_emoji_from_name(voice_channel.name)
                if room_emoji:
                    if room_emojis.get(voice_channel.id) != room_emoji:
                        room_emojis[voice_channel.id] = room_emoji
                        _save_voice_emoji_state()
                    _adopt_wrapped_nicks(voice_channel, room_emoji)
            print(
                f"Re-registered temp room: {voice_channel.name} "
                f"(kind={kind}, owner={owner.display_name if owner else 'unknown'})"
            )


class DummyVoiceClient(discord.VoiceProtocol):
    def __init__(self, client, channel):
        self.client = client
        self.channel = channel
        self._connected = False

    async def connect(self, *, timeout: float, reconnect: bool, self_deaf: bool = True, self_mute: bool = True) -> None:
        await self.channel.guild.change_voice_state(channel=self.channel, self_deaf=self_deaf, self_mute=self_mute)
        self._connected = True

    async def disconnect(self, *, force: bool = False) -> None:
        await self.channel.guild.change_voice_state(channel=None)
        self._connected = False
        try:
            key_id, _ = self.channel._get_voice_client_key()
            self.client._connection._remove_voice_client(key_id)
        except Exception:
            pass

    async def on_voice_state_update(self, data):
        pass

    async def on_voice_server_update(self, data):
        pass

    def is_connected(self):
        return self._connected

    def is_playing(self):
        return False

    def stop(self):
        pass


def _load_warnings() -> None:
    global user_warnings
    if not os.path.exists(WARNINGS_FILE):
        user_warnings = {}
        return
    try:
        with open(WARNINGS_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        user_warnings = {int(k): int(v) for k, v in raw.items()}
        print(f"Loaded {len(user_warnings)} warning records.")
    except Exception as e:
        print(f"Could not load warnings database: {e}")
        user_warnings = {}


def _save_warnings() -> bool:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(WARNINGS_FILE, "w", encoding="utf-8") as f:
            json.dump({str(k): v for k, v in user_warnings.items()}, f, ensure_ascii=False, indent=2)
        return True
    except Exception as e:
        print(f"Warnings save failed: {e}")
        return False


def _warnings_payload_bytes() -> bytes:
    payload = {str(k): v for k, v in user_warnings.items()}
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")


def _get_warnings_backup_channel():
    channel = bot.get_channel(WARNINGS_BACKUP_CHANNEL_ID)
    if channel is not None:
        return channel
    for guild in bot.guilds:
        channel = guild.get_channel(WARNINGS_BACKUP_CHANNEL_ID)
        if channel is not None:
            return channel
    return None


async def _prune_old_warnings_backups(channel, *, keep: int = WARNINGS_BACKUP_KEEP) -> None:
    backups = []
    try:
        async for message in channel.history(limit=40):
            if message.author.id != bot.user.id:
                continue
            if WARNINGS_BACKUP_MARKER not in (message.content or ""):
                continue
            backups.append(message)
    except discord.HTTPException as exc:
        print(f"Warnings backup prune scan failed: {exc}")
        return

    for old in backups[keep:]:
        try:
            await old.delete()
        except discord.HTTPException:
            pass


async def _post_warnings_backup(*, reason: str = "hourly") -> bool:
    channel = _get_warnings_backup_channel()
    if channel is None:
        print(f"Warnings backup skipped: channel {WARNINGS_BACKUP_CHANNEL_ID} not found.")
        return False

    _save_warnings()
    data = _warnings_payload_bytes()
    file = discord.File(io.BytesIO(data), filename=WARNINGS_BACKUP_FILENAME)
    try:
        await channel.send(
            content=(
                f"{WARNINGS_BACKUP_MARKER} | records={len(user_warnings)} | "
                f"reason={reason} | <t:{int(time.time())}:f>"
            ),
            file=file,
        )
    except discord.HTTPException as exc:
        print(f"Warnings backup post failed: {exc}")
        return False

    await _prune_old_warnings_backups(channel)
    print(f"Warnings backup posted ({reason}): {len(user_warnings)} records.")
    return True


async def _restore_warnings_from_discord() -> bool:
    """Load newest warnings JSON backup from the backup channel (Render-safe)."""
    channel = _get_warnings_backup_channel()
    if channel is None:
        print(f"No warnings backup channel ({WARNINGS_BACKUP_CHANNEL_ID}).")
        return False

    global user_warnings
    try:
        async for message in channel.history(limit=50):
            if message.author.id != bot.user.id:
                continue
            if WARNINGS_BACKUP_MARKER not in (message.content or ""):
                continue
            for attachment in message.attachments:
                name = (attachment.filename or "").lower()
                if name != WARNINGS_BACKUP_FILENAME and not name.endswith(".json"):
                    continue
                try:
                    raw_bytes = await attachment.read()
                    raw = json.loads(raw_bytes.decode("utf-8"))
                    if not isinstance(raw, dict):
                        continue
                    user_warnings = {int(k): int(v) for k, v in raw.items()}
                    _save_warnings()
                    print(
                        f"Restored {len(user_warnings)} warning records from Discord backup "
                        f"(message {message.id})."
                    )
                    return True
                except Exception as exc:
                    print(f"Failed reading warnings backup attachment: {exc}")
                    continue
    except discord.HTTPException as exc:
        print(f"Warnings backup restore failed: {exc}")
        return False

    print("No Discord warnings backup found.")
    return False


def _build_level_thresholds() -> list[int]:
    """Cumulative voice minutes needed for each level (index = level).

    Levels 1..LEVEL_EASY_CAP follow the old curve (level N costs 5*N min).
    Past the cap, the cost of level N is
        LEVEL_MINUTES_BASE*(cap+1) + k*(N-cap)**LEVEL_HARD_EXPONENT
    with k solved so that level 100 lands exactly on LEVEL_100_TARGET_HOURS.
    """
    cap = LEVEL_EASY_CAP
    hard_base = LEVEL_MINUTES_BASE * (cap + 1)
    easy_total = LEVEL_MINUTES_BASE * cap * (cap + 1) / 2
    hard_levels = 100 - cap
    weight_sum = sum(m ** LEVEL_HARD_EXPONENT for m in range(1, hard_levels + 1))
    budget = LEVEL_100_TARGET_HOURS * 60 - easy_total - hard_levels * hard_base
    k = max(0.0, budget / weight_sum)

    thresholds = [0]
    total = 0.0
    for n in range(1, MAX_VOICE_LEVEL + 1):
        if n <= cap:
            total += LEVEL_MINUTES_BASE * n
        else:
            total += hard_base + k * (n - cap) ** LEVEL_HARD_EXPONENT
        thresholds.append(round(total))
    return thresholds


LEVEL_THRESHOLDS = _build_level_thresholds()


def _voice_minutes_for_level(level: int) -> int:
    return LEVEL_THRESHOLDS[max(0, min(level, MAX_VOICE_LEVEL))]


def _level_from_voice_minutes(minutes: int) -> int:
    if minutes <= 0:
        return 0
    return min(bisect.bisect_right(LEVEL_THRESHOLDS, minutes) - 1, MAX_VOICE_LEVEL)


def _normalize_user_level_data(raw: dict) -> dict:
    if "voice_minutes" in raw:
        minutes = int(raw["voice_minutes"])
    else:
        minutes = int(raw.get("xp", 0)) // 10
    return {
        "voice_minutes": minutes,
        "level": _level_from_voice_minutes(minutes),
    }


def _get_user_level_data(user_id: int) -> dict:
    data = user_levels.get(user_id)
    if not data:
        return {"voice_minutes": 0, "level": 0}
    return _normalize_user_level_data(data)


def _minutes_until_next_level(minutes: int, level: int) -> int | None:
    if level >= MAX_VOICE_LEVEL:
        return None
    return max(0, _voice_minutes_for_level(level + 1) - minutes)


def _apply_levels_raw(raw: dict) -> int:
    global user_levels
    user_levels = {int(k): _normalize_user_level_data(v) for k, v in raw.items()}
    return len(user_levels)


def _load_levels_database() -> None:
    global user_levels
    if LEGACY_LEVELS_DB_FILE.is_file() and not LEVELS_DB_FILE.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        LEGACY_LEVELS_DB_FILE.replace(LEVELS_DB_FILE)

    if not LEVELS_DB_FILE.is_file():
        user_levels = {}
        return

    try:
        with open(LEVELS_DB_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        count = _apply_levels_raw(raw)
        print(f"Loaded {count} voice level records from local file.")
    except Exception as exc:
        print(f"Could not load levels database: {exc}")
        user_levels = {}


def _save_levels_database() -> bool:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(LEVELS_DB_FILE, "w", encoding="utf-8") as f:
            json.dump(
                {str(k): _normalize_user_level_data(v) for k, v in user_levels.items()},
                f,
                ensure_ascii=False,
                indent=2,
            )
        return True
    except Exception as exc:
        print(f"Levels save failed: {exc}")
        return False


def _levels_payload_bytes() -> bytes:
    payload = {
        str(k): _normalize_user_level_data(v) for k, v in user_levels.items()
    }
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")


def _get_levels_backup_channel():
    channel = bot.get_channel(LEVELS_BACKUP_CHANNEL_ID)
    if channel is not None:
        return channel
    for guild in bot.guilds:
        channel = guild.get_channel(LEVELS_BACKUP_CHANNEL_ID)
        if channel is not None:
            return channel
    return None


async def _prune_old_levels_backups(channel, *, keep: int = LEVELS_BACKUP_KEEP) -> None:
    backups = []
    try:
        async for message in channel.history(limit=40):
            if message.author.id != bot.user.id:
                continue
            if LEVELS_BACKUP_MARKER not in (message.content or ""):
                continue
            backups.append(message)
    except discord.HTTPException as exc:
        print(f"Levels backup prune scan failed: {exc}")
        return

    for old in backups[keep:]:
        try:
            await old.delete()
        except discord.HTTPException:
            pass


async def _post_levels_backup(*, reason: str = "hourly") -> bool:
    channel = _get_levels_backup_channel()
    if channel is None:
        print(f"Levels backup skipped: channel {LEVELS_BACKUP_CHANNEL_ID} not found.")
        return False

    _save_levels_database()
    data = _levels_payload_bytes()
    file = discord.File(io.BytesIO(data), filename=LEVELS_BACKUP_FILENAME)
    try:
        await channel.send(
            content=(
                f"{LEVELS_BACKUP_MARKER} | records={len(user_levels)} | "
                f"reason={reason} | <t:{int(time.time())}:f>"
            ),
            file=file,
        )
    except discord.HTTPException as exc:
        print(f"Levels backup post failed: {exc}")
        return False

    await _prune_old_levels_backups(channel)
    print(f"Levels backup posted ({reason}): {len(user_levels)} records.")
    return True


async def _restore_levels_from_discord() -> bool:
    """Load newest levels JSON backup from the backup channel (Render-safe)."""
    channel = _get_levels_backup_channel()
    if channel is None:
        print(f"No levels backup channel ({LEVELS_BACKUP_CHANNEL_ID}).")
        return False

    try:
        async for message in channel.history(limit=50):
            if message.author.id != bot.user.id:
                continue
            if LEVELS_BACKUP_MARKER not in (message.content or ""):
                continue
            for attachment in message.attachments:
                name = (attachment.filename or "").lower()
                if name != LEVELS_BACKUP_FILENAME and not name.endswith(".json"):
                    continue
                try:
                    raw_bytes = await attachment.read()
                    raw = json.loads(raw_bytes.decode("utf-8"))
                    if not isinstance(raw, dict):
                        continue
                    count = _apply_levels_raw(raw)
                    _save_levels_database()
                    print(
                        f"Restored {count} voice level records from Discord backup "
                        f"(message {message.id})."
                    )
                    return True
                except Exception as exc:
                    print(f"Failed reading levels backup attachment: {exc}")
                    continue
    except discord.HTTPException as exc:
        print(f"Levels backup restore failed: {exc}")
        return False

    print("No Discord levels backup found.")
    return False


def _active_level_role_milestones() -> list[tuple[int, int]]:
    return sorted([(lvl, rid) for lvl, rid in LEVEL_ROLE_MILESTONES.items() if rid > 0])


def _format_minutes_short(minutes: int) -> str:
    minutes = max(0, int(minutes))
    days, rest = divmod(minutes, 1440)
    hours, mins = divmod(rest, 60)
    if days:
        return f"{days}d {hours}h" if hours else f"{days}d"
    if hours:
        return f"{hours}h {mins}m" if mins else f"{hours}h"
    return f"{mins}m"


def _level_card_texts(member: discord.Member, level: int) -> tuple[str, str]:
    """(CURRENT RANK, NEXT MILESTONE) lines for the level-up card."""
    milestones = _active_level_role_milestones()
    rank = "Unranked"
    for lvl, rid in milestones:
        if level >= lvl:
            role = member.guild.get_role(rid)
            rank = role.name if role else f"Level {lvl}"

    upcoming = [(lvl, rid) for lvl, rid in milestones if lvl > level]
    if not upcoming:
        return rank, "Max rank reached"
    next_lvl, next_rid = upcoming[0]
    role = member.guild.get_role(next_rid)
    minutes = max(user_levels.get(member.id, {}).get("voice_minutes", 0), _voice_minutes_for_level(level))
    left = _voice_minutes_for_level(next_lvl) - minutes
    label = f"Level {next_lvl}" + (f" · {role.name}" if role else "")
    return rank, f"{label} ({_format_minutes_short(left)} left)"


async def _build_level_up_file(member: discord.Member, old_level: int, new_level: int) -> discord.File:
    """Animated Soul Society GIF; falls back to the old PNG card if the GIF fails."""
    try:
        rank, milestone = _level_card_texts(member, new_level)
        buffer = await build_level_up_gif(member, old_level, new_level, rank, milestone)
        return discord.File(buffer, filename="level_up.gif")
    except Exception as exc:
        print(f"Level-up GIF failed for {member.id}, using PNG card: {exc}")
        buffer = await build_level_up_card(member, old_level, new_level)
        return discord.File(buffer, filename="level_up.png")


def _level_role_ids_for_level(level: int) -> list[int]:
    return [rid for lvl, rid in _active_level_role_milestones() if level >= lvl]


def _level_milestones_crossed(old_level: int, new_level: int) -> list[tuple[int, int]]:
    return [
        (lvl, rid)
        for lvl, rid in _active_level_role_milestones()
        if old_level < lvl <= new_level
    ]


async def _apply_level_role_rewards(
    member: discord.Member,
    old_level: int,
    new_level: int,
) -> list[discord.Role]:
    granted: list[discord.Role] = []
    for milestone_level, role_id in _level_milestones_crossed(old_level, new_level):
        role = member.guild.get_role(role_id)
        if role is None:
            print(f"Level role missing: milestone {milestone_level} → role {role_id}")
            continue
        if role in member.roles:
            continue
        try:
            await member.add_roles(role, reason=f"Reached voice level {milestone_level}")
            granted.append(role)
        except discord.Forbidden:
            print(
                f"Cannot assign level role {role.name} ({role_id}) to {member.id} "
                "(move bot role above level roles)."
            )
        except discord.HTTPException as exc:
            print(f"Level role assign failed for {member.id}: {exc.text}")
    return granted


async def _sync_member_level_roles(member: discord.Member, level: int) -> list[discord.Role]:
    """Ensure member has every milestone role they qualify for."""
    target_ids = set(_level_role_ids_for_level(level))
    all_level_role_ids = {rid for _, rid in _active_level_role_milestones()}
    to_add = [
        member.guild.get_role(rid)
        for rid in target_ids
        if member.guild.get_role(rid) and member.guild.get_role(rid) not in member.roles
    ]
    if not to_add:
        return []
    try:
        await member.add_roles(*to_add, reason=f"Sync voice level {level} milestone roles")
        return to_add
    except discord.Forbidden:
        print(f"Cannot sync level roles for {member.id} (check bot role hierarchy).")
        return []
    except discord.HTTPException as exc:
        print(f"Level role sync failed for {member.id}: {exc.text}")
        return []


def _format_level_embed(target: discord.Member) -> discord.Embed:
    data = _get_user_level_data(target.id)
    minutes = data["voice_minutes"]
    level = data["level"]
    remaining = _minutes_until_next_level(minutes, level)
    if remaining is None:
        progress = "Max level reached."
    else:
        progress = f"**{remaining}** min until level **{level + 1}**."

    hours = minutes // 60
    mins = minutes % 60
    time_text = f"{hours}h {mins}m" if hours else f"{mins}m"

    return discord.Embed(
        title=f"Voice Level — {target.display_name}",
        description=(
            f"**Level:** `{level}`\n"
            f"**Voice time:** `{time_text}` (`{minutes}` min)\n"
            f"{progress}"
        ),
        color=discord.Color.gold(),
    )


def _get_warning_count(user_id: int) -> int:
    return user_warnings.get(user_id, 0)


def _add_warning(user_id: int) -> int:
    count = user_warnings.get(user_id, 0) + 1
    user_warnings[user_id] = count
    _save_warnings()
    return count


def _clear_warnings(user_id: int) -> None:
    if user_id in user_warnings:
        del user_warnings[user_id]
        _save_warnings()


def _remove_warning(user_id: int) -> int:
    count = user_warnings.get(user_id, 0)
    if count <= 1:
        user_warnings.pop(user_id, None)
    else:
        user_warnings[user_id] = count - 1
    _save_warnings()
    return user_warnings.get(user_id, 0)


async def _safe_add_roles(member: discord.Member, role_ids, *, reason: str) -> None:
    roles = [role for role_id in role_ids if (role := member.guild.get_role(role_id))]
    roles = [role for role in roles if role not in member.roles]
    if not roles:
        return
    await member.add_roles(*roles, reason=reason)


async def _safe_remove_roles(member: discord.Member, role_ids, *, reason: str) -> None:
    roles = [role for role_id in role_ids if (role := member.guild.get_role(role_id))]
    roles = [role for role in roles if role in member.roles]
    if not roles:
        return
    await member.remove_roles(*roles, reason=reason)


def _is_chat_muted(member: discord.Member) -> bool:
    chat_mute_role = member.guild.get_role(CHAT_MUTE_ROLE_ID)
    if chat_mute_role and chat_mute_role in member.roles:
        return True
    if member.timed_out_until and member.timed_out_until > discord.utils.utcnow():
        return True
    return False


def _cancel_chat_mute_expiry(user_id: int) -> None:
    task = chat_mute_expiry_tasks.pop(user_id, None)
    if task and not task.done():
        task.cancel()


async def _schedule_chat_mute_expiry(member: discord.Member, duration: timedelta) -> None:
    guild = member.guild
    user_id = member.id
    seconds = max(int(duration.total_seconds()), 1)

    async def _expire():
        await asyncio.sleep(seconds)
        chat_mute_expiry_tasks.pop(user_id, None)
        target = guild.get_member(user_id)
        if target is None:
            try:
                target = await guild.fetch_member(user_id)
            except (discord.NotFound, discord.HTTPException):
                return
        try:
            await _safe_remove_roles(target, [CHAT_MUTE_ROLE_ID], reason="Chat mute expired")
        except (discord.Forbidden, discord.HTTPException) as exc:
            print(f"Chat mute role removal failed for {user_id}: {exc}")

    _cancel_chat_mute_expiry(user_id)
    chat_mute_expiry_tasks[user_id] = asyncio.create_task(_expire())


async def _apply_chat_mute(
    member: discord.Member,
    duration: timedelta,
    moderator: discord.Member,
    reason: str,
) -> None:
    mute_reason = f"{moderator}: {reason}"
    await _safe_add_roles(member, [CHAT_MUTE_ROLE_ID], reason=mute_reason)
    until = discord.utils.utcnow() + duration
    try:
        await member.timeout(until, reason=mute_reason)
    except (discord.Forbidden, discord.HTTPException) as exc:
        print(f"Chat mute timeout failed for {member.id}: {exc}")
    await _schedule_chat_mute_expiry(member, duration)


async def _remove_chat_mute(
    member: discord.Member,
    moderator: discord.Member,
    *,
    reason: str = "Chat mute removed",
) -> None:
    remove_reason = f"{moderator}: {reason}"
    _cancel_chat_mute_expiry(member.id)
    await _safe_remove_roles(member, [CHAT_MUTE_ROLE_ID], reason=remove_reason)
    try:
        await member.timeout(None, reason=remove_reason)
    except (discord.Forbidden, discord.HTTPException) as exc:
        print(f"Remove chat mute timeout failed for {member.id}: {exc}")


def _is_voice_muted(member: discord.Member) -> bool:
    return _has_voice_mute_role(member) or (
        member.voice is not None and member.voice.channel is not None and member.voice.mute
    )


def _has_voice_mute_role(member: discord.Member) -> bool:
    voice_mute_role = member.guild.get_role(VOICE_MUTE_ROLE_ID)
    return bool(voice_mute_role and voice_mute_role in member.roles)


_voice_mute_forbidden_until: dict[int, float] = {}


async def _enforce_voice_mute_state(member: discord.Member, *, reason: str = "Voice mute active") -> None:
    if member.bot or not _has_voice_mute_role(member):
        return
    if not member.voice or not member.voice.channel or member.voice.mute:
        return
    # After a 403 (missing Mute Members / hierarchy) don't retry on every voice event:
    # repeated 403s count toward Discord's invalid-request ban ("Too Many Requests").
    if _voice_mute_forbidden_until.get(member.id, 0) > time.monotonic():
        return
    try:
        await member.edit(mute=True, reason=reason)
    except discord.Forbidden as exc:
        _voice_mute_forbidden_until[member.id] = time.monotonic() + 600
        print(f"Voice mute enforce forbidden for {member.id}: {exc}")
    except discord.HTTPException as exc:
        print(f"Voice mute enforce failed for {member.id}: {exc}")


async def _remove_voice_mute(
    member: discord.Member,
    moderator: discord.Member,
    *,
    reason: str = "Voice mute removed",
) -> None:
    remove_reason = f"{moderator}: {reason}"
    await _safe_remove_roles(member, [VOICE_MUTE_ROLE_ID], reason=remove_reason)
    if member.voice and member.voice.channel:
        try:
            await member.edit(mute=False, reason=remove_reason)
        except (discord.Forbidden, discord.HTTPException) as exc:
            print(f"Remove voice mute failed for {member.id}: {exc}")


async def _enforce_chat_mute(message: discord.Message) -> bool:
    if not message.guild or message.author.bot:
        return False
    if not isinstance(message.author, discord.Member):
        return False
    if not _is_chat_muted(message.author):
        return False
    if not message.guild.me.guild_permissions.manage_messages:
        return True
    try:
        await message.delete()
    except discord.Forbidden:
        print(f"Cannot delete chat-muted message in {message.channel.id} (missing Manage Messages)")
    except discord.HTTPException as exc:
        print(f"Failed to delete chat-muted message: {exc.text}")
    return True


async def _apply_warn_3_mutes(member: discord.Member, moderator: discord.Member, reason: str) -> None:
    mute_reason = f"{moderator}: Warn 3 — {reason}"
    await _apply_chat_mute(member, WARN_3_MUTE_DURATION, moderator, f"Warn 3 — {reason}")
    await _enforce_voice_mute_state(member, reason=mute_reason)


async def _apply_warn_consequences(
    member: discord.Member,
    count: int,
    moderator: discord.Member,
    reason: str,
) -> None:
    sync_reason = f"Warn {count} by {moderator}: {reason}"
    try:
        if count == 1:
            await _safe_add_roles(member, [WARN_1_ROLE_ID], reason=sync_reason)
        elif count == 2:
            await _safe_add_roles(member, [WARN_2_ROLE_ID], reason=sync_reason)
        elif count == 3:
            await _safe_remove_roles(member, WARN_EARLY_ROLE_IDS, reason=sync_reason)
            await _apply_warn_3_mutes(member, moderator, reason)
            await _safe_add_roles(member, [VOICE_MUTE_ROLE_ID], reason=sync_reason)
    except discord.Forbidden:
        print(f"Warn {count} role action failed for {member.id}: missing Manage Roles or hierarchy issue")
    except discord.HTTPException as exc:
        print(f"Warn {count} role action failed for {member.id}: {exc.text}")


async def _sync_warn_roles_after_count(
    member: discord.Member,
    count: int,
    moderator: discord.Member,
    *,
    reason: str = "Warnings cleared",
) -> None:
    """Remove warn roles/mutes that no longer match the warning count."""
    sync_reason = f"{moderator}: {reason}"
    try:
        if count < 2:
            await _safe_remove_roles(member, [WARN_2_ROLE_ID], reason=sync_reason)
        if count < 1:
            await _safe_remove_roles(member, [WARN_1_ROLE_ID], reason=sync_reason)
            await _remove_chat_mute(member, moderator, reason=sync_reason)
            await _remove_voice_mute(member, moderator, reason=sync_reason)
    except discord.Forbidden:
        print(f"Warn role sync failed for {member.id}: missing Manage Roles or hierarchy issue")
    except discord.HTTPException as exc:
        print(f"Warn role sync failed for {member.id}: {exc.text}")


@bot.event
async def on_ready():
    global _startup_done
    if os.environ.pop("DISCORD_LOGIN_ATTEMPT", None):
        print("Discord login succeeded after rate-limit backoff.")
    print(f"Logged in as {bot.user} (build {BOT_BUILD_ID})")
    print(
        f"Commands: prefix={COMMAND_PREFIX!r} | "
        f"message_content intent={intents.message_content} | "
        f"members intent={intents.members}"
    )
    if not intents.message_content:
        print("WARNING: message_content intent is OFF — ?commands will not work.")
    else:
        print(
            "If ?commands do not work, enable **Message Content Intent** in "
            "Discord Developer Portal → Bot → Privileged Gateway Intents → Save."
        )

    if _startup_done:
        print("Reconnect — skipping heavy startup (avoids Discord rate limits).")
        await bot.change_presence(status=discord.Status.dnd)
        return

    _startup_done = True

    # A startup backup is posted only when the data did NOT just come from the Discord
    # backup (it would be an identical copy: 1 upload + history scan + deletes for nothing,
    # on every restart / Render wake-up).
    _load_warnings()
    warnings_restored = False
    if WARNINGS_RESTORE_FROM_DISCORD:
        warnings_restored = await _restore_warnings_from_discord()
        if warnings_restored:
            print("Using Discord warnings backup as source of truth.")
        else:
            print("Using local warnings file (no Discord backup yet).")
    else:
        print(
            f"Using local warnings file only ({len(user_warnings)} records) — "
            "WARNINGS_RESTORE_FROM_DISCORD is off."
        )
    if not warnings_restored:
        await _post_warnings_backup(reason="startup")

    _load_levels_database()
    levels_restored = False
    if LEVELS_RESTORE_FROM_DISCORD:
        levels_restored = await _restore_levels_from_discord()
        if levels_restored:
            print("Using Discord levels backup as source of truth.")
        else:
            print("Using local levels file (no Discord backup yet).")
    else:
        print(
            f"Using local levels file only ({len(user_levels)} records) — "
            "LEVELS_RESTORE_FROM_DISCORD is off."
        )
    if not levels_restored:
        await _post_levels_backup(reason="startup")
    milestones = _active_level_role_milestones()
    if milestones:
        print(
            "Level role milestones: "
            + ", ".join(f"lvl {lvl}→{rid}" for lvl, rid in milestones)
        )
    else:
        print("Level role milestones: none configured (set LEVEL_ROLE_10, … in env).")
    print(
        f"Rate-limit settings: bot-chat keepalive {BOT_CHAT_KEEPALIVE_MINUTES}m, "
        f"punishment cap {PUNISHMENT_POST_CAP}/min, welcome cap {WELCOME_POST_CAP}/min"
    )

    log_channel = await _get_punishment_log_channel()
    if log_channel is None:
        print(f"WARNING: punishment log channel {PUNISHMENT_LOG_CHANNEL_ID} is not accessible.")
    else:
        print(
            f"Punishment log channel ready: {log_channel.name} "
            f"({log_channel.id}, {type(log_channel).__name__})"
        )

    voice_channel = bot.get_channel(BOT_VOICE_CHANNEL_ID)
    if voice_channel:
        try:
            await voice_channel.connect(cls=DummyVoiceClient)
            print(f"Bot connected to voice lounge: {voice_channel.name}")
        except Exception as e:
            print(f"Failed to join static channel: {e}")

    _start_background_tasks()
    _load_voice_emoji_state()
    for guild in bot.guilds:
        try:
            await _cleanup_and_register_temp_rooms(guild)
            _log_join_to_create_startup(guild)
            await _sync_voice_nick_emojis(guild)
        except Exception as e:
            print(f"Temp room startup cleanup failed for {guild.name}: {e}")

    bot.add_dynamic_items(TempVoiceButton, TempVoiceMenu)
    bot.add_view(GameRolePickerView())
    bot.add_view(StatusRolePickerView())
    bot.add_view(AgeRolePickerView())
    bot.add_view(TicketPanelView())
    bot.add_view(PunishmentPanelView())
    bot.add_view(AdminPanelView())
    bot.add_view(VerifyPanelView())

    for guild in bot.guilds:
        try:
            await _register_existing_ticket_channels(guild)
            if GUILD_INIT_STEP_DELAY:
                await asyncio.sleep(GUILD_INIT_STEP_DELAY)
            success, message = await _apply_guild_notification_settings(guild)
            if success and "updated" in message.lower():
                print(message)
            elif not success and SET_DEFAULT_NOTIFICATIONS_ONLY_MENTIONS:
                print(f"{guild.name}: {message}")
            if GUILD_INIT_STEP_DELAY:
                await asyncio.sleep(GUILD_INIT_STEP_DELAY)
            await _refresh_bot_chat_welcome_message(guild)
            if GUILD_INIT_STEP_DELAY:
                await asyncio.sleep(GUILD_INIT_STEP_DELAY)
            await _ensure_ticket_panel(guild)
            await _ensure_verify_panel(guild)
            await _log_ticket_setup(guild)
        except Exception as e:
            print(f"Guild init failed for {guild.name}: {e}")
        if GUILD_INIT_STEP_DELAY:
            await asyncio.sleep(GUILD_INIT_STEP_DELAY)

    await bot.change_presence(status=discord.Status.dnd)
    try:
        synced = await bot.tree.sync()
        print(f"Slash commands synced: {len(synced)} (/ping, /level, …)")
    except discord.HTTPException as exc:
        print(f"Slash command sync failed: {exc.text}")
    print("System online.")


@bot.event
async def on_resumed():
    await bot.change_presence(status=discord.Status.dnd)


@tasks.loop(minutes=BOT_CHAT_KEEPALIVE_MINUTES)
async def bot_chat_keepalive_task():
    if discord_api_blocked():
        return  # not urgent: next run in BOT_CHAT_KEEPALIVE_MINUTES
    for guild in bot.guilds:
        try:
            await _refresh_bot_chat_welcome_message(guild)
        except Exception as e:
            print(f"Bot chat keepalive failed for {guild.name}: {e}")


@tasks.loop(minutes=EMPTY_ROOM_CLEANUP_MINUTES)
async def empty_temp_rooms_cleanup_task():
    if discord_api_blocked():
        return  # empty rooms are cleaned on the next run
    for guild in bot.guilds:
        try:
            await _purge_empty_temp_rooms(
                guild,
                reason="Empty temp voice room periodic cleanup",
            )
        except Exception as e:
            print(f"Empty temp room cleanup failed for {guild.name}: {e}")


@bot_chat_keepalive_task.before_loop
async def before_bot_chat_keepalive_task():
    await bot.wait_until_ready()


@empty_temp_rooms_cleanup_task.before_loop
async def before_empty_temp_rooms_cleanup_task():
    await bot.wait_until_ready()


_pending_level_ups: dict[tuple[int, int], tuple[int, int]] = {}  # (guild, member) -> (old, new)


async def _wait_until_discord_unblocked(max_seconds: float = 1800) -> bool:
    """Sleep while a global block is active. True once requests can go out again."""
    deadline = time.monotonic() + max_seconds
    while discord_api_blocked():
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(max(5.0, min(60.0, _discord_block_remaining() + 1)))
    return True


@tasks.loop(minutes=1.0)
async def update_voice_levels_task():
    changed = False
    level_ups: list[tuple[discord.Guild, discord.Member, int, int]] = []
    skip_ids = VOICE_LEVEL_SKIP_CHANNEL_IDS

    for guild in bot.guilds:
        for vc in guild.voice_channels:
            if vc.id in skip_ids or not vc.members:
                continue
            for member in vc.members:
                if member.bot or not member.voice or member.voice.self_deaf:
                    continue
                entry = _normalize_user_level_data(user_levels.get(member.id, {}))
                old_level = entry["level"]
                entry["voice_minutes"] += 1
                entry["level"] = _level_from_voice_minutes(entry["voice_minutes"])
                user_levels[member.id] = entry
                changed = True
                if entry["level"] > old_level:
                    level_ups.append((guild, member, old_level, entry["level"]))

    if changed:
        _save_levels_database()

    # Level-ups are queued: while Discord has the bot blocked they wait here (role + card
    # are given later) instead of being lost.
    for guild, member, old_level, new_level in level_ups:
        key = (guild.id, member.id)
        if key in _pending_level_ups:
            _pending_level_ups[key] = (_pending_level_ups[key][0], new_level)
        else:
            _pending_level_ups[key] = (old_level, new_level)

    if discord_api_blocked() or not _pending_level_ups:
        return

    for key in list(_pending_level_ups):
        if discord_api_blocked():
            break  # the rest waits for the next minute
        old_level, new_level = _pending_level_ups.pop(key)
        guild = bot.get_guild(key[0])
        member = guild.get_member(key[1]) if guild else None
        if member is None:
            continue
        granted_roles = await _apply_level_role_rewards(member, old_level, new_level)
        if discord_api_blocked():
            # Blocked while giving the role: keep it queued so nothing is lost.
            _pending_level_ups[key] = (old_level, new_level)
            break
        role_note = ""
        if granted_roles:
            role_note = " | Roles: " + ", ".join(f"**{r.name}**" for r in granted_roles)

        log_channel = guild.get_channel(LEVEL_LOG_CHANNEL_ID)
        if not log_channel:
            continue
        content_msg = (
            f"🎉 {member.mention} reached **Level {new_level}**! (was {old_level}){role_note}"
        )
        try:
            await log_channel.send(
                content=content_msg,
                file=await _build_level_up_file(member, old_level, new_level),
            )
        except Exception as exc:
            print(f"Level-up card failed for {member.id}: {exc}")
            try:
                await log_channel.send(content_msg)
            except discord.HTTPException as send_exc:
                print(f"Level-up announce failed for {member.id}: {send_exc.text}")


@update_voice_levels_task.before_loop
async def before_update_voice_levels_task():
    await bot.wait_until_ready()


@tasks.loop(hours=LEVELS_BACKUP_HOURS)
async def levels_backup_task():
    if not user_levels:
        return
    if not await _wait_until_discord_unblocked():
        print("Levels backup skipped this hour (Discord still blocking).")
        return
    await _post_levels_backup(reason="hourly")


@levels_backup_task.before_loop
async def before_levels_backup_task():
    await bot.wait_until_ready()
    # Wait one full interval before first hourly post (startup restore already loaded data).
    await asyncio.sleep(LEVELS_BACKUP_HOURS * 3600)


@tasks.loop(hours=WARNINGS_BACKUP_HOURS)
async def warnings_backup_task():
    if not user_warnings:
        return
    if not await _wait_until_discord_unblocked():
        print("Warnings backup skipped this hour (Discord still blocking).")
        return
    await _post_warnings_backup(reason="hourly")


@warnings_backup_task.before_loop
async def before_warnings_backup_task():
    await bot.wait_until_ready()
    # Wait one full interval before first hourly post (startup restore already loaded data).
    await asyncio.sleep(WARNINGS_BACKUP_HOURS * 3600)


@bot.tree.command(name="ping", description="Vérifie si le bot est en ligne")
async def slash_ping(interaction: discord.Interaction):
    await interaction.response.send_message(
        f"Pong — `{round(bot.latency * 1000)}ms` • build `{BOT_BUILD_ID}`",
        ephemeral=True,
    )


@bot.tree.command(name="level", description="Affiche le level vocal")
@app_commands.describe(member="Membre (optionnel)")
async def slash_level(interaction: discord.Interaction, member: discord.Member | None = None):
    target = member or interaction.user
    if target.bot:
        return await interaction.response.send_message("Les bots n'ont pas de level vocal.", ephemeral=True)
    embed = _format_level_embed(target)
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.command(name="ping")
async def ping_cmd(ctx):
    """Check if the bot is online and responding."""
    await ctx.send(
        f"Pong — `{round(bot.latency * 1000)}ms` • build `{BOT_BUILD_ID}`",
        delete_after=10,
    )


@bot.command(name="level", aliases=["lvl", "niveau"])
async def level_cmd(ctx, member: discord.Member = None):
    """Show voice level stats. Usage: ?level or ?level @user"""
    target = member or ctx.author
    if target.bot:
        return await ctx.send("Bots do not have voice levels.", delete_after=8)
    embed = _format_level_embed(target)
    await ctx.send(embed=embed, delete_after=45)


def _voice_position(guild: discord.Guild, user_id: int) -> tuple[int, int]:
    """(place, total) among this server's members by voice time (1 = most)."""
    ranked = sorted(
        (uid for uid, data in user_levels.items() if guild.get_member(uid) is not None),
        key=lambda uid: _get_user_level_data(uid)["voice_minutes"],
        reverse=True,
    )
    total = len(ranked)
    if user_id not in ranked:
        return total + 1, total + 1
    return ranked.index(user_id) + 1, total


@bot.command(name="rank", aliases=["rankcard", "voicerank"])
async def rank_cmd(ctx, member: discord.Member = None):
    """Animated voice rank card. Usage: ?rank or ?rank @user"""
    target = member or ctx.author
    if target.bot:
        return await ctx.send("Bots do not have voice levels.", delete_after=8)

    data = _get_user_level_data(target.id)
    minutes, level = data["voice_minutes"], data["level"]
    remaining = _minutes_until_next_level(minutes, level)
    if remaining is None:
        progress, progress_text = 1.0, "Max level reached"
    else:
        start, end = _voice_minutes_for_level(level), _voice_minutes_for_level(level + 1)
        progress = (minutes - start) / max(1, end - start)
        progress = max(0.0, min(1.0, progress))
        progress_text = f"{_format_minutes_short(remaining)} to Level {level + 1} · {int(progress * 100)}%"
    place, _total = _voice_position(ctx.guild, target.id)
    rank_name, _milestone = _level_card_texts(target, level)

    async with ctx.typing():
        try:
            buffer = await build_rank_gif(
                target, level, progress, progress_text, f"RANK #{place}",
                _format_minutes_short(minutes), rank_name,
            )
        except Exception as exc:
            print(f"Rank card failed for {target.id}: {exc}")
            return await ctx.send(embed=_format_level_embed(target), delete_after=45)
    await ctx.send(file=discord.File(buffer, filename="rank.gif"))


@bot.command(name="checkbot")
@commands.has_permissions(manage_guild=True)
async def check_bot_cmd(ctx):
    """Diagnose why prefix commands may not work in this channel."""
    me = ctx.guild.me
    if me is None:
        return await ctx.send("Bot member not found in this guild.", delete_after=12)

    perms = ctx.channel.permissions_for(me)
    muted = isinstance(ctx.author, discord.Member) and _is_chat_muted(ctx.author)
    lines = [
        f"**Prefix:** `{COMMAND_PREFIX}`",
        f"**Build:** `{BOT_BUILD_ID}`",
        f"**Message Content Intent (code):** `{intents.message_content}`",
        f"**Read this channel:** `{'yes' if perms.read_messages else 'NO'}`",
        f"**Send in this channel:** `{'yes' if perms.send_messages else 'NO'}`",
        f"**Embed links:** `{'yes' if perms.embed_links else 'NO'}`",
        f"**You are chat-muted:** `{'yes' if muted else 'no'}`",
        "",
        f"Test prefix: `{COMMAND_PREFIX}ping`",
        "Test slash: `/ping` (works even without Message Content Intent)",
    ]
    if not perms.send_messages:
        lines.append("\n❌ I **cannot send messages** in this channel.")
    if not intents.message_content:
        lines.append("\n❌ `message_content` intent is disabled in code.")

    embed = discord.Embed(title="Bot diagnostics", description="\n".join(lines), color=discord.Color.blue())
    await ctx.send(embed=embed, delete_after=60)
    try:
        await ctx.message.delete()
    except discord.Forbidden:
        pass


@bot.command(name="checkjoincreate")
@commands.has_permissions(manage_guild=True)
async def check_join_create_cmd(ctx):
    """Verify join-to-create hub channels, bot permissions, and category setup."""
    guild = ctx.guild
    me = guild.me
    lines = [f"**Build:** `{BOT_BUILD_ID}`"]

    if me is None:
        lines.append("**Bot member:** NOT FOUND in this guild.")
    else:
        perm_bits = (
            ("Manage Channels", me.guild_permissions.manage_channels),
            ("Move Members", me.guild_permissions.move_members),
            ("Connect", me.guild_permissions.connect),
            ("Send Messages", me.guild_permissions.send_messages),
        )
        perm_status = ", ".join(
            f"{'✅' if ok else '❌'} {label}" for label, ok in perm_bits
        )
        lines.append(f"**Bot permissions:** {perm_status}")
        if me.top_role:
            lines.append(f"**Bot top role:** {me.top_role.name} (position {me.top_role.position})")

    hub_labels = {
        CREATE_CHANNEL_ID: "Create Lounge",
        SUPPORT_CHANNEL_ID: "Support",
    }
    lines.append("**Configured hubs:**")
    for hub_id, label in hub_labels.items():
        channel = guild.get_channel(hub_id)
        if isinstance(channel, discord.VoiceChannel):
            cat = channel.category
            cat_text = f"{cat.name} (`{cat.id}`)" if cat else "⚠️ **no category**"
            lines.append(f"✅ **{label}** — {channel.mention} (`{channel.id}`) → {cat_text}")
        elif channel is None:
            lines.append(f"❌ **{label}** — channel `{hub_id}` **not found** (wrong ID or bot cannot see it)")
        else:
            lines.append(f"❌ **{label}** — `{hub_id}` exists but is **not a voice channel** ({type(channel).__name__})")

    voice_hubs = [
        ch for ch in guild.voice_channels
        if ch.id not in _JOIN_TO_CREATE_HUB_IDS
        and ch.category
        and "create" in ch.name.lower()
    ]
    if voice_hubs:
        hints = ", ".join(f"**{ch.name}** (`{ch.id}`)" for ch in voice_hubs[:5])
        lines.append(
            f"**Hint:** voice channels with “create” in the name that are **not** configured: {hints}"
        )
        lines.append(
            "If users join one of those, update the ID in Render env / `.env` "
            f"(`CREATE_CHANNEL_ID=...`) or run `{COMMAND_PREFIX}checkjoincreate` after fixing."
        )

    embed = discord.Embed(
        title="Join-to-Create Check",
        description="\n".join(lines),
        color=discord.Color.green(),
    )
    await ctx.send(embed=embed, delete_after=60)
    try:
        await ctx.message.delete()
    except discord.Forbidden:
        pass


@bot.command(name="checkticketcategory")
@commands.has_permissions(manage_guild=True)
async def check_ticket_category_cmd(ctx):
    """Show ticket category configuration (admin)."""
    guild = ctx.guild
    lines = [f"**Build:** `{BOT_BUILD_ID}`", f"**Ticket category ID:** `{TICKET_CATEGORY_ID}`"]

    category = _resolve_ticket_category(guild)
    if category:
        lines.append(f"**Status:** OK — **{category.name}** (`{category.id}`)")
    else:
        lines.append("**Status:** INVALID — category not found.")
        lines.append(f"**Visible categories:** {_list_guild_category_ids(guild)}")

    embed = discord.Embed(
        title="Ticket Category Check",
        description="\n".join(lines),
        color=discord.Color.green() if category else discord.Color.red(),
    )
    await ctx.send(embed=embed, delete_after=45)
    try:
        await ctx.message.delete()
    except discord.Forbidden:
        pass


@bot.command(name="testwelcome")
async def test_welcome_cmd(ctx, member: discord.Member = None):
    """Preview welcome card without a new member joining."""
    target = member or ctx.author
    welcome_channel = ctx.guild.get_channel(WELCOME_CHANNEL_ID)
    if not welcome_channel:
        return await ctx.send("Welcome channel not found.")

    try:
        buffer = await build_welcome_card(target)
        image_file = discord.File(buffer, filename="welcome_card.png")
        embed = discord.Embed(
            title="GLORIOUS ARRIVAL! (TEST)",
            description=(
                f"Preview for {target.mention}\n\n"
                f"Config: size={AVATAR_SIZE[0]} pos={AVATAR_POSITION} font={FONT_SIZE}"
            ),
            color=discord.Color.from_rgb(231, 76, 60),
        )
        embed.set_image(url="attachment://welcome_card.png")
        await welcome_channel.send(content=f"Welcome test for {target.mention}", file=image_file, embed=embed)
        await ctx.send("Welcome preview sent.", delete_after=5)
    except Exception as e:
        await ctx.send(f"Welcome test failed: {e}")


@bot.command(name="testlevel", aliases=["testlvl", "testlevelup"])
async def test_level_cmd(
    ctx,
    member: discord.Member = None,
    old_level: int = 4,
    new_level: int = 5,
):
    """Preview level-up card. Usage: ?testlevel [@user] [old] [new]"""
    target = member or ctx.author
    if target.bot:
        return await ctx.send("Bots do not have voice levels.", delete_after=8)
    if old_level < 0 or new_level < 0:
        return await ctx.send("Levels must be >= 0.", delete_after=8)
    if new_level <= old_level:
        new_level = old_level + 1

    content_msg = f"🎉 {target.mention} reached **Level {new_level}**! (was {old_level}) *(test)*"
    try:
        await ctx.send(
            content=content_msg,
            file=await _build_level_up_file(target, old_level, new_level),
        )
    except Exception as e:
        await ctx.send(f"Level card test failed: {e}")


@bot.command(name="backuplevels", aliases=["levelbackup"])
@commands.has_permissions(manage_guild=True)
async def backup_levels_cmd(ctx):
    """Force-post levels JSON backup to the backup channel."""
    ok = await _post_levels_backup(reason=f"manual:{ctx.author.id}")
    if ok:
        await ctx.send("✅ Levels backup t7at fil channel.", delete_after=10)
    else:
        await ctx.send("❌ Backup fashal — chouf logs / channel ID.", delete_after=12)


@bot.command(name="reloadlevels", aliases=["loadlevels"])
@commands.has_permissions(manage_guild=True)
async def reload_levels_cmd(ctx):
    """Reload levels from data/levels_database.json (ignores Discord backup)."""
    _load_levels_database()
    await ctx.send(
        f"✅ Reloaded **{len(user_levels)}** level records from `{LEVELS_DB_FILE}`.",
        delete_after=12,
    )
    try:
        await ctx.message.delete()
    except discord.Forbidden:
        pass


@bot.command(name="backupwarnings", aliases=["warningsbackup"])
@commands.has_permissions(manage_guild=True)
async def backup_warnings_cmd(ctx):
    """Force-post warnings JSON backup to the backup channel."""
    ok = await _post_warnings_backup(reason=f"manual:{ctx.author.id}")
    if ok:
        await ctx.send("✅ Warnings backup t7at fil channel.", delete_after=10)
    else:
        await ctx.send("❌ Backup fashal — chouf logs / channel ID.", delete_after=12)


@bot.command(name="reloadwarnings", aliases=["loadwarnings"])
@commands.has_permissions(manage_guild=True)
async def reload_warnings_cmd(ctx):
    """Reload warnings from data/warnings_database.json (ignores Discord backup)."""
    _load_warnings()
    await ctx.send(
        f"✅ Reloaded **{len(user_warnings)}** warning record(s) from `{WARNINGS_FILE}`.",
        delete_after=12,
    )
    try:
        await ctx.message.delete()
    except discord.Forbidden:
        pass


@bot.command(name="synclevelroles", aliases=["synclevelrole"])
@commands.has_permissions(manage_guild=True)
async def sync_level_roles_cmd(ctx, member: discord.Member = None):
    """Give missing level milestone roles based on current voice level."""
    milestones = _active_level_role_milestones()
    if not milestones:
        return await ctx.send(
            "No level roles configured. Set `LEVEL_ROLE_10`, `LEVEL_ROLE_20`, … in Render "
            "or edit `LEVEL_ROLE_MILESTONES` in bot.py.",
            delete_after=15,
        )

    guild = ctx.guild
    targets: list[discord.Member] = []
    if member:
        if member.bot:
            return await ctx.send("Bots do not have voice levels.", delete_after=8)
        targets = [member]
    else:
        for user_id in user_levels:
            m = guild.get_member(user_id)
            if m and not m.bot:
                targets.append(m)

    if not targets:
        return await ctx.send("No members with level data found.", delete_after=10)

    granted_count = 0
    for target in targets:
        level = _get_user_level_data(target.id)["level"]
        added = await _sync_member_level_roles(target, level)
        granted_count += len(added)
        if SYNCROLES_MEMBER_DELAY:
            await asyncio.sleep(SYNCROLES_MEMBER_DELAY)

    await ctx.send(
        f"✅ Synced level roles for **{len(targets)}** member(s) — **{granted_count}** role(s) added.",
        delete_after=15,
    )
    try:
        await ctx.message.delete()
    except discord.Forbidden:
        pass


@bot.command(name="setnotifications", aliases=["mentionsonly", "notifmentions"])
@commands.has_permissions(manage_guild=True)
async def set_notifications_cmd(ctx):
    """Set server default notifications to @mentions only (admin)."""
    success, message = await _apply_guild_notification_settings(ctx.guild, force=True)
    color = discord.Color.green() if success else discord.Color.red()
    embed = discord.Embed(title="Notification Settings", description=message, color=color)
    embed.add_field(
        name="Important",
        value=(
            "Server default = **new members only**.\n"
            "**You** must set manually on your Discord:\n"
            "• Server icon → **Notification Settings** → **Only @mentions**\n"
            "• Right-click lounge category → **Notification Settings** → **Only @mentions**"
        ),
        inline=False,
    )
    await ctx.send(embed=embed)
    try:
        await ctx.message.delete()
    except discord.Forbidden:
        pass


@bot.tree.command(name="postroles", description="Post the game role picker menu (admin only)")
async def slash_postroles(interaction: discord.Interaction):
    if not await _slash_manage_guild_gate(interaction):
        return

    active = _active_game_roles()
    if not active:
        return await interaction.response.send_message(
            "No game roles configured. Edit **GAME_ROLES** in `bot.py` and set real `role_id` values.",
            ephemeral=True,
        )

    lines = "\n".join(f"{g.get('emoji', '🎮')} @{g['label']}" for g in active)
    embed = discord.Embed(
        title="Select your roles",
        description=(
            "Choose your games below. The bot will assign the matching roles automatically.\n\n"
            f"{lines}\n\n"
            "You can select **multiple** games at once."
        ),
        color=discord.Color.purple(),
    )
    await interaction.channel.send(embed=embed, view=GameRolePickerView())
    await interaction.response.send_message("✅ Role picker posted.", ephemeral=True)


async def _post_single_choice_panel(interaction: discord.Interaction, role_defs, view, title: str, noun: str):
    lines = "\n".join(f"{r['emoji']} @{r['label']}" for r in role_defs)
    embed = discord.Embed(
        title=title,
        description=(
            f"Choose your {noun} below. The bot will assign the matching role automatically.\n\n"
            f"{lines}\n\n"
            f"You can only pick **one** {noun}."
        ),
        color=discord.Color.purple(),
    )
    await interaction.channel.send(embed=embed, view=view)

    missing = [r["label"] for r in role_defs if interaction.guild.get_role(r["role_id"]) is None]
    note = f"\n⚠️ Role not found in this server (check the role_id): **{', '.join(missing)}**" if missing else ""
    await interaction.response.send_message(f"✅ {noun.capitalize()} picker posted.{note}", ephemeral=True)


@bot.tree.command(name="poststatus", description="Post the Single / Taken status picker menu (admin only)")
async def slash_poststatus(interaction: discord.Interaction):
    if not await _slash_manage_guild_gate(interaction):
        return
    await _post_single_choice_panel(interaction, STATUS_ROLES, StatusRolePickerView(), "Select your status", "status")


@bot.tree.command(name="postage", description="Post the age picker menu (admin only)")
async def slash_postage(interaction: discord.Interaction):
    if not await _slash_manage_guild_gate(interaction):
        return
    await _post_single_choice_panel(interaction, AGE_ROLES, AgeRolePickerView(), "Select your age", "age")


@bot.command(name="syncroles", aliases=["syncjoinroles"])
@commands.has_permissions(manage_guild=True)
async def sync_roles_cmd(ctx, member: discord.Member = None):
    """Give the 5 default member roles to all members who are missing them (admin)."""
    guild = ctx.guild
    status = await ctx.send("⏳ Jari nesta3mlou el roles...")

    roles = _get_guild_roles_by_ids(guild, NEW_MEMBER_ROLE_IDS)
    if not roles:
        return await status.edit(content="❌ Ma l9inahomch el roles fi serveur. Chouf el IDs fi bot.py.")

    issue = _bot_role_assignment_issue(guild, roles)
    if issue:
        return await status.edit(content=f"❌ {issue}")

    reason = f"Role sync by {ctx.author}"
    role_names = ", ".join(role.name for role in roles)

    if member is not None:
        try:
            added = await _assign_missing_roles(member, roles, reason=reason)
            if added:
                return await status.edit(
                    content=f"✅ **{member.display_name}** ta7 el {added} role(s): {role_names}"
                )
            return await status.edit(content=f"ℹ️ **{member.display_name}** 3andou deja kol el roles.")
        except discord.Forbidden:
            return await status.edit(
                content=f"❌ Ma najamtech na3ti roles le **{member.display_name}**. Chouf hierarchy mta3 el bot."
            )
        except discord.HTTPException as exc:
            return await status.edit(content=f"❌ Error: {exc.text}")

    await status.edit(content="⏳ Jari nejibou liste el membres...")

    try:
        members = await asyncio.wait_for(_fetch_human_members(guild), timeout=120.0)
    except asyncio.TimeoutError:
        return await status.edit(
            content=(
                "❌ Timeout fi jib el membres (barcha 3bed).\n"
                f"Jarreb: `{COMMAND_PREFIX}syncroles @user` 3la wa7ed wa7ed."
            )
        )
    except discord.Forbidden:
        return await status.edit(
            content=(
                "❌ El bot ma 3andhouch access lel membres.\n"
                "Chouf **Server Members Intent** fi Discord Developer Portal."
            )
        )
    except Exception as e:
        print(f"syncroles fetch failed: {e}")
        return await status.edit(content=f"❌ Error fi jib el membres: `{e}`")

    total = len(members)
    if total == 0:
        return await status.edit(
            content="❌ Ma l9inahch membres. Chouf **Server Members Intent** fi Developer Portal."
        )

    updated = 0
    skipped = 0
    failed = 0
    first_error = None

    for index, target in enumerate(members, start=1):
        try:
            added = await _assign_missing_roles(target, roles, reason=reason)
            if added:
                updated += 1
            else:
                skipped += 1
        except discord.Forbidden:
            failed += 1
            if first_error is None:
                first_error = f"{target.display_name}: bot role ta7t role el membre"
        except discord.HTTPException as exc:
            failed += 1
            if first_error is None:
                first_error = f"{target.display_name}: {exc.text}"
            if exc.status == 429:
                await _await_rate_limit(exc, label="syncroles")

        if index < total and SYNCROLES_MEMBER_DELAY:
            await asyncio.sleep(SYNCROLES_MEMBER_DELAY)

        if index % 15 == 0 or index == total:
            try:
                await status.edit(
                    content=(
                        f"⏳ Jari... **{index}/{total}**\n"
                        f"• Updated: **{updated}** | Skipped: **{skipped}** | Failed: **{failed}**"
                    )
                )
            except discord.HTTPException:
                pass

    lines = [
        "✅ **Sync roles kemmel!**",
        f"• **Roles:** {role_names}",
        f"• **Updated:** {updated}",
        f"• **Deja 3andhomhom:** {skipped}",
        f"• **Failed:** {failed}",
    ]
    if failed and first_error:
        lines.append(f"• **Awel error:** {first_error}")
    if updated == 0 and failed == 0:
        lines.insert(0, "ℹ️ Kol el membres 3andhom deja el roles.")

    await status.edit(content="\n".join(lines))


async def _slash_manage_guild_gate(interaction: discord.Interaction) -> bool:
    if not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.manage_guild:
        await interaction.response.send_message(
            "You need **Manage Server** permission to use this.", ephemeral=True
        )
        return False
    return True


@bot.tree.command(name="ticketpanel", description="Post the support ticket panel (admin only)")
async def slash_ticketpanel(interaction: discord.Interaction):
    if not await _slash_manage_guild_gate(interaction):
        return

    target = interaction.channel
    if TICKET_PANEL_CHANNEL_ID:
        panel_channel = interaction.guild.get_channel(TICKET_PANEL_CHANNEL_ID)
        if panel_channel:
            target = panel_channel

    embed = discord.Embed(
        title="🎟️ Support Ticket",
        description=(
            "Choose a category below to open a private ticket.\n"
            "Staff will respond as soon as possible."
        ),
        color=discord.Color.from_rgb(43, 45, 49),
    )
    embed.set_image(url="https://i.imgur.com/07cNK6S.png")
    await target.send(embed=embed, view=TicketPanelView())
    await interaction.response.send_message(f"✅ Ticket panel posted in {target.mention}.", ephemeral=True)


@bot.command(name="closeticket", aliases=["cv"])
async def close_ticket_cmd(ctx, *, reason: str = "Closed by staff"):
    """Close the current ticket channel. Staff alias: !cv"""
    if not isinstance(ctx.channel, discord.TextChannel):
        return await ctx.send("Run this command inside a ticket channel.", delete_after=8)

    if ctx.channel.category_id != TICKET_CATEGORY_ID and not _is_ticket_text_channel(ctx.channel):
        return await ctx.send("El command ha4i testa3malha ken de5el ticket chat!", delete_after=8)

    info = ticket_channels.get(ctx.channel.id) or _parse_ticket_topic(ctx.channel.topic)
    owner_id = None
    if info:
        owner_id = info.get("user_id") or info.get("uid")

    if owner_id is not None and not _can_manage_ticket(ctx.author, owner_id):
        return await ctx.send("Only the ticket owner or staff can close this ticket.", delete_after=8)
    if owner_id is None and not _is_ticket_staff(ctx.author) and ctx.author.id != ctx.guild.owner_id:
        return await ctx.send("❌ El command ha4i yesta3mlha ken el Staff!", delete_after=8)

    _unregister_ticket_channel(ctx.channel.id)
    try:
        await ctx.send("Jari fsa5 el ticket... ⚙️", delete_after=3)
        await asyncio.sleep(1)
        await ctx.channel.delete(reason=f"Ticket closed by {ctx.author}: {reason}")
    except discord.Forbidden:
        await ctx.send("I cannot delete this ticket channel.", delete_after=8)
    except discord.HTTPException as exc:
        await ctx.send(f"Could not close the ticket. ({exc.text})", delete_after=8)


@bot.command(name="post", aliases=["say", "echo"])
@commands.has_permissions(manage_messages=True)
async def post_cmd(ctx, *, message: str = None):
    """Repost your message as the bot (deletes your command). Usage: ?post Hello everyone"""
    content = (message or "").strip()
    attachments = list(ctx.message.attachments)

    if not content and not attachments:
        return await ctx.send(f"Usage: `{COMMAND_PREFIX}post your message here`", delete_after=8)

    files = [await attachment.to_file() for attachment in attachments]

    try:
        await ctx.message.delete()
    except discord.Forbidden:
        pass

    await ctx.send(content or None, files=files or None)


def _parse_giveaway_hours(raw: str) -> float:
    """Accept `1`, `1.5` (hours) or duration tokens like `30m`, `1h`, `2d`."""
    text = (raw or "").strip().lower()
    if not text:
        raise ValueError("empty duration")

    duration = _parse_duration(text)
    if duration is not None:
        hours = duration.total_seconds() / 3600.0
    else:
        hours = float(text)

    if hours <= 0:
        raise ValueError("non-positive duration")
    return hours


@bot.command(name="giveaway")
async def giveaway_cmd(ctx):
    global current_giveaway_view
    guild = _get_giveaway_guild()
    if guild is None:
        return await ctx.send("❌ Giveaway channel ma l9inech. Chouf el config mta3 el bot.", delete_after=10)

    member = guild.get_member(ctx.author.id)
    if not member:
        try:
            member = await guild.fetch_member(ctx.author.id)
        except discord.NotFound:
            return await ctx.author.send("❌ أنت لست عضواً في السيرفر المخصص لهذا البوت!")

    if not _is_giveaway_admin(member):
        return await ctx.author.send("❌ Ma 3andekch el permission kan t7ab bara a7ki ma3 @mobo33.3 !")

    try:
        await ctx.author.send("👋 Ahla bik! Haya n7athrou el giveaway m3a ba3dhna. Jawebni 3ala hal as2la:")
        if ctx.guild:
            await ctx.send(
                f"✅ <@{ctx.author.id}>, b3athtlek message privé (DM) bech n7athrou el giveaway!"
            )
    except discord.Forbidden:
        await ctx.send("❌ Ma najamtech nab3athlek message! Lazmek t7el les messages privés (DMs) mta3ek.")
        return

    def check(m):
        return m.author == ctx.author and m.channel == ctx.author.dm_channel

    try:
        await ctx.author.send("🎁 **1. Chnouwa el jeyza?**")
        msg_prize = await bot.wait_for("message", timeout=60.0, check=check)
        prize = msg_prize.content

        await ctx.author.send(
            "⏳ **2. 9adeh bech yo93od el giveaway?**\n"
            "👉 Mathalan: `1` (se3a), `1h`, `30m`, `2d`"
        )
        msg_time = await bot.wait_for("message", timeout=60.0, check=check)
        hours = _parse_giveaway_hours(msg_time.content)

        await ctx.author.send("🏆 **3. 9adeh min we7ed bech yarba7?**")
        msg_winners = await bot.wait_for("message", timeout=60.0, check=check)
        winners_count = int(msg_winners.content)

        await ctx.author.send(
            "🎲 **4. T7eb chkoun yarba7 yt7aded zhar?**\n"
            "👉 Ekteb `random` ken t7ebha zhar.\n"
            "👉 Walla a3tini el **ID** mta3 cha5s mo3ayen ken t7ebou yarba7 bessaif."
        )
        msg_mode = await bot.wait_for("message", timeout=60.0, check=check)
        mode = msg_mode.content.strip().lower()

    except asyncio.TimeoutError:
        return await ctx.author.send(f"❌ Btit barcha ma jawebtnech! 3awed ekteb `{COMMAND_PREFIX}giveaway` min jdid.")
    except ValueError:
        return await ctx.author.send(
            "❌ Ghalta fil wa9t walla ar9am!\n"
            f"👉 Wa9t: `1`, `1h`, `30m`, `2d` — 3awed `{COMMAND_PREFIX}giveaway`."
        )

    await ctx.author.send(
        f"✅ Sayé, el giveaway hebet tawa fil serveur! (Tnajem tekteb `{COMMAND_PREFIX}stop` houni ken t7eb twa9afha wa9t ma t7eb)."
    )

    end_time = int(time.time() + (hours * 3600))
    embed = discord.Embed(
        title=f"🎉 GIVEAWAY: {prize} 🎉",
        description=(
            f"**Enzel 3al 9ars louta bach tqayed m3ana!**\n\n"
            f"⏳ Toufa: <t:{end_time}:R>\n"
            f"🏆 9adeh min we7ed bech yarba7: **{winners_count}**\n"
            f"🎁 El Jeyza: **{prize}**"
        ),
        color=discord.Color.blue(),
    )
    embed.set_footer(text=f"Hosted by: {ctx.author.display_name} | Famma 9ars bach tchouf chkoun charek")

    view = GiveawayView(timeout=hours * 3600)
    current_giveaway_view = view

    channel = bot.get_channel(GIVEAWAY_CHANNEL_ID)
    if not channel:
        channel = ctx.channel

    msg = await channel.send(embed=embed, view=view)

    stop_event = asyncio.Event()
    active_giveaways[ctx.author.id] = stop_event

    try:
        await asyncio.wait_for(stop_event.wait(), timeout=hours * 3600)
    except asyncio.TimeoutError:
        pass

    is_manually_stopped = stop_event.is_set()

    if ctx.author.id in active_giveaways:
        del active_giveaways[ctx.author.id]

    for child in view.children:
        child.disabled = True
    await msg.edit(view=view)

    current_giveaway_view = None

    if is_manually_stopped:
        await channel.send("desole fama 7aja 8alta taw ba3ad nchofo kifah")
        return

    if len(view.participants) == 0:
        await channel.send(f"Giveaway 3ala **{prize}** wfet, ama 7ad ma 9ayed! 😢")
        return

    actual_winners_count = min(winners_count, len(view.participants))

    if mode == "random":
        winners = random.sample(list(view.participants), actual_winners_count)
    else:
        rigged_id = int(mode) if mode.isdigit() else None
        if rigged_id and rigged_id in view.participants:
            winners = [rigged_id]
            if actual_winners_count > 1:
                remaining = list(view.participants)
                remaining.remove(rigged_id)
                winners += random.sample(remaining, actual_winners_count - 1)
        else:
            winners = random.sample(list(view.participants), actual_winners_count)

    winners_mentions = ", ".join(f"<@{w}>" for w in winners)
    count_participants = len(view.participants)

    public_msg = (
        f"🎉 **WFET EL GIVEAWAY!** 🎉\n\n"
        f"🎁 **El Jeyza:** {prize}\n"
        f"👑 **Eli rba7:** {winners_mentions} (Mabrouk!)\n"
        f"👥 **9adeh charkou:** {count_participants} min nes\n\n"
        f"🔗 **Link mta3 giveaway:** {msg.jump_url}"
    )
    await channel.send(public_msg)

    for winner_id in winners:
        try:
            winner_user = await bot.fetch_user(winner_id)
            await winner_user.send(
                f"🎉 **MABROUK!** 🎉\n"
                f"Rak rba7t **{prize}** fil giveaway mta3 serveur!\n"
                f"🔗 Tnajem tchouf el resulta houni: {msg.jump_url}"
            )
        except discord.Forbidden:
            pass
        except Exception as e:
            print(f"Erreur DM lel reba7: {e}")


@bot.command(name="stop")
async def stop_giveaway_cmd(ctx):
    guild = _get_giveaway_guild()
    if guild is None:
        return await ctx.send("❌ Giveaway channel ma l9inech.", delete_after=10)

    try:
        member = await guild.fetch_member(ctx.author.id)
    except discord.NotFound:
        return await ctx.send("❌ Enti mch fil serveur mta3 el giveaway!")

    if not _is_giveaway_admin(member):
        return await ctx.send("❌ Ma 3andekch el permission bech twa9af el giveaway!")

    if ctx.author.id in active_giveaways:
        active_giveaways[ctx.author.id].set()
        await ctx.send("🛑 **Sayé, 3tit amr bech nwa9af el giveaway tawa!**")
    else:
        await ctx.send("❌ Ma fammech giveaway te5dem bil ID hetha.")


@bot.command(name="kickuser")
async def kickuser_giveaway_cmd(ctx, user: discord.User):
    global current_giveaway_view

    guild = _get_giveaway_guild()
    if guild is None:
        return await ctx.send("❌ Giveaway channel ma l9inech.", delete_after=10)

    try:
        member = await guild.fetch_member(ctx.author.id)
    except discord.NotFound:
        return await ctx.send("❌ Error")

    if not _is_giveaway_admin(member) and ctx.author.id != guild.owner_id:
        return await ctx.send("❌ Ma 3andekch permission bech testa3mel hal command!")

    if current_giveaway_view is None:
        return await ctx.send("❌ Ma famma 7atta giveaway te5dem tawa باش تنحي منها شكون!")

    if user.id in current_giveaway_view.participants:
        current_giveaway_view.participants.remove(user.id)
        current_giveaway_view.kicked_users.add(user.id)
        await ctx.send(f"✅ **{user.name}** tna7a men hal giveaway w m9ادش ينجم يدخل فيها!")
    else:
        current_giveaway_view.kicked_users.add(user.id)
        await ctx.send(
            f"🚫 **{user.name}** mch m9ayed, ama t7at fi block mta3 hal giveaway (ميقدرش يدخلها)!"
        )


_DURATION_RE = re.compile(r"^(\d+)([smhdw])$", re.IGNORECASE)
MAX_TIMEOUT = timedelta(days=28)


def _parse_duration(token: str) -> timedelta | None:
    match = _DURATION_RE.match((token or "").strip().lower())
    if not match:
        return None
    amount = int(match.group(1))
    if amount <= 0:
        return None
    unit = match.group(2)
    if unit == "s":
        return timedelta(seconds=amount)
    if unit == "m":
        return timedelta(minutes=amount)
    if unit == "h":
        return timedelta(hours=amount)
    if unit == "d":
        return timedelta(days=amount)
    if unit == "w":
        return timedelta(weeks=amount)
    return None


def _format_duration(delta: timedelta) -> str:
    total_seconds = int(delta.total_seconds())
    if total_seconds < 60:
        return f"{total_seconds}s"
    if total_seconds < 3600:
        return f"{total_seconds // 60}m"
    if total_seconds < 86400:
        return f"{total_seconds // 3600}h"
    return f"{total_seconds // 86400}d"


def _is_punishment_staff(member: discord.Member) -> bool:
    if member.guild_permissions.manage_guild:
        return True
    if member.guild_permissions.moderate_members:
        return True
    if member.guild_permissions.ban_members:
        return True
    return _member_has_any_role(member, STAFF_ROLE_IDS)


def _can_punish_target(moderator: discord.Member, target: discord.Member) -> bool:
    if target.bot:
        return False
    if target.id == moderator.id:
        return False
    if target.id == moderator.guild.owner_id:
        return False
    if moderator.id != moderator.guild.owner_id and target.top_role >= moderator.top_role:
        return False
    if target.top_role >= moderator.guild.me.top_role:
        return False
    return True


def _can_warn_target(moderator: discord.Member, target: discord.Member) -> bool:
    """Warns are open to staff on anyone, including the Head Admin and the server owner.

    Unlike ban/timeout/mute, there is no role-hierarchy or immunity check here: staff may
    warn members above them. Only bots and self-warns are refused.
    """
    if target.bot:
        return False
    if target.id == moderator.id:
        return False
    return True


def _is_ban_timeout_immune(member: discord.Member) -> bool:
    return _member_has_any_role(member, BAN_TIMEOUT_IMMUNE_ROLE_IDS)


def _is_valid_punishment_log_channel(channel) -> bool:
    if channel is None:
        return False
    if isinstance(channel, discord.CategoryChannel):
        return False
    if isinstance(channel, discord.ForumChannel):
        return True
    return isinstance(channel, Messageable)


async def _get_punishment_log_channel(guild: discord.Guild | None = None):
    channel = bot.get_channel(PUNISHMENT_LOG_CHANNEL_ID)
    if channel is None and guild is not None:
        channel = guild.get_channel(PUNISHMENT_LOG_CHANNEL_ID)
    if channel is None:
        try:
            channel = await bot.fetch_channel(PUNISHMENT_LOG_CHANNEL_ID)
        except discord.NotFound:
            print(f"Punishment log channel {PUNISHMENT_LOG_CHANNEL_ID} does not exist.")
            return None
        except discord.Forbidden:
            print(f"Bot cannot access punishment log channel {PUNISHMENT_LOG_CHANNEL_ID}.")
            return None
        except discord.HTTPException as exc:
            print(f"Could not fetch punishment log channel {PUNISHMENT_LOG_CHANNEL_ID}: {exc}")
            return None

    if not _is_valid_punishment_log_channel(channel):
        print(
            f"Punishment log target {PUNISHMENT_LOG_CHANNEL_ID} is a "
            f"{type(channel).__name__} — use a text/voice/forum channel ID, not a category."
        )
        return None
    return channel


async def _send_to_punishment_log(channel, content: str, image_file: discord.File):
    if isinstance(channel, discord.ForumChannel):
        title = content.replace("New Punishment: ", "Punishment: ", 1)
        title = title[:100] if len(title) <= 100 else title[:97] + "..."
        return await channel.create_thread(name=title, content=content, files=[image_file])

    return await channel.send(content=content, files=[image_file])


async def _finish_staff_command(ctx, posted: bool, log_channel=None):
    """Give staff feedback and only delete their command when the log post succeeded."""
    if posted:
        try:
            await ctx.message.add_reaction("✅")
        except discord.HTTPException:
            pass
        try:
            await ctx.message.delete()
        except discord.Forbidden:
            pass
        return

    try:
        if log_channel is not None:
            await ctx.send(
                f"Could not post in {log_channel.mention}. Check bot permissions there.",
                delete_after=12,
            )
        else:
            await ctx.send(
                f"Punishment log channel not found (`{PUNISHMENT_LOG_CHANNEL_ID}`).",
                delete_after=12,
            )
    except discord.HTTPException:
        pass


async def _deliver_punishment_payload(
    log_channel,
    content: str,
    card_bytes: bytes,
    dm_recipient: discord.abc.User | None,
    dm_lines: list[str],
) -> bool:
    """Actually post the card to the log channel and DM the recipient.

    Shared by the immediate send path and the rate-limit retry path below, so a
    card that gets queued for later delivery goes out exactly the same way as
    one sent right away.
    """
    try:
        await _api_call_with_retry(
            lambda: _send_to_punishment_log(
                log_channel,
                content,
                discord.File(io.BytesIO(card_bytes), filename="punishment.png"),
            ),
            label="Punishment log post",
        )
    except discord.Forbidden:
        print(f"Forbidden posting punishment to {log_channel.id} ({type(log_channel).__name__})")
        return False
    except discord.HTTPException as exc:
        print(f"Punishment post failed in {log_channel.id}: {exc.text}")
        return False
    except Exception as exc:
        print(f"Punishment post unexpected error in {log_channel.id}: {exc}")
        return False

    if dm_recipient and not dm_recipient.bot:
        dm_file = discord.File(io.BytesIO(card_bytes), filename="punishment.png")
        try:
            await dm_recipient.send("\n".join(dm_lines), file=dm_file)
        except discord.Forbidden:
            print(f"Punishment DM blocked for {dm_recipient.id} (DMs closed)")
        except discord.HTTPException as exc:
            print(f"Punishment DM failed for {dm_recipient.id}: {exc.text}")
        except Exception as exc:
            print(f"Punishment DM unexpected error for {dm_recipient.id}: {exc}")
    return True


async def _deliver_punishment_payload_delayed(
    log_channel,
    content: str,
    card_bytes: bytes,
    dm_recipient: discord.abc.User | None,
    dm_lines: list[str],
) -> None:
    """Retry a rate-limit-capped punishment post once the per-minute bucket frees up.

    Polls every 5s for up to 5 minutes so "log card delayed" (told to staff at
    the call site) is actually true instead of the card silently vanishing.
    """
    waited = 0
    while not _should_post_punishment():
        await asyncio.sleep(5)
        waited += 5
        if waited >= 300:
            print("Punishment log post gave up after 5min still rate-limited — dropping.")
            return
    await _deliver_punishment_payload(log_channel, content, card_bytes, dm_recipient, dm_lines)


async def _post_punishment_card(
    ctx,
    punishment_type: str,
    target: discord.Member,
    reason: str,
    *,
    duration: timedelta | None = None,
    extra_note: str | None = None,
    preview: bool = False,
    punisher: discord.abc.User | None = None,
    finish_command: bool = True,
    skip_dm: bool = False,
):
    moderator = punisher or ctx.author
    try:
        buffer = await build_punishment_card(
            target, moderator, reason, punishment_type, duration=duration
        )
    except Exception as exc:
        print(f"Punishment card build failed ({punishment_type}): {exc}")
        await ctx.send(f"Punishment card failed: {exc}", delete_after=12)
        return False

    card_bytes = buffer.getvalue()
    label = PUNISHMENT_LABELS[punishment_type]
    content = f"New Punishment: **{label}** -> {target.mention}"
    if preview:
        content += " *(preview)*"
    if duration:
        content += f" ({_format_duration(duration)})"
    if extra_note:
        content += f" {extra_note}"

    log_channel = await _get_punishment_log_channel(ctx.guild)
    if log_channel is None:
        await _finish_staff_command(ctx, False)
        return False

    dm_recipient = ctx.author if preview else target
    if skip_dm:
        dm_recipient = None  # already DMed (bans: before the ban, see _send_ban_dm)
    dm_lines = [
        f"⚠️ **Punishment — {label}**",
        f"**Server:** {ctx.guild.name}",
        f"**Reason:** {reason}",
    ]
    if preview:
        dm_lines.insert(0, "*(Preview — hedha ma howach punishment 7a9i9i)*")
    if duration:
        dm_lines.append(f"**Duration:** {_format_duration(duration)}")
    if extra_note:
        dm_lines.append(extra_note)

    if not preview and not _should_post_punishment():
        print(f"Punishment log post capped ({PUNISHMENT_POST_CAP}/min) for {target.id} — queued for retry.")
        await ctx.send(
            "Punishment applied — log card queued (rate limit protection), posting shortly.",
            delete_after=12,
        )
        if finish_command:
            await _finish_staff_command(ctx, True, log_channel)
        asyncio.create_task(
            _deliver_punishment_payload_delayed(log_channel, content, card_bytes, dm_recipient, dm_lines)
        )
        return True

    delivered = await _deliver_punishment_payload(log_channel, content, card_bytes, dm_recipient, dm_lines)
    if not delivered:
        await _finish_staff_command(ctx, False, log_channel)
        return False

    if finish_command:
        await _finish_staff_command(ctx, True, log_channel)
    return True


async def _send_ban_dm(guild: discord.Guild, member: discord.Member, moderator, reason: str):
    """DM the ban card BEFORE banning: once banned, Discord no longer lets the bot DM them.

    Returns the DM message (so it can be deleted if the ban then fails), or None.
    """
    if member.bot:
        return None
    try:
        buffer = await build_punishment_card(member, moderator, reason, "ban")
        lines = [
            f"⚠️ **Punishment — {PUNISHMENT_LABELS['ban']}**",
            f"**Server:** {guild.name}",
            f"**Reason:** {reason}",
            "**Duration:** Permanent",
        ]
        return await asyncio.wait_for(
            member.send("\n".join(lines), file=discord.File(buffer, filename="punishment.png")),
            timeout=8,
        )
    except discord.Forbidden:
        print(f"Ban DM blocked for {member.id} (DMs closed)")
    except Exception as exc:
        print(f"Ban DM failed for {member.id}: {exc}")
    return None


async def _undo_ban_dm(dm_message) -> None:
    """The ban failed after the DM went out: remove the DM so it doesn't lie."""
    if dm_message is None:
        return
    try:
        await dm_message.delete()
    except discord.HTTPException:
        pass


def _punishment_staff_check():
    async def predicate(ctx):
        if _is_punishment_staff(ctx.author):
            return True
        await ctx.send("You need staff permissions to use punishment commands.", delete_after=8)
        return False

    return commands.check(predicate)



@bot.command(name="clear", aliases=["purge", "clean"])
@commands.has_permissions(manage_messages=True)
@commands.bot_has_permissions(manage_messages=True, read_message_history=True)
async def clear_cmd(ctx, amount: int = 10):
    """Delete recent messages. Usage: ?clear or ?clear 20"""
    if not isinstance(ctx.channel, discord.TextChannel):
        return await ctx.send("Use this command in a text channel.", delete_after=8)

    if amount < 1:
        return await ctx.send("Amount must be at least **1**.", delete_after=8)
    if amount > 100:
        amount = 100

    try:
        deleted = await ctx.channel.purge(limit=amount)
    except discord.Forbidden:
        return await ctx.send(
            "I need **Manage Messages** and **Read Message History** in this channel.",
            delete_after=10,
        )
    except discord.HTTPException as exc:
        return await ctx.send(f"Could not clear messages: {exc.text}", delete_after=10)

    note = ""
    if len(deleted) < amount:
        note = " (some messages may be older than 14 days — Discord blocks bulk delete.)"

    await ctx.send(
        f"🧹 Deleted **{len(deleted)}** message(s).{note}",
        delete_after=6,
    )


# ---------------------------------------------------------------------------
# Punishment panel — button+modal UI, and the slash (/ban, /timeout, ...)
# commands further below, both over the same helpers (_post_punishment_card,
# _can_punish_target, _apply_chat_mute, ...) so they stay in sync forever.
# There is no ?ban/?timeout/etc. prefix version — punishment actions are
# / and panel-button only.
# ---------------------------------------------------------------------------

_MEMBER_INPUT_RE = re.compile(r"^<@!?(\d+)>$")


def _resolve_member_input(guild: discord.Guild | None, raw: str | None) -> discord.Member | None:
    if not guild or not raw:
        return None
    raw = raw.strip()
    match = _MEMBER_INPUT_RE.match(raw)
    id_str = match.group(1) if match else (raw if raw.isdigit() else None)
    if id_str is None:
        return None
    try:
        return guild.get_member(int(id_str))
    except ValueError:
        return None


class _PanelNullMessage:
    """Stand-in for ctx.message — the punishment helpers react to / delete the
    invoking command message, but a modal submission has no message to touch."""

    async def add_reaction(self, *_args, **_kwargs):
        pass

    async def delete(self, *_args, **_kwargs):
        pass


class _PanelCtx:
    """Minimal ctx.author/ctx.guild/ctx.send shim so _post_punishment_card and
    _finish_staff_command (written for prefix-command ctx objects) work unchanged
    when called from a punishment-panel modal submission."""

    def __init__(self, interaction: discord.Interaction):
        self.interaction = interaction
        self.author = interaction.user
        self.guild = interaction.guild
        self.channel = interaction.channel
        self.message = _PanelNullMessage()

    async def send(self, content=None, **kwargs):
        kwargs.pop("delete_after", None)
        kwargs.setdefault("ephemeral", True)
        if not self.interaction.response.is_done():
            await self.interaction.response.send_message(content, **kwargs)
        else:
            await self.interaction.followup.send(content, **kwargs)


class _AutoBanCtx:
    """ctx shim for _post_punishment_card when the bot itself is the punisher:
    no command message to touch, and notices go to the log instead of a channel."""

    def __init__(self, guild: discord.Guild):
        self.author = guild.me
        self.guild = guild
        self.message = _PanelNullMessage()

    async def send(self, content=None, **_kwargs):
        print(f"Auto-ban notice: {content}")


# member id -> monotonic time of the first trap-channel message handled for them.
# Several messages sent in a burst are dispatched concurrently, and Discord answers a
# second ban of an already banned user with success, so without this each message
# would post its own punishment card.
_auto_ban_seen: dict[int, float] = {}
AUTO_BAN_DEDUP_SECONDS = 300


async def _auto_ban_trap_channel(message: discord.Message) -> bool:
    """Ban whoever writes in AUTO_BAN_CHANNEL_ID. Returns True when the message was handled
    (the caller must not process it any further), False for messages we leave alone."""
    channel = message.channel
    if (
        getattr(channel, "id", None) != AUTO_BAN_CHANNEL_ID
        and getattr(channel, "parent_id", None) != AUTO_BAN_CHANNEL_ID  # threads in the channel
    ):
        return False
    guild = message.guild
    member = message.author
    if guild is None or member.bot or not isinstance(member, discord.Member):
        return False
    if _is_ban_timeout_immune(member):
        return False

    now = time.monotonic()
    for user_id, seen_at in list(_auto_ban_seen.items()):
        if now - seen_at > AUTO_BAN_DEDUP_SECONDS:
            del _auto_ban_seen[user_id]
    already_handled = member.id in _auto_ban_seen
    _auto_ban_seen[member.id] = now  # no await before this line: the check above is atomic

    banned = False
    if not already_handled:
        dm_message = await _send_ban_dm(guild, member, guild.me, AUTO_BAN_REASON)
        try:
            await guild.ban(member, reason=AUTO_BAN_REASON, delete_message_seconds=0)
            banned = True
        except discord.Forbidden:
            print(f"Auto-ban: cannot ban {member} ({member.id}) — role above the bot or missing Ban Members.")
        except discord.HTTPException as exc:
            print(f"Auto-ban failed for {member.id}: {exc.text}")
        if not banned:
            await _undo_ban_dm(dm_message)

    try:
        await message.delete()
    except discord.NotFound:
        pass
    except discord.Forbidden:
        print(f"Auto-ban: cannot delete message in {channel.id} (missing Manage Messages)")
    except discord.HTTPException as exc:
        print(f"Auto-ban: message delete failed: {exc.text}")

    if banned:
        try:
            await _post_punishment_card(_AutoBanCtx(guild), "ban", member, AUTO_BAN_REASON, skip_dm=True)
        except Exception as exc:
            print(f"Auto-ban punishment card failed for {member.id}: {exc}")
    return True


class PanelBanModal(discord.ui.Modal, title="Ban Member"):
    member_input = discord.ui.TextInput(label="User ID or @mention", max_length=100)
    reason_input = discord.ui.TextInput(
        label="Reason", style=discord.TextStyle.paragraph, required=False, max_length=400
    )

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        member = _resolve_member_input(interaction.guild, self.member_input.value)
        if member is None:
            return await interaction.followup.send("❌ Ma l9itch had el membre (mention wla ID s7i7).", ephemeral=True)

        moderator = interaction.user
        if not moderator.guild_permissions.ban_members:
            return await interaction.followup.send("You need **Ban Members** permission.", ephemeral=True)
        if not _can_punish_target(moderator, member):
            return await interaction.followup.send("You cannot punish this member.", ephemeral=True)
        if _is_ban_timeout_immune(member):
            return await interaction.followup.send("❌ Ma tnajemch tbani had el membre (role protégé).", ephemeral=True)
        if not interaction.guild.me.guild_permissions.ban_members:
            return await interaction.followup.send("I need **Ban Members** permission.", ephemeral=True)

        reason = self.reason_input.value or "No reason provided"
        dm_message = await _send_ban_dm(interaction.guild, member, moderator, reason)
        try:
            await member.ban(reason=f"{moderator}: {reason}", delete_message_seconds=0)
        except discord.Forbidden:
            await _undo_ban_dm(dm_message)
            return await interaction.followup.send("I cannot ban this member.", ephemeral=True)
        except discord.HTTPException as exc:
            await _undo_ban_dm(dm_message)
            return await interaction.followup.send(f"Ban failed: {exc.text}", ephemeral=True)

        ok = await _post_punishment_card(_PanelCtx(interaction), "ban", member, reason, skip_dm=True)
        if ok:
            await interaction.followup.send(f"✅ Ban applied to {member.mention}.", ephemeral=True)


class PanelTimeoutModal(discord.ui.Modal, title="Timeout Member"):
    member_input = discord.ui.TextInput(label="User ID or @mention", max_length=100)
    duration_input = discord.ui.TextInput(label="Duration (e.g. 30m, 2h, 1d)", max_length=20)
    reason_input = discord.ui.TextInput(
        label="Reason", style=discord.TextStyle.paragraph, required=False, max_length=400
    )

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        member = _resolve_member_input(interaction.guild, self.member_input.value)
        if member is None:
            return await interaction.followup.send("❌ Ma l9itch had el membre (mention wla ID s7i7).", ephemeral=True)

        moderator = interaction.user
        if not moderator.guild_permissions.moderate_members:
            return await interaction.followup.send("You need **Moderate Members** permission.", ephemeral=True)
        if not _can_punish_target(moderator, member):
            return await interaction.followup.send("You cannot punish this member.", ephemeral=True)
        if _is_ban_timeout_immune(member):
            return await interaction.followup.send("❌ Ma tnajemch ttimeouti had el membre (role protégé).", ephemeral=True)

        delta = _parse_duration(self.duration_input.value)
        if not delta or delta > MAX_TIMEOUT:
            return await interaction.followup.send("Invalid duration. Example: `30m`, `2h`, `1d` (max 28 days).", ephemeral=True)

        reason = self.reason_input.value or "No reason provided"
        until = discord.utils.utcnow() + delta
        try:
            await member.timeout(until, reason=f"{moderator}: {reason}")
        except discord.Forbidden:
            return await interaction.followup.send("I cannot timeout this member.", ephemeral=True)
        except discord.HTTPException as exc:
            return await interaction.followup.send(f"Timeout failed: {exc.text}", ephemeral=True)

        ok = await _post_punishment_card(_PanelCtx(interaction), "timeout", member, reason, duration=delta)
        if ok:
            await interaction.followup.send(f"✅ Timeout applied to {member.mention}.", ephemeral=True)


class PanelChatMuteModal(discord.ui.Modal, title="Chat Mute Member"):
    member_input = discord.ui.TextInput(label="User ID or @mention", max_length=100)
    duration_input = discord.ui.TextInput(label="Duration (e.g. 30m, 2h, 1d)", max_length=20)
    reason_input = discord.ui.TextInput(
        label="Reason", style=discord.TextStyle.paragraph, required=False, max_length=400
    )

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        member = _resolve_member_input(interaction.guild, self.member_input.value)
        if member is None:
            return await interaction.followup.send("❌ Ma l9itch had el membre (mention wla ID s7i7).", ephemeral=True)

        moderator = interaction.user
        if not moderator.guild_permissions.moderate_members:
            return await interaction.followup.send("You need **Moderate Members** permission.", ephemeral=True)
        if not _can_punish_target(moderator, member):
            return await interaction.followup.send("You cannot punish this member.", ephemeral=True)
        if _is_ban_timeout_immune(member):
            return await interaction.followup.send("❌ Ma tnajemch t-chat-mute had el membre (role protégé).", ephemeral=True)

        delta = _parse_duration(self.duration_input.value)
        if not delta or delta > MAX_TIMEOUT:
            return await interaction.followup.send("Invalid duration. Example: `30m`, `2h`, `1d` (max 28 days).", ephemeral=True)

        reason = self.reason_input.value or "No reason provided"
        try:
            await _apply_chat_mute(member, delta, moderator, reason)
        except discord.Forbidden:
            return await interaction.followup.send("I cannot mute this member (check **Manage Roles** / hierarchy).", ephemeral=True)
        except discord.HTTPException as exc:
            return await interaction.followup.send(f"Chat mute failed: {exc.text}", ephemeral=True)

        ok = await _post_punishment_card(_PanelCtx(interaction), "chatmute", member, reason, duration=delta)
        if ok:
            await interaction.followup.send(f"✅ Chat mute applied to {member.mention}.", ephemeral=True)


class PanelVoiceMuteModal(discord.ui.Modal, title="Voice Mute Member"):
    member_input = discord.ui.TextInput(label="User ID or @mention", max_length=100)
    duration_input = discord.ui.TextInput(label="Duration (e.g. 30m, 2h, 1d)", max_length=20)
    reason_input = discord.ui.TextInput(
        label="Reason", style=discord.TextStyle.paragraph, required=False, max_length=400
    )

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        member = _resolve_member_input(interaction.guild, self.member_input.value)
        if member is None:
            return await interaction.followup.send("❌ Ma l9itch had el membre (mention wla ID s7i7).", ephemeral=True)

        moderator = interaction.user
        if not moderator.guild_permissions.moderate_members:
            return await interaction.followup.send("You need **Moderate Members** permission.", ephemeral=True)
        if not _can_punish_target(moderator, member):
            return await interaction.followup.send("You cannot punish this member.", ephemeral=True)
        if _is_ban_timeout_immune(member):
            return await interaction.followup.send("❌ Ma tnajemch t-voice-mute had el membre (role protégé).", ephemeral=True)

        delta = _parse_duration(self.duration_input.value)
        if not delta or delta > MAX_TIMEOUT:
            return await interaction.followup.send("Invalid duration. Example: `30m`, `2h`, `1d` (max 28 days).", ephemeral=True)

        reason = self.reason_input.value or "No reason provided"
        mute_reason = f"{moderator}: {reason}"
        try:
            await _safe_add_roles(member, [VOICE_MUTE_ROLE_ID], reason=mute_reason)
            await _enforce_voice_mute_state(member, reason=mute_reason)
        except discord.Forbidden:
            return await interaction.followup.send("I cannot voice-mute this member (check **Manage Roles** / hierarchy).", ephemeral=True)
        except discord.HTTPException as exc:
            return await interaction.followup.send(f"Voice mute failed: {exc.text}", ephemeral=True)

        ok = await _post_punishment_card(_PanelCtx(interaction), "voicemute", member, reason, duration=delta)
        if ok:
            await interaction.followup.send(f"✅ Voice mute applied to {member.mention}.", ephemeral=True)


class PanelWarnModal(discord.ui.Modal, title="Warn Member"):
    member_input = discord.ui.TextInput(label="User ID or @mention", max_length=100)
    reason_input = discord.ui.TextInput(
        label="Reason", style=discord.TextStyle.paragraph, required=False, max_length=400
    )

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        member = _resolve_member_input(interaction.guild, self.member_input.value)
        if member is None:
            return await interaction.followup.send("❌ Ma l9itch had el membre (mention wla ID s7i7).", ephemeral=True)

        moderator = interaction.user
        # Staff can warn anyone, Head Admin and server owner included (no hierarchy/immunity check).
        if not _can_warn_target(moderator, member):
            return await interaction.followup.send("You cannot warn this member.", ephemeral=True)

        reason = self.reason_input.value or "No reason provided"
        ctx = _PanelCtx(interaction)

        count = _add_warning(member.id)
        await _apply_warn_consequences(member, count, moderator, reason)

        card_note = f"**({count}/{MAX_WARNS_BEFORE_MUTE})**"
        is_warn_3 = count >= MAX_WARNS_BEFORE_MUTE
        if is_warn_3:
            _clear_warnings(member.id)
            card_note = f"**({MAX_WARNS_BEFORE_MUTE}/{MAX_WARNS_BEFORE_MUTE})**"

        ok = await _post_punishment_card(
            ctx, "warn", member, reason, extra_note=card_note, finish_command=not is_warn_3
        )

        if is_warn_3:
            bot_member = interaction.guild.me
            warn3_reason = "3 warn"
            await _post_punishment_card(
                ctx, "chatmute", member, warn3_reason, duration=WARN_3_MUTE_DURATION,
                punisher=bot_member, finish_command=False,
            )
            await _post_punishment_card(
                ctx, "voicemute", member, warn3_reason, duration=WARN_3_MUTE_DURATION,
                punisher=bot_member, finish_command=True,
            )

        if ok:
            await interaction.followup.send(
                f"✅ Warn applied to {member.mention} ({count}/{MAX_WARNS_BEFORE_MUTE}).", ephemeral=True
            )


class PanelWarningsModal(discord.ui.Modal, title="Check Warnings"):
    member_input = discord.ui.TextInput(label="User ID or @mention", max_length=100)

    async def on_submit(self, interaction: discord.Interaction):
        member = _resolve_member_input(interaction.guild, self.member_input.value)
        if member is None:
            return await interaction.response.send_message("❌ Ma l9itch had el membre (mention wla ID s7i7).", ephemeral=True)
        count = _get_warning_count(member.id)
        await interaction.response.send_message(
            f"{member.mention} has **{count}/{MAX_WARNS_BEFORE_MUTE}** warning(s).", ephemeral=True
        )


class PanelClearWarnModal(discord.ui.Modal, title="Clear Warnings"):
    member_input = discord.ui.TextInput(label="User ID or @mention", max_length=100)
    amount_input = discord.ui.TextInput(
        label="Amount ('all' or a number)", required=False, max_length=10, placeholder="all"
    )

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        member = _resolve_member_input(interaction.guild, self.member_input.value)
        if member is None:
            return await interaction.followup.send("❌ Ma l9itch had el membre (mention wla ID s7i7).", ephemeral=True)
        if member.bot:
            return await interaction.followup.send("Bots cannot have warnings.", ephemeral=True)
        if not _can_punish_target(interaction.user, member):
            return await interaction.followup.send("You cannot manage this member's warnings.", ephemeral=True)

        current = _get_warning_count(member.id)
        if current == 0:
            return await interaction.followup.send(f"{member.mention} has no warnings.", ephemeral=True)

        token = (self.amount_input.value or "all").strip().lower()
        if token == "all":
            _clear_warnings(member.id)
            remaining = 0
            msg = f"All warnings cleared for {member.mention} (was **{current}/{MAX_WARNS_BEFORE_MUTE}**)."
        else:
            try:
                remove_count = int(token)
            except ValueError:
                return await interaction.followup.send("Amount must be `all` or a number.", ephemeral=True)
            if remove_count <= 0:
                return await interaction.followup.send("Amount must be at least 1.", ephemeral=True)
            for _ in range(min(remove_count, current)):
                _remove_warning(member.id)
            remaining = _get_warning_count(member.id)
            msg = (
                f"Removed **{min(remove_count, current)}** warning(s) from {member.mention}. "
                f"Now **{remaining}/{MAX_WARNS_BEFORE_MUTE}**."
            )

        try:
            await _sync_warn_roles_after_count(member, remaining, interaction.user, reason="Warnings cleared")
        except Exception as exc:
            print(f"Panel clearwarn role sync failed for {member.id}: {exc}")
            msg += "\n⚠️ Counter updated, but some roles/mutes could not be removed."

        await interaction.followup.send(f"✅ {msg}", ephemeral=True)


class PanelUntimeoutModal(discord.ui.Modal, title="Remove Chat Mute"):
    member_input = discord.ui.TextInput(label="User ID or @mention", max_length=100)
    reason_input = discord.ui.TextInput(label="Reason", required=False, max_length=200)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        member = _resolve_member_input(interaction.guild, self.member_input.value)
        if member is None:
            return await interaction.followup.send("❌ Ma l9itch had el membre (mention wla ID s7i7).", ephemeral=True)

        moderator = interaction.user
        if not moderator.guild_permissions.moderate_members:
            return await interaction.followup.send("You need **Moderate Members** permission.", ephemeral=True)
        if not _can_punish_target(moderator, member):
            return await interaction.followup.send("You cannot punish this member.", ephemeral=True)
        if not _is_chat_muted(member):
            return await interaction.followup.send(f"{member.mention} is not chat-muted.", ephemeral=True)

        reason = self.reason_input.value or "Chat mute removed"
        try:
            await _remove_chat_mute(member, moderator, reason=reason)
        except discord.Forbidden:
            return await interaction.followup.send("I cannot remove chat mute (check **Manage Roles** / hierarchy).", ephemeral=True)
        except discord.HTTPException as exc:
            return await interaction.followup.send(f"Untimeout failed: {exc.text}", ephemeral=True)

        await interaction.followup.send(f"✅ Chat mute removed for {member.mention}.", ephemeral=True)


class PanelUnmuteModal(discord.ui.Modal, title="Remove Voice Mute"):
    member_input = discord.ui.TextInput(label="User ID or @mention", max_length=100)
    reason_input = discord.ui.TextInput(label="Reason", required=False, max_length=200)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        member = _resolve_member_input(interaction.guild, self.member_input.value)
        if member is None:
            return await interaction.followup.send("❌ Ma l9itch had el membre (mention wla ID s7i7).", ephemeral=True)

        moderator = interaction.user
        if not moderator.guild_permissions.moderate_members:
            return await interaction.followup.send("You need **Moderate Members** permission.", ephemeral=True)
        if not _can_punish_target(moderator, member):
            return await interaction.followup.send("You cannot punish this member.", ephemeral=True)
        if not _is_voice_muted(member):
            return await interaction.followup.send(f"{member.mention} is not voice-muted.", ephemeral=True)

        reason = self.reason_input.value or "Voice mute removed"
        try:
            await _remove_voice_mute(member, moderator, reason=reason)
        except discord.Forbidden:
            return await interaction.followup.send("I cannot remove voice mute (check **Manage Roles** / hierarchy).", ephemeral=True)
        except discord.HTTPException as exc:
            return await interaction.followup.send(f"Unmute failed: {exc.text}", ephemeral=True)

        await interaction.followup.send(f"✅ Voice mute removed for {member.mention}.", ephemeral=True)


class PunishmentPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def _gate(self, interaction: discord.Interaction) -> bool:
        if not isinstance(interaction.user, discord.Member) or not _is_punishment_staff(interaction.user):
            await interaction.response.send_message(
                "You need staff permissions to use punishment commands.", ephemeral=True
            )
            return False
        return True

    @discord.ui.button(label="Ban", emoji="🔨", style=discord.ButtonStyle.danger, custom_id="legends_panel:ban", row=0)
    async def ban_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._gate(interaction):
            await interaction.response.send_modal(PanelBanModal())

    @discord.ui.button(label="Timeout", emoji="⏱️", style=discord.ButtonStyle.secondary, custom_id="legends_panel:timeout", row=0)
    async def timeout_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._gate(interaction):
            await interaction.response.send_modal(PanelTimeoutModal())

    @discord.ui.button(label="Chat Mute", emoji="🔇", style=discord.ButtonStyle.secondary, custom_id="legends_panel:chatmute", row=0)
    async def chatmute_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._gate(interaction):
            await interaction.response.send_modal(PanelChatMuteModal())

    @discord.ui.button(label="Voice Mute", emoji="🔈", style=discord.ButtonStyle.secondary, custom_id="legends_panel:voicemute", row=0)
    async def voicemute_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._gate(interaction):
            await interaction.response.send_modal(PanelVoiceMuteModal())

    @discord.ui.button(label="Warn", emoji="⚠️", style=discord.ButtonStyle.primary, custom_id="legends_panel:warn", row=0)
    async def warn_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._gate(interaction):
            await interaction.response.send_modal(PanelWarnModal())

    @discord.ui.button(label="Warnings", emoji="📋", style=discord.ButtonStyle.secondary, custom_id="legends_panel:warnings", row=1)
    async def warnings_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._gate(interaction):
            await interaction.response.send_modal(PanelWarningsModal())

    @discord.ui.button(label="Clear Warn", emoji="🧹", style=discord.ButtonStyle.secondary, custom_id="legends_panel:clearwarn", row=1)
    async def clearwarn_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._gate(interaction):
            await interaction.response.send_modal(PanelClearWarnModal())

    @discord.ui.button(label="Untimeout", emoji="🔓", style=discord.ButtonStyle.success, custom_id="legends_panel:untimeout", row=1)
    async def untimeout_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._gate(interaction):
            await interaction.response.send_modal(PanelUntimeoutModal())

    @discord.ui.button(label="Unmute", emoji="🔊", style=discord.ButtonStyle.success, custom_id="legends_panel:unmute", row=1)
    async def unmute_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._gate(interaction):
            await interaction.response.send_modal(PanelUnmuteModal())


def _build_punishment_panel_embed() -> discord.Embed:
    return discord.Embed(
        title="🛡️ Moderation Panel",
        description=(
            "Staff only. Click a button, type the member's **ID or @mention** "
            "and a reason — no need to remember the `!` commands.\n\n"
            "🔨 **Ban** · ⏱️ **Timeout** · 🔇 **Chat Mute** · 🔈 **Voice Mute** · ⚠️ **Warn**\n"
            "📋 **Warnings** (check count) · 🧹 **Clear Warn** · 🔓 **Untimeout** · 🔊 **Unmute**"
        ),
        color=discord.Color.from_rgb(88, 101, 242),
    ).set_footer(text="Legends Tunisia — Moderation Panel")


@bot.command(name="moderationpanel")
@commands.has_permissions(manage_guild=True)
async def moderation_panel_cmd(ctx):
    """Post the Moderation panel (Ban/Timeout/Mute/Warn buttons)."""
    await ctx.send(embed=_build_punishment_panel_embed(), view=PunishmentPanelView())


@bot.command(name="testpunishment", aliases=["testpunish"])
@_punishment_staff_check()
async def test_punishment_cmd(
    ctx,
    punishment_type: str,
    member: discord.Member = None,
    *,
    reason: str = "Test punishment",
):
    """Preview a punishment card in the punishment log channel."""
    target = member or ctx.author
    punishment_type = punishment_type.lower()
    if punishment_type not in PUNISHMENT_LABELS:
        types_list = ", ".join(PUNISHMENT_LABELS)
        return await ctx.send(f"Unknown type. Use one of: `{types_list}`", delete_after=10)

    await _post_punishment_card(ctx, punishment_type, target, reason, preview=True)


# ---------------------------------------------------------------------------
# Admin panel — one button per staff/admin command below. Every button calls
# the exact same .callback() as its ?command (single source of truth, no
# copy-pasted logic), through the same _PanelCtx shim the punishment panel
# uses. Calling .callback() directly skips discord.py's own check/decorator
# machinery, so any permission a command normally gets from a decorator
# (@commands.has_permissions, @_punishment_staff_check) is re-checked by hand
# here first. Commands whose own permission check already lives inline in the
# function body (giveaway / stop / kickuser) don't need a hand-check — the
# command re-validates itself either way.
# Ban/Timeout/Mute/Warn stay on their own dedicated ?moderationpanel —
# not duplicated here.
# ---------------------------------------------------------------------------


class AdminSyncRolesModal(discord.ui.Modal, title="Sync Roles"):
    member_input = discord.ui.TextInput(
        label="User ID or @mention (optional)", required=False, max_length=100
    )

    async def on_submit(self, interaction: discord.Interaction):
        if not await _slash_manage_guild_gate(interaction):
            return
        member = None
        raw = self.member_input.value.strip()
        if raw:
            member = _resolve_member_input(interaction.guild, raw)
            if member is None:
                return await interaction.response.send_message(
                    "❌ Ma l9itch had el membre (mention wla ID s7i7).", ephemeral=True
                )
        await interaction.response.defer(ephemeral=True)
        await sync_roles_cmd.callback(_PanelCtx(interaction), member)


class AdminTestWelcomeModal(discord.ui.Modal, title="Test Welcome Card"):
    member_input = discord.ui.TextInput(
        label="User ID or @mention (optional)", required=False, max_length=100
    )

    async def on_submit(self, interaction: discord.Interaction):
        if not await _slash_manage_guild_gate(interaction):
            return
        member = None
        raw = self.member_input.value.strip()
        if raw:
            member = _resolve_member_input(interaction.guild, raw)
            if member is None:
                return await interaction.response.send_message(
                    "❌ Ma l9itch had el membre (mention wla ID s7i7).", ephemeral=True
                )
        await interaction.response.defer(ephemeral=True)
        await test_welcome_cmd.callback(_PanelCtx(interaction), member)


class AdminKickGiveawayModal(discord.ui.Modal, title="Kick From Giveaway"):
    member_input = discord.ui.TextInput(label="User ID or @mention", max_length=100)

    async def on_submit(self, interaction: discord.Interaction):
        member = _resolve_member_input(interaction.guild, self.member_input.value)
        if member is None:
            return await interaction.response.send_message(
                "❌ Ma l9itch had el membre (mention wla ID s7i7).", ephemeral=True
            )
        await interaction.response.defer(ephemeral=True)
        await kickuser_giveaway_cmd.callback(_PanelCtx(interaction), member)


class AdminTestPunishmentModal(discord.ui.Modal, title="Test Punishment Card"):
    type_input = discord.ui.TextInput(label="Type", placeholder=", ".join(PUNISHMENT_LABELS), max_length=20)
    member_input = discord.ui.TextInput(
        label="User ID or @mention (optional)", required=False, max_length=100
    )
    reason_input = discord.ui.TextInput(label="Reason", required=False, max_length=200)

    async def on_submit(self, interaction: discord.Interaction):
        if not isinstance(interaction.user, discord.Member) or not _is_punishment_staff(interaction.user):
            return await interaction.response.send_message(
                "You need staff permissions to use this.", ephemeral=True
            )
        punishment_type = self.type_input.value.strip().lower()
        if punishment_type not in PUNISHMENT_LABELS:
            types_list = ", ".join(PUNISHMENT_LABELS)
            return await interaction.response.send_message(f"Unknown type. Use one of: `{types_list}`", ephemeral=True)

        member = None
        raw = self.member_input.value.strip()
        if raw:
            member = _resolve_member_input(interaction.guild, raw)
            if member is None:
                return await interaction.response.send_message(
                    "❌ Ma l9itch had el membre (mention wla ID s7i7).", ephemeral=True
                )

        await interaction.response.defer(ephemeral=True)
        await test_punishment_cmd.callback(
            _PanelCtx(interaction), punishment_type, member, reason=self.reason_input.value or "Test punishment"
        )


class AdminPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Check Join/Create", emoji="🔍", style=discord.ButtonStyle.secondary, custom_id="legends_adminpanel:checkjoincreate", row=0)
    async def checkjoincreate_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await _slash_manage_guild_gate(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        await check_join_create_cmd.callback(_PanelCtx(interaction))

    @discord.ui.button(label="Check Ticket Category", emoji="🎫", style=discord.ButtonStyle.secondary, custom_id="legends_adminpanel:checkticketcategory", row=0)
    async def checkticketcategory_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await _slash_manage_guild_gate(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        await check_ticket_category_cmd.callback(_PanelCtx(interaction))

    @discord.ui.button(label="Set Notifications", emoji="🔔", style=discord.ButtonStyle.secondary, custom_id="legends_adminpanel:setnotifications", row=0)
    async def setnotifications_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await _slash_manage_guild_gate(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        await set_notifications_cmd.callback(_PanelCtx(interaction))

    @discord.ui.button(label="Sync Roles", emoji="🔄", style=discord.ButtonStyle.primary, custom_id="legends_adminpanel:syncroles", row=1)
    async def syncroles_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await _slash_manage_guild_gate(interaction):
            return
        await interaction.response.send_modal(AdminSyncRolesModal())

    @discord.ui.button(label="Test Welcome", emoji="👋", style=discord.ButtonStyle.secondary, custom_id="legends_adminpanel:testwelcome", row=1)
    async def testwelcome_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await _slash_manage_guild_gate(interaction):
            return
        await interaction.response.send_modal(AdminTestWelcomeModal())

    @discord.ui.button(label="Start Giveaway", emoji="🎁", style=discord.ButtonStyle.success, custom_id="legends_adminpanel:giveaway", row=2)
    async def giveaway_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        await giveaway_cmd.callback(_PanelCtx(interaction))

    @discord.ui.button(label="Stop Giveaway", emoji="🛑", style=discord.ButtonStyle.danger, custom_id="legends_adminpanel:stopgiveaway", row=2)
    async def stopgiveaway_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        await stop_giveaway_cmd.callback(_PanelCtx(interaction))

    @discord.ui.button(label="Kick (Giveaway)", emoji="🚫", style=discord.ButtonStyle.secondary, custom_id="legends_adminpanel:kickgiveaway", row=2)
    async def kickgiveaway_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(AdminKickGiveawayModal())

    @discord.ui.button(label="Test Punishment", emoji="🧪", style=discord.ButtonStyle.secondary, custom_id="legends_adminpanel:testpunishment", row=3)
    async def testpunishment_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.user, discord.Member) or not _is_punishment_staff(interaction.user):
            return await interaction.response.send_message(
                "You need staff permissions to use this.", ephemeral=True
            )
        await interaction.response.send_modal(AdminTestPunishmentModal())


def _build_admin_panel_embed() -> discord.Embed:
    return discord.Embed(
        title="🛠️ Staff Panel",
        description=(
            "Staff only. Click a button — modal ken lel commandes eli lazmouhom input.\n\n"
            "🔍 **Check Join/Create** · 🎫 **Check Ticket Category** · 🔔 **Set Notifications**\n"
            "🔄 **Sync Roles** · 👋 **Test Welcome**\n"
            "🎁 **Start Giveaway** · 🛑 **Stop Giveaway** · 🚫 **Kick (Giveaway)**\n"
            "🧪 **Test Punishment**\n\n"
            "Punishment (Ban/Timeout/Mute/Warn) → `?moderationpanel`."
        ),
        color=discord.Color.from_rgb(88, 101, 242),
    ).set_footer(text="Legends Tunisia — Staff Panel")


@bot.command(name="staffpanel")
@commands.has_permissions(manage_guild=True)
async def staff_panel_cmd(ctx):
    """Post the Staff panel (Sync Roles/Giveaway/Diagnostics/... buttons)."""
    await ctx.send(embed=_build_admin_panel_embed(), view=AdminPanelView())


# ---------------------------------------------------------------------------
# Verify panel — staff clicks ✅ Verify, fills member/age/gender in a modal.
# The bot removes Not Verified and gives Male Verified (BOY_ROLE_ID) or
# Female Verified (GIRL_ROLE_ID), then posts an audit embed to the
# verification result log channel.
# ---------------------------------------------------------------------------

VERIFY_PANEL_TITLE = "✅ Verification Panel"


def _normalize_gender_input(raw: str) -> str | None:
    value = (raw or "").strip().lower()
    if value in ("m", "male", "boy", "homme", "garcon", "garçon"):
        return "male"
    if value in ("f", "female", "girl", "femme", "fille"):
        return "female"
    return None


def _build_verify_result_embed(
    member: discord.Member,
    *,
    age: int,
    gender: str,
    source: str,
    moderator: discord.abc.User,
    role: discord.Role,
) -> discord.Embed:
    gender_label = "👦 Male" if gender == "male" else "👧 Female"
    embed = discord.Embed(
        title="✅ Member Verified",
        description=f"{member.mention} (`{member.name}`)",
        color=discord.Color.green(),
        timestamp=discord.utils.utcnow(),
    )
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name="Age", value=str(age), inline=True)
    embed.add_field(name="Gender", value=gender_label, inline=True)
    embed.add_field(name="Role Given", value=role.mention, inline=True)
    embed.add_field(name="Account Created", value=discord.utils.format_dt(member.created_at, style="R"), inline=True)
    embed.add_field(
        name="Joined Server",
        value=discord.utils.format_dt(member.joined_at, style="R") if member.joined_at else "Unknown",
        inline=True,
    )
    embed.add_field(name="How they found us", value=source or "Not answered", inline=False)
    embed.set_footer(text=f"Verified by {moderator}")
    return embed


class VerifyModal(discord.ui.Modal, title="Verify Member"):
    member_input = discord.ui.TextInput(label="User ID or @mention", max_length=100)
    age_input = discord.ui.TextInput(label="Age", max_length=3, placeholder="e.g. 16")
    gender_input = discord.ui.TextInput(label="Gender (M/F)", max_length=10, placeholder="M or F")
    source_input = discord.ui.TextInput(
        label="How did you get to know us?", max_length=200, placeholder="e.g. friend, TikTok, another server..."
    )

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        member = _resolve_member_input(guild, self.member_input.value)
        if member is None:
            return await interaction.followup.send("❌ Ma l9itch had el membre (mention wla ID s7i7).", ephemeral=True)
        if member.bot:
            return await interaction.followup.send("❌ Ma tnajemch tverifi bot.", ephemeral=True)

        age_raw = self.age_input.value.strip()
        if not age_raw.isdigit() or not (1 <= int(age_raw) <= 99):
            return await interaction.followup.send("❌ Age lazem ykoun number s7i7 (1-99).", ephemeral=True)
        age = int(age_raw)

        gender = _normalize_gender_input(self.gender_input.value)
        if gender is None:
            return await interaction.followup.send("❌ Gender lazem tekteb **M** wla **F**.", ephemeral=True)

        source = self.source_input.value.strip()

        target_role = guild.get_role(BOY_ROLE_ID if gender == "male" else GIRL_ROLE_ID)
        if target_role is None:
            return await interaction.followup.send(
                "❌ Ma l9itch role el verified fel serveur (chouf BOY_ROLE_ID/GIRL_ROLE_ID fi bot.py).", ephemeral=True
            )

        not_verified_role = guild.get_role(NOT_VERIFIED_ROLE_ID)
        moderator = interaction.user

        try:
            if not_verified_role and not_verified_role in member.roles:
                await member.remove_roles(not_verified_role, reason=f"Verified by {moderator}")
            if target_role not in member.roles:
                await member.add_roles(target_role, reason=f"Verified by {moderator} (age {age}, {gender})")
        except discord.Forbidden:
            return await interaction.followup.send(
                "❌ Ma3andich permissions bech na3mel role changes (chouf hierarchy mta3 el bot).", ephemeral=True
            )
        except discord.HTTPException as exc:
            return await interaction.followup.send(f"❌ Error: {exc.text}", ephemeral=True)

        embed = _build_verify_result_embed(
            member, age=age, gender=gender, source=source, moderator=moderator, role=target_role
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

        log_channel = guild.get_channel(VERIFY_RESULT_CHANNEL_ID) if VERIFY_RESULT_CHANNEL_ID else None
        if log_channel:
            try:
                await log_channel.send(embed=embed)
            except discord.HTTPException as exc:
                print(f"Verify result log failed: {exc}")


class VerifyPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Verify", emoji="✅", style=discord.ButtonStyle.success, custom_id="legends_panel:verify")
    async def verify_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.user, discord.Member) or not _is_punishment_staff(interaction.user):
            return await interaction.response.send_message(
                "You need staff permissions to verify members.", ephemeral=True
            )
        await interaction.response.send_modal(VerifyModal())


def _build_verify_panel_embed() -> discord.Embed:
    return discord.Embed(
        title=VERIFY_PANEL_TITLE,
        description=(
            "Staff only. Check the member in the voice verification room first, then click "
            "**Verify** and fill in their **ID/mention**, **age**, **gender**, and "
            "**how they found us**.\n\n"
            "The bot removes **Not Verified** and gives **Male Verified** / **Female Verified** automatically."
        ),
        color=discord.Color.from_rgb(87, 242, 135),
    ).set_footer(text="Legends Tunisia — Verification Panel")


def _get_verify_panel_channel(guild: discord.Guild):
    if VERIFY_PANEL_CHANNEL_ID:
        return guild.get_channel(VERIFY_PANEL_CHANNEL_ID)
    return None


async def _ensure_verify_panel(guild: discord.Guild):
    channel = _get_verify_panel_channel(guild)
    if not channel:
        return

    try:
        async for message in channel.history(limit=25):
            if message.author.id != bot.user.id:
                continue
            if not message.embeds:
                continue
            if (message.embeds[0].title or "") == VERIFY_PANEL_TITLE:
                return
    except discord.Forbidden:
        return

    await channel.send(embed=_build_verify_panel_embed(), view=VerifyPanelView())


@bot.command(name="verifypanel")
@commands.has_permissions(manage_guild=True)
async def verify_panel_cmd(ctx):
    """Post the Verify panel (age/gender verification, admin only)."""
    target = ctx.channel
    if VERIFY_PANEL_CHANNEL_ID:
        panel_channel = ctx.guild.get_channel(VERIFY_PANEL_CHANNEL_ID)
        if panel_channel:
            target = panel_channel
    await target.send(embed=_build_verify_panel_embed(), view=VerifyPanelView())
    await ctx.send(f"✅ Verify panel posted in {target.mention}.", delete_after=8)


@bot.event
async def on_message(message):
    if message.author.bot:
        return

    # Trap channel first: a ban beats everything, and ?commands typed there must not run.
    if await _auto_ban_trap_channel(message):
        return

    # Commands first — chat mute must not block ?ping / ?level before processing.
    await bot.process_commands(message)

    if await _enforce_chat_mute(message):
        return

    try:
        await _log_ticket_message_to_staff(message)
    except Exception as exc:
        print(f"Ticket message handler failed: {exc}")


@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.CommandNotFound):
        content = (ctx.message.content or "").strip()
        if content.startswith(COMMAND_PREFIX):
            return await ctx.send(
                f"Commande inconnue. Essaie `{COMMAND_PREFIX}ping` ou tape `/ping` (slash).",
                delete_after=12,
            )
        return

    if isinstance(error, commands.CommandInvokeError):
        error = error.original

    if isinstance(error, commands.BotMissingPermissions):
        missing = ", ".join(f"**{p.replace('_', ' ').title()}**" for p in error.missing_permissions)
        return await ctx.send(f"I need these permissions: {missing}", delete_after=12)

    if isinstance(error, commands.MissingPermissions):
        missing = ", ".join(f"**{p.replace('_', ' ').title()}**" for p in error.missing_permissions)
        return await ctx.send(f"You need: {missing}", delete_after=12)

    if isinstance(error, commands.CheckFailure):
        return

    if isinstance(error, commands.MissingRequiredArgument):
        usage = ctx.command.signature if ctx.command else "?"
        return await ctx.send(f"Missing argument. Usage: `{ctx.prefix}{ctx.command.name} {usage}`", delete_after=10)

    if isinstance(error, commands.MemberNotFound):
        return await ctx.send("Member not found. Mention a valid user.", delete_after=8)

    if isinstance(error, commands.BadArgument):
        return await ctx.send("Invalid command usage.", delete_after=8)

    print(f"Command error in {getattr(ctx.command, 'name', '?')}: {type(error).__name__}: {error}")
    try:
        await ctx.send(f"Command failed: `{type(error).__name__}: {error}`", delete_after=15)
    except discord.HTTPException:
        pass


@bot.event
async def on_member_join(member):
    guild = member.guild
    welcome_channel = guild.get_channel(WELCOME_CHANNEL_ID)

    await _assign_join_roles(member)

    if not welcome_channel:
        return

    if not _should_post_welcome():
        print(f"Welcome card skipped for {member.id} (cap {WELCOME_POST_CAP}/min).")
        try:
            await welcome_channel.send(
                content=f"Welcome {member.mention}! The glamorous combatant has landed in **{guild.name}**!"
            )
        except discord.HTTPException as exc:
            if exc.status == 429:
                print("Welcome fallback message skipped (rate limited).")
        return

    try:
        buffer = await build_welcome_card(member)
        embed_welcome = discord.Embed(
            title="GLORIOUS ARRIVAL!",
            description=(
                f"Welcome {member.mention} to **{guild.name}**!\n"
                f"Enjoy your stay here!\n\n"
                f"• **Member Name:** {member.name}\n"
                f"• **Registry Account:** #{guild.member_count}\n\n"
                f"Please head over to the verification rooms to confirm your account."
            ),
            color=discord.Color.from_rgb(231, 76, 60),
        )
        embed_welcome.set_image(url="attachment://welcome_card.png")

        content_msg = f"Welcome {member.mention}! The glamorous combatant has landed in **{guild.name}**!"
        card_data = buffer.getvalue()
        await _api_call_with_retry(
            lambda: welcome_channel.send(
                content=content_msg,
                file=discord.File(io.BytesIO(card_data), filename="welcome_card.png"),
                embed=embed_welcome,
            ),
            label="Welcome card post",
        )

    except Exception as e:
        print(f"Error generating welcome image: {e}")
        embed_fallback = discord.Embed(
            title="GLORIOUS ARRIVAL!",
            description=(
                f"Welcome {member.mention} to **{guild.name}**!\n\n"
                f"• **Member Name:** {member.name}\n"
                f"• **Registry Account:** #{guild.member_count}"
            ),
            color=discord.Color.from_rgb(231, 76, 60),
        )
        await welcome_channel.send(content=f"Welcome {member.mention}!", embed=embed_fallback)


@bot.event
async def on_member_update(before, after):
    if before.roles == after.roles:
        return

    had_voice_mute = any(role.id == VOICE_MUTE_ROLE_ID for role in before.roles)
    has_voice_mute = _has_voice_mute_role(after)

    if not had_voice_mute and has_voice_mute:
        await _enforce_voice_mute_state(after, reason="Voice mute role assigned")
    elif had_voice_mute and not has_voice_mute and after.voice and after.voice.channel:
        try:
            await after.edit(mute=False, reason="Voice mute role removed")
        except (discord.Forbidden, discord.HTTPException) as exc:
            print(f"Voice unmute on role removal failed for {after.id}: {exc}")


@bot.event
async def on_guild_channel_update(before, after):
    """Count renames made outside the bot (the owner renaming in Discord) toward Discord's rename limit."""
    if not isinstance(after, discord.VoiceChannel) or before.name == after.name:
        return
    if not _is_tracked_temp_room(after.id):
        return
    if _room_name_own_edits.get(after.id) == after.name:
        _room_name_own_edits.pop(after.id, None)  # our own rename — already counted
    else:
        _note_room_name_change(after.id)
        _room_name_pending.pop(after.id, None)  # a newer name typed in Discord wins over a waiting one


@bot.listen("on_voice_state_update")
async def voice_nick_listener(member, before, after):
    """Everyone entering a join-to-create room wears its emoji; leaving the room removes it.

    A listener of its own, not part of the main handler below: the nickname must never wait for
    (or be lost to) the rest of that handler, which can be slow (staff DMs) or fail.
    """
    try:
        await _update_voice_nick_for_state_change(member, before, after)
    except Exception as exc:
        print(f"Voice emoji listener error for {member}: {exc}")


@bot.event
async def on_voice_state_update(member, before, after):
    guild = member.guild

    if not member.bot and after.channel:
        await _enforce_voice_mute_state(member)

    verification_hubs = {VERIFICATION_1_ID, VERIFICATION_2_ID}

    if after.channel and after.channel.id == SUPPORT_CHANNEL_ID:
        if before.channel is None or before.channel.id != after.channel.id:
            if not _member_has_any_role(member, SUPPORT_NOTIFY_ROLE_IDS):
                embed_alert = discord.Embed(
                    title="SUPPORT — NEW USER WAITING",
                    description=(
                        f"**User:** {member.mention} (`{member.name}`)\n"
                        f"**Room:** {after.channel.name}\n\n"
                        "A member joined Support. Please check their sub-room."
                    ),
                    color=discord.Color.orange(),
                )
                _notify_staff_in_background(
                    guild, embed_alert, dedupe_key=f"support:{member.id}"
                )

    if after.channel and after.channel.id in verification_hubs:
        if before.channel is None or before.channel.id != after.channel.id:
            has_not_verified_role = any(role.id == NOT_VERIFIED_ROLE_ID for role in member.roles)
            if has_not_verified_role:
                embed_alert = discord.Embed(
                    title="UNVERIFIED USER DETECTED IN VOICE",
                    description=f"**User:** {member.mention}\n**Room:** {after.channel.name}",
                    color=discord.Color.red(),
                )
                _notify_staff_in_background(
                    guild, embed_alert, dedupe_key=f"unverified:{member.id}"
                )

    if (
        after.channel
        and after.channel.id in JOIN_TO_CREATE_CHANNELS
        and not member.bot
        and (before.channel is None or before.channel.id != after.channel.id)
    ):
        await _create_join_to_create_room(member, after.channel)

    if after.channel and after.channel.id in owners and member.id == owners[after.channel.id]:
        _cancel_owner_transfer(after.channel.id)

    if (
        before.channel
        and before.channel.id in owners
        and member.id == owners.get(before.channel.id)
        and len(before.channel.members) > 0
    ):
        _schedule_owner_transfer(before.channel, member.id)

    try:
        await _tv_voice_update(member, before, after)
    except Exception as exc:
        print(f"Voice panel join/leave handling failed for {member}: {exc}")

    if (
        before.channel
        and _is_tracked_temp_room(before.channel.id)
        and len(before.channel.members) == 0
    ):
        await _delete_temp_voice_channel(
            before.channel,
            reason="Empty temp voice room cleanup",
        )


class _HealthHandler(BaseHTTPRequestHandler):
    def _send_ok(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()

    def do_GET(self):
        self._send_ok()
        self.wfile.write(b"Legends Tunisia bot is running")

    def do_HEAD(self):
        self._send_ok()

    def log_message(self, format, *args):
        pass


def _start_health_server() -> None:
    port = int(os.environ.get("PORT", "8080"))
    HTTPServer(("0.0.0.0", port), _HealthHandler).serve_forever()


_original_bot_close = bot.close


async def _close_with_save():
    if user_warnings:
        if _save_warnings():
            print("Warnings saved locally before shutdown.")
        try:
            await _post_warnings_backup(reason="shutdown")
        except Exception as exc:
            print(f"Warnings backup on shutdown failed: {exc}")
    if user_levels:
        _save_levels_database()
        try:
            await _post_levels_backup(reason="shutdown")
        except Exception as exc:
            print(f"Levels backup on shutdown failed: {exc}")
    await _original_bot_close()


bot.close = _close_with_save


def _validate_token() -> None:
    token = (TOKEN or "").strip()
    if not token or token in ("your_bot_token_here", "your_main_bot_token_here"):
        raise SystemExit(
            "Invalid DISCORD_TOKEN. Set a real bot token in Render env vars or .env — "
            "not the placeholder from .env.example."
        )


def _handle_login_rate_limit(exc: discord.HTTPException) -> None:
    """Wait out Discord login 429s instead of exiting immediately (Render restart storm)."""
    attempt = int(os.environ.get("DISCORD_LOGIN_ATTEMPT", "1"))
    max_attempts = max(1, int(os.getenv("DISCORD_LOGIN_MAX_ATTEMPTS", "6")))
    retry_after = float(getattr(exc, "retry_after", 0) or 0)

    # A "global" block (Discord cutting off the whole bot, not just this route — the
    # message says "exceeding global rate limits") tends to outlast a normal per-route
    # 429 by a lot. Retrying after the usual short wait just re-trips it and burns
    # through max_attempts in minutes instead of actually waiting it out. Detect it and
    # back off much harder, growing with each attempt.
    text = str(getattr(exc, "text", "") or "").lower()
    is_global = "global rate limit" in text
    # discord.py waits out normal JSON 429s by itself; a 429 that reaches here with no
    # retry_after is almost always a Cloudflare IP ban (error 1015, HTML body). That ban
    # lasts up to ~1 hour and every login attempt during it can extend it, so retrying
    # after 90 s (the old behaviour) kept the bot banned forever. Wait long instead.
    is_cloudflare = (not retry_after) or "cloudflare" in text or "1015" in text
    if is_global:
        wait = min(300 * (2 ** (attempt - 1)), 1800)
    elif is_cloudflare:
        wait = min(900 * (2 ** (attempt - 1)), 3600)
    else:
        wait = min(max(retry_after, 60), 600)
    # Discord says exactly when the block ends (Retry-After header, recorded by the
    # global block guard). Logging in before that only extends it: wait it out fully.
    announced = _discord_block_remaining() or _retry_after_header(exc)
    if announced:
        wait = max(wait, announced + 15)

    if attempt >= max_attempts:
        # Exiting here made Render restart the bot at once: a fresh login every few
        # seconds, which only extends the block. Keep waiting instead (health stays up).
        print(
            f"Discord login still rate-limited after {attempt} attempts. Make sure no "
            "other instance uses this token (local PC, second Render service). "
            "Still waiting, not exiting."
        )
        wait = max(wait, 1800)

    print(
        f"Discord login rate-limited (429"
        f"{', global block' if is_global else (', Cloudflare IP ban' if is_cloudflare else '')}). "
        f"Attempt {attempt}/{max_attempts}. Health check stays up; waiting {wait:.0f}s "
        "before a fresh login retry..."
    )
    time.sleep(wait)
    os.environ["DISCORD_LOGIN_ATTEMPT"] = str(attempt + 1)
    os.execv(sys.executable, [sys.executable, *sys.argv])


def _wait_then_restart(reason: str, wait_seconds: float) -> None:
    """Keep the process (and its health check) alive and retry later instead of exiting.

    An exit makes Render restart the bot within seconds, so a permanent error (intents
    off, bad token) turned into a login every few seconds and got the bot's IP blocked.
    """
    print(f"{reason} Retrying in {wait_seconds:.0f}s (not exiting, to avoid a restart loop).")
    time.sleep(wait_seconds)
    os.execv(sys.executable, [sys.executable, *sys.argv])


if __name__ == "__main__":
    # glibc gives every thread its own memory arena and keeps freed memory in it, so the
    # GIF render threads made memory only grow. 2 arenas lets it go back after each render.
    # Must be set before the process starts: set it once and restart ourselves.
    if sys.platform.startswith("linux") and not os.environ.get("MALLOC_ARENA_MAX"):
        os.environ["MALLOC_ARENA_MAX"] = "2"
        os.execv(sys.executable, [sys.executable, *sys.argv])

    _validate_token()

    if os.environ.get("PORT"):
        threading.Thread(target=_start_health_server, daemon=True).start()

    login_delay = max(0.0, float(os.getenv("DISCORD_LOGIN_DELAY_SECONDS", "0")))
    if login_delay:
        print(f"Startup login delay: {login_delay:.0f}s")
        time.sleep(login_delay)

    # bot.run() must be called only once per process — on 429 we sleep then execv for a fresh Client.
    try:
        bot.run(TOKEN)
    except discord.PrivilegedIntentsRequired:
        _wait_then_restart(
            "Discord refused the bot: Privileged Gateway Intents are OFF for this token. "
            "Developer Portal -> your app -> Bot -> turn ON 'Server Members Intent' and "
            "'Message Content Intent' -> Save.",
            900,
        )
    except discord.LoginFailure:
        _wait_then_restart(
            "Login failed: DISCORD_TOKEN is invalid or revoked. Reset the token in the "
            "Discord Developer Portal and update DISCORD_TOKEN on Render (that redeploys).",
            1800,
        )
    except discord.HTTPException as exc:
        if exc.status == 429:
            _handle_login_rate_limit(exc)
        _wait_then_restart(f"Discord login failed ({exc.status}): {exc}.", 600)
    except Exception as exc:
        # e.g. aiohttp WSServerHandshakeError 403: Cloudflare refusing this host's IP at the
        # gateway. Crashing made Render restart the bot 4 times in 2 minutes.
        _wait_then_restart(f"Bot stopped with {type(exc).__name__}: {exc}.", 600)
