"""Integration tests for coordinator, entities, media browser, provisioning, and diagnostics."""

from __future__ import annotations

import json

import aiohttp
import pytest
import pytest_asyncio

from custom_components.urbanears_speaker.browse_media import (
    MEDIA_ID_PRESETS,
    MEDIA_ID_RADIO,
    MEDIA_ID_ROOT,
    TYPE_STATION,
    async_browse_speaker_media,
    async_play_speaker_media,
)
from custom_components.urbanears_speaker.button import async_setup_entry as setup_buttons
from custom_components.urbanears_speaker.const import (
    DOMAIN,
    NODE_BT_DISCOVERABLE,
    NODE_EQ_PRESET,
    NODE_FRIENDLY_NAME,
    NODE_INCIDENT_REPORTS_FULL,
    NODE_LED_INTENSITY,
    NODE_MODE,
    NODE_MUTE,
    NODE_POWER,
    NODE_RSSI,
    NODE_TRANSPORT_OPTIMISATION,
    NODE_VOLUME,
)
from custom_components.urbanears_speaker.coordinator import UrbanearsCoordinator
from custom_components.urbanears_speaker.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.urbanears_speaker.media_player import (
    async_setup_entry as setup_media_player,
)
from custom_components.urbanears_speaker.number import async_setup_entry as setup_numbers
from custom_components.urbanears_speaker.provisioning import SpeakerProvisioner
from custom_components.urbanears_speaker.select import async_setup_entry as setup_selects
from custom_components.urbanears_speaker.sensor import async_setup_entry as setup_sensors
from custom_components.urbanears_speaker.switch import async_setup_entry as setup_switches
from custom_components.urbanears_speaker.text import async_setup_entry as setup_texts
from homeassistant.components.media_player import (
    BrowseError,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    RepeatMode,
)


@pytest_asyncio.fixture
async def coordinator(hass, config_entry, api) -> UrbanearsCoordinator:
    """Create and run first refresh on an UrbanearsCoordinator."""
    coord = UrbanearsCoordinator(hass, config_entry, api)
    await coord.async_config_entry_first_refresh()
    if coord._health_task is not None:
        await coord._health_task
    config_entry.runtime_data = coord
    hass.config_entries.add(config_entry)
    return coord


async def test_coordinator_capabilities_and_repairs(hass, coordinator, fake_speaker):
    """Coordinator loads static capabilities, health diagnostics, and creates repair alert."""
    assert coordinator.info.model == "Baggen"
    assert coordinator.info.volume_steps == 33
    assert coordinator.info.led_supported is True
    assert coordinator.info.led_steps == 11
    assert len(coordinator.info.eq_presets) == 9
    assert [b.label for b in coordinator.info.eq_bands] == ["Bass", "Treble"]
    assert coordinator.incidents_count == 2
    assert coordinator.diagnostics_summary["status"] == "network_reboot"
    assert coordinator.uptime_seconds == 86400

    # network_reboot triggers an automatic HA Repair issue.
    issue_key = (DOMAIN, f"wifi_instability_{coordinator.config_entry.entry_id}")
    assert issue_key in hass._issues

    # When reports are cleared and signal is strong, Repair issue is removed.
    fake_speaker.lists[NODE_INCIDENT_REPORTS_FULL] = []
    fake_speaker.nodes[f"netRemote.{NODE_RSSI}"] = 80
    await coordinator.async_refresh()
    await coordinator.async_run_diagnostics(force=True)
    assert coordinator.diagnostics_summary["status"] == "healthy"
    assert issue_key not in hass._issues


async def test_media_player_controls_eq_and_browsing(hass, config_entry, coordinator, fake_speaker):
    """Media player handles playback, volume, EQ sound mode, sources, and radio browsing."""
    entities = []
    await setup_media_player(hass, config_entry, entities.extend)
    assert len(entities) == 1
    player = entities[0]

    assert player.state == MediaPlayerState.PLAYING
    assert player.sound_mode == "My EQ"
    assert "Rock" in (player.sound_mode_list or [])
    assert "AUX" in (player.source_list or [])
    assert "Internet Radio" in (player.source_list or [])

    await player.async_set_volume_level(0.5)
    assert fake_speaker.nodes[f"netRemote.{NODE_VOLUME}"] == 16

    await player.async_mute_volume(True)
    assert fake_speaker.nodes[f"netRemote.{NODE_MUTE}"] == 1

    await player.async_select_sound_mode("Rock")
    assert fake_speaker.nodes[f"netRemote.{NODE_EQ_PRESET}"] == 4

    # Browsing root, presets, and radio works while in Internet Radio mode.
    root_media = await async_browse_speaker_media(coordinator, None, MEDIA_ID_ROOT)
    assert len(root_media.children) == 2
    presets_media = await async_browse_speaker_media(coordinator, None, MEDIA_ID_PRESETS)
    assert len(presets_media.children) == 3
    radio_media = await async_browse_speaker_media(coordinator, None, MEDIA_ID_RADIO)
    assert len(radio_media.children) >= 1

    # Switch to Bluetooth -> browsing radio raises BrowseError instead of interrupting playback.
    await player.async_select_source("Bluetooth")
    assert fake_speaker.nodes[f"netRemote.{NODE_MODE}"] == 4
    with pytest.raises(BrowseError):
        await async_browse_speaker_media(coordinator, None, MEDIA_ID_RADIO)

    # Playing a station by name switches back to Internet Radio, searches, and plays it.
    await async_play_speaker_media(coordinator, TYPE_STATION, "SomaFM")
    assert fake_speaker.nodes[f"netRemote.{NODE_MODE}"] == 5
    assert fake_speaker.last_selected_radio_item is not None

    await player.async_turn_off()
    assert fake_speaker.nodes[f"netRemote.{NODE_POWER}"] == 0

    # Verify Frontier Silicon PlayCaps bitmask (including SEEK=0x100) and RepeatMode.ONE.
    fake_speaker.nodes["netRemote.play.caps"] = (1 << 0) | (1 << 2) | (1 << 8)
    await coordinator.async_refresh()
    feats = player.supported_features
    assert MediaPlayerEntityFeature.PAUSE in feats
    assert MediaPlayerEntityFeature.PLAY in feats
    assert MediaPlayerEntityFeature.NEXT_TRACK in feats
    assert MediaPlayerEntityFeature.SEEK in feats
    assert MediaPlayerEntityFeature.STOP not in feats

    await player.async_set_repeat(RepeatMode.ONE)
    assert fake_speaker.nodes["netRemote.play.repeat"] == 2
    assert player.repeat == RepeatMode.ONE


async def test_numbers_bass_treble_and_led(hass, config_entry, coordinator, fake_speaker):
    """Bass & Treble stay usable on any preset; moving one switches to My EQ."""
    # Start on Rock preset -> sliders still available so they can switch to My EQ.
    fake_speaker.nodes[f"netRemote.{NODE_EQ_PRESET}"] = 4
    await coordinator.async_refresh()

    entities = []
    await setup_numbers(hass, config_entry, entities.extend)
    by_key = {e._attr_translation_key: e for e in entities}
    assert set(by_key) == {"bass", "treble", "led_brightness"}
    assert by_key["bass"].available is True
    assert by_key["treble"].available is True
    assert by_key["led_brightness"].available is True

    await by_key["bass"].async_set_native_value(4)
    assert fake_speaker.nodes[f"netRemote.{NODE_EQ_PRESET}"] == 0  # My EQ
    assert fake_speaker.nodes["netRemote.sys.audio.eqCustom.param0"] == 4
    assert by_key["bass"].available is True
    assert by_key["treble"].available is True

    await by_key["treble"].async_set_native_value(-2)
    assert fake_speaker.nodes["netRemote.sys.audio.eqCustom.param1"] == -2

    await by_key["led_brightness"].async_set_native_value(3)
    assert fake_speaker.nodes[f"netRemote.{NODE_LED_INTENSITY}"] == 3


async def test_selects_switch_buttons_text_and_sensors(hass, config_entry, coordinator, fake_speaker):
    """All config and diagnostic entities read and write accurately."""
    selects = []
    await setup_selects(hass, config_entry, selects.extend)
    sel_by_key = {e._attr_translation_key: e for e in selects}
    assert set(sel_by_key) == {"equalizer", "preset", "preset_slot"}
    assert len(sel_by_key["preset_slot"].options) == 7
    assert sel_by_key["preset_slot"].options[3] == "4: Empty"
    await sel_by_key["preset_slot"].async_select_option("4: Empty")
    assert coordinator.selected_preset_slot == 3

    await sel_by_key["equalizer"].async_select_option("Jazz")
    assert fake_speaker.nodes[f"netRemote.{NODE_EQ_PRESET}"] == 3

    switches = []
    await setup_switches(hass, config_entry, switches.extend)
    assert len(switches) == 1
    await switches[0].async_turn_on()
    assert fake_speaker.nodes[f"netRemote.{NODE_TRANSPORT_OPTIMISATION}"] == 1

    buttons = []
    await setup_buttons(hass, config_entry, buttons.extend)
    btn_by_key = {e._attr_translation_key: e for e in buttons}
    assert set(btn_by_key) == {
        "bluetooth_pairing",
        "save_preset",
        "delete_preset",
        "run_diagnostics",
    }
    await btn_by_key["save_preset"].async_press()
    assert 3 in coordinator.presets
    await btn_by_key["delete_preset"].async_press()
    assert 3 not in coordinator.presets
    await btn_by_key["bluetooth_pairing"].async_press()
    assert fake_speaker.nodes[f"netRemote.{NODE_MODE}"] == 4  # Bluetooth
    assert fake_speaker.nodes[f"netRemote.{NODE_BT_DISCOVERABLE}"] == 1

    texts = []
    await setup_texts(hass, config_entry, texts.extend)
    assert len(texts) == 1
    await texts[0].async_set_value("Kitchen Baggen")
    assert fake_speaker.nodes[f"netRemote.{NODE_FRIENDLY_NAME}"] == "Kitchen Baggen"

    sensors = []
    await setup_sensors(hass, config_entry, sensors.extend)
    sens_by_key = {e._attr_translation_key: e for e in sensors}
    assert set(sens_by_key) == {
        "wifi_signal",
        "wifi_signal_percent",
        "last_restart",
        "multiroom_role",
        "crash_reports",
        "diagnostic_status",
    }
    assert sens_by_key["wifi_signal_percent"].native_value == fake_speaker.nodes[f"netRemote.{NODE_RSSI}"]
    assert sens_by_key["multiroom_role"].native_value == "solo"
    assert sens_by_key["diagnostic_status"].native_value == "network_reboot"


async def test_provisioning_end_to_end_rsa(fake_speaker, speaker_server):
    """SpeakerProvisioner scans networks and RSA-encrypts Wi-Fi passphrase (PEM & hex e:n)."""
    async with aiohttp.ClientSession() as session:
        provisioner = SpeakerProvisioner(
            session,
            host="127.0.0.1",
            pin=fake_speaker.pin,
            port=speaker_server.port,
            allow_loopback=True,
        )
        identity = await provisioner.identify()
        assert identity["model"] == "Baggen"

        networks = await provisioner.scan_networks(wait_seconds=0.0)
        assert any(net["ssid"] == "HomeWiFi-24G" for net in networks)

        # Verify Frontier Silicon native exponent:modulus hex public key + hex ciphertext
        pub_nums = fake_speaker.rsa_private_key.public_key().public_numbers()
        e_hex = format(pub_nums.e, "x")
        if len(e_hex) % 2:
            e_hex = "0" + e_hex
        n_hex = format(pub_nums.n, "x")
        if len(n_hex) % 2:
            n_hex = "0" + n_hex
        fake_speaker.nodes["netRemote.sys.rsa.publicKey"] = f"{e_hex}:{n_hex}"

        await provisioner.configure_wifi(
            ssid="HomeWiFi-24G",
            passphrase="super-secret-test-pass",
            friendly_name="Studio Baggen",
        )
        assert fake_speaker.decrypted_passphrase == "super-secret-test-pass"
        assert fake_speaker.raw_passphrase is not None
        assert all(c in "0123456789abcdef" for c in fake_speaker.raw_passphrase)
        assert fake_speaker.wlan_committed is True
        assert fake_speaker.nodes[f"netRemote.{NODE_FRIENDLY_NAME}"] == "Studio Baggen"


async def test_ha_diagnostics_redacts_private_fields(hass, config_entry, coordinator):
    """HA downloadable diagnostics redacts radio_id, serial, and private patterns."""
    diag = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diag["info"]["radio_id"] == "**REDACTED**"
    assert diag["info"]["serial"] == "**REDACTED**"
    dumped = json.dumps(diag)
    assert "02:00:00:11:22:33" not in dumped
    assert "UEB-00012345" not in dumped
    assert "192.0.2." not in dumped


async def test_config_flow_discovers_speakers_and_falls_back(hass, monkeypatch):
    """User flow presents discovered speakers directly, or falls back to manual form."""
    from custom_components.urbanears_speaker import config_flow as cf

    # Case 1: speakers discovered -> shows picker form with discovered device
    async def _fake_discover(_hass):
        return [{"host": "192.0.2.10", "name": "Living Room", "model": "Baggen XL"}]

    monkeypatch.setattr(cf, "_async_discover_speakers", _fake_discover)
    flow = cf.UrbanearsConfigFlow()
    flow.hass = hass
    res = await flow.async_step_user()
    assert res["type"] == "form"
    assert res["step_id"] == "user"

    # Case 2: no speakers discovered -> falls straight to manual IP form
    async def _fake_empty(_hass):
        return []

    monkeypatch.setattr(cf, "_async_discover_speakers", _fake_empty)
    flow2 = cf.UrbanearsConfigFlow()
    flow2.hass = hass
    res2 = await flow2.async_step_user()
    assert res2["type"] == "form"
    assert res2["step_id"] == "manual"



async def test_join_picks_leader_playing_first_then_best_wifi():
    """A speaker playing its own source keeps leading; otherwise the best Wi-Fi leads."""
    from types import SimpleNamespace

    from custom_components.urbanears_speaker.const import (
        NODE_MODE,
        NODE_PLAY_STATUS,
        NODE_RSSI,
    )
    from custom_components.urbanears_speaker.media_player import UrbanearsMediaPlayer

    modes = (
        SimpleNamespace(key=2, selectable=False),  # Multiroom
        SimpleNamespace(key=5, selectable=True),  # Internet Radio
        SimpleNamespace(key=7, selectable=False),  # Standby
    )

    class _Coord:
        def __init__(self, rssi, mode=7, status=0):
            self.values = {NODE_RSSI: rssi, NODE_MODE: mode, NODE_PLAY_STATUS: status}
            self.api = SimpleNamespace(get_optional=self._get)
            self.info = SimpleNamespace(modes=modes)

        async def _get(self, node):
            return self.values[node]

        async def async_run(self, call, refresh=True):
            return await call()

        def int_value(self, node):
            return None

    pick = UrbanearsMediaPlayer._async_pick_leader
    requested, weak, strong, unknown = _Coord(30), _Coord(17), _Coord(37), _Coord(None)
    assert await pick([requested, weak, strong, unknown]) is strong
    assert await pick([requested, _Coord(30), weak]) is requested
    assert await pick([unknown, weak]) is weak

    # Weak speaker playing radio keeps leading over a stronger idle one.
    playing_weak = _Coord(17, mode=5, status=2)
    assert await pick([strong, playing_weak]) is playing_weak
    # A group member "playing" in Multiroom mode is not a source of its own.
    member = _Coord(17, mode=2, status=2)
    assert await pick([member, strong]) is strong
