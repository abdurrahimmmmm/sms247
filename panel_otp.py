import asyncio
import hashlib
import os
import re
from aiohttp import web
import aiohttp

PANEL_LOGIN_URL = os.getenv("PANEL_LOGIN_URL", "https://imssms.org/login").strip()
PANEL_SMS_URL = os.getenv("PANEL_SMS_URL", "https://imssms.org/cdrs").strip()
PANEL_USER = os.getenv("PANEL_USER", "Sandra123").strip()
PANEL_PASS = os.getenv("PANEL_PASS", "Sandra123").strip()
PANEL_POLL_INTERVAL = int(os.getenv("PANEL_POLL_INTERVAL", "5"))

OTP_GROUP_CHAT_ID = int((os.getenv("OTP_GROUP_CHAT_ID") or "-1003427311201").strip())
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "Sms247_Sec_9821").strip()


def extract_otp_code(text: str) -> str:
    m = re.search(r"\b(\d{3}-\d{3}|\d{4,8})\b", text or "")
    return m.group(1) if m else "N/A"


def make_sms_key(phone: str, msg: str, ts: str) -> str:
    raw = f"{phone}|{msg}|{ts}".encode("utf-8", errors="ignore")
    return hashlib.sha256(raw).hexdigest()


async def send_panel_otp_to_group(bot, get_conn, phone: str, raw_msg: str):
    if not OTP_GROUP_CHAT_ID:
        return

    code = extract_otp_code(raw_msg)

    with get_conn() as conn:
        conn.execute(
            "INSERT INTO otps (phone, code, raw_msg) VALUES (%s, %s, %s)",
            (phone, code, raw_msg),
        )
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

    text = (
        f"🔐 <b>Panel OTP Received</b>\n"
        f"📞 Number: <code>{phone}</code>\n"
        f"🔑 Code: <b>{code}</b>\n"
        f"👤 User: {mention}"
    )

    kwargs = {
        "chat_id": OTP_GROUP_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
    }
    if group_msg_id:
        kwargs["reply_to_message_id"] = group_msg_id

    try:
        await bot.send_message(**kwargs)
    except Exception:
        kwargs.pop("reply_to_message_id", None)
        await bot.send_message(**kwargs)


async def panel_otp_poller(bot, get_conn, poll_interval: int = PANEL_POLL_INTERVAL):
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

                        await send_panel_otp_to_group(bot, get_conn, phone, msg)

                if len(seen_keys) > 10000:
                    seen_keys.clear()
            except Exception as exc:
                print(f"[PANEL_POLLER] {exc}")
                logged_in = False

            await asyncio.sleep(poll_interval)


def register_panel_webhook(web_app: web.Application, bot, get_conn):
    async def sms_webhook(request: web.Request):
        if request.headers.get("X-Webhook-Secret") != WEBHOOK_SECRET:
            return web.json_response({"error": "unauthorized"}, status=401)
        data = await request.json()
        phone = re.sub(r"[^\d+]", "", str(data.get("phone", "")))
        raw_msg = str(data.get("message", ""))
        if not phone or not raw_msg:
            return web.json_response({"error": "missing phone or message"}, status=400)

        await send_panel_otp_to_group(bot, get_conn, phone, raw_msg)
        return web.json_response({"ok": True})

    web_app.router.add_post("/webhook/sms", sms_webhook)
