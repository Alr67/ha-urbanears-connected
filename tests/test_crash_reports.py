"""Tests for in-memory crash report analysis, redaction, and diagnostic summaries."""

from __future__ import annotations

import gzip
import io
import tarfile

import pytest

from custom_components.urbanears_speaker import crash_reports as cr
from custom_components.urbanears_speaker.crash_reports import (
    FLAPPING_THRESHOLD,
    MAX_UNPACKED_BYTES,
    ReportParseError,
    SEVERITY_ORDER,
    analyse_incident_archive,
    format_iso_utc,
    redact_private,
    summarize_diagnostics,
)
from fake_speaker import (
    build_all_signatures_incident_tar_gz,
    build_clean_incident_tar_gz,
    build_incident_tar_gz,
)


def test_analyse_all_six_signatures_and_link_stats() -> None:
    """Verify all 6 crash signatures and Marvell link_stats are detected accurately."""
    archive = build_all_signatures_incident_tar_gz()
    result = analyse_incident_archive(archive)

    by_code = {f["code"]: f for f in result["findings"]}
    assert set(by_code) == {
        "network_reboot",
        "wifi_flapping",
        "no_ip_address",
        "watchdog",
        "too_many_open_files",
        "bluetooth_gave_up",
    }
    assert by_code["network_reboot"]["count"] == 1
    assert by_code["wifi_flapping"]["count"] == 12
    assert by_code["no_ip_address"]["count"] == 1
    assert by_code["watchdog"]["count"] == 1
    assert by_code["too_many_open_files"]["count"] == 1
    assert by_code["bluetooth_gave_up"]["count"] == 1

    assert result["link"] == {
        "average_signal_dbm": -74,
        "beacons_received": 1245,
        "beacons_missed": 37,
    }


def test_analyse_clean_archive() -> None:
    """Verify a healthy archive yields zero findings and valid link stats."""
    result = analyse_incident_archive(build_clean_incident_tar_gz())
    assert result["findings"] == []
    assert result["link"] == {
        "average_signal_dbm": -55,
        "beacons_received": 5000,
        "beacons_missed": 2,
    }


def test_wifi_flapping_respects_threshold() -> None:
    """Verify wifi_flapping requires at least FLAPPING_THRESHOLD link-lost events."""
    below = "\n".join("EVENT: Link lost" for _ in range(FLAPPING_THRESHOLD - 1))
    res_below = analyse_incident_archive(build_incident_tar_gz(dmesg=below))
    assert res_below["findings"] == []

    at_threshold = "\n".join("EVENT: Link lost" for _ in range(FLAPPING_THRESHOLD))
    res_at = analyse_incident_archive(build_incident_tar_gz(dmesg=at_threshold))
    assert [f["code"] for f in res_at["findings"]] == ["wifi_flapping"]
    assert res_at["findings"][0]["count"] == FLAPPING_THRESHOLD


def test_only_known_log_files_are_scanned() -> None:
    """Verify signatures in non-log files are ignored while rotated messages.0 is scanned."""
    ignored = build_incident_tar_gz(
        extra_files={"incident/notes.txt": "has detected network failure\nToo many open files\n"}
    )
    assert analyse_incident_archive(ignored)["findings"] == []

    rotated = build_incident_tar_gz(
        extra_files={"incident/messages.0": "daemon.err: Too many open files\n"}
    )
    assert [f["code"] for f in analyse_incident_archive(rotated)["findings"]] == [
        "too_many_open_files"
    ]


def test_mlan_no_ip_only_triggers_when_mlan0_lacks_inet_addr() -> None:
    """Verify no_ip_address triggers only when mlan0 exists without inet addr."""
    with_ip = (
        "mlan0     Link encap:Ethernet  HWaddr 02:00:00:11:22:33\n"
        "          inet addr:192.0.2.42  Mask:255.255.255.0\n"
    )
    assert analyse_incident_archive(build_incident_tar_gz(ifconfig=with_ip))["findings"] == []

    without_mlan = (
        "lo        Link encap:Local Loopback\n"
        "          inet addr:127.0.0.1  Mask:255.0.0.0\n"
    )
    assert (
        analyse_incident_archive(build_incident_tar_gz(ifconfig=without_mlan))["findings"]
        == []
    )

    no_ip = (
        "mlan0     Link encap:Ethernet  HWaddr 02:00:00:11:22:33\n"
        "          UP BROADCAST MULTICAST  MTU:1500\n"
    )
    assert [
        f["code"] for f in analyse_incident_archive(build_incident_tar_gz(ifconfig=no_ip))["findings"]
    ] == ["no_ip_address"]


def test_link_stats_filters_out_of_range_values() -> None:
    """Verify invalid/sentinel link_stats values are ignored."""
    weird_stats = (
        "Rx RSSI avg: 0\n"
        "Beacon count: -5\n"
        "Beacon missing: 12\n"
    )
    result = analyse_incident_archive(build_incident_tar_gz(link_stats=weird_stats))
    assert result["link"] == {"beacons_missed": 12}

    too_low_rssi = "Rx RSSI avg: -101\nBeacon count: 0\n"
    result2 = analyse_incident_archive(build_incident_tar_gz(link_stats=too_low_rssi))
    assert result2["link"] == {"beacons_received": 0}


@pytest.mark.parametrize(
    "corrupt_blob",
    [
        b"not a gzip stream at all",
        gzip.compress(b"valid gzip wrapping garbage that is not a tar archive"),
        build_clean_incident_tar_gz()[:20],
    ],
)
def test_corrupted_archives_raise_report_parse_error(corrupt_blob: bytes) -> None:
    """Verify corrupted or truncated archives raise ReportParseError."""
    with pytest.raises(ReportParseError):
        analyse_incident_archive(corrupt_blob)


def test_decompression_bomb_rejected() -> None:
    """Verify archives decompressing past MAX_UNPACKED_BYTES are rejected."""
    # 33 MiB of zeros compresses to ~33 KiB in gzip.
    bomb = gzip.compress(b"\x00" * (MAX_UNPACKED_BYTES + 1024 * 1024))
    assert len(bomb) < 128 * 1024
    with pytest.raises(ReportParseError, match="maximum unpacked size"):
        analyse_incident_archive(bomb)


def test_member_count_and_size_caps(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify MAX_MEMBERS and MAX_MEMBER_BYTES limits are enforced during unpack."""
    monkeypatch.setattr(cr, "MAX_MEMBERS", 2)
    monkeypatch.setattr(cr, "MAX_MEMBER_BYTES", 32)

    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:") as tar:
        for idx, (name, payload) in enumerate(
            [
                ("incident/a.txt", b"hello"),
                ("incident/messages", b"x" * 40 + b"Too many open files"),
                ("incident/dmesg", b"has detected network failure"),
            ]
        ):
            info = tarfile.TarInfo(name=name)
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))

    blob = gzip.compress(tar_buf.getvalue())
    result = analyse_incident_archive(blob)
    # Third member (dmesg) skipped by MAX_MEMBERS=2, and "Too many open files"
    # in messages sits past MAX_MEMBER_BYTES=32.
    assert result["findings"] == []


def test_redact_private_strips_identifiers_and_preserves_metadata() -> None:
    """Verify redact_private removes IPv4, IPv6, MAC, UUID while keeping timestamps & firmware."""
    sample = {
        "ipv4": "Connected to 192.0.2.42 and 198.51.100.10",
        "ipv6": ["2001:db8::1", "fe80::1ff:fe23:4567:890a"],
        "macs": ("02:00:00:aa:bb:cc", "02-00-00-DE-AD-01"),
        "uuid": "device 12345678-1234-5678-1234-567812345678 ready",
        "timestamp": "2025-12-30T16:57:45Z",
        "clock": "16:57:45",
        "firmware": "ir-mmi-FS2026-0500-0032_V1.3.26.EX75580-1A17",
        "count": 42,
        "flag": True,
        "none": None,
    }
    redacted = redact_private(sample)

    assert redacted["ipv4"] == "Connected to [ip] and [ip]"
    assert redacted["ipv6"] == ["[ip]", "[ip]"]
    assert redacted["macs"] == ["[mac]", "[mac]"]
    assert redacted["uuid"] == "device [id] ready"
    assert redacted["timestamp"] == "2025-12-30T16:57:45Z"
    assert redacted["clock"] == "16:57:45"
    assert redacted["firmware"] == "ir-mmi-FS2026-0500-0032_V1.3.26.EX75580-1A17"
    assert redacted["count"] == 42
    assert redacted["flag"] is True
    assert redacted["none"] is None


def _report_with_codes(*codes: str) -> dict[str, object]:
    return {
        "time": "2025-12-30T12:00:00Z",
        "findings": [
            {
                "code": code,
                "meaning": f"Meaning for {code}",
                "count": 1,
                "advice_key": "wifi" if code in ("network_reboot", "wifi_flapping") else "restart",
            }
            for code in codes
        ],
        "link": {},
    }


def test_summarize_diagnostics_priority_ordering() -> None:
    """Verify primary status priority: SEVERITY_ORDER > weak_wifi > healthy."""
    assert SEVERITY_ORDER == (
        "network_reboot",
        "wifi_flapping",
        "no_ip_address",
        "watchdog",
        "too_many_open_files",
        "bluetooth_gave_up",
    )

    # Check every adjacent pair in SEVERITY_ORDER
    for higher, lower in zip(SEVERITY_ORDER, SEVERITY_ORDER[1:], strict=False):
        summary = summarize_diagnostics(
            [_report_with_codes(lower, higher)],
            current_rssi_dbm=-75,
        )
        assert summary["status"] == higher

    # Lowest signature still outranks weak_wifi
    bt_and_weak = summarize_diagnostics(
        [_report_with_codes("bluetooth_gave_up")],
        current_rssi_dbm=-78,
    )
    assert bt_and_weak["status"] == "bluetooth_gave_up"

    # weak_wifi outranks healthy when RSSI <= -70
    weak_only = summarize_diagnostics(
        [{"time": "2025-12-30T12:00:00Z", "findings": [], "link": {}}],
        current_rssi_dbm=-70,
    )
    assert weak_only["status"] == "weak_wifi"
    assert any("weak right now" in line for line in weak_only["summary"])
    assert weak_only["advice"]

    # healthy when RSSI > -70 and no findings
    healthy = summarize_diagnostics(
        [{"time": "2025-12-30T12:00:00Z", "findings": [], "link": {}}],
        current_rssi_dbm=-55,
    )
    assert healthy["status"] == "healthy"
    assert healthy["summary"] == ["No known problem found."]
    assert healthy["advice"] == []


def test_summarize_diagnostics_handles_errors_and_strips_advice_key() -> None:
    """Verify failed reports are counted and advice_key is excluded from output findings."""
    summary = summarize_diagnostics(
        [
            _report_with_codes("watchdog"),
            {"time": "2025-12-30T11:00:00Z", "error": "Archive unreadable"},
        ],
        current_rssi_dbm=-50,
    )
    assert summary["status"] == "watchdog"
    assert summary["reports_analyzed"] == 1
    assert any("1 crash report(s) could not be read." in line for line in summary["summary"])
    assert "advice_key" not in summary["reports"][0]["findings"][0]
    assert summary["reports"][1]["error"] == "Archive unreadable"


def test_format_iso_utc() -> None:
    """Verify Unix epoch to ISO-8601 UTC formatting."""
    assert format_iso_utc(None) is None
    assert format_iso_utc(0) == "1970-01-01T00:00:00Z"
    assert format_iso_utc(1735500000) == "2024-12-29T19:20:00Z"
