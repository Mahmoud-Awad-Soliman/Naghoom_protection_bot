import os
import re
import html
import time
import math
import sqlite3
import random
import logging
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

from dotenv import load_dotenv
from telegram import (
    Update,
    ChatPermissions,
    ReplyKeyboardMarkup,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from telegram.constants import ChatMemberStatus
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    CallbackQueryHandler,
    filters,
)

# ============================================================
# إعدادات عامة
# ============================================================

load_dotenv()

TOKEN = (
    os.getenv("BOT_TOKEN")
    or os.getenv("TELEGRAM_BOT_TOKEN")
    or os.getenv("TELEGRAM_TOKEN")
)

DB = Path("bot_data.sqlite3")
BAD_WORDS_FILE = Path("bad_words.txt")

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

RANKS = {
    "ادمن": 1,
    "مدير": 2,
    "مالك": 3,
    "مالك اساسي": 4,
}

LABELS = {
    1: "أدمن",
    2: "مدير",
    3: "مالك",
    4: "مالك أساسي",
}

LINK_RE = re.compile(r"(https?://|t\.me/|telegram\.me/|www\.)", re.I)
DIACRITICS = re.compile(r"[\u064B-\u065F\u0670]")
REPEATS = re.compile(r"(.)\1{2,}")

# ============================================================
# قاعدة البيانات
# ============================================================

def db():
    connection = sqlite3.connect(DB, timeout=20)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def init_db():
    with db() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS ranks(
                chat INTEGER,
                user INTEGER,
                rank TEXT,
                PRIMARY KEY(chat,user)
            )
        """)

        c.execute("""
            CREATE TABLE IF NOT EXISTS settings(
                chat INTEGER,
                feature TEXT,
                enabled INTEGER,
                PRIMARY KEY(chat,feature)
            )
        """)

        c.execute("""
            CREATE TABLE IF NOT EXISTS roulette(
                chat INTEGER,
                user INTEGER,
                name TEXT,
                PRIMARY KEY(chat,user)
            )
        """)

        c.execute("""
            CREATE TABLE IF NOT EXISTS roulette_sessions(
                chat INTEGER PRIMARY KEY
            )
        """)

        c.execute("""
            CREATE TABLE IF NOT EXISTS whisper_pending(
                user INTEGER,
                chat INTEGER,
                target INTEGER,
                PRIMARY KEY(user,chat)
            )
        """)

        # نظام التحذيرات
        c.execute("""
            CREATE TABLE IF NOT EXISTS warnings(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat INTEGER NOT NULL,
                user INTEGER NOT NULL,
                admin INTEGER NOT NULL,
                reason TEXT,
                created TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # نظام المستويات
        c.execute("""
            CREATE TABLE IF NOT EXISTS levels(
                chat INTEGER NOT NULL,
                user INTEGER NOT NULL,
                xp INTEGER DEFAULT 0,
                last_xp INTEGER DEFAULT 0,
                PRIMARY KEY(chat,user)
            )
        """)

        # سجل الإدارة
        c.execute("""
            CREATE TABLE IF NOT EXISTS admin_logs(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat INTEGER NOT NULL,
                admin INTEGER NOT NULL,
                action TEXT NOT NULL,
                target INTEGER,
                details TEXT,
                created TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # الاقتراحات
        c.execute("""
            CREATE TABLE IF NOT EXISTS suggestions(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat INTEGER NOT NULL,
                user INTEGER NOT NULL,
                text TEXT NOT NULL,
                yes INTEGER DEFAULT 0,
                no INTEGER DEFAULT 0,
                status TEXT DEFAULT 'open'
            )
        """)

        c.execute("""
            CREATE TABLE IF NOT EXISTS suggestion_votes(
                suggestion INTEGER NOT NULL,
                user INTEGER NOT NULL,
                vote INTEGER NOT NULL,
                PRIMARY KEY(suggestion,user)
            )
        """)

        # لعبة الأسئلة
        c.execute("""
            CREATE TABLE IF NOT EXISTS quiz_sessions(
                chat INTEGER PRIMARY KEY,
                question TEXT NOT NULL,
                answer TEXT NOT NULL,
                active INTEGER DEFAULT 1
            )
        """)


def norm(text):
    text = DIACRITICS.sub("", (text or "").lower().strip())
    text = text.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    text = text.replace("ى", "ي").replace("ة", "ه")
    text = REPEATS.sub(r"\1", text)
    return text.strip(" ؟?!.,،؛")


def get_rank(chat, user):
    with db() as c:
        row = c.execute(
            "SELECT rank FROM ranks WHERE chat=? AND user=?",
            (chat, user),
        ).fetchone()
    return row[0] if row else None


def level(rank):
    return RANKS.get(rank or "", 0)


def put_rank(chat, user, rank):
    with db() as c:
        c.execute("""
            INSERT INTO ranks(chat,user,rank) VALUES(?,?,?)
            ON CONFLICT(chat,user) DO UPDATE SET rank=excluded.rank
        """, (chat, user, rank))


def remove_rank(chat, user):
    with db() as c:
        c.execute("DELETE FROM ranks WHERE chat=? AND user=?", (chat, user))


def feature_on(chat, feature):
    with db() as c:
        row = c.execute(
            "SELECT enabled FROM settings WHERE chat=? AND feature=?",
            (chat, feature),
        ).fetchone()
    return bool(row[0]) if row else True


def banned_words():
    if not BAD_WORDS_FILE.exists():
        BAD_WORDS_FILE.write_text("", encoding="utf-8")
    return {
        norm(line)
        for line in BAD_WORDS_FILE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }


async def log_admin(chat, admin, action, target=None, details=""):
    with db() as c:
        c.execute("""
            INSERT INTO admin_logs(chat,admin,action,target,details)
            VALUES(?,?,?,?,?)
        """, (chat, admin, action, target, details))


# ============================================================
# صلاحيات المستخدمين
# ============================================================

async def native_member(chat, user, context):
    try:
        return await context.bot.get_chat_member(chat, user)
    except Exception:
        return None


async def is_native_admin(chat, user, context):
    member = await native_member(chat, user, context)
    return bool(
        member and member.status in (
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.OWNER,
        )
    )


async def is_admin(update, context):
    chat = update.effective_chat
    user = update.effective_user
    if not chat or not user:
        return False
    if level(get_rank(chat.id, user.id)) >= 1:
        return True
    return await is_native_admin(chat.id, user.id, context)


async def target_from_reply(update):
    msg = update.effective_message
    if msg and msg.reply_to_message:
        return msg.reply_to_message.from_user
    return None


async def bot_can_restrict(chat_id, context):
    member = await native_member(chat_id, context.bot.id, context)
    return bool(
        member
        and member.status == ChatMemberStatus.ADMINISTRATOR
        and getattr(member, "can_restrict_members", False)
    )


# ============================================================
# البداية والمساعدة والقواعد
# ============================================================

async def start(update, context):
    keyboard = [
        ["🛡️ خدمات الحماية", "📋 الأوامر"],
        ["📜 قواعد الجروب", "ℹ️ عن البوت"],
    ]
    await update.effective_message.reply_text(
        "أهلًا بيك في بوت إدارة الجروب 🛡️\n"
        "اكتب «المساعدة» لعرض الأوامر.",
        reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True),
    )


async def help_cmd(update, context):
    await update.effective_message.reply_text(
        "📋 أوامر البوت:\n\n"
        "👑 الرتب:\n"
        "تعيين_المالك /setowner\n"
        "تعيين_رتبه /setrank ادمن أو مدير أو مالك (بالرد)\n"
        "ازاله_رتبه /delrank (بالرد)\n"
        "الرتب /ranks\n"
        "رتبتي /myrank\n\n"
        "👮 الإدارة:\n"
        "ترقيه /promote (بالرد)\n"
        "تنزيل_مشرف /demote (بالرد)\n"
        "حذف 10 /delete 10 (بالرد)\n"
        "قفل /lock - فتح /unlock\n"
        "كتم 30 /mute 30 (بالرد)\n"
        "فك_الكتم /unmute (بالرد)\n"
        "طرد /kick - حظر /ban - فك_الحظر /unban\n\n"
        "⚠️ التحذيرات:\n"
        "تحذير السبب (بالرد)\n"
        "التحذيرات (بالرد أو لنفسك)\n"
        "ازاله_تحذير (بالرد)\n\n"
        "🏆 المستويات:\n"
        "مستواي - المتصدرين\n\n"
        "🎮 الألعاب:\n"
        "لعبه - انهاء_اللعبه\n\n"
        "💡 اقتراح نص الاقتراح\n"
        "📋 سجل_الاداره\n\n"
        "⚙️ التحكم:\n"
        "تفعيل الحماية/الردود/الروليت\n"
        "تعطيل الحماية/الردود/الروليت\n\n"
        "🎡 روليت - لف\n"
        "آية - أذكار - همس\n\n"
        "📌 الكلمات:\n"
        "اضافه_كلمه كلمة\n"
        "حذف_كلمه كلمة\n"
        "تحديث_الكلمات"
    )


async def rules_cmd(update, context):
    await update.effective_message.reply_text(
        "📜 قواعد الجروب:\n"
        "1- ممنوع الإعلانات والروابط دون إذن.\n"
        "2- ممنوع الألفاظ المسيئة.\n"
        "3- ممنوع الإزعاج.\n"
        "4- احترام الجميع."
    )


async def menu_text(update, context):
    text = update.effective_message.text
    if text == "📋 الأوامر":
        await help_cmd(update, context)
    elif text == "📜 قواعد الجروب":
        await rules_cmd(update, context)
    elif text == "🛡️ خدمات الحماية":
        await update.effective_message.reply_text(
            "حماية الروابط والكلمات، الرتب، الحظر والكتم، "
            "التحذيرات، المستويات، الألعاب والاقتراحات."
        )
    elif text == "ℹ️ عن البوت":
        await update.effective_message.reply_text(
            "بوت إدارة وحماية الجروبات 🛡️"
        )


# ============================================================
# نظام الرتب
# ============================================================

async def setowner(update, context):
    chat = update.effective_chat
    user = update.effective_user
    if not chat or chat.type == "private":
        return

    member = await native_member(chat.id, user.id, context)
    if not member or member.status != ChatMemberStatus.OWNER:
        await update.effective_message.reply_text(
            "تعيين المالك الأساسي لأول مرة متاح لمالك الجروب الأصلي فقط."
        )
        return

    with db() as c:
        exists = c.execute(
            "SELECT 1 FROM ranks WHERE chat=? AND rank='مالك اساسي'",
            (chat.id,),
        ).fetchone()

    if exists:
        await update.effective_message.reply_text("المالك الأساسي متحدد بالفعل.")
        return

    target = await target_from_reply(update) or user
    put_rank(chat.id, target.id, "مالك اساسي")
    await update.effective_message.reply_text(
        f"تم تعيين {target.full_name} مالكًا أساسيًا 👑"
    )
    await log_admin(chat.id, user.id, "تعيين المالك الأساسي", target.id)


async def setrank(update, context):
    chat = update.effective_chat
    actor = update.effective_user
    target = await target_from_reply(update)
    rank = " ".join(context.args).lower().replace("أساسي", "اساسي")

    if not chat or chat.type == "private":
        return
    if not target or rank not in ("ادمن", "مدير", "مالك"):
        await update.effective_message.reply_text(
            "رد على العضو واكتب: تعيين_رتبه ادمن أو مدير أو مالك"
        )
        return

    actor_level = level(get_rank(chat.id, actor.id))
    member = await native_member(chat.id, actor.id, context)
    owner = bool(member and member.status == ChatMemberStatus.OWNER)
    target_level = level(get_rank(chat.id, target.id))

    if not owner and actor_level < 2:
        await update.effective_message.reply_text(
            "تعيين الرتب متاح للمالك الأساسي والمالك والمدير ضمن حدود رتبته."
        )
        return
    if not owner and (level(rank) >= actor_level or target_level >= actor_level):
        await update.effective_message.reply_text(
            "لا يمكنك تعيين رتبة مساوية لرتبتك أو أعلى."
        )
        return

    put_rank(chat.id, target.id, rank)
    await update.effective_message.reply_text(
        f"تم تعيين {target.full_name}: {LABELS[level(rank)]}."
    )
    await log_admin(chat.id, actor.id, "تعيين رتبة", target.id, rank)


async def delrank(update, context):
    chat = update.effective_chat
    actor = update.effective_user
    target = await target_from_reply(update)
    if not chat or not target:
        await update.effective_message.reply_text("رد على العضو واكتب: ازاله_رتبه")
        return

    actor_level = level(get_rank(chat.id, actor.id))
    member = await native_member(chat.id, actor.id, context)
    owner = bool(member and member.status == ChatMemberStatus.OWNER)
    target_level = level(get_rank(chat.id, target.id))

    if target_level == 4 or (
        not owner and (actor_level < 2 or target_level >= actor_level)
    ):
        await update.effective_message.reply_text("مش مسموح لك بتنزيل الرتبة دي.")
        return

    remove_rank(chat.id, target.id)
    await update.effective_message.reply_text(
        f"تم تنزيل رتبة {target.full_name}."
    )
    await log_admin(chat.id, actor.id, "إزالة رتبة", target.id)


async def ranks_cmd(update, context):
    chat = update.effective_chat
    with db() as c:
        rows = c.execute(
            "SELECT user,rank FROM ranks WHERE chat=? ORDER BY rank DESC",
            (chat.id,),
        ).fetchall()

    if not rows:
        await update.effective_message.reply_text("لا توجد رتب مسجلة بعد.")
        return

    lines = ["👑 رتب الجروب:"]
    for uid, rank_name in rows:
        member = await native_member(chat.id, uid, context)
        name = member.user.full_name if member else str(uid)
        lines.append(f"• {LABELS[level(rank_name)]}: {name}")
    await update.effective_message.reply_text("\n".join(lines))


async def myrank(update, context):
    chat = update.effective_chat
    user = update.effective_user
    rank_name = get_rank(chat.id, user.id)
    await update.effective_message.reply_text(
        "رتبتك: " + LABELS.get(level(rank_name), "عضو")
    )


# ============================================================
# رفع وتنزيل مشرف تيليجرام
# ============================================================

async def promote(update, context):
    chat = update.effective_chat
    target = await target_from_reply(update)
    if not target:
        await update.effective_message.reply_text("رد على العضو واكتب: ترقيه")
        return

    member = await native_member(chat.id, update.effective_user.id, context)
    if not member or (
        member.status != ChatMemberStatus.OWNER
        and not getattr(member, "can_promote_members", False)
    ):
        await update.effective_message.reply_text(
            "لازم تكون مشرفًا بصلاحية إضافة مشرفين في تيليجرام."
        )
        return

    try:
        await context.bot.promote_chat_member(
            chat.id, target.id,
            can_delete_messages=True,
            can_restrict_members=True,
            can_invite_users=True,
        )
        await update.effective_message.reply_text(
            f"تم رفع {target.full_name} مشرفًا."
        )
        await log_admin(chat.id, update.effective_user.id, "ترقية مشرف", target.id)
    except Exception:
        logger.exception("Promote failed")
        await update.effective_message.reply_text(
            "تعذر رفعه. تأكد من صلاحيات البوت."
        )


async def demote(update, context):
    chat = update.effective_chat
    target = await target_from_reply(update)
    if not target:
        await update.effective_message.reply_text("رد على المشرف واكتب: تنزيل_مشرف")
        return

    member = await native_member(chat.id, update.effective_user.id, context)
    if not member or (
        member.status != ChatMemberStatus.OWNER
        and not getattr(member, "can_promote_members", False)
    ):
        await update.effective_message.reply_text(
            "لازم تكون مشرفًا بصلاحية إضافة مشرفين."
        )
        return

    try:
        await context.bot.promote_chat_member(
            chat.id, target.id,
            can_change_info=False,
            can_post_messages=False,
            can_edit_messages=False,
            can_delete_messages=False,
            can_invite_users=False,
            can_restrict_members=False,
            can_pin_messages=False,
            can_promote_members=False,
            can_manage_video_chats=False,
        )
        await update.effective_message.reply_text(
            f"تم تنزيل إشراف {target.full_name}."
        )
        await log_admin(chat.id, update.effective_user.id, "تنزيل مشرف", target.id)
    except Exception:
        logger.exception("Demote failed")
        await update.effective_message.reply_text("تعذر تنزيل الإشراف.")


# ============================================================
# الحذف وقفل وفتح الدردشة
# ============================================================

async def delete_cmd(update, context):
    chat = update.effective_chat
    msg = update.effective_message
    if not await is_admin(update, context):
        return

    try:
        count = int(context.args[0])
    except (IndexError, ValueError):
        await msg.reply_text("رد على رسالة واكتب: حذف 10")
        return

    if not msg.reply_to_message or count < 1 or count > 100:
        await msg.reply_text("رد على رسالة واكتب عددًا من 1 إلى 100.")
        return

    start_id = msg.reply_to_message.message_id
    deleted = 0
    for message_id in range(start_id, start_id - count, -1):
        try:
            await context.bot.delete_message(chat.id, message_id)
            deleted += 1
        except Exception:
            pass

    await msg.reply_text(f"تم حذف {deleted} رسالة.")
    await log_admin(chat.id, update.effective_user.id, "حذف رسائل", None, str(deleted))


async def lock_cmd(update, context):
    if not await is_admin(update, context):
        return
    try:
        await context.bot.set_chat_permissions(
            update.effective_chat.id,
            ChatPermissions(can_send_messages=False),
        )
        await update.effective_message.reply_text("🔒 تم قفل الدردشة.")
        await log_admin(
            update.effective_chat.id, update.effective_user.id, "قفل الدردشة"
        )
    except Exception:
        logger.exception("Lock failed")
        await update.effective_message.reply_text(
            "تعذر القفل. تأكد من صلاحيات البوت."
        )


async def unlock_cmd(update, context):
    if not await is_admin(update, context):
        return
    permissions = ChatPermissions(
        can_send_messages=True,
        can_send_audios=True,
        can_send_documents=True,
        can_send_photos=True,
        can_send_videos=True,
        can_send_video_notes=True,
        can_send_voice_notes=True,
        can_send_polls=True,
        can_send_other_messages=True,
        can_add_web_page_previews=True,
    )
    try:
        await context.bot.set_chat_permissions(update.effective_chat.id, permissions)
        await update.effective_message.reply_text("🔓 تم فتح الدردشة.")
        await log_admin(
            update.effective_chat.id, update.effective_user.id, "فتح الدردشة"
        )
    except Exception:
        logger.exception("Unlock failed")
        await update.effective_message.reply_text(
            "تعذر الفتح. تأكد من صلاحيات البوت."
        )


# ============================================================
# الكتم والحظر والطرد
# ============================================================

async def mute_cmd(update, context):
    if not await is_admin(update, context):
        return
    target = await target_from_reply(update)
    if not target:
        await update.effective_message.reply_text("رد على العضو واكتب: كتم 30")
        return
    if target.is_bot:
        await update.effective_message.reply_text("لا يمكن كتم بوت آخر.")
        return

    try:
        mins = max(1, min(int(context.args[0]), 10080)) if context.args else 30
    except (ValueError, TypeError):
        mins = 30

    try:
        await context.bot.restrict_chat_member(
            update.effective_chat.id,
            target.id,
            permissions=ChatPermissions(can_send_messages=False),
            until_date=timedelta(minutes=mins),
        )
        await update.effective_message.reply_text(
            f"تم كتم {target.full_name} لمدة {mins} دقيقة."
        )
        await log_admin(
            update.effective_chat.id, update.effective_user.id,
            "كتم عضو", target.id, f"{mins} دقيقة"
        )
    except Exception:
        logger.exception("Mute failed")
        await update.effective_message.reply_text(
            "تعذر الكتم. تأكد من صلاحيات البوت."
        )


async def unmute_cmd(update, context):
    if not await is_admin(update, context):
        return
    target = await target_from_reply(update)
    if not target:
        await update.effective_message.reply_text("رد على العضو واكتب: فك_الكتم")
        return

    permissions = ChatPermissions(
        can_send_messages=True,
        can_send_audios=True,
        can_send_documents=True,
        can_send_photos=True,
        can_send_videos=True,
        can_send_video_notes=True,
        can_send_voice_notes=True,
        can_send_polls=True,
        can_send_other_messages=True,
        can_add_web_page_previews=True,
    )
    try:
        await context.bot.restrict_chat_member(
            update.effective_chat.id, target.id, permissions=permissions
        )
        await update.effective_message.reply_text(
            f"تم فك كتم {target.full_name}."
        )
        await log_admin(
            update.effective_chat.id, update.effective_user.id,
            "فك كتم عضو", target.id
        )
    except Exception:
        logger.exception("Unmute failed")
        await update.effective_message.reply_text("تعذر فك الكتم.")


async def ban_cmd(update, context):
    if not await is_admin(update, context):
        return
    target = await target_from_reply(update)
    if not target:
        await update.effective_message.reply_text("رد على العضو واكتب: حظر")
        return
    if target.is_bot:
        await update.effective_message.reply_text("لا يمكن حظر بوت بهذه الطريقة.")
        return
    try:
        await context.bot.ban_chat_member(update.effective_chat.id, target.id)
        await update.effective_message.reply_text(f"تم حظر {target.full_name}.")
        await log_admin(
            update.effective_chat.id, update.effective_user.id, "حظر عضو", target.id
        )
    except Exception:
        logger.exception("Ban failed")
        await update.effective_message.reply_text("تعذر الحظر.")


async def kick_cmd(update, context):
    if not await is_admin(update, context):
        return
    target = await target_from_reply(update)
    if not target:
        await update.effective_message.reply_text("رد على العضو واكتب: طرد")
        return
    try:
        await context.bot.ban_chat_member(update.effective_chat.id, target.id)
        await context.bot.unban_chat_member(
            update.effective_chat.id, target.id, only_if_banned=True
        )
        await update.effective_message.reply_text(f"تم طرد {target.full_name}.")
        await log_admin(
            update.effective_chat.id, update.effective_user.id, "طرد عضو", target.id
        )
    except Exception:
        logger.exception("Kick failed")
        await update.effective_message.reply_text("تعذر الطرد.")


async def unban_cmd(update, context):
    if not await is_admin(update, context):
        return
    target = await target_from_reply(update)
    if not target:
        await update.effective_message.reply_text(
            "لفك الحظر، رد على رسالة العضو واكتب: فك_الحظر"
        )
        return
    try:
        await context.bot.unban_chat_member(
            update.effective_chat.id, target.id, only_if_banned=True
        )
        await update.effective_message.reply_text(f"تم فك حظر {target.full_name}.")
        await log_admin(
            update.effective_chat.id, update.effective_user.id,
            "فك حظر عضو", target.id
        )
    except Exception:
        logger.exception("Unban failed")
        await update.effective_message.reply_text("تعذر فك الحظر.")


# ============================================================
# تفعيل وتعطيل المميزات
# ============================================================

FEATURE_ALIASES = {
    "protection": "protection",
    "replies": "replies",
    "roulette": "roulette",
    "الحمايه": "protection",
    "الردود": "replies",
    "الردود التلقائيه": "replies",
    "الروليت": "roulette",
}


async def toggle_cmd(update, context):
    if not await is_admin(update, context):
        return

    feature_text = " ".join(context.args).strip().lower()
    feature = FEATURE_ALIASES.get(norm(feature_text), FEATURE_ALIASES.get(feature_text))

    if feature not in ("protection", "replies", "roulette"):
        await update.effective_message.reply_text(
            "حدد ميزة: الحماية أو الردود أو الروليت."
        )
        return

    command_name = getattr(context, "command_name", None)
    if not command_name:
        raw = update.effective_message.text.split()[0]
        command_name = raw.lstrip("/").split("@")[0]

    enabled = 1 if command_name == "enable" else 0

    with db() as c:
        c.execute("""
            INSERT INTO settings(chat,feature,enabled) VALUES(?,?,?)
            ON CONFLICT(chat,feature)
            DO UPDATE SET enabled=excluded.enabled
        """, (update.effective_chat.id, feature, enabled))

    await update.effective_message.reply_text(
        "تم تفعيل الميزة بنجاح ✅" if enabled else "تم تعطيل الميزة."
    )
    await log_admin(
        update.effective_chat.id, update.effective_user.id,
        "تفعيل ميزة" if enabled else "تعطيل ميزة", None, feature
    )


# ============================================================
# الكلمات المحظورة
# ============================================================

async def reload_words(update, context):
    if not await is_admin(update, context):
        return
    await update.effective_message.reply_text(
        f"تم تحميل {len(banned_words())} كلمة."
    )


async def addword(update, context):
    if not await is_admin(update, context):
        return
    word = " ".join(context.args).strip()
    if not word:
        await update.effective_message.reply_text("استخدم: اضافه_كلمه الكلمة")
        return
    with BAD_WORDS_FILE.open("a", encoding="utf-8") as file:
        file.write(word + "\n")
    await update.effective_message.reply_text("تمت إضافة الكلمة.")
    await log_admin(
        update.effective_chat.id, update.effective_user.id,
        "إضافة كلمة محظورة", None, word
    )


async def delword(update, context):
    if not await is_admin(update, context):
        return
    word = norm(" ".join(context.args))
    if not word:
        await update.effective_message.reply_text("استخدم: حذف_كلمه الكلمة")
        return

    lines = (
        BAD_WORDS_FILE.read_text(encoding="utf-8").splitlines()
        if BAD_WORDS_FILE.exists() else []
    )
    kept = [line for line in lines if norm(line) != word]
    BAD_WORDS_FILE.write_text(
        "\n".join(kept) + ("\n" if kept else ""), encoding="utf-8"
    )
    removed = len(kept) < len(lines)
    await update.effective_message.reply_text(
        "تم حذف الكلمة." if removed else "الكلمة غير موجودة."
    )
    if removed:
        await log_admin(
            update.effective_chat.id, update.effective_user.id,
            "حذف كلمة محظورة", None, word
        )


# ============================================================
# القرآن والأذكار
# ============================================================

AYAT = [
    ("إِنَّ مَعَ الْعُسْرِ يُسْرًا", "الشرح: 6"),
    ("فَاذْكُرُونِي أَذْكُرْكُمْ", "البقرة: 152"),
    ("وَهُوَ مَعَكُمْ أَيْنَ مَا كُنْتُمْ", "الحديد: 4"),
    ("لَا تَقْنَطُوا مِنْ رَحْمَةِ اللَّهِ", "الزمر: 53"),
    ("وَقُلْ رَبِّ زِدْنِي عِلْمًا", "طه: 114"),
    ("إِنَّ اللَّهَ مَعَ الصَّابِرِينَ", "البقرة: 153"),
    ("وَمَن يَتَوَكَّلْ عَلَى اللَّهِ فَهُوَ حَسْبُهُ", "الطلاق: 3"),
]

ADHKAR_MORNING = """🌅 أذكار الصباح
• أصبحنا وأصبح الملك لله، والحمد لله.
• اللهم بك أصبحنا وبك أمسينا وبك نحيا وبك نموت وإليك النشور.
• رضيت بالله ربًا، وبالإسلام دينًا، وبمحمد ﷺ نبيًا. (3 مرات)
• سبحان الله وبحمده. (100 مرة)
• قراءة آية الكرسي وسور الإخلاص والفلق والناس."""

ADHKAR_EVENING = """🌙 أذكار المساء
• أمسينا وأمسى الملك لله، والحمد لله.
• اللهم بك أمسينا وبك أصبحنا وبك نحيا وبك نموت وإليك المصير.
• رضيت بالله ربًا، وبالإسلام دينًا، وبمحمد ﷺ نبيًا. (3 مرات)
• سبحان الله وبحمده. (100 مرة)
• قراءة آية الكرسي وسور الإخلاص والفلق والناس."""


async def ayah(update, context):
    verse, reference = random.choice(AYAT)
    await update.effective_message.reply_text(
        f"📖 {verse}\n﴿ {reference} ﴾"
    )


async def adhkar(update, context):
    await update.effective_message.reply_text(
        ADHKAR_MORNING + "\n\n" + ADHKAR_EVENING
    )


# ============================================================
# الروليت
# ============================================================

async def roulette(update, context):
    chat = update.effective_chat
    if not feature_on(chat.id, "roulette"):
        await update.effective_message.reply_text("الروليت متعطلة حاليًا.")
        return

    with db() as c:
        c.execute("DELETE FROM roulette WHERE chat=?", (chat.id,))
        c.execute(
            "INSERT OR REPLACE INTO roulette_sessions(chat) VALUES(?)",
            (chat.id,),
        )

    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("🎯 اضغط للمشاركة", callback_data=f"join:{chat.id}")
    ]])
    await update.effective_message.reply_text(
        "🎡 بدأت الروليت!\nاضغط للمشاركة أو اكتب «أنا».",
        reply_markup=keyboard,
    )


async def roulette_join(update, context):
    query = update.callback_query
    await query.answer()

    try:
        chat_id = int(query.data.split(":")[1])
    except (ValueError, IndexError):
        return

    user = query.from_user
    with db() as c:
        active = c.execute(
            "SELECT 1 FROM roulette_sessions WHERE chat=?",
            (chat_id,),
        ).fetchone()
        if not active:
            await query.answer("الروليت انتهت.", show_alert=True)
            return

        c.execute(
            "INSERT OR IGNORE INTO roulette(chat,user,name) VALUES(?,?,?)",
            (chat_id, user.id, user.full_name),
        )
        rows = c.execute(
            "SELECT name FROM roulette WHERE chat=? ORDER BY rowid",
            (chat_id,),
        ).fetchall()

    names = "\n".join("• " + row[0] for row in rows)
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("🎯 اضغط للمشاركة", callback_data=f"join:{chat_id}")
    ]])
    try:
        await query.edit_message_text(
            "🎡 المشاركون:\n" + names + "\n\nاضغط للمشاركة للانضمام.",
            reply_markup=keyboard,
        )
    except Exception:
        pass


async def spin(update, context):
    chat = update.effective_chat
    if not await is_admin(update, context):
        await update.effective_message.reply_text("تدوير الروليت للمشرفين فقط.")
        return

    with db() as c:
        active = c.execute(
            "SELECT 1 FROM roulette_sessions WHERE chat=?", (chat.id,)
        ).fetchone()
        rows = c.execute(
            "SELECT user,name FROM roulette WHERE chat=?", (chat.id,)
        ).fetchall()

    if not active:
        await update.effective_message.reply_text(
            "مفيش روليت شغالة. اكتب «روليت» الأول."
        )
        return
    if not rows:
        await update.effective_message.reply_text("مفيش مشاركين لسه.")
        return

    winner = random.choice(rows)
    with db() as c:
        c.execute("DELETE FROM roulette WHERE chat=?", (chat.id,))
        c.execute("DELETE FROM roulette_sessions WHERE chat=?", (chat.id,))

    await update.effective_message.reply_text(
        f"🎉 الفائز في الروليت: {winner[1]}!"
    )


# ============================================================
# الهمس الخاص
# ============================================================

async def whisper_cmd(update, context):
    chat = update.effective_chat
    sender = update.effective_user
    target = await target_from_reply(update)

    if not target:
        await update.effective_message.reply_text(
            "رد على رسالة الشخص واكتب «همس».\n"
            "لازم تكون بدأت محادثة خاصة مع البوت."
        )
        return
    if target.is_bot or target.id == sender.id:
        await update.effective_message.reply_text("اختار عضوًا آخر.")
        return

    with db() as c:
        c.execute("""
            INSERT OR REPLACE INTO whisper_pending(user,chat,target)
            VALUES(?,?,?)
        """, (sender.id, chat.id, target.id))

    try:
        await context.bot.send_message(
            sender.id,
            f"🤫 اكتب الآن رسالة الهمس الموجهة إلى {target.full_name}."
        )
        await update.effective_message.reply_text(
            "بعتلك في الخاص عشان تكتب الهمسة."
        )
    except Exception:
        await update.effective_message.reply_text(
            "افتح البوت في الخاص واضغط Start أولًا، ثم أعد أمر الهمس."
        )


async def private_text(update, context):
    user = update.effective_user
    text = update.effective_message.text

    with db() as c:
        row = c.execute(
            "SELECT chat,target FROM whisper_pending WHERE user=?",
            (user.id,),
        ).fetchone()

    if row:
        chat_id, target_id = row
        try:
            await context.bot.send_message(
                target_id, "🤫 همسة خاصة:\n" + text
            )
            await update.effective_message.reply_text("تم إرسال الهمسة في الخاص.")
        except Exception:
            await update.effective_message.reply_text(
                "لم أستطع إرسال الهمسة. الطرف الآخر لازم يفتح البوت ويضغط Start أولًا."
            )
        with db() as c:
            c.execute("DELETE FROM whisper_pending WHERE user=?", (user.id,))
        return

    await menu_text(update, context)


# ============================================================
# الترحيب والوداع
# ============================================================

async def welcome_new_members(update, context):
    msg = update.effective_message
    if not msg:
        return

    for member in msg.new_chat_members or []:
        if member.is_bot:
            continue
        name = html.escape(member.full_name)
        mention = f'<a href="tg://user?id={member.id}">{name}</a>'
        welcome = (
            f"أهلاً {mention} 🥀🍁\n\n"
            "لا تُسِئ اللفظ وإن ضاق عليك الرد 🤍💫"
        )
        await msg.reply_text(welcome, parse_mode="HTML")


async def goodbye_member(update, context):
    msg = update.effective_message
    if not msg or not msg.left_chat_member:
        return
    member = msg.left_chat_member
    if member.is_bot:
        return
    name = html.escape(member.full_name)
    await msg.reply_text(
        f"👋 مع السلامة يا {name}\n\nنتمنى نشوفك تاني قريب 🤍🍁",
        parse_mode="HTML",
    )


# ============================================================
# نظام التحذيرات
# ============================================================

async def warn_cmd(update, context):
    if not await is_admin(update, context):
        return
    target = await target_from_reply(update)
    if not target:
        await update.effective_message.reply_text(
            "رد على العضو واكتب: تحذير السبب"
        )
        return
    if target.is_bot or target.id == update.effective_user.id:
        await update.effective_message.reply_text("لا يمكن تحذير هذا الحساب.")
        return

    reason = " ".join(context.args).strip() or "بدون سبب"
    with db() as c:
        c.execute("""
            INSERT INTO warnings(chat,user,admin,reason)
            VALUES(?,?,?,?)
        """, (update.effective_chat.id, target.id, update.effective_user.id, reason))
        count = c.execute(
            "SELECT COUNT(*) FROM warnings WHERE chat=? AND user=?",
            (update.effective_chat.id, target.id),
        ).fetchone()[0]

    await log_admin(
        update.effective_chat.id, update.effective_user.id,
        "تحذير عضو", target.id, reason
    )
    await update.effective_message.reply_text(
        f"⚠️ تم تحذير {target.full_name}\n"
        f"السبب: {reason}\n"
        f"عدد التحذيرات: {count}/3"
        + ("\nوصل العضو إلى 3 تحذيرات. يرجى مراجعة حالته من الإدارة."
           if count == 3 else "")
    )


async def warnings_cmd(update, context):
    if not await is_admin(update, context):
        # يسمح للعضو بعرض تحذيراته هو فقط
        target = await target_from_reply(update)
        if target and target.id != update.effective_user.id:
            return
    else:
        target = await target_from_reply(update) or update.effective_user

    if not target:
        target = update.effective_user

    with db() as c:
        rows = c.execute("""
            SELECT reason,created FROM warnings
            WHERE chat=? AND user=? ORDER BY id DESC
        """, (update.effective_chat.id, target.id)).fetchall()

    if not rows:
        await update.effective_message.reply_text(
            f"لا توجد تحذيرات على {target.full_name}."
        )
        return

    lines = [
        f"⚠️ تحذيرات {target.full_name}:",
        f"العدد: {len(rows)}",
        "",
    ]
    for index, (reason, created) in enumerate(rows, 1):
        lines.append(f"{index}- {reason} ({created})")
    await update.effective_message.reply_text("\n".join(lines))


async def unwarn_cmd(update, context):
    if not await is_admin(update, context):
        return
    target = await target_from_reply(update)
    if not target:
        await update.effective_message.reply_text(
            "رد على العضو واكتب: ازاله_تحذير"
        )
        return

    with db() as c:
        row = c.execute("""
            SELECT id FROM warnings
            WHERE chat=? AND user=? ORDER BY id DESC LIMIT 1
        """, (update.effective_chat.id, target.id)).fetchone()
        if row:
            c.execute("DELETE FROM warnings WHERE id=?", (row[0],))
        count = c.execute(
            "SELECT COUNT(*) FROM warnings WHERE chat=? AND user=?",
            (update.effective_chat.id, target.id),
        ).fetchone()[0]

    if not row:
        await update.effective_message.reply_text("العضو ليس لديه تحذيرات.")
        return

    await log_admin(
        update.effective_chat.id, update.effective_user.id,
        "إزالة تحذير", target.id
    )
    await update.effective_message.reply_text(
        f"تمت إزالة آخر تحذير من {target.full_name}.\n"
        f"التحذيرات المتبقية: {count}"
    )


# ============================================================
# نظام المستويات والنقاط
# ============================================================

XP_COOLDOWN_SECONDS = 60
XP_PER_MESSAGE = 5
XP_PER_WIN = 15


async def add_xp(chat, user, amount=XP_PER_MESSAGE, force=False):
    now = int(time.time())
    with db() as c:
        row = c.execute(
            "SELECT xp,last_xp FROM levels WHERE chat=? AND user=?",
            (chat, user),
        ).fetchone()

        old_xp = row[0] if row else 0
        last_xp = row[1] if row else 0

        if not force and row and now - last_xp < XP_COOLDOWN_SECONDS:
            return None

        old_level = int(math.sqrt(old_xp / 100)) + 1
        new_xp = old_xp + amount
        new_level = int(math.sqrt(new_xp / 100)) + 1

        c.execute("""
            INSERT INTO levels(chat,user,xp,last_xp)
            VALUES(?,?,?,?)
            ON CONFLICT(chat,user)
            DO UPDATE SET xp=excluded.xp,last_xp=excluded.last_xp
        """, (chat, user, new_xp, now))

    return {
        "xp": new_xp,
        "old_level": old_level,
        "new_level": new_level,
    }


async def mylevel_cmd(update, context):
    user = update.effective_user
    chat = update.effective_chat
    with db() as c:
        row = c.execute(
            "SELECT xp FROM levels WHERE chat=? AND user=?",
            (chat.id, user.id),
        ).fetchone()

    xp = row[0] if row else 0
    current_level = int(math.sqrt(xp / 100)) + 1
    next_level_xp = current_level ** 2 * 100
    await update.effective_message.reply_text(
        f"🏆 مستوى {user.first_name}\n\n"
        f"⭐ المستوى: {current_level}\n"
        f"✨ النقاط: {xp}\n"
        f"🎯 المستوى القادم عند: {next_level_xp} نقطة"
    )


async def top_cmd(update, context):
    chat = update.effective_chat
    with db() as c:
        rows = c.execute("""
            SELECT user,xp FROM levels WHERE chat=?
            ORDER BY xp DESC LIMIT 10
        """, (chat.id,)).fetchall()

    if not rows:
        await update.effective_message.reply_text("لا توجد نقاط مسجلة بعد.")
        return

    lines = ["🏆 أفضل 10 أعضاء نشاطًا:\n"]
    for index, (uid, xp) in enumerate(rows, 1):
        member = await native_member(chat.id, uid, context)
        name = member.user.first_name if member else str(uid)
        member_level = int(math.sqrt(xp / 100)) + 1
        lines.append(
            f"{index}. {name} — المستوى {member_level} ({xp} XP)"
        )
    await update.effective_message.reply_text("\n".join(lines))


# ============================================================
# الألعاب الجماعية: سؤال وجواب
# ============================================================

QUESTIONS = [
    ("ما عاصمة مصر؟", "القاهرة"),
    ("كم عدد أيام الأسبوع؟", "7"),
    ("ما الكوكب المعروف بالكوكب الأحمر؟", "المريخ"),
    ("ما أكبر محيط في العالم؟", "الهادي"),
    ("كم عدد حروف اللغة العربية؟", "28"),
    ("ما الحيوان الملقب بسفينة الصحراء؟", "الجمل"),
    ("ما ناتج 8 × 7؟", "56"),
    ("ما عاصمة السعودية؟", "الرياض"),
]


async def game_cmd(update, context):
    chat = update.effective_chat
    question, answer = random.choice(QUESTIONS)
    with db() as c:
        c.execute("""
            INSERT OR REPLACE INTO quiz_sessions(chat,question,answer,active)
            VALUES(?,?,?,1)
        """, (chat.id, question, norm(answer)))
    await update.effective_message.reply_text(
        "🎮 لعبة سؤال وجواب بدأت!\n\n"
        f"❓ {question}\n\n"
        "أول شخص يجاوب صح يفوز!"
    )


async def check_game_answer(update, context, raw_text):
    chat = update.effective_chat
    user = update.effective_user

    with db() as c:
        row = c.execute("""
            SELECT answer FROM quiz_sessions
            WHERE chat=? AND active=1
        """, (chat.id,)).fetchone()

        if not row or norm(raw_text) != row[0]:
            return False

        c.execute("DELETE FROM quiz_sessions WHERE chat=?", (chat.id,))

    await update.effective_message.reply_text(
        f"🎉 إجابة صحيحة!\nالفائز: {user.first_name} 🏆"
    )

    result = await add_xp(chat.id, user.id, XP_PER_WIN, force=True)
    if result and result["new_level"] > result["old_level"]:
        await update.effective_message.reply_text(
            f"🎊 وصلت للمستوى {result['new_level']}!"
        )
    return True


async def end_game_cmd(update, context):
    if not await is_admin(update, context):
        return
    with db() as c:
        c.execute("DELETE FROM quiz_sessions WHERE chat=?", (update.effective_chat.id,))
    await update.effective_message.reply_text("تم إنهاء اللعبة.")
    await log_admin(
        update.effective_chat.id, update.effective_user.id, "إنهاء اللعبة"
    )


# ============================================================
# نظام الاقتراحات والتصويت
# ============================================================

async def suggest_cmd(update, context):
    chat = update.effective_chat
    user = update.effective_user
    suggestion_text = " ".join(context.args).strip()

    if not suggestion_text:
        await update.effective_message.reply_text(
            "اكتب اقتراحك بعد كلمة اقتراح.\n"
            "مثال: اقتراح إضافة لعبة جديدة"
        )
        return
    if len(suggestion_text) > 700:
        await update.effective_message.reply_text(
            "الاقتراح طويل جدًا، اختصره إلى 700 حرف."
        )
        return

    with db() as c:
        cursor = c.execute("""
            INSERT INTO suggestions(chat,user,text)
            VALUES(?,?,?)
        """, (chat.id, user.id, suggestion_text))
        suggestion_id = cursor.lastrowid

    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton(
            "👍 موافق 0", callback_data=f"vote:{suggestion_id}:1"
        ),
        InlineKeyboardButton(
            "👎 غير موافق 0", callback_data=f"vote:{suggestion_id}:0"
        ),
    ]])

    await update.effective_message.reply_text(
        f"💡 اقتراح جديد #{suggestion_id}\n\n"
        f"{html.escape(suggestion_text)}\n\n"
        f"👤 بواسطة: {html.escape(user.first_name)}",
        reply_markup=keyboard,
        parse_mode="HTML",
    )


async def suggestion_vote(update, context):
    query = update.callback_query
    await query.answer()

    try:
        _, suggestion_id_text, vote_text = query.data.split(":")
        suggestion_id = int(suggestion_id_text)
        vote = int(vote_text)
    except (ValueError, AttributeError):
        return

    chat_id = query.message.chat.id
    user_id = query.from_user.id

    with db() as c:
        suggestion = c.execute("""
            SELECT status FROM suggestions WHERE id=? AND chat=?
        """, (suggestion_id, chat_id)).fetchone()

        if not suggestion or suggestion[0] != "open":
            await query.answer("الاقتراح غير متاح للتصويت.", show_alert=True)
            return

        c.execute("""
            INSERT INTO suggestion_votes(suggestion,user,vote)
            VALUES(?,?,?)
            ON CONFLICT(suggestion,user)
            DO UPDATE SET vote=excluded.vote
        """, (suggestion_id, user_id, vote))

        yes, no = c.execute("""
            SELECT
                SUM(CASE WHEN vote=1 THEN 1 ELSE 0 END),
                SUM(CASE WHEN vote=0 THEN 1 ELSE 0 END)
            FROM suggestion_votes WHERE suggestion=?
        """, (suggestion_id,)).fetchone()

    yes = yes or 0
    no = no or 0
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton(
            f"👍 موافق {yes}", callback_data=f"vote:{suggestion_id}:1"
        ),
        InlineKeyboardButton(
            f"👎 غير موافق {no}", callback_data=f"vote:{suggestion_id}:0"
        ),
    ]])

    try:
        await query.edit_message_reply_markup(reply_markup=keyboard)
    except Exception:
        pass


# ============================================================
# سجل الإدارة
# ============================================================

async def logs_cmd(update, context):
    if not await is_admin(update, context):
        return

    with db() as c:
        rows = c.execute("""
            SELECT admin,action,target,details,created
            FROM admin_logs
            WHERE chat=?
            ORDER BY id DESC LIMIT 15
        """, (update.effective_chat.id,)).fetchall()

    if not rows:
        await update.effective_message.reply_text(
            "📋 لا توجد عمليات مسجلة حتى الآن."
        )
        return

    lines = ["📋 آخر عمليات الإدارة:\n"]
    for admin_id, action, target, details, created in rows:
        lines.append(
            f"• {action}\n"
            f"المشرف: {admin_id}\n"
            f"العضو: {target if target is not None else '-'}\n"
            f"التفاصيل: {details or '-'}\n"
            f"التاريخ: {created}\n"
        )
    await update.effective_message.reply_text("\n".join(lines))


# ============================================================
# الردود التلقائية
# ============================================================

AUTO_REPLIES = {
    "اهلا": "قول السلام عليكم الأول ولك 😂",
    "اهلين": "قول السلام عليكم الأول ولك 😂",
    "هلا": "قول السلام عليكم الأول ولك 😂",
    "السلام عليكم": "وعليكم السلام ورحمة الله وبركاته ❤️",
    "سلام عليكم": "وعليكم السلام ورحمة الله وبركاته ❤️",
    "صباح الخير": "صباح الفل والورد 🌹",
    "مساء الخير": "مساء الفل ❤️",
    "فينكم": "إحنا هنا، إنت اللي مختفي 😂",
    "مين صاحي": "الحارس صاحي ومراقبكم 👀",
    "زهقان": "قوم اتكلم مع الناس بدل الشكوى 😂",
    "بحبكم": "وإحنا بنحب اللمة الحلوة ❤️",
    "شكرا": "العفو، دي خدمة الحراسة 😂",
    "الحمد لله": "دايمًا وأبدًا 🤍",
    "مبروك": "ألف مبروك يا جماعة 🎉",
    "البوت": "أيوه يا فندم، تحت أمرك 🤖",
}


# ============================================================
# توجيه الأوامر العربية
# ============================================================

ARABIC_COMMANDS = {
    "ابدا": "start",
    "مساعده": "help",
    "الاوامر": "help",
    "القواعد": "rules",

    "تعيين_المالك": "setowner",
    "تعيين_رتبه": "setrank",
    "ازاله_رتبه": "delrank",
    "الرتب": "ranks",
    "رتبتي": "myrank",

    "ترقيه": "promote",
    "تنزيل_مشرف": "demote",
    "حذف": "delete",

    "قفل": "lock",
    "فتح": "unlock",
    "كتم": "mute",
    "فك_الكتم": "unmute",
    "حظر": "ban",
    "طرد": "kick",
    "فك_الحظر": "unban",

    "تفعيل": "enable",
    "تعطيل": "disable",

    "تحديث_الكلمات": "reload_words",
    "اضافه_كلمه": "addword",
    "حذف_كلمه": "delword",

    "ايه": "ayah",
    "اذكار": "adhkar",
    "روليت": "roulette",
    "لف": "spin",
    "همس": "whisper",

    "تحذير": "warn",
    "التحذيرات": "warnings",
    "عرض_التحذيرات": "warnings",
    "ازاله_تحذير": "unwarn",

    "مستواي": "mylevel",
    "مستوى": "mylevel",
    "المتصدرين": "top",
    "الاوائل": "top",

    "لعبه": "game",
    "انهاء_اللعبه": "endgame",

    "اقتراح": "suggest",
    "سجل_الاداره": "logs",
}


COMMAND_FUNCTIONS = {
    "start": start,
    "help": help_cmd,
    "rules": rules_cmd,
    "setowner": setowner,
    "setrank": setrank,
    "delrank": delrank,
    "ranks": ranks_cmd,
    "myrank": myrank,
    "promote": promote,
    "demote": demote,
    "delete": delete_cmd,
    "lock": lock_cmd,
    "unlock": unlock_cmd,
    "mute": mute_cmd,
    "unmute": unmute_cmd,
    "ban": ban_cmd,
    "kick": kick_cmd,
    "unban": unban_cmd,
    "enable": toggle_cmd,
    "disable": toggle_cmd,
    "reload_words": reload_words,
    "addword": addword,
    "delword": delword,
    "ayah": ayah,
    "adhkar": adhkar,
    "roulette": roulette,
    "spin": spin,
    "whisper": whisper_cmd,
    "warn": warn_cmd,
    "warnings": warnings_cmd,
    "unwarn": unwarn_cmd,
    "mylevel": mylevel_cmd,
    "top": top_cmd,
    "game": game_cmd,
    "endgame": end_game_cmd,
    "suggest": suggest_cmd,
    "logs": logs_cmd,
}


class CommandContextAdapter:
    """يمرر args واسم الأمر مع الاحتفاظ بباقي خصائص Context الأصلي."""

    def __init__(self, original, args, command_name):
        self._original = original
        self.args = args
        self.command_name = command_name

    def __getattr__(self, name):
        return getattr(self._original, name)


async def dispatch_arabic_command(update, context):
    msg = update.effective_message
    if not msg or not msg.text:
        return False

    parts = msg.text.strip().split()
    if not parts:
        return False

    command_key = norm(parts[0]).replace(" ", "_")
    function_name = ARABIC_COMMANDS.get(command_key)
    if not function_name:
        return False

    function = COMMAND_FUNCTIONS.get(function_name)
    if not function:
        return False

    command_context = CommandContextAdapter(
        context,
        parts[1:],
        function_name,
    )
    await function(update, command_context)
    return True


# ============================================================
# استقبال الرسائل
# ============================================================

async def handle_text(update, context):
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user

    if not msg or not chat or not user or user.is_bot or not msg.text:
        return

    if chat.type == "private":
        await private_text(update, context)
        return

    # أوامر عربية نصية
    if await dispatch_arabic_command(update, context):
        return

    text = norm(msg.text)

    # إجابة لعبة سؤال وجواب
    if await check_game_answer(update, context, msg.text):
        return

    # نقاط النشاط: رسالة واحدة كل 60 ثانية لكل عضو في كل جروب
    result = await add_xp(chat.id, user.id)
    if result and result["new_level"] > result["old_level"]:
        await msg.reply_text(
            f"🎉 مبروك يا {user.first_name}!\n"
            f"وصلت للمستوى {result['new_level']} 🏆"
        )

    if text in ("ايه", "ايات", "ايه قران"):
        await ayah(update, context)
        return

    if text in ("اذكار", "اذكار الصباح", "اذكار المساء"):
        await adhkar(update, context)
        return

    if text == "انا" and feature_on(chat.id, "roulette"):
        with db() as c:
            active = c.execute(
                "SELECT 1 FROM roulette_sessions WHERE chat=?",
                (chat.id,),
            ).fetchone()
            if active:
                c.execute(
                    "INSERT OR IGNORE INTO roulette(chat,user,name) VALUES(?,?,?)",
                    (chat.id, user.id, user.full_name),
                )
        if active:
            await msg.reply_text(
                f"تمت إضافتك للروليت يا {user.first_name} 🎯"
            )
            return

    if feature_on(chat.id, "replies"):
        response = AUTO_REPLIES.get(text)
        if response:
            await msg.reply_text(response)
            return

    if await is_admin(update, context):
        return

    if not feature_on(chat.id, "protection"):
        return

    words = banned_words()
    if any(word and word in text for word in words):
        try:
            await msg.delete()
        except Exception:
            logger.warning("Could not delete prohibited-word message")
        return

    if LINK_RE.search(msg.text):
        try:
            await msg.delete()
        except Exception:
            logger.warning("Could not delete link message")


# ============================================================
# تسجيل الأوامر وتشغيل البوت
# ============================================================

def main():
    if not TOKEN:
        raise RuntimeError(
            "أضف BOT_TOKEN في Environment Variables."
        )

    init_db()

    app = ApplicationBuilder().token(TOKEN).build()

    # الأوامر الإنجليزية القديمة + الجديدة
    for name, function in COMMAND_FUNCTIONS.items():
        app.add_handler(CommandHandler(name, function))

    # أزرار الروليت والاقتراحات
    app.add_handler(
        CallbackQueryHandler(roulette_join, pattern=r"^join:")
    )
    app.add_handler(
        CallbackQueryHandler(suggestion_vote, pattern=r"^vote:")
    )

    # أحداث دخول وخروج الأعضاء
    app.add_handler(
        MessageHandler(
            filters.StatusUpdate.NEW_CHAT_MEMBERS,
            welcome_new_members,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.StatusUpdate.LEFT_CHAT_MEMBER,
            goodbye_member,
        )
    )

    # الرسائل النصية العادية
    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_text,
        )
    )

    logger.info("Group management bot is running...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
