"""Bot #2 — personal numbers list bot (owner only).

He keeps his own list of numbers here and looks them up. The bot does NOT
connect to any number-source website: no auto-fetching, no reading other
sites' inboxes. Numbers come only from what he pastes or uploads himself.

No paid suppliers, no panels, no selling, no public OTP channel.
"""
import os, json, re, logging, random
from telegram import Update, InlineKeyboardButton as B, InlineKeyboardMarkup as M
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, MessageHandler, filters, ContextTypes,
)


def load_env(path=".env"):
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


load_env()
E = os.environ
TOKEN = E.get("BOT_TOKEN", "")
OWNER = int(E.get("ADMIN_ID", "0") or 0)
MYFILE = E.get("MYNUMBERS2_FILE", "mynumbers2.json")

logging.basicConfig(level=logging.WARNING)
log = logging.getLogger("bot2")

NOTE = ("البوت ده بيدير قايمة أرقامك انت بس. مفيش أي موقع خارجي متوصل بيه، "
        "فالبوت مايقراش رسايل الأرقام: بتفتح الرسايل من مكانها انت.")

STATE = {}


def load_mine():
    try:
        raw = json.load(open(MYFILE, encoding="utf-8"))
    except Exception:
        return []
    out = []
    for x in raw:
        if isinstance(x, dict):
            out.append({"n": x.get("n", ""), "note": x.get("note", "")})
        else:
            out.append({"n": str(x), "note": ""})
    return [x for x in out if x["n"]]


def save_mine(lst):
    try:
        json.dump(lst, open(MYFILE, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception:
        log.exception("save failed")


# ---------------------------------------------------------------- keyboards
def menu():
    return M([[B("📋 قايمي", callback_data="mine"), B("➕ ضيف أرقام", callback_data="add")],
              [B("🎲 رقم عشوائي", callback_data="rand"), B("ℹ️ إزاي البوت شغال", callback_data="help")]])


def card_menu(i):
    return M([[B("🗑 شيله", callback_data=f"md:{i}"), B("📝 ملاحظة", callback_data=f"mn:{i}")],
              [B("🎲 رقم تاني", callback_data="rand"), B("🏠 القائمة", callback_data="home")]])


def number_card(i, lst):
    it = lst[i]
    txt = f"📱 {it['n']}"
    if it.get("note"):
        txt += f"\n📝 {it['note']}"
    return txt + f"\n\n{NOTE}"


# ---------------------------------------------------------------- handlers
async def start(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if u.effective_user.id != OWNER:
        log.warning("blocked user %s", u.effective_user.id)
        return await u.message.reply_text("البوت ده خاص.")
    await u.message.reply_text("أهلاً 👋 ده بوتك التاني، لقايمة أرقامك.", reply_markup=menu())
    await u.message.reply_text(NOTE)


async def myid(u: Update, c: ContextTypes.DEFAULT_TYPE):
    await u.message.reply_text(f"رقمك: {u.effective_user.id}")


async def on_cb(u: Update, c: ContextTypes.DEFAULT_TYPE):
    q = u.callback_query
    await q.answer()
    if q.from_user.id != OWNER:
        return
    d = q.data or ""

    if d == "home":
        return await q.message.reply_text("القائمة:", reply_markup=menu())

    if d == "help":
        return await q.message.reply_text(
            "1) ➕ ضيف أرقام: ابعت الأرقام (رقم في كل سطر) أو ملف txt، وبتتخزن ليك انت بس.\n"
            "2) 📋 قايمي: اضغط على أي رقم تشوفه، وتقدر تضيف عليه ملاحظة أو تشيله.\n"
            "3) 🎲 رقم عشوائي: يختارلك رقم من القايمة.\n\n"
            "البوت مش متوصل بأي موقع أرقام، فمش بيقرا رسايل. القايمة بتتمسح لو الاستضافة عملت restart، "
            "فخلي نسخة عندك.",
            reply_markup=menu())

    if d == "add":
        STATE["adding"] = True
        return await q.message.reply_text(
            "ابعت الأرقام (رقم في كل سطر) كرسالة أو ملف txt، وبتتخزن ليك بس.")

    if d == "mine":
        lst = load_mine()
        if not lst:
            return await q.message.reply_text("قايمتك فاضية. اضغط ➕ ضيف أرقام وابعت أرقامك.", reply_markup=menu())
        rows = [[B(x["n"], callback_data=f"m:{i}")] for i, x in enumerate(lst[:40])]
        rows.append([B("🗑 امسح الكل", callback_data="mclr"), B("🏠 القائمة", callback_data="home")])
        return await q.message.reply_text(f"قايمتك ({len(lst)} رقم):", reply_markup=M(rows))

    if d == "mclr":
        save_mine([])
        return await q.message.reply_text("اتمسحت.", reply_markup=menu())

    if d.startswith("m:"):
        lst = load_mine()
        try:
            i = int(d[2:])
        except Exception:
            i = -1
        if i < 0 or i >= len(lst):
            return await q.message.reply_text("الرقم مش موجود.", reply_markup=menu())
        return await q.message.reply_text(number_card(i, lst), reply_markup=card_menu(i))

    if d.startswith("md:"):
        lst = load_mine()
        try:
            i = int(d[3:])
        except Exception:
            i = -1
        if 0 <= i < len(lst):
            lst.pop(i)
            save_mine(lst)
        return await q.message.reply_text("اتشال.", reply_markup=menu())

    if d.startswith("mn:"):
        try:
            STATE["note_i"] = int(d[3:])
        except Exception:
            return
        STATE["adding"] = False
        return await q.message.reply_text("ابعت الملاحظة اللي تحبها على الرقم ده (أو كلمة 'مسح' تشيلها).")

    if d == "rand":
        lst = load_mine()
        if not lst:
            return await q.message.reply_text("قايمتك فاضية. اضغط ➕ ضيف أرقام.", reply_markup=menu())
        i = random.randrange(len(lst))
        return await q.message.reply_text(number_card(i, lst), reply_markup=card_menu(i))


async def on_msg(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if u.effective_user.id != OWNER:
        return
    m = u.message

    if STATE.get("note_i") is not None:
        i = STATE.pop("note_i")
        lst = load_mine()
        if 0 <= i < len(lst):
            txt = (m.text or "").strip()
            lst[i]["note"] = "" if txt in ("مسح", "-", "0") else txt[:200]
            save_mine(lst)
            return await m.reply_text(number_card(i, lst), reply_markup=card_menu(i))
        return await m.reply_text("الرقم مش موجود.", reply_markup=menu())

    if not STATE.get("adding"):
        return

    text = m.text or ""
    if m.document:
        if m.document.file_size and m.document.file_size > 200000:
            return await m.reply_text("الملف كبير.")
        f = await m.document.get_file()
        text = bytes(await f.download_as_bytearray()).decode("utf-8", "ignore")
    found = []
    for line in re.split(r'[\n,;،]+|\s+(?=\+)', text):
        t = re.sub(r"[^\d+]", "", line)
        if 7 <= len(t.lstrip("+")) <= 15:
            found.append(t if t.startswith("+") else "+" + t)
    if not found:
        return await m.reply_text("ماقدرتش ألاقي أرقام. ابعت رقم في كل سطر.")
    lst = load_mine()
    have = {x["n"] for x in lst}
    new = [{"n": x, "note": ""} for x in dict.fromkeys(found) if x not in have]
    save_mine(lst + new)
    STATE["adding"] = False
    await m.reply_text(f"اتضاف {len(new)} رقم. إجمالي {len(lst) + len(new)}.", reply_markup=menu())


def main():
    if not TOKEN or not OWNER:
        raise SystemExit("BOT_TOKEN و ADMIN_ID لازم يكونوا متظبطين")
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("myid", myid))
    app.add_handler(CallbackQueryHandler(on_cb))
    app.add_handler(MessageHandler((filters.TEXT & ~filters.COMMAND) | filters.Document.ALL, on_msg))
    url = E.get("WEBHOOK_URL") or E.get("RENDER_EXTERNAL_URL")
    if url:  # hosted: webhook mode
        app.run_webhook(listen="0.0.0.0", port=int(E.get("PORT", 10000)), url_path=TOKEN,
                        webhook_url=f"{url.rstrip('/')}/{TOKEN}",
                        secret_token=E.get("WEBHOOK_SECRET") or None,
                        drop_pending_updates=False)
    else:
        app.run_polling()


if __name__ == "__main__":
    main()
