"""Personal single-user Telegram bot: get a number, read its code.
Only ADMIN_ID can use it. No balances, no payments, no selling."""
import os, asyncio, logging
from telegram import Update, InlineKeyboardButton as B, InlineKeyboardMarkup as M
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, filters, ContextTypes
import json, re
from providers import make_provider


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
TIMEOUT = int(E.get("CODE_TIMEOUT_SECONDS", "300"))
SERVICES = dict(x.split(":", 1) for x in E.get("SERVICES", "telegram:Telegram,whatsapp:WhatsApp,google:Google").split(","))
COUNTRIES = dict(x.split(":", 1) for x in E.get("COUNTRIES", "usa:أمريكا,uk:بريطانيا,canada:كندا").split(","))
USD_TO_EGP = float(E.get("USD_TO_EGP", 50))
prov = make_provider(E.get("PROVIDER", "free"), E.get("PROVIDER_API_KEY", ""))
logging.basicConfig(level=logging.WARNING)
log = logging.getLogger("personal")
WARN = ("⚠️ الأرقام المجانية عامة: أي حد يقدر يقرا الأكواد اللي بتوصلها، وتطبيقات كتير (واتساب/تليجرام) بترفضها. "
        "ماتستخدمهاش لبنوك أو محافظ أو حاجة مهمة.")


STATE = {}  # single user: last number {"s","k","order","phone"}


MYFILE = E.get("MYNUMBERS_FILE", "mynumbers.json")


def load_mine():
    try:
        return json.load(open(MYFILE, encoding="utf-8"))
    except Exception:
        return []


def save_mine(lst):
    json.dump(lst, open(MYFILE, "w", encoding="utf-8"), ensure_ascii=False)


def menu():
    return M([[B("📱 هات رقم", callback_data="buy")],
              [B("📋 أرقامي", callback_data="mine"), B("➕ ضيف أرقام", callback_data="add")]])


def number_menu():
    return M([[B("🔄 آخر كود", callback_data="r"), B("📱 رقم جديد", callback_data="n")],
              [B("🌍 غيّر الدولة", callback_data="buy"), B("🏠 القائمة", callback_data="home")]])


async def only_owner(u: Update):
    uid = u.effective_user.id
    if uid != OWNER:
        if u.message:
            await u.message.reply_text("البوت ده خاص.")
        return False
    return True


async def start(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if u.effective_user.id != OWNER:
        log.warning("blocked user %s", u.effective_user.id)
        return await u.message.reply_text("البوت ده خاص.")
    await u.message.reply_text(WARN, reply_markup=menu())


async def myid(u: Update, c: ContextTypes.DEFAULT_TYPE):
    await u.message.reply_text(f"رقمك: {u.effective_user.id}")


async def on_cb(u: Update, c: ContextTypes.DEFAULT_TYPE):
    q = u.callback_query
    await q.answer()
    if q.from_user.id != OWNER:
        return
    d = q.data
    if d == "home":
        return await q.message.reply_text("القائمة:", reply_markup=menu())
    if d == "add":
        STATE["adding"] = True
        return await q.message.reply_text("ابعت قايمة الأرقام (رقم في كل سطر) كرسالة، أو ملف txt. دي أرقامك انت وبتتخزن لاستخدامك بس.")
    if d == "mine":
        lst = load_mine()
        if not lst:
            return await q.message.reply_text("مفيش أرقام متخزنة. اضغط ➕ ضيف أرقام.", reply_markup=menu())
        return await q.message.reply_text(f"أرقامك ({len(lst)}):", reply_markup=M(
            [[B(n, callback_data=f"m:{i}")] for i, n in enumerate(lst[:40])] + [[B("🗑 امسح الكل", callback_data="mclr"), B("🏠 القائمة", callback_data="home")]]))
    if d == "mclr":
        save_mine([])
        return await q.message.reply_text("اتمسحت.", reply_markup=menu())
    if d.startswith("m:"):
        lst = load_mine()
        i = int(d[2:])
        if i >= len(lst):
            return await q.message.reply_text("الرقم مش موجود.", reply_markup=menu())
        n = lst.pop(i)
        save_mine(lst)
        return await q.message.reply_text(f"رقمك: {n}\n(اتشال من القايمة عشان ماتستخدمهوش مرتين)", reply_markup=menu())
    if d == "r":
        st = STATE.get("last")
        if not st:
            return await q.message.reply_text("مفيش رقم حالي. اضغط هات رقم.", reply_markup=menu())
        try:
            code = await prov.get_code(st["order"])
            recent = await prov.recent(st["order"])
        except Exception:
            code, recent = None, []
        txt = f"الرقم: {st['phone']}\n" + (f"آخر كود: {code}" if code else "مفيش كود جديد لسه.")
        if recent:
            txt += "\n\nآخر رسايل:\n" + "\n".join(recent[:3])
        return await q.message.reply_text(txt, reply_markup=number_menu())
    if d == "n":
        st = STATE.get("last")
        if not st:
            return await q.message.reply_text("اختار الخدمة الأول.", reply_markup=menu())
        d = f"y:{st['s']}:{st['k']}"
    if d == "buy":
        return await q.message.reply_text("اختار الخدمة:", reply_markup=M([[B(n, callback_data=f"s:{k}")] for k, n in SERVICES.items()]))
    if d.startswith("s:"):
        s = d[2:]
        return await q.message.reply_text("اختار الدولة:", reply_markup=M([[B(n, callback_data=f"c:{s}:{k}")] for k, n in COUNTRIES.items()]))
    if d.startswith("c:"):
        _, s, k = d.split(":")
        cost = await prov.price_cents(k, s)
        if cost is None:
            return await q.message.reply_text("مفيش أرقام متاحة دلوقتي.", reply_markup=menu())
        price = f"{cost/100*USD_TO_EGP:.2f} جنيه تقريباً من رصيدك عند المورّد" if cost else "مجاني"
        return await q.message.reply_text(f"{SERVICES.get(s, s)} - {COUNTRIES.get(k, k)}\nالتكلفة: {price}\nتكمل؟",
                                          reply_markup=M([[B("✅ أيوه", callback_data=f"y:{s}:{k}")], [B("❌ لأ", callback_data="x")]]))
    if d.startswith("y:"):
        _, s, k = d.split(":")
        try:
            r = await prov.buy(k, s)
        except Exception:
            log.exception("buy failed")
            r = None
        if not r:
            return await q.message.reply_text("معرفتش أجيب رقم دلوقتي.", reply_markup=menu())
        STATE["last"] = {"s": s, "k": k, "order": r["order_id"], "phone": r["phone"]}
        await q.message.reply_text(f"رقمك: {r['phone']}\nاطلب الكود من التطبيق دلوقتي، وهبعتهولك هنا (لحد {TIMEOUT//60} دقايق).", reply_markup=number_menu())
        asyncio.create_task(wait_code(c.application, q.message.chat_id, r["order_id"]))
    if d == "x":
        await q.message.reply_text("اتلغى.", reply_markup=menu())


async def on_msg(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if u.effective_user.id != OWNER or not STATE.get("adding"):
        return
    m = u.message
    text = m.text or ""
    if m.document:
        if m.document.file_size and m.document.file_size > 200000:
            return await m.reply_text("الملف كبير.")
        f = await m.document.get_file()
        text = bytes(await f.download_as_bytearray()).decode("utf-8", "ignore")
    found = []
    for line in text.splitlines():
        t = re.sub(r"[^\d+]", "", line)
        if 7 <= len(t.lstrip("+")) <= 15:
            found.append(t if t.startswith("+") else "+" + t)
    if not found:
        return await m.reply_text("ماقدرتش ألاقي أرقام. ابعت رقم في كل سطر.")
    lst = load_mine()
    new = [x for x in dict.fromkeys(found) if x not in lst]
    save_mine(lst + new)
    STATE["adding"] = False
    await m.reply_text(f"اتضاف {len(new)} رقم. إجمالي {len(lst)+len(new)}.", reply_markup=menu())


async def wait_code(app, chat, oid):
    loop = asyncio.get_event_loop()
    end = loop.time() + TIMEOUT
    while loop.time() < end:
        await asyncio.sleep(5)
        try:
            code = await prov.get_code(oid)
        except Exception:
            code = None
        if code:
            return await app.bot.send_message(chat, f"الكود: {code}", reply_markup=number_menu())
    await prov.cancel(oid)
    await app.bot.send_message(chat, "الكود ماوصلش. جرّب رقم تاني.", reply_markup=number_menu())


def main():
    if not TOKEN or not OWNER:
        raise SystemExit("املا BOT_TOKEN و ADMIN_ID في .env")
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("myid", myid))
    app.add_handler(CallbackQueryHandler(on_cb))
    app.add_handler(MessageHandler((filters.TEXT & ~filters.COMMAND) | filters.Document.ALL, on_msg))
    url = E.get("WEBHOOK_URL") or E.get("RENDER_EXTERNAL_URL")
    if url:  # hosted on Render free: webhook mode (it sleeps when idle and wakes on a message)
        secret = E.get("WEBHOOK_SECRET", "")
        app.run_webhook(listen="0.0.0.0", port=int(E.get("PORT", 10000)), url_path=TOKEN,
                        webhook_url=f"{url.rstrip('/')}/{TOKEN}", secret_token=secret or None,
                        drop_pending_updates=False)
    else:  # on your own PC
        app.run_polling()


if __name__ == "__main__":
    main()
