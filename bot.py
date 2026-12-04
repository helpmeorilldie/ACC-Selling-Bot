"""
Aged Facebook Accounts Shop Bot  (aiogram 3.x)
------------------------------------------------
* Wallet system (UPI + QR + screenshot -> admin approve/reject)
* Admin lists accounts by year; credentials are stored in a PRIVATE channel
* Buyers get the account instantly (copied from the channel) + support window
* Single "panel" message UI: old panel is erased, chat stays clean
Run:  pip install -r requirements.txt && python bot.py
"""
import asyncio
import csv
import html
import json
import logging
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from io import BytesIO, StringIO
from pathlib import Path
from urllib.parse import quote

import qrcode
from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (BufferedInputFile, CallbackQuery,
                           InlineKeyboardButton, InlineKeyboardMarkup,
                           InputMediaPhoto, Message)

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

log = logging.getLogger("shop")

# ════════════════════════════ CONFIG ════════════════════════════
BOT_TOKEN = os.getenv("BOT_TOKEN", "9122511489:AAEBDlnpHM5nyd3hGUSB_xufKAM_WZ5GVNE")
OWNER_ID = int(os.getenv("OWNER_ID", "6592441427"))
ADMIN_IDS = {OWNER_ID} | {int(x) for x in os.getenv("ADMIN_IDS", "").split(",")
                          if x.strip().lstrip("-").isdigit()}
CHANNEL_ID = int(os.getenv("CHANNEL_ID", "-1005720792122"))          # private storage channel
UPI_ID = os.getenv("UPI_ID", "ahmadammr@fam")
UPI_NAME = os.getenv("UPI_NAME", "Aged FB Store")
SUPPORT_USERNAME = os.getenv("SUPPORT_USERNAME", "").lstrip("@")

STORE_NAME = "Aged FB Accounts"
WARRANTY_DAYS = 3
MIN_TOPUP, MAX_TOPUP = 10, 20000
TOPUP_PRESETS = [100, 250, 500, 1000]
MAX_PENDING_PAYMENTS = 3
PAGE = 8
MAX_PHOTOS = 30
DB_PATH = Path("shop_data.sqlite3")

# ════════════════════════════ UI KIT ════════════════════════════
_SMALL_CAPS = str.maketrans(
    "abcdefghijklmnopqrstuvwxyz",
    "ᴀʙᴄᴅᴇғɢʜɪᴊᴋʟᴍɴᴏᴘǫʀsᴛᴜᴠᴡxʏᴢ"
)

EMOJI = {
    "title": "✨", "star": "⭐", "camera": "📸", "bolt": "⚡", "user": "👤",
    "ok": "✅", "pay": "💳", "stats": "📊", "lock": "🔒", "home": "🏠",
    "admin": "🛠", "tools": "🧰", "trash": "🗑", "mail": "✉️", "globe": "🌐",
    "chat": "💬", "cart": "🛒", "wallet": "💰", "orders": "📦", "support": "🎧",
    "info": "ℹ️", "back": "⬅️", "next": "➡️", "year": "📅", "warn": "⚠️",
    "key": "🔑", "link": "🔗", "users": "👥", "money": "💵", "csv": "📄",
    "ban": "🚫", "plus": "➕", "minus": "➖", "id": "🆔", "clock": "⏰",
    "shield": "🛡", "photo": "🖼", "no": "❌", "hide": "🙈", "eye": "👁",
    "edit": "✏️", "refresh": "🔄", "pin": "📌",
}


def sc(text):
    def convert(word):
        if any(c.isdigit() or c in "@/₹_<>&" for c in word):
            return word
        match = re.search(r"[A-Za-z]", word)
        if not match:
            return word
        i = match.end()
        return word[:i - 1] + word[i - 1].upper() + word[i:].translate(_SMALL_CAPS)

    return "".join(part if part.isspace() else convert(part)
                   for part in re.split(r"(\s+)", text))


def E(name):
    return EMOJI.get(name, "•")


def btn(text, emoji=None, style=None, **kw):
    label = sc(text)
    if emoji:
        label = f"{E(emoji)} {label}"
    return InlineKeyboardButton(text=label, **kw)


SEP = "──────────────────"


def bq(text):
    return f"<blockquote>{text}</blockquote>"


def head(emoji, title):
    return f"{E(emoji)} <b>{sc(title)}</b>"


def row(emoji, label, value):
    return f"{E(emoji)} <b>{sc(label)}</b> ➛ {value}"


def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[list(r) for r in rows])


def home_btn():
    return [btn("Home", "home", callback_data="home")]


def inr(n):
    return f"₹{int(n):,}"


def esc(v):
    return html.escape(str(v)) if v is not None else "—"


# ════════════════════════════ DATABASE ══════════════════════════
@contextmanager
def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def now():
    return datetime.now(timezone.utc)


def fmt(iso):
    return datetime.fromisoformat(iso).strftime("%d %b %Y")


def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            balance INTEGER DEFAULT 0,
            joined_at TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            banned INTEGER DEFAULT 0,
            panel_msg_id INTEGER
        );

        CREATE TABLE IF NOT EXISTS accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            year INTEGER NOT NULL,
            price INTEGER NOT NULL,
            note TEXT,
            has_mailpass INTEGER DEFAULT 0,
            has_2fa INTEGER DEFAULT 0,
            has_backup INTEGER DEFAULT 0,
            photo_count INTEGER DEFAULT 0,
            detail_msg_id INTEGER,
            photo_msg_ids TEXT DEFAULT '[]',
            status TEXT DEFAULT 'hidden',        -- available | hidden | sold
            created_at TEXT NOT NULL,
            sold_at TEXT
        );

        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            account_id INTEGER NOT NULL,
            price INTEGER NOT NULL,
            status TEXT DEFAULT 'delivered',     -- delivered | problem
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            screenshot_file_id TEXT,
            screenshot_uid TEXT,
            status TEXT DEFAULT 'pending',
            created_at TEXT NOT NULL,
            reviewed_at TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_payments_user ON payments(user_id, status);
        CREATE INDEX IF NOT EXISTS idx_accounts_year ON accounts(year, status);
        CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id);
        """)


def q1(sql, *a):
    with db() as con:
        return con.execute(sql, a).fetchone()


def qa(sql, *a):
    with db() as con:
        return con.execute(sql, a).fetchall()


def ex(sql, *a):
    with db() as con:
        return con.execute(sql, a).rowcount


def get_user(uid):
    return q1("SELECT * FROM users WHERE user_id=?", uid)


def user_stats(uid):
    r = q1("SELECT COUNT(*) c, COALESCE(SUM(price),0) s FROM orders WHERE user_id=?", uid)
    return r["c"], r["s"]


def touch_user(u):
    t = now().isoformat()
    with db() as con:
        con.execute("""
            INSERT INTO users(user_id, username, first_name, joined_at, last_seen)
            VALUES(?,?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET
              username=excluded.username, first_name=excluded.first_name,
              last_seen=excluded.last_seen
        """, (u.id, u.username, u.first_name, t, t))
        return bool(con.execute("SELECT banned FROM users WHERE user_id=?",
                                (u.id,)).fetchone()["banned"])


# ═══════════════════ PANEL (clean single-message UI) ════════════
async def safe_delete(bot, chat_id, mid):
    try:
        await bot.delete_message(chat_id, mid)
    except Exception:
        pass


async def show(bot, uid, text, markup, *, cur=None, photo=None, new=False):
    """Show `text` as THE panel. Edits in place when possible, otherwise
    deletes the old panel and sends a fresh one."""
    row_ = get_user(uid)
    mid = cur.message_id if cur else (row_["panel_msg_id"] if row_ else None)
    if mid and not photo and not new:
        try:
            await bot.edit_message_text(text, chat_id=uid, message_id=mid, reply_markup=markup)
            ex("UPDATE users SET panel_msg_id=? WHERE user_id=?", mid, uid)
            return
        except TelegramBadRequest as e:
            if "not modified" in str(e).lower():
                return
    if mid:
        await safe_delete(bot, uid, mid)
    if photo:
        m = await bot.send_photo(uid, photo, caption=text, reply_markup=markup)
    else:
        m = await bot.send_message(uid, text, reply_markup=markup)
    ex("UPDATE users SET panel_msg_id=? WHERE user_id=?", m.message_id, uid)


async def notify_admins(bot, text, markup=None, photo=None):
    for aid in ADMIN_IDS:
        if not aid:
            continue
        try:
            if photo:
                await bot.send_photo(aid, photo, caption=text, reply_markup=markup)
            else:
                await bot.send_message(aid, text, reply_markup=markup)
        except Exception:
            log.warning("cannot notify admin %s", aid)


# ═══════════════════════════ HOME / PROFILE ═════════════════════
def home_keyboard(is_admin=False):
    rows = [
        [btn("Browse Accounts", "cart", callback_data="browse")],
        [btn("Add Balance", "pay", callback_data="wallet"),
         btn("My Profile", "user", callback_data="profile")],
        [btn("My Orders", "orders", callback_data="orders:0"),
         btn("How It Works", "info", callback_data="howto")],
    ]
    if SUPPORT_USERNAME:
        rows.append([btn("Contact Support", "support", url=f"https://t.me/{SUPPORT_USERNAME}")])
    if is_admin:
        rows.append([btn("Admin Panel", "admin", callback_data="admin")])
    return kb(*rows)


def home_text(u, banner=None):
    orders, _ = user_stats(u["user_id"])
    stock = q1("SELECT COUNT(*) c FROM accounts WHERE status='available'")["c"]
    lines = []
    if banner:
        lines += [bq(banner), ""]
    lines += [
        bq(f"{E('user')} {sc('Welcome')}, {esc(u['first_name'] or 'User')}"),
        head("title", STORE_NAME),
        "",
        row("wallet", "Balance", inr(u["balance"])),
        row("orders", "Orders", orders),
        row("cart", "In Stock", stock),
        SEP,
        f"{E('bolt')} {sc(f'Instant delivery • {WARRANTY_DAYS} days support')}",
    ]
    return "\n".join(lines)


async def go_home(bot, uid, cur=None, banner=None, new=False):
    u = get_user(uid)
    await show(bot, uid, home_text(u, banner), home_keyboard(uid in ADMIN_IDS),
               cur=cur, new=new)


async def notify_user(bot, uid, banner):
    try:
        await go_home(bot, uid, banner=banner, new=True)
    except Exception:
        log.warning("cannot notify user %s", uid)


# ═══════════════════════════ FSM STATES ═════════════════════════
class Topup(StatesGroup):
    amount = State()
    screenshot = State()


class AddAcc(StatesGroup):
    step = State()
    photos = State()


class AdminS(StatesGroup):
    lookup = State()
    adjust = State()
    price = State()


# ═══════════════════════ MIDDLEWARES / ROUTERS ══════════════════
class UserMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        if user and not user.is_bot:
            banned = touch_user(user)
            if banned and user.id not in ADMIN_IDS:
                if isinstance(event, CallbackQuery):
                    await event.answer("🚫 You are banned.", show_alert=True)
                return
        return await handler(event, data)


KEEP_STATE = {"ad:skip", "ad:photosdone", "ad:save"}


class ClearState(BaseMiddleware):
    """Every button press leaves any pending text-input state."""
    async def __call__(self, handler, event, data):
        if event.data not in KEEP_STATE:
            await data["state"].clear()
        return await handler(event, data)


admin = Router()
user = Router()
admin.message.filter(F.from_user.id.in_(ADMIN_IDS))
admin.callback_query.filter(F.from_user.id.in_(ADMIN_IDS))
admin.callback_query.middleware(ClearState())
user.callback_query.middleware(ClearState())


# ══════════════════════════════ USER ════════════════════════════
@user.message(CommandStart())
async def cmd_start(m: Message, state: FSMContext, bot: Bot):
    await state.clear()
    await safe_delete(bot, m.chat.id, m.message_id)
    await go_home(bot, m.from_user.id, new=True)


@user.callback_query(F.data == "home")
async def cb_home(c: CallbackQuery, bot: Bot):
    await c.answer()
    await go_home(bot, c.from_user.id, cur=c.message)


@user.callback_query(F.data == "howto")
async def cb_howto(c: CallbackQuery, bot: Bot):
    await c.answer()
    text = "\n".join([
        head("info", "How It Works"), "",
        f"1️⃣ {sc('Add balance using UPI and send the screenshot')}",
        f"2️⃣ {sc('Wait for admin approval — balance is added')}",
        f"3️⃣ {sc('Browse accounts by year and buy')}",
        f"4️⃣ {sc('Get email, password, 2FA, backup codes, profile link and photos instantly')}",
        SEP,
        f"{E('shield')} {sc(f'{WARRANTY_DAYS} days support after purchase')}",
        f"{E('warn')} {sc('Change passwords and secure the account after login')}",
    ])
    await show(bot, c.from_user.id, text, kb(home_btn()), cur=c.message)


@user.callback_query(F.data == "profile")
async def cb_profile(c: CallbackQuery, bot: Bot):
    await c.answer()
    u = get_user(c.from_user.id)
    n, spent = user_stats(u["user_id"])
    text = "\n".join([
        head("user", "My Profile"), "",
        row("id", "ID", f"<code>{u['user_id']}</code>"),
        row("user", "Name", esc(u["first_name"])),
        row("mail", "Username", f"@{esc(u['username'])}" if u["username"] else "—"),
        SEP,
        row("wallet", "Balance", inr(u["balance"])),
        row("orders", "Orders", n),
        row("money", "Total Spent", inr(spent)),
        row("clock", "Joined", fmt(u["joined_at"])),
    ])
    await show(bot, u["user_id"], text, kb(
        [btn("Add Balance", "pay", callback_data="wallet"),
         btn("My Orders", "orders", callback_data="orders:0")],
        home_btn()), cur=c.message)


# ───────────────────────── browse & buy ─────────────────────────
@user.callback_query(F.data == "browse")
async def cb_browse(c: CallbackQuery, bot: Bot):
    await c.answer()
    years = qa("""SELECT year, COUNT(*) c, MIN(price) p FROM accounts
                  WHERE status='available' GROUP BY year ORDER BY year""")
    rows = [[btn(f"{y['year']} • {y['c']} in stock • from {inr(y['p'])}", "year",
                 callback_data=f"yr:{y['year']}:0")] for y in years]
    rows.append(home_btn())
    text = head("cart", "Browse Accounts") + "\n\n" + (
        sc("Select the account age you need") if years else sc("No stock right now. Check back soon!"))
    await show(bot, c.from_user.id, text, kb(*rows), cur=c.message)


def pager(prefix, page, total):
    nav = []
    if page > 0:
        nav.append(btn("Prev", "back", callback_data=f"{prefix}:{page - 1}"))
    if (page + 1) * PAGE < total:
        nav.append(btn("Next", "next", callback_data=f"{prefix}:{page + 1}"))
    return nav


@user.callback_query(F.data.startswith("yr:"))
async def cb_year(c: CallbackQuery, bot: Bot):
    await c.answer()
    _, year, page = c.data.split(":")
    year, page = int(year), int(page)
    total = q1("SELECT COUNT(*) c FROM accounts WHERE year=? AND status='available'", year)["c"]
    items = qa("""SELECT * FROM accounts WHERE year=? AND status='available'
                  ORDER BY price, id LIMIT ? OFFSET ?""", year, PAGE, page * PAGE)
    rows = [[btn(f"{year} • #{a['id']} • {inr(a['price'])}", "cart", callback_data=f"acc:{a['id']}")]
            for a in items]
    nav = pager(f"yr:{year}", page, total)
    if nav:
        rows.append(nav)
    rows.append([btn("Back", "back", callback_data="browse")])
    text = f"{head('year', f'{year} Accounts')}\n\n{sc('Tap an account to view details')}"
    await show(bot, c.from_user.id, text, kb(*rows), cur=c.message)


@user.callback_query(F.data.startswith("acc:"))
async def cb_acc(c: CallbackQuery, bot: Bot):
    aid = int(c.data.split(":")[1])
    a = q1("SELECT * FROM accounts WHERE id=? AND status='available'", aid)
    if not a:
        return await c.answer("This account is no longer available.", show_alert=True)
    await c.answer()
    inc = ["Email", "Password", "Name", "Profile Link"]
    if a["has_mailpass"]:
        inc.append("Mail Pass")
    if a["has_2fa"]:
        inc.append("2FA Key")
    if a["has_backup"]:
        inc.append("Backup Codes")
    if a["photo_count"]:
        inc.append(f"{a['photo_count']} Photos")
    lines = [head("year", f"{a['year']} Account #{a['id']}"), "",
             row("money", "Price", f"<b>{inr(a['price'])}</b>"),
             row("year", "Age", a["year"]),
             row("key", "Includes", ", ".join(inc))]
    if a["note"]:
        lines += ["", bq(esc(a["note"]))]
    lines += [SEP, f"{E('shield')} {sc(f'{WARRANTY_DAYS} days support')}"]
    await show(bot, c.from_user.id, "\n".join(lines), kb(
        [btn(f"Buy • {inr(a['price'])}", "cart", callback_data=f"buy:{aid}")],
        [btn("Back", "back", callback_data=f"yr:{a['year']}:0")]), cur=c.message)


@user.callback_query(F.data.startswith("buy:"))
async def cb_buy(c: CallbackQuery, bot: Bot):
    aid = int(c.data.split(":")[1])
    a = q1("SELECT * FROM accounts WHERE id=? AND status='available'", aid)
    if not a:
        return await c.answer("This account is no longer available.", show_alert=True)
    await c.answer()
    u = get_user(c.from_user.id)
    if u["balance"] < a["price"]:
        text = "\n".join([
            head("warn", "Insufficient Balance"), "",
            row("money", "Price", inr(a["price"])),
            row("wallet", "Balance", inr(u["balance"])),
            row("pay", "Needed", f"<b>{inr(a['price'] - u['balance'])}</b>"),
        ])
        return await show(bot, u["user_id"], text, kb(
            [btn("Add Balance", "pay", callback_data="wallet")],
            [btn("Back", "back", callback_data=f"acc:{aid}")]), cur=c.message)
    text = "\n".join([
        head("cart", "Confirm Purchase"), "",
        row("year", "Account", f"{a['year']} • #{aid}"),
        row("money", "Price", inr(a["price"])),
        row("wallet", "Balance After", inr(u["balance"] - a["price"])),
    ])
    await show(bot, u["user_id"], text, kb(
        [btn("Confirm", "ok", callback_data=f"buyok:{aid}"),
         btn("Cancel", "no", callback_data=f"acc:{aid}")]), cur=c.message)


def purchase(uid, aid):
    with db() as con:
        a = con.execute("SELECT * FROM accounts WHERE id=?", (aid,)).fetchone()
        if not a or a["status"] != "available":
            return "gone", None, None
        got = con.execute("UPDATE accounts SET status='sold', sold_at=? WHERE id=? AND status='available'",
                          (now().isoformat(), aid)).rowcount
        paid = con.execute("UPDATE users SET balance=balance-? WHERE user_id=? AND balance>=?",
                           (a["price"], uid, a["price"])).rowcount
        if not got or not paid:
            con.rollback()
            return ("funds" if got and not paid else "gone"), None, None
        oid = con.execute("INSERT INTO orders(user_id, account_id, price, created_at) VALUES(?,?,?,?)",
                          (uid, aid, a["price"], now().isoformat())).lastrowid
        return "ok", oid, a


def undo_purchase(oid):
    with db() as con:
        o = con.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
        if not o:
            return
        con.execute("UPDATE accounts SET status='available', sold_at=NULL WHERE id=?", (o["account_id"],))
        con.execute("UPDATE users SET balance=balance+? WHERE user_id=?", (o["price"], o["user_id"]))
        con.execute("DELETE FROM orders WHERE id=?", (oid,))


async def send_account(bot, uid, a):
    ids = [a["detail_msg_id"]] + json.loads(a["photo_msg_ids"] or "[]")
    await bot.copy_messages(chat_id=uid, from_chat_id=CHANNEL_ID, message_ids=ids)


@user.callback_query(F.data.startswith("buyok:"))
async def cb_buyok(c: CallbackQuery, bot: Bot):
    uid, aid = c.from_user.id, int(c.data.split(":")[1])
    res, oid, a = purchase(uid, aid)
    if res == "gone":
        return await c.answer("Sorry, this account was just sold.", show_alert=True)
    if res == "funds":
        return await c.answer("Insufficient balance.", show_alert=True)
    await c.answer("Processing…")
    try:
        await send_account(bot, uid, a)
    except Exception:
        log.exception("delivery failed for account %s", aid)
        undo_purchase(oid)
        await notify_admins(bot, f"{E('warn')} Delivery FAILED for account #{aid} "
                                 f"(user {uid}). Check CHANNEL_ID / bot admin rights. Order was reverted.")
        return await show(bot, uid, f"{head('warn', 'Delivery Failed')}\n\n"
                                    f"{sc('You were not charged. Please contact support.')}",
                          kb(home_btn()), cur=c.message)
    text = "\n".join([
        head("ok", f"Order #{oid} Delivered"), "",
        row("year", "Account", f"{a['year']} • #{aid}"),
        row("money", "Paid", inr(a["price"])),
        SEP,
        f"{E('shield')} {sc(f'Problem? Report within {WARRANTY_DAYS} days')}",
        f"{E('warn')} {sc('Save the details above & secure the account now')}",
    ])
    await show(bot, uid, text, kb(
        [btn("Report Problem", "warn", callback_data=f"rep:{oid}")],
        [btn("My Orders", "orders", callback_data="orders:0")], home_btn()), new=True)


# ───────────────────────────── orders ───────────────────────────
@user.callback_query(F.data.startswith("orders:"))
async def cb_orders(c: CallbackQuery, bot: Bot):
    await c.answer()
    page = int(c.data.split(":")[1])
    uid = c.from_user.id
    total = q1("SELECT COUNT(*) c FROM orders WHERE user_id=?", uid)["c"]
    items = qa("""SELECT o.*, a.year FROM orders o JOIN accounts a ON a.id=o.account_id
                  WHERE o.user_id=? ORDER BY o.id DESC LIMIT ? OFFSET ?""", uid, PAGE, page * PAGE)
    rows = [[btn(f"#{o['id']} • {o['year']} • {inr(o['price'])} • {fmt(o['created_at'])}", "orders",
                 callback_data=f"ord:{o['id']}")] for o in items]
    nav = pager("orders", page, total)
    if nav:
        rows.append(nav)
    rows.append(home_btn())
    text = head("orders", "My Orders") + "\n\n" + (sc("Tap an order for details") if items else sc("No orders yet."))
    await show(bot, uid, text, kb(*rows), cur=c.message)


def in_warranty(o):
    return now() - datetime.fromisoformat(o["created_at"]) < timedelta(days=WARRANTY_DAYS)


@user.callback_query(F.data.startswith("ord:"))
async def cb_order(c: CallbackQuery, bot: Bot):
    oid = int(c.data.split(":")[1])
    o = q1("""SELECT o.*, a.year FROM orders o JOIN accounts a ON a.id=o.account_id
              WHERE o.id=? AND o.user_id=?""", oid, c.from_user.id)
    if not o:
        return await c.answer("Order not found.", show_alert=True)
    await c.answer()
    left = max(0, WARRANTY_DAYS * 86400 - (now() - datetime.fromisoformat(o["created_at"])).total_seconds())
    support = f"{int(left // 3600)}h left" if left else "Expired"
    text = "\n".join([
        head("orders", f"Order #{oid}"), "",
        row("year", "Account", f"{o['year']} • #{o['account_id']}"),
        row("money", "Paid", inr(o["price"])),
        row("clock", "Date", fmt(o["created_at"])),
        row("shield", "Support", support),
        row("info", "Status", sc(o["status"])),
    ])
    rows = [[btn("Resend Details", "refresh", callback_data=f"resend:{oid}")]]
    if o["status"] == "delivered" and in_warranty(o):
        rows.append([btn("Report Problem", "warn", callback_data=f"rep:{oid}")])
    rows.append([btn("Back", "back", callback_data="orders:0")])
    await show(bot, c.from_user.id, text, kb(*rows), cur=c.message)


@user.callback_query(F.data.startswith("resend:"))
async def cb_resend(c: CallbackQuery, bot: Bot):
    oid = int(c.data.split(":")[1])
    o = q1("SELECT * FROM orders WHERE id=? AND user_id=?", oid, c.from_user.id)
    if not o:
        return await c.answer("Order not found.", show_alert=True)
    a = q1("SELECT * FROM accounts WHERE id=?", o["account_id"])
    try:
        await send_account(bot, c.from_user.id, a)
    except Exception:
        return await c.answer("Could not send. Contact support.", show_alert=True)
    await c.answer("Sent!")
    await show(bot, c.from_user.id, f"{head('ok', 'Details Sent')}\n\n{sc('Check the messages above.')}",
               kb([btn("My Orders", "orders", callback_data="orders:0")], home_btn()), new=True)


@user.callback_query(F.data.startswith("rep:"))
async def cb_report(c: CallbackQuery, bot: Bot):
    oid = int(c.data.split(":")[1])
    o = q1("SELECT * FROM orders WHERE id=? AND user_id=?", oid, c.from_user.id)
    if not o:
        return await c.answer("Order not found.", show_alert=True)
    if not in_warranty(o):
        return await c.answer(f"The {WARRANTY_DAYS}-day support window has ended.", show_alert=True)
    if o["status"] == "problem":
        return await c.answer("Already reported. Support will contact you.", show_alert=True)
    ex("UPDATE orders SET status='problem' WHERE id=?", oid)
    u = get_user(c.from_user.id)
    await notify_admins(bot, "\n".join([
        head("warn", "Problem Reported"),
        row("orders", "Order", f"#{oid}"), row("cart", "Account", f"#{o['account_id']}"),
        row("user", "User", f"{esc(u['first_name'])} (<code>{u['user_id']}</code>) "
                            f"{'@' + esc(u['username']) if u['username'] else ''}"),
    ]), kb([btn("Open User", "user", callback_data=f"ad:u:{u['user_id']}")]))
    await c.answer("Reported! Support will contact you shortly.", show_alert=True)
    await go_home(bot, c.from_user.id, cur=c.message)


# ───────────────────────────── wallet ───────────────────────────
@user.callback_query(F.data == "wallet")
async def cb_wallet(c: CallbackQuery, bot: Bot):
    await c.answer()
    u = get_user(c.from_user.id)
    rows = [[btn(inr(a), "pay", callback_data=f"amt:{a}") for a in TOPUP_PRESETS[i:i + 2]]
            for i in range(0, len(TOPUP_PRESETS), 2)]
    rows.append([btn("Custom Amount", "edit", callback_data="amtc")])
    rows.append(home_btn())
    text = "\n".join([head("wallet", "Add Balance"), "",
                      row("wallet", "Balance", inr(u["balance"])),
                      row("pay", "Minimum", inr(MIN_TOPUP)), SEP,
                      sc("Choose an amount to pay via UPI")])
    await show(bot, u["user_id"], text, kb(*rows), cur=c.message)


def upi_link(amount, uid):
    return (f"upi://pay?pa={UPI_ID}&pn={quote(UPI_NAME)}"
            f"&am={amount}&cu=INR&tn={quote(f'Wallet {uid}')}")


def make_qr(data):
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=4)
    qr.add_data(data)
    qr.make(fit=True)
    buf = BytesIO()
    qr.make_image(fill_color="black", back_color="white").save(buf)
    return BufferedInputFile(buf.getvalue(), filename="upi_qr.png")


async def send_qr(bot, uid, amount, state, cur=None):
    await state.set_state(Topup.screenshot)
    await state.update_data(amount=amount)
    text = "\n".join([
        head("pay", "Pay via UPI"), "",
        row("money", "Amount", f"<b>{inr(amount)}</b>"),
        row("mail", "UPI ID", f"<code>{esc(UPI_ID)}</code>"), SEP,
        f"1️⃣ {sc('Scan the QR or pay to the UPI ID')}",
        f"2️⃣ {sc('Send the payment screenshot here')}",
    ])
    await show(bot, uid, text, kb([btn("Cancel", "no", callback_data="wallet")]),
               cur=cur, photo=make_qr(upi_link(amount, uid)))


@user.callback_query(F.data.startswith("amt:"))
async def cb_amt(c: CallbackQuery, state: FSMContext, bot: Bot):
    amount = int(c.data.split(":")[1])
    if not MIN_TOPUP <= amount <= MAX_TOPUP:
        return await c.answer("Invalid amount.", show_alert=True)
    await c.answer()
    await send_qr(bot, c.from_user.id, amount, state, cur=c.message)


@user.callback_query(F.data == "amtc")
async def cb_amtc(c: CallbackQuery, state: FSMContext, bot: Bot):
    await c.answer()
    await state.set_state(Topup.amount)
    await show(bot, c.from_user.id,
               f"{head('edit', 'Custom Amount')}\n\n{sc(f'Send amount in ₹ ({MIN_TOPUP} - {MAX_TOPUP})')}",
               kb([btn("Cancel", "no", callback_data="wallet")]), cur=c.message)


@user.message(Topup.amount, F.text)
async def msg_amount(m: Message, state: FSMContext, bot: Bot):
    await safe_delete(bot, m.chat.id, m.message_id)
    t = m.text.replace("₹", "").strip()
    if not t.isdigit() or not MIN_TOPUP <= int(t) <= MAX_TOPUP:
        return await show(bot, m.from_user.id,
                          f"{head('warn', 'Invalid Amount')}\n\n{sc(f'Send a number between {MIN_TOPUP} and {MAX_TOPUP}')}",
                          kb([btn("Cancel", "no", callback_data="wallet")]))
    await send_qr(bot, m.from_user.id, int(t), state)


@user.message(Topup.screenshot, F.photo)
async def msg_screenshot(m: Message, state: FSMContext, bot: Bot):
    uid = m.from_user.id
    data = await state.get_data()
    amount = data.get("amount")
    photo = m.photo[-1]
    await safe_delete(bot, m.chat.id, m.message_id)
    if not amount:
        return await go_home(bot, uid)
    pending = q1("SELECT COUNT(*) c FROM payments WHERE user_id=? AND status='pending'", uid)["c"]
    if pending >= MAX_PENDING_PAYMENTS:
        await state.clear()
        return await show(bot, uid, f"{head('warn', 'Too Many Pending')}\n\n"
                                    f"{sc('Wait for your earlier payments to be reviewed.')}",
                          kb(home_btn()))
    if q1("SELECT id FROM payments WHERE screenshot_uid=?", photo.file_unique_id):
        return await show(bot, uid, f"{head('warn', 'Duplicate Screenshot')}\n\n"
                                    f"{sc('This screenshot was already submitted. Send a new one.')}",
                          kb([btn("Cancel", "no", callback_data="wallet")]))
    with db() as con:
        pid = con.execute("""INSERT INTO payments(user_id, amount, screenshot_file_id, screenshot_uid, created_at)
                             VALUES(?,?,?,?,?)""",
                          (uid, amount, photo.file_id, photo.file_unique_id, now().isoformat())).lastrowid
    await state.clear()
    p = q1("SELECT * FROM payments WHERE id=?", pid)
    await notify_admins(bot, pay_caption(p, get_user(uid)), kb(
        [btn("Approve", "ok", callback_data=f"payok:{pid}"),
         btn("Reject", "no", callback_data=f"payno:{pid}")]), photo=photo.file_id)
    await show(bot, uid, "\n".join([
        head("ok", "Payment Submitted"), "",
        row("money", "Amount", inr(amount)), row("clock", "Status", sc("Pending review")), SEP,
        sc("You'll be notified once it is approved."),
    ]), kb(home_btn()))


@user.message(Topup.screenshot)
async def msg_screenshot_other(m: Message, bot: Bot):
    await safe_delete(bot, m.chat.id, m.message_id)


# ══════════════════════════════ ADMIN ═══════════════════════════
def pay_caption(p, u):
    return "\n".join([
        head("pay", f"Payment #{p['id']}"), "",
        row("user", "User", f"{esc(u['first_name'])} (<code>{u['user_id']}</code>)"),
        row("mail", "Username", f"@{esc(u['username'])}" if u["username"] else "—"),
        row("money", "Amount", f"<b>{inr(p['amount'])}</b>"),
        row("clock", "Date", fmt(p["created_at"])),
    ])


def admin_home_kb():
    return kb(
        [btn("Statistics", "stats", callback_data="ad:stats"),
         btn("Pending Payments", "pay", callback_data="ad:pend")],
        [btn("Add Account", "plus", callback_data="ad:add"),
         btn("Manage Accounts", "tools", callback_data="ad:accts")],
        [btn("Users", "users", callback_data="ad:users"),
         btn("Export CSV", "csv", callback_data="ad:csv")],
        home_btn())


async def show_admin(bot, uid, cur=None, banner=None, new=False):
    pend = q1("SELECT COUNT(*) c FROM payments WHERE status='pending'")["c"]
    prob = q1("SELECT COUNT(*) c FROM orders WHERE status='problem'")["c"]
    lines = ([bq(banner), ""] if banner else []) + [
        head("admin", "Admin Panel"), "",
        row("pay", "Pending Payments", pend),
        row("warn", "Reported Problems", prob), SEP,
        sc("Manage your store"),
    ]
    await show(bot, uid, "\n".join(lines), admin_home_kb(), cur=cur, new=new)


@admin.message(Command("admin"))
async def cmd_admin(m: Message, state: FSMContext, bot: Bot):
    await state.clear()
    await safe_delete(bot, m.chat.id, m.message_id)
    await show_admin(bot, m.from_user.id, new=True)


@admin.callback_query(F.data == "admin")
async def cb_admin(c: CallbackQuery, bot: Bot):
    await c.answer()
    await show_admin(bot, c.from_user.id, cur=c.message)


# ───────────────────────────── stats ────────────────────────────
@admin.callback_query(F.data == "ad:stats")
async def ad_stats(c: CallbackQuery, bot: Bot):
    await c.answer()
    today = now().replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    g = lambda sql, *a: q1(sql, *a)[0]
    lines = [
        head("stats", "Statistics"), "",
        row("users", "Users", f"{g('SELECT COUNT(*) FROM users')} "
                               f"({g('SELECT COUNT(*) FROM users WHERE banned=1')} banned)"),
        row("wallet", "User Balances", inr(g("SELECT COALESCE(SUM(balance),0) FROM users"))),
        SEP,
        row("cart", "Available", g("SELECT COUNT(*) FROM accounts WHERE status='available'")),
        row("hide", "Hidden", g("SELECT COUNT(*) FROM accounts WHERE status='hidden'")),
        row("ok", "Sold", g("SELECT COUNT(*) FROM accounts WHERE status='sold'")),
        SEP,
        row("orders", "Orders", g("SELECT COUNT(*) FROM orders")),
        row("money", "Revenue", inr(g("SELECT COALESCE(SUM(price),0) FROM orders"))),
        row("money", "Today", inr(g("SELECT COALESCE(SUM(price),0) FROM orders WHERE created_at>=?", today))),
        row("pay", "Deposits", inr(g("SELECT COALESCE(SUM(amount),0) FROM payments WHERE status='approved'"))),
        row("clock", "Pending", g("SELECT COUNT(*) FROM payments WHERE status='pending'")),
        row("warn", "Problems", g("SELECT COUNT(*) FROM orders WHERE status='problem'")),
    ]
    stock = qa("SELECT year, COUNT(*) c FROM accounts WHERE status='available' GROUP BY year ORDER BY year")
    if stock:
        lines += [SEP, row("year", "Stock", " • ".join(f"{s['year']}: {s['c']}" for s in stock))]
    await show(bot, c.from_user.id, "\n".join(lines),
               kb([btn("Refresh", "refresh", callback_data="ad:stats")],
                  [btn("Back", "back", callback_data="admin")]), cur=c.message)


# ──────────────────────── pending payments ──────────────────────
@admin.callback_query(F.data == "ad:pend")
async def ad_pending(c: CallbackQuery, bot: Bot):
    await c.answer()
    items = qa("SELECT * FROM payments WHERE status='pending' ORDER BY id LIMIT 20")
    rows = [[btn(f"#{p['id']} • {inr(p['amount'])} • {p['user_id']}", "pay", callback_data=f"ad:pay:{p['id']}")]
            for p in items]
    rows.append([btn("Back", "back", callback_data="admin")])
    text = head("pay", "Pending Payments") + "\n\n" + (sc("Tap one to review") if items else sc("Nothing pending 🎉"))
    await show(bot, c.from_user.id, text, kb(*rows), cur=c.message)


@admin.callback_query(F.data.startswith("ad:pay:"))
async def ad_pay_view(c: CallbackQuery, bot: Bot):
    p = q1("SELECT * FROM payments WHERE id=?", int(c.data.split(":")[2]))
    if not p or p["status"] != "pending":
        return await c.answer("Already reviewed.", show_alert=True)
    await c.answer()
    await show(bot, c.from_user.id, pay_caption(p, get_user(p["user_id"])), kb(
        [btn("Approve", "ok", callback_data=f"payok:{p['id']}"),
         btn("Reject", "no", callback_data=f"payno:{p['id']}")],
        [btn("Back", "back", callback_data="ad:pend")]), cur=c.message, photo=p["screenshot_file_id"])


async def review_payment(c: CallbackQuery, bot: Bot, approve: bool):
    pid = int(c.data.split(":")[1])
    status = "approved" if approve else "rejected"
    with db() as con:
        p = con.execute("SELECT * FROM payments WHERE id=?", (pid,)).fetchone()
        done = 0
        if p:
            done = con.execute("UPDATE payments SET status=?, reviewed_at=? WHERE id=? AND status='pending'",
                               (status, now().isoformat(), pid)).rowcount
            if done and approve:
                con.execute("UPDATE users SET balance=balance+? WHERE user_id=?", (p["amount"], p["user_id"]))
    if not done:
        return await c.answer("Already reviewed!", show_alert=True)
    if approve:
        await notify_user(bot, p["user_id"], f"{E('ok')} {sc('Payment approved!')} {inr(p['amount'])} "
                                              f"{sc('added to your wallet.')}")
    else:
        await notify_user(bot, p["user_id"], f"{E('no')} {sc('Payment rejected. Contact support.')}")
    try:
        await c.message.edit_caption(
            caption=(c.message.html_text or "") + f"\n\n{'✅ Approved' if approve else '❌ Rejected'} "
                                                  f"by {esc(c.from_user.first_name)}",
            reply_markup=kb([btn("Pending", "pay", callback_data="ad:pend"),
                             btn("Admin", "admin", callback_data="admin")]))
    except Exception:
        pass
    await c.answer("Done!")


@admin.callback_query(F.data.startswith("payok:"))
async def pay_approve(c: CallbackQuery, bot: Bot):
    await review_payment(c, bot, True)


@admin.callback_query(F.data.startswith("payno:"))
async def pay_reject(c: CallbackQuery, bot: Bot):
    await review_payment(c, bot, False)


# ───────────────────────────── CSV ──────────────────────────────
def csv_file(name, sql):
    with db() as con:
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description]
        rows = [tuple(r) for r in cur.fetchall()]
    buf = StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    w.writerows(rows)
    return BufferedInputFile(buf.getvalue().encode("utf-8-sig"), filename=name)


@admin.callback_query(F.data == "ad:csv")
async def ad_csv(c: CallbackQuery, bot: Bot):
    await c.answer("Exporting…")
    files = [
        csv_file("users.csv", "SELECT user_id, username, first_name, balance, banned, joined_at, last_seen FROM users"),
        csv_file("payments.csv", "SELECT id, user_id, amount, status, created_at, reviewed_at FROM payments"),
        csv_file("orders.csv", "SELECT id, user_id, account_id, price, status, created_at FROM orders"),
        csv_file("accounts.csv", "SELECT id, year, price, status, has_mailpass, has_2fa, has_backup, photo_count, created_at, sold_at FROM accounts"),
    ]
    for f in files:
        await bot.send_document(c.from_user.id, f)
    await show_admin(bot, c.from_user.id, banner=f"{E('csv')} {sc('Export complete')}", new=True)


# ───────────────────────────── users ────────────────────────────
@admin.callback_query(F.data == "ad:users")
async def ad_users(c: CallbackQuery, bot: Bot):
    await c.answer()
    recent = qa("SELECT * FROM users ORDER BY joined_at DESC LIMIT 8")
    rows = [[btn("Lookup User", "eye", callback_data="ad:lookup")]]
    rows += [[btn(f"{(u['first_name'] or 'User')[:14]} • {u['user_id']}", "user", callback_data=f"ad:u:{u['user_id']}")]
             for u in recent]
    rows.append([btn("Back", "back", callback_data="admin")])
    await show(bot, c.from_user.id, f"{head('users', 'Users')}\n\n{sc('Recent users')}", kb(*rows), cur=c.message)


@admin.callback_query(F.data == "ad:lookup")
async def ad_lookup(c: CallbackQuery, state: FSMContext, bot: Bot):
    await c.answer()
    await state.set_state(AdminS.lookup)
    await show(bot, c.from_user.id, f"{head('eye', 'Lookup User')}\n\n{sc('Send user ID or @username')}",
               kb([btn("Cancel", "no", callback_data="ad:users")]), cur=c.message)


@admin.message(AdminS.lookup, F.text)
async def msg_lookup(m: Message, state: FSMContext, bot: Bot):
    await safe_delete(bot, m.chat.id, m.message_id)
    t = m.text.strip()
    u = (get_user(int(t)) if t.isdigit()
         else q1("SELECT * FROM users WHERE LOWER(username)=?", t.lstrip("@").lower()))
    if not u:
        return await show(bot, m.from_user.id, f"{head('warn', 'Not Found')}\n\n{sc('Try again or cancel.')}",
                          kb([btn("Cancel", "no", callback_data="ad:users")]))
    await state.clear()
    await show_user_admin(bot, m.from_user.id, u["user_id"])


async def show_user_admin(bot, admin_id, target, cur=None, banner=None):
    u = get_user(target)
    n, spent = user_stats(target)
    pend = q1("SELECT COUNT(*) c FROM payments WHERE user_id=? AND status='pending'", target)["c"]
    lines = ([bq(banner), ""] if banner else []) + [
        head("user", "User Profile"), "",
        row("id", "ID", f"<code>{u['user_id']}</code>"),
        row("user", "Name", esc(u["first_name"])),
        row("mail", "Username", f"@{esc(u['username'])}" if u["username"] else "—"),
        row("wallet", "Balance", inr(u["balance"])),
        row("orders", "Orders", f"{n} • {inr(spent)}"),
        row("pay", "Pending Pay", pend),
        row("ban", "Banned", "Yes" if u["banned"] else "No"),
        row("clock", "Joined", fmt(u["joined_at"])),
    ]
    ban_btn = (btn("Unban", "ok", callback_data=f"ad:unban:{target}") if u["banned"]
               else btn("Ban", "ban", callback_data=f"ad:ban:{target}"))
    rows = [[btn("Add Balance", "plus", callback_data=f"ad:bal:{target}:add"),
             btn("Deduct", "minus", callback_data=f"ad:bal:{target}:sub")]]
    if target not in ADMIN_IDS:
        rows.append([ban_btn])
    rows.append([btn("Back", "back", callback_data="ad:users")])
    await show(bot, admin_id, "\n".join(lines), kb(*rows), cur=cur)


@admin.callback_query(F.data.regexp(r"^ad:u:\d+$"))
async def ad_user_view(c: CallbackQuery, bot: Bot):
    await c.answer()
    await show_user_admin(bot, c.from_user.id, int(c.data.split(":")[2]), cur=c.message)


@admin.callback_query(F.data.regexp(r"^ad:(ban|unban):\d+$"))
async def ad_ban(c: CallbackQuery, bot: Bot):
    _, act, uid = c.data.split(":")
    uid = int(uid)
    if uid in ADMIN_IDS:
        return await c.answer("Cannot ban an admin.", show_alert=True)
    ex("UPDATE users SET banned=? WHERE user_id=?", 1 if act == "ban" else 0, uid)
    await c.answer("Banned" if act == "ban" else "Unbanned")
    await show_user_admin(bot, c.from_user.id, uid, cur=c.message)


@admin.callback_query(F.data.regexp(r"^ad:bal:\d+:(add|sub)$"))
async def ad_bal(c: CallbackQuery, state: FSMContext, bot: Bot):
    await c.answer()
    _, _, uid, mode = c.data.split(":")
    await state.set_state(AdminS.adjust)
    await state.update_data(uid=int(uid), mode=mode)
    await show(bot, c.from_user.id,
               f"{head('wallet', 'Add Balance' if mode == 'add' else 'Deduct Balance')}\n\n{sc('Send the amount in ₹')}",
               kb([btn("Cancel", "no", callback_data=f"ad:u:{uid}")]), cur=c.message)


@admin.message(AdminS.adjust, F.text)
async def msg_adjust(m: Message, state: FSMContext, bot: Bot):
    await safe_delete(bot, m.chat.id, m.message_id)
    d = await state.get_data()
    t = m.text.strip().replace("₹", "")
    if not t.isdigit() or int(t) <= 0:
        return await show(bot, m.from_user.id, f"{head('warn', 'Invalid')}\n\n{sc('Send a positive number.')}",
                          kb([btn("Cancel", "no", callback_data=f"ad:u:{d['uid']}")]))
    amt = int(t) if d["mode"] == "add" else -int(t)
    ex("UPDATE users SET balance=MAX(0, balance+?) WHERE user_id=?", amt, d["uid"])
    await state.clear()
    if amt > 0:
        await notify_user(bot, d["uid"], f"{E('wallet')} {inr(amt)} {sc('added to your wallet by admin.')}")
    await show_user_admin(bot, m.from_user.id, d["uid"],
                          banner=f"{E('ok')} {sc('Balance updated')}")


# ───────────────────── add account (FSM) ────────────────────────
ADD_STEPS = [  # (key, label, optional)
    ("year", "Account year (e.g. 2012)", False),
    ("price", "Price in ₹", False),
    ("name", "Profile name", False),
    ("email", "Email", False),
    ("email_pass", "Email password", True),
    ("password", "Facebook password", False),
    ("twofa", "2FA secret key", True),
    ("backup", "Backup codes", True),
    ("link", "Profile link", False),
    ("note", "Public note shown to buyers", True),
]


async def add_ask(bot, uid, state, err=None, cur=None):
    i = (await state.get_data())["i"]
    _, label, opt = ADD_STEPS[i]
    lines = ([f"{E('warn')} <i>{esc(err)}</i>", ""] if err else []) + [
        head("plus", f"Add Account • {i + 1}/{len(ADD_STEPS)}"), "",
        f"{E('bolt')} {sc('Send')} <b>{sc(label)}</b>" + (f" <i>({sc('optional')})</i>" if opt else ""),
    ]
    rows = ([[btn("Skip", "next", callback_data="ad:skip")]] if opt else [])
    rows.append([btn("Cancel", "no", callback_data="admin")])
    await show(bot, uid, "\n".join(lines), kb(*rows), cur=cur)


@admin.callback_query(F.data == "ad:add")
async def ad_add(c: CallbackQuery, state: FSMContext, bot: Bot):
    await c.answer()
    await state.set_state(AddAcc.step)
    await state.set_data({"i": 0, "photos": []})
    await add_ask(bot, c.from_user.id, state, cur=c.message)


async def add_advance(bot, uid, state, val):
    d = await state.get_data()
    i = d["i"]
    await state.update_data(**{ADD_STEPS[i][0]: val, "i": i + 1})
    if i + 1 >= len(ADD_STEPS):
        await state.set_state(AddAcc.photos)
        await photos_prompt(bot, uid, state)
    else:
        await add_ask(bot, uid, state)


@admin.message(AddAcc.step, F.text)
async def add_step(m: Message, state: FSMContext, bot: Bot):
    await safe_delete(bot, m.chat.id, m.message_id)
    i = (await state.get_data())["i"]
    key, val = ADD_STEPS[i][0], m.text.strip()
    if key == "year" and not re.fullmatch(r"20\d\d", val):
        return await add_ask(bot, m.from_user.id, state, err="Enter a valid year like 2012")
    if key == "price" and not (val.isdigit() and int(val) > 0):
        return await add_ask(bot, m.from_user.id, state, err="Enter a valid price")
    await add_advance(bot, m.from_user.id, state, val)


@admin.callback_query(F.data == "ad:skip")
async def add_skip(c: CallbackQuery, state: FSMContext, bot: Bot):
    if await state.get_state() != AddAcc.step.state:
        return await c.answer()
    i = (await state.get_data())["i"]
    if not ADD_STEPS[i][2]:
        return await c.answer("Required field.", show_alert=True)
    await c.answer()
    await add_advance(bot, c.from_user.id, state, None)


async def photos_prompt(bot, uid, state, cur=None):
    n = len((await state.get_data())["photos"])
    text = "\n".join([head("photo", "Account Photos"), "",
                      f"{E('bolt')} {sc('Send photos one by one (optional)')}",
                      row("photo", "Added", f"{n}/{MAX_PHOTOS}")])
    await show(bot, uid, text, kb([btn("Done", "ok", callback_data="ad:photosdone")],
                                  [btn("Cancel", "no", callback_data="admin")]), cur=cur)


@admin.message(AddAcc.photos, F.photo)
async def add_photo(m: Message, state: FSMContext, bot: Bot):
    await safe_delete(bot, m.chat.id, m.message_id)
    d = await state.get_data()
    if len(d["photos"]) < MAX_PHOTOS:
        await state.update_data(photos=d["photos"] + [m.photo[-1].file_id])
    await photos_prompt(bot, m.from_user.id, state)


@admin.message(AddAcc.photos)
async def add_photo_other(m: Message, bot: Bot):
    await safe_delete(bot, m.chat.id, m.message_id)


def line(emoji, label, val):
    return f"{E(emoji)} <b>{sc(label)}</b> ➛ <code>{esc(val)}</code>" if val else None


def account_text(aid, d):
    parts = [
        f"{E('title')} <b>{sc('Facebook Account')}</b> • #{aid}",
        f"{E('year')} <b>{sc('Year')}</b> ➛ {d['year']}", "",
        line("user", "Name", d["name"]),
        line("mail", "Email", d["email"]),
        line("key", "Mail Pass", d.get("email_pass")),
        line("lock", "Password", d["password"]),
        line("shield", "2FA Key", d.get("twofa")),
    ]
    if d.get("backup"):
        parts.append(f"{E('key')} <b>{sc('Backup Codes')}</b>\n<pre>{esc(d['backup'])}</pre>")
    parts.append(f"{E('link')} <b>{sc('Profile')}</b> ➛ {esc(d['link'])}")
    parts += ["", SEP, f"{E('warn')} {sc(f'Secure the account now. Support: {WARRANTY_DAYS} days.')}"]
    return "\n".join(p for p in parts if p is not None)


@admin.callback_query(F.data == "ad:photosdone")
async def add_preview(c: CallbackQuery, state: FSMContext, bot: Bot):
    if await state.get_state() != AddAcc.photos.state:
        return await c.answer()
    await c.answer()
    d = await state.get_data()
    text = "\n".join([
        head("eye", "Preview"), "",
        row("year", "Year", d["year"]), row("money", "Price", inr(d["price"])),
        row("user", "Name", esc(d["name"])), row("mail", "Email", esc(d["email"])),
        row("key", "Mail Pass", "✓" if d.get("email_pass") else "—"),
        row("shield", "2FA", "✓" if d.get("twofa") else "—"),
        row("key", "Backup", "✓" if d.get("backup") else "—"),
        row("photo", "Photos", len(d["photos"])),
        row("pin", "Note", esc(d.get("note"))),
    ])
    await show(bot, c.from_user.id, text, kb(
        [btn("Save & List", "ok", callback_data="ad:save")],
        [btn("Cancel", "no", callback_data="admin")]), cur=c.message)


@admin.callback_query(F.data == "ad:save")
async def add_save(c: CallbackQuery, state: FSMContext, bot: Bot):
    d = await state.get_data()
    if not d or "link" not in d:
        return await c.answer("Session expired.", show_alert=True)
    await c.answer("Saving…")
    with db() as con:
        aid = con.execute("""INSERT INTO accounts(year, price, note, has_mailpass, has_2fa, has_backup,
                             photo_count, status, created_at) VALUES(?,?,?,?,?,?,?,'hidden',?)""",
                          (int(d["year"]), int(d["price"]), d.get("note"), int(bool(d.get("email_pass"))),
                           int(bool(d.get("twofa"))), int(bool(d.get("backup"))), len(d["photos"]),
                           now().isoformat())).lastrowid
    try:
        m = await bot.send_message(CHANNEL_ID, account_text(aid, d))
        photo_ids = []
        for i in range(0, len(d["photos"]), 10):
            chunk = d["photos"][i:i + 10]
            if len(chunk) == 1:
                photo_ids.append((await bot.send_photo(CHANNEL_ID, chunk[0])).message_id)
            else:
                msgs = await bot.send_media_group(CHANNEL_ID, [InputMediaPhoto(media=f) for f in chunk])
                photo_ids += [x.message_id for x in msgs]
    except Exception as e:
        log.exception("channel save failed")
        ex("DELETE FROM accounts WHERE id=?", aid)
        await state.clear()
        return await show(bot, c.from_user.id,
                          f"{head('warn', 'Save Failed')}\n\n{sc('Check CHANNEL_ID and that the bot is admin of the channel.')}\n"
                          f"<code>{esc(e)}</code>", kb([btn("Back", "back", callback_data="admin")]), cur=c.message)
    ex("UPDATE accounts SET detail_msg_id=?, photo_msg_ids=?, status='available' WHERE id=?",
       m.message_id, json.dumps(photo_ids), aid)
    await state.clear()
    await show(bot, c.from_user.id, f"{head('ok', 'Account Listed')}\n\n"
                                    f"{row('year', 'Year', d['year'])}\n{row('money', 'Price', inr(d['price']))}\n"
                                    f"{row('id', 'ID', f'#{aid}')}",
               kb([btn("Add Another", "plus", callback_data="ad:add")],
                  [btn("Admin", "admin", callback_data="admin")]), cur=c.message)


# ───────────────────── manage accounts ──────────────────────────
STATUS_EMOJI = {"available": "ok", "hidden": "hide", "sold": "wallet"}


@admin.callback_query(F.data == "ad:accts")
async def ad_accts(c: CallbackQuery, bot: Bot):
    await c.answer()
    ys = qa("""SELECT year, COUNT(*) t, SUM(status='available') a FROM accounts
               GROUP BY year ORDER BY year""")
    rows = [[btn(f"{y['year']} • {y['a']} live / {y['t']} total", "year", callback_data=f"ad:yr:{y['year']}:0")]
            for y in ys]
    rows += [[btn("Add Account", "plus", callback_data="ad:add")], [btn("Back", "back", callback_data="admin")]]
    await show(bot, c.from_user.id, f"{head('tools', 'Manage Accounts')}\n\n"
                                    f"{sc('Pick a year') if ys else sc('No accounts yet.')}",
               kb(*rows), cur=c.message)


@admin.callback_query(F.data.startswith("ad:yr:"))
async def ad_year(c: CallbackQuery, bot: Bot):
    await c.answer()
    _, _, year, page = c.data.split(":")
    year, page = int(year), int(page)
    total = q1("SELECT COUNT(*) c FROM accounts WHERE year=?", year)["c"]
    items = qa("SELECT * FROM accounts WHERE year=? ORDER BY id DESC LIMIT ? OFFSET ?", year, PAGE, page * PAGE)
    rows = [[btn(f"#{a['id']} • {inr(a['price'])} • {a['status']}", STATUS_EMOJI[a["status"]],
                 callback_data=f"ad:acc:{a['id']}")] for a in items]
    nav = pager(f"ad:yr:{year}", page, total)
    if nav:
        rows.append(nav)
    rows.append([btn("Back", "back", callback_data="ad:accts")])
    await show(bot, c.from_user.id, head("year", f"{year} Accounts"), kb(*rows), cur=c.message)


async def show_acc_admin(bot, uid, aid, cur=None, new=False):
    a = q1("SELECT * FROM accounts WHERE id=?", aid)
    if not a:
        return await show(bot, uid, sc("Account not found."), kb([btn("Back", "back", callback_data="ad:accts")]), cur=cur)
    text = "\n".join([
        head("year", f"Account #{aid}"), "",
        row("year", "Year", a["year"]), row("money", "Price", inr(a["price"])),
        row(STATUS_EMOJI[a["status"]], "Status", sc(a["status"])),
        row("photo", "Photos", a["photo_count"]), row("pin", "Note", esc(a["note"])),
    ])
    rows = [[btn("View Details", "eye", callback_data=f"ad:view:{aid}")]]
    if a["status"] != "sold":
        rows.append([btn("Unhide" if a["status"] == "hidden" else "Hide",
                         "hide", callback_data=f"ad:tog:{aid}"),
                     btn("Set Price", "edit", callback_data=f"ad:price:{aid}")])
        rows.append([btn("Delete", "trash", callback_data=f"ad:delq:{aid}")])
    rows.append([btn("Back", "back", callback_data=f"ad:yr:{a['year']}:0")])
    await show(bot, uid, text, kb(*rows), cur=cur, new=new)


@admin.callback_query(F.data.regexp(r"^ad:acc:\d+$"))
async def ad_acc(c: CallbackQuery, bot: Bot):
    await c.answer()
    await show_acc_admin(bot, c.from_user.id, int(c.data.split(":")[2]), cur=c.message)


@admin.callback_query(F.data.startswith("ad:view:"))
async def ad_view(c: CallbackQuery, bot: Bot):
    aid = int(c.data.split(":")[2])
    a = q1("SELECT * FROM accounts WHERE id=?", aid)
    try:
        await send_account(bot, c.from_user.id, a)
    except Exception:
        return await c.answer("Could not copy from channel.", show_alert=True)
    await c.answer()
    await show_acc_admin(bot, c.from_user.id, aid, new=True)  # panel below the details


@admin.callback_query(F.data.startswith("ad:tog:"))
async def ad_toggle(c: CallbackQuery, bot: Bot):
    aid = int(c.data.split(":")[2])
    ex("""UPDATE accounts SET status=CASE status WHEN 'available' THEN 'hidden' ELSE 'available' END
          WHERE id=? AND status!='sold'""", aid)
    await c.answer("Updated")
    await show_acc_admin(bot, c.from_user.id, aid, cur=c.message)


@admin.callback_query(F.data.startswith("ad:price:"))
async def ad_price(c: CallbackQuery, state: FSMContext, bot: Bot):
    await c.answer()
    aid = int(c.data.split(":")[2])
    await state.set_state(AdminS.price)
    await state.update_data(aid=aid)
    await show(bot, c.from_user.id, f"{head('edit', f'New Price • #{aid}')}\n\n{sc('Send the new price in ₹')}",
               kb([btn("Cancel", "no", callback_data=f"ad:acc:{aid}")]), cur=c.message)


@admin.message(AdminS.price, F.text)
async def msg_price(m: Message, state: FSMContext, bot: Bot):
    await safe_delete(bot, m.chat.id, m.message_id)
    aid = (await state.get_data())["aid"]
    t = m.text.strip().replace("₹", "")
    if not t.isdigit() or int(t) <= 0:
        return await show(bot, m.from_user.id, f"{head('warn', 'Invalid')}\n\n{sc('Send a positive number.')}",
                          kb([btn("Cancel", "no", callback_data=f"ad:acc:{aid}")]))
    ex("UPDATE accounts SET price=? WHERE id=? AND status!='sold'", int(t), aid)
    await state.clear()
    await show_acc_admin(bot, m.from_user.id, aid)


@admin.callback_query(F.data.startswith("ad:delq:"))
async def ad_delq(c: CallbackQuery, bot: Bot):
    await c.answer()
    aid = int(c.data.split(":")[2])
    await show(bot, c.from_user.id, f"{head('warn', f'Delete #{aid}?')}\n\n{sc('This also removes it from the channel.')}",
               kb([btn("Yes, Delete", "trash", callback_data=f"ad:del:{aid}"),
                   btn("No", "no", callback_data=f"ad:acc:{aid}")]), cur=c.message)


@admin.callback_query(F.data.startswith("ad:del:"))
async def ad_del(c: CallbackQuery, bot: Bot):
    aid = int(c.data.split(":")[2])
    a = q1("SELECT * FROM accounts WHERE id=? AND status!='sold'", aid)
    if not a:
        return await c.answer("Not found or already sold.", show_alert=True)
    ids = ([a["detail_msg_id"]] if a["detail_msg_id"] else []) + json.loads(a["photo_msg_ids"] or "[]")
    try:
        if ids:
            await bot.delete_messages(CHANNEL_ID, ids)
    except Exception:
        log.warning("could not delete channel messages for #%s", aid)
    ex("DELETE FROM accounts WHERE id=?", aid)
    await c.answer("Deleted")
    await show(bot, c.from_user.id, f"{head('ok', 'Deleted')}", kb([btn("Back", "back", callback_data="ad:accts")]),
               cur=c.message)


# ═════════════════════ catch-all: keep chat clean ═══════════════
@user.message()
async def junk(m: Message, bot: Bot):
    await safe_delete(bot, m.chat.id, m.message_id)


# ═══════════════════════════════ MAIN ═══════════════════════════
async def main():
    logging.basicConfig(level=logging.INFO)
    if not BOT_TOKEN or not OWNER_ID or not CHANNEL_ID:
        raise SystemExit("Set BOT_TOKEN, OWNER_ID and CHANNEL_ID in .env")
    init_db()
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(
        parse_mode=ParseMode.HTML, link_preview_is_disabled=True))
    dp = Dispatcher(storage=MemoryStorage())
    dp.message.outer_middleware(UserMiddleware())
    dp.callback_query.outer_middleware(UserMiddleware())
    dp.include_router(admin)
    dp.include_router(user)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
