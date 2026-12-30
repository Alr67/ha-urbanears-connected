"""Safe in-memory crash report analysis and privacy redaction.

Incident archives hold sensitive data (SSIDs, MACs, IPs, paired devices).
They are unpacked strictly in memory with decompression limits, never saved to
disk, and raw log lines are never exposed—only signature counts and link stats.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import io
import ipaddress
import math
import posixpath
import re
import tarfile
from typing import Any
import zlib

MAX_UNPACKED_BYTES = 32 * 1024 * 1024
MAX_MEMBER_BYTES = 4 * 1024 * 1024
MAX_MEMBERS = 200
FLAPPING_THRESHOLD = 10

_MIN_EPOCH_SECONDS = -62_135_596_800  # 0001-01-01T00:00:00Z
_MAX_EPOCH_SECONDS = 253_402_300_799  # 9999-12-31T23:59:59Z
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")

_UUID_RE = re.compile(
    r"(?<![0-9a-fA-F])[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}(?![0-9a-fA-F])"
)
_MAC_RE = re.compile(
    r"(?<![A-Za-z0-9])([0-9a-fA-F]{2}([:-])[0-9a-fA-F]{2}(?:\2[0-9a-fA-F]{2}){4})(?![A-Za-z0-9])"
)
_IPV4_RE = re.compile(r"(?<![A-Za-z0-9.])(?:\d{1,3}\.){3}\d{1,3}(?![A-Za-z0-9.])")
_IPV6_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F:.]{2,45}(?![0-9a-fA-F])")

LOG_FILES_RE = re.compile(r"dmesg|messages(\.\d)?|logcat\.log")

ADVICE_TEXT: dict[str, str] = {
    "wifi": (
        "Improve Wi-Fi signal: move the speaker or access point closer, pin a clean "
        "2.4 GHz channel, and disable band steering or automatic channel switching."
    ),
    "address": "Set a static DHCP reservation for the speaker in your router.",
    "restart": (
        "Power-cycle the speaker for 30 seconds to clear stale state. "
        "If crashes repeat, stabilize Wi-Fi first."
    ),
    "bluetooth": (
        "Use the Bluetooth Pairing button in Home Assistant, or forget and re-pair "
        "the speaker on your phone/computer."
    ),
}


@dataclass(frozen=True, slots=True)
class CrashSignature:
    """A known log pattern inside speaker incident reports."""

    code: str
    pattern: re.Pattern[str]
    meaning: str
    advice_key: str
    minimum: int = 1


SIGNATURES: tuple[CrashSignature, ...] = (
    CrashSignature(
        "network_reboot",
        re.compile(r"has detected network failure"),
        "Speaker lost Wi-Fi for ~5 minutes and rebooted itself on purpose.",
        "wifi",
    ),
    CrashSignature(
        "wifi_flapping",
        re.compile(r"EVENT: Link lost"),
        "Wi-Fi connection dropped repeatedly.",
        "wifi",
        FLAPPING_THRESHOLD,
    ),
    CrashSignature(
        "too_many_open_files",
        re.compile(r"Too many open files"),
        "Firmware ran out of file handles.",
        "restart",
    ),
    CrashSignature(
        "watchdog",
        re.compile(r"has not checked in, sending SIGABRT"),
        "A system service froze and was killed by the watchdog.",
        "restart",
    ),
    CrashSignature(
        "bluetooth_gave_up",
        re.compile(r"fsbluetoothd.*Maximum number of retries was reached"),
        "Bluetooth daemon stopped retrying reconnection to a paired device.",
        "bluetooth",
    ),
)

SEVERITY_ORDER: tuple[str, ...] = (
    "network_reboot",
    "wifi_flapping",
    "no_ip_address",
    "watchdog",
    "too_many_open_files",
    "bluetooth_gave_up",
)


class ReportParseError(Exception):
    """Raised when an incident archive is corrupted or oversized."""


def _replace_mac(match: re.Match[str]) -> str:
    text = match.string
    start = match.start()
    end = match.end()
    sep = match.group(2)

    # Skip if part of a longer uniform-separator hex sequence (e.g. 7+ octets or IPv6).
    if end < len(text) and text[end] == sep:
        if end + 1 < len(text) and text[end + 1] in _HEX_CHARS:
            return match[0]
        if sep == ":" and end + 1 < len(text) and text[end + 1] == ":":
            return match[0]

    if start > 0 and text[start - 1] == sep:
        if sep == ":" and start >= 2 and text[start - 2] == ":":
            return match[0]
        j = start - 1
        while j > 0 and (text[j - 1].isalnum() or text[j - 1] == "_"):
            j -= 1
        prev_tok = text[j : start - 1]
        if prev_tok and all(ch in _HEX_CHARS for ch in prev_tok):
            return match[0]

    return "[mac]"


def _replace_ipv4(match: re.Match[str]) -> str:
    try:
        ipaddress.IPv4Address(match[0])
    except ValueError:
        return match[0]
    return "[ip]"


def _replace_ipv6(match: re.Match[str]) -> str:
    tok = match[0]
    if ":" not in tok:
        return tok

    text = match.string
    start = match.start()
    end = match.end()
    prefix = ""
    suffix = ""
    candidate = tok

    # If the match began inside an identifier word (e.g. "src:2001:db8::1"),
    # preserve the word's trailing hex letters and delimiter colon.
    if start > 0 and text[start - 1].isalpha() and candidate[0] in _HEX_CHARS:
        colon_idx = candidate.find(":")
        if colon_idx == -1:
            return tok
        prefix += candidate[: colon_idx + 1]
        candidate = candidate[colon_idx + 1 :]

    # Preserve a single delimiter colon (e.g. "ip:2001:db8::1" or "ip:::1").
    if candidate.startswith(":::"):
        extra = len(candidate) - len(candidate.lstrip(":")) - 2
        prefix += candidate[:extra]
        candidate = candidate[extra:]
    elif candidate.startswith(":") and not candidate.startswith("::"):
        prefix += ":"
        candidate = candidate[1:]

    # If the match ended inside an identifier word (e.g. "2001:db8::1:foo"),
    # preserve the delimiter colon and leading hex letters of that word.
    if end < len(text) and text[end].isalpha() and candidate and candidate[-1] in _HEX_CHARS:
        colon_idx = candidate.rfind(":")
        if colon_idx == -1:
            return tok
        suffix = candidate[colon_idx:] + suffix
        candidate = candidate[:colon_idx]

    # Preserve trailing sentence dot(s) or a single trailing delimiter colon.
    stripped_dots = candidate.rstrip(".")
    if len(stripped_dots) < len(candidate):
        suffix = candidate[len(stripped_dots) :] + suffix
        candidate = stripped_dots
    if candidate.endswith(":") and not candidate.endswith("::"):
        suffix = ":" + suffix
        candidate = candidate[:-1]

    if ":" not in candidate:
        return tok

    try:
        ipaddress.IPv6Address(candidate)
    except ValueError:
        return tok
    return f"{prefix}[ip]{suffix}"


def redact_private(value: Any) -> Any:
    """Recursively strip UUIDs, MACs, and IP addresses from strings/containers."""
    if isinstance(value, str):
        value = _UUID_RE.sub("[id]", value)
        value = _MAC_RE.sub(_replace_mac, value)
        value = _IPV6_RE.sub(_replace_ipv6, value)
        return _IPV4_RE.sub(_replace_ipv4, value)
    if isinstance(value, dict):
        return {k: redact_private(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_private(item) for item in value]
    return value


def _normalize_member_path(name: str) -> str:
    """Normalize a tar member path without flattening directories."""
    cleaned = posixpath.normpath(name.replace("\\", "/")).lstrip("/")
    if cleaned in ("", "."):
        return ""
    return cleaned


def _unpack_archive(data: bytes) -> dict[str, str]:
    """Safely decompress a .tar.gz crash archive into memory."""
    if not data:
        raise ReportParseError("Incident report archive is unreadable")
    files: dict[str, str] = {}
    plain_buf = bytearray()
    remaining = data
    try:
        while remaining:
            budget = MAX_UNPACKED_BYTES - len(plain_buf)
            decomp = zlib.decompressobj(wbits=31)
            chunk = decomp.decompress(remaining, budget + 1)
            plain_buf += chunk
            if len(plain_buf) > MAX_UNPACKED_BYTES or decomp.unconsumed_tail:
                raise ReportParseError("Incident report exceeded maximum unpacked size")
            flushed = decomp.flush(MAX_UNPACKED_BYTES - len(plain_buf) + 1)
            plain_buf += flushed
            if len(plain_buf) > MAX_UNPACKED_BYTES:
                raise ReportParseError("Incident report exceeded maximum unpacked size")
            if not decomp.eof:
                raise ReportParseError("Incident report archive is truncated")
            remaining = decomp.unused_data

        total_extracted = 0
        with tarfile.open(fileobj=io.BytesIO(plain_buf), mode="r:") as archive:
            for count, member in enumerate(archive):
                if count >= MAX_MEMBERS:
                    break
                if member.issparse() or "GNU.sparse.major" in (
                    member.pax_headers or {}
                ):
                    raise ReportParseError("Sparse tar members are not supported")
                if not member.isfile():
                    continue
                norm_path = _normalize_member_path(member.name)
                if not norm_path:
                    continue
                base = norm_path.rsplit("/", 1)[-1]
                if not (
                    LOG_FILES_RE.fullmatch(base) or base in ("ifconfig", "link_stats")
                ):
                    continue
                stream = archive.extractfile(member)
                if stream is None:
                    continue
                with stream:
                    remaining_budget = MAX_UNPACKED_BYTES - total_extracted
                    read_limit = min(MAX_MEMBER_BYTES, remaining_budget)
                    raw_bytes = stream.read(read_limit + 1)
                    if len(raw_bytes) > remaining_budget:
                        raise ReportParseError(
                            "Incident report exceeded maximum unpacked size"
                        )
                    if len(raw_bytes) > MAX_MEMBER_BYTES:
                        raw_bytes = raw_bytes[:MAX_MEMBER_BYTES]
                    total_extracted += len(raw_bytes)
                    files[norm_path] = raw_bytes.decode("utf-8", "replace")
    except (zlib.error, tarfile.TarError, EOFError, ValueError, OSError) as err:
        raise ReportParseError("Incident report archive is unreadable") from err
    return files


def _mlan_has_no_ip(ifconfig_text: str) -> bool:
    """Return True if mlan0 exists in ifconfig output without an inet addr."""
    for block in re.split(r"\n(?=\S)", ifconfig_text):
        if block.startswith("mlan0"):
            return "inet addr" not in block
    return False


def _parse_link_stats(text: str) -> dict[str, int]:
    """Extract valid numeric Wi-Fi link counters from marvell_stats/link_stats."""
    parsed = {
        k.strip(): int(v)
        for k, v in re.findall(r"^([^:\n]+):\s*(-?\d+)\s*$", text, re.MULTILINE)
    }
    stats: dict[str, int] = {}
    rssi = parsed.get("Rx RSSI avg", 0)
    if -100 <= rssi < 0:
        stats["average_signal_dbm"] = rssi
    for src, dst in (
        ("Beacon count", "beacons_received"),
        ("Beacon missing", "beacons_missed"),
    ):
        if parsed.get(src, -1) >= 0:
            stats[dst] = parsed[src]
    return stats


def analyse_incident_archive(data: bytes) -> dict[str, Any]:
    """Analyze one .tar.gz crash report and return structured, log-free findings."""
    files = _unpack_archive(data)
    logs: list[str] = []
    ifconfigs: list[str] = []
    link_stats_texts: list[str] = []

    for path, txt in files.items():
        base = path.rsplit("/", 1)[-1]
        if LOG_FILES_RE.fullmatch(base):
            logs.append(txt)
        elif base == "ifconfig":
            ifconfigs.append(txt)
        elif base == "link_stats":
            link_stats_texts.append(txt)

    findings: list[dict[str, Any]] = []

    for sig in SIGNATURES:
        hits = sum(len(sig.pattern.findall(txt)) for txt in logs)
        if hits >= sig.minimum:
            findings.append(
                {
                    "code": sig.code,
                    "meaning": sig.meaning,
                    "count": hits,
                    "advice_key": sig.advice_key,
                }
            )

    if any(_mlan_has_no_ip(txt) for txt in ifconfigs):
        findings.append(
            {
                "code": "no_ip_address",
                "meaning": "Speaker had no IP address on mlan0 when the report was captured.",
                "count": 1,
                "advice_key": "address",
            }
        )

    link: dict[str, int] = {}
    for txt in link_stats_texts:
        link.update(_parse_link_stats(txt))

    return {
        "findings": findings,
        "link": link,
    }


def format_iso_utc(timestamp: float | int | None) -> str | None:
    """Format a Unix epoch timestamp as an ISO-8601 UTC string."""
    if timestamp is None or isinstance(timestamp, bool):
        return None
    try:
        if isinstance(timestamp, float) and not math.isfinite(timestamp):
            return None
        seconds = int(timestamp)
        if not (_MIN_EPOCH_SECONDS <= seconds <= _MAX_EPOCH_SECONDS):
            return None
        moment = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds)
    except (OverflowError, ValueError, OSError, TypeError):
        return None
    return moment.isoformat().replace("+00:00", "Z")


def summarize_diagnostics(
    reports: list[dict[str, Any]],
    *,
    current_rssi_dbm: int | None,
    weak_threshold_dbm: int = -70,
) -> dict[str, Any]:
    """Aggregate individual parsed reports into a single status, summary, and advice list."""
    advice_keys: set[str] = set()
    summary: list[str] = []
    found_codes: set[str] = set()
    meaning_counts: dict[str, int] = {}

    if current_rssi_dbm is not None and current_rssi_dbm <= weak_threshold_dbm:
        summary.append(f"Wi-Fi signal is weak right now ({current_rssi_dbm} dBm).")
        advice_keys.add("wifi")

    readable = 0
    for report in reports:
        if "error" in report:
            continue
        readable += 1
        for finding in report.get("findings", []):
            code = finding["code"]
            found_codes.add(code)
            advice_keys.add(finding["advice_key"])
            meaning = finding["meaning"]
            meaning_counts[meaning] = meaning_counts.get(meaning, 0) + 1

    for meaning, count in sorted(
        meaning_counts.items(), key=lambda pair: pair[1], reverse=True
    ):
        summary.append(f"{meaning} (in {count} of {readable} reports)")

    failed = len(reports) - readable
    if failed > 0:
        summary.append(f"{failed} crash report(s) could not be read.")

    if not summary:
        summary.append("No known problem found.")

    primary_issue = "healthy"
    for candidate in SEVERITY_ORDER:
        if candidate in found_codes:
            primary_issue = candidate
            break
    if primary_issue == "healthy" and current_rssi_dbm is not None and current_rssi_dbm <= weak_threshold_dbm:
        primary_issue = "weak_wifi"

    advice = [text for key, text in ADVICE_TEXT.items() if key in advice_keys]
    return {
        "status": primary_issue,
        "codes": sorted(found_codes),
        "summary": summary,
        "advice": advice,
        "reports_analyzed": readable,
        "reports": [
            {
                "time": r.get("time"),
                "findings": [
                    {k: v for k, v in f.items() if k != "advice_key"}
                    for f in r.get("findings", [])
                ],
                "link": r.get("link", {}),
                **({"error": r["error"]} if "error" in r else {}),
            }
            for r in reports
        ],
    }
