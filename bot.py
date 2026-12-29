import asyncio
import io
import os
import re
import time
from aiohttp import web
import aiohttp
from psycopg_pool import AsyncConnectionPool
from telegram import (
    Update,
    ReplyKeyboardMarkup,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    InputFile,
)
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

DEFAULT_BOT_TOKEN = "9000558651:AAHf1pl9VNkhfLzERBGIjwVik9vK03Mvkng"
DEFAULT_DATABASE_URL = (
    "postgresql://neondb_owner:npg_GBI7YjJWK8bq@ep-restless-violet-bjw1lp6n-pooler."
    "c-3.eu-west-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
)

BOT_TOKEN = (os.getenv("BOT_TOKEN") or DEFAULT_BOT_TOKEN).strip()
DATABASE_URL = (os.getenv("DATABASE_URL") or DEFAULT_DATABASE_URL).strip()
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "Sms247_Sec_9821").strip()
BRAND_NAME = os.getenv("BRAND_NAME", "SMS 247").strip()
OTP_GROUP_URL = os.getenv("OTP_GROUP_URL", "https://t.me/+0g90OGMJiZA0OGVl").strip()
OTP_GROUP_CHAT_ID = int((os.getenv("OTP_GROUP_CHAT_ID") or "-1003427311201").strip())
CONTACT_HANDLE = os.getenv("CONTACT_HANDLE", "@Ktrahim99").strip()
BANNER_URL = (
    os.getenv("BANNER_URL")
    or "https://raw.githubusercontent.com/jdjik/sms247/main/banner.jpg"
).strip()
PORT = int(os.getenv("PORT", "10000"))

_raw_admins = os.getenv("ADMIN_IDS", "6386789211,7730803991")
ADMIN_IDS = {int(x) for x in _raw_admins.split(",") if x.strip().isdigit()}

DEFAULT_COUNTRIES = [
    ("🇦🇫 AFGHANISTAN FIRE", "af_fire"),
    ("🇸🇩 SUDAN FIRE", "sd_fire"),
    ("🇸🇩 SUDAN REG", "sd_reg"),
    ("🇸🇩 SUDAN TOP", "sd_top"),
]

USER_MENU = ReplyKeyboardMarkup(
    [
        ["🟢 GET NUMBER"],
        ["🔵 FIND OTP", "🔴 LIVE TRAFFIC"],
        ["🟢 BALANCE", "🔵 CONTACT"],
        ["🟢 WHATSAPP CHECKER"],
    ],
    resize_keyboard=True,
)

ADMIN_MENU = ReplyKeyboardMarkup(
    [
        ["🟢 GET NUMBER"],
        ["🔵 FIND OTP", "🔴 LIVE TRAFFIC"],
        ["🟢 BALANCE", "🔵 CONTACT"],
        ["🟢 WHATSAPP CHECKER"],
        ["📤 Upload Number", "🗑 Delete Number"],
    ],
    resize_keyboard=True,
)

POOL: AsyncConnectionPool | None = None
_COUNTRY_CACHE: dict[str, object] = {"ts": 0.0, "rows": []}
_BANNER_CACHE: tuple[str, bytes] | None = None


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


def menu_for_user(user_id: int) -> ReplyKeyboardMarkup:
    return ADMIN_MENU if is_admin(user_id) else USER_MENU


async def init_db():
    assert POOL is not None
    async with POOL.connection() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id BIGINT PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                balance NUMERIC(12, 2) DEFAULT 0
            )
        """)
        await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS username TEXT")
        await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS first_name TEXT")

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS countries (
                code TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS numbers (
                phone TEXT PRIMARY KEY,
                platform TEXT DEFAULT 'whatsapp',
                country_code TEXT DEFAULT 'sd_fire',
                assigned_to BIGINT,
                assigned_username TEXT,
                group_msg_id BIGINT,
                status TEXT DEFAULT 'available'
            )
        """)
        await conn.execute(
            "ALTER TABLE numbers ADD COLUMN IF NOT EXISTS country_code TEXT DEFAULT 'sd_fire'"
        )
        await conn.execute("ALTER TABLE numbers ADD COLUMN IF NOT EXISTS assigned_username TEXT")
        await conn.execute("ALTER TABLE numbers ADD COLUMN IF NOT EXISTS group_msg_id BIGINT")

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS otps (
                id BIGSERIAL PRIMARY KEY,
                phone TEXT,
                code TEXT,
                raw_msg TEXT,
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        for label, code in DEFAULT_COUNTRIES:
            await conn.execute(
                """
                INSERT INTO countries (code, label)
                VALUES (%s, %s)
                ON CONFLICT (code) DO NOTHING
                """,
                (code, label),
            )


async def upsert_user(user):
    if not user or POOL is None:
        return
    async with POOL.connection() as conn:
        await conn.execute(
            """
            INSERT INTO users (user_id, username, first_name)
            VALUES (%s, %s, %s)
            ON CONFLICT (user_id) DO UPDATE
            SET username = COALESCE(EXCLUDED.username, users.username),
                first_name = COALESCE(EXCLUDED.first_name, users.first_name)
            """,
            (user.id, user.username, user.first_name),
        )


async def get_countries_cached(ttl: float = 60.0) -> list[tuple[str, str]]:
    now = time.monotonic()
    if now - float(_COUNTRY_CACHE["ts"]) < ttl and _COUNTRY_CACHE["rows"]:
        return list(_COUNTRY_CACHE["rows"])
    assert POOL is not None
    async with POOL.connection() as conn:
        cur = await conn.execute(
            "SELECT label, code FROM countries ORDER BY created_at ASC, code ASC"
        )
        rows = [(r[0], r[1]) for r in await cur.fetchall()]
    _COUNTRY_CACHE["ts"] = now
    _COUNTRY_CACHE["rows"] = rows
    return rows


def invalidate_country_cache():
    _COUNTRY_CACHE["ts"] = 0.0


def normalize_country_code(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_]", "", (raw or "").strip().lower())
    return cleaned[:32]


def extract_code(text: str) -> str:
    m = re.search(r"\b(\d{3}-\d{3}|\d{4,8})\b", text or "")
    return m.group(1) if m else "N/A"


def country_label(code: str, countries: list[tuple[str, str]]) -> str:
    code_l = (code or "").lower()
    for label, c in countries:
        if c == code_l:
            return label
    return code_l.upper() or "UNKNOWN"


def platform_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🟢 WHATSAPP [UNLIMITED]", callback_data="platform_whatsapp")],
            [InlineKeyboardButton("🔵 FACEBOOK BOT", callback_data="platform_facebook")],
        ]
    )


def country_kb(platform: str, countries: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    rows = []
    for i in range(0, len(countries), 2):
        row = [
            InlineKeyboardButton(label, callback_data=f"country_{platform}_{code}")
            for label, code in countries[i : i + 2]
        ]
        rows.append(row)
    rows.append([InlineKeyboardButton("⬅️ Back To Services", callback_data="back_services")])
    return InlineKeyboardMarkup(rows)


def admin_upload_country_kb(countries: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    rows = []
    for i in range(0, len(countries), 2):
        row = [
            InlineKeyboardButton(label, callback_data=f"adm_up_c_{code}")
            for label, code in countries[i : i + 2]
        ]
        rows.append(row)
    return InlineKeyboardMarkup(rows)


def admin_delete_kb(countries: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton("🧹 Available Only", callback_data="adm_del_ask_available"),
            InlineKeyboardButton("💣 All Numbers", callback_data="adm_del_ask_all"),
        ]
    ]
    for i in range(0, len(countries), 2):
        row = [
            InlineKeyboardButton(f"🗑 {label}", callback_data=f"adm_del_ask_{code}")
            for label, code in countries[i : i + 2]
        ]
        rows.append(row)
    return InlineKeyboardMarkup(rows)


async def assign_batch(user_id: int, username: str | None, platform: str, country_code: str, limit: int = 3):
    assert POOL is not None
    async with POOL.connection() as conn:
        await conn.execute(
            """
            UPDATE numbers
            SET status = 'available', assigned_to = NULL, assigned_username = NULL, group_msg_id = NULL
            WHERE assigned_to = %s
            """,
            (user_id,),
        )
        cur = await conn.execute(
            """
            UPDATE numbers
            SET status = 'assigned', assigned_to = %s, assigned_username = %s
            WHERE phone IN (
                SELECT phone FROM numbers
                WHERE status = 'available' AND platform = %s AND country_code = %s
                LIMIT %s
            )
            RETURNING phone
            """,
            (user_id, username, platform, country_code, limit),
        )
        rows = await cur.fetchall()
    return [r[0] for r in rows]


def render_assigned_message(country_code: str, phones: list[str], countries: list[tuple[str, str]]):
    label = country_label(country_code, countries)
    phone_lines = "\n".join(f"🟢 <code>{p}</code>" for p in phones)
    text = (
        f"<b>{label} Number Assigned:</b>\n"
        f"{phone_lines}\n"
        f"⏳ <i>Waiting for OTP...</i>\n"
        f"<i>(Tap any number to copy)</i>"
    )
    rows = [
        [
            InlineKeyboardButton("🔁 Change Number", callback_data=f"change_num_{country_code}"),
            InlineKeyboardButton("🌍 Change Country", callback_data="change_country"),
        ],
        [InlineKeyboardButton("👥 Otp Group", url=OTP_GROUP_URL)],
    ]
    return text, InlineKeyboardMarkup(rows)


async def log_assignment_to_group(bot, user, platform: str, country_code: str, phones: list[str], countries):
    if not OTP_GROUP_CHAT_ID or not phones or POOL is None:
        return
    mention = f"@{user.username}" if user.username else f'<a href="tg://user?id={user.id}">{user.first_name or "User"}</a>'
    lines = "\n".join(f"• <code>{p}</code>" for p in phones)
    try:
        msg = await bot.send_message(
            chat_id=OTP_GROUP_CHAT_ID,
            text=(
                f"📌 <b>Numbers Assigned</b>\n"
                f"👤 User: {mention} (<code>{user.id}</code>)\n"
                f"📲 Platform: <b>{platform.upper()}</b>\n"
                f"🌍 Country: <b>{country_label(country_code, countries)}</b>\n"
                f"{lines}"
            ),
            parse_mode="HTML",
        )
        async with POOL.connection() as conn:
            await conn.execute(
                "UPDATE numbers SET group_msg_id = %s WHERE phone = ANY(%s)",
                (msg.message_id, phones),
            )
    except Exception as exc:
        print(f"[OTP_GROUP] log_assignment_to_group failed: {exc}")


async def deliver_otp_to_group(bot, phone: str, code: str):
    if not OTP_GROUP_CHAT_ID or POOL is None:
        return
    async with POOL.connection() as conn:
        cur = await conn.execute(
            """
            SELECT n.assigned_to, n.assigned_username, n.group_msg_id, u.username, u.first_name
            FROM numbers n
            LEFT JOIN users u ON u.user_id = n.assigned_to
            WHERE n.phone = %s
            """,
            (phone,),
        )
        owner = await cur.fetchone()

    owner_id = owner[0] if owner else None
    uname = (owner[1] or owner[3]) if owner else None
    group_msg_id = owner[2] if owner else None
    fname = owner[4] if owner else "User"
    mention = f"@{uname}" if uname else (f'<a href="tg://user?id={owner_id}">{fname}</a>' if owner_id else "Unassigned")

    text = (
        f"🔐 <b>OTP Received</b>\n"
        f"📞 Number: <code>{phone}</code>\n"
        f"🔑 Code: <b>{code}</b>\n"
        f"👤 Assigned: {mention}"
    )
    kwargs = {"chat_id": OTP_GROUP_CHAT_ID, "text": text, "parse_mode": "HTML"}
    if group_msg_id:
        kwargs["reply_to_message_id"] = group_msg_id
    try:
        await bot.send_message(**kwargs)
    except Exception:
        kwargs.pop("reply_to_message_id", None)
        await bot.send_message(**kwargs)


async def fetch_banner_input() -> InputFile | None:
    global _BANNER_CACHE
    if not BANNER_URL:
        return None
    if _BANNER_CACHE is not None:
        ext, data = _BANNER_CACHE
        bio = io.BytesIO(data)
        bio.seek(0)
        return InputFile(bio, filename=f"banner.{ext}")
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(BANNER_URL, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status != 200:
                    return None
                data = await resp.read()
                if len(data) < 100:
                    return None
                ext = "png" if BANNER_URL.lower().endswith(".png") else "jpg"
                _BANNER_CACHE = (ext, data)
                bio = io.BytesIO(data)
                bio.seek(0)
                return InputFile(bio, filename=f"banner.{ext}")
    except Exception:
        return None


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await upsert_user(user)
    kb = menu_for_user(user.id)
    caption = f"<b>{BRAND_NAME}</b>\nWelcome, <b>{user.first_name or 'User'}</b>!"
    banner = await fetch_banner_input()
    if banner is not None:
        try:
            await update.message.reply_photo(photo=banner, caption=caption, parse_mode="HTML", reply_markup=kb)
        except Exception:
            await update.message.reply_text(caption, parse_mode="HTML", reply_markup=kb)
    else:
        await update.message.reply_text(caption, parse_mode="HTML", reply_markup=kb)
    await update.message.reply_text("🎛 <b>Select Platform:</b>", parse_mode="HTML", reply_markup=platform_kb())


async def add_country(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Only admins can add countries.")
        return
    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text("Usage: <code>/addcountry 🇧🇩 BANGLADESH bd_fire</code>", parse_mode="HTML")
        return
    code = normalize_country_code(args[-1])
    label = " ".join(args[:-1]).strip().upper()
    assert POOL is not None
    async with POOL.connection() as conn:
        await conn.execute(
            "INSERT INTO countries (code, label) VALUES (%s, %s) ON CONFLICT (code) DO UPDATE SET label = EXCLUDED.label",
            (code, label),
        )
    invalidate_country_cache()
    await update.message.reply_text(f"✅ Saved country: <b>{label}</b> (<code>{code}</code>)", parse_mode="HTML")


async def del_country(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Only admins can delete countries.")
        return
    args = context.args or []
    if not args:
        return
    code = normalize_country_code(args[0])
    assert POOL is not None
    async with POOL.connection() as conn:
        cur = await conn.execute("DELETE FROM countries WHERE code = %s", (code,))
    invalidate_country_cache()
    await update.message.reply_text("🗑 Deleted." if cur.rowcount else "⚠️ Not found.")


async def list_countries(update: Update, context: ContextTypes.DEFAULT_TYPE):
    countries = await get_countries_cached()
    lines = [f"• <b>{label}</b> — <code>{code}</code>" for label, code in countries]
    await update.message.reply_text("🌍 <b>Countries</b>\n" + "\n".join(lines), parse_mode="HTML")


async def clear_numbers(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Only admins can clear numbers.")
        return
    args = context.args or []
    assert POOL is not None
    async with POOL.connection() as conn:
        if not args:
            cur = await conn.execute("DELETE FROM numbers")
        elif args[0].lower() == "available":
            cur = await conn.execute("DELETE FROM numbers WHERE status = 'available'")
        else:
            cur = await conn.execute("DELETE FROM numbers WHERE country_code = %s", (normalize_country_code(args[0]),))
    await update.message.reply_text(f"🗑 Deleted <b>{cur.rowcount}</b> numbers.", parse_mode="HTML")


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    user = q.from_user
    user_id = user.id
    data = q.data or ""
    countries = await get_countries_cached()
    assert POOL is not None

    if data.startswith("adm_"):
        if not is_admin(user_id):
            await q.edit_message_text("⛔ Admin only.")
            return
        if data.startswith("adm_up_c_"):
            code = data.replace("adm_up_c_", "", 1)
            context.user_data["upload_country"] = code
            context.user_data["upload_platform"] = context.user_data.get("platform", "whatsapp")
            await q.edit_message_text(
                f"📤 Selected <b>{country_label(code, countries)}</b>. Send <code>.txt</code> or <code>.csv</code>.",
                parse_mode="HTML",
            )
            return
        if data.startswith("adm_del_ask_"):
            target = data.replace("adm_del_ask_", "", 1)
            kb = InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ Confirm Delete", callback_data=f"adm_del_go_{target}"),
                InlineKeyboardButton("❌ Cancel", callback_data="adm_del_cancel"),
            ]])
            await q.edit_message_text(f"⚠️ Delete <b>{target}</b>?", parse_mode="HTML", reply_markup=kb)
            return
        if data == "adm_del_cancel":
            await q.edit_message_text("🗑 Delete panel:", reply_markup=admin_delete_kb(countries))
            return
        if data.startswith("adm_del_go_"):
            target = data.replace("adm_del_go_", "", 1)
            async with POOL.connection() as conn:
                if target == "all":
                    cur = await conn.execute("DELETE FROM numbers")
                elif target == "available":
                    cur = await conn.execute("DELETE FROM numbers WHERE status = 'available'")
                else:
                    cur = await conn.execute("DELETE FROM numbers WHERE country_code = %s", (normalize_country_code(target),))
            await q.edit_message_text(f"🗑 Deleted <b>{cur.rowcount}</b> numbers.", parse_mode="HTML")
            return

    if data in ("back_services", "change_country"):
        await q.edit_message_text("🎛 <b>Select Platform:</b>", parse_mode="HTML", reply_markup=platform_kb())
        return
    if data.startswith("platform_"):
        platform = "whatsapp" if data == "platform_whatsapp" else "facebook"
        context.user_data["platform"] = platform
        await q.edit_message_text(f"🌍 Select country for <b>{platform.upper()}</b>:", parse_mode="HTML", reply_markup=country_kb(platform, countries))
        return
    if data.startswith("country_"):
        _, platform, country_code = data.split("_", 2)
        context.user_data["platform"] = platform
        context.user_data["country_code"] = country_code
        phones = await assign_batch(user_id, user.username, platform, country_code, limit=3)
        if not phones:
            await q.edit_message_text("⚠️ No available numbers.", reply_markup=country_kb(platform, countries))
            return
        text, kb = render_assigned_message(country_code, phones, countries)
        await q.edit_message_text(text, parse_mode="HTML", reply_markup=kb)
        asyncio.create_task(log_assignment_to_group(context.bot, user, platform, country_code, phones, countries))
        return
    if data.startswith("change_num_"):
        country_code = data.replace("change_num_", "", 1)
        platform = context.user_data.get("platform", "whatsapp")
        phones = await assign_batch(user_id, user.username, platform, country_code, limit=3)
        if not phones:
            await q.edit_message_text("⚠️ No more available numbers.", reply_markup=country_kb(platform, countries))
            return
        text, kb = render_assigned_message(country_code, phones, countries)
        await q.edit_message_text(text, parse_mode="HTML", reply_markup=kb)
        asyncio.create_task(log_assignment_to_group(context.bot, user, platform, country_code, phones, countries))


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id) or POOL is None:
        return
    doc = update.message.document
    raw = (await (await doc.get_file()).download_as_bytearray()).decode("utf-8", errors="ignore")
    platform = context.user_data.get("upload_platform") or context.user_data.get("platform", "whatsapp")
    default_country = context.user_data.get("upload_country") or context.user_data.get("country_code", "sd_fire")

    entries = []
    for line in raw.splitlines():
        parts = [p.strip() for p in line.split(",")]
        phone = re.sub(r"[^\d+]", "", parts[0]) if parts else ""
        ccode = normalize_country_code(parts[1]) if len(parts) > 1 and parts[1] else default_country
        if len(phone) >= 6:
            entries.append((phone, ccode))

    added = 0
    user_ids = []
    async with POOL.connection() as conn:
        for phone, ccode in entries:
            await conn.execute("INSERT INTO countries (code, label) VALUES (%s, %s) ON CONFLICT (code) DO NOTHING", (ccode, ccode.upper()))
            cur = await conn.execute("INSERT INTO numbers (phone, platform, country_code) VALUES (%s, %s, %s) ON CONFLICT (phone) DO NOTHING", (phone, platform, ccode))
            added += cur.rowcount
        if added > 0:
            cur = await conn.execute("SELECT user_id FROM users")
            user_ids = [r[0] for r in await cur.fetchall()]

    invalidate_country_cache()
    await update.message.reply_text(f"✅ Uploaded <b>{added}</b> new numbers.", parse_mode="HTML")

    if added > 0 and user_ids:
        async def _broadcast():
            alert_text = (
                f"┏━━ <b>{BRAND_NAME} • NEW STOCK</b> ━━┓\n"
                f"📲 Platform: <b>{platform.upper()}</b>\n"
                f"📦 Added: <b>{added}</b> new numbers\n"
                f"┗━━━━━━━━━━━━━━━━━━━━┛"
            )
            for uid in user_ids:
                try:
                    await context.bot.send_message(chat_id=uid, text=alert_text, parse_mode="HTML")
                    await asyncio.sleep(0.03)
                except Exception:
                    continue
        asyncio.create_task(_broadcast())


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    user_id = user.id
    text = (update.message.text or "").strip()
    platform = context.user_data.get("platform", "whatsapp")
    countries = await get_countries_cached()
    assert POOL is not None

    if text in ("📤 Upload Number", "Upload Number"):
        if is_admin(user_id):
            await update.message.reply_text("📤 Select country:", reply_markup=admin_upload_country_kb(countries))
        return
    if text in ("🗑 Delete Number", "Delete Number"):
        if is_admin(user_id):
            await update.message.reply_text("🗑 Select delete option:", reply_markup=admin_delete_kb(countries))
        return
    if text in ("GET NUMBER", "🟢 GET NUMBER"):
        await update.message.reply_text(f"🌍 Select country for <b>{platform.upper()}</b>:", parse_mode="HTML", reply_markup=country_kb(platform, countries))
        return

    async with POOL.connection() as conn:
        if text in ("FIND OTP", "🔵 FIND OTP"):
            cur = await conn.execute(
                "SELECT o.phone, o.code FROM otps o JOIN numbers n ON n.phone = o.phone WHERE n.assigned_to = %s ORDER BY o.id DESC LIMIT 5",
                (user_id,),
            )
            rows = await cur.fetchall()
            lines = [f"• <code>{p}</code> → 🔑 <b>{c}</b>" for p, c in rows]
            await update.message.reply_text("🔑 <b>Recent OTPs</b>\n" + "\n".join(lines) if lines else "📭 No OTP yet.", parse_mode="HTML")
        elif text in ("LIVE TRAFFIC", "🔴 LIVE TRAFFIC"):
            cur = await conn.execute("SELECT phone, code FROM otps ORDER BY id DESC LIMIT 5")
            rows = await cur.fetchall()
            lines = [f"• <code>{p[:5]}***</code> → 🔑 <b>{c}</b>" for p, c in rows]
            await update.message.reply_text("📡 <b>Live Traffic</b>\n" + "\n".join(lines) if lines else "📡 Empty.", parse_mode="HTML")
        elif text in ("BALANCE", "🟢 BALANCE"):
            cur = await conn.execute("SELECT balance FROM users WHERE user_id = %s", (user_id,))
            row = await cur.fetchone()
            await update.message.reply_text(f"💰 Balance: <b>{row[0] if row else 0}</b>", parse_mode="HTML")
        elif text in ("CONTACT", "🔵 CONTACT"):
            await update.message.reply_text(f"📞 Support ({BRAND_NAME}): {CONTACT_HANDLE}\n👥 OTP Group: {OTP_GROUP_URL}")
        elif text in ("WHATSAPP CHECKER", "🟢 WHATSAPP CHECKER"):
            await update.message.reply_text("📲 Send a phone number to check.")


async def run_server():
    global POOL
    if not BOT_TOKEN or not DATABASE_URL:
        raise RuntimeError("BOT_TOKEN and DATABASE_URL are required.")

    POOL = AsyncConnectionPool(conninfo=DATABASE_URL, min_size=1, max_size=5, open=False)
    await POOL.open()
    await init_db()

    tg_app = ApplicationBuilder().token(BOT_TOKEN).build()
    tg_app.add_handler(CommandHandler("start", start))
    tg_app.add_handler(CommandHandler("addcountry", add_country))
    tg_app.add_handler(CommandHandler("delcountry", del_country))
    tg_app.add_handler(CommandHandler("countries", list_countries))
    tg_app.add_handler(CommandHandler("clearnums", clear_numbers))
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
        assert POOL is not None
        async with POOL.connection() as conn:
            await conn.execute("INSERT INTO otps (phone, code, raw_msg) VALUES (%s, %s, %s)", (phone, code, raw_msg))
        asyncio.create_task(deliver_otp_to_group(tg_app.bot, phone, code))
        return web.json_response({"ok": True, "code": code})

    async def health(request: web.Request):
        return web.json_response({"status": "ok"})

    web_app = web.Application()
    web_app.router.add_get("/health", health)
    web_app.router.add_post("/webhook/sms", sms_webhook)

    runner = web.AppRunner(web_app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()

    await tg_app.initialize()
    await tg_app.bot.delete_webhook(drop_pending_updates=True)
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
        await POOL.close()


if __name__ == "__main__":
    asyncio.run(run_server())
