import os
import re
from datetime import timedelta
from pathlib import Path
from dotenv import load_dotenv
from telegram import ChatPermissions, Update
from telegram.constants import ChatMemberStatus
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

load_dotenv()

TOKEN = os.getenv("BOT_TOKEN")
BAD_WORDS_FILE = Path("bad_words.txt")

LINK_PATTERN = re.compile(r"(https?://|t\.me/|telegram\.me/|www\.)", re.IGNORECASE)
ARABIC_DIACRITICS = re.compile(r"[\u064B-\u065F\u0670]")
REPEATED_CHARS = re.compile(r"(.)\1{2,}")


def normalize_text(text: str) -> str:
    text = text.lower()
    text = ARABIC_DIACRITICS.sub("", text)
    text = text.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    text = text.replace("ى", "ي").replace("ة", "ه")
    text = REPEATED_CHARS.sub(r"\1", text)
    return text


def load_banned_words(path: Path) -> set[str]:
    if not path.exists():
        path.write_text("", encoding="utf-8")
        return set()
    words = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        cleaned = line.strip()
        if not cleaned or cleaned.startswith("#"):
            continue
        words.add(normalize_text(cleaned))
    return words


def save_word_to_file(path: Path, word: str) -> None:
    if not path.exists():
        path.write_text("", encoding="utf-8")
    existing = path.read_text(encoding="utf-8")
    sep = "" if (not existing or existing.endswith("\n")) else "\n"
    path.write_text(f"{existing}{sep}{word}\n", encoding="utf-8")


def remove_word_from_file(path: Path, word: str) -> bool:
    if not path.exists():
        return False
    target = normalize_text(word)
    lines = path.read_text(encoding="utf-8").splitlines()
    kept = []
    removed = False
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and normalize_text(stripped) == target:
            removed = True
            continue
        kept.append(line)
    if removed:
        content = "\n".join(kept) + ("\n" if kept else "")
        path.write_text(content, encoding="utf-8")
    return removed


BANNED_WORDS = load_banned_words(BAD_WORDS_FILE)


async def is_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    chat = update.effective_chat
    user = update.effective_user
    if not chat or not user:
        return False
    member = await context.bot.get_chat_member(chat.id, user.id)
    return member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)


async def reload_words_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    global BANNED_WORDS
    if not await is_admin(update, context):
        return
    BANNED_WORDS = load_banned_words(BAD_WORDS_FILE)
    await update.message.reply_text(f"تم تحديث القائمة. العدد الحالي: {len(BANNED_WORDS)}")


async def add_word_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    global BANNED_WORDS
    if not await is_admin(update, context):
        return
    word = " ".join(context.args).strip() if context.args else ""
    if not word:
        await update.message.reply_text("الاستخدام: /addword الكلمة")
        return
    save_word_to_file(BAD_WORDS_FILE, word)
    BANNED_WORDS = load_banned_words(BAD_WORDS_FILE)
    await update.message.reply_text(f"تمت إضافة الكلمة وتحديث القائمة ({len(BANNED_WORDS)}).")


async def del_word_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    global BANNED_WORDS
    if not await is_admin(update, context):
        return
    word = " ".join(context.args).strip() if context.args else ""
    if not word:
        await update.message.reply_text("الاستخدام: /delword الكلمة")
        return
    removed = remove_word_from_file(BAD_WORDS_FILE, word)
    BANNED_WORDS = load_banned_words(BAD_WORDS_FILE)
    if removed:
        await update.message.reply_text(f"تم حذف الكلمة وتحديث القائمة ({len(BANNED_WORDS)}).")
    else:
        await update.message.reply_text("الكلمة غير موجودة في الملف.")


async def ban_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await is_admin(update, context):
        return
    reply = update.message.reply_to_message if update.message else None
    if not reply or not reply.from_user:
        await update.message.reply_text("رد على رسالة العضو ثم أرسل /ban")
        return
    await context.bot.ban_chat_member(update.effective_chat.id, reply.from_user.id)
    await update.message.reply_text("تم حظر العضو.")


async def mute_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await is_admin(update, context):
        return
    reply = update.message.reply_to_message if update.message else None
    if not reply or not reply.from_user:
        await update.message.reply_text("رد على رسالة العضو ثم أرسل /mute")
        return
    until = update.message.date + timedelta(minutes=30)
    perms = ChatPermissions(can_send_messages=False)
    await context.bot.restrict_chat_member(
        update.effective_chat.id,
        reply.from_user.id,
        permissions=perms,
        until_date=until,
    )
    await update.message.reply_text("تم كتم العضو لمدة 30 دقيقة.")


async def protect_messages(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not msg or not chat or not user:
        return
    if chat.type == "private":
        return
    if await is_admin(update, context):
        return

    raw_text = (msg.text or msg.caption or "").strip()
    if not raw_text:
        return

    normalized = normalize_text(raw_text)
    has_link = bool(LINK_PATTERN.search(raw_text))
    has_banned_word = any(word in normalized for word in BANNED_WORDS if word)

    if has_banned_word:
        try:
            await msg.delete()
            await context.bot.ban_chat_member(chat.id, user.id)
            await context.bot.send_message(
                chat_id=chat.id,
                text=f"تم طرد {user.mention_html()} فوراً بسبب استخدام لفظ محظور.",
                parse_mode="HTML",
            )
        except Exception as e:
            print(f"Ban error: {e}")
        return

    if has_link:
        try:
            await msg.delete()
            await context.bot.send_message(
                chat_id=chat.id,
                text=f"تم حذف رابط من {user.mention_html()}.",
                parse_mode="HTML",
            )
        except Exception as e:
            print(f"Delete error: {e}")


def main() -> None:
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN غير موجود في ملف .env")

    app = ApplicationBuilder().token(TOKEN).build()
    app.add_handler(CommandHandler("reload_words", reload_words_cmd))
    app.add_handler(CommandHandler("addword", add_word_cmd))
    app.add_handler(CommandHandler("delword", del_word_cmd))
    app.add_handler(CommandHandler("ban", ban_cmd))
    app.add_handler(CommandHandler("mute", mute_cmd))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, protect_messages))

    print("Guard bot is running...")
    app.run_polling()


if __name__ == "__main__":
    main()
