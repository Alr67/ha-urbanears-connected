# Urbanears Connected for Home Assistant

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Alr67&repository=ha-urbanears-connected&category=integration)

Full local control, multiroom management, Wi-Fi provisioning, and automated health diagnostics for **Urbanears Baggen**, **Stammen**, and **Lotsen** Connected speakers in Home Assistant — with **zero cloud dependencies** and **no discontinued mobile app required**.

[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2024.12%2B-41BDF5?logo=home-assistant)](https://www.home-assistant.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

---

## Supported Speakers

| Model | Firmware | Communication | Cloud Required |
| --- | --- | --- | --- |
| **Urbanears Baggen Connected** | 1.3.26 (and compatible Frontier Silicon FSAPI builds) | Local HTTP FSAPI (port `80`) + Google Cast telemetry (port `8008`) | No (100% local) |
| **Urbanears Stammen Connected** | 1.3.26 (and compatible Frontier Silicon FSAPI builds) | Local HTTP FSAPI (port `80`) + Google Cast telemetry (port `8008`) | No (100% local) |
| **Urbanears Lotsen Connected** | 1.3.26 (and compatible Frontier Silicon FSAPI builds) | Local HTTP FSAPI (port `80`) + Google Cast telemetry (port `8008`) | No (100% local) |

Urbanears discontinued the official mobile app years ago, leaving owners unable to adjust speaker settings, pair Bluetooth reliably, configure Wi-Fi after a reset, or diagnose mystery reboots. This integration replaces **every feature of the original app** and adds proactive Wi-Fi and crash-report health monitoring natively inside Home Assistant.

---

## Features & Entities

### Complete Urbanears App Replacement

| Platform | Entity / Feature | Description |
| --- | --- | --- |
| `media_player` | **Speaker Media Player** | Power/standby, volume & mute, play/pause/stop/next/previous, shuffle & repeat, source selection (**Spotify**, **Internet Radio**, **Bluetooth**, **AUX**, **Google Cast**, **AirPlay**, **Multiroom**), artwork & metadata, **Internet Radio directory browsing & station search**, and native multiroom `media_player.join` / `media_player.unjoin`. |
| `select` | **Equalizer** | Switch between all built-in EQ presets reported by the speaker plus `My EQ`. |
| `number` | **Equalizer: Bass** & **Equalizer: Treble** | Fine-tune the two custom `My EQ` bands; moving a slider switches the speaker to `My EQ`. On other presets they show that preset's bass and treble. |
| `number` | **LED brightness** | Control the front-panel LED brightness for night-mode automations. Only on firmware that exposes it (not 1.3.26). |
| `select` / `button` | **Preset**, **Preset: Slot**, **Preset: Save current**, **Preset: Delete** | Recall, save, or clear any of the **7 hardware preset slots** (`1`–`7`) directly from the device page or via the `urbanears_speaker.save_preset`, `play_preset`, and `delete_preset` actions. |
| `button` | **Bluetooth pairing** | Switches the speaker to Bluetooth and enters discoverable pairing mode directly over FSAPI — useful both for pairing new devices and recovering a stuck Bluetooth state without power-cycling. |
| `sensor` | **Multiroom role** | Reports the speaker's live Solo/Multi state (`Solo`, `Member`, `Leader`) along with visible peer speakers. |
| `switch` | **Transport optimisation** | Toggles Frontier Silicon multiroom transport optimisation to improve group sync stability on busy Wi-Fi networks. |
| `text` | **Speaker name** | Rename the speaker's friendly name (reflected in Home Assistant, Spotify Connect, AirPlay, and Google Cast). |
| **Config Flow** | **Wi-Fi provisioning** | Onboard a brand-new or factory-reset speaker onto your home Wi-Fi directly from Home Assistant — no legacy mobile app needed. |

### Exclusive Health & Diagnostics

| Platform | Entity / Feature | Description |
| --- | --- | --- |
| `sensor` | **Wi-Fi signal** (`dBm`) | Live estimated Wi-Fi signal strength in `dBm` (alerts at `<= -70 dBm`). |
| `sensor` | **Wi-Fi signal strength** (`%`) | Live Wi-Fi signal percentage (`0`–`100%`) reported by FSAPI. |
| `sensor` | **Last restart** | Timestamp of the speaker's last boot, derived from local Google Cast uptime on port `8008`. |
| `sensor` | **Crash reports** | Count of incident report archives currently stored on the speaker. |
| `sensor` | **Diagnostic status** | Classifies speaker health (`Healthy`, `Weak Wi-Fi`, `Network reboot`, `Wi-Fi flapping`, `No IP address`, `Watchdog restart`, `Too many open files`, `Bluetooth reconnect gave up`) with structured summary and remediation advice in attributes. |
| `button` | **Run diagnostics** | Runs an immediate health check, uptime refresh, and in-memory crash report analysis. |
| **Repairs** | **Automatic Wi-Fi instability alerts** | Automatically creates a Home Assistant **Repair** issue (with actionable troubleshooting steps) when weak Wi-Fi (`<= -70 dBm`), Wi-Fi flapping, or repeated 5-minute network-loss reboots are detected. |

---

## Installation

### Option 1: Home Assistant Marketplace (formerly HACS) — Recommended

1. Open **Home Assistant Marketplace** (formerly **HACS**) in Home Assistant.
2. Open the top-right menu (**⋮**) → **Custom repositories**.
3. Add repository URL:
   ```text
   https://github.com/Alr67/ha-urbanears-connected
   ```
   Select category **Integration** and click **Add**.
4. Search for **Urbanears Connected** and click **Download**.
5. Restart Home Assistant.

### Option 2: Manual Installation

1. Download the latest release from GitHub.
2. Copy the `custom_components/urbanears_speaker` directory into your Home Assistant configuration folder:
   ```text
   <config>/custom_components/urbanears_speaker/
   ```
3. Restart Home Assistant.

---

## Setup & Configuration

### Automatic Discovery (Zeroconf, SSDP & DHCP)

Speakers already on your Wi-Fi network are automatically discovered via mDNS/Zeroconf (`_googlecast._tcp.local.`) and UPnP/SSDP as **Baggen**, **Stammen**, or **Lotsen**. Open **Settings → Devices & Services**, click **Configure** on the discovered speaker, and confirm the PIN (default: `1234`).

Once configured, **DHCP IP tracking** automatically updates the speaker's stored IP address whenever your router assigns a new DHCP lease.

### Active Speaker Picker & Manual Setup

1. Go to **Settings → Devices & Services → Add Integration**.
2. Search for **Urbanears Connected**.
3. The setup flow actively scans mDNS on your local network and presents a **1-click picker** of unconfigured speakers (along with options to enter an IP address manually or provision a new speaker over Wi-Fi).
4. If no unconfigured speakers are found on the subnet, it falls back directly to manual setup — enter the speaker's local IP address (for example, `192.0.2.10`) or `.local` hostname and PIN (`1234`).

### Provisioning a New or Factory-Reset Speaker

If your speaker is broadcasting its setup Wi-Fi access point:

1. Connect the device running your browser (or your Home Assistant host) to the speaker's setup Wi-Fi network.
2. Start **Add Integration → Urbanears Connected** and choose the **Set up a new speaker over Wi-Fi** option.
3. Enter the speaker's setup IP address and PIN (`1234`), then choose your home Wi-Fi network, enter the passphrase, and set an optional speaker name.
4. Once credentials are sent, reconnect to your home network — Home Assistant will discover the speaker automatically as soon as it joins.

### Integration Options

Click **Configure** on any speaker entry under **Settings → Devices & Services → Urbanears Connected** to toggle:

- **Scan speaker crash reports** (enabled by default): Periodically analyzes stored incident archives strictly in memory to surface hidden reboot causes.
- **Create repair alerts for Wi-Fi instability** (enabled by default): Automatically raises and clears Home Assistant Repair notifications when Wi-Fi degradation or network-loss reboots occur.

---

## Usage Examples

### Multiroom Grouping (`media_player.join` / `unjoin`)

Group your Baggen and Stammen speakers:

```yaml
action: media_player.join
target:
  entity_id: media_player.baggen_living_room
data:
  group_members:
    - media_player.stammen_kitchen
```

Return a speaker to Solo mode:

```yaml
action: media_player.unjoin
target:
  entity_id: media_player.stammen_kitchen
```

How multiroom behaves on firmware 1.3.26 (tested on real Baggen and Stammen speakers):

- There is one group per network. The leader plays a real source (Spotify, Internet Radio, AUX, Bluetooth); members show the source **Multiroom** and play in sync.
- `join` picks the leader among the targeted speaker and `group_members`:
  1. A speaker already playing its own source keeps the lead, so playback is not interrupted.
  2. Otherwise the speaker with the strongest Wi-Fi signal leads (it streams to the others).
  3. On a tie, the targeted speaker leads.
- The leader plays the targeted speaker's source, or the old group's source if the targeted speaker had none. The station or Spotify session itself does not move; if the leader changed, start playback again on it.
- Waking a grouped speaker or starting playback on it makes that speaker the leader.
- `unjoin` on a member sends it to standby. `unjoin` on the leader dissolves the group.
- Volume is per speaker. Browse and search the radio directory on the leader; members cannot browse while grouped.

> [!NOTE]
> Home Assistant's built-in **Google Cast** integration also discovers these speakers, so each speaker can appear twice (for example `media_player.kitchen_speaker` from Cast and `media_player.kitchen_speaker_2` from this integration). Use this integration's entity for control; the Cast entity is only useful for casting to the speaker. You can ignore the Cast discovery or disable its entity.

### Saving, Playing, and Deleting Presets (Slots 1–7)

Save the currently playing radio station or Spotify playlist to preset slot 1:

```yaml
action: urbanears_speaker.save_preset
target:
  entity_id: media_player.baggen_living_room
data:
  slot: 1
```

Wake the speaker and play preset slot 1:

```yaml
action: urbanears_speaker.play_preset
target:
  entity_id: media_player.baggen_living_room
data:
  slot: 1
```

Delete a stored preset slot:

```yaml
action: urbanears_speaker.delete_preset
target:
  entity_id: media_player.baggen_living_room
data:
  slot: 7
```

### Playing an Internet Radio Station by Name

You can browse Internet Radio directories directly in the Home Assistant **Media Browser**, or play a station by search query in a script or automation:

```yaml
action: media_player.play_media
target:
  entity_id: media_player.baggen_living_room
data:
  media_content_type: station
  media_content_id: "SomaFM Groove Salad"
```

### Running On-Demand Diagnostics

Trigger an immediate Wi-Fi, uptime, and crash-report health check from a script or dashboard button (with an optional `response_variable` to capture the redacted structured summary):

```yaml
action: urbanears_speaker.run_diagnostics
target:
  entity_id: media_player.baggen_living_room
response_variable: speaker_health
```

### Night-Mode LED Dimming Automation

> [!NOTE]
> The LED brightness entity is only created when the speaker's firmware exposes `platform.OEM.ledIntensity`. Baggen and Stammen speakers on firmware 1.3.26 do not, so this example applies only to firmware that does.

Automatically turn off the front-panel LEDs at bedtime and restore them in the morning (valid range is `0`–`10` across the speaker's device brightness steps):

```yaml
alias: "Urbanears Night Mode LEDs"
mode: single
triggers:
  - trigger: time
    at: "22:30:00"
    id: night
  - trigger: time
    at: "07:00:00"
    id: day
actions:
  - action: number.set_value
    target:
      entity_id:
        - number.baggen_living_room_led_brightness
        - number.stammen_kitchen_led_brightness
    data:
      value: "{{ 0 if trigger.id == 'night' else 8 }}"
```

---

## Privacy & Security

- **100% local communication**: The integration talks only to private local IPv4 addresses or local hostnames over your LAN using the speaker's HTTP FSAPI (default PIN `1234`) and Google Cast device info endpoint. Never expose your speakers to the public internet.
- **Safe in-memory crash report analysis**: Incident archives fetched from the speaker can contain sensitive network details (SSIDs, MAC addresses, IPs, paired device names). This integration unpacks archives **strictly in memory** with strict download and decompression size limits, **never writes archives or logs to disk**, and **never exposes raw log lines** — only structured signature counts and numeric Wi-Fi link counters are stored, and any remaining IP/MAC/UUID patterns are redacted.
- **Opt-out anytime**: Crash report scanning and Repair alerts can be disabled per speaker in the integration's **Configure** options.

---

## Credits & License

This project builds on open-source Frontier Silicon FSAPI documentation and tooling:

- [`python-afsapi`](https://github.com/wlcrs/python-afsapi) — async Frontier Silicon FSAPI library
- [`fsapi-tools`](https://github.com/MatrixEditor/fsapi-tools) — FSAPI node documentation and tools

Released under the [MIT License](LICENSE).
