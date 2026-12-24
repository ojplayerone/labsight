"""Websites: public sites you run (for example on Cloudflare). For each site Labsight checks, from the
Labsight host, whether it answers, how fast, the TLS certificate expiry and the security headers.
Optional extras, all read-only:
  - github: the site's repo (CI on the default branch), using the token from the github: section
  - cloudflare: latest Worker deployment, domain registration (expiry, auto-renew, lock) and
    requests in the last 24 h, with a read-only Cloudflare API token.
Nothing is sent to the site itself except a plain GET without credentials."""

from __future__ import annotations

import asyncio
import datetime as dt
import socket
import ssl
import time
from urllib.parse import urlsplit

import httpx

from .base import ConnectorError, client, get_json

CF_API = "https://api.cloudflare.com/client/v4"
GH_API = "https://api.github.com"
DEFAULT_HEADERS = ("content-security-policy", "strict-transport-security", "x-content-type-options",
                   "x-frame-options", "referrer-policy")


def _cert_days(host: str, port: int = 443) -> dict:
    """Blocking: TLS handshake only, to read the certificate's expiry and issuer."""
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2            # Python's default too, but not on every build
    with socket.create_connection((host, port), timeout=5) as sock, \
            ctx.wrap_socket(sock, server_hostname=host) as tls:
        cert = tls.getpeercert()
    expires = dt.datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=dt.UTC)
    issuer = dict(x[0] for x in cert.get("issuer", ()))
    return {"expires": expires.timestamp(),
            "days": (expires - dt.datetime.now(dt.UTC)).days,
            "issuer": issuer.get("organizationName") or issuer.get("commonName") or ""}


async def _http(url: str, want: list[str]) -> dict:
    start = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=4.0), follow_redirects=False,
                                     headers={"User-Agent": "Labsight website check"}) as c:
            r = await c.get(url)
    except httpx.HTTPError as exc:
        return {"state": "down", "code": None, "ms": None, "error": type(exc).__name__}
    ms = round((time.perf_counter() - start) * 1000)
    hdrs = {k.lower() for k in r.headers}
    out = {"state": "up" if r.status_code < 400 else "down", "code": r.status_code, "ms": ms,
           "headers": {h: h in hdrs for h in want}}
    if 300 <= r.status_code < 400:
        out["location"] = r.headers.get("location", "")
    return out


async def _redirect(url: str) -> dict:
    """An alias (e.g. www) should answer with a redirect to the main address."""
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=4.0), follow_redirects=False) as c:
            r = await c.get(url)
        return {"url": url, "code": r.status_code, "location": r.headers.get("location", "")}
    except httpx.HTTPError as exc:
        return {"url": url, "code": None, "error": type(exc).__name__}


async def _github(token: str, repo: str) -> dict | None:
    if not token or not repo:
        return None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    try:
        async with client(GH_API, headers, True) as c:
            meta = await get_json(c, f"/repos/{repo}")
            runs = await get_json(c, f"/repos/{repo}/actions/runs", per_page=1,
                                  branch=meta.get("default_branch") or "main", exclude_pull_requests="true")
    except ConnectorError as exc:
        return {"repo": repo, "error": str(exc)}
    run = (runs.get("workflow_runs") or [None])[0] if isinstance(runs, dict) else None
    return {"repo": repo, "url": meta.get("html_url"), "pushed_at": meta.get("pushed_at"),
            "ci": {"status": run.get("status"), "conclusion": run.get("conclusion"), "url": run.get("html_url"),
                   "when": run.get("updated_at")} if isinstance(run, dict) else None}


async def _cf_result(c: httpx.AsyncClient, path: str, **params):
    data = await get_json(c, path, **params)
    if not isinstance(data, dict) or not data.get("success", True):
        raise ConnectorError(f"Cloudflare error on {path}")
    return data.get("result")


async def _cloudflare(cf: dict, site: dict) -> dict | None:
    token, account = cf.get("token"), cf.get("account_id")
    if not token or not account:
        return None
    headers = {"Authorization": f"Bearer {token}"}
    out: dict = {}
    domain = site.get("domain") or urlsplit(site["url"]).hostname or ""
    async with client(CF_API, headers, True) as c:
        async def opt(key: str, coro):
            try:
                out[key] = await coro
            except ConnectorError as exc:
                out.setdefault("errors", []).append(f"{key}: {exc}")

        async def worker():
            res = await _cf_result(c, f"/accounts/{account}/workers/scripts/{site['worker']}/deployments")
            dep = ((res or {}).get("deployments") or [None])[0]
            if not dep:
                return None
            ann = dep.get("annotations") or {}
            return {"when": dep.get("created_on"), "source": dep.get("source") or "",
                    "trigger": ann.get("workers/triggered_by") or "",
                    "message": (ann.get("workers/message") or "")[:120]}

        async def registration():
            try:
                r = await _cf_result(c, f"/accounts/{account}/registrar/registrations/{domain}")
            except ConnectorError:
                r = await _cf_result(c, f"/accounts/{account}/registrar/domains/{domain}")  # older API
            r = r or {}
            return {"expires": r.get("expires_at"), "auto_renew": r.get("auto_renew"), "locked": r.get("locked"),
                    "status": r.get("status") or ""}

        async def traffic():
            zones = await _cf_result(c, "/zones", name=domain.removeprefix("www."))
            if not zones:
                raise ConnectorError("zone not found (needs Zone Read)")
            since = (dt.datetime.now(dt.UTC) - dt.timedelta(days=1)).date().isoformat()
            q = {"query": "query($z:String!,$d:Date!){viewer{zones(filter:{zoneTag:$z}){httpRequests1dGroups("
                          "limit:2,filter:{date_geq:$d}){sum{requests cachedRequests threats}uniq{uniques}}}}}",
                 "variables": {"z": zones[0]["id"], "d": since}}
            try:
                r = await c.post("/graphql", json=q)
                body = r.json()
            except (httpx.HTTPError, ValueError):
                raise ConnectorError("analytics unavailable") from None
            if body.get("errors"):
                raise ConnectorError("analytics: needs Zone Analytics Read")
            zone_rows = ((body.get("data") or {}).get("viewer") or {}).get("zones") or [{}]
            groups = zone_rows[0].get("httpRequests1dGroups") or []
            tot = {"requests": 0, "cached": 0, "threats": 0, "visitors": 0}
            for g in groups:
                s = g.get("sum") or {}
                tot["requests"] += s.get("requests", 0)
                tot["cached"] += s.get("cachedRequests", 0)
                tot["threats"] += s.get("threats", 0)
                tot["visitors"] += (g.get("uniq") or {}).get("uniques", 0)
            return tot

        jobs = []
        if site.get("worker"):
            jobs.append(opt("deploy", worker()))
        if site.get("registrar", True):
            jobs.append(opt("domain", registration()))
        if site.get("analytics", True):
            jobs.append(opt("traffic", traffic()))
        await asyncio.gather(*jobs)
    return out


async def _site(site: dict, cf: dict, gh_token: str) -> dict:
    url = site.get("url", "")
    if not url.startswith("https://"):
        return {"name": site.get("name") or url, "url": url, "error": "url must start with https://"}
    host = urlsplit(url).hostname or ""
    want = [h.lower() for h in (site.get("expect_headers") or DEFAULT_HEADERS)]
    http, cert, aliases, gh, cfo = await asyncio.gather(
        _http(url, want),
        asyncio.to_thread(_cert_days, host),
        asyncio.gather(*(_redirect(a) for a in site.get("redirects", []))),
        _github(gh_token, site.get("github", "")),
        _cloudflare(cf, site),
        return_exceptions=True,
    )
    out = {"name": site.get("name") or host, "url": url,
           "http": http if isinstance(http, dict) else {"state": "down", "error": type(http).__name__},
           "cert": cert if isinstance(cert, dict) else {"error": type(cert).__name__},
           "redirects": aliases if isinstance(aliases, list) else [],
           "github": gh if isinstance(gh, dict) or gh is None else {"error": type(gh).__name__},
           "cloudflare": cfo if isinstance(cfo, dict) or cfo is None else {"errors": [type(cfo).__name__]}}
    return out


async def fetch(cfg: dict, github_cfg: dict | None = None) -> dict:
    sites = cfg.get("sites") or []
    if not sites:
        raise ConnectorError("no sites listed under websites.sites")
    cf = cfg.get("cloudflare") or {}
    gh_token = (github_cfg or {}).get("token", "")
    return {"sites": list(await asyncio.gather(*(_site(s, cf, gh_token) for s in sites)))}
