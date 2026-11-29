"""Novel finder: searches only free, openly downloadable books (archive.org items that are not
lending-restricted, and Project Gutenberg through its public Gutendex API when reachable)."""
import asyncio
import httpx

IA_SEARCH = "https://archive.org/advancedsearch.php"
IA_META = "https://archive.org/metadata/"
IA_DL = "https://archive.org/download/"
GUT = "https://gutendex.com/books"
PREF = ("epub", "pdf", "txt")  # preferred order when choosing a file
MAX_BYTES = 49 * 1024 * 1024  # Telegram bot upload limit is 50 MB


def _arabic(s):
    return any("\u0600" <= ch <= "\u06ff" for ch in s)


async def _ia_files(cl, ident):
    try:
        r = await cl.get(IA_META + ident)
        d = r.json()
    except Exception:
        return None
    if d.get("is_dark") or (d.get("metadata") or {}).get("access-restricted-item") == "true":
        return None
    best = {}
    for f in d.get("files", []):
        n = f.get("name", "")
        ext = n.rsplit(".", 1)[-1].lower()
        if ext in PREF and f.get("source") in ("original", "derivative") and "_text" not in n and not n.endswith("_djvu.txt"):
            size = int(f.get("size") or 0)
            if 0 < size <= MAX_BYTES and ext not in best:
                best[ext] = {"url": IA_DL + ident + "/" + httpx.URL(n).raw_path.decode().lstrip("/"), "ext": ext, "size": size, "name": n}
    return [best[e] for e in PREF if e in best] or None


async def search_ia(cl, q, limit=12):
    qq = f'(title:({q}) OR creator:({q})) AND mediatype:texts AND NOT access-restricted-item:true AND NOT collection:(inlibrary OR printdisabled)'
    params = {"q": qq, "fl[]": ["identifier", "title", "creator", "language"], "rows": limit, "output": "json", "sort[]": "downloads desc"}
    r = await cl.get(IA_SEARCH, params=params)
    docs = r.json()["response"]["docs"]
    files = await asyncio.gather(*[_ia_files(cl, d["identifier"]) for d in docs])
    out = []
    for d, f in zip(docs, files):
        if f:
            cr = d.get("creator")
            cr = ", ".join(cr) if isinstance(cr, list) else (cr or "")
            out.append({"title": str(d.get("title", d["identifier"]))[:80], "author": cr[:50], "src": "archive.org",
                        "id": d["identifier"], "files": f})
    return out


async def search_gut(cl, q, limit=6):
    try:
        r = await cl.get(GUT, params={"search": q})
        res = r.json()["results"][:limit]
    except Exception:
        return []
    out = []
    for b in res:
        fm = b.get("formats", {})
        files = []
        for ext, keys in (("epub", ("application/epub+zip",)), ("txt", ("text/plain; charset=utf-8", "text/plain; charset=us-ascii", "text/plain"))):
            for k in keys:
                if k in fm:
                    files.append({"url": fm[k], "ext": ext, "size": 0, "name": f"{b['id']}.{ext}"})
                    break
        if files:
            au = ", ".join(a["name"] for a in b.get("authors", []))
            out.append({"title": b["title"][:80], "author": au[:50], "src": "gutenberg", "id": str(b["id"]), "files": files})
    return out


async def search(q):
    async with httpx.AsyncClient(timeout=25, follow_redirects=True) as cl:
        a, g = await asyncio.gather(search_ia(cl, q), search_gut(cl, q), return_exceptions=True)
    res = (g if isinstance(g, list) else []) + (a if isinstance(a, list) else [])
    return res[:15]


async def download(url, ext, name):
    """Returns (bytes, filename)."""
    async with httpx.AsyncClient(timeout=120, follow_redirects=True) as cl:
        r = await cl.get(url)
        r.raise_for_status()
        if len(r.content) > MAX_BYTES:
            raise ValueError("too big")
        return r.content, name if name.lower().endswith(ext) else name + "." + ext
