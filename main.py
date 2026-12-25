import os
import re
import sqlite3
import random
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv
from telegram import (
    Update, ChatPermissions, ReplyKeyboardMarkup,
    InlineKeyboardMarkup, InlineKeyboardButton
)
from telegram.constants import ChatMemberStatus
from telegram.ext import (
    ApplicationBuilder, CommandHandler, ContextTypes,
    MessageHandler, CallbackQueryHandler, filters
)

load_dotenv()

TOKEN = (
    os.getenv("BOT_TOKEN")
    or os.getenv("TELEGRAM_BOT_TOKEN")
    or os.getenv("TELEGRAM_TOKEN")
)

DB = Path("bot_data.sqlite3")
BAD_WORDS_FILE = Path("bad_words.txt")

RANKS = {
    "ادمن": 1,
    "مدير": 2,
    "مالك": 3,
    "مالك اساسي": 4
}

LABELS = {
    1: "أدمن",
    2: "مدير",
    3: "مالك",
    4: "مالك أساسي"
}

LINK_RE = re.compile(
    r"(https?://|t\.me/|telegram\.me/|www\.)",
    re.I
)

DIACRITICS = re.compile(r"[\u064B-\u065F\u0670]")
REPEATS = re.compile(r"(.)\1{2,}")


# =========================
# قاعدة البيانات
# =========================

def db():
    return sqlite3.connect(DB)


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


def norm(text):
    text = DIACRITICS.sub("", text.lower().strip())
    text = text.replace("أ", "ا")
    text = text.replace("إ", "ا")
    text = text.replace("آ", "ا")
    text = text.replace("ى", "ي")
    text = text.replace("ة", "ه")
    return REPEATS.sub(r"\1", text).strip(" ؟?!.,،؛")


def get_rank(chat, user):
    with db() as c:
        row = c.execute(
            "SELECT rank FROM ranks WHERE chat=? AND user=?",
            (chat, user)
        ).fetchone()
    return row[0] if row else None


def level(rank):
    return RANKS.get(rank or "", 0)


def put_rank(chat, user, rank):
    with db() as c:
        c.execute("""
        INSERT INTO ranks VALUES(?,?,?)
        ON CONFLICT(chat,user)
        DO UPDATE SET rank=excluded.rank
        """, (chat, user, rank))


def remove_rank(chat, user):
    with db() as c:
        c.execute(
            "DELETE FROM ranks WHERE chat=? AND user=?",
            (chat, user)
        )


def feature_on(chat, feature):
    with db() as c:
        row = c.execute(
            "SELECT enabled FROM settings WHERE chat=? AND feature=?",
            (chat, feature)
        ).fetchone()
    return bool(row[0]) if row else True


def banned_words():
    if not BAD_WORDS_FILE.exists():
        BAD_WORDS_FILE.write_text("", encoding="utf-8")

    return {
        norm(x)
        for x in BAD_WORDS_FILE.read_text(encoding="utf-8").splitlines()
        if x.strip() and not x.lstrip().startswith("#")
    }


# =========================
# صلاحيات المستخدمين
# =========================

async def native_member(chat, user, context):
    try:
        return await context.bot.get_chat_member(chat, user)
    except Exception:
        return None


async def is_native_admin(chat, user, context):
    m = await native_member(chat, user, context)
    return bool(
        m and m.status in (
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.OWNER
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


# =========================
# البداية والمساعدة
# =========================

async def start(update, context):
    keyboard = [
        ["🛡️ خدمات الحماية", "📋 الأوامر"],
        ["📜 قواعد الجروب", "ℹ️ عن البوت"]
    ]

    await update.effective_message.reply_text(
        "أهلًا بيك في بوت إدارة الجروب 🛡️\n"
        "اكتب /help لعرض الأوامر.",
        reply_markup=ReplyKeyboardMarkup(
            keyboard, resize_keyboard=True
        )
    )


async def help_cmd(update, context):
    await update.effective_message.reply_text(
        "📋 أوامر البوت:\n\n"
        "👑 الرتب:\n"
        "/setowner - تعيين المالك الأساسي\n"
        "/setrank ادمن أو مدير أو مالك\n"
        "/delrank - تنزيل رتبة\n"
        "/ranks - عرض الرتب\n"
        "/myrank - معرفة رتبتك\n\n"
        "👮 الإدارة:\n"
        "/promote - رفع مشرف تيليجرام\n"
        "/demote - تنزيل مشرف تيليجرام\n"
        "/delete 10 - حذف عدد رسائل\n"
        "/lock - قفل الدردشة\n"
        "/unlock - فتح الدردشة\n"
        "/mute 30 - كتم بالدقائق\n"
        "/unmute - فك الكتم\n"
        "/kick - طرد\n"
        "/ban - حظر\n"
        "/unban - فك الحظر\n\n"
        "⚙️ التحكم:\n"
        "/enable protection\n"
        "/disable protection\n"
        "/enable replies\n"
        "/disable replies\n"
        "/enable roulette\n"
        "/disable roulette\n\n"
        "🎡 /roulette - بدء الروليت\n"
        "/spin - اختيار الفائز\n"
        "/ayah - آية قرآنية\n"
        "/adhkar - الأذكار\n"
        "/whisper - إرسال همسة خاصة\n\n"
        "📌 أوامر الكلمات:\n"
        "/addword كلمة\n"
        "/delword كلمة\n"
        "/reload_words"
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
    t = update.effective_message.text

    if t == "📋 الأوامر":
        await help_cmd(update, context)

    elif t == "📜 قواعد الجروب":
        await rules_cmd(update, context)

    elif t == "🛡️ خدمات الحماية":
        await update.effective_message.reply_text(
            "حماية الروابط والكلمات، الرتب، "
            "الحظر والكتم، الروليت والقرآن والأذكار."
        )

    elif t == "ℹ️ عن البوت":
        await update.effective_message.reply_text(
            "بوت إدارة وحماية الجروبات 🛡️"
        )


# =========================
# نظام الرتب
# =========================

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
            (chat.id,)
        ).fetchone()

    if exists:
        await update.effective_message.reply_text(
            "المالك الأساسي متحدد بالفعل."
        )
        return

    target = await target_from_reply(update) or user
    put_rank(chat.id, target.id, "مالك اساسي")

    await update.effective_message.reply_text(
        f"تم تعيين {target.full_name} مالكًا أساسيًا 👑"
    )


async def setrank(update, context):
    chat = update.effective_chat
    actor = update.effective_user
    target = await target_from_reply(update)

    rank = " ".join(context.args).lower().replace("أساسي", "اساسي")

    if not chat or chat.type == "private":
        return

    if not target or rank not in ("ادمن", "مدير", "مالك"):
        await update.effective_message.reply_text(
            "رد على العضو واكتب /setrank ادمن أو مدير أو مالك"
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

    if not owner and (
        level(rank) >= actor_level or target_level >= actor_level
    ):
        await update.effective_message.reply_text(
            "لا يمكنك تعيين رتبة مساوية لرتبتك أو أعلى."
        )
        return

    put_rank(chat.id, target.id, rank)

    await update.effective_message.reply_text(
        f"تم تعيين {target.full_name}: {LABELS[level(rank)]}."
    )


async def delrank(update, context):
    chat = update.effective_chat
    actor = update.effective_user
    target = await target_from_reply(update)

    if not chat or not target:
        await update.effective_message.reply_text(
            "رد على العضو واكتب /delrank"
        )
        return

    actor_level = level(get_rank(chat.id, actor.id))
    member = await native_member(chat.id, actor.id, context)
    owner = bool(member and member.status == ChatMemberStatus.OWNER)
    target_level = level(get_rank(chat.id, target.id))

    if target_level == 4 or (
        not owner and (
            actor_level < 2 or target_level >= actor_level
        )
    ):
        await update.effective_message.reply_text(
            "مش مسموح لك بتنزيل الرتبة دي."
        )
        return

    remove_rank(chat.id, target.id)

    await update.effective_message.reply_text(
        f"تم تنزيل رتبة {target.full_name}."
    )


async def ranks_cmd(update, context):
    chat = update.effective_chat

    with db() as c:
        rows = c.execute(
            "SELECT user,rank FROM ranks WHERE chat=? ORDER BY rank DESC",
            (chat.id,)
        ).fetchall()

    if not rows:
        await update.effective_message.reply_text(
            "لا توجد رتب مسجلة بعد."
        )
        return

    lines = ["👑 رتب الجروب:"]

    for uid, rank in rows:
        m = await native_member(chat.id, uid, context)
        name = m.user.full_name if m else str(uid)
        lines.append(f"• {LABELS[level(rank)]}: {name}")

    await update.effective_message.reply_text("\n".join(lines))


async def myrank(update, context):
    chat = update.effective_chat
    user = update.effective_user

    rank = get_rank(chat.id, user.id)

    await update.effective_message.reply_text(
        "رتبتك: " + LABELS.get(level(rank), "عضو")
    )


# =========================
# رفع وتنزيل مشرف تيليجرام
# =========================

async def promote(update, context):
    chat = update.effective_chat
    target = await target_from_reply(update)

    if not target:
        await update.effective_message.reply_text(
            "رد على العضو واكتب /promote"
        )
        return

    m = await native_member(chat.id, update.effective_user.id, context)

    if not m or (
        m.status != ChatMemberStatus.OWNER
        and not getattr(m, "can_promote_members", False)
    ):
        await update.effective_message.reply_text(
            "لازم تكون مشرفًا بصلاحية إضافة مشرفين في تيليجرام."
        )
        return

    try:
        await context.bot.promote_chat_member(
            chat.id,
            target.id,
            can_delete_messages=True,
            can_restrict_members=True,
            can_invite_users=True
        )

        await update.effective_message.reply_text(
            f"تم رفع {target.full_name} مشرفًا."
        )

    except Exception:
        await update.effective_message.reply_text(
            "تعذر رفعه. تأكد من صلاحيات البوت."
        )


async def demote(update, context):
    chat = update.effective_chat
    target = await target_from_reply(update)

    if not target:
        await update.effective_message.reply_text(
            "رد على المشرف واكتب /demote"
        )
        return

    m = await native_member(chat.id, update.effective_user.id, context)

    if not m or (
        m.status != ChatMemberStatus.OWNER
        and not getattr(m, "can_promote_members", False)
    ):
        await update.effective_message.reply_text(
            "لازم تكون مشرفًا بصلاحية إضافة مشرفين."
        )
        return

    try:
        await context.bot.promote_chat_member(
            chat.id,
            target.id,
            can_change_info=False,
            can_post_messages=False,
            can_edit_messages=False,
            can_delete_messages=False,
            can_invite_users=False,
            can_restrict_members=False,
            can_pin_messages=False,
            can_promote_members=False,
            can_manage_video_chats=False
        )

        await update.effective_message.reply_text(
            f"تم تنزيل إشراف {target.full_name}."
        )

    except Exception:
        await update.effective_message.reply_text(
            "تعذر تنزيل الإشراف."
        )


# =========================
# الحذف وقفل الدردشة
# =========================

async def delete_cmd(update, context):
    chat = update.effective_chat
    msg = update.effective_message

    if not await is_admin(update, context):
        return

    try:
        count = int(context.args[0])
    except Exception:
        await msg.reply_text(
            "رد على رسالة واكتب /delete 10"
        )
        return

    if not msg.reply_to_message or count < 1 or count > 100:
        await msg.reply_text(
            "رد على رسالة واكتب عددًا من 1 إلى 100."
        )
        return

    start_id = msg.reply_to_message.message_id
    deleted = 0

    for mid in range(start_id, start_id - count, -1):
        try:
            await context.bot.delete_message(chat.id, mid)
            deleted += 1
        except Exception:
            pass

    await msg.reply_text(f"تم حذف {deleted} رسالة.")


async def lock_cmd(update, context):
    if not await is_admin(update, context):
        return

    try:
        await context.bot.set_chat_permissions(
            update.effective_chat.id,
            ChatPermissions(can_send_messages=False)
        )
        await update.effective_message.reply_text(
            "🔒 تم قفل الدردشة."
        )
    except Exception:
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
        can_add_web_page_previews=True
    )

    try:
        await context.bot.set_chat_permissions(
            update.effective_chat.id,
            permissions
        )
        await update.effective_message.reply_text(
            "🔓 تم فتح الدردشة."
        )
    except Exception:
        await update.effective_message.reply_text(
            "تعذر الفتح. تأكد من صلاحيات البوت."
        )


# =========================
# الكتم والحظر والطرد
# =========================

async def mute_cmd(update, context):
    if not await is_admin(update, context):
        return

    target = await target_from_reply(update)

    if not target:
        await update.effective_message.reply_text(
            "رد على العضو واكتب /mute 30"
        )
        return

    try:
        mins = max(1, min(int(context.args[0]), 10080)) if context.args else 30
    except Exception:
        mins = 30

    try:
        await context.bot.restrict_chat_member(
            update.effective_chat.id,
            target.id,
            permissions=ChatPermissions(can_send_messages=False),
            until_date=timedelta(minutes=mins)
        )

        await update.effective_message.reply_text(
            f"تم كتم {target.full_name} لمدة {mins} دقيقة."
        )

    except Exception:
        await update.effective_message.reply_text(
            "تعذر الكتم. تأكد من صلاحيات البوت."
        )


async def unmute_cmd(update, context):
    target = await target_from_reply(update)

    if not target:
        await update.effective_message.reply_text(
            "رد على العضو واكتب /unmute"
        )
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
        can_add_web_page_previews=True
    )

    try:
        await context.bot.restrict_chat_member(
            update.effective_chat.id,
            target.id,
            permissions=permissions
        )

        await update.effective_message.reply_text(
            f"تم فك كتم {target.full_name}."
        )

    except Exception:
        await update.effective_message.reply_text(
            "تعذر فك الكتم."
        )


async def ban_cmd(update, context):
    if not await is_admin(update, context):
        return

    target = await target_from_reply(update)

    if not target:
        await update.effective_message.reply_text(
            "رد على العضو واكتب /ban"
        )
        return

    try:
        await context.bot.ban_chat_member(
            update.effective_chat.id,
            target.id
        )
        await update.effective_message.reply_text(
            f"تم حظر {target.full_name}."
        )
    except Exception:
        await update.effective_message.reply_text(
            "تعذر الحظر."
        )


async def kick_cmd(update, context):
    if not await is_admin(update, context):
        return

    target = await target_from_reply(update)

    if not target:
        await update.effective_message.reply_text(
            "رد على العضو واكتب /kick"
        )
        return

    try:
        await context.bot.ban_chat_member(
            update.effective_chat.id,
            target.id
        )
        await context.bot.unban_chat_member(
            update.effective_chat.id,
            target.id,
            only_if_banned=True
        )

        await update.effective_message.reply_text(
            f"تم طرد {target.full_name}."
        )

    except Exception:
        await update.effective_message.reply_text(
            "تعذر الطرد."
        )


async def unban_cmd(update, context):
    target = await target_from_reply(update)

    if not target:
        await update.effective_message.reply_text(
            "رد على العضو واكتب /unban"
        )
        return

    try:
        await context.bot.unban_chat_member(
            update.effective_chat.id,
            target.id,
            only_if_banned=True
        )
        await update.effective_message.reply_text(
            f"تم فك حظر {target.full_name}."
        )
    except Exception:
        await update.effective_message.reply_text(
            "تعذر فك الحظر."
        )


# =========================
# تفعيل وتعطيل المميزات
# =========================

async def toggle_cmd(update, context):
    if not await is_admin(update, context):
        return

    feature = " ".join(context.args).lower()

    if feature not in ("protection", "replies", "roulette"):
        await update.effective_message.reply_text(
            "حدد ميزة:\n"
            "protection أو replies أو roulette"
        )
        return

    enabled = (
        1 if update.effective_message.text.startswith("/enable")
        else 0
    )

    with db() as c:
        c.execute("""
        INSERT INTO settings VALUES(?,?,?)
        ON CONFLICT(chat,feature)
        DO UPDATE SET enabled=excluded.enabled
        """, (update.effective_chat.id, feature, enabled))

    await update.effective_message.reply_text(
        "تم تفعيل الميزة." if enabled else "تم تعطيل الميزة."
    )


# =========================
# الكلمات المحظورة
# =========================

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
        await update.effective_message.reply_text(
            "استخدم /addword الكلمة"
        )
        return

    with BAD_WORDS_FILE.open("a", encoding="utf-8") as f:
        f.write(word + "\n")

    await update.effective_message.reply_text(
        "تمت إضافة الكلمة."
    )


async def delword(update, context):
    if not await is_admin(update, context):
        return

    word = norm(" ".join(context.args))

    lines = (
        BAD_WORDS_FILE.read_text(encoding="utf-8").splitlines()
        if BAD_WORDS_FILE.exists() else []
    )

    kept = [x for x in lines if norm(x) != word]

    BAD_WORDS_FILE.write_text(
        "\n".join(kept) + ("\n" if kept else ""),
        encoding="utf-8"
    )

    await update.effective_message.reply_text(
        "تم حذف الكلمة." if len(kept) < len(lines)
        else "الكلمة غير موجودة."
    )


# =========================
# القرآن والأذكار
# =========================

AYAT = [
    ("إِنَّ مَعَ الْعُسْرِ يُسْرًا", "الشرح: 6"),
    ("فَاذْكُرُونِي أَذْكُرْكُمْ", "البقرة: 152"),
    ("وَهُوَ مَعَكُمْ أَيْنَ مَا كُنْتُمْ", "الحديد: 4"),
    ("لَا تَقْنَطُوا مِنْ رَحْمَةِ اللَّهِ", "الزمر: 53"),
    ("وَقُلْ رَبِّ زِدْنِي عِلْمًا", "طه: 114"),
    ("إِنَّ اللَّهَ مَعَ الصَّابِرِينَ", "البقرة: 153"),
    ("وَمَن يَتَوَكَّلْ عَلَى اللَّهِ فَهُوَ حَسْبُهُ", "الطلاق: 3")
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
    text, reference = random.choice(AYAT)

    await update.effective_message.reply_text(
        f"📖 {text}\n﴿ {reference} ﴾"
    )


async def adhkar(update, context):
    await update.effective_message.reply_text(
        ADHKAR_MORNING + "\n\n" + ADHKAR_EVENING
    )


# =========================
# الروليت
# =========================

async def roulette(update, context):
    chat = update.effective_chat

    if not feature_on(chat.id, "roulette"):
        await update.effective_message.reply_text(
            "الروليت متعطلة حاليًا."
        )
        return

    with db() as c:
        c.execute("DELETE FROM roulette WHERE chat=?", (chat.id,))
        c.execute(
            "INSERT OR REPLACE INTO roulette_sessions VALUES(?)",
            (chat.id,)
        )

    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton(
            "🎯 اضغط للمشاركة",
            callback_data=f"join:{chat.id}"
        )
    ]])

    await update.effective_message.reply_text(
        "🎡 بدأت الروليت!\n"
        "اضغط للمشاركة أو اكتب «أنا».",
        reply_markup=keyboard
    )


async def roulette_join(update, context):
    query = update.callback_query
    await query.answer()

    chat_id = int(query.data.split(":")[1])
    user = query.from_user

    with db() as c:
        active = c.execute(
            "SELECT 1 FROM roulette_sessions WHERE chat=?",
            (chat_id,)
        ).fetchone()

        if not active:
            await query.answer(
                "الروليت انتهت.",
                show_alert=True
            )
            return

        c.execute(
            "INSERT OR IGNORE INTO roulette VALUES(?,?,?)",
            (chat_id, user.id, user.full_name)
        )

        rows = c.execute(
            "SELECT name FROM roulette WHERE chat=?",
            (chat_id,)
        ).fetchall()

    names = "\n".join("• " + x[0] for x in rows)

    await query.edit_message_text(
        "🎡 المشاركون:\n" + names + "\n\n"
        "اضغط للمشاركة للانضمام.",
        reply_markup=query.message.reply_markup
    )


async def spin(update, context):
    chat = update.effective_chat

    if not await is_admin(update, context):
        await update.effective_message.reply_text(
            "تدوير الروليت للمشرفين فقط."
        )
        return

    with db() as c:
        active = c.execute(
            "SELECT 1 FROM roulette_sessions WHERE chat=?",
            (chat.id,)
        ).fetchone()

        rows = c.execute(
            "SELECT user,name FROM roulette WHERE chat=?",
            (chat.id,)
        ).fetchall()

    if not active:
        await update.effective_message.reply_text(
            "مفيش روليت شغالة. اكتب /roulette الأول."
        )
        return

    if not rows:
        await update.effective_message.reply_text(
            "مفيش مشاركين لسه."
        )
        return

    winner = random.choice(rows)

    with db() as c:
        c.execute("DELETE FROM roulette WHERE chat=?", (chat.id,))
        c.execute(
            "DELETE FROM roulette_sessions WHERE chat=?",
            (chat.id,)
        )

    await update.effective_message.reply_text(
        f"🎉 الفائز في الروليت: {winner[1]}!"
    )


# =========================
# الهمس الخاص
# =========================

async def whisper_cmd(update, context):
    chat = update.effective_chat
    sender = update.effective_user
    target = await target_from_reply(update)

    if not target:
        await update.effective_message.reply_text(
            "رد على رسالة الشخص واكتب /whisper.\n"
            "لازم تكون بدأت محادثة خاصة مع البوت."
        )
        return

    if target.is_bot or target.id == sender.id:
        await update.effective_message.reply_text(
            "اختار عضوًا آخر."
        )
        return

    with db() as c:
        c.execute(
            "INSERT OR REPLACE INTO whisper_pending VALUES(?,?,?)",
            (sender.id, chat.id, target.id)
        )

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
            "افتح البوت في الخاص واضغط Start أولًا، ثم أعد أمر /whisper."
        )


async def private_text(update, context):
    user = update.effective_user
    text = update.effective_message.text

    with db() as c:
        row = c.execute(
            "SELECT chat,target FROM whisper_pending WHERE user=?",
            (user.id,)
        ).fetchone()

    if row:
        chat_id, target_id = row

        try:
            await context.bot.send_message(
                target_id,
                "🤫 همسة خاصة:\n" + text
            )

            await update.effective_message.reply_text(
                "تم إرسال الهمسة في الخاص."
            )

        except Exception:
            await update.effective_message.reply_text(
                "لم أستطع إرسال الهمسة. الطرف الآخر لازم يفتح البوت ويضغط Start أولًا."
            )

        with db() as c:
            c.execute(
                "DELETE FROM whisper_pending WHERE user=?",
                (user.id,)
            )

        return

    await menu_text(update, context)


# =========================
# استقبال الرسائل
# =========================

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
    "البوت": "أيوه يا فندم، تحت أمرك 🤖"
}


async def handle_text(update, context):
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user

    if not msg or not chat or not user or user.is_bot or not msg.text:
        return

    if chat.type == "private":
        await private_text(update, context)
        return

    text = norm(msg.text)

    if text in ("ايه", "اية", "ايات", "اية قران"):
        await ayah(update, context)
        return

    if text in ("اذكار", "اذكار الصباح", "اذكار المساء"):
        await adhkar(update, context)
        return

    if text == "انا" and feature_on(chat.id, "roulette"):
        with db() as c:
            active = c.execute(
                "SELECT 1 FROM roulette_sessions WHERE chat=?",
                (chat.id,)
            ).fetchone()

        if active:
            with db() as c:
                c.execute(
                    "INSERT OR IGNORE INTO roulette VALUES(?,?,?)",
                    (chat.id, user.id, user.full_name)
                )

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

    if any(w and w in text for w in words):
        try:
            await msg.delete()
        except Exception:
            pass
        return

    if LINK_RE.search(msg.text):
        try:
            await msg.delete()
        except Exception:
            pass


# =========================
# تشغيل البوت
# =========================

def main():
    if not TOKEN:
        raise RuntimeError(
            "أضف BOT_TOKEN في Environment Variables."
        )

    init_db()

    app = ApplicationBuilder().token(TOKEN).build()

    commands = {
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
        "whisper": whisper_cmd
    }

    for name, function in commands.items():
        app.add_handler(CommandHandler(name, function))

    app.add_handler(
        CallbackQueryHandler(
            roulette_join,
            pattern=r"^join:"
        )
    )

    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_text
        )
    )

    print("Group management bot is running...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
