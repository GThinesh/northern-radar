#!/usr/bin/env python3
"""Fetch IMD resources that are geo-blocked outside India.

IMD's mausam.imd.gov.in drops connections from non-Indian IPs (including
GitHub-hosted runners). Direct download is always tried first; when it
fails, we discover free Indian proxies from public lists and race them
concurrently, returning the first response that passes the caller's
validator. HTTPS target verification still applies for http/socks
proxies; the `https://` proxy entries need their own self-signed proxy
TLS skipped, so target verification is off for those (public GIFs only).
"""
from __future__ import annotations

import concurrent.futures
import json
import sys
import warnings
from pathlib import Path
from typing import Callable

import requests
from requests.packages.urllib3.exceptions import InsecureRequestWarning

DIRECT_TIMEOUT = 20
PROXY_TIMEOUT = 20
PROXY_WORKERS = 24

# Scheme priority: https proxies had the best hit rate in testing,
# plain http the worst.
SCHEME_ORDER = ("https://", "socks4://", "socks5://", "http://")

PROXIFLY_URL = (
    "https://raw.githubusercontent.com/proxifly/free-proxy-list/"
    "main/proxies/countries/IN/data.txt"
)
PROXYSCRAPE_URL = (
    "https://api.proxyscrape.com/v4/free-proxy-list/get"
    "?request=display_proxies&country=IN&proxy_format=protocolipport&format=text"
)
GEONODE_URL = (
    "https://proxylist.geonode.com/api/proxy-list"
    "?limit=500&page=1&sort_by=lastChecked&sort_type=desc&country=IN"
)

PROXY_PRIORITY_FILE = Path(__file__).with_name("india_proxies.txt")
ROOT = Path(__file__).resolve().parent.parent
LAST_PROXY_FILE = ROOT / ".cache" / "imd_last_proxy"
DIRECT_ROUTE = "direct"

_PROXY_CACHE: list[str] | None = None

Validator = Callable[[requests.Response], None]


def load_last_route() -> str | None:
    """Last successful route ("direct" or a proxy URL), if persisted."""
    try:
        val = LAST_PROXY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if val == DIRECT_ROUTE or val.startswith(SCHEME_ORDER):
        return val
    return None


def save_last_route(route: str) -> None:
    try:
        LAST_PROXY_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = LAST_PROXY_FILE.with_suffix(".tmp")
        tmp.write_text(route + "\n", encoding="utf-8")
        tmp.replace(LAST_PROXY_FILE)
    except OSError as e:
        print(f"could not save last route: {e}", file=sys.stderr)


def priority_proxies() -> list[str]:
    """Curated known-good Indian proxies, checked before discovered lists."""
    try:
        lines = PROXY_PRIORITY_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out, seen = [], set()
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(SCHEME_ORDER) and line not in seen:
            seen.add(line)
            out.append(line)
    return out


def _parse_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines()
            if line.strip().startswith(SCHEME_ORDER)]


def _parse_geonode(text: str) -> list[str]:
    out = []
    for entry in json.loads(text).get("data", []):
        ip, port = entry.get("ip"), entry.get("port")
        protocols = entry.get("protocols") or ["http"]
        if not ip or not port:
            continue
        for proto in protocols:
            if f"{proto}://" in SCHEME_ORDER:
                out.append(f"{proto}://{ip}:{port}")
    return out


def _get_list(url: str, parser: Callable[[str], list[str]]) -> list[str]:
    try:
        r = requests.get(url, timeout=15)
        r.raise_for_status()
        return parser(r.text)
    except Exception as e:  # noqa: BLE001
        print(f"proxy list source failed ({url}): {e}", file=sys.stderr)
        return []


def discover_proxies() -> list[str]:
    """Return deduped Indian proxy URLs, best scheme first."""
    global _PROXY_CACHE
    if _PROXY_CACHE is not None:
        return _PROXY_CACHE
    found = (_get_list(PROXIFLY_URL, _parse_lines)
             + _get_list(PROXYSCRAPE_URL, _parse_lines)
             + _get_list(GEONODE_URL, _parse_geonode))
    seen: set[str] = set()
    unique = []
    for scheme in SCHEME_ORDER:
        for p in found:
            if p.startswith(scheme) and p not in seen:
                seen.add(p)
                unique.append(p)
    _PROXY_CACHE = unique
    return unique


def _get_via_proxy(url: str, headers: dict[str, str], proxy: str,
                   validate: Validator | None) -> bytes:
    proxies = {"http": proxy, "https": proxy}
    verify = not proxy.startswith("https://")
    with warnings.catch_warnings():
        if not verify:
            warnings.simplefilter("ignore", InsecureRequestWarning)
        r = requests.get(url, headers=headers, proxies=proxies,
                         timeout=PROXY_TIMEOUT, verify=verify)
    r.raise_for_status()
    if validate is not None:
        validate(r)
    return r.content


def _race_proxies(url: str, headers: dict[str, str],
                  validate: Validator | None, proxies: list[str],
                  label: str) -> tuple[bytes, str] | None:
    if not proxies:
        return None
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=PROXY_WORKERS)
    try:
        futures = {executor.submit(_get_via_proxy, url, headers, p, validate): p
                   for p in proxies}
        tried = 0
        for fut in concurrent.futures.as_completed(futures):
            tried += 1
            try:
                body = fut.result()
            except Exception:  # noqa: BLE001
                continue
            proxy = futures[fut]
            print(f"fetched via Indian proxy {proxy} "
                  f"({label}, after {tried} tried)", file=sys.stderr)
            return body, proxy
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    return None


def get_bytes(url: str, headers: dict[str, str],
              validate: Validator | None = None, timeout: int = 60) -> bytes:
    """GET url: cached last route, then direct, priority, discovered proxies."""
    last = load_last_route()
    tried: set[str] = set()
    if last and last != DIRECT_ROUTE:
        try:
            body = _get_via_proxy(url, headers, last, validate)
            print(f"fetched via cached Indian proxy {last}", file=sys.stderr)
            return body
        except Exception as e:  # noqa: BLE001
            print(f"cached proxy {last} failed ({e}); falling back",
                  file=sys.stderr)
            tried.add(last)

    try:
        r = requests.get(url, headers=headers, timeout=min(timeout, DIRECT_TIMEOUT))
        r.raise_for_status()
        if validate is not None:
            validate(r)
        save_last_route(DIRECT_ROUTE)
        return r.content
    except Exception as e:  # noqa: BLE001
        direct_err = e
        print(f"direct fetch failed ({e}); trying Indian proxies", file=sys.stderr)

    priority = [p for p in priority_proxies() if p not in tried]
    hit = _race_proxies(url, headers, validate, priority, "priority list")
    if hit is not None:
        body, proxy = hit
        save_last_route(proxy)
        return body

    tried.update(priority)
    proxies = [p for p in discover_proxies() if p not in tried]
    if not proxies:
        raise RuntimeError(
            f"direct fetch failed and no Indian proxies found: {direct_err}")
    hit = _race_proxies(url, headers, validate, proxies, "discovered list")
    if hit is not None:
        body, proxy = hit
        save_last_route(proxy)
        return body
    raise RuntimeError(
        f"direct fetch failed ({direct_err}) and all {len(tried) + len(proxies)} "
        "Indian proxies failed")
