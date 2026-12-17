"""Spam limits for the public analytics endpoint (docs/analytics.md).

`POST /events` needs no login, so anyone could fill the `events` table. Two fixed windows
cap it: events per client IP per minute, and events per UTC day in total. Over a limit the
event is dropped quietly; the endpoint still answers 204, so a caller learns nothing.
Counters live in memory, per process: a restart resets them, which is fine for this purpose.
The IP is used only for counting and is never stored.
"""

import threading
from datetime import datetime
from functools import lru_cache
from ipaddress import IPv4Network, IPv6Network, ip_address, ip_network

from fastapi import Request

PER_IP_PER_MINUTE = 30
PER_DAY = 5_000


class EventLimiter:
    def __init__(self, per_ip_per_minute: int = PER_IP_PER_MINUTE, per_day: int = PER_DAY):
        self._per_ip_per_minute = per_ip_per_minute
        self._per_day = per_day
        self._minute = ""
        self._per_ip: dict[str, int] = {}
        self._day = ""
        self._today = 0
        self._lock = threading.Lock()

    def allow(self, ip: str, now: datetime) -> bool:
        minute, day = now.strftime("%Y-%m-%dT%H:%M"), now.strftime("%Y-%m-%d")
        with self._lock:
            if minute != self._minute:
                self._minute, self._per_ip = minute, {}
            if day != self._day:
                self._day, self._today = day, 0
            if self._today >= self._per_day or self._per_ip.get(ip, 0) >= self._per_ip_per_minute:
                return False
            self._per_ip[ip] = self._per_ip.get(ip, 0) + 1
            self._today += 1
            return True


@lru_cache(maxsize=8)
def _networks(trusted: tuple[str, ...]) -> tuple[IPv4Network | IPv6Network, ...]:
    return tuple(ip_network(entry, strict=False) for entry in trusted)


def _is_trusted(peer: str, trusted: tuple[str, ...]) -> bool:
    try:
        address = ip_address(peer)
    except ValueError:
        return False
    return any(address in network for network in _networks(trusted))


def client_ip(request: Request, trusted_proxies: tuple[str, ...] = ()) -> str:
    """The visitor's IP: behind a trusted proxy the last X-Forwarded-For entry, otherwise the socket address.

    The proxy (Tailscale Funnel and serve in prod, docs/self-host.md) puts the address it saw
    last in X-Forwarded-For, so the last entry is the one a client cannot forge; earlier
    entries, if any, are whatever the client sent. The header is believed only when the peer is
    in `trusted_proxies` (TRUSTED_PROXIES, CIDRs); from any other peer a caller could write it
    freely and dodge every per-IP limit. Empty list: the header is ignored.
    """
    peer = request.client.host if request.client else ""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded.strip() and _is_trusted(peer, trusted_proxies):
        return forwarded.split(",")[-1].strip()
    return peer
