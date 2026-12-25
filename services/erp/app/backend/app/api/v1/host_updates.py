"""Settings → Instance → Updates (UPD-1, 2026-10-31).

    GET  /instance/updates          admin — what is available, what ran
    POST /instance/updates/{target} admin, LAN/Tailscale only — start one
                                    target: apt (OS packages) | bf2 (deploy main)

Scope sync 2026-10-31: OS packages and bf2 itself, both startable; a reboot
never (shown as "only with someone at the box"); starting only from the LAN or
over Tailscale.

**Why the network check exists at all.** The app is public through the
Cloudflare tunnel. Admin + password + TOTP is a strong lock on reading data;
it is the ONLY lock between a stolen session and root on the production box
if the button works from anywhere. From the LAN or the tailnet, whoever clicks
already had to get onto the network.

**How a tunnel request is recognised**, and why two signals, not one:

1. Caddy sets the client address from `Cf-Connecting-Ip` for requests arriving
   through cloudflared (`trusted_proxies` in deploy/Caddyfile), and uvicorn runs
   with `--proxy-headers`. So `request.client.host` is the visitor's PUBLIC
   address — not private, refused.
2. Cloudflare adds `Cf-Connecting-Ip` / `Cf-Ray` to every request it forwards
   and a visitor cannot strip them. Their presence alone refuses.

Either is enough to refuse; both must be absent to allow. A LAN client that
adds a Cf header to itself only locks itself out, which is the safe direction.
"""
from __future__ import annotations

from datetime import datetime
from ipaddress import ip_address, ip_network
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from app.api.v1.deps import admin_user
from app.models.user import User
from app.services import host_updates

router = APIRouter(prefix="/instance/updates", tags=["instance"])

#: RFC 1918, Tailscale's CGNAT range and its IPv6 ULA, loopback. Docker's
#: bridge networks are inside 172.16/12 — a request from the dev frontend
#: container lands there, which is correct: there is no tunnel in dev.
LOCAL_NETWORKS = tuple(ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
    "100.64.0.0/10", "fd7a:115c:a1e0::/48",
    "127.0.0.0/8", "::1/128",
))
TUNNEL_HEADERS = ("cf-connecting-ip", "cf-ray")


def origin_refusal(request: Request) -> Optional[str]:
    """None if this request may start an update, else the reason it may not."""
    if any(h in request.headers for h in TUNNEL_HEADERS):
        return "Starting updates works only on the local network or over Tailscale, not through the public address."
    host = request.client.host if request.client else ""
    try:
        addr = ip_address(host)
    except ValueError:
        return "The address of this request is unknown, so updates cannot be started from it."
    if not any(addr in net for net in LOCAL_NETWORKS):
        return "Starting updates works only on the local network or over Tailscale, not through the public address."
    return None


class PackageOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    from_version: str
    to_version: str
    kind: Literal["security", "other", "kernel"]


class AptOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ok: bool
    packages: list[PackageOut]
    security: int
    other: int
    kernel: int
    running_kernel: Optional[str] = None
    newest_installed_kernel: Optional[str] = None
    reboot_required: bool
    reboot_required_by: list[str]


class CommitOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sha: str
    date: str
    subject: str


class Bf2Out(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ok: bool
    error: Optional[str] = None
    deployed: Optional[str] = None
    latest: Optional[str] = None
    behind: Optional[int] = None
    commits: list[CommitOut]


class RunOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: Literal["idle", "requested", "running", "done", "failed", "not_picked_up"]
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    exit_code: Optional[int] = None
    requested_at: Optional[datetime] = None
    log: list[str]


class UpdatesOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    configured: bool
    generated_at: Optional[datetime] = None
    stale: bool
    apt: Optional[AptOut] = None
    bf2: Optional[Bf2Out] = None
    runs: dict[str, RunOut]
    #: None = this request could start an update; else why not (shown on the page).
    start_refused: Optional[str] = None


def _str(value) -> Optional[str]:
    return value if isinstance(value, str) and value else None


def _apt_out(raw: dict) -> AptOut:
    packages = [
        PackageOut(
            name=str(p.get("name", "")), from_version=str(p.get("from", "")),
            to_version=str(p.get("to", "")), kind=p.get("kind", "other"),
        )
        for p in raw.get("packages") or []
        if isinstance(p, dict) and p.get("kind") in ("security", "other", "kernel")
    ]
    counts = raw.get("counts") or {}
    return AptOut(
        ok=bool(raw.get("ok")),
        packages=packages,
        security=int(counts.get("security") or 0),
        other=int(counts.get("other") or 0),
        kernel=int(counts.get("kernel") or 0),
        running_kernel=_str(raw.get("running_kernel")),
        newest_installed_kernel=_str(raw.get("newest_installed_kernel")),
        reboot_required=bool(raw.get("reboot_required")),
        reboot_required_by=[str(x) for x in raw.get("reboot_required_by") or []],
    )


def _bf2_out(raw: dict) -> Bf2Out:
    behind = raw.get("behind")
    return Bf2Out(
        ok=bool(raw.get("ok")),
        error=_str(raw.get("error")),
        deployed=_str(raw.get("deployed")),
        latest=_str(raw.get("latest")),
        behind=behind if isinstance(behind, int) else None,
        commits=[
            CommitOut(sha=str(c.get("sha", "")), date=str(c.get("date", "")), subject=str(c.get("subject", "")))
            for c in raw.get("commits") or [] if isinstance(c, dict)
        ],
    )


def _out(view: host_updates.UpdatesView, request: Request) -> UpdatesOut:
    status = view.status or {}
    return UpdatesOut(
        configured=view.configured,
        generated_at=view.generated_at,
        stale=view.stale,
        apt=_apt_out(status["apt"]) if isinstance(status.get("apt"), dict) else None,
        bf2=_bf2_out(status["bf2"]) if isinstance(status.get("bf2"), dict) else None,
        runs={
            key: RunOut(
                state=run.state, started_at=run.started_at, finished_at=run.finished_at,
                exit_code=run.exit_code, requested_at=run.requested_at,
                log=[str(line) for line in run.log][-40:],
            )
            for key, run in view.runs.items()
        },
        start_refused=origin_refusal(request),
    )


@router.get("", response_model=UpdatesOut)
async def get_updates(request: Request, user: User = Depends(admin_user)) -> UpdatesOut:
    return _out(host_updates.load(), request)


@router.post("/{target}", response_model=UpdatesOut, status_code=202)
async def start_update(
    target: Literal["apt", "bf2"],
    request: Request,
    user: User = Depends(admin_user),
) -> UpdatesOut:
    """Ask the host to run one of the two fixed update scripts.

    202: accepted, the host picks it up within seconds (a systemd path unit).
    403: not from the LAN / tailnet. 409: nothing to do, already running, or not
    set up on this machine. Admin only; a service account is never an admin and
    an API token cannot POST here (`TOKEN_WRITE_PATHS`).
    """
    refusal = origin_refusal(request)
    if refusal:
        raise HTTPException(403, refusal)
    try:
        host_updates.request(target, requested_by=user.email)
    except host_updates.RequestRefused as exc:
        raise HTTPException(409, str(exc))
    return _out(host_updates.load(), request)
