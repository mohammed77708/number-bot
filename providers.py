"""Supplier adapters. Add a new supplier by subclassing Provider."""
import random, time, httpx


class Provider:
    name = "base"

    async def price_cents(self, country, service):
        """Supplier cost in USD cents, or None if unavailable."""
        raise NotImplementedError

    async def buy(self, country, service):
        """Return dict(order_id, phone) or None."""
        raise NotImplementedError

    async def get_code(self, order_id):
        """Return code string, or None if not arrived yet."""
        raise NotImplementedError

    async def cancel(self, order_id):
        """Cancel/refund at supplier if possible."""
        return None

    async def recent(self, order_id):
        """Optional: list of recent message texts on this number."""
        return []


class MockProvider(Provider):
    """Fake numbers for testing the bot. Costs nothing. Codes are fake."""
    name = "mock"

    def __init__(self):
        self.t = {}

    async def price_cents(self, country, service):
        return 25

    async def buy(self, country, service):
        oid = str(random.randint(10**6, 10**7))
        self.t[oid] = time.time()
        return {"order_id": oid, "phone": "+1555" + str(random.randint(1000000, 9999999))}

    async def get_code(self, order_id):
        if time.time() - self.t.get(order_id, time.time()) > 8:
            return str(random.randint(100000, 999999))
        return None


class FiveSimProvider(Provider):
    """5sim.net v1 API (https://5sim.net/docs). NOT tested against the live
    service: check the docs and test with the smallest balance first."""
    name = "fivesim"
    BASE = "https://5sim.net/v1"

    def __init__(self, key):
        self.h = {"Authorization": f"Bearer {key}", "Accept": "application/json"}

    async def _get(self, path):
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.get(self.BASE + path, headers=self.h)
            r.raise_for_status()
            return r.json()

    async def price_cents(self, country, service):
        data = await self._get(f"/guest/prices?country={country}&product={service}")
        try:
            ops = data[country][service]
            best = min((v["cost"] for v in ops.values() if v.get("count", 0) > 0), default=None)
        except (KeyError, TypeError):
            return None
        # 5sim prices are in rubles-like units on some accounts; CHECK your
        # account currency and fix this conversion before real use.
        return None if best is None else int(round(best * float(__import__("os").environ.get("FIVESIM_UNIT_TO_USD", "0.011")) * 100))

    async def buy(self, country, service):
        d = await self._get(f"/user/buy/activation/{country}/any/{service}")
        return {"order_id": str(d["id"]), "phone": d["phone"]}

    async def get_code(self, order_id):
        d = await self._get(f"/user/check/{order_id}")
        sms = d.get("sms") or []
        return sms[-1].get("code") if sms else None

    async def cancel(self, order_id):
        try:
            await self._get(f"/user/cancel/{order_id}")
        except Exception:
            pass


class FreePublicProvider(Provider):
    """Free PUBLIC numbers from getvirtualphonenumber.com (no key).
    Shared inboxes: anyone can read the codes. Often rejected by apps.
    Their terms forbid use for banks/payments/crypto/government/age-ID
    services, bulk/fake accounts and ban evasion: https://getvirtualphonenumber.com/terms"""
    name = "free"
    BASE = "https://getvirtualphonenumber.com/api/v1"

    def __init__(self):
        self.started = {}

    async def _get(self, path):
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.get(self.BASE + path)
            r.raise_for_status()
            return r.json()

    async def price_cents(self, country, service):
        d = await self._get(f"/numbers?country={country}&limit=20")
        return 0 if d.get("numbers") else None

    async def buy(self, country, service, exclude=None):
        d = await self._get(f"/numbers?country={country}&limit=20")
        skip = set(exclude or ())
        nums = [n for n in (d.get("numbers") or []) if n.get("number") and n["number"] not in skip]
        # freshest first: newest "added" date, then least used (fewer SMS = less picked over)
        nums.sort(key=lambda n: (str(n.get("added") or ""), -(n.get("sms_total") or 0)), reverse=True)
        if not nums:
            return None
        n = nums[0]["number"]
        self.started[n] = time.time()
        return {"order_id": n, "phone": n, "added": nums[0].get("added"), "sms_total": nums[0].get("sms_total")}

    async def get_code(self, order_id):
        from urllib.parse import quote
        import datetime
        d = await self._get(f"/sms?number={quote(order_id)}&limit=10")
        t0 = self.started.get(order_id, 0)
        for m in d.get("messages", []):
            try:
                ts = datetime.datetime.fromisoformat(m["received"].replace("Z", "+00:00")).timestamp()
            except Exception:
                continue
            if ts >= t0 - 5 and m.get("code"):
                return m["code"]
        return None


def _recent_free(self_unused=None):
    return None


async def _free_recent(self, order_id):
    from urllib.parse import quote
    d = await self._get(f"/sms?number={quote(order_id)}&limit=5")
    return [f"{m.get('service') or '?'}: {(m.get('text') or '')[:120]}" for m in d.get("messages", [])]


FreePublicProvider.recent = _free_recent


def make_provider(name, key):
    if name == "free":
        return FreePublicProvider()
    if name == "mock":
        return MockProvider()
    if name == "fivesim":
        return FiveSimProvider(key)
    raise SystemExit(f"Unknown PROVIDER {name}")
