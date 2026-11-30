"""Bot #3 - Telegram sticker -> WhatsApp sticker converter (owner only).

Send a sticker (or a sticker pack link). Get back 512x512 .webp files that
fit WhatsApp's limits: static < 100KB, animated < 500KB.
"""
import os, io, re, gzip, json, shutil, zipfile, logging, asyncio, tempfile, subprocess
from PIL import Image
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes
import time, secrets, html as H
from aiohttp import web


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
MAX_PACK = int(E.get("MAX_PACK", "30"))
log = logging.getLogger("stickers")
logging.basicConfig(level=logging.INFO)
logging.getLogger('httpx').setLevel(logging.WARNING)

STATIC_MAX = 100 * 1024
ANIM_MAX = 500 * 1024
SEM = asyncio.Semaphore(1)  # one conversion at a time: free plan has little RAM


def ffmpeg_exe():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg") or "ffmpeg"


def fit512(im):
    im = im.convert("RGBA")
    im.thumbnail((512, 512), Image.LANCZOS)
    canvas = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    canvas.paste(im, ((512 - im.width) // 2, (512 - im.height) // 2), im)
    return canvas


def static_to_webp(data):
    im = fit512(Image.open(io.BytesIO(data)))
    for q in (90, 80, 70, 60, 50, 40, 30, 20):
        b = io.BytesIO()
        im.save(b, "WEBP", quality=q, method=6)
        if b.tell() <= STATIC_MAX:
            break
    return b.getvalue()


def frames_to_anim_webp(frames, fps):
    """frames: list of RGBA 512x512 PIL images."""
    dur = int(1000 / fps)
    best = None
    for q, step in ((50, 1), (35, 1), (25, 2), (15, 3)):
        fr = frames[::step]
        d = dur * step
        b = io.BytesIO()
        fr[0].save(b, "WEBP", save_all=True, append_images=fr[1:], duration=d,
                   loop=0, quality=q, method=2)
        best = b.getvalue()
        if len(best) <= ANIM_MAX:
            break
    return best


def video_to_webp(data):
    """webm (VP9 with alpha) -> animated webp via ffmpeg + Pillow."""
    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, "in.webm")
        open(src, "wb").write(data)
        pat = os.path.join(td, "f%04d.png")
        vf = "fps=15,scale=512:512:force_original_aspect_ratio=decrease,format=rgba"
        r = subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-c:v", "libvpx-vp9", "-i", src,
                            "-t", "6", "-vf", vf, pat], capture_output=True, timeout=120)
        names = sorted(n for n in os.listdir(td) if n.startswith("f") and n.endswith(".png"))
        if not names:
            raise RuntimeError("ffmpeg: " + r.stderr.decode("utf-8", "ignore")[-200:])
        frames = [fit512(Image.open(os.path.join(td, n)).copy()) for n in names]
    return frames_to_anim_webp(frames, 15)


def tgs_to_webp(data):
    from rlottie_python import LottieAnimation
    raw = gzip.decompress(data).decode("utf-8")
    anim = LottieAnimation.from_data(raw)
    n = anim.lottie_animation_get_totalframe()
    fps = anim.lottie_animation_get_framerate() or 30
    out_fps = 12
    step = max(1, round(fps / out_fps))
    max_frames = int(5 * out_fps)
    frames = []
    for i in range(0, n, step):
        frames.append(anim.render_pillow_frame(frame_num=i, width=512, height=512).convert("RGBA"))
        if len(frames) >= max_frames:
            break
    return frames_to_anim_webp(frames, out_fps)


def convert(data, kind):
    if kind == "tgs":
        return tgs_to_webp(data), True
    if kind == "video":
        return video_to_webp(data), True
    return static_to_webp(data), False


def kind_of(st):
    if st.is_animated:
        return "tgs"
    if st.is_video:
        return "video"
    return "static"



STORE = E.get("STORE_DIR", "/tmp/stk")
os.makedirs(STORE, exist_ok=True)
GALLERY = []      # newest first: dict(id,name,anim,size,ts,src)
LOGIN = {}        # one-time tokens -> expiry
SESSIONS = {}     # session id -> expiry
SEQ = [int(time.time())]
BASE_URL = (E.get("WEBHOOK_URL") or E.get("RENDER_EXTERNAL_URL") or "").rstrip("/")


def store(out, anim, src):
    SEQ[0] += 1
    sid = str(SEQ[0])
    open(os.path.join(STORE, sid + ".webp"), "wb").write(out)
    GALLERY.insert(0, dict(id=sid, anim=anim, size=len(out), ts=time.time(), src=src))
    for old in GALLERY[100:]:
        try:
            os.remove(os.path.join(STORE, old["id"] + ".webp"))
        except OSError:
            pass
    del GALLERY[100:]


async def guard(update: Update):
    u = update.effective_user
    if not u or u.id != OWNER:
        if update.effective_message:
            await update.effective_message.reply_text("البوت ده خاص.")
        return False
    return True


async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    await update.message.reply_text(
        "أهلاً 👋 ده بوت تحويل استيكرات تليجرام لواتساب.\n\n"
        "1) ابعتلي أي استيكر (أو حوّله هنا)، أو لينك باك استيكرات زي t.me/addstickers/اسم_الباك\n"
        "2) هرجعلك ملف .webp مقاس 512x512 جاهز لواتساب (الثابت أقل من 100KB، المتحرك أقل من 500KB).\n\n"
        "إزاي تضيفه في واتساب: واتساب نفسه ما بيستورد ملفات استيكر من غير تطبيق. نزّل تطبيق "
        "Sticker Maker من متجر Play، اعمل باك جديد، وأضف الملفات اللي البوت بعتها (من الملفات أو المعرض)، "
        "وبعدين اضغط Add to WhatsApp. الباك لازم فيه 3 استيكرات على الأقل.\n\n"
        "لوحة التحكم: اكتب /panel وهبعتلك لينك دخول مرة واحدة."
    )


async def panel_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    t = secrets.token_urlsafe(24)
    LOGIN[t] = time.time() + 600
    await update.message.reply_text(
        f"🔐 لينك دخول اللوحة (يشتغل مرة واحدة، 10 دقايق):\n{BASE_URL}/panel/login?t={t}")


async def convert_item(st, bot, src, idx=None):
    f = await bot.get_file(st.file_id)
    data = bytes(await f.download_as_bytearray())
    out, anim = await asyncio.to_thread(convert, data, kind_of(st))
    store(out, anim, src)
    name = f"sticker_{idx if idx is not None else st.file_unique_id}.webp"
    return name, out, anim


async def on_sticker(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    m = update.message
    wait = await m.reply_text("⏳ بحوّل...")
    try:
        t0 = time.time()
        async with SEM:
            name, out, anim = await convert_item(m.sticker, ctx.bot, "استيكر مفرد")
        log.info("converted single in %.1fs, %dKB", time.time() - t0, len(out) // 1024)
        warn = ""
        if len(out) > (ANIM_MAX if anim else STATIC_MAX):
            warn = f"\n⚠️ الحجم {len(out)//1024}KB أكبر من حد واتساب."
        await m.reply_document(io.BytesIO(out), filename=name,
                               caption=f"{'متحرك' if anim else 'ثابت'} • {len(out)//1024}KB{warn}")
        await wait.delete()
    except Exception as e:
        log.exception("convert failed")
        await wait.edit_text(f"❌ ماعرفتش أحوّل الاستيكر ده ({type(e).__name__}).")


PACK_RE = re.compile(r"(?:t\.me|telegram\.me)/addstickers/([A-Za-z0-9_]+)")


async def do_pack(m, ctx, ss, stickers, wait):
    results, bad = [], 0
    async with SEM:
        for i, st in enumerate(stickers, 1):
            try:
                t0 = time.time()
                name, out, anim = await convert_item(st, ctx.bot, "باك: " + ss.title, idx=i)
                results.append((name, out))
                log.info("pack item %d/%d %.1fs %dKB", i, len(stickers), time.time() - t0, len(out) // 1024)
            except Exception:
                log.exception("pack item failed")
                bad += 1
            if i % 3 == 0:
                try:
                    await wait.edit_text(f"⏳ «{ss.title}»: خلص {i} من {len(stickers)}...")
                except Exception:
                    pass
    if not results:
        return await wait.edit_text("❌ ماعرفتش أحوّل أي استيكر من الباك.")
    zb = io.BytesIO()
    with zipfile.ZipFile(zb, "w", zipfile.ZIP_STORED) as z:
        for name, out in results:
            z.writestr(name, out)
        tray = Image.open(io.BytesIO(results[0][1])).convert("RGBA").resize((96, 96))
        tb = io.BytesIO()
        tray.save(tb, "PNG")
        z.writestr("tray_icon.png", tb.getvalue())
    zb.seek(0)
    cap = f"{len(results)} استيكر" + (f"، {bad} فشلوا" if bad else "") + ". فك الضغط وضيفهم في Sticker Maker."
    await m.reply_document(zb, filename=f"{ss.name}_whatsapp.zip", caption=cap)
    await wait.delete()


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    m = update.message
    mt = PACK_RE.search(m.text or "")
    if not mt:
        return await m.reply_text("ابعتلي استيكر، أو لينك باك: t.me/addstickers/اسم_الباك")
    try:
        ss = await ctx.bot.get_sticker_set(mt.group(1))
    except Exception:
        return await m.reply_text("ماقدرتش ألاقي الباك ده.")
    stickers = ss.stickers[:MAX_PACK]
    note = f" (أول {MAX_PACK} من {len(ss.stickers)})" if len(ss.stickers) > MAX_PACK else ""
    wait = await m.reply_text(f"⏳ بحوّل الباك «{ss.title}»: {len(stickers)} استيكر{note}...")
    asyncio.create_task(do_pack(m, ctx, ss, stickers, wait))


async def myid(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(str(update.effective_user.id))


# ------------------------------------------------------------------ web panel
CSS = """
*{box-sizing:border-box}body{margin:0;font-family:system-ui,Tahoma,sans-serif;background:#0f1419;color:#e6e9ee;display:flex;min-height:100vh}
aside{width:220px;background:#161c24;padding:20px 0;border-left:1px solid #232b36}
aside h1{font-size:16px;margin:0 20px 20px;color:#7cc4ff}
aside a{display:block;padding:12px 20px;color:#c5cbd3;text-decoration:none}
aside a.on,aside a:hover{background:#1f2833;color:#fff;border-right:3px solid #7cc4ff}
main{flex:1;padding:24px}h2{margin-top:0}
.cards{display:flex;gap:14px;flex-wrap:wrap}.card{background:#161c24;border-radius:10px;padding:16px 22px;min-width:150px}
.card b{display:block;font-size:26px;color:#7cc4ff}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:14px}
.it{background:#161c24;border-radius:10px;padding:10px;text-align:center}
.it .im{background:repeating-conic-gradient(#2a323d 0 25%,#1c232c 0 50%) 0 0/16px 16px;border-radius:8px;height:150px;display:flex;align-items:center;justify-content:center}
.it img{max-width:100%;max-height:150px}.it small{display:block;color:#8a94a1;margin:6px 0}
button,.btn{background:#27425e;color:#fff;border:0;border-radius:6px;padding:6px 12px;cursor:pointer;text-decoration:none;font-size:13px}
button.red{background:#5e2727}
"""


def page(title, active, body):
    nav = "".join(
        f'<a class="{"on" if k == active else ""}" href="/panel/{k}">{lbl}</a>'
        for k, lbl in (("overview", "نظرة عامة"), ("stickers", "استيكرات")))
    nav += '<a href="/panel/logout">خروج</a>'
    return web.Response(text=f'<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">'
                             f'<meta name="viewport" content="width=device-width,initial-scale=1">'
                             f'<title>{H.escape(title)}</title><style>{CSS}</style></head><body>'
                             f'<aside><h1>لوحة الاستيكرات</h1>{nav}</aside><main>{body}</main></body></html>',
                        content_type="text/html")


def authed(req):
    sid = req.cookies.get("sid", "")
    exp = SESSIONS.get(sid)
    if exp and exp > time.time():
        return True
    SESSIONS.pop(sid, None)
    return False


def need_login(fn):
    async def w(req):
        if not authed(req):
            return web.Response(status=401, content_type="text/html", text=(
                '<meta charset="utf-8"><body style="font-family:sans-serif;background:#0f1419;color:#e6e9ee;'
                'text-align:center;padding-top:20vh" dir="rtl"><h2>🔐 دخول خاص</h2>'
                '<p>اكتب /panel في البوت وافتح اللينك اللي هيبعتهولك.</p></body>'))
        return await fn(req)
    return w


async def h_login(req):
    t = req.query.get("t", "")
    exp = LOGIN.pop(t, 0)
    if not exp or exp < time.time():
        raise web.HTTPFound("/panel")
    sid = secrets.token_urlsafe(32)
    SESSIONS[sid] = time.time() + 7 * 86400
    r = web.HTTPFound("/panel/overview")
    r.set_cookie("sid", sid, max_age=7 * 86400, httponly=True, secure=True, samesite="Lax")
    raise r


async def h_logout(req):
    SESSIONS.pop(req.cookies.get("sid", ""), None)
    raise web.HTTPFound("/panel")


@need_login
async def h_overview(req):
    n = len(GALLERY)
    an = sum(1 for g in GALLERY if g["anim"])
    body = ('<h2>نظرة عامة</h2><div class="cards">'
            f'<div class="card"><b>{n}</b>استيكر متحوّل</div>'
            f'<div class="card"><b>{an}</b>متحرك</div>'
            f'<div class="card"><b>{n - an}</b>ثابت</div></div>'
            '<p style="color:#8a94a1">الاستيكرات المحفوظة هنا بتتمسح لو السيرفر عمل restart (الاستضافة المجانية).</p>')
    return page("نظرة عامة", "overview", body)


@need_login
async def h_stickers(req):
    if not GALLERY:
        body = "<h2>استيكرات</h2><p>لسه ماحولتش حاجة. ابعت استيكر للبوت.</p>"
    else:
        items = "".join(
            f'<div class="it"><div class="im"><img loading="lazy" src="/panel/file/{g["id"]}.webp"></div>'
            f'<small>{"متحرك" if g["anim"] else "ثابت"} • {g["size"]//1024}KB<br>{H.escape(g["src"])}</small>'
            f'<a class="btn" href="/panel/file/{g["id"]}.webp" download="sticker_{g["id"]}.webp">تحميل</a> '
            f'<form method="post" action="/panel/delete/{g["id"]}" style="display:inline"><button class="red">مسح</button></form></div>'
            for g in GALLERY)
        body = (f'<h2>استيكرات ({len(GALLERY)})</h2><div class="grid">{items}</div>'
                '<form method="post" action="/panel/clear" style="margin-top:20px"><button class="red">مسح الكل</button></form>')
    return page("استيكرات", "stickers", body)


@need_login
async def h_file(req):
    sid = re.sub(r"\D", "", req.match_info["id"])
    p = os.path.join(STORE, sid + ".webp")
    if not os.path.exists(p):
        raise web.HTTPNotFound()
    return web.FileResponse(p, headers={"Content-Type": "image/webp"})


@need_login
async def h_delete(req):
    sid = re.sub(r"\D", "", req.match_info["id"])
    GALLERY[:] = [g for g in GALLERY if g["id"] != sid]
    try:
        os.remove(os.path.join(STORE, sid + ".webp"))
    except OSError:
        pass
    raise web.HTTPFound("/panel/stickers")


@need_login
async def h_clear(req):
    for g in GALLERY:
        try:
            os.remove(os.path.join(STORE, g["id"] + ".webp"))
        except OSError:
            pass
    GALLERY.clear()
    raise web.HTTPFound("/panel/stickers")


async def h_root(req):
    raise web.HTTPFound("/panel")


async def main_async():
    if not TOKEN or not OWNER:
        raise SystemExit("BOT_TOKEN and ADMIN_ID required")
    app = Application.builder().token(TOKEN).updater(None).concurrent_updates(True).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("panel", panel_cmd))
    app.add_handler(CommandHandler("myid", myid))
    app.add_handler(MessageHandler(filters.Sticker.ALL, on_sticker))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    async def h_hook(req):
        if req.match_info["tok"] != TOKEN:
            raise web.HTTPNotFound()
        await app.update_queue.put(Update.de_json(await req.json(), app.bot))
        return web.Response(text="ok")

    w = web.Application()
    w.add_routes([
        web.get("/", h_root), web.get("/panel", need_login(h_overview)),
        web.get("/panel/login", h_login), web.get("/panel/logout", h_logout),
        web.get("/panel/overview", h_overview), web.get("/panel/stickers", h_stickers),
        web.get("/panel/file/{id}.webp", h_file),
        web.post("/panel/delete/{id}", h_delete), web.post("/panel/clear", h_clear),
        web.post("/{tok}", h_hook),
    ])
    async with app:
        await app.start()
        runner = web.AppRunner(w)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", int(E.get("PORT", "10000"))).start()
        if BASE_URL:
            await app.bot.set_webhook(f"{BASE_URL}/{TOKEN}", drop_pending_updates=True)
        log.info("up, base=%s", BASE_URL)
        await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main_async())
