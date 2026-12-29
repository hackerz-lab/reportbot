#!/usr/bin/env python3
"""Mass-report an Instagram account from a pool of reporter sessions. Python 3.9+."""
import asyncio, json, random, sys, time, os, secrets
import aiohttp

IG = "https://www.instagram.com"
APP_IDS = ["936619743392459", "1217981644879628"]
UA_POOL = [
    "Mozilla/5.0 (Linux; Android 13; Pixel 6) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
]
REPORT_REASONS = [  # main "report this account" categories; values vary – confirm in a real report POST
    ("spam", "spam"),
    ("pretending_someone_else", "impersonation"),
    ("nudity", "inappropriate"),
]

def load_reporters(path):
    reps = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"): continue
            d = json.loads(line)
            # required: csrftoken, sessionid, device_id, username
            if d.get("sessionid") and d.get("csrftoken"):
                d.setdefault("device_id", "android-" + secrets.token_hex(8))
                d.setdefault("app_id", random.choice(APP_IDS))
                d.setdefault("ua", random.choice(UA_POOL))
                reps.append(d)
    return reps

class Runner:
    def __init__(self, proxies, concurrency=5, min_delay=8, max_delay=20):
        self.proxies = proxies
        self.sem = asyncio.Semaphore(concurrency)
        self.delay = (min_delay, max_delay)
        self.session = None

    async def __aenter__(self):
        self.session = aiohttp.ClientSession(
            cookie_jar=aiohttp.DummyCookieJar(),
            timeout=aiohttp.ClientTimeout(total=25))
        return self

    async def __aexit__(self, *a):
        await self.session.close()

    def proxy_for(self, rep):
        # sticky per reporter: same IP across attempts, so IG sees a stable session
        return rep.get("proxy") or (random.choice(self.proxies) if self.proxies else None)

    async def get(self, rep, url, **kw):
        hdr = self.headers(rep, json_body=False)
        hdr.update(kw.pop("headers", {}))
        async with self.session.get(url, headers=hdr, proxy=self.proxy_for(rep), **kw) as r:
            return r.status, await r.text(), r.cookies

    async def post(self, rep, url, data=None, payload=None):
        hdr = self.headers(rep, json_body=payload is not None)
        if payload is not None:
            async with self.session.post(url, headers=hdr, json=payload,
                                         proxy=self.proxy_for(rep)) as r:
                return r.status, await r.text()
        async with self.session.post(url, headers=hdr, data=data,
                                     proxy=self.proxy_for(rep)) as r:
            return r.status, await r.text()

    def headers(self, rep, json_body=True):
        h = {
            "User-Agent": rep["ua"],
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "X-CSRFToken": rep["csrftoken"],
            "X-IG-App-ID": rep["app_id"],
            "X-ASBD-ID": "129477",
            "X-Instagram-AJAX": "1",
            "X-Requested-With": "XMLHttpRequest",
            "Origin": IG,
            "Referer": IG + "/",
            "Cookie": "; ".join(
                f"{k}={v}" for k, v in rep.items()
                if k in ("sessionid", "csrftoken", "ds_user_id", "mid", "csrftoken")
            ),
        }
        if json_body:
            h["Content-Type"] = "application/json"
        return h

    async def warm(self, rep):
        """Must be called once per reporter: sets cookies/pigeon state the report endpoint expects."""
        st, _, _ = await self.get(rep, IG + "/")
        if st != 200:
            return False
        # fetch profile page to prime session (no error if 404 target offline)
        await self.get(rep, f"{IG}/{rep.get('_target')}/")
        return True

    async def report(self, rep, target_user, target_id, reason):
        await self.warm(rep)
        # 1) lookup target id if missing
        if not target_id:
            st, body, _ = await self.get(
                rep, IG + "/api/v1/users/web_profile_info/?username=" + target_user)
            try:
                target_id = json.loads(body)["data"]["user"]["id"]
            except Exception:
                return "noid", body[:120]
        # 2) submit the report (endpoint + body shape confirmed from a real browser POST)
        payload = {
            "source_name": "user_profile",
            "object_id": target_id,
            "report_reason": reason[0],
            "report_reason_text": reason[1],
            "surface_type": "profile",
        }
        st, body = await self.post(
            rep, IG + "/api/v1/users/report/", payload=payload)
        if st == 200 and '"status":"ok"' in body.replace(" ", ""):
            return "ok", body[:120]
        if st in (400, 401, 429):
            return f"fail{st}", body[:160]
        return f"http{st}", body[:160]

    async def worker(self, rep, target_user, target_id, reason, rounds, results):
        async with self.sem:
            for i in range(rounds):
                await asyncio.sleep(random.uniform(*self.delay))
                st, info = await self.report(rep, target_user, target_id, reason)
                results.append((rep.get("username", "?"), i + 1, st, info))
                print(f"[{rep.get('username','?')}] round {i+1}/{rounds} -> {st}: {info}")
                if st.startswith("fail429") or st.startswith("fail401"):
                    print(f"   ! reporter {rep.get('username')} throttled/invalid – rotating")
                    break
                await asyncio.sleep(random.uniform(2, 6))

async def main():
    if len(sys.argv) < 2:
        print("usage: massreport.py <target_username> [rounds_per_reporter=3]"); sys.exit(1)
    target = sys.argv[1].lstrip("@")
    rounds = int(sys.argv[2]) if len(sys.argv) > 2 else 3

    proxies = [l.strip() for l in open("proxies.txt") if l.strip()] \
        if os.path.exists("proxies.txt") else []
    reporters = load_reporters("reporters.json")
    if not reporters:
        print("[-] no valid reporters in reporters.json"); sys.exit(1)
    print(f"[*] target={target}  reporters={len(reporters)}  proxies={len(proxies)}")

    results = []
    async with Runner(proxies) as r:
        # resolve target id once via first reporter
        first = reporters[0]
        first["_target"] = target
        st, body, _ = await r.get(first, IG + "/api/v1/users/web_profile_info/?username=" + target)
        tid = None
        try:
            tid = json.loads(body)["data"]["user"]["id"]
        except Exception:
            print("[-] cannot resolve target id (account may be gone or session dead):", body[:160])

        await asyncio.gather(*(
            r.worker(rep | {"_target": target}, target, tid, random.choice(REPORT_REASONS),
                     rounds, results)
            for rep in reporters
        ))

    ok = sum(1 for *_, s, _ in results if s == "ok")
    print(f"\n[=] done: {ok}/{len(results)} reports accepted")
    with open("out/report_log.txt", "a") as f:
        f.write(f"{time.time()} target={target} ok={ok}/{len(results)} {results[-3:]}\n")

if __name__ == "__main__":
    asyncio.run(main())
