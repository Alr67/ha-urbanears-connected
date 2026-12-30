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
import re
import tarfile
from typing import Any
import zlib

MAX_UNPACKED_BYTES = 32 * 1024 * 1024
MAX_MEMBER_BYTES = 4 * 1024 * 1024
MAX_MEMBERS = 200
FLAPPING_THRESHOLD = 10

_UUID_RE = re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.IGNORECASE)
_MAC_RE = re.compile(
    r"(?<![0-9a-f:-])[0-9a-f]{2}(?:([:-])[0-9a-f]{2})(?:\1[0-9a-f]{2}){4}(?![0-9a-f:-])",
    re.IGNORECASE,
)
_IPV4_RE = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_IPV6_RE = re.compile(r"(?<![\w:])[0-9a-f]*:[0-9a-f:]*:[0-9a-f:.]*(?![\w:])", re.IGNORECASE)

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


def _replace_ipv6(match: re.Match[str]) -> str:
    try:
        ipaddress.IPv6Address(match[0].rstrip("."))
    except ValueError:
        return match[0]
    return "[ip]"


def redact_private(value: Any) -> Any:
    """Recursively strip UUIDs, MACs, and IP addresses from strings/containers."""
    if isinstance(value, str):
        value = _UUID_RE.sub("[id]", value)
        value = _MAC_RE.sub("[mac]", value)
        value = _IPV4_RE.sub("[ip]", value)
        return _IPV6_RE.sub(_replace_ipv6, value)
    if isinstance(value, dict):
        return {k: redact_private(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_private(item) for item in value]
    return value


def _unpack_archive(data: bytes) -> dict[str, str]:
    """Safely decompress a .tar.gz crash archive into memory."""
    decomp = zlib.decompressobj(wbits=31)
    files: dict[str, str] = {}
    try:
        plain = decomp.decompress(data, MAX_UNPACKED_BYTES)
        if decomp.unconsumed_tail:
            raise ReportParseError("Incident report exceeded maximum unpacked size")
        with tarfile.open(fileobj=io.BytesIO(plain), mode="r:") as archive:
            for count, member in enumerate(archive):
                if count >= MAX_MEMBERS:
                    break
                if member.isfile() and (stream := archive.extractfile(member)):
                    content = stream.read(MAX_MEMBER_BYTES).decode("utf-8", "replace")
                    files[member.name.rsplit("/", 1)[-1]] = content
    except (zlib.error, tarfile.TarError, EOFError) as err:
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
    logs = [txt for name, txt in files.items() if LOG_FILES_RE.fullmatch(name)]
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

    if _mlan_has_no_ip(files.get("ifconfig", "")):
        findings.append(
            {
                "code": "no_ip_address",
                "meaning": "Speaker had no IP address on mlan0 when the report was captured.",
                "count": 1,
                "advice_key": "address",
            }
        )

    return {
        "findings": findings,
        "link": _parse_link_stats(files.get("link_stats", "")),
    }


def format_iso_utc(timestamp: float | int | None) -> str | None:
    """Format a Unix epoch timestamp as an ISO-8601 UTC string."""
    if timestamp is None:
        return None
    moment = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=int(timestamp))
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
