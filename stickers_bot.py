"""Bot #3 - Telegram sticker -> WhatsApp sticker converter (owner only).

Send a sticker (or a sticker pack link). Get back 512x512 .webp files that
fit WhatsApp's limits: static < 100KB, animated < 500KB.
"""
import os, io, re, gzip, json, shutil, zipfile, logging, asyncio, tempfile, subprocess
from PIL import Image
from telegram import Update, InlineKeyboardButton as B, InlineKeyboardMarkup as M
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, filters, ContextTypes
import time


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
SETTINGS = {"pack": MAX_PACK}
PAGE = 6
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
        "لوحة التحكم: اكتب /panel.", reply_markup=menu()
    )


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
    stickers = ss.stickers[:SETTINGS['pack']]
    note = f" (أول {SETTINGS['pack']} من {len(ss.stickers)})" if len(ss.stickers) > SETTINGS['pack'] else ""
    wait = await m.reply_text(f"⏳ بحوّل الباك «{ss.title}»: {len(stickers)} استيكر{note}...")
    asyncio.create_task(do_pack(m, ctx, ss, stickers, wait))


async def myid(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(str(update.effective_user.id))


# ------------------------------------------------------------------ in-bot panel
def menu():
    return M([[B("🎞 استيكرات", callback_data="st:0"), B("⚙️ إعدادات", callback_data="cfg")],
              [B("ℹ️ مساعدة", callback_data="help")]])


def fmt(g):
    return f"{'🎬' if g['anim'] else '🖼'} {g['size']//1024}KB • {time.strftime('%H:%M', time.localtime(g['ts']))}"


def stickers_view(page):
    n = len(GALLERY)
    if not n:
        return "🎞 استيكرات\nلسه ماحولتش حاجة. ابعت استيكر أو لينك باك.", M([[B("🏠 القايمة", callback_data="home")]])
    pages = (n + PAGE - 1) // PAGE
    page = max(0, min(page, pages - 1))
    rows = [[B(fmt(g), callback_data=f"g:{g['id']}")] for g in GALLERY[page * PAGE:(page + 1) * PAGE]]
    nav = []
    if page > 0:
        nav.append(B("◀️", callback_data=f"st:{page-1}"))
    if page < pages - 1:
        nav.append(B("▶️", callback_data=f"st:{page+1}"))
    if nav:
        rows.append(nav)
    rows.append([B("🗑 امسح الكل", callback_data="clr"), B("🏠 القايمة", callback_data="home")])
    return f"🎞 استيكراتك ({n}) — صفحة {page+1}/{pages}\nاضغط على واحد يترسلك.", M(rows)


def cfg_view():
    p = SETTINGS["pack"]
    return (f"⚙️ إعدادات\nأقصى عدد استيكرات في الباك: {p}\n(واتساب بيقبل من 3 لـ 30)",
            M([[B(f"{'✅ ' if p == v else ''}{v}", callback_data=f"pk:{v}") for v in (10, 20, 30)],
               [B("🏠 القايمة", callback_data="home")]]))


HELP = ("ℹ️ ابعت استيكر أو لينك باك (t.me/addstickers/...). بيرجعلك .webp 512x512 لواتساب "
        "(ثابت <100KB، متحرك <500KB). ضيفه لواتساب عن طريق تطبيق Sticker Maker، والباك لازم فيه 3 على الأقل. "
        "الاستيكرات المحفوظة هنا بتتمسح لو السيرفر عمل restart.")


async def panel_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    await update.message.reply_text("🎛 لوحة التحكم", reply_markup=menu())


async def on_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q.from_user.id != OWNER:
        return await q.answer("خاص.", show_alert=True)
    d = q.data
    await q.answer()
    try:
        if d == "home":
            return await q.edit_message_text("🎛 لوحة التحكم", reply_markup=menu())
        if d == "help":
            return await q.edit_message_text(HELP, reply_markup=M([[B("🏠 القايمة", callback_data="home")]]))
        if d == "cfg":
            t, k = cfg_view()
            return await q.edit_message_text(t, reply_markup=k)
        if d.startswith("pk:"):
            SETTINGS["pack"] = int(d[3:])
            t, k = cfg_view()
            return await q.edit_message_text(t, reply_markup=k)
        if d.startswith("st:"):
            t, k = stickers_view(int(d[3:]))
            return await q.edit_message_text(t, reply_markup=k)
        if d.startswith("g:"):
            g = next((x for x in GALLERY if x["id"] == d[2:]), None)
            if not g:
                return await q.message.reply_text("الاستيكر ده اتمسح.")
            await q.message.reply_document(open(os.path.join(STORE, g["id"] + ".webp"), "rb"),
                                           filename=f"sticker_{g['id']}.webp", caption=fmt(g),
                                           reply_markup=M([[B("🗑 امسحه", callback_data=f"d:{g['id']}")]]))
            return
        if d.startswith("d:"):
            GALLERY[:] = [x for x in GALLERY if x["id"] != d[2:]]
            try:
                os.remove(os.path.join(STORE, d[2:] + ".webp"))
            except OSError:
                pass
            return await q.edit_message_caption("🗑 اتمسح.")
        if d == "clr":
            return await q.edit_message_text("متأكد تمسح كل الاستيكرات المحفوظة؟",
                                             reply_markup=M([[B("✅ أيوه امسح", callback_data="clr2"), B("لأ", callback_data="st:0")]]))
        if d == "clr2":
            for g in GALLERY:
                try:
                    os.remove(os.path.join(STORE, g["id"] + ".webp"))
                except OSError:
                    pass
            GALLERY.clear()
            return await q.edit_message_text("🗑 اتمسحوا كلهم.", reply_markup=M([[B("🏠 القايمة", callback_data="home")]]))
    except Exception:
        log.exception("callback failed")


def main():
    if not TOKEN or not OWNER:
        raise SystemExit("BOT_TOKEN and ADMIN_ID required")
    app = Application.builder().token(TOKEN).concurrent_updates(True).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("panel", panel_cmd))
    app.add_handler(CommandHandler("menu", panel_cmd))
    app.add_handler(CommandHandler("myid", myid))
    app.add_handler(CallbackQueryHandler(on_cb))
    app.add_handler(MessageHandler(filters.Sticker.ALL, on_sticker))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    url = E.get("WEBHOOK_URL") or E.get("RENDER_EXTERNAL_URL")
    if url:
        app.run_webhook(listen="0.0.0.0", port=int(E.get("PORT", 10000)), url_path=TOKEN,
                        webhook_url=f"{url.rstrip('/')}/{TOKEN}", drop_pending_updates=True)
    else:
        app.run_polling()


if __name__ == "__main__":
    main()
