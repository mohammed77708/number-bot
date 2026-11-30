"""Bot #2 — personal free-number bot (owner only).

Same idea as bot #1 but a different, simpler flow:
pick a country -> numbers get pulled from the two public free APIs ->
tap a number to read the SMS that arrived on it.

No paid suppliers, no panels, no selling, no public OTP channel.
Numbers are PUBLIC and shared: anyone can read their codes.
"""
import os, json, re, time, logging, asyncio, random
from telegram import Update, InlineKeyboardButton as B, InlineKeyboardMarkup as M
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, MessageHandler, filters, ContextTypes,
)
import httpx
from providers import FreePublicProvider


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
PER_COUNTRY = int(E.get("AUTO_PER_COUNTRY", "10"))
REFRESH_MINUTES = float(E.get("REFRESH_MINUTES", "30"))
PAGE = 8

logging.basicConfig(level=logging.WARNING)
log = logging.getLogger("bot2")

OS_API = "https://onlinesim.io/api/getFreeList"  # official public free-numbers API, no key
GV = FreePublicProvider()                        # getvirtualphonenumber.com public API, no key

WARN = (
    "⚠️ الأرقام دي عامة ومشتركة: أي حد على النت يقدر يقرا الأكواد اللي بتوصلها، "
    "وتطبيقات كتير (واتساب/تليجرام/جوجل) بترفضها.\n"
    "ماتستخدمهاش لبنوك أو محافظ أو حكومة أو أي حاجة مهمة، ولا لحسابات وهمية بالجملة."
)

STATE = {}          # {"adding": bool}
CACHE = {"countries_os": (0, []), "countries_gv": (0, []), "nums": {}}


async def http_json(url, params=None):
    async with httpx.AsyncClient(timeout=20) as cl:
        r = await cl.get(url, params=params)
        r.raise_for_status()
        return r.json()


# ---------------------------------------------------------------- storage
def load_mine():
    try:
        raw = json.load(open(MYFILE, encoding="utf-8"))
    except Exception:
        return []
    return [x if isinstance(x, dict) else {"n": x, "src": "own"} for x in raw]


def save_mine(lst):
    try:
        json.dump(lst, open(MYFILE, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception:
        log.exception("save failed")


DATEFILE = MYFILE + ".date"


def _age():
    try:
        return time.time() - float(open(DATEFILE).read().strip())
    except Exception:
        return 1e12


# ---------------------------------------------------------------- sources
async def os_countries():
    ts, data = CACHE["countries_os"]
    if data and time.time() - ts < 600:
        return data
    out = []
    for c in (await http_json(OS_API)).get("countries", []):
        slug = (c.get("country_original") or str(c.get("country"))).lower()
        name = {"usa": "USA", "united_kingdom": "United Kingdom", "united_states": "USA"}.get(
            slug, slug.replace("_", " ").title())
        out.append({"id": c["country"], "name": name, "cb": f"oc:{c['country']}"})
    CACHE["countries_os"] = (time.time(), out)
    return out


async def gv_countries():
    ts, data = CACHE["countries_gv"]
    if data and time.time() - ts < 600:
        return data
    out = []
    for c in (await http_json(GV.BASE + "/countries")).get("countries", []):
        if c.get("numbers_online", 0) <= 0:
            continue
        out.append({"id": c["country_slug"],
                    "name": f"{c['country']} {c.get('dial_code', '')} ({c['numbers_online']})",
                    "cb": f"gc:{c['country_slug']}"})
    CACHE["countries_gv"] = (time.time(), out)
    return out


async def fetch_country(src, key):
    """Fresh public numbers for one country, as list items."""
    if src == "os":
        key = int(key)
        nums = (await http_json(OS_API, {"country": key})).get("numbers") or {}
        return [{"n": "+" + str(v.get("full_number") or k), "src": "os", "c": key, "k": k}
                for k, v in nums.items() if not v.get("is_archive")][:50]
    nums = (await GV._get(f"/numbers?country={key}&limit=100")).get("numbers") or []
    return [{"n": x["number"], "src": "gv"} for x in nums]


async def fetch_all():
    out = []
    for c in await os_countries():
        try:
            out += (await fetch_country("os", c["id"]))[:PER_COUNTRY]
        except Exception:
            continue
    for c in await gv_countries():
        try:
            out += (await fetch_country("gv", c["id"]))[:PER_COUNTRY]
        except Exception:
            continue
    return out


async def sms_for(it):
    """Recent SMS lines for a stored number, or None if its source can't show SMS."""
    try:
        if it.get("src") == "os":
            d = await http_json(OS_API, {"country": it["c"], "number": it["k"]})
            rows = ((d.get("messages") or {}).get("data")) or []
            return [f"{(m.get('in_number') or '?')}: {(m.get('text') or '')[:140]}" for m in rows[:6]]
        if it.get("src") == "gv":
            return await GV.recent(it["n"])
    except Exception:
        log.exception("sms_for failed")
        return []
    return None


REFRESH_LOCK = asyncio.Lock()


async def ensure_fresh(reply):
    """Lazy refresh: on use, if the list is older than REFRESH_MINUTES, replace the
    auto-fetched numbers with fresh ones. Numbers added by hand are kept."""
    if _age() < REFRESH_MINUTES * 60:
        return
    async with REFRESH_LOCK:
        if _age() < REFRESH_MINUTES * 60:
            return
        try:
            fresh = await fetch_all()
        except Exception:
            log.exception("refresh failed")
            return
        if not fresh:
            return
        mine = [x for x in load_mine() if x.get("src") == "own"]
        have = {x["n"] for x in mine}
        save_mine(mine + [x for x in fresh if x["n"] not in have])
        open(DATEFILE, "w").write(str(time.time()))
    await reply(f"🔄 جبت {len(fresh)} رقم جديد من المصدرين (القديم اتشال، وأرقامك اللي ضفتها فضلت).")


# ---------------------------------------------------------------- keyboards
def menu():
    return M([[B("🎲 رقم عشوائي", callback_data="rand"), B("🌍 اختار دولة", callback_data="pick:gv:0")],
              [B("📋 قايمي", callback_data="mine"), B("➕ ضيف أرقام", callback_data="add")],
              [B("ℹ️ إزاي البوت شغال", callback_data="help")]])


def card_menu(i):
    return M([[B("🔄 تحديث الرسايل", callback_data=f"mr:{i}"), B("🗑 شيله", callback_data=f"md:{i}")],
              [B("🎲 رقم تاني", callback_data="rand"), B("🏠 القائمة", callback_data="home")]])


# ---------------------------------------------------------------- handlers
async def start(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if u.effective_user.id != OWNER:
        log.warning("blocked user %s", u.effective_user.id)
        return await u.message.reply_text("البوت ده خاص.")
    await ensure_fresh(u.message.reply_text)
    await u.message.reply_text("أهلاً 👋 ده بوتك التاني للأرقام.", reply_markup=menu())
    await u.message.reply_text(WARN)


async def myid(u: Update, c: ContextTypes.DEFAULT_TYPE):
    await u.message.reply_text(f"رقمك: {u.effective_user.id}")


def show_number(i, lst, sms):
    it = lst[i]
    head = f"📱 {it['n']}"
    src = {"os": "OnlineSim", "gv": "GetVirtualPhoneNumber", "own": "رقم ضفته بنفسك"}.get(it.get("src"), it.get("src"))
    if sms is None:
        body = "(الرقم ده انت ضفته بنفسك، البوت مايقدرش يقرا رسايله.)"
    elif not sms:
        body = "مفيش رسايل لسه على الرقم ده. اطلب الكود من التطبيق واضغط تحديث."
    else:
        body = "آخر رسايل:\n" + "\n".join(sms)
    return f"{head}\nالمصدر: {src}\n\n{body}"


async def on_cb(u: Update, c: ContextTypes.DEFAULT_TYPE):
    q = u.callback_query
    await q.answer()
    if q.from_user.id != OWNER:
        return
    d = q.data or ""
    if d in ("mine", "rand", "add", "help") or d.startswith(("pick:", "mr:", "m:")):
        await ensure_fresh(q.message.reply_text)

    if d == "home":
        return await q.message.reply_text("القائمة:", reply_markup=menu())

    if d == "help":
        return await q.message.reply_text(
            "1) 🌍 اختار دولة → البوت بيجيب أرقام مجانية من مصدرين عامين ويحطها في قايمتك.\n"
            "2) افتح 📋 قايمي واضغط على رقم → تشوف آخر الرسايل اللي وصلتله.\n"
            "3) ➕ ضيف أرقام: تلصق أرقامك انت (رقم في كل سطر) أو تبعت ملف txt.\n\n"
            "البوت بيجدد الأرقام لوحده أول ما تستخدمه بعد " + str(int(REFRESH_MINUTES)) + " دقيقة.\n"
            "القايمة بتتمسح لو الاستضافة عملت restart، فخلي نسخة عندك.",
            reply_markup=menu())

    if d == "add":
        STATE["adding"] = True
        return await q.message.reply_text(
            "ابعت الأرقام (رقم في كل سطر) كرسالة أو ملف txt، وبتتخزن ليك بس.")

    if d == "mine":
        lst = load_mine()
        if not lst:
            return await q.message.reply_text("قايمتك فاضية. اضغط 🌍 اختار دولة أو ➕ ضيف أرقام.", reply_markup=menu())
        rows = [[B(x["n"], callback_data=f"m:{i}")] for i, x in enumerate(lst[:40])]
        rows.append([B("🗑 امسح الكل", callback_data="mclr"), B("🏠 القائمة", callback_data="home")])
        return await q.message.reply_text(f"قايمتك ({len(lst)} رقم):", reply_markup=M(rows))

    if d == "mclr":
        save_mine([])
        return await q.message.reply_text("اتمسحت.", reply_markup=menu())

    if d.startswith("m:") or d.startswith("mr:"):
        lst = load_mine()
        try:
            i = int(d.split(":")[1])
        except Exception:
            i = -1
        if i < 0 or i >= len(lst):
            return await q.message.reply_text("الرقم مش موجود.", reply_markup=menu())
        sms = await sms_for(lst[i])
        return await q.message.reply_text(show_number(i, lst, sms), reply_markup=card_menu(i))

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

    if d == "rand":
        lst = [x for x in load_mine() if x.get("src") in ("os", "gv")] or load_mine()
        if not lst:
            return await q.message.reply_text("مفيش أرقام لسه. اضغط 🌍 اختار دولة الأول.", reply_markup=menu())
        full = load_mine()
        i = random.choice([j for j, x in enumerate(full) if x.get("src") in ("os", "gv")] or range(len(full)))
        sms = await sms_for(full[i])
        return await q.message.reply_text(show_number(i, full, sms), reply_markup=card_menu(i))

    if d.startswith("pick:"):
        # pick:<src>:<page>
        _, src, page = d.split(":")
        page = int(page)
        try:
            items = await (os_countries() if src == "os" else gv_countries())
        except Exception:
            log.exception("countries failed")
            return await q.message.reply_text("المصدر مش بيرد دلوقتي، جرب تاني بعد شوية.", reply_markup=menu())
        rows = [[B(x["name"], callback_data=x["cb"])] for x in items[page * PAGE:(page + 1) * PAGE]]
        nav = []
        if page > 0:
            nav.append(B("⬅️", callback_data=f"pick:{src}:{page - 1}"))
        if (page + 1) * PAGE < len(items):
            nav.append(B("➡️", callback_data=f"pick:{src}:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([B("🔀 المصدر التاني", callback_data=f"pick:{'os' if src == 'gv' else 'gv'}:0"),
                     B("🏠 القائمة", callback_data="home")])
        label = "OnlineSim (رسمي)" if src == "os" else "GetVirtualPhoneNumber"
        return await q.message.reply_text(
            f"دول {label} — صفحة {page + 1} من {-(-len(items) // PAGE)}:",
            reply_markup=M(rows))

    if d.startswith("oc:") or d.startswith("gc:"):
        src = "os" if d.startswith("oc:") else "gv"
        key = d[3:]
        try:
            new = await fetch_country(src, key)
        except Exception:
            log.exception("country fetch failed")
            new = []
        if not new:
            return await q.message.reply_text("مفيش أرقام متاحة في الدولة دي دلوقتي.", reply_markup=menu())
        lst = load_mine()
        have = {x["n"] for x in lst}
        add = [x for x in new if x["n"] not in have]
        save_mine(lst + add)
        start_i = len(lst)
        rows = [[B(x["n"], callback_data=f"m:{start_i + k}")] for k, x in enumerate(add[:8])]
        rows.append([B("📋 قايمي", callback_data="mine"), B("🏠 القائمة", callback_data="home")])
        return await q.message.reply_text(
            f"اتضاف {len(add)} رقم. دوس على رقم تشوف رسايله.\n\n{WARN}",
            reply_markup=M(rows))


async def on_msg(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if u.effective_user.id != OWNER:
        return
    if not STATE.get("adding"):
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
    have = {x["n"] for x in lst}
    new = [{"n": x, "src": "own"} for x in dict.fromkeys(found) if x not in have]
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
