"""
Instagram Vault Bot, Mikasa-style UI (v3)
- Owner only (OWNER_CHAT_ID); everyone else gets "This bot is private."
- Username/password are stored encrypted (crypto_utils.py).
- Followers / following / posts / verified are typed in by you, never scraped.
- Coloured reply-keyboard menu with live counts and premium emoji icons
  (needs python-telegram-bot 22.8+).
- Icons come from ICON_* environment variables; a blank one falls back to a normal emoji.
- Passwords are only ever sent as a spoiler that deletes itself after 30 seconds.
"""
import asyncio
import io
import os
import logging
import threading
from datetime import datetime
from functools import wraps
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    KeyboardButton, ReplyKeyboardMarkup, MessageEntity, InputFile,
)
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, MessageHandler,
    ConversationHandler, ContextTypes, filters,
)

import db
from crypto_utils import encrypt, decrypt

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)  # httpx INFO logs print the bot token URL
log = logging.getLogger("instavault")

BOT_TOKEN = os.environ["BOT_TOKEN"]
OWNER_CHAT_ID = int(os.environ["OWNER_CHAT_ID"])
TZ = ZoneInfo("Asia/Kolkata")
DIV = "━━━━━━━━━━━━━━━━"

# ---------------------------------------------------------------- icons
ICON_NAMES = ["ADD", "LIST", "SEARCH", "EDIT", "DELETE", "EXPORT", "STATS",
              "USERNAME", "PASSWORD", "SAVED", "CANCEL", "WARNING",
              "CARD", "FOLLOWERS", "FOLLOWING", "POSTS", "VERIFIED", "UNVERIFIED",
              "HEADER", "TOP", "TIME"]
ICONS = {n.lower(): (os.environ.get(f"ICON_{n}", "").strip() or None) for n in ICON_NAMES}
FALLBACK = {"add": "➕", "list": "📋", "search": "🔎", "edit": "✏️", "delete": "🗑️",
            "export": "📤", "stats": "📊", "username": "👤", "password": "🔑",
            "saved": "✅", "cancel": "❌", "warning": "⚠️",
            "card": "🪪", "followers": "👥", "following": "➡️", "posts": "🖼️",
            "verified": "✅", "unverified": "⬜",
            "header": "⚡", "top": "🏆", "time": "🕒"}
_PLACEHOLDER = "\u2b50"  # 1 UTF-16 unit; Telegram draws the premium emoji over it


def _u16(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


class TextBuilder:
    """Message text + entities (bold, code, spoiler, premium emoji) built together,
    because entities and parse_mode can't be mixed."""

    def __init__(self):
        self.text = ""
        self.entities = []

    def add(self, s):
        self.text += str(s)
        return self

    def _span(self, s, etype):
        start = _u16(self.text)
        self.text += str(s)
        self.entities.append(MessageEntity(type=etype, offset=start, length=_u16(str(s))))
        return self

    def bold(self, s):
        return self._span(s, MessageEntity.BOLD)

    def code(self, s):
        return self._span(s, MessageEntity.CODE)

    def spoiler(self, s):
        return self._span(s, MessageEntity.SPOILER)

    def emoji(self, name):
        icon_id = ICONS.get(name)
        if not icon_id:
            self.text += FALLBACK[name]
            return self
        start = _u16(self.text)
        self.text += _PLACEHOLDER
        self.entities.append(MessageEntity(type=MessageEntity.CUSTOM_EMOJI, offset=start,
                                           length=1, custom_emoji_id=icon_id))
        return self

    def build(self):
        return self.text, self.entities


def note(icon, message):
    """One-line message with a leading icon."""
    return TextBuilder().emoji(icon).add(f" {message}").build()


# ---------------------------------------------------------------- keyboards
def kb(text, style=None, icon=None):
    return KeyboardButton(text, style=style,
                          icon_custom_emoji_id=ICONS.get(icon) if icon else None)


def ib(text, data, style=None, icon=None):
    icon_id = ICONS.get(icon) if icon else None
    label = text if (icon_id or not icon) else f"{FALLBACK[icon]} {text}"
    return InlineKeyboardButton(label, callback_data=data, style=style,
                                icon_custom_emoji_id=icon_id)


def main_menu(s=None):
    s = s or {"total": 0, "verified": 0, "unverified": 0}
    rows = [
        [kb(f"All · {s['total']}", "primary", "list"),
         kb(f"Verified · {s['verified']}", "success", "verified"),
         kb(f"Unverified · {s['unverified']}", "danger", "unverified")],
        [kb("Add", "primary", "add"), kb("Search", "primary", "search"),
         kb("Password", "primary", "password")],
        [kb("Edit", "primary", "edit"), kb("Delete", "danger", "delete"),
         kb("Stats", "success", "stats")],
        [kb("Export", "success", "export")],
    ]
    return ReplyKeyboardMarkup(rows, resize_keyboard=True, is_persistent=True,
                               input_field_placeholder="Pick a tool...")


async def menu():
    """Main menu with fresh counts."""
    return main_menu(await db.stats())


STATIC_LABELS = ["Add", "Search", "Password", "Edit", "Delete", "Stats", "Export"]
MENU_FILTER = filters.Text(STATIC_LABELS) | filters.Regex(r"^(All|Verified|Unverified) · \d+$")
TEXT_INPUT = filters.TEXT & ~filters.COMMAND & ~MENU_FILTER

# ---------------------------------------------------------------- states
(ADD_LABEL, ADD_USERNAME, ADD_PASSWORD, ADD_FOLLOWERS, ADD_FOLLOWING,
 ADD_POSTS, ADD_VERIFIED, ADD_PHOTO, EDIT_FIELD, EDIT_VALUE, SEARCH_QUERY) = range(11)

EDIT_FIELDS = [("label", "Label"), ("username", "Username"), ("password", "Password"),
               ("followers", "Followers"), ("following", "Following"),
               ("posts", "Posts"), ("verified", "Verified")]
EDIT_ICONS = {"label": "card", "username": "username", "password": "password",
              "followers": "followers", "following": "following",
              "posts": "posts", "verified": "verified"}
NUMERIC = ("followers", "following", "posts")


def owner_only(fn):
    @wraps(fn)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        chat = update.effective_chat
        if chat is None or chat.id != OWNER_CHAT_ID:
            if update.message:
                await update.message.reply_text("This bot is private.")
            return ConversationHandler.END
        return await fn(update, context)
    return wrapper


def parse_count(text):
    t = text.strip().replace(",", "")
    if t.startswith("/skip"):
        return True, None
    if t.isdigit():
        return True, int(t)
    return False, None


def parse_yes(text):
    return text.strip().lower() in ("yes", "y", "true", "1")


def clear_flow(context):
    for k in ("new_entry", "edit_entry_id", "edit_field"):
        context.user_data.pop(k, None)


# ---------------------------------------------------------------- visual helpers
def bar(pct, width=10):
    filled = max(0, min(width, round(pct / 100 * width)))
    return "▰" * filled + "▱" * (width - filled)


def fmt(n):
    if n is None:
        return "—"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 10_000:
        return f"{n / 1_000:.1f}K"
    return f"{n:,}"


def greeting_word():
    h = datetime.now(TZ).hour
    return "morning" if h < 12 else "afternoon" if h < 17 else "evening"


# ---------------------------------------------------------------- stats card
def stats_card(s, name=None):
    total = s["total"]
    pv = round(s["verified"] * 100 / total) if total else 0
    pp = round(s["with_photo"] * 100 / total) if total else 0
    tb = TextBuilder()
    if name:
        tb.emoji("header").add(f" Good {greeting_word()}, ").bold(name).add(f"\n{DIV}\n")
    tb.emoji("stats").bold(f" {total} accounts").add("   ")
    tb.emoji("verified").add(f" {s['verified']}   ")
    tb.emoji("unverified").add(f" {s['unverified']}\n{DIV}\n")
    tb.emoji("verified").add(f" Verified   {bar(pv)} {pv}%\n")
    tb.emoji("card").add(f" Photos     {bar(pp)} {pp}%\n")
    tb.emoji("followers").add(f" {fmt(s['total_followers'])} followers combined\n")
    if s.get("top_label"):
        tb.emoji("top").add(" Top: ").bold(s["top_label"]).add(f"  ·  {fmt(s['top_followers'])}\n")
    tb.add(f"{DIV}\n").emoji("password").add(" Encrypted  ·  ready")
    if total == 0:
        tb.add("\n").emoji("warning").add(" Vault is empty. Tap Add.")
    return tb.build()


@owner_only
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    clear_flow(context)
    s = await db.stats()
    text, ents = stats_card(s, update.effective_user.first_name)
    await update.message.reply_text(text, entities=ents, reply_markup=main_menu(s))
    return ConversationHandler.END


# ---------------------------------------------------------------- add-flow prompts
TOTAL_STEPS = 8


def step_builder(n):
    return TextBuilder().add("▰" * n + "▱" * (TOTAL_STEPS - n) + f"   Step {n} of {TOTAL_STEPS}\n")


def prompt_label():
    return step_builder(1).emoji("card").add(" Send a ").bold("label").add(
        " for this account (e.g. \"Main IG\").").build()


def prompt_username():
    return step_builder(2).emoji("username").add(" Send the Instagram ").bold("username").add(".").build()


def prompt_password():
    return step_builder(3).emoji("password").add(" Send the ").bold("password").add(
        ". I'll delete your message right after.").build()


def prompt_followers():
    return step_builder(4).emoji("followers").add(" How many ").bold("followers").add(
        "? Send a number, or /skip.").build()


def prompt_following():
    return step_builder(5).emoji("following").add(" How many ").bold("following").add(
        "? Send a number, or /skip.").build()


def prompt_posts():
    return step_builder(6).emoji("posts").add(" How many ").bold("posts").add(
        "? Send a number, or /skip.").build()


def prompt_verified():
    return step_builder(7).emoji("verified").add(" Is it ").bold("verified").add(
        "? Send yes or no, or /skip.").build()


def prompt_photo():
    return step_builder(8).emoji("card").add(" Send a ").bold("profile photo").add(
        ", or /skip.").build()


# ---------------------------------------------------------------- menu router
@owner_only
async def menu_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    clear_flow(context)
    label = update.message.text
    base = label.split(" · ")[0]
    msg = update.message

    if base == "Add":
        text, ents = prompt_label()
        await msg.reply_text(text, entities=ents)
        return ADD_LABEL

    if base == "Search":
        text, ents = note("search", "Send a name or label to search for.")
        await msg.reply_text(text, entities=ents)
        return SEARCH_QUERY

    if base in ("All", "Verified", "Unverified"):
        verified = {"All": None, "Verified": True, "Unverified": False}[base]
        icon = {"All": "list", "Verified": "verified", "Unverified": "unverified"}[base]
        title = {"All": " All accounts", "Verified": " Verified accounts",
                 "Unverified": " Unverified accounts"}[base]
        entries = await db.list_entries(verified)
        empty = " Nothing here yet. Tap Add." if verified is None else f" No {base.lower()} accounts."
        await send_picker(msg, entries, "view", icon, title, empty=empty)
        return ConversationHandler.END

    if base in ("Edit", "Delete", "Password"):
        prefix, icon, title = {
            "Edit": ("editpick", "edit", " Which account do you want to edit?"),
            "Delete": ("delpick", "delete", " Which account do you want to delete?"),
            "Password": ("pwpick", "password", " Which account's password?"),
        }[base]
        await send_picker(msg, await db.list_entries(), prefix, icon, title)
        return ConversationHandler.END

    if base == "Stats":
        s = await db.stats()
        text, ents = stats_card(s)
        await msg.reply_text(text, entities=ents, reply_markup=main_menu(s))
        return ConversationHandler.END

    if base == "Export":
        await export_vault(msg, context)
        return ConversationHandler.END


async def send_picker(msg, entries, prefix, icon, title, numbered=True,
                      empty=" Nothing here yet. Tap Add."):
    if not entries:
        text, ents = note("warning", empty.strip())
        await msg.reply_text(text, entities=ents, reply_markup=await menu())
        return
    rows = []
    for i, e in enumerate(entries, 1):
        name = f"{i}. {e['label']}" if numbered else e["label"]
        ok = bool(e.get("verified"))
        rows.append([ib(name, f"{prefix}_{e['id']}", "success" if ok else "primary",
                        "verified" if ok else "username")])
    count = f"{len(entries)} account" + ("" if len(entries) == 1 else "s")
    text, ents = TextBuilder().emoji(icon).bold(title).add(f"  ·  {count}").build()
    await msg.reply_text(text, entities=ents, reply_markup=InlineKeyboardMarkup(rows))


# ---------------------------------------------------------------- account card
def build_card(entry):
    ratio = ""
    if entry["followers"] is not None and entry["following"]:
        ratio = f"   ·   ratio {entry['followers'] / entry['following']:.1f}"
    tb = TextBuilder()
    tb.emoji("card").add(" ").bold(entry["label"]).add(f"\n{DIV}\n")
    tb.emoji("username").add(" ").code(decrypt(entry["username_enc"])).add("\n")
    tb.emoji("password").add(" ••••••••\n")
    tb.add(f"{DIV}\n")
    tb.emoji("followers").add(f" {fmt(entry['followers'])} followers\n")
    tb.emoji("following").add(f" {fmt(entry['following'])} following{ratio}\n")
    tb.emoji("posts").add(f" {fmt(entry['posts'])} posts\n")
    tb.add(f"{DIV}\n")
    if entry["verified"]:
        tb.emoji("verified").add(" Verified")
    else:
        tb.emoji("unverified").add(" Not verified")
    created = entry.get("created_at")
    if created:
        tb.add("\n").emoji("time").add(f" Added {created.astimezone(TZ).strftime('%d %b %Y')}")
    return tb.build()


@owner_only
async def view_card(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    entry_id = int(query.data.split("_", 1)[1])
    entry = await db.get_entry(entry_id)
    if not entry:
        await query.message.reply_text("That entry no longer exists.", reply_markup=await menu())
        return
    text, ents = build_card(entry)
    markup = InlineKeyboardMarkup([
        [ib("Password", f"pwpick_{entry_id}", "primary", "password")],
        [ib("Edit", f"editpick_{entry_id}", "primary", "edit"),
         ib("Delete", f"delpick_{entry_id}", "danger", "delete")],
    ])
    if entry.get("photo_file_id"):
        await query.message.reply_photo(entry["photo_file_id"], caption=text,
                                        caption_entities=ents, reply_markup=markup)
    else:
        await query.message.reply_text(text, entities=ents, reply_markup=markup)


# ---------------------------------------------------------------- password (spoiler, self-deleting)
PASSWORD_TTL = 30
_background = set()


def delete_later(bot, chat_id, message_id, delay=PASSWORD_TTL):
    async def _run():
        await asyncio.sleep(delay)
        try:
            await bot.delete_message(chat_id, message_id)
        except Exception:
            pass
    task = asyncio.create_task(_run())
    _background.add(task)  # keep a reference so the task isn't garbage-collected
    task.add_done_callback(_background.discard)


@owner_only
async def send_password(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    entry = await db.get_entry(int(query.data.split("_", 1)[1]))
    if not entry:
        await query.message.reply_text("That entry no longer exists.", reply_markup=await menu())
        return
    tb = TextBuilder()
    tb.emoji("password").add(" ").bold(entry["label"]).add(f"\n{DIV}\n")
    tb.emoji("username").add(" ").code(decrypt(entry["username_enc"])).add("\n")
    tb.emoji("password").add(" ").spoiler(decrypt(entry["password_enc"])).add("\n")
    tb.add(f"{DIV}\n").emoji("warning").add(f" Tap the blur to reveal. Deletes in {PASSWORD_TTL}s.")
    text, ents = tb.build()
    sent = await query.message.reply_text(text, entities=ents)
    delete_later(context.bot, sent.chat_id, sent.message_id)


# ---------------------------------------------------------------- delete
@owner_only
async def delete_pick(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    entry_id = int(query.data.split("_", 1)[1])
    entry = await db.get_entry(entry_id)
    if not entry:
        await query.message.reply_text("That entry no longer exists.", reply_markup=await menu())
        return
    text, ents = TextBuilder().emoji("warning").add(" Delete ").bold(entry["label"]).add(
        "?\nThis can't be undone.").build()
    markup = InlineKeyboardMarkup([[
        ib("Confirm delete", f"delok_{entry_id}", "danger", "delete"),
        ib("Cancel", "delno", "success", "cancel"),
    ]])
    await query.message.reply_text(text, entities=ents, reply_markup=markup)


@owner_only
async def delete_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if query.data == "delno":
        text, ents = note("cancel", "Cancelled.")
        await query.edit_message_text(text, entities=ents)
        return
    await db.delete_entry(int(query.data.split("_", 1)[1]))
    text, ents = note("delete", "Deleted.")
    await query.edit_message_text(text, entities=ents)
    s = await db.stats()
    left = f"{s['total']} account" + ("" if s["total"] == 1 else "s") + " left in the vault."
    text, ents = note("stats", left)
    await query.message.reply_text(text, entities=ents, reply_markup=main_menu(s))


# ---------------------------------------------------------------- add flow
@owner_only
async def add_label(update, context):
    context.user_data["new_entry"] = {"label": update.message.text.strip()}
    text, ents = prompt_username()
    await update.message.reply_text(text, entities=ents)
    return ADD_USERNAME


@owner_only
async def add_username(update, context):
    context.user_data["new_entry"]["username"] = update.message.text.strip()
    text, ents = prompt_password()
    await update.message.reply_text(text, entities=ents)
    return ADD_PASSWORD


@owner_only
async def add_password(update, context):
    context.user_data["new_entry"]["password"] = update.message.text.strip()
    try:
        await update.message.delete()
    except Exception:
        pass
    text, ents = prompt_followers()
    await context.bot.send_message(update.effective_chat.id, text, entities=ents)
    return ADD_FOLLOWERS


def _count_step(key, next_state, next_prompt, this_state):
    @owner_only
    async def step(update, context):
        ok, val = parse_count(update.message.text)
        if not ok:
            text, ents = note("warning", "Numbers only, or /skip.")
            await update.message.reply_text(text, entities=ents)
            return this_state
        context.user_data["new_entry"][key] = val
        text, ents = next_prompt()
        await update.message.reply_text(text, entities=ents)
        return next_state
    return step


add_followers = _count_step("followers", ADD_FOLLOWING, prompt_following, ADD_FOLLOWERS)
add_following = _count_step("following", ADD_POSTS, prompt_posts, ADD_FOLLOWING)
add_posts = _count_step("posts", ADD_VERIFIED, prompt_verified, ADD_POSTS)


@owner_only
async def add_verified(update, context):
    context.user_data["new_entry"]["verified"] = parse_yes(update.message.text)
    text, ents = prompt_photo()
    await update.message.reply_text(text, entities=ents)
    return ADD_PHOTO


@owner_only
async def add_photo(update, context):
    photo_id = update.message.photo[-1].file_id if update.message.photo else None
    d = context.user_data.get("new_entry")
    if not d:
        return ConversationHandler.END
    await db.add_entry(
        d["label"], encrypt(d["username"]), encrypt(d["password"]),
        d.get("followers"), d.get("following"), d.get("posts"),
        d.get("verified", False), photo_id,
    )
    clear_flow(context)
    s = await db.stats()  # real count, so numbering stays 1..N after deletions
    tb = TextBuilder()
    tb.emoji("saved").bold(f" Saved as entry #{s['total']}").add(f"\n{DIV}\n")
    tb.emoji("card").add(f" {d['label']}\n")
    tb.emoji("username").add(f" {d['username']}\n")
    tb.emoji("followers").add(f" {fmt(d.get('followers'))}   ")
    tb.emoji("following").add(f" {fmt(d.get('following'))}   ")
    tb.emoji("posts").add(f" {fmt(d.get('posts'))}\n")
    if d.get("verified"):
        tb.emoji("verified").add(" Verified")
    else:
        tb.emoji("unverified").add(" Not verified")
    text, ents = tb.build()
    await update.message.reply_text(text, entities=ents, reply_markup=main_menu(s))
    return ConversationHandler.END


# ---------------------------------------------------------------- search
@owner_only
async def search_query(update, context):
    results = await db.search_entries(update.message.text.strip())
    if not results:
        text, ents = note("warning", "No matches.")
        await update.message.reply_text(text, entities=ents, reply_markup=await menu())
        return ConversationHandler.END
    await send_picker(update.message, results, "view", "search", " Results", numbered=False)
    return ConversationHandler.END


# ---------------------------------------------------------------- edit flow
@owner_only
async def edit_pick(update, context):
    query = update.callback_query
    await query.answer()
    clear_flow(context)
    context.user_data["edit_entry_id"] = int(query.data.split("_", 1)[1])
    rows = [[ib(label, f"editfield_{key}", "primary", EDIT_ICONS[key])] for key, label in EDIT_FIELDS]
    text, ents = note("edit", "What do you want to edit?")
    await query.message.reply_text(text, entities=ents, reply_markup=InlineKeyboardMarkup(rows))
    return EDIT_FIELD


@owner_only
async def edit_field_pick(update, context):
    query = update.callback_query
    await query.answer()
    field = query.data.split("_", 1)[1]
    context.user_data["edit_field"] = field
    hint = " (yes or no)" if field == "verified" else " (a number)" if field in NUMERIC else ""
    text, ents = TextBuilder().emoji(EDIT_ICONS[field]).add(" Send the new ").bold(field).add(
        f"{hint}.").build()
    await query.message.reply_text(text, entities=ents)
    return EDIT_VALUE


@owner_only
async def edit_value(update, context):
    entry_id = context.user_data.get("edit_entry_id")
    field = context.user_data.get("edit_field")
    if entry_id is None or field is None:
        return ConversationHandler.END
    raw = update.message.text.strip()

    if field in NUMERIC:
        if not raw.replace(",", "").isdigit():
            text, ents = note("warning", "Numbers only. Try again.")
            await update.message.reply_text(text, entities=ents)
            return EDIT_VALUE
        await db.update_entry(entry_id, field, int(raw.replace(",", "")))
    elif field == "verified":
        await db.update_entry(entry_id, "verified", parse_yes(raw))
    elif field in ("username", "password"):
        await db.update_entry(entry_id, f"{field}_enc", encrypt(raw))
        if field == "password":
            try:
                await update.message.delete()
            except Exception:
                pass
    else:  # label
        await db.update_entry(entry_id, "label", raw)

    clear_flow(context)
    text, ents = TextBuilder().emoji("saved").add(" Updated ").bold(field).add(".").build()
    await context.bot.send_message(update.effective_chat.id, text, entities=ents,
                                   reply_markup=await menu())
    return ConversationHandler.END


# ---------------------------------------------------------------- export
async def export_vault(msg, context):
    entries = await db.all_entries_full()
    if not entries:
        text, ents = note("warning", "Vault is empty.")
        await msg.reply_text(text, entities=ents, reply_markup=await menu())
        return
    blocks = []
    for i, e in enumerate(entries, 1):
        blocks.append(
            f"#{i}  {e['label']}\nUsername: {decrypt(e['username_enc'])}\n"
            f"Password: {decrypt(e['password_enc'])}\nFollowers: {e['followers']}\n"
            f"Following: {e['following']}\nPosts: {e['posts']}\nVerified: {e['verified']}\n"
            "----------------------"
        )
    data = io.BytesIO("\n".join(blocks).encode("utf-8"))
    cap, cap_ents = TextBuilder().emoji("export").bold(f" {len(entries)} accounts exported").add(
        "\n").emoji("warning").add(" Plain text. Delete the file once you're done.").build()
    await context.bot.send_document(
        OWNER_CHAT_ID, InputFile(data, filename="instagram_vault_export.txt"),
        caption=cap, caption_entities=cap_ents, reply_markup=await menu())


# ---------------------------------------------------------------- cancel
@owner_only
async def cancel(update, context):
    clear_flow(context)
    text, ents = note("cancel", "Cancelled.")
    await update.message.reply_text(text, entities=ents, reply_markup=await menu())
    return ConversationHandler.END


def start_health_server():
    """Render web services must listen on $PORT or the deploy never goes live."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        do_HEAD = do_GET

        def log_message(self, *args):
            pass

    port = int(os.environ.get("PORT", "10000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log.info("Health server listening on port %s", port)


def main():
    start_health_server()
    app = Application.builder().token(BOT_TOKEN).build()

    flow = ConversationHandler(
        entry_points=[
            MessageHandler(MENU_FILTER, menu_router),
            CallbackQueryHandler(edit_pick, pattern="^editpick_"),
        ],
        states={
            ADD_LABEL: [MessageHandler(TEXT_INPUT, add_label)],
            ADD_USERNAME: [MessageHandler(TEXT_INPUT, add_username)],
            ADD_PASSWORD: [MessageHandler(TEXT_INPUT, add_password)],
            ADD_FOLLOWERS: [MessageHandler(TEXT_INPUT, add_followers), CommandHandler("skip", add_followers)],
            ADD_FOLLOWING: [MessageHandler(TEXT_INPUT, add_following), CommandHandler("skip", add_following)],
            ADD_POSTS: [MessageHandler(TEXT_INPUT, add_posts), CommandHandler("skip", add_posts)],
            ADD_VERIFIED: [MessageHandler(TEXT_INPUT, add_verified), CommandHandler("skip", add_verified)],
            ADD_PHOTO: [MessageHandler(filters.PHOTO, add_photo), CommandHandler("skip", add_photo)],
            SEARCH_QUERY: [MessageHandler(TEXT_INPUT, search_query)],
            EDIT_FIELD: [CallbackQueryHandler(edit_field_pick, pattern="^editfield_")],
            EDIT_VALUE: [MessageHandler(TEXT_INPUT, edit_value)],
        },
        fallbacks=[
            CommandHandler("cancel", cancel),
            CommandHandler("start", start),
            MessageHandler(MENU_FILTER, menu_router),
            CallbackQueryHandler(edit_pick, pattern="^editpick_"),
        ],
    )
    app.add_handler(flow)
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("cancel", cancel))
    app.add_handler(CallbackQueryHandler(view_card, pattern="^view_"))
    app.add_handler(CallbackQueryHandler(send_password, pattern="^pwpick_"))
    app.add_handler(CallbackQueryHandler(delete_pick, pattern="^delpick_"))
    app.add_handler(CallbackQueryHandler(delete_confirm, pattern="^(delok_|delno$)"))

    log.info("Bot starting...")
    app.run_polling()


if __name__ == "__main__":
    main()
