import os
import re
from datetime import timedelta
from pathlib import Path
from dotenv import load_dotenv
from telegram import Update, ChatPermissions, ReplyKeyboardMarkup
from telegram.constants import ChatMemberStatus
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes, MessageHandler, filters

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_TOKEN")
BAD_WORDS_FILE = Path("bad_words.txt")
LINK_PATTERN = re.compile(r"(https?://|t\.me/|telegram\.me/|www\.)", re.IGNORECASE)
ARABIC_DIACRITICS = re.compile(r"[\u064B-\u065F\u0670]")
REPEATED_CHARS = re.compile(r"(.)\1{2,}")

def normalize_text(text: str) -> str:
    text = text.lower().strip()
    text = ARABIC_DIACRITICS.sub("", text)
    text = text.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    text = text.replace("ى", "ي").replace("ة", "ه")
    text = REPEATED_CHARS.sub(r"\1", text)
    return text.strip(" ؟?!.,،؛")

def load_banned_words(path: Path) -> set[str]:
    if not path.exists():
        path.write_text("", encoding="utf-8")
        return set()
    return {
        normalize_text(line.strip())
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }

def save_word_to_file(path: Path, word: str) -> None:
    with path.open("a", encoding="utf-8") as file:
        file.write(word + "\n")

def remove_word_from_file(path: Path, word: str) -> bool:
    if not path.exists():
        return False
    target = normalize_text(word)
    lines = path.read_text(encoding="utf-8").splitlines()
    kept, removed = [], False
    for line in lines:
        if line.strip() and not line.strip().startswith("#") and normalize_text(line.strip()) == target:
            removed = True
        else:
            kept.append(line)
    if removed:
        path.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
    return removed

BANNED_WORDS = load_banned_words(BAD_WORDS_FILE)

AUTO_REPLIES = {
    "اهلا": "قول السلام عليكم الأول ولك 😂",
    "اهلين": "قول السلام عليكم الأول ولك 😂",
    "هلا": "قول السلام عليكم الأول ولك 😂",
    "السلام عليكم": "وعليكم السلام ورحمة الله وبركاته ❤️",
    "سلام عليكم": "وعليكم السلام ورحمة الله وبركاته ❤️",
    "صباح الخير": "صباح الفل والورد 🌹",
    "صباح النور": "صباح الفل والورد 🌹",
    "مساء الخير": "مساء الفل ❤️",
    "مساء النور": "مساء الفل ❤️",
    "فينكم": "إحنا هنا، إنت اللي مختفي 😂",
    "مين صاحي": "الحارس صاحي ومراقبكم 👀",
    "زهقان": "قوم اتكلم مع الناس بدل الشكوى 😂",
    "بحبكم": "وإحنا بنحب اللمة الحلوة ❤️",
    "محدش بيرد": "أصلهم بيعملوا نفسهم مش شايفين 😂",
    "ههههه": "الضحكة وصلت لكل أرجاء الجروب 🤣",
    "اسكت": "إنتوا الاتنين اهدوا 😂",
    "باي": "رايح فين؟ لسه السهرة مبدأتش!",
    "جعان": "اطلبوا أكل وابعتولي صورة 😂",
    "نمتوا": "الحارس ممنوع عليه النوم 🛡️",
    "عاملين ايه": "كلنا بخير طول ما الجروب منور ❤️",
    "وحشتوني": "الجروب من غيركم ملوش طعم",
    "شكرا": "العفو، دي خدمة الحراسة 😂",
    "ربنا يخليك": "ويخليكم لبعض يا رب ❤️",
    "الحمد لله": "دايمًا وأبدًا 🤍",
    "مبروك": "ألف مبروك يا جماعة 🎉",
    "عيد ميلاد": "كل سنة وصاحب المناسبة طيب 🎂",
    "مين الادمن": "الأدمن موجود، بس متختبروش صبره 😂",
    "في سبام": "الحارس فاتح عينه 👀",
    "لينك": "الروابط تحت المراقبة يا جماعة 🔗",
    "البوت": "أيوه يا فندم، تحت أمرك 🤖",
    "احمينا": "أنا هنا، والنظام فوق الجميع 🛡️",
}

async def is_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    chat, user = update.effective_chat, update.effective_user
    if not chat or not user:
        return False
    try:
        member = await context.bot.get_chat_member(chat.id, user.id)
        return member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
    except Exception:
        return False

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = [["🛡️ خدمات الحماية", "📋 الأوامر"], ["📜 قواعد الجروب", "ℹ️ عن البوت"]]
    await update.effective_message.reply_text(
        "أهلًا بيك في بوت الحماية 🛡️\n\nأنا حارس الجروب ومساعد المشرفين.\nاختار من القائمة أو اكتب /help.",
        reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
    )

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "📋 أوامر بوت الحماية:\n\n/start - القائمة الرئيسية\n/help - المساعدة\n/rules - قواعد الجروب\n"
        "/reload_words - تحديث الكلمات المحظورة\n/addword الكلمة - إضافة كلمة\n/delword الكلمة - حذف كلمة\n"
        "/ban - حظر عضو بالرد على رسالته\n/mute - كتم عضو بالرد على رسالته 30 دقيقة\n\n"
        "الأوامر الإدارية للمشرفين فقط."
    )

async def rules_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "📜 قواعد الجروب:\n1- ممنوع الإعلانات والروابط دون إذن.\n"
        "2- ممنوع الألفاظ المسيئة.\n3- ممنوع الإزعاج.\n4- احترام جميع الأعضاء."
    )

async def menu_buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.effective_message.text
    if text == "🛡️ خدمات الحماية":
        await update.message.reply_text("🛡️ حذف الروابط والكلمات المحظورة، وأوامر كتم وحظر للمشرفين، وردود تلقائية.")
    elif text == "📋 الأوامر":
        await help_command(update, context)
    elif text == "📜 قواعد الجروب":
        await rules_command(update, context)
    elif text == "ℹ️ عن البوت":
        await update.message.reply_text("أنا بوت حماية Telegram 🛡️ مهمتي المساعدة في الحفاظ على نظام الجروب.")

async def reload_words_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global BANNED_WORDS
    if not await is_admin(update, context):
        return
    BANNED_WORDS = load_banned_words(BAD_WORDS_FILE)
    await update.message.reply_text(f"تم تحديث قائمة الكلمات. العدد: {len(BANNED_WORDS)}")

async def add_word_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global BANNED_WORDS
    if not await is_admin(update, context):
        return
    word = " ".join(context.args).strip()
    if not word:
        await update.message.reply_text("الاستخدام: /addword الكلمة")
        return
    save_word_to_file(BAD_WORDS_FILE, word)
    BANNED_WORDS = load_banned_words(BAD_WORDS_FILE)
    await update.message.reply_text("تمت إضافة الكلمة بنجاح.")

async def del_word_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global BANNED_WORDS
    if not await is_admin(update, context):
        return
    word = " ".join(context.args).strip()
    if not word:
        await update.message.reply_text("الاستخدام: /delword الكلمة")
        return
    removed = remove_word_from_file(BAD_WORDS_FILE, word)
    BANNED_WORDS = load_banned_words(BAD_WORDS_FILE)
    await update.message.reply_text("تم حذف الكلمة." if removed else "الكلمة غير موجودة.")

async def ban_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    reply = update.message.reply_to_message
    if not reply or not reply.from_user:
        await update.message.reply_text("رد على رسالة العضو ثم اكتب /ban")
        return
    try:
        await context.bot.ban_chat_member(update.effective_chat.id, reply.from_user.id)
        await update.message.reply_text("تم حظر العضو.")
    except Exception:
        await update.message.reply_text("تعذر الحظر. تأكد من صلاحيات البوت.")

async def mute_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    reply = update.message.reply_to_message
    if not reply or not reply.from_user:
        await update.message.reply_text("رد على رسالة العضو ثم اكتب /mute")
        return
    try:
        await context.bot.restrict_chat_member(
            update.effective_chat.id, reply.from_user.id,
            permissions=ChatPermissions(can_send_messages=False),
            until_date=update.message.date + timedelta(minutes=30)
        )
        await update.message.reply_text("تم كتم العضو لمدة 30 دقيقة.")
    except Exception:
        await update.message.reply_text("تعذر الكتم. تأكد من صلاحيات البوت.")

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg, chat, user = update.effective_message, update.effective_chat, update.effective_user
    if not msg or not chat or not user or user.is_bot or not msg.text:
        return

    if chat.type == "private":
        await menu_buttons(update, context)
        return

    normalized = normalize_text(msg.text)
    reply = AUTO_REPLIES.get(normalized)
    if not reply:
        for phrase in ("عيد ميلاد", "في سبام", "لينك"):
            if phrase in normalized:
                reply = AUTO_REPLIES[phrase]
                break
    if reply:
        await msg.reply_text(reply)
        return

    # المشرفون لا تطبق عليهم فلاتر الحماية، لكن الردود التلقائية تعمل لهم.
    if await is_admin(update, context):
        return

    if any(word in normalized for word in BANNED_WORDS if word):
        try:
            await msg.delete()
            await context.bot.send_message(chat.id, f"⚠️ تم حذف رسالة مخالفة من {user.first_name}.")
        except Exception as exc:
            print(f"Moderation error: {exc}")
        return

    if LINK_PATTERN.search(msg.text):
        try:
            await msg.delete()
            await context.bot.send_message(chat.id, f"🔗 تم حذف رابط من {user.first_name}.")
        except Exception as exc:
            print(f"Delete error: {exc}")

def main():
    if not TOKEN:
        raise RuntimeError("أضف BOT_TOKEN أو TELEGRAM_BOT_TOKEN أو TELEGRAM_TOKEN في Environment Variables.")
    app = ApplicationBuilder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("rules", rules_command))
    app.add_handler(CommandHandler("reload_words", reload_words_cmd))
    app.add_handler(CommandHandler("addword", add_word_cmd))
    app.add_handler(CommandHandler("delword", del_word_cmd))
    app.add_handler(CommandHandler("ban", ban_cmd))
    app.add_handler(CommandHandler("mute", mute_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    print("Guard bot is running...")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
