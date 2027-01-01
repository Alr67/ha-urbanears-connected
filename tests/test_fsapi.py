"""Tests for the async FSAPI and local telemetry client."""

from __future__ import annotations

import base64

import aiohttp
from aiohttp.test_utils import TestServer
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding
import pytest

from urbanears_connected import fsapi as fsapi_mod
from custom_components.urbanears_speaker.const import (
    NODE_EQ_PRESET,
    NODE_EQ_PRESETS,
    NODE_FRIENDLY_NAME,
    NODE_LED_INTENSITY,
    NODE_MUTE,
    NODE_POWER,
    NODE_RSSI,
    NODE_VOLUME,
)
from custom_components.urbanears_speaker.coordinator import POLLED_NODES
from custom_components.urbanears_speaker.fsapi import (
    FsApiAuthError,
    FsApiConnectionError,
    FsApiError,
    UrbanearsApi,
    estimate_rssi_dbm,
    validate_local_host,
)
from fake_speaker import FakeSpeaker


async def test_get_and_set_scalar_nodes(
    api: UrbanearsApi, fake_speaker: FakeSpeaker
) -> None:
    """Verify scalar GET, get_optional, and SET operations."""
    assert await api.get(NODE_POWER) == 1
    assert await api.get(NODE_FRIENDLY_NAME) == "Living Room Baggen"
    assert await api.get(NODE_VOLUME) == 14
    assert await api.get(NODE_LED_INTENSITY) == 5

    await api.set(NODE_VOLUME, 20)
    await api.set(NODE_MUTE, 1)
    await api.set(NODE_EQ_PRESET, 3)
    await api.set(NODE_LED_INTENSITY, 10)

    assert await api.get(NODE_VOLUME) == 20
    assert await api.get(NODE_MUTE) == 1
    assert await api.get(NODE_EQ_PRESET) == 3
    assert await api.get(NODE_LED_INTENSITY) == 10

    # Missing node: get raises FsApiError, get_optional returns None.
    with pytest.raises(FsApiError) as exc_info:
        await api.get("sys.nonexistent.node")
    assert exc_info.value.status == "FS_NODE_DOES_NOT_EXIST"
    assert await api.get_optional("sys.nonexistent.node") is None

    # Out-of-range write rejected by speaker.
    with pytest.raises(FsApiError) as exc_info:
        await api.set(NODE_VOLUME, 99)
    assert exc_info.value.status == "FS_NODE_BLOCKED"
    assert fake_speaker.nodes["netRemote.sys.audio.volume"] == 20


async def test_wrong_pin_raises_auth_error(speaker_server: TestServer) -> None:
    """Verify HTTP 403 PIN rejections raise FsApiAuthError across all operations."""
    async with aiohttp.ClientSession() as session:
        bad_api = UrbanearsApi(
            session,
            host="127.0.0.1",
            pin="9999",
            port=speaker_server.port,
            cast_port=speaker_server.port,
            allow_loopback=True,
        )
        with pytest.raises(FsApiAuthError):
            await bad_api.get(NODE_POWER)
        with pytest.raises(FsApiAuthError):
            await bad_api.get_optional(NODE_POWER)
        with pytest.raises(FsApiAuthError):
            await bad_api.set(NODE_VOLUME, 10)
        with pytest.raises(FsApiAuthError):
            await bad_api.get_multiple([NODE_POWER, NODE_VOLUME])
        with pytest.raises(FsApiAuthError):
            await bad_api.get_list(NODE_EQ_PRESETS)


async def test_get_multiple_chunks_under_firmware_limit(
    api: UrbanearsApi, fake_speaker: FakeSpeaker, speaker_server: TestServer
) -> None:
    """Verify large GET_MULTIPLE calls split into <=380-char batches and succeed."""
    result = await api.get_multiple(POLLED_NODES)

    assert len(result) == len(POLLED_NODES)
    assert result[NODE_POWER] == 1
    assert result[NODE_VOLUME] == 14
    assert result[NODE_RSSI] == 65
    assert result[NODE_FRIENDLY_NAME] == "Living Room Baggen"

    # Must have split into multiple requests, every single one <= firmware limit.
    assert len(fake_speaker.get_multiple_calls) >= 3
    for call in fake_speaker.get_multiple_calls:
        assert call["query_length"] <= fake_speaker.max_multi_query_length

    # Confirm the fake speaker itself enforces the 380-char firmware limit on raw requests.
    oversized_query = "&".join(f"node=netRemote.{node}" for node in POLLED_NODES)
    assert len(f"pin=1234&{oversized_query}") > fake_speaker.max_multi_query_length
    async with aiohttp.ClientSession() as session:
        async with session.get(
            f"http://127.0.0.1:{speaker_server.port}/fsapi/GET_MULTIPLE?pin=1234&{oversized_query}"
        ) as resp:
            assert resp.status == 200
            assert await resp.text() == ""


async def test_list_get_next_pagination(
    api: UrbanearsApi, fake_speaker: FakeSpeaker
) -> None:
    """Verify LIST_GET_NEXT paginates across pages and honours limit."""
    items = await api.get_list(NODE_EQ_PRESETS, max_items=3)
    labels = [fields["label"] for _, fields in items]
    assert labels == [
        "My EQ",
        "Normal",
        "Flat",
        "Jazz",
        "Rock",
        "Movie",
        "Classic",
        "Pop",
        "News",
    ]
    # 9 items with max_items=3 takes 3 calls (start keys -1, 2, 5).
    eq_calls = [c for c in fake_speaker.list_calls if c[0] == "netRemote.sys.caps.eqPresets"]
    assert [(start, size) for _, start, size in eq_calls] == [(-1, 3), (2, 3), (5, 3)]

    # Respect limit smaller than total items.
    limited = await api.get_list(NODE_EQ_PRESETS, max_items=2, limit=5)
    assert len(limited) == 5
    assert [fields["label"] for _, fields in limited] == [
        "My EQ",
        "Normal",
        "Flat",
        "Jazz",
        "Rock",
    ]

    # Empty list returns FS_LIST_END cleanly.
    fake_speaker.lists["netRemote.test.empty"] = []
    assert await api.get_list("test.empty") == []


async def test_presets_lifecycle(
    api: UrbanearsApi, fake_speaker: FakeSpeaker
) -> None:
    """Verify listing, playing, saving, and deleting presets (slots 0..6)."""
    presets = await api.get_presets()
    assert set(presets) == {0, 1, 2}
    assert presets[0]["name"] == "BBC Radio 6 Music"
    assert presets[1]["name"] == "FIP Radio"

    # Play preset 1 (slot 1 -> "FIP Radio")
    await api.play_preset(1)
    assert fake_speaker.nodes["netRemote.nav.preset.currentPreset"] == 1
    assert fake_speaker.nodes["netRemote.play.info.name"] == "FIP Radio"

    # Save currently playing station into empty slot 4
    fake_speaker.nodes["netRemote.play.info.name"] = "SomaFM Groove Salad"
    await api.save_preset(4)
    presets = await api.get_presets()
    assert presets[4]["name"] == "SomaFM Groove Salad"

    # Delete preset in slot 1
    await api.delete_preset(1)
    presets = await api.get_presets()
    assert 1 not in presets
    assert 4 in presets


async def test_radio_browsing_search_and_playback(
    api: UrbanearsApi, fake_speaker: FakeSpeaker
) -> None:
    """Verify internet radio directory browsing, nested search discovery, and playback."""
    root_items = await api.browse_radio()
    assert [item.name for item in root_items] == ["Local Radio", "Stations", "Podcasts"]
    assert all(item.is_folder for item in root_items)

    # Walk Stations -> Genres -> Jazz
    jazz_items = await api.browse_radio([1, 1, 0])
    assert [item.name for item in jazz_items] == ["Smooth Jazz 24/7", "Paris Jazz FM"]
    assert all(item.is_playable for item in jazz_items)
    assert await api.get_nav_num_items() == 2

    # Play a station by path + key
    await api.play_radio_item([1, 1, 0], 1)
    assert fake_speaker.nodes["netRemote.play.info.name"] == "Paris Jazz FM"
    assert fake_speaker.last_selected_radio_item == ([1, 1, 0], 1, None)

    # Search discovers nested Search entry under Stations ([1, 0]) and filters stations
    search_path, results = await api.search_radio_stations("jazz")
    assert search_path == [1, 0]
    assert [item.name for item in results] == ["Smooth Jazz 24/7", "Paris Jazz FM"]

    # Play a station from search results
    await api.play_radio_item(search_path, results[0].key, search_term="jazz")
    assert fake_speaker.nodes["netRemote.play.info.name"] == "Smooth Jazz 24/7"
    assert fake_speaker.last_selected_radio_item == ([1, 0], 0, "jazz")


async def test_cast_uptime(api: UrbanearsApi, fake_speaker: FakeSpeaker) -> None:
    """Verify Google Cast eureka_info uptime parsing and error resilience."""
    assert await api.get_uptime() == 86400

    fake_speaker.uptime_seconds = 123
    assert await api.get_uptime() == 123

    # HTTP error returns None gracefully
    fake_speaker.eureka_status = 500
    assert await api.get_uptime() is None

    # Invalid JSON returns None gracefully
    fake_speaker.eureka_status = 200
    fake_speaker.eureka_raw_body = "not-json"
    assert await api.get_uptime() is None


async def test_incidents_list_download_and_size_limit(
    api: UrbanearsApi,
    fake_speaker: FakeSpeaker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify incident listing (newest-first), valid download, and size cap enforcement."""
    incidents = await api.get_incidents()
    assert len(incidents) == 2
    # Sorted newest-first
    assert incidents[0]["time"] > incidents[1]["time"]
    assert incidents[0]["path"] == "/fsir/report_002/crash_clean.tar.gz"
    assert incidents[1]["path"] == "/fsir/report_001/crash_all.tar.gz"

    blob = await api.download_incident(incidents[1])
    assert blob == fake_speaker.incident_blobs["/fsir/report_001/crash_all.tar.gz"]

    # Bounded download rejects payloads larger than MAX_REPORT_BYTES
    monkeypatch.setattr(fsapi_mod, "MAX_REPORT_BYTES", 32)
    with pytest.raises(FsApiError, match="exceeded size limit"):
        await api.download_incident(incidents[1])


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "/fsir/../../etc/passwd",
        "/fsir/report_001/../../secret.tar.gz",
        "/fsir/report_001/sub/crash.tar.gz",
        "/etc/report_001/crash.tar.gz",
        "/fsir/report_001/crash.zip",
        "http://192.0.2.1/fsir/report_001/crash.tar.gz",
    ],
)
async def test_incident_download_rejects_path_traversal(
    api: UrbanearsApi, bad_path: str
) -> None:
    """Verify download_incident strictly validates /fsir/<folder>/<file>.tar.gz paths."""
    with pytest.raises(FsApiError, match="Unexpected incident report path"):
        await api.download_incident({"path": bad_path})


@pytest.mark.parametrize(
    "bad_host",
    [
        "",
        "   ",
        "8.8.8.8",
        "1.1.1.1",
        "93.184.216.34",
        "169.254.1.10",
        "0.0.0.0",
        "127.0.0.1",
        "localhost",
        "evil.com",
        "192.168.1.1@169.254.169.254",
    ],
)
def test_rejects_non_private_ips(bad_host: str) -> None:
    """Verify validate_local_host rejects public, loopback, link-local, SSRF, and empty hosts."""
    with pytest.raises(FsApiError):
        validate_local_host(bad_host)


@pytest.mark.parametrize(
    "good_host",
    [
        "192.168.1.50",
        "10.0.0.12",
        "172.16.4.20",
        "baggen.local",
    ],
)
def test_accepts_private_ips_and_local_hostnames(good_host: str) -> None:
    """Verify validate_local_host accepts private IPv4 and local hostnames."""
    assert validate_local_host(good_host) == good_host
    assert validate_local_host("127.0.0.1", allow_loopback=True) == "127.0.0.1"


async def test_rsa_provisioning_nodes_on_fake_speaker(
    api: UrbanearsApi, fake_speaker: FakeSpeaker
) -> None:
    """Verify RSA public key, WLAN scan, AP select, encrypted passphrase, and commit."""
    pem = await api.get("sys.rsa.publicKey")
    assert isinstance(pem, str) and "BEGIN PUBLIC KEY" in pem

    pub_key = serialization.load_pem_public_key(pem.encode("ascii"))
    ciphertext = pub_key.encrypt(b"super-secret-wifi-pass", padding.PKCS1v15())
    encoded_pass = base64.b64encode(ciphertext).decode("ascii")

    await api.set("sys.net.wlan.scan", 1)
    assert fake_speaker.wlan_scan_triggered is True

    scan_list = await api.get_list("sys.net.wlan.scanList")
    assert [fields["ssid"] for _, fields in scan_list] == [
        "HomeWiFi-24G",
        "StudioNet",
        "OpenGuest",
    ]

    await api.set("sys.net.wlan.selectAP", 1)
    await api.set("sys.net.wlan.setPassphrase", encoded_pass)
    await api.set("sys.net.commitChanges", 1)

    assert fake_speaker.selected_ap == 1
    assert fake_speaker.decrypted_passphrase == "super-secret-wifi-pass"
    assert fake_speaker.wlan_committed is True
    assert await api.get("sys.net.wlan.connectedSSID") == "StudioNet"


def test_estimate_rssi_dbm() -> None:
    """Verify Wi-Fi signal percentage to estimated dBm conversion."""
    assert estimate_rssi_dbm(0) == -80
    assert estimate_rssi_dbm(50) == -50
    assert estimate_rssi_dbm(100) == -20


async def test_unreachable_speaker_raises_connection_error() -> None:
    """Verify connection failures surface as FsApiConnectionError."""
    async with aiohttp.ClientSession() as session:
        dead_api = UrbanearsApi(
            session, host="127.0.0.1", port=1, cast_port=1, allow_loopback=True
        )
        with pytest.raises(FsApiConnectionError):
            await dead_api.get(NODE_POWER)


async def test_list_retries_fs_timeout_while_directory_loads(
    api: UrbanearsApi, fake_speaker: FakeSpeaker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page answered FS_TIMEOUT (radio batch still downloading) is retried."""
    monkeypatch.setattr(fsapi_mod, "LIST_TIMEOUT_RETRY_DELAY", 0)
    fake_speaker.list_timeouts[("netRemote.sys.caps.eqPresets", 2)] = 2
    items = await api.get_list(NODE_EQ_PRESETS, max_items=3)
    assert len(items) == 9
    retried = [c for c in fake_speaker.list_calls if c[:2] == ("netRemote.sys.caps.eqPresets", 2)]
    assert len(retried) == 3


async def test_presets_readable_outside_radio_mode(
    api: UrbanearsApi, fake_speaker: FakeSpeaker
) -> None:
    """Outside Internet Radio nav.status is 3, yet presets (and artwork) still load."""
    fake_speaker.nodes["netRemote.nav.status"] = 3
    presets = await api.get_presets()
    assert presets[0]["name"]
    assert presets[0]["artwork"] == "http://192.0.2.10/bbc6.png"
