"""
Instagram Vault Bot
- Only responds to OWNER_CHAT_ID; everyone else is ignored.
- Stores Instagram username/password encrypted (see crypto_utils.py).
- Follower/following/post count and verified status are entered manually by you;
  this bot never scrapes or pulls live data from Instagram.
"""
import os
import logging
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, MessageEntity
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ConversationHandler,
    ContextTypes,
    filters,
)

import db
from crypto_utils import encrypt, decrypt

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("instavault")

BOT_TOKEN = os.environ["BOT_TOKEN"]
OWNER_CHAT_ID = int(os.environ["OWNER_CHAT_ID"])

# Telegram Premium custom emoji IDs. NOTE: the Bot API does not support custom
# emoji entities on InlineKeyboardButton labels (buttons are plain text only),
# so these are used in message text/captions instead. Buttons keep standard emoji.
PREMIUM_EMOJI = {
    "list": "5282843764451195532",
    "add": "5397916757333654639",
    "search": "5231012545799666522",
    "export": "5237868881267153432",
    "edit": "5395444784611480792",
    "delete": "5445267414562389170",
    "confirm": "5206607081334906820",
    "cancel": "5210952531676504517",
}
_EMOJI_PLACEHOLDER = "\u2b50"  # single UTF-16 code unit; Telegram overlays the premium emoji on top


def _utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


class TextBuilder:
    """Builds message text + MessageEntity list, mixing plain text, bold spans,
    and premium custom emoji — since parse_mode and explicit entities can't be
    used together, any styling needed alongside a premium emoji goes through here."""

    def __init__(self):
        self.text = ""
        self.entities = []

    def add(self, s: str):
        self.text += s
        return self

    def add_bold(self, s: str):
        start = _utf16_len(self.text)
        self.text += s
        self.entities.append(MessageEntity(type=MessageEntity.BOLD, offset=start, length=_utf16_len(s)))
        return self

    def add_emoji(self, name: str):
        start = _utf16_len(self.text)
        self.text += _EMOJI_PLACEHOLDER
        self.entities.append(MessageEntity(
            type=MessageEntity.CUSTOM_EMOJI, offset=start, length=1,
            custom_emoji_id=PREMIUM_EMOJI[name],
        ))
        return self

    def build(self):
        return self.text, self.entities

# Conversation states
(ADD_LABEL, ADD_USERNAME, ADD_PASSWORD, ADD_FOLLOWERS, ADD_FOLLOWING,
 ADD_POSTS, ADD_VERIFIED, ADD_PHOTO) = range(8)
(EDIT_PICK, EDIT_FIELD, EDIT_VALUE) = range(8, 11)
SEARCH_QUERY = 11

EDITABLE_FIELDS = {
    "label": "Label",
    "followers": "Followers",
    "following": "Following",
    "posts": "Posts",
    "verified": "Verified (yes/no)",
}

# ---------- access control ----------

async def owner_only(update: Update) -> bool:
    if update.effective_chat.id != OWNER_CHAT_ID:
        if update.message:
            await update.message.reply_text("This bot is private.")
        return False
    return True


# ---------- main menu ----------

def main_menu_keyboard() -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton("➕ Add Account", callback_data="menu_add"),
         InlineKeyboardButton("📋 List All", callback_data="menu_list")],
        [InlineKeyboardButton("🔎 Search", callback_data="menu_search"),
         InlineKeyboardButton("📤 Export", callback_data="menu_export")],
    ]
    return InlineKeyboardMarkup(buttons)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await owner_only(update):
        return
    text, entities = TextBuilder().add("\U0001f510 ").add_bold("Instagram Vault").add(" — choose an option:").build()
    await update.message.reply_text(text, entities=entities, reply_markup=main_menu_keyboard())


async def menu_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.message.chat.id != OWNER_CHAT_ID:
        return
    await query.answer()

    if query.data == "menu_list":
        await show_list(update, context)
    elif query.data == "menu_export":
        await export_vault(update, context)
    elif query.data == "menu_add":
        text, entities = TextBuilder().add_emoji("add").add(" Send the ").add_bold("label").add(
            " for this account (e.g. \"Main IG\").").build()
        await query.edit_message_text(text, entities=entities)
        return ADD_LABEL
    elif query.data == "menu_search":
        text, entities = TextBuilder().add_emoji("search").add(" Send a name/label to search for.").build()
        await query.edit_message_text(text, entities=entities)
        return SEARCH_QUERY


# ---------- list & view card ----------

async def show_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    entries = await db.list_entries()
    query = update.callback_query
    if not entries:
        await query.edit_message_text("Vault is empty. Use ➕ Add Account to add one.",
                                       reply_markup=main_menu_keyboard())
        return
    buttons = [[InlineKeyboardButton(f"👤 {e['label']}", callback_data=f"view_{e['id']}")] for e in entries]
    buttons.append([InlineKeyboardButton("« Back", callback_data="menu_back")])
    text, entities = TextBuilder().add_emoji("list").add_bold(" All accounts:").build()
    await query.edit_message_text(text, entities=entities, reply_markup=InlineKeyboardMarkup(buttons))


async def view_card(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.message.chat.id != OWNER_CHAT_ID:
        return
    await query.answer()
    entry_id = int(query.data.split("_", 1)[1])
    entry = await db.get_entry(entry_id)
    if not entry:
        await query.edit_message_text("That entry no longer exists.", reply_markup=main_menu_keyboard())
        return

    username = decrypt(entry["username_enc"])
    password = decrypt(entry["password_enc"])
    verified_badge = "✅ Verified" if entry["verified"] else "⬜ Not verified"

    tb = TextBuilder()
    tb.add("🪪 ").add_bold(entry["label"]).add("\n")
    tb.add("👤 Username: ")
    start = _utf16_len(tb.text)
    tb.add(username)
    tb.entities.append(MessageEntity(type=MessageEntity.CODE, offset=start, length=_utf16_len(username)))
    tb.add("\n🔑 Password: ")
    start = _utf16_len(tb.text)
    tb.add(password)
    tb.entities.append(MessageEntity(type=MessageEntity.CODE, offset=start, length=_utf16_len(password)))
    tb.add(f"\n👥 Followers: {entry['followers'] if entry['followers'] is not None else '—'}")
    tb.add(f"\n➡️ Following: {entry['following'] if entry['following'] is not None else '—'}")
    tb.add(f"\n🖼️ Posts: {entry['posts'] if entry['posts'] is not None else '—'}")
    tb.add(f"\n{verified_badge}")
    card_text, card_entities = tb.build()

    buttons = [
        [InlineKeyboardButton("✏️ Edit", callback_data=f"editpick_{entry_id}"),
         InlineKeyboardButton("🗑️ Delete", callback_data=f"del_{entry_id}")],
        [InlineKeyboardButton("« Back to list", callback_data="menu_list")],
    ]
    markup = InlineKeyboardMarkup(buttons)

    if entry.get("photo_file_id"):
        await query.message.reply_photo(photo=entry["photo_file_id"], caption=card_text,
                                         caption_entities=card_entities, reply_markup=markup)
        await query.delete_message()
    else:
        await query.edit_message_text(card_text, entities=card_entities, reply_markup=markup)


# ---------- delete ----------

async def delete_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.message.chat.id != OWNER_CHAT_ID:
        return
    await query.answer()
    entry_id = int(query.data.split("_", 1)[1])
    await db.delete_entry(entry_id)
    text, entities = TextBuilder().add_emoji("delete").add(" Deleted.").build()
    await query.edit_message_text(text, entities=entities, reply_markup=main_menu_keyboard())


# ---------- add flow ----------

async def add_label(update, context):
    context.user_data["new_entry"] = {"label": update.message.text.strip()}
    await update.message.reply_text("Send the Instagram *username*.", parse_mode="Markdown")
    return ADD_USERNAME


async def add_username(update, context):
    context.user_data["new_entry"]["username"] = update.message.text.strip()
    await update.message.reply_text("Send the *password*.", parse_mode="Markdown")
    return ADD_PASSWORD


async def add_password(update, context):
    context.user_data["new_entry"]["password"] = update.message.text.strip()
    # delete the message containing the plaintext password from the chat for hygiene
    try:
        await update.message.delete()
    except Exception:
        pass
    await context.bot.send_message(update.effective_chat.id,
                                    "Followers count? Send a number, or /skip.")
    return ADD_FOLLOWERS


async def add_followers(update, context):
    text = update.message.text.strip()
    context.user_data["new_entry"]["followers"] = None if text == "/skip" else int(text)
    await update.message.reply_text("Following count? Send a number, or /skip.")
    return ADD_FOLLOWING


async def add_following(update, context):
    text = update.message.text.strip()
    context.user_data["new_entry"]["following"] = None if text == "/skip" else int(text)
    await update.message.reply_text("Post count? Send a number, or /skip.")
    return ADD_POSTS


async def add_posts(update, context):
    text = update.message.text.strip()
    context.user_data["new_entry"]["posts"] = None if text == "/skip" else int(text)
    await update.message.reply_text("Verified account? yes/no, or /skip.")
    return ADD_VERIFIED


async def add_verified(update, context):
    text = update.message.text.strip().lower()
    context.user_data["new_entry"]["verified"] = text == "yes"
    await update.message.reply_text("Send a profile photo now, or /skip.")
    return ADD_PHOTO


async def add_photo(update, context):
    photo_file_id = None
    if update.message.photo:
        photo_file_id = update.message.photo[-1].file_id
    data = context.user_data["new_entry"]
    entry_id = await db.add_entry(
        data["label"],
        encrypt(data["username"]),
        encrypt(data["password"]),
        data.get("followers"),
        data.get("following"),
        data.get("posts"),
        data.get("verified", False),
        photo_file_id,
    )
    text, entities = TextBuilder().add_emoji("confirm").add(f" Saved as entry #{entry_id}.").build()
    await update.message.reply_text(text, entities=entities, reply_markup=main_menu_keyboard())
    context.user_data.pop("new_entry", None)
    return ConversationHandler.END


async def add_photo_skip(update, context):
    return await add_photo(update, context)


# ---------- search flow ----------

async def search_query(update, context):
    results = await db.search_entries(update.message.text.strip())
    if not results:
        await update.message.reply_text("No matches.", reply_markup=main_menu_keyboard())
        return ConversationHandler.END
    buttons = [[InlineKeyboardButton(f"👤 {e['label']}", callback_data=f"view_{e['id']}")] for e in results]
    text, entities = TextBuilder().add_emoji("search").add(" Results:").build()
    await update.message.reply_text(text, entities=entities, reply_markup=InlineKeyboardMarkup(buttons))
    return ConversationHandler.END


# ---------- edit flow ----------

async def edit_pick(update, context):
    query = update.callback_query
    await query.answer()
    entry_id = int(query.data.split("_", 1)[1])
    context.user_data["edit_entry_id"] = entry_id
    buttons = [[InlineKeyboardButton(label, callback_data=f"editfield_{key}")]
               for key, label in EDITABLE_FIELDS.items()]
    buttons.append([InlineKeyboardButton("🔑 Password", callback_data="editfield_password"),
                    InlineKeyboardButton("👤 Username", callback_data="editfield_username")])
    text, entities = TextBuilder().add_emoji("edit").add(" What do you want to edit?").build()
    await query.edit_message_text(text, entities=entities, reply_markup=InlineKeyboardMarkup(buttons))
    return EDIT_FIELD


async def edit_field_pick(update, context):
    query = update.callback_query
    await query.answer()
    field = query.data.split("_", 1)[1]
    context.user_data["edit_field"] = field
    await query.edit_message_text(f"Send the new value for *{field}*.", parse_mode="Markdown")
    return EDIT_VALUE


async def edit_value(update, context):
    entry_id = context.user_data["edit_entry_id"]
    field = context.user_data["edit_field"]
    raw = update.message.text.strip()

    if field == "username":
        await db.update_entry(entry_id, "username_enc", encrypt(raw))
    elif field == "password":
        await db.update_entry(entry_id, "password_enc", encrypt(raw))
        try:
            await update.message.delete()
        except Exception:
            pass
    elif field in ("followers", "following", "posts"):
        await db.update_entry(entry_id, field, int(raw))
    elif field == "verified":
        await db.update_entry(entry_id, field, raw.lower() == "yes")
    elif field == "label":
        await db.update_entry(entry_id, field, raw)

    text, entities = TextBuilder().add_emoji("confirm").add(" Updated.").build()
    await context.bot.send_message(update.effective_chat.id, text, entities=entities, reply_markup=main_menu_keyboard())
    return ConversationHandler.END


# ---------- export ----------

async def export_vault(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    entries = await db.all_entries_full()
    if not entries:
        await query.edit_message_text("Vault is empty.", reply_markup=main_menu_keyboard())
        return

    lines = []
    for e in entries:
        lines.append(
            f"Label: {e['label']}\n"
            f"Username: {decrypt(e['username_enc'])}\n"
            f"Password: {decrypt(e['password_enc'])}\n"
            f"Followers: {e['followers']}\n"
            f"Following: {e['following']}\n"
            f"Posts: {e['posts']}\n"
            f"Verified: {e['verified']}\n"
            "----------------------"
        )
    out_path = "/tmp/instagram_vault_export.txt"
    with open(out_path, "w") as f:
        f.write("\n".join(lines))

    with open(out_path, "rb") as f:
        await context.bot.send_document(
            chat_id=OWNER_CHAT_ID,
            document=f,
            filename="instagram_vault_export.txt",
            caption="⚠️ This file is plain text. Delete it once you're done with it.",
        )
    text, entities = TextBuilder().add_emoji("export").add(" Export sent above.").build()
    await query.edit_message_text(text, entities=entities, reply_markup=main_menu_keyboard())


# ---------- back / cancel ----------

async def back_to_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    await query.edit_message_text("🔐 *Instagram Vault* — choose an option:",
                                   parse_mode="Markdown", reply_markup=main_menu_keyboard())


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text, entities = TextBuilder().add_emoji("cancel").add(" Cancelled.").build()
    await update.message.reply_text(text, entities=entities, reply_markup=main_menu_keyboard())
    return ConversationHandler.END


def main():
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("cancel", cancel))

    add_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(menu_router, pattern="^menu_add$")],
        states={
            ADD_LABEL: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_label)],
            ADD_USERNAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_username)],
            ADD_PASSWORD: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_password)],
            ADD_FOLLOWERS: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_followers),
                            CommandHandler("skip", add_followers)],
            ADD_FOLLOWING: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_following),
                            CommandHandler("skip", add_following)],
            ADD_POSTS: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_posts),
                        CommandHandler("skip", add_posts)],
            ADD_VERIFIED: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_verified),
                           CommandHandler("skip", add_verified)],
            ADD_PHOTO: [MessageHandler(filters.PHOTO, add_photo),
                        CommandHandler("skip", add_photo_skip)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )
    app.add_handler(add_conv)

    search_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(menu_router, pattern="^menu_search$")],
        states={SEARCH_QUERY: [MessageHandler(filters.TEXT & ~filters.COMMAND, search_query)]},
        fallbacks=[CommandHandler("cancel", cancel)],
    )
    app.add_handler(search_conv)

    edit_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(edit_pick, pattern="^editpick_")],
        states={
            EDIT_FIELD: [CallbackQueryHandler(edit_field_pick, pattern="^editfield_")],
            EDIT_VALUE: [MessageHandler(filters.TEXT & ~filters.COMMAND, edit_value)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )
    app.add_handler(edit_conv)

    app.add_handler(CallbackQueryHandler(view_card, pattern="^view_"))
    app.add_handler(CallbackQueryHandler(delete_handler, pattern="^del_"))
    app.add_handler(CallbackQueryHandler(back_to_menu, pattern="^menu_back$"))
    app.add_handler(CallbackQueryHandler(menu_router, pattern="^menu_(list|export)$"))

    log.info("Bot starting...")
    app.run_polling()


if __name__ == "__main__":
    main()

