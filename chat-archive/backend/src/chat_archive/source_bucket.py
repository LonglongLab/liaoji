"""Shared client-source IP parsing and rate-limit bucket normalization."""

from __future__ import annotations

import ipaddress

_MAX_SOURCE_LENGTH = 256


def parse_ip_address(candidate: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse an IPv4 or IPv6 address literal, unwrapping IPv4-mapped IPv6 addresses."""
    text = candidate.strip()
    if not text:
        return None
    if text.startswith("[") and "]" in text:
        bracket_end = text.find("]")
        text = text[1:bracket_end]
    elif text.count(":") == 1 and "." in text:
        host, _port = text.split(":", 1)
        text = host
    if "%" in text:
        text = text.split("%", 1)[0]
    try:
        parsed = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is not None:
        return parsed.ipv4_mapped
    return parsed


def normalize_source_bucket(source: str) -> str:
    """Normalize client source into a rate-limit bucket (aggregating IPv6 addresses to /64)."""
    cleaned = source.strip()[:_MAX_SOURCE_LENGTH]
    if not cleaned:
        return "unknown"
    addr = parse_ip_address(cleaned)
    if addr is None:
        return cleaned
    if isinstance(addr, ipaddress.IPv6Address):
        return str(ipaddress.IPv6Network((addr, 64), strict=False))
    return str(addr)


__all__ = ["normalize_source_bucket", "parse_ip_address"]
