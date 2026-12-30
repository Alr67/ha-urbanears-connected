"""Constants for the Urbanears Connected Home Assistant integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "urbanears_speaker"
DEFAULT_PIN: Final = "1234"
DEFAULT_PORT: Final = 80
CAST_PORT: Final = 8008

CONF_PIN: Final = "pin"
CONF_SCAN_CRASH_REPORTS: Final = "scan_crash_reports"
CONF_REPAIR_ALERTS: Final = "repair_alerts"

DEFAULT_SCAN_CRASH_REPORTS: Final = True
DEFAULT_REPAIR_ALERTS: Final = True

SCAN_INTERVAL: Final = timedelta(seconds=5)
PRESET_REFRESH_SECONDS: Final = 300.0
HEALTH_REFRESH_SECONDS: Final = 600.0

PRESET_SLOTS: Final = 7
CUSTOM_EQ_LABEL: Final = "My EQ"

MODE_AUX: Final = "AUXIN"
MODE_AIRPLAY: Final = "Airplay"
MODE_AUDSYNC: Final = "Audsync"
MODE_CAST: Final = "Google Cast"
MODE_BLUETOOTH: Final = "Bluetooth"
MODE_RADIO: Final = "IR"
MODE_SPOTIFY: Final = "Spotify"
MODE_STANDBY: Final = "Standby"

SOURCE_LABELS: Final[dict[str, str]] = {
    MODE_AUX: "AUX",
    MODE_AIRPLAY: "AirPlay",
    MODE_AUDSYNC: "Multiroom",
    MODE_CAST: "Google Cast",
    MODE_BLUETOOTH: "Bluetooth",
    MODE_RADIO: "Internet Radio",
    MODE_SPOTIFY: "Spotify",
    MODE_STANDBY: "Standby",
}

GROUP_SOLO: Final = 0
GROUP_MEMBER: Final = 1
GROUP_LEADER: Final = 2

GROUP_ROLE_NAMES: Final[dict[int, str]] = {
    GROUP_SOLO: "solo",
    GROUP_MEMBER: "member",
    GROUP_LEADER: "leader",
}

SIGNAL_GROUP_CHANGED: Final = f"{DOMAIN}_group_changed"

# FSAPI node paths (without the netRemote. prefix)
NODE_POWER: Final = "sys.power"
NODE_MODE: Final = "sys.mode"
NODE_VOLUME: Final = "sys.audio.volume"
NODE_VOLUME_STEPS: Final = "sys.caps.volumeSteps"
NODE_MUTE: Final = "sys.audio.mute"
NODE_EQ_PRESET: Final = "sys.audio.eqPreset"
NODE_EQ_PRESETS: Final = "sys.caps.eqPresets"
NODE_EQ_BANDS: Final = "sys.caps.eqBands"
NODE_EQ_CUSTOM_PREFIX: Final = "sys.audio.eqCustom.param"
NODE_VALID_MODES: Final = "sys.caps.validModes"
NODE_FRIENDLY_NAME: Final = "sys.info.friendlyName"
NODE_MODEL_NAME: Final = "sys.info.modelName"
NODE_VERSION: Final = "sys.info.version"
NODE_RADIO_ID: Final = "sys.info.radioId"
NODE_SERIAL: Final = "sys.info.serialNumber"
NODE_RSSI: Final = "sys.net.wlan.rssi"
NODE_CONNECTED_SSID: Final = "sys.net.wlan.connectedSSID"

NODE_LED_INTENSITY: Final = "platform.OEM.ledIntensity"
NODE_LED_INTENSITY_STEPS: Final = "platform.OEM.ledIntensitySteps"
NODE_COLOR_PRODUCT: Final = "platform.OEM.colorProduct"

NODE_PLAY_STATUS: Final = "play.status"
NODE_PLAY_CONTROL: Final = "play.control"
NODE_PLAY_CAPS: Final = "play.caps"
NODE_PLAY_POSITION: Final = "play.position"
NODE_PLAY_DURATION: Final = "play.info.duration"
NODE_PLAY_NAME: Final = "play.info.name"
NODE_PLAY_TEXT: Final = "play.info.text"
NODE_PLAY_ARTIST: Final = "play.info.artist"
NODE_PLAY_ALBUM: Final = "play.info.album"
NODE_PLAY_GRAPHIC: Final = "play.info.graphicUri"
NODE_PLAY_SHUFFLE: Final = "play.shuffle"
NODE_PLAY_REPEAT: Final = "play.repeat"
NODE_PLAY_ADD_PRESET: Final = "play.addPreset"
NODE_PLAY_ADD_PRESET_STATUS: Final = "play.addPresetStatus"

NODE_NAV_STATE: Final = "nav.state"
NODE_NAV_STATUS: Final = "nav.status"
NODE_NAV_LIST: Final = "nav.list"
NODE_NAV_NUM_ITEMS: Final = "nav.numItems"
NODE_NAV_NAVIGATE: Final = "nav.action.navigate"
NODE_NAV_SELECT_ITEM: Final = "nav.action.selectItem"
NODE_NAV_SELECT_PRESET: Final = "nav.action.selectPreset"
NODE_NAV_SEARCH_TERM: Final = "nav.searchTerm"
NODE_NAV_PRESETS: Final = "nav.presets"
NODE_NAV_CURRENT_PRESET: Final = "nav.preset.currentPreset"
NODE_NAV_DELETE_PRESET: Final = "nav.preset.delete"

NODE_BT_DISCOVERABLE: Final = "bluetooth.discoverableState"

NODE_GROUP_STATE: Final = "multiroom.group.state"
NODE_GROUP_ID: Final = "multiroom.group.id"
NODE_GROUP_MASTER_VOLUME: Final = "multiroom.group.masterVolume"
NODE_GROUP_SINGLE: Final = "multiroom.singlegroup.state"
NODE_GROUP_DEVICES: Final = "multiroom.device.listAll"
NODE_TRANSPORT_OPTIMISATION: Final = "multiroom.device.transportOptimisation"

# Note the lowercase "netremote" prefix required by firmware 1.3.26 for crash reports.
NODE_INCIDENT_REPORTS_FULL: Final = "netremote.debug.incidentReport.list"

WEAK_SIGNAL_DBM: Final = -70
