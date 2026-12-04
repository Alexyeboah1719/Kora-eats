"""Work out where a sign-in came from: a short device summary (from the User-Agent)
and a coarse location (CDN geo headers first, then an IP geolocation lookup).

Everything here fails soft — audit logging must never break a login. Location is
best-effort: private/unknown IPs and lookup failures simply record no location.
"""
import ipaddress
import time
from urllib.parse import unquote

import requests
from user_agents import parse as parse_user_agent

GEO_LOOKUP_URL = "https://ipwho.is/{ip}"
LOOKUP_TIMEOUT = 1.5          # seconds; login shouldn't wait on a third party for long
CACHE_TTL = 86400             # 24h for successful lookups
MISS_TTL = 300                # 5min for failures, so a down service isn't hammered
_MAX_CACHE = 5000

_cache: dict[str, tuple[float, str | None]] = {}

_GENERIC = {"Other", "Spider", "Generic Smartphone", "Generic Tablet"}


def device_summary(user_agent: str | None) -> str | None:
    """'iPhone · iOS · Mobile Safari' style summary for the admin audit view."""
    if not user_agent or not user_agent.strip():
        return None
    try:
        ua = parse_user_agent(user_agent)
    except Exception:
        return user_agent[:120]
    device, os_, browser = ua.device.family, ua.os.family, ua.browser.family
    major = ua.browser.version[0] if ua.browser.version else None
    parts = []
    label = device if device not in _GENERIC else None
    if label:
        parts.append(label)
    if os_ not in _GENERIC and os_ != label:
        parts.append(os_)
    if browser not in _GENERIC:
        parts.append(f"{browser} {major}" if major else browser)
    return " · ".join(parts)[:120] or "Unknown device"


def _from_headers(headers) -> str | None:
    """Geo headers set by CDNs/proxies in front of the app (Cloudflare, Vercel, CloudFront)."""
    if not headers:
        return None
    try:
        h = {k.lower(): v for k, v in headers.items()}
    except AttributeError:
        return None

    def get(*names):
        for n in names:
            v = h.get(n.lower())
            if v:
                return unquote(str(v)).strip()
        return None

    country = get("cf-ipcountry", "x-vercel-ip-country", "cloudfront-viewer-country")
    if country in ("XX", "T1"):      # Cloudflare: unknown / Tor
        country = None
    city = get("cf-ipcity", "x-vercel-ip-city", "cloudfront-viewer-city")
    if city and country:
        return f"{city}, {country}"
    return country or city


def location_summary(ip: str | None, headers=None) -> str | None:
    loc = _from_headers(headers)
    if loc:
        return loc[:120]
    return _lookup(ip)


def _lookup(ip: str | None) -> str | None:
    try:
        addr = ipaddress.ip_address(ip or "")
    except ValueError:
        return None
    if not addr.is_global:           # localhost, LAN, "testclient", ...
        return None
    key = str(addr)
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and now - hit[0] < (CACHE_TTL if hit[1] else MISS_TTL):
        return hit[1]
    loc = None
    try:
        r = requests.get(GEO_LOOKUP_URL.format(ip=key), timeout=LOOKUP_TIMEOUT)
        if r.ok:
            d = r.json()
            if d.get("success"):
                place = d.get("city") or d.get("region")
                loc = ", ".join(p for p in (place, d.get("country")) if p) or None
    except Exception:
        pass
    if len(_cache) >= _MAX_CACHE:
        _cache.clear()
    _cache[key] = (now, loc)
    return loc[:120] if loc else None
