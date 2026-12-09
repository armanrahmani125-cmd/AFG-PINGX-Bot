import os
import sqlite3
import logging
from pathlib import Path
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    ContextTypes
)
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
DB_PATH = ROOT / "database" / "trials.db"
CHANNEL_ID = "@AFGPINGX"
SUPPORT_LINK = f"tg://user?id={ADMIN_ID}"

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("AFG_PINGX")


def db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def setup_db():
    with db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL DEFAULT 'available',
                assigned_to INTEGER,
                assigned_at TEXT
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                first_received_at TEXT,
                second_approved INTEGER NOT NULL DEFAULT 0,
                second_received_at TEXT
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                reviewed_at TEXT
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS deliveries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                link_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                delivered_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(link_id)
            )
        """)


def is_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID and ADMIN_ID != 0


def main_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎁 دریافت اشتراک تست", callback_data="get_trial")],
        [InlineKeyboardButton("💰 تعرفه قیمت‌ها", callback_data="show_prices")],
        [InlineKeyboardButton("🆘 درخواست اشتراک دوم", callback_data="second_request")],
        [InlineKeyboardButton("📞 پشتیبانی", url=SUPPORT_LINK)]
    ])


async def check_channel_membership(context, user_id):
    try:
        member = await context.bot.get_chat_member(
            chat_id=CHANNEL_ID,
            user_id=user_id
        )
        return (
            member.status in ("member", "administrator", "creator")
            or (
                member.status == "restricted"
                and member.is_member
            )
        )
    except Exception:
        log.exception("Channel membership check failed")
        return None


def join_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(
            "📢 عضویت در کانال",
            url="https://t.me/AFGPINGX"
        )],
        [InlineKeyboardButton(
            "✅ عضو شدم، بررسی عضویت",
            callback_data="check_membership"
        )]
    ])


async def show_join_prompt(message):
    await message.reply_text(
        "🔒 عضویت در کانال الزامی است.\n\n"
        "برای دریافت اشتراک تست رایگان، ابتدا عضو کانال AFG PINGX شو.\n"
        "بعد از عضویت، دکمه بررسی عضویت را بزن.",
        reply_markup=join_keyboard()
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user

    if await check_channel_membership(context, user.id) is not True:
        await show_join_prompt(update.message)
        return

    with db() as con:
        con.execute(
            """INSERT INTO users(user_id, username, first_name)
               VALUES (?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET
               username=excluded.username, first_name=excluded.first_name""",
            (user.id, user.username, user.first_name)
        )

    await update.message.reply_text(
        f"سلام {user.first_name or ''} 🌟\n"
        "به AFG PINGX خوش آمدی.\n\n"
        "برای دریافت اشتراک تست از دکمه زیر استفاده کن.",
        reply_markup=main_keyboard()
    )


def allocate_link(user_id: int, kind: str):
    """Atomically reserve one available link and record its delivery."""
    con = db()
    try:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT id, url FROM links WHERE status='available' ORDER BY id LIMIT 1"
        ).fetchone()
        if row is None:
            con.rollback()
            return None
        changed = con.execute(
            """UPDATE links SET status='assigned', assigned_to=?,
               assigned_at=CURRENT_TIMESTAMP
               WHERE id=? AND status='available'""",
            (user_id, row["id"])
        ).rowcount
        if changed != 1:
            con.rollback()
            return None
        con.execute(
            "INSERT INTO deliveries(user_id, link_id, kind) VALUES (?, ?, ?)",
            (user_id, row["id"], kind)
        )
        if kind == "first":
            con.execute(
                """UPDATE users SET first_received_at=CURRENT_TIMESTAMP
                   WHERE user_id=?""", (user_id,)
            )
        else:
            con.execute(
                """UPDATE users SET second_received_at=CURRENT_TIMESTAMP,
                   second_approved=0 WHERE user_id=?""", (user_id,)
            )
        con.commit()
        return row["url"]
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


async def send_link(context: ContextTypes.DEFAULT_TYPE, user_id: int, url: str, kind: str):
    label = "اولین" if kind == "first" else "دومین"
    await context.bot.send_message(
        chat_id=user_id,
        text=f"🎉 اشتراک تست {label} شما آماده است:\n\n{url}\n\n"
             "موفق باشید! ❤️\nAFG PINGX"
    )


async def handle_get_trial(query, context):
    uid = query.from_user.id

    if await check_channel_membership(context, uid) is not True:
        await show_join_prompt(query.message)
        return
    with db() as con:
        user = con.execute(
            "SELECT * FROM users WHERE user_id=?", (uid,)
        ).fetchone()
        if user is None:
            con.execute(
                "INSERT INTO users(user_id, username, first_name) VALUES (?, ?, ?)",
                (uid, query.from_user.username, query.from_user.first_name)
            )
            user = con.execute(
                "SELECT * FROM users WHERE user_id=?", (uid,)
            ).fetchone()

        first_used = user["first_received_at"] is not None
        second_used = user["second_received_at"] is not None
        second_approved = bool(user["second_approved"])

    if not first_used:
        url = allocate_link(uid, "first")
        if url:
            await query.message.reply_text("✅ درخواستت ثبت شد؛ لینک اشتراک تست:")
            await send_link(context, uid, url, "first")
        else:
            await query.message.reply_text(
                "⚠️ متأسفانه اشتراک تست در حال حاضر تمام شده است. "
                "لطفاً بعداً دوباره بررسی کن."
            )
        return

    if second_used:
        await query.message.reply_text(
            "⚠️ شما قبلاً سهمیه اشتراک تست خود را دریافت کرده‌اید و "
            "اشتراک دوم نیز برای شما ارسال شده است.\n"
            f"برای پیگیری با پشتیبانی تماس بگیرید: {SUPPORT_LINK}"
        )
        return

    if second_approved:
        url = allocate_link(uid, "second")
        if url:
            await query.message.reply_text("✅ مجوز دریافت اشتراک دوم شما فعال بود.")
            await send_link(context, uid, url, "second")
        else:
            await query.message.reply_text(
                "⚠️ مجوز دریافت اشتراک دوم شما ثبت شده، اما موجودی تمام شده است. "
                "به‌محض اضافه‌شدن لینک، دوباره همین دکمه را بزنید."
            )
        return

    await query.message.reply_text(
        "⚠️ شما قبلاً از اشتراک تست استفاده کرده‌اید.\n"
        "برای دریافت اشتراک دوم باید از پشتیبانی درخواست مجوز کنید.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("📞 درخواست از پشتیبانی", url=SUPPORT_LINK)],
            [InlineKeyboardButton("🔄 ثبت درخواست اشتراک دوم", callback_data="second_request")]
        ])
    )


async def request_second(query, context):
    uid = query.from_user.id
    with db() as con:
        user = con.execute(
            "SELECT * FROM users WHERE user_id=?", (uid,)
        ).fetchone()
        if not user or not user["first_received_at"]:
            await query.message.reply_text("ابتدا باید اشتراک تست اول را دریافت کرده باشید.")
            return
        if user["second_received_at"]:
            await query.message.reply_text("شما قبلاً اشتراک دوم را هم دریافت کرده‌اید.")
            return
        if user["second_approved"]:
            await query.message.reply_text(
                "مجوز شما قبلاً صادر شده است. برای دریافت لینک، دکمه دریافت اشتراک تست را بزنید."
            )
            return
        pending = con.execute(
            "SELECT id FROM requests WHERE user_id=? AND status='pending' ORDER BY id DESC LIMIT 1",
            (uid,)
        ).fetchone()
        if pending:
            await query.message.reply_text("درخواست شما قبلاً ارسال شده و منتظر بررسی ادمین است.")
            return
        cur = con.execute(
            "INSERT INTO requests(user_id) VALUES (?)", (uid,)
        )
        req_id = cur.lastrowid

    name = query.from_user.full_name or "بدون نام"
    uname = f"@{query.from_user.username}" if query.from_user.username else "بدون یوزرنیم"
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ تأیید و ارسال", callback_data=f"approve:{req_id}"),
        InlineKeyboardButton("❌ رد درخواست", callback_data=f"reject:{req_id}")
    ]])
    try:
        await context.bot.send_message(
            ADMIN_ID,
            f"📨 درخواست اشتراک دوم\nنام: {name}\nیوزرنیم: {uname}\n"
            f"شناسه کاربر: {uid}\nشماره درخواست: {req_id}",
            reply_markup=keyboard
        )
        await query.message.reply_text("✅ درخواستت برای پشتیبانی ارسال شد. پس از بررسی نتیجه اعلام می‌شود.")
    except Exception:
        log.exception("Could not notify admin")
        await query.message.reply_text(
            f"ارسال خودکار درخواست انجام نشد. لطفاً به پشتیبانی پیام بده: {SUPPORT_LINK}"
        )


async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data or ""

    if data == "check_membership":
        status = await check_channel_membership(
            context, query.from_user.id
        )
        if status is True:
            await query.message.reply_text(
                "✅ عضویت شما تأیید شد!\n"
                "حالا می‌توانی از امکانات ربات استفاده کنی.",
                reply_markup=main_keyboard()
            )
        elif status is False:
            await query.message.reply_text(
                "❌ هنوز عضویت شما در کانال تأیید نشده است.\n"
                "ابتدا عضو کانال شو و دوباره بررسی کن.",
                reply_markup=join_keyboard()
            )
        else:
            await query.message.reply_text(
                "⚠️ فعلاً بررسی عضویت ممکن نیست. چند لحظه بعد دوباره تلاش کن."
            )
        return

    if data == "get_trial":
        await handle_get_trial(query, context)
        return
    if data == "second_request":
        if await check_channel_membership(
            context, query.from_user.id
        ) is not True:
            await show_join_prompt(query.message)
            return
        await request_second(query, context)
        return

    if data == "show_prices":
        prices = [
            "💰 تعرفه اشتراک AFG PINGX 🇦🇫",
            "",
            "🔹 ۳ گیگابایت | ۳۰ روزه | ۲۰ افغانی",
            "",
            "🔹 ۷ گیگابایت | ۳۰ روزه | ۵۰ افغانی",
            "",
            "🔹 ۱۵ گیگابایت | ۳۰ روزه | ۱۰۰ افغانی",
            "",
            "🔹 ۳۰ گیگابایت | ۶۰ روزه | ۲۰۰ افغانی",
            "",
            "🔹 ۵۰ گیگابایت | ۹۰ روزه | ۳۵۰ افغانی",
        ]
        await query.message.reply_text(chr(10).join(prices))
        return

    if data.startswith("approve:") or data.startswith("reject:"):
        if not is_admin(query.from_user.id):
            await query.message.reply_text("⛔ دسترسی ندارید.")
            return
        action, raw_id = data.split(":", 1)
        if not raw_id.isdigit():
            return
        req_id = int(raw_id)
        with db() as con:
            req = con.execute("SELECT * FROM requests WHERE id=?", (req_id,)).fetchone()
            if not req or req["status"] != "pending":
                await query.edit_message_text("این درخواست قبلاً بررسی شده یا وجود ندارد.")
                return
            if action == "approve":
                membership = await check_channel_membership(context, req["user_id"])
                if membership is not True:
                    await query.edit_message_text(
                        "⛔ کاربر هنوز عضویت کانال را تأیید نکرده است. درخواست تأیید نشد."
                    )
                    if membership is False:
                        await context.bot.send_message(
                            req["user_id"],
                            "🔒 برای دریافت اشتراک تست دوم، ابتدا عضو کانال شوید و عضویتتان را بررسی کنید.",
                            reply_markup=join_keyboard()
                        )
                    else:
                        await context.bot.send_message(
                            req["user_id"],
                            "⚠️ بررسی عضویت فعلاً با خطا مواجه شد. کمی بعد دوباره تلاش کنید."
                        )
                    return
                con.execute(
                    "UPDATE requests SET status='approved', reviewed_at=CURRENT_TIMESTAMP WHERE id=?",
                    (req_id,)
                )
                con.execute(
                    "UPDATE users SET second_approved=1 WHERE user_id=?", (req["user_id"],)
                )
                user_id = req["user_id"]
            else:
                con.execute(
                    "UPDATE requests SET status='rejected', reviewed_at=CURRENT_TIMESTAMP WHERE id=?",
                    (req_id,)
                )
                user_id = req["user_id"]

        if action == "approve":
            await query.edit_message_text(f"✅ درخواست کاربر {user_id} تأیید شد.")
            url = allocate_link(user_id, "second")
            if url:
                await send_link(context, user_id, url, "second")
            else:
                await context.bot.send_message(
                    user_id,
                    "✅ درخواست اشتراک دوم شما تأیید شد، اما موجودی فعلاً تمام است. "
                    "بعداً دکمه دریافت اشتراک تست را بزنید."
                )
        else:
            await query.edit_message_text(f"❌ درخواست کاربر {user_id} رد شد.")
            await context.bot.send_message(
                user_id,
                f"درخواست اشتراک دوم شما تأیید نشد. برای پیگیری با پشتیبانی تماس بگیرید: {SUPPORT_LINK}"
            )


async def addlink(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text("روش استفاده:\n/addlink https://your-subscription-link")
        return
    url = " ".join(context.args).strip()
    if not url.startswith(("https://", "http://")):
        await update.message.reply_text("لینک باید با http:// یا https:// شروع شود.")
        return
    try:
        with db() as con:
            con.execute("INSERT INTO links(url) VALUES (?)", (url,))
        await update.message.reply_text("✅ لینک اشتراک به موجودی اضافه شد.")
    except sqlite3.IntegrityError:
        await update.message.reply_text("این لینک قبلاً ثبت شده است.")


async def stock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    with db() as con:
        available = con.execute("SELECT COUNT(*) n FROM links WHERE status='available'").fetchone()["n"]
        assigned = con.execute("SELECT COUNT(*) n FROM links WHERE status='assigned'").fetchone()["n"]
    await update.message.reply_text(f"📦 موجودی آزاد: {available}\n📤 لینک‌های تحویل‌شده: {assigned}")


async def users_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    with db() as con:
        rows = con.execute("""
            SELECT u.user_id, u.username, u.first_name,
                   COUNT(d.id) AS deliveries
            FROM users u LEFT JOIN deliveries d ON d.user_id=u.user_id
            GROUP BY u.user_id ORDER BY u.user_id DESC LIMIT 50
        """).fetchall()
    if not rows:
        await update.message.reply_text("هنوز کاربری ثبت نشده است.")
        return
    lines = ["👥 کاربران (حداکثر ۵۰ مورد آخر):"]
    for r in rows:
        uname = f"@{r['username']}" if r["username"] else "بدون یوزرنیم"
        lines.append(f"{r['user_id']} | {r['first_name'] or '-'} | {uname} | تحویل: {r['deliveries']}")
    await update.message.reply_text("\n".join(lines))



async def sentlinks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ دسترسی ندارید.")
        return

    with db() as con:
        rows = con.execute("""
            SELECT d.user_id, u.username, u.first_name,
                   d.link_id, d.kind, d.delivered_at
            FROM deliveries d
            LEFT JOIN users u ON u.user_id = d.user_id
            ORDER BY d.delivered_at DESC, d.id DESC
        """).fetchall()

    if not rows:
        await update.message.reply_text("هنوز هیچ ارسالی ثبت نشده است.")
        return

    unique_users = len(set(r["user_id"] for r in rows))
    lines = [
        "📤 گزارش ارسال لینک AFG PINGX",
        f"تعداد کل ارسال‌ها: {len(rows)}",
        f"تعداد کاربران دریافت‌کننده: {unique_users}",
        ""
    ]

    for r in rows:
        username = f"@{r['username']}" if r["username"] else "بدون یوزرنیم"
        name = r["first_name"] or "-"
        kind = "اشتراک اول" if r["kind"] == "first" else "اشتراک دوم"
        lines.append(
            f"👤 {name} | {username}\n"
            f"🆔 آیدی: {r['user_id']}\n"
            f"🔗 شماره لینک: {r['link_id']} | {kind}\n"
            f"🕒 تاریخ: {r['delivered_at']}\n"
        )

    chunks = []
    current = ""

    for line in lines:
        if len(current) + len(line) + 1 > 3500:
            chunks.append(current)
            current = ""
        current += line + "\n"

    if current:
        chunks.append(current)

    for chunk in chunks:
        await update.message.reply_text(chunk)

async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ دسترسی ندارید.")
        return
    await update.message.reply_text(
        "🛠 پنل مدیریت AFG PINGX\n\n"
        "/addlink لینک  - افزودن لینک\n"
        "/stock - موجودی\n"
        "/users - کاربران و تعداد تحویل\n"
            "/sentlinks - گزارش ارسال لینک‌ها\n"
        "/admin - راهنمای مدیریت"
    )


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    log.exception("Unhandled bot error", exc_info=context.error)


def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN در فایل .env تنظیم نشده است.")
    if not ADMIN_ID:
        raise RuntimeError("ADMIN_ID در فایل .env تنظیم نشده است.")
    setup_db()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("admin", admin_command))
    app.add_handler(CommandHandler("addlink", addlink))
    app.add_handler(CommandHandler("stock", stock))
    app.add_handler(CommandHandler("users", users_command))
    app.add_handler(CommandHandler("sentlinks", sentlinks))
    app.add_handler(CallbackQueryHandler(callbacks))
    app.add_error_handler(error_handler)
    log.info("AFG PINGX trial bot is starting")
    app.run_polling()


if __name__ == "__main__":
    main()
