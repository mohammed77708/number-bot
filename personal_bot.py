"""Personal single-user Telegram bot: get a number, read its code.
Only ADMIN_ID can use it. No balances, no payments, no selling."""
import os, asyncio, logging
from telegram import ReplyKeyboardMarkup, Update, InlineKeyboardButton as B, InlineKeyboardMarkup as M
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, filters, ContextTypes
import json, re, io
import novels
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
        raw = json.load(open(MYFILE, encoding="utf-8"))
    except Exception:
        return []
    return [x if isinstance(x, dict) else {"n": x, "src": "own"} for x in raw]


OS_API = "https://onlinesim.io/api/getFreeList"  # official public free-numbers API, no key


async def http_json(url, params=None):
    import httpx
    async with httpx.AsyncClient(timeout=20) as cl:
        r = await cl.get(url, params=params)
        r.raise_for_status()
        return r.json()


REFRESH_LOCK = asyncio.Lock()
PER_COUNTRY = int(E.get("AUTO_PER_COUNTRY", "10"))


async def fetch_all():
    """Fresh numbers from the two official free APIs (no keys, no scraping)."""
    out = []
    try:
        for x in (await http_json(OS_API)).get("countries", []):
            try:
                nums = (await http_json(OS_API, {"country": x["country"]})).get("numbers") or {}
            except Exception:
                continue
            for k, v in list(nums.items()):
                if not v.get("is_archive") and len([o for o in out if o.get("c") == x["country"]]) < PER_COUNTRY:
                    out.append({"n": "+" + str(v.get("full_number") or k), "src": "os", "c": x["country"], "k": k})
    except Exception:
        log.exception("os refresh failed")
    try:
        for x in (await http_json(prov.BASE + "/countries")).get("countries", []):
            if x.get("numbers_online", 0) <= 0:
                continue
            try:
                nums = (await prov._get(f"/numbers?country={x['country_slug']}&limit={PER_COUNTRY}")).get("numbers") or []
            except Exception:
                continue
            out += [{"n": n["number"], "src": "gv"} for n in nums]
    except Exception:
        log.exception("gv refresh failed")
    return out


DATEFILE = MYFILE + ".date"


def _age():
    import time
    try:
        return time.time() - float(open(DATEFILE).read().strip())
    except Exception:
        return 1e12


async def ensure_fresh(reply):
    """Lazy refresh: on an interaction, if the last refresh is older than REFRESH_HOURS (default 8) or after a
    restart, replace the auto-fetched numbers with fresh ones. Numbers you added yourself are kept."""
    import time
    limit = float(E.get("REFRESH_HOURS", "8")) * 3600
    if _age() < limit:
        return
    async with REFRESH_LOCK:
        if _age() < limit:
            return
        fresh = await fetch_all()
        if not fresh:
            return  # keep the old list and try again on the next message
        mine = [x for x in load_mine() if x.get("src") == "own"]
        have = {x["n"] for x in mine}
        save_mine(mine + [x for x in fresh if x["n"] not in have])
        open(DATEFILE, "w").write(str(time.time()))
    await reply(f"🔄 حدّثت الأرقام: {len(fresh)} رقم جديد من المصدرين (القديم اتشال، وأرقامك اللي ضفتها فضلت). بتتحدث تلقائي كل 8 ساعات.")


async def sms_for(it):
    """Recent SMS lines for a stored number, or None if its source can't show SMS."""
    try:
        if it.get("src") == "os":
            d = await http_json(OS_API, {"country": it["c"], "number": it["k"]})
            rows = ((d.get("messages") or {}).get("data")) or []
            return [f"{(m.get('in_number') or '?')}: {(m.get('text') or '')[:120]}" for m in rows[:5]]
        if it.get("src") == "gv":
            return await prov.recent(it["n"])
    except Exception:
        log.exception("sms_for failed")
        return []
    return None


def save_mine(lst):
    json.dump(lst, open(MYFILE, "w", encoding="utf-8"), ensure_ascii=False)


def menu():
    return M([[B("📱 هات رقم", callback_data="buy")],
              [B("📋 أرقامي", callback_data="mine"), B("➕ ضيف أرقام", callback_data="add")],
              [B("🌐 هات أرقام مجانية", callback_data="fetch")],
              [B("📚 روايات", callback_data="nv")]])


def number_menu():
    return M([[B("🔄 آخر كود", callback_data="r"), B("📱 رقم جديد", callback_data="n")],
              [B("🌍 غيّر الدولة", callback_data="buy"), B("🏠 القائمة", callback_data="home")]])


BTN = {"📱 هات رقم": "buy", "📋 أرقامي": "mine", "➕ ضيف أرقام": "add",
       "🌐 أرقام مجانية": "fetch", "🔄 آخر كود": "r", "🏠 القائمة": "home", "▶️ ابدأ": "start", "📚 روايات": "nv"}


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
    await ensure_fresh(u.message.reply_text)
    await u.message.reply_text(WARN, reply_markup=menu())
    await u.message.reply_text("الأزرار دايمًا تحت 👇", reply_markup=ReplyKeyboardMarkup(
        [["▶️ ابدأ", "🏠 القائمة"], ["📚 روايات"], ["📱 هات رقم", "📋 أرقامي"], ["➕ ضيف أرقام", "🌐 أرقام مجانية"], ["🔄 آخر كود"]], resize_keyboard=True))


async def myid(u: Update, c: ContextTypes.DEFAULT_TYPE):
    await u.message.reply_text(f"رقمك: {u.effective_user.id}")


async def on_cb(u: Update, c: ContextTypes.DEFAULT_TYPE):
    q = u.callback_query
    await q.answer()
    if q.from_user.id != OWNER:
        return
    d = q.data
    if d in ("mine", "fetch") or d.startswith("m:") or d.startswith("mr:"):
        await ensure_fresh(q.message.reply_text)
    if d == "home":
        return await q.message.reply_text("القائمة:", reply_markup=menu())
    if d == "nv":
        STATE["adding"] = False
        STATE["novel"] = True
        return await q.message.reply_text("📚 اكتب اسم الرواية أو المؤلف (عربي أو إنجليزي) وهدور عليها في المصادر المجانية (archive.org وغوتنبرج).")
    if d.startswith("nr:"):
        i = int(d[3:])
        res = STATE.get("nres") or []
        if i >= len(res):
            return await q.message.reply_text("ابحث تاني.", reply_markup=menu())
        it = res[i]
        rows = [[B(f"{f['ext'].upper()}" + (f" ({f['size']/1048576:.1f} MB)" if f["size"] else ""), callback_data=f"nd:{i}:{j}")] for j, f in enumerate(it["files"])]
        return await q.message.reply_text(f"{it['title']}\n{it['author']}\nالمصدر: {it['src']}\nاختار الصيغة:", reply_markup=M(rows + [[B("🏠 القائمة", callback_data="home")]]))
    if d.startswith("nd:"):
        _, i, j = d.split(":")
        res = STATE.get("nres") or []
        try:
            it = res[int(i)]
            f = it["files"][int(j)]
        except Exception:
            return await q.message.reply_text("ابحث تاني.", reply_markup=menu())
        await q.message.reply_text("⏳ بنزّل الكتاب...")
        try:
            data, fname = await novels.download(f["url"], f["ext"], re.sub(r"[^\w\- ]", "", it["title"]).strip()[:50] or "book")
            await q.message.reply_document(document=io.BytesIO(data), filename=fname, caption=it["title"])
        except Exception:
            log.exception("novel download failed")
            await q.message.reply_text("معرفتش أنزّل الملف ده (كبير أو المصدر مش بيرد). جرّب نتيجة تانية.")
        return
    if d == "add":
        STATE["adding"] = True
        return await q.message.reply_text("ابعت قايمة الأرقام (رقم في كل سطر) كرسالة، أو ملف txt. دي أرقامك انت وبتتخزن لاستخدامك بس.")
    if d == "mine":
        lst = load_mine()
        if not lst:
            return await q.message.reply_text("مفيش أرقام متخزنة. اضغط ➕ ضيف أرقام أو 🌐 هات أرقام مجانية.", reply_markup=menu())
        return await q.message.reply_text(f"أرقامك ({len(lst)}):", reply_markup=M(
            [[B(x["n"], callback_data=f"m:{i}")] for i, x in enumerate(lst[:40])] + [[B("🗑 امسح الكل", callback_data="mclr"), B("🏠 القائمة", callback_data="home")]]))
    if d == "mclr":
        save_mine([])
        return await q.message.reply_text("اتمسحت.", reply_markup=menu())
    if d.startswith("m:") or d.startswith("mr:"):
        lst = load_mine()
        i = int(d.split(":")[1])
        if i >= len(lst):
            return await q.message.reply_text("الرقم مش موجود.", reply_markup=menu())
        it = lst[i]
        sms = await sms_for(it)
        if sms is None:
            txt = f"رقمك: {it['n']}\n(الرقم ده انت ضفته بنفسك، البوت مايقدرش يقرا رسايله.)"
        elif not sms:
            txt = f"رقمك: {it['n']}\nمفيش رسايل لسه."
        else:
            txt = f"رقمك: {it['n']}\n\nآخر رسايل:\n" + "\n".join(sms)
        return await q.message.reply_text(txt, reply_markup=M([[B("🔄 رسايل", callback_data=f"mr:{i}"), B("🗑 شيله", callback_data=f"md:{i}")], [B("📋 أرقامي", callback_data="mine")]]))
    if d.startswith("md:"):
        lst = load_mine()
        i = int(d[3:])
        if i < len(lst):
            lst.pop(i)
            save_mine(lst)
        return await q.message.reply_text("اتشال.", reply_markup=menu())
    if d == "fetch":
        return await q.message.reply_text("اختار المصدر (كله أرقام عامة ومجانية):", reply_markup=M([
            [B("OnlineSim (رسمي)", callback_data="fs:os")], [B("GetVirtualPhoneNumber", callback_data="fs:gv")], [B("🏠 القائمة", callback_data="home")]]))
    if d.startswith("fs:") or d.startswith("fp:"):
        src = d.split(":")[1]
        page = int(d.split(":")[2]) if d.startswith("fp:") else 0
        try:
            if src == "os":
                items = [((x.get("country_original") or str(x["country"])).replace("_", " "), f"fo:{x['country']}") for x in (await http_json(OS_API)).get("countries", [])]
            else:
                cs = (await http_json(prov.BASE + "/countries")).get("countries", [])
                items = [(f"{x['country']} {x.get('dial_code','')} ({x.get('numbers_online',0)})", f"fg:{x['country_slug']}") for x in cs if x.get("numbers_online", 0) > 0]
        except Exception:
            log.exception("countries failed")
            return await q.message.reply_text("المصدر مش بيرد دلوقتي.", reply_markup=menu())
        per = 10
        rows = [[B(n, callback_data=cb)] for n, cb in items[page * per:(page + 1) * per]]
        nav = []
        if page > 0:
            nav.append(B("⬅️ اللي قبل", callback_data=f"fp:{src}:{page-1}"))
        if (page + 1) * per < len(items):
            nav.append(B("➡️ كمان دول", callback_data=f"fp:{src}:{page+1}"))
        return await q.message.reply_text(f"اختار الدولة ({len(items)} دولة، صفحة {page+1}):", reply_markup=M(rows + ([nav] if nav else []) + [[B("🏠 القائمة", callback_data="home")]]))
    if d.startswith("fo:") or d.startswith("fg:"):
        new = []
        try:
            if d.startswith("fo:"):
                code = int(d[3:])
                nums = (await http_json(OS_API, {"country": code})).get("numbers") or {}
                new = [{"n": "+" + str(v.get("full_number") or code), "src": "os", "c": code, "k": k} for k, v in list(nums.items())[:50] if not v.get("is_archive")]
            else:
                nums = (await prov._get(f"/numbers?country={d[3:]}&limit=100")).get("numbers") or []
                new = [{"n": x["number"], "src": "gv"} for x in nums]
        except Exception:
            log.exception("fetch failed")
        if not new:
            return await q.message.reply_text("مفيش أرقام متاحة دلوقتي.", reply_markup=menu())
        lst = load_mine()
        have = {x["n"] for x in lst}
        add = [x for x in new if x["n"] not in have]
        save_mine(lst + add)
        return await q.message.reply_text(f"اتضاف {len(add)} رقم لقايمتك. {WARN}", reply_markup=M([[B("📋 أرقامي", callback_data="mine")], [B("🏠 القائمة", callback_data="home")]]))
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
    if u.effective_user.id != OWNER:
        return
    if u.message and u.message.text == "▶️ ابدأ":
        return await start(u, c)
    if u.message and u.message.text in BTN:
        from types import SimpleNamespace as NS

        async def noop(*a, **k):
            return None
        q = NS(message=u.message, from_user=u.effective_user, data=BTN[u.message.text], answer=noop)
        return await on_cb(NS(callback_query=q), c)
    if not STATE.get("adding"):
        t = (u.message.text or "").strip() if u.message else ""
        if not t:
            return
        STATE["novel"] = False
        await u.message.reply_text("🔎 بدوّر...")
        try:
            res = await novels.search(t)
        except Exception:
            log.exception("novel search failed")
            res = []
        if not res:
            return await u.message.reply_text("ملقتش نتايج مجانية بالاسم ده. جرّب اسم تاني أو اسم المؤلف.")
        STATE["nres"] = res
        return await u.message.reply_text(f"لقيت {len(res)} نتيجة:", reply_markup=M(
            [[B(f"{x['title'][:40]} - {x['author'][:18]}"[:62], callback_data=f"nr:{k}")] for k, x in enumerate(res)] + [[B("🏠 القائمة", callback_data="home")]]))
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
    have = {x["n"] for x in lst}
    new = [{"n": x, "src": "own"} for x in dict.fromkeys(found) if x not in have]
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
