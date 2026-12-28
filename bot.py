import asyncio
import os
import re
from aiohttp import web
from telegram import (
    Update,
    ReplyKeyboardMarkup,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)
import psycopg

DEFAULT_BOT_TOKEN = "9000558651:AAEbRUKVJeWtIbx0oX_E5kc2BJsX0oSlYbM"
DEFAULT_DATABASE_URL = (
    "postgresql://neondb_owner:npg_GBI7YjJWK8bq@ep-restless-violet-bjw1lp6n-pooler."
    "c-3.eu-west-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
)

BOT_TOKEN = (os.getenv("BOT_TOKEN") or DEFAULT_BOT_TOKEN).strip()
DATABASE_URL = (os.getenv("DATABASE_URL") or DEFAULT_DATABASE_URL).strip()
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "Sms247_Sec_9821").strip()
PORT = int(os.getenv("PORT", "10000"))

_raw_admins = os.getenv("ADMIN_IDS", "6386789211")
ADMIN_IDS = {int(x) for x in _raw_admins.split(",") if x.strip().isdigit()}

MAIN_MENU = ReplyKeyboardMarkup(
    [
        ["GET NUMBER"],
        ["FIND OTP", "LIVE TRAFFIC"],
        ["BALANCE", "CONTACT"],
        ["WHATSAPP CHECKER"],
    ],
    resize_keyboard=True,
)


def get_conn():
    return psycopg.connect(DATABASE_URL, autocommit=True)


def init_db():
    with get_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id BIGINT PRIMARY KEY,
                balance NUMERIC(12, 2) DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS numbers (
                phone TEXT PRIMARY KEY,
                platform TEXT DEFAULT 'whatsapp',
                assigned_to BIGINT,
                status TEXT DEFAULT 'available'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS otps (
                id BIGSERIAL PRIMARY KEY,
                phone TEXT,
                code TEXT,
                raw_msg TEXT,
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)


def extract_code(text: str) -> str:
    m = re.search(r"\b(\d{3}-\d{3}|\d{4,8})\b", text or "")
    return m.group(1) if m else "N/A"


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO users (user_id) VALUES (%s) ON CONFLICT (user_id) DO NOTHING",
            (user.id,),
        )

    await update.message.reply_text(
        f"Welcome, {user.first_name or 'User'}!",
        reply_markup=MAIN_MENU,
    )

    inline_kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("WHATSAPP [UNLIMITED]", callback_data="platform_whatsapp")],
            [InlineKeyboardButton("FACEBOOK BOT", callback_data="platform_facebook")],
        ]
    )
    await update.message.reply_text("Select Platform:", reply_markup=inline_kb)


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    platform = "whatsapp" if q.data == "platform_whatsapp" else "facebook"
    context.user_data["platform"] = platform
    await q.edit_message_text(f"Selected platform: {platform.upper()}. Now tap GET NUMBER.")


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if user_id not in ADMIN_IDS:
        await update.message.reply_text("শুধু অ্যাডমিন নাম্বার আপলোড করতে পারবে।")
        return

    doc = update.message.document
    file = await doc.get_file()
    raw = (await file.download_as_bytearray()).decode("utf-8", errors="ignore")
    platform = context.user_data.get("platform", "whatsapp")

    phones = []
    for line in raw.splitlines():
        cleaned = re.sub(r"[^\d+]", "", line.strip())
        if len(cleaned) >= 6:
            phones.append(cleaned)

    added = 0
    with get_conn() as conn:
        for p in phones:
            cur = conn.execute(
                "INSERT INTO numbers (phone, platform) VALUES (%s, %s) ON CONFLICT (phone) DO NOTHING",
                (p, platform),
            )
            added += cur.rowcount

    await update.message.reply_text(f"✅ {added} টি নতুন নাম্বার ({platform}) আপলোড হয়েছে।")


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    text = (update.message.text or "").strip()
    platform = context.user_data.get("platform", "whatsapp")

    with get_conn() as conn:
        conn.execute(
            "INSERT INTO users (user_id) VALUES (%s) ON CONFLICT (user_id) DO NOTHING",
            (user_id,),
        )

        if text == "GET NUMBER":
            row = conn.execute(
                """
                UPDATE numbers
                SET status = 'assigned', assigned_to = %s
                WHERE phone = (
                    SELECT phone FROM numbers
                    WHERE status = 'available' AND platform = %s
                    LIMIT 1
                )
                RETURNING phone
                """,
                (user_id, platform),
            ).fetchone()
            if not row:
                await update.message.reply_text("এখন কোনো খালি নাম্বার নেই।")
            else:
                await update.message.reply_text(
                    f"📱 Assigned ({platform}): <code>{row[0]}</code>",
                    parse_mode="HTML",
                )

        elif text == "FIND OTP":
            rows = conn.execute(
                """
                SELECT o.phone, o.code, o.raw_msg
                FROM otps o
                JOIN numbers n ON n.phone = o.phone
                WHERE n.assigned_to = %s
                ORDER BY o.id DESC LIMIT 5
                """,
                (user_id,),
            ).fetchall()
            if not rows:
                await update.message.reply_text("এখনো কোনো OTP আসেনি।")
            else:
                lines = [f"<code>{p}</code> → <b>{c}</b>" for p, c, _ in rows]
                await update.message.reply_text("\n".join(lines), parse_mode="HTML")

        elif text == "LIVE TRAFFIC":
            rows = conn.execute(
                "SELECT phone, code FROM otps ORDER BY id DESC LIMIT 5"
            ).fetchall()
            if not rows:
                await update.message.reply_text("লাইভ ট্রাফিক খালি।")
            else:
                lines = [f"• {p[:5]}*** → <b>{c}</b>" for p, c in rows]
                await update.message.reply_text("📡 Live Traffic:\n" + "\n".join(lines), parse_mode="HTML")

        elif text == "BALANCE":
            row = conn.execute("SELECT balance FROM users WHERE user_id = %s", (user_id,)).fetchone()
            bal = row[0] if row else 0
            await update.message.reply_text(f"💰 Balance: {bal}")

        elif text == "CONTACT":
            await update.message.reply_text("Support: @your_admin_username")

        elif text == "WHATSAPP CHECKER":
            await update.message.reply_text("চেক করার নাম্বার পাঠান (API যুক্ত করলে রেজাল্ট দেখাবে)।")


async def run_server():
    if not BOT_TOKEN or not DATABASE_URL:
        raise RuntimeError("BOT_TOKEN এবং DATABASE_URL সেট করা আবশ্যক")

    init_db()
    tg_app = ApplicationBuilder().token(BOT_TOKEN).build()
    tg_app.add_handler(CommandHandler("start", start))
    tg_app.add_handler(CallbackQueryHandler(handle_callback))
    tg_app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    tg_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    async def sms_webhook(request: web.Request):
        if request.headers.get("X-Webhook-Secret") != WEBHOOK_SECRET:
            return web.json_response({"error": "unauthorized"}, status=401)
        data = await request.json()
        phone = re.sub(r"[^\d+]", "", str(data.get("phone", "")))
        raw_msg = str(data.get("message", ""))
        code = extract_code(raw_msg)

        with get_conn() as conn:
            conn.execute(
                "INSERT INTO otps (phone, code, raw_msg) VALUES (%s, %s, %s)",
                (phone, code, raw_msg),
            )
            owner = conn.execute(
                "SELECT assigned_to FROM numbers WHERE phone = %s", (phone,)
            ).fetchone()

        if owner and owner[0]:
            await tg_app.bot.send_message(
                chat_id=owner[0],
                text=f"📩 OTP: <b>{code}</b>\nNumber: <code>{phone}</code>",
                parse_mode="HTML",
            )
        return web.json_response({"ok": True, "code": code})

    async def health(request: web.Request):
        return web.json_response({"status": "ok"})

    web_app = web.Application()
    web_app.router.add_get("/health", health)
    web_app.router.add_post("/webhook/sms", sms_webhook)

    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()

    await tg_app.initialize()
    await tg_app.start()
    await tg_app.updater.start_polling(drop_pending_updates=True)

    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        await tg_app.updater.stop()
        await tg_app.stop()
        await tg_app.shutdown()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(run_server())
