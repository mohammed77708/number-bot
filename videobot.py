"""Bot #3 - public AI video bot (benign prompts only).

Pipeline: text -> image (FLUX.1-schnell Space) -> short video (Wan 2.2 Space),
both through free Hugging Face ZeroGPU Spaces using the owner's HF token.
Per-user daily limit, global daily guard, simple content filter.
"""
import os, re, json, asyncio, logging, datetime, unicodedata, threading
from zoneinfo import ZoneInfo
from telegram import Update, InlineKeyboardButton as B, InlineKeyboardMarkup as M
from telegram.ext import (Application, CommandHandler, CallbackQueryHandler,
                          MessageHandler, filters, ContextTypes)

E = os.environ
TOKEN = E.get("BOT_TOKEN", "")
HF_TOKEN = E.get("HF_TOKEN", "")
OWNER = int(E.get("ADMIN_ID", "0") or 0)
USER_LIMIT = int(E.get("USER_DAILY_LIMIT", "4"))
GLOBAL_LIMIT = int(E.get("GLOBAL_DAILY_LIMIT", "8"))
PUBLIC_OPEN = E.get("PUBLIC_OPEN", "0") == "1"
STATE_FILE = E.get("VIDEO_STATE_FILE", "video_state.json")
TZ = ZoneInfo("Africa/Cairo")
IMG_SPACE = "black-forest-labs/FLUX.1-schnell"
VID_SPACE = "zerogpu-aoti/wan2-2-fp8da-aoti-faster"

logging.basicConfig(level=logging.WARNING)
log = logging.getLogger("videobot")

STYLES = {
    "rel": ("🕌 رسوم دينية هادية", "peaceful islamic animated illustration, mosque, lanterns, soft golden light, geometric patterns, no people faces, calm"),
    "kid": ("🧸 كرتون أطفال", "cute colorful kids cartoon, 3d animated style, friendly characters, bright happy colors"),
    "real": ("🎥 واقعي", "realistic cinematic footage, natural lighting, high detail"),
    "anime": ("🌸 أنمي", "anime style animation, vibrant colors, detailed background"),
    "nature": ("🌿 طبيعة", "beautiful nature scenery, cinematic, soft light, peaceful"),
    "space": ("🚀 فضاء", "space scene, stars, planets, glowing nebula, cinematic"),
    "free": ("✨ حر (من غير ستايل)", ""),
}

# ---- content filter (not perfect; blocks obvious sexual / hateful / violent / disrespectful-religious prompts)
BAD_EN = r"""sex|porn|nude|naked|nsfw|erotic|boob|breast|genital|penis|vagina|fetish|hentai|xxx|strip(per|tease)|orgy|rape|molest|lingerie|bikini|topless|
nazi|hitler|white power|kkk|genocide|slur|terroris|isis|jihadi|suicide|self.?harm|gore|behead|murder|torture|child.?abuse|loli|
prophet muhammad|allah face|face of god|jesus face|draw god|depict god"""
BAD_AR = ["سكس", "جنس", "عاري", "عارية", "عريان", "اباحي", "إباحي", "نيك", "شرج", "طيز", "بزاز", "صدر عاري", "قحبة", "شرموط", "متناك", "زب", "كس ", "كسم", "ملابس داخلية",
          "بكيني", "اغتصاب", "تحرش", "داعش", "ارهاب", "إرهاب", "قتل", "ذبح", "تعذيب", "انتحار", "هتلر", "نازي", "عنصري",
          "صورة النبي", "وش النبي", "وجه النبي", "رسم النبي", "شكل الله", "وش الله", "صورة الله", "رسم الله", "وجه الله", "الصحابة وشوش"]
BAD_RE = re.compile("|".join(x.strip() for x in BAD_EN.replace("\n", "").split("|") if x.strip()), re.I)


def norm(t):
    t = unicodedata.normalize("NFKC", t).lower()
    t = re.sub(r"[\u064B-\u065F\u0640]", "", t)  # tashkeel, tatweel
    t = t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ى", "ي").replace("ة", "ه")
    return t


BAD_AR_N = [norm(x) for x in BAD_AR]


def is_bad(text):
    n = norm(text)
    squeezed = re.sub(r"[\s\.\-_*]+", "", n)
    if BAD_RE.search(n) or BAD_RE.search(squeezed):
        return True
    return any(w in n for w in BAD_AR_N)


# ---- usage state
LOCK = threading.Lock()


def today():
    return datetime.datetime.now(TZ).strftime("%Y-%m-%d")


def load():
    try:
        s = json.load(open(STATE_FILE))
    except Exception:
        s = {}
    if s.get("day") != today():
        s = {"day": today(), "users": {}, "total": 0, "hf_out": False}
    return s


def save(s):
    json.dump(s, open(STATE_FILE, "w"))


def reserve(uid, cost=1):
    """returns None if allowed (and counts it), or a reason string."""
    with LOCK:
        s = load()
        if s["hf_out"]:
            return "global"
        if uid != OWNER:
            if s["users"].get(str(uid), 0) >= USER_LIMIT:
                return "user"
            if s["total"] + cost > GLOBAL_LIMIT:
                return "global"
        s["users"][str(uid)] = s["users"].get(str(uid), 0) + 1
        s["total"] += cost
        save(s)
        return None


def refund(uid, cost=1, hf_out=False):
    with LOCK:
        s = load()
        s["users"][str(uid)] = max(0, s["users"].get(str(uid), 1) - 1)
        s["total"] = max(0, s["total"] - cost)
        if hf_out:
            s["hf_out"] = True
        save(s)


def left(uid):
    s = load()
    return max(0, USER_LIMIT - s["users"].get(str(uid), 0))



FORMATS = {
    "v": ("📱 تيك توك / ريلز / شورتس (طولي 9:16)", (480, 832)),
    "h": ("🖥 يوتيوب (عرضي 16:9)", (832, 480)),
    "sq": ("⬛ إنستجرام بوست (مربع 1:1)", (640, 640)),
}
LENGTHS = {
    "1": ("⏱ قصير ~3 ثواني (كليب واحد)", 1),
    "2": ("⏱ ~6 ثواني (كليبين ورا بعض، بياخد وقت أطول)", 2),
}
VOICES = {"off": "🔇 من غير صوت", "fish": "🎙 تعليق صوتي (Fish Audio)", "eleven": "🎙 تعليق صوتي (ElevenLabs)"}
FISH_KEY = E.get("FISH_API_KEY", "")
ELEVEN_KEY = E.get("ELEVEN_API_KEY", "")
ELEVEN_VOICE = E.get("ELEVEN_VOICE_ID", "JBFqnCBsd6RMkjVDRZzb")

MSG_USER = "خلصت فيديوهاتك النهارده يا باشا 🙏 جرب بكرة وهتلاقي {n} فيديوهات جداد."
MSG_GLOBAL = "البوت خلّص طاقته المجانية النهارده 😅 جرب بكرة بإذن الله."
MSG_BAD = "آسف، مقدرش أعمل الفكرة دي. جرب فكرة تانية مناسبة للكل 🌷"
MSG_FAIL = "حصلت مشكلة وأنا بعمل الفيديو، ماتحسبتش عليك. جرب تاني كمان شوية 🙏"
WELCOME = ("أهلاً بيك! 🎬 أنا بعمل فيديوهات قصيرة بالذكاء الاصطناعي.\n"
           "اظبط الاختيارات من الأزرار، وبعدين اكتب فكرتك (عربي أو إنجليزي).\n\n"
           "⚠️ الحقيقة: الموديلات المجانية بتطلع كليبات قصيرة (٣ ثواني للكليب)، "
           f"ولكل واحد {USER_LIMIT} فيديوهات في اليوم، والفيديو بياخد حوالي دقيقة أو اتنين. "
           "مفيش نشر أوتوماتيك: البوت بيطلعلك الملف بالمقاس المناسب وانت بتنزله بنفسك.")


def cfg(c):
    d = c.user_data
    d.setdefault("style", "free"); d.setdefault("fmt", "v"); d.setdefault("len", "1"); d.setdefault("voice", "off")
    return d


def summary(c):
    d = cfg(c)
    return (f"الاختيارات الحالية:\n🎨 {STYLES[d['style']][0]}\n📐 {FORMATS[d['fmt']][0]}\n"
            f"{LENGTHS[d['len']][0]}\n{VOICES[d['voice']]}\n\nاكتب فكرة الفيديو دلوقتي ✍️")


def main_kb():
    return M([[B("🎨 الستايل", callback_data="m:style"), B("📐 المنصة/المقاس", callback_data="m:fmt")],
              [B("⏱ المدة", callback_data="m:len"), B("🎙 الصوت", callback_data="m:voice")]])


def sub_kb(kind, owner=False):
    src = {"style": STYLES, "fmt": FORMATS, "len": LENGTHS, "voice": VOICES}[kind]
    if kind == "voice" and not owner:
        src = {k: v for k, v in VOICES.items() if k != "eleven"}
    items = [(k, v[0] if isinstance(v, tuple) else v) for k, v in src.items()]
    rows, cur = [], []
    for k, label in items:
        cur.append(B(label, callback_data=f"{kind}:{k}"))
        if len(cur) == (2 if kind == "style" else 1):
            rows.append(cur); cur = []
    if cur:
        rows.append(cur)
    return M(rows)


def mk_client(space):
    from gradio_client import Client
    import inspect
    params = inspect.signature(Client.__init__).parameters
    kw = {}
    if HF_TOKEN:
        kw["token" if "token" in params else "hf_token"] = HF_TOKEN
    return Client(space, **kw)


def to_english(t):
    if not re.search(r"[\u0600-\u06FF]", t):
        return t
    try:
        from deep_translator import GoogleTranslator
        return GoogleTranslator(source="auto", target="en").translate(t) or t
    except Exception as e:
        log.warning("translate failed: %s", e)
        return t


def ffmpeg():
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def run(*a):
    import subprocess
    r = subprocess.run([ffmpeg(), "-y", "-loglevel", "error", *a], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError("ffmpeg: " + r.stderr[-200:])


def audio_len(p):
    import subprocess
    r = subprocess.run([ffmpeg(), "-i", p], capture_output=True, text=True)
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0


def fish_tts(text, out):
    import requests
    r = requests.post("https://api.fish.audio/v1/tts",
                      headers={"Authorization": "Bearer " + FISH_KEY, "model": "s2.1-pro-free",
                               "Content-Type": "application/json"},
                      json={"text": text, "format": "mp3"}, timeout=120)
    if r.status_code != 200:
        raise RuntimeError(f"fish {r.status_code}")
    open(out, "wb").write(r.content)


def eleven_tts(text, out):
    import requests
    r = requests.post(f"https://api.elevenlabs.io/v1/text-to-speech/{ELEVEN_VOICE}",
                      headers={"xi-api-key": ELEVEN_KEY, "Content-Type": "application/json"},
                      json={"text": text, "model_id": "eleven_multilingual_v2"}, timeout=120)
    if r.status_code != 200:
        raise RuntimeError(f"eleven {r.status_code}")
    open(out, "wb").write(r.content)


def tts(text, out, which, owner=False):
    order = [which] + [x for x in ("fish", "eleven") if x != which]
    if not owner:
        order = [x for x in order if x == "fish"]  # ElevenLabs free output is non-commercial: owner only
    last = None
    for w in order:
        if (w == "fish" and not FISH_KEY) or (w == "eleven" and not ELEVEN_KEY):
            continue
        try:
            (fish_tts if w == "fish" else eleven_tts)(text, out)
            return
        except Exception as e:
            last = e
    raise RuntimeError("tts failed: %s" % last)


def one_clip(vc, img_path, prompt, style):
    from gradio_client import handle_file
    out = vc.predict(handle_file(img_path), f"{prompt}, smooth natural motion, {style}".strip(", "), 6,
                     "blurry, low quality, watermark, text, deformed", 3.0, 1, 1, 42, True,
                     api_name="/generate_video")
    vid = out[0]
    if isinstance(vid, dict):
        vid = vid.get("video") or vid.get("path")
    return vid


def make_video(prompt, d, narration=None, owner=False):
    import tempfile
    from gradio_client import Client
    en = to_english(prompt)
    if is_bad(en):
        raise ValueError("bad")
    if narration and is_bad(narration):
        raise ValueError("bad")
    style = STYLES[d["style"]][1]
    w, h = FORMATS[d["fmt"]][1]
    full = f"{en}, {style}".strip(", ")
    ic = mk_client(IMG_SPACE)
    img, _ = ic.predict(full, 0, True, w, h, 4, api_name="/infer")
    img_path = img["path"] if isinstance(img, dict) else img
    vc = mk_client(VID_SPACE)
    tmp = tempfile.mkdtemp()
    clips = [one_clip(vc, img_path, en, style)]
    if LENGTHS[d["len"]][1] == 2:
        last = os.path.join(tmp, "last.png")
        run("-sseof", "-0.2", "-i", clips[0], "-frames:v", "1", last)
        clips.append(one_clip(vc, last, en, style))
    if len(clips) == 2:
        joined = os.path.join(tmp, "joined.mp4")
        run("-i", clips[0], "-i", clips[1], "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map", "[v]", "-an", joined)
    else:
        joined = clips[0]
    if not narration:
        return joined
    mp3 = os.path.join(tmp, "n.mp3")
    tts(narration, mp3, d["voice"], owner)
    dur = min(max(audio_len(mp3), audio_len(joined), 3.0), 14.0)
    out = os.path.join(tmp, "final.mp4")
    run("-stream_loop", "-1", "-i", joined, "-i", mp3, "-t", f"{dur:.2f}", "-map", "0:v", "-map", "1:a",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-af", "apad", out)
    return out


SEM = asyncio.Semaphore(1)


CLOSED = "البوت لسه في مرحلة التجربة وهيفتح للكل قريب 🙏 ارجع بعدين."


def closed(u):
    return not PUBLIC_OPEN and u.effective_user.id != OWNER


async def start(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if closed(u):
        await u.message.reply_text(CLOSED)
        return
    cfg(c)
    await u.message.reply_text(WELCOME, reply_markup=main_kb())
    await u.message.reply_text(summary(c))


async def quota(u: Update, c: ContextTypes.DEFAULT_TYPE):
    uid = u.effective_user.id
    n = "∞" if uid == OWNER else left(uid)
    await u.message.reply_text(f"باقيلك النهارده: {n} فيديو")


async def menu(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if closed(u):
        await u.message.reply_text(CLOSED)
        return
    cfg(c)
    await u.message.reply_text(summary(c), reply_markup=main_kb())


async def cb(u: Update, c: ContextTypes.DEFAULT_TYPE):
    q = u.callback_query
    await q.answer()
    if closed(u):
        return
    kind, val = q.data.split(":", 1)
    d = cfg(c)
    if kind == "m":
        await q.message.reply_text("اختار:", reply_markup=sub_kb(val, u.effective_user.id == OWNER))
        return
    if kind == "voice" and ((val == "fish" and not FISH_KEY and not (ELEVEN_KEY and u.effective_user.id == OWNER)) or (val == "eleven" and not ELEVEN_KEY)):
        await q.message.reply_text("التعليق الصوتي لسه مش متفعّل. كمّل من غيره دلوقتي 🙏")
        return
    if kind == "voice" and val == "eleven" and u.effective_user.id != OWNER:
        return
    d[kind] = val
    await q.message.reply_text("تمام ✅\n" + summary(c), reply_markup=main_kb())


async def text(u: Update, c: ContextTypes.DEFAULT_TYPE):
    uid = u.effective_user.id
    if closed(u):
        await u.message.reply_text(CLOSED)
        return
    d = cfg(c)
    p = (u.message.text or "").strip()
    if not p or len(p) > 300:
        await u.message.reply_text("اكتب فكرة قصيرة (أقل من 300 حرف).")
        return
    if is_bad(p):
        await u.message.reply_text(MSG_BAD)
        c.user_data.pop("pending", None)
        return
    narr = None
    if d["voice"] != "off":
        if "pending" not in c.user_data:
            c.user_data["pending"] = p
            await u.message.reply_text("🎙 اكتب النص اللي عايزه يتقال في الفيديو (أقصى ١٥٠ حرف).\nأو ابعت نقطة . عشان البوت يقرأ الفكرة نفسها.")
            return
        idea = c.user_data.pop("pending")
        narr = idea if p == "." else p
        p = idea
        if len(narr) > 150:
            await u.message.reply_text("النص طويل، أقصى ١٥٠ حرف. ابعت فكرتك من الأول.")
            return
    cost = LENGTHS[d["len"]][1]
    why = reserve(uid, cost)
    if why:
        await u.message.reply_text(MSG_USER.format(n=USER_LIMIT) if why == "user" else MSG_GLOBAL)
        return
    wait = await u.message.reply_text("⏳ شغال على الفيديو بتاعك، استنى دقيقة أو اتنين...")
    dd = dict(d)
    try:
        async with SEM:
            path = await asyncio.wait_for(asyncio.to_thread(make_video, p, dd, narr, uid == OWNER), 600)
        with open(path, "rb") as f:
            await u.message.reply_video(f, caption="جاهز! 🎬 " + ("" if uid == OWNER else f"باقيلك {left(uid)} النهارده"))
    except ValueError:
        refund(uid, cost)
        await u.message.reply_text(MSG_BAD)
    except Exception as e:
        msg = str(e).lower()
        out = any(x in msg for x in ("quota", "exceeded", "zerogpu", "gpu"))
        log.warning("gen failed: %s", str(e)[:200])
        refund(uid, cost, hf_out=out)
        await u.message.reply_text(MSG_GLOBAL if out else MSG_FAIL)
    finally:
        try:
            await wait.delete()
        except Exception:
            pass


def main():
    asyncio.set_event_loop(asyncio.new_event_loop())
    app = Application.builder().token(TOKEN).concurrent_updates(True).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("menu", menu))
    app.add_handler(CommandHandler("quota", quota))
    app.add_handler(CallbackQueryHandler(cb, pattern="^(m|style|fmt|len|voice):"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text))
    url = E.get("WEBHOOK_URL") or E.get("RENDER_EXTERNAL_URL")
    if url:
        app.run_webhook(listen="0.0.0.0", port=int(E.get("PORT", 10000)), url_path=TOKEN,
                        webhook_url=f"{url.rstrip('/')}/{TOKEN}", drop_pending_updates=True)
    else:
        app.run_polling()


if __name__ == "__main__":
    main()
