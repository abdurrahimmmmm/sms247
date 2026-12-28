import asyncio
import hashlib
import io
import os
import re
import time
from aiohttp import web
import aiohttp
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
import psycopg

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
OTP_GROUP_CHAT_ID = int((os.getenv("OTP_GROUP_CHAT_ID") or "-1003427311201").strip() or "-1003427311201")
CONTACT_HANDLE = os.getenv("CONTACT_HANDLE", "@Ktrahim99").strip()
BANNER_URL = (
    os.getenv("BANNER_URL")
    or "https://raw.githubusercontent.com/jdjik/sms247/main/banner.jpg"
).strip()
PORT = int(os.getenv("PORT", "10000"))

PANEL_LOGIN_URL = os.getenv("PANEL_LOGIN_URL", "https://imssms.org/login").strip()
PANEL_SMS_URL = os.getenv("PANEL_SMS_URL", "https://imssms.org/cdrs").strip()
PANEL_USER = os.getenv("PANEL_USER", "Sandra123").strip()
PANEL_PASS = os.getenv("PANEL_PASS", "Sandra123").strip()
PANEL_POLL_INTERVAL = int(os.getenv("PANEL_POLL_INTERVAL", "5"))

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

_COUNTRY_CACHE = {"ts": 0.0, "rows": []}
_BANNER_CACHE: tuple[str, bytes] | None = None


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


def menu_for_user(user_id: int) -> ReplyKeyboardMarkup:
    return ADMIN_MENU if is_admin(user_id) else USER_MENU


def get_conn():
    return psycopg.connect(DATABASE_URL, autocommit=True)


def init_db():
    with get_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id BIGINT PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                balance NUMERIC(12, 2) DEFAULT 0
            )
        """)
        conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS username TEXT")
        conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS first_name TEXT")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS countries (
                code TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        conn.execute("""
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
        conn.execute(
            "ALTER TABLE numbers ADD COLUMN IF NOT EXISTS country_code TEXT DEFAULT 'sd_fire'"
        )
        conn.execute("ALTER TABLE numbers ADD COLUMN IF NOT EXISTS assigned_username TEXT")
        conn.execute("ALTER TABLE numbers ADD COLUMN IF NOT EXISTS group_msg_id BIGINT")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS otps (
                id BIGSERIAL PRIMARY KEY,
                phone TEXT,
                code TEXT,
                raw_msg TEXT,
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        for label, code in DEFAULT_COUNTRIES:
            conn.execute(
                """
                INSERT INTO countries (code, label)
                VALUES (%s, %s)
                ON CONFLICT (code) DO NOTHING
                """,
                (code, label),
            )


def upsert_user(user):
    if not user:
        return
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO users (user_id, username, first_name)
            VALUES (%s, %s, %s)
            ON CONFLICT (user_id) DO UPDATE
            SET username = COALESCE(EXCLUDED.username, users.username),
                first_name = COALESCE(EXCLUDED.first_name, users.first_name)
            """,
            (user.id, user.username, user.first_name),
        )


def get_countries() -> list[tuple[str, str]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT label, code FROM countries ORDER BY created_at ASC, code ASC"
        ).fetchall()
    return [(r[0], r[1]) for r in rows]


def get_countries_cached(ttl: float = 30.0) -> list[tuple[str, str]]:
    now = time.monotonic()
    if now - _COUNTRY_CACHE["ts"] < ttl and _COUNTRY_CACHE["rows"]:
        return _COUNTRY_CACHE["rows"]
    rows = get_countries()
    _COUNTRY_CACHE["rows"] = rows
    _COUNTRY_CACHE["ts"] = now
    return rows


def invalidate_country_cache():
    _COUNTRY_CACHE["ts"] = 0.0


def normalize_country_code(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_]", "", (raw or "").strip().lower())
    return cleaned[:32]


def extract_code(text: str) -> str:
    m = re.search(r"\b(\d{3}-\d{3}|\d{4,8})\b", text or "")
    return m.group(1) if m else "N/A"


def country_label(code: str) -> str:
    code_l = (code or "").lower()
    for label, c in get_countries_cached():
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


def country_kb(platform: str) -> InlineKeyboardMarkup:
    countries = get_countries_cached()
    rows = []
    for i in range(0, len(countries), 2):
        row = [
            InlineKeyboardButton(label, callback_data=f"country_{platform}_{code}")
            for label, code in countries[i : i + 2]
        ]
        rows.append(row)
    rows.append([InlineKeyboardButton("⬅️ Back To Services", callback_data="back_services")])
    return InlineKeyboardMarkup(rows)


def admin_upload_country_kb() -> InlineKeyboardMarkup:
    countries = get_countries_cached()
    rows = []
    for i in range(0, len(countries), 2):
        row = [
            InlineKeyboardButton(label, callback_data=f"adm_up_c_{code}")
            for label, code in countries[i : i + 2]
        ]
        rows.append(row)
    return InlineKeyboardMarkup(rows)


def admin_delete_kb() -> InlineKeyboardMarkup:
    countries = get_countries_cached()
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


def assign_batch(user_id: int, username: str | None, platform: str, country_code: str, limit: int = 3):
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE numbers
            SET status = 'available', assigned_to = NULL, assigned_username = NULL, group_msg_id = NULL
            WHERE assigned_to = %s
            """,
            (user_id,),
        )
        rows = conn.execute(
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
        ).fetchall()
    return [r[0] for r in rows]


def render_assigned_message(country_code: str, phones: list[str]) -> tuple[str, InlineKeyboardMarkup]:
    label = country_label(country_code)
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


async def log_assignment_to_group(bot, user, platform: str, country_code: str, phones: list[str]):
    if not OTP_GROUP_CHAT_ID or not phones:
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
                f"🌍 Country: <b>{country_label(country_code)}</b>\n"
                f"{lines}"
            ),
            parse_mode="HTML",
        )
        with get_conn() as conn:
            conn.execute(
                "UPDATE numbers SET group_msg_id = %s WHERE phone = ANY(%s)",
                (msg.message_id, phones),
            )
    except Exception as exc:
        print(f"[OTP_GROUP] log_assignment_to_group failed: {exc}")


async def deliver_otp(bot, phone: str, code: str):
    with get_conn() as conn:
        owner = conn.execute(
            """
            SELECT n.assigned_to, n.assigned_username, n.group_msg_id, u.username, u.first_name
            FROM numbers n
            LEFT JOIN users u ON u.user_id = n.assigned_to
            WHERE n.phone = %s
            """,
            (phone,),
        ).fetchone()

    owner_id = owner[0] if owner else None
    uname = (owner[1] or owner[3]) if owner else None
    group_msg_id = owner[2] if owner else None
    fname = owner[4] if owner else "User"

    if owner_id:
        mention = f"@{uname}" if uname else f'<a href="tg://user?id={owner_id}">{fname}</a>'
    else:
        mention = "Unassigned"

    group_text = (
        f"🔐 <b>OTP Received</b>\n"
        f"📞 Number: <code>{phone}</code>\n"
        f"🔑 Code: <b>{code}</b>\n"
        f"👤 Assigned: {mention}"
    )

    if OTP_GROUP_CHAT_ID:
        kwargs = {
            "chat_id": OTP_GROUP_CHAT_ID,
            "text": group_text,
            "parse_mode": "HTML",
        }
        if group_msg_id:
            kwargs["reply_to_message_id"] = group_msg_id
        try:
            await bot.send_message(**kwargs)
        except Exception:
            kwargs.pop("reply_to_message_id", None)
            try:
                await bot.send_message(**kwargs)
            except Exception as exc:
                print(f"[OTP_GROUP] deliver_otp failed: {exc}")

    if owner_id:
        inbox_text = (
            f"📩 <b>New OTP Received</b>\n"
            f"📞 Number: <code>{phone}</code>\n"
            f"🔑 Code: <b>{code}</b>"
        )
        try:
            await bot.send_message(
                chat_id=owner_id,
                text=inbox_text,
                parse_mode="HTML",
            )
        except Exception as exc:
            print(f"[INBOX] deliver_otp failed for {owner_id}: {exc}")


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
            async with session.get(
                BANNER_URL, timeout=aiohttp.ClientTimeout(total=15)
            ) as resp:
                if resp.status != 200:
                    return None
                ctype = (resp.headers.get("Content-Type") or "").lower()
                data = await resp.read()
                if not data or len(data) < 100:
                    return None
                if "png" in ctype or BANNER_URL.lower().endswith(".png"):
                    ext = "png"
                elif "webp" in ctype or BANNER_URL.lower().endswith(".webp"):
                    ext = "webp"
                else:
                    ext = "jpg"
                _BANNER_CACHE = (ext, data)
                bio = io.BytesIO(data)
                bio.seek(0)
                return InputFile(bio, filename=f"banner.{ext}")
    except Exception:
        return None


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    upsert_user(user)

    kb = menu_for_user(user.id)
    caption = f"<b>{BRAND_NAME}</b>\nWelcome, <b>{user.first_name or 'User'}</b>!"
    banner = await fetch_banner_input()

    sent_photo = False
    if banner is not None:
        try:
            await update.message.reply_photo(
                photo=banner,
                caption=caption,
                parse_mode="HTML",
                reply_markup=kb,
            )
            sent_photo = True
        except Exception:
            sent_photo = False

    if not sent_photo:
        await update.message.reply_text(caption, parse_mode="HTML", reply_markup=kb)

    await update.message.reply_text("🎛 <b>Select Platform:</b>", parse_mode="HTML", reply_markup=platform_kb())


async def add_country(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Only admins can add countries.")
        return

    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "Usage: <code>/addcountry 🇧🇩 BANGLADESH bd_fire</code>",
            parse_mode="HTML",
        )
        return

    code = normalize_country_code(args[-1])
    label = " ".join(args[:-1]).strip().upper()
    if not code or not label:
        await update.message.reply_text("⚠️ Invalid label or code.")
        return

    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO countries (code, label)
            VALUES (%s, %s)
            ON CONFLICT (code) DO UPDATE SET label = EXCLUDED.label
            """,
            (code, label),
        )
    invalidate_country_cache()
    await update.message.reply_text(
        f"✅ Saved country: <b>{label}</b> (<code>{code}</code>)",
        parse_mode="HTML",
    )


async def del_country(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Only admins can delete countries.")
        return

    args = context.args or []
    if not args:
        await update.message.reply_text("Usage: <code>/delcountry bd_fire</code>", parse_mode="HTML")
        return

    code = normalize_country_code(args[0])
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM countries WHERE code = %s", (code,))
    invalidate_country_cache()

    if cur.rowcount:
        await update.message.reply_text(f"🗑 Deleted country <code>{code}</code>.", parse_mode="HTML")
    else:
        await update.message.reply_text(f"⚠️ Country <code>{code}</code> not found.", parse_mode="HTML")


async def list_countries(update: Update, context: ContextTypes.DEFAULT_TYPE):
    countries = get_countries_cached()
    if not countries:
        await update.message.reply_text("📭 No countries configured.")
        return
    lines = [f"• <b>{label}</b> — <code>{code}</code>" for label, code in countries]
    await update.message.reply_text("🌍 <b>Countries</b>\n" + "\n".join(lines), parse_mode="HTML")


async def clear_numbers(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Only admins can clear numbers.")
        return

    args = context.args or []
    with get_conn() as conn:
        if not args:
            cur = conn.execute("DELETE FROM numbers")
            msg = f"🗑 Deleted <b>{cur.rowcount}</b> numbers (all)."
        elif args[0].lower() == "available":
            cur = conn.execute("DELETE FROM numbers WHERE status = 'available'")
            msg = f"🗑 Deleted <b>{cur.rowcount}</b> available numbers."
        else:
            code = normalize_country_code(args[0])
            cur = conn.execute("DELETE FROM numbers WHERE country_code = %s", (code,))
            msg = f"🗑 Deleted <b>{cur.rowcount}</b> numbers for <code>{code}</code>."

    await update.message.reply_text(msg, parse_mode="HTML")


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    user = q.from_user
    upsert_user(user)
    user_id = user.id
    data = q.data or ""

    if data.startswith("adm_"):
        if not is_admin(user_id):
            await q.edit_message_text("⛔ Admin only.")
            return

        if data.startswith("adm_up_c_"):
            code = data.replace("adm_up_c_", "", 1)
            context.user_data["upload_country"] = code
            context.user_data["upload_platform"] = context.user_data.get("platform", "whatsapp")
            context.user_data["awaiting_upload"] = True
            await q.edit_message_text(
                f"📤 Selected <b>{country_label(code)}</b>.\n"
                f"Now send your <code>.txt</code> or <code>.csv</code> file (one number per line).",
                parse_mode="HTML",
            )
            return

        if data.startswith("adm_del_ask_"):
            target = data.replace("adm_del_ask_", "", 1)
            label = (
                "Available Numbers Only"
                if target == "available"
                else ("ALL Numbers" if target == "all" else country_label(target))
            )
            kb = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("✅ Confirm Delete", callback_data=f"adm_del_go_{target}"),
                        InlineKeyboardButton("❌ Cancel", callback_data="adm_del_cancel"),
                    ]
                ]
            )
            await q.edit_message_text(
                f"⚠️ Are you sure you want to delete <b>{label}</b>?",
                parse_mode="HTML",
                reply_markup=kb,
            )
            return

        if data == "adm_del_cancel":
            await q.edit_message_text("🗑 Delete panel:", reply_markup=admin_delete_kb())
            return

        if data.startswith("adm_del_go_"):
            target = data.replace("adm_del_go_", "", 1)
            with get_conn() as conn:
                if target == "all":
                    cur = conn.execute("DELETE FROM numbers")
                    desc = "all numbers"
                elif target == "available":
                    cur = conn.execute("DELETE FROM numbers WHERE status = 'available'")
                    desc = "available numbers"
                else:
                    code = normalize_country_code(target)
                    cur = conn.execute("DELETE FROM numbers WHERE country_code = %s", (code,))
                    desc = f"numbers for {country_label(code)}"
            await q.edit_message_text(
                f"🗑 Deleted <b>{cur.rowcount}</b> {desc}.",
                parse_mode="HTML",
            )
            return

    if data in ("back_services", "change_country"):
        await q.edit_message_text("🎛 <b>Select Platform:</b>", parse_mode="HTML", reply_markup=platform_kb())
        return

    if data.startswith("platform_"):
        platform = "whatsapp" if data == "platform_whatsapp" else "facebook"
        context.user_data["platform"] = platform
        await q.edit_message_text(
            f"🌍 Select country for <b>{platform.upper()}</b>:",
            parse_mode="HTML",
            reply_markup=country_kb(platform),
        )
        return

    if data.startswith("country_"):
        _, platform, country_code = data.split("_", 2)
        context.user_data["platform"] = platform
        context.user_data["country_code"] = country_code
        phones = assign_batch(user_id, user.username, platform, country_code, limit=3)
        if not phones:
            await q.edit_message_text(
                f"⚠️ No available numbers for <b>{country_label(country_code)}</b> right now.",
                parse_mode="HTML",
                reply_markup=country_kb(platform),
            )
            return
        text, kb = render_assigned_message(country_code, phones)
        await q.edit_message_text(text, parse_mode="HTML", reply_markup=kb)
        await log_assignment_to_group(context.bot, user, platform, country_code, phones)
        return

    if data.startswith("change_num_"):
        country_code = data.replace("change_num_", "", 1)
        platform = context.user_data.get("platform", "whatsapp")
        phones = assign_batch(user_id, user.username, platform, country_code, limit=3)
        if not phones:
            await q.edit_message_text(
                f"⚠️ No more available numbers for <b>{country_label(country_code)}</b>.",
                parse_mode="HTML",
                reply_markup=country_kb(platform),
            )
            return
        text, kb = render_assigned_message(country_code, phones)
        await q.edit_message_text(text, parse_mode="HTML", reply_markup=kb)
        await log_assignment_to_group(context.bot, user, platform, country_code, phones)


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    upsert_user(user)
    if not is_admin(user.id):
        await update.message.reply_text("⛔ Only admins can upload numbers.")
        return

    doc = update.message.document
    file = await doc.get_file()
    raw = (await file.download_as_bytearray()).decode("utf-8", errors="ignore")

    platform = context.user_data.get("upload_platform") or context.user_data.get("platform", "whatsapp")
    default_country = context.user_data.get("upload_country") or context.user_data.get("country_code", "sd_fire")
    context.user_data["awaiting_upload"] = False

    entries = []
    for line in raw.splitlines():
        parts = [p.strip() for p in line.split(",")]
        phone = re.sub(r"[^\d+]", "", parts[0]) if parts else ""
        ccode = normalize_country_code(parts[1]) if len(parts) > 1 and parts[1] else default_country
        if len(phone) >= 6:
            entries.append((phone, ccode))

    added = 0
    user_ids = []
    with get_conn() as conn:
        for phone, ccode in entries:
            conn.execute(
                """
                INSERT INTO countries (code, label)
                VALUES (%s, %s)
                ON CONFLICT (code) DO NOTHING
                """,
                (ccode, ccode.upper()),
            )
            cur = conn.execute(
                """
                INSERT INTO numbers (phone, platform, country_code)
                VALUES (%s, %s, %s)
                ON CONFLICT (phone) DO NOTHING
                """,
                (phone, platform, ccode),
            )
            added += cur.rowcount

        if added > 0:
            user_ids = [r[0] for r in conn.execute("SELECT user_id FROM users").fetchall()]

    invalidate_country_cache()
    await update.message.reply_text(
        f"✅ Uploaded <b>{added}</b> new numbers ({platform.upper()} / {country_label(default_country)}).",
        parse_mode="HTML",
        reply_markup=menu_for_user(user.id),
    )

    if added > 0 and user_ids:
        alert_text = (
            f"┏━━ <b>{BRAND_NAME} • NEW STOCK</b> ━━┓\n"
            f"📲 Platform: <b>{platform.upper()}</b>\n"
            f"🌍 Country: <b>{country_label(default_country)}</b>\n"
            f"📦 Added: <b>{added}</b> new numbers\n"
            f"┗━━━━━━━━━━━━━━━━━━━━┛\n"
            f"Tap <b>🟢 GET NUMBER</b> to claim now!"
        )
        alert_kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton("👥 Otp Group", url=OTP_GROUP_URL)]]
        )
        sent = 0
        for uid in user_ids:
            try:
                await context.bot.send_message(
                    chat_id=uid,
                    text=alert_text,
                    parse_mode="HTML",
                    reply_markup=alert_kb,
                )
                sent += 1
                await asyncio.sleep(0.05)
            except Exception:
                continue

        await update.message.reply_text(
            f"📣 Notified <b>{sent}</b> users.",
            parse_mode="HTML",
        )


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    upsert_user(user)
    user_id = user.id
    text = (update.message.text or "").strip()
    platform = context.user_data.get("platform", "whatsapp")
    kb = menu_for_user(user_id)

    if text in ("📤 Upload Number", "Upload Number"):
        if not is_admin(user_id):
            await update.message.reply_text("⛔ Admin only.", reply_markup=kb)
            return
        await update.message.reply_text(
            "📤 Select target country for upload:",
            reply_markup=admin_upload_country_kb(),
        )
        return

    if text in ("🗑 Delete Number", "Delete Number"):
        if not is_admin(user_id):
            await update.message.reply_text("⛔ Admin only.", reply_markup=kb)
            return
        await update.message.reply_text(
            "🗑 Select what to delete:",
            reply_markup=admin_delete_kb(),
        )
        return

    with get_conn() as conn:
        if text in ("GET NUMBER", "🟢 GET NUMBER"):
            await update.message.reply_text(
                f"🌍 Select country for <b>{platform.upper()}</b>:",
                parse_mode="HTML",
                reply_markup=country_kb(platform),
            )

        elif text in ("FIND OTP", "🔵 FIND OTP"):
            rows = conn.execute(
                """
                SELECT o.phone, o.code
                FROM otps o
                JOIN numbers n ON n.phone = o.phone
                WHERE n.assigned_to = %s
                ORDER BY o.id DESC LIMIT 5
                """,
                (user_id,),
            ).fetchall()
            if not rows:
                await update.message.reply_text("📭 No OTP received yet.", reply_markup=kb)
            else:
                lines = [f"• <code>{p}</code> → 🔑 <b>{c}</b>" for p, c in rows]
                await update.message.reply_text(
                    "🔑 <b>Recent OTPs</b>\n" + "\n".join(lines),
                    parse_mode="HTML",
                    reply_markup=kb,
                )

        elif text in ("LIVE TRAFFIC", "🔴 LIVE TRAFFIC"):
            rows = conn.execute(
                "SELECT phone, code FROM otps ORDER BY id DESC LIMIT 5"
            ).fetchall()
            if not rows:
                await update.message.reply_text("📡 Live traffic is empty.", reply_markup=kb)
            else:
                lines = [f"• <code>{p[:5]}***</code> → 🔑 <b>{c}</b>" for p, c in rows]
                await update.message.reply_text(
                    "📡 <b>Live Traffic</b>\n" + "\n".join(lines),
                    parse_mode="HTML",
                    reply_markup=kb,
                )

        elif text in ("BALANCE", "🟢 BALANCE"):
            row = conn.execute("SELECT balance FROM users WHERE user_id = %s", (user_id,)).fetchone()
            bal = row[0] if row else 0
            await update.message.reply_text(f"💰 Balance: <b>{bal}</b>", parse_mode="HTML", reply_markup=kb)

        elif text in ("CONTACT", "🔵 CONTACT"):
            await update.message.reply_text(
                f"📞 Support ({BRAND_NAME}): {CONTACT_HANDLE}\n👥 OTP Group: {OTP_GROUP_URL}",
                reply_markup=kb,
            )

        elif text in ("WHATSAPP CHECKER", "🟢 WHATSAPP CHECKER"):
            await update.message.reply_text("📲 Send a phone number to check.", reply_markup=kb)


def make_sms_key(phone: str, msg: str, ts: str) -> str:
    raw = f"{phone}|{msg}|{ts}".encode("utf-8", errors="ignore")
    return hashlib.sha256(raw).hexdigest()


async def panel_otp_poller(tg_bot, poll_interval: int = 5):
    if not PANEL_SMS_URL or not PANEL_USER or not PANEL_PASS:
        return

    seen_keys: set[str] = set()
    timeout = aiohttp.ClientTimeout(total=20)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        async def login() -> bool:
            payload = {"username": PANEL_USER, "password": PANEL_PASS}
            async with session.post(PANEL_LOGIN_URL, data=payload) as resp:
                return resp.status in (200, 302)

        logged_in = await login()

        while True:
            try:
                if not logged_in:
                    logged_in = await login()

                async with session.get(PANEL_SMS_URL) as resp:
                    if resp.status in (401, 403):
                        logged_in = await login()
                        await asyncio.sleep(poll_interval)
                        continue

                    data = await resp.json(content_type=None)
                    items = data if isinstance(data, list) else data.get("data", [])

                    for item in items:
                        phone = re.sub(r"[^\d+]", "", str(item.get("phone") or item.get("number") or ""))
                        msg = str(item.get("message") or item.get("sms") or item.get("text") or "")
                        ts = str(item.get("time") or item.get("created_at") or "")
                        if not phone or not msg:
                            continue

                        key = make_sms_key(phone, msg, ts)
                        if key in seen_keys:
                            continue
                        seen_keys.add(key)

                        code = extract_code(msg)
                        with get_conn() as conn:
                            conn.execute(
                                "INSERT INTO otps (phone, code, raw_msg) VALUES (%s, %s, %s)",
                                (phone, code, msg),
                            )
                        await deliver_otp(tg_bot, phone, code)

                if len(seen_keys) > 10000:
                    seen_keys.clear()
            except Exception:
                logged_in = False

            await asyncio.sleep(poll_interval)


async def run_server():
    if not BOT_TOKEN or not DATABASE_URL:
        raise RuntimeError("BOT_TOKEN and DATABASE_URL are required.")

    init_db()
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

        with get_conn() as conn:
            conn.execute(
                "INSERT INTO otps (phone, code, raw_msg) VALUES (%s, %s, %s)",
                (phone, code, raw_msg),
            )

        await deliver_otp(tg_app.bot, phone, code)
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
    await tg_app.bot.delete_webhook(drop_pending_updates=True)
    await tg_app.start()
    await tg_app.updater.start_polling(drop_pending_updates=True)

    poller_task = asyncio.create_task(panel_otp_poller(tg_app.bot, PANEL_POLL_INTERVAL))

    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        poller_task.cancel()
        await tg_app.updater.stop()
        await tg_app.stop()
        await tg_app.shutdown()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(run_server())
