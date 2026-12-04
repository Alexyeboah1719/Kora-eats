"""Zero-dependency load tester for the KORA EATS API.

    python -m scripts.load_test --url http://localhost:8000 --users 50 --seconds 60

Simulates three traffic mixes against a STAGING deployment (never production):
  browse  GET /api/home, /api/categories, /api/menu-items   (read-heavy, anonymous)
  search  GET /api/menu-items?q=jollof                      (the heaviest query path)
  auth    POST /api/auth/login with bad credentials         (bcrypt + rate-limit path)

Reports requests/sec, status histogram and p50/p95/p99 latency so you can see
exactly where the app bends before real users find it. Pair with the admin
Monitoring dashboard (/api/admin/performance) to watch server-side numbers.
"""
import argparse
import asyncio
import random
import statistics
import time

import httpx

BROWSE = [
    ("GET", "/api/home"),
    ("GET", "/api/categories"),
    ("GET", "/api/menu-items?limit=20"),
    ("GET", "/api/vendors"),
]
SEARCH = [
    ("GET", "/api/menu-items?q=jollof"),
    ("GET", "/api/menu-items?q=banku&sort=price_asc"),
    ("GET", "/api/search/natural?text=spicy%20food"),
]
AUTH_PATH = "/api/auth/login"


async def worker(client: httpx.AsyncClient, deadline: float, lat: list, codes: dict) -> None:
    while time.monotonic() < deadline:
        pick = random.random()
        body = None
        if pick < 0.55:
            method, path = random.choice(BROWSE)
        elif pick < 0.8:
            method, path = random.choice(SEARCH)
        else:
            method, path = "POST", AUTH_PATH
            body = {"email": f"load{random.randint(0, 9999)}@example.com", "password": "WrongPass123"}
        t0 = time.perf_counter()
        try:
            r = await client.request(method, path, json=body)
            codes[r.status_code] = codes.get(r.status_code, 0) + 1
        except Exception:
            codes["conn_error"] = codes.get("conn_error", 0) + 1
        lat.append((time.perf_counter() - t0) * 1000)
        await asyncio.sleep(random.uniform(0.05, 0.4))          # think time between requests


def pct(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    return sorted_vals[min(len(sorted_vals) - 1, int(len(sorted_vals) * p / 100))]


async def main() -> None:
    ap = argparse.ArgumentParser(description="Load-test the KORA EATS API")
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--users", type=int, default=50, help="concurrent virtual users")
    ap.add_argument("--seconds", type=int, default=60, help="test duration")
    ap.add_argument("--timeout", type=float, default=15.0)
    args = ap.parse_args()

    lat: list[float] = []
    codes: dict = {}
    deadline = time.monotonic() + args.seconds
    limits = httpx.Limits(max_connections=args.users * 2, max_keepalive_connections=args.users)
    async with httpx.AsyncClient(base_url=args.url, timeout=args.timeout, limits=limits,
                                 headers={"User-Agent": "kora-loadtest/1.0"}) as client:
        await asyncio.gather(*[worker(client, deadline, lat, codes) for _ in range(args.users)])

    lat.sort()
    total = len(lat)
    dur = args.seconds
    print(f"\n{'=' * 60}\nLoad test: {args.users} users for {dur}s against {args.url}\n{'=' * 60}")
    print(f"Requests: {total}  ({total / dur:.1f} req/s)")
    print("Status codes: " + ", ".join(f"{k}={v}" for k, v in sorted(codes.items(), key=lambda x: str(x[0]))))
    if lat:
        print(f"Latency ms — avg {statistics.mean(lat):.0f} | p50 {pct(lat, 50):.0f} | "
              f"p95 {pct(lat, 95):.0f} | p99 {pct(lat, 99):.0f} | max {lat[-1]:.0f}")
    errors = sum(v for k, v in codes.items() if k == "conn_error" or (isinstance(k, int) and k >= 500))
    print(f"Server/conn errors: {errors} ({errors / max(total, 1):.1%})")
    print("\nWatch /admin/performance during the run for server-side p95, pool and CPU numbers.\n")


if __name__ == "__main__":
    asyncio.run(main())
