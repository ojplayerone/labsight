"""Portainer CE (access token of a read-only user, one entry per Portainer instance)."""
from __future__ import annotations

import asyncio

from .base import ConnectorError, client, get_json, require


def _hidden(ep: dict, visible: int) -> int:
    """Containers in Portainer's own last snapshot that this user's access doesn't include (0 when unknown)."""
    snaps = ep.get("Snapshots")
    snap = snaps[0] if isinstance(snaps, list) and snaps and isinstance(snaps[0], dict) else {}
    total = snap.get("ContainerCount")
    if not isinstance(total, int):
        parts = [snap.get("RunningContainerCount"), snap.get("StoppedContainerCount")]
        total = sum(parts) if all(isinstance(p, int) for p in parts) else 0
    return max(0, total - visible)


async def _one(inst: dict) -> dict:
    require(inst, "url", "api_key")
    async with client(inst["url"], {"X-API-Key": inst["api_key"]}, inst.get("verify_tls", True)) as c:
        endpoints = await get_json(c, "/api/endpoints")
        hosts, hidden = [], 0
        for ep in endpoints:
            eid = ep.get("Id")
            containers = []
            ep_error = None
            try:
                raw = await get_json(c, f"/api/endpoints/{eid}/docker/containers/json", all=1)
                for ct in raw:
                    ports = sorted({p.get("PublicPort") for p in ct.get("Ports", []) if p.get("PublicPort")})
                    containers.append({
                        "name": (ct.get("Names") or ["?"])[0].lstrip("/"),
                        "image": ct.get("Image"), "state": ct.get("State"), "status": ct.get("Status"),
                        "stack": (ct.get("Labels") or {}).get("com.docker.compose.project"),
                        "ports": ports, "created": ct.get("Created", 0),
                    })
                hidden += _hidden(ep, len(raw))
            except ConnectorError as exc:
                ep_error = str(exc)
            containers.sort(key=lambda x: (x["stack"] or "~", x["name"]))
            hosts.append({"endpoint": ep.get("Name"), "up": ep.get("Status") == 1,
                          "containers": containers, "error": ep_error})
    return {"name": inst.get("name") or inst["url"], "url": inst.get("link") or inst["url"], "hosts": hosts,
            "hidden": hidden}


async def fetch(instances: list[dict]) -> dict:
    results = await asyncio.gather(*(_one(i) for i in instances), return_exceptions=True)
    out = []
    for inst, res in zip(instances, results, strict=True):
        if isinstance(res, Exception):
            out.append({"name": inst.get("name") or inst.get("url"), "url": inst.get("url"), "hosts": [],
                        "error": str(res) if isinstance(res, ConnectorError) else type(res).__name__})
        else:
            out.append(res)
    return {"instances": out}


async def _updates_one(inst: dict) -> dict:
    require(inst, "url", "api_key")
    name = inst.get("name") or inst["url"]
    async with client(inst["url"], {"X-API-Key": inst["api_key"]}, inst.get("verify_tls", True)) as c:
        version: dict = {}
        try:
            version = await get_json(c, "/api/system/version")
        except ConnectorError:
            pass
        images = []
        try:
            for ep in await get_json(c, "/api/endpoints"):
                eid = ep.get("Id")
                for ct in await get_json(c, f"/api/endpoints/{eid}/docker/containers/json"):
                    try:
                        st = await get_json(c, f"/api/docker/{eid}/containers/{ct['Id']}/image_status")
                    except ConnectorError:
                        continue
                    status = str((st or {}).get("Status") or (st or {}).get("status") or "").lower()
                    if status in ("outdated", "updated", "uptodate", "up-to-date"):
                        images.append({"container": (ct.get("Names") or ["?"])[0].lstrip("/"),
                                       "image": ct.get("Image"), "outdated": status == "outdated",
                                       "stack": (ct.get("Labels") or {}).get("com.docker.compose.project")})
        except ConnectorError:
            pass
    return {"name": name, "url": inst.get("link") or inst["url"],
            "server": version.get("ServerVersion"), "latest": version.get("LatestVersion"),
            "update": bool(version.get("UpdateAvailable")), "images": images}


async def fetch_updates(instances: list[dict]) -> dict:
    results = await asyncio.gather(*(_updates_one(i) for i in instances), return_exceptions=True)
    return {"instances": [r for r in results if isinstance(r, dict)]}
