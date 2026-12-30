"""Tailscale, the private network between the owner's own machines: who is at an address on it."""

from __future__ import annotations

import ipaddress
import json
import subprocess

TAILNET = ipaddress.ip_network("100.64.0.0/10")
#: How long a ping waits for its answer, so a device that is offline barely slows a reply.
PING_SECONDS = 2


def ip_of(address: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """`address` as an IP address, an IPv4 one mapped into IPv6 by its IPv4 form, or None. A
    dual-stack listener hands IPv4 calls over mapped, as ::ffff:127.0.0.1; older Python releases
    do not count that as loopback, and none places a mapped tailnet address in the tailnet."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return None
    # RULE: an IPv4 address mapped into IPv6 is judged by its IPv4 form
    return ip.ipv4_mapped or ip if isinstance(ip, ipaddress.IPv6Address) else ip


def on_tailnet(address: str) -> bool:
    """Whether `address` is a tailnet address (100.64.0.0/10)."""
    try:
        return ipaddress.ip_address(address) in TAILNET
    except ValueError:
        return False


def whois(address: str) -> tuple[str, str] | None:
    """(stable node id, machine name) of the tailnet node at `address`, or None."""
    if not on_tailnet(address):
        return None
    try:
        out = subprocess.run(
            ["tailscale", "whois", "--json", address], check=True, capture_output=True, text=True, timeout=5
        ).stdout
        node = json.loads(out)["Node"]
        return str(node["StableID"]), str(node.get("ComputedName") or node["Name"].split(".")[0])
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return None


def own_name() -> str | None:
    """This machine's full name on the tailnet, as Tailscale gives it, or None when it gives none."""
    try:
        out = subprocess.run(
            ["tailscale", "status", "--json"], check=True, capture_output=True, text=True, timeout=5
        ).stdout
        name = str(json.loads(out)["Self"]["DNSName"]).rstrip(".")
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None
    return name or None


def ping(address: str) -> bool:
    """Whether the device at tailnet `address` answers on the network, whatever runs on it.
    One ping, given PING_SECONDS; no answer, no Tailscale, or an address off the tailnet is False."""
    if not on_tailnet(address):
        return False
    command = ["tailscale", "ping", "--c", "1", "--timeout", f"{PING_SECONDS}s", address]
    try:
        # RULE: the ping of a device has a short time limit
        return subprocess.run(command, capture_output=True, timeout=PING_SECONDS + 2, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
