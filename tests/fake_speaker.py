"""Comprehensive aiohttp fake Urbanears Baggen speaker for integration tests."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import gzip
import io
from typing import Any
from urllib.parse import unquote
from xml.sax.saxutils import escape

from aiohttp import web
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

NAV_ROOT = 0xFFFFFFFF

# Generate one test RSA keypair at import time so tests stay fast.
_TEST_RSA_PRIVATE_KEY = rsa.generate_private_key(
    public_exponent=65537,
    key_size=2048,
)
_TEST_RSA_PUBLIC_PEM = _TEST_RSA_PRIVATE_KEY.public_key().public_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PublicFormat.SubjectPublicKeyInfo,
).decode("ascii")


def build_incident_tar_gz(
    *,
    dmesg: str = "",
    messages: str = "",
    logcat: str = "",
    ifconfig: str = "",
    link_stats: str = "",
    extra_files: dict[str, str | bytes] | None = None,
) -> bytes:
    """Create a realistic synthetic .tar.gz crash report archive in memory."""
    import tarfile

    tar_buf = io.BytesIO()
    members: dict[str, str | bytes] = {}
    if dmesg:
        members["incident/dmesg"] = dmesg
    if messages:
        members["incident/messages"] = messages
    if logcat:
        members["incident/logcat.log"] = logcat
    if ifconfig:
        members["incident/ifconfig"] = ifconfig
    if link_stats:
        members["incident/marvell_stats/link_stats"] = link_stats
    if extra_files:
        members.update(extra_files)

    with tarfile.open(fileobj=tar_buf, mode="w:") as tar:
        for name, content in members.items():
            raw = content.encode("utf-8") if isinstance(content, str) else content
            info = tarfile.TarInfo(name=name)
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))

    return gzip.compress(tar_buf.getvalue())


def build_all_signatures_incident_tar_gz() -> bytes:
    """Build a synthetic crash archive containing all 6 detectable signatures + link_stats."""
    flapping_lines = "\n".join(
        f"[  {100 + i}.123456] wlan0: EVENT: Link lost (ap 02:00:00:de:ad:01)"
        for i in range(12)
    )
    dmesg = (
        "[    1.000000] Booting Baggen firmware ir-mmi-FS2026-0500-0032_V1.3.26.EX75580-1A17\n"
        f"{flapping_lines}\n"
    )
    messages = (
        "2025-12-30T10:15:00Z daemon.err netmonitor: has detected network failure on mlan0 (192.0.2.42)\n"
        "2025-12-30T10:15:01Z daemon.err fsapi: accept() failed: Too many open files\n"
        "2025-12-30T10:15:02Z daemon.warn fsbluetoothd[412]: Maximum number of retries was reached for 02:00:00:aa:bb:cc\n"
    )
    logcat = (
        "12-30 10:14:55.120 E/watchdog(  201): fsplayd has not checked in, sending SIGABRT\n"
    )
    ifconfig = (
        "lo        Link encap:Local Loopback\n"
        "          inet addr:127.0.0.1  Mask:255.0.0.0\n"
        "          UP LOOPBACK RUNNING  MTU:65536\n"
        "\n"
        "mlan0     Link encap:Ethernet  HWaddr 02:00:00:11:22:33\n"
        "          UP BROADCAST MULTICAST  MTU:1500\n"
    )
    link_stats = (
        "Rx RSSI avg: -74\n"
        "Beacon count: 1245\n"
        "Beacon missing: 37\n"
    )
    return build_incident_tar_gz(
        dmesg=dmesg,
        messages=messages,
        logcat=logcat,
        ifconfig=ifconfig,
        link_stats=link_stats,
    )


def build_clean_incident_tar_gz() -> bytes:
    """Build a synthetic crash archive with healthy logs and an IPv4 address on mlan0."""
    ifconfig = (
        "mlan0     Link encap:Ethernet  HWaddr 02:00:00:11:22:33\n"
        "          inet addr:198.51.100.10  Bcast:198.51.100.255  Mask:255.255.255.0\n"
        "          UP BROADCAST RUNNING MULTICAST  MTU:1500\n"
    )
    link_stats = (
        "Rx RSSI avg: -55\n"
        "Beacon count: 5000\n"
        "Beacon missing: 2\n"
    )
    return build_incident_tar_gz(
        dmesg="[    1.000000] Boot OK\n",
        messages="2025-12-30T11:00:00Z daemon.info netmonitor: link steady at 198.51.100.10\n",
        ifconfig=ifconfig,
        link_stats=link_stats,
    )


def _xml_typed(value: Any) -> str:
    """Format a Python scalar as an FSAPI typed XML element."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return f"<u8>{1 if value else 0}</u8>"
    if isinstance(value, int):
        return f"<s32>{value}</s32>"
    return f"<c8_array>{escape(str(value))}</c8_array>"


@dataclass
class RadioNode:
    """Node in the fake speaker's internet radio directory tree."""

    name: str
    item_type: int  # 0=folder, 1=playable station, 2=search entry
    artwork: str | None = None
    children: list[RadioNode] = field(default_factory=list)


def _default_radio_tree() -> list[RadioNode]:
    return [
        RadioNode(
            name="Local Radio",
            item_type=0,
            children=[
                RadioNode("Stockholm FM 98.4", 1, "http://192.0.2.10/sthlm.png"),
                RadioNode("Nordic Chill", 1, "http://192.0.2.10/nordic.png"),
            ],
        ),
        RadioNode(
            name="Stations",
            item_type=0,
            children=[
                RadioNode("Search stations", 2),
                RadioNode(
                    name="Genres",
                    item_type=0,
                    children=[
                        RadioNode(
                            name="Jazz",
                            item_type=0,
                            children=[
                                RadioNode(
                                    "Smooth Jazz 24/7",
                                    1,
                                    "http://192.0.2.10/smoothjazz.png",
                                ),
                                RadioNode(
                                    "Paris Jazz FM",
                                    1,
                                    "http://192.0.2.10/parisjazz.png",
                                ),
                            ],
                        ),
                        RadioNode(
                            name="Electronic",
                            item_type=0,
                            children=[
                                RadioNode(
                                    "SomaFM Groove Salad",
                                    1,
                                    "http://192.0.2.10/groovesalad.png",
                                ),
                            ],
                        ),
                    ],
                ),
                RadioNode(
                    "BBC Radio 6 Music",
                    1,
                    "http://192.0.2.10/bbc6.png",
                ),
            ],
        ),
        RadioNode(
            name="Podcasts",
            item_type=0,
            children=[
                RadioNode("Tech Weekly", 1, "http://192.0.2.10/tech.png"),
            ],
        ),
    ]


class FakeSpeaker:
    """In-memory fake Urbanears Baggen speaker exposing FSAPI, Cast, and FSIR HTTP endpoints."""

    def __init__(
        self,
        *,
        pin: str = "1234",
        friendly_name: str = "Living Room Baggen",
        model: str = "Baggen",
        firmware: str = "ir-mmi-FS2026-0500-0032_V1.3.26.EX75580-1A17",
        radio_id: str = "02:00:00:11:22:33",
        serial: str = "UEB-00012345",
        color_product: str = "Plump",
        uptime_seconds: int = 86400,
        max_multi_query_length: int = 380,
    ) -> None:
        self.pin = pin
        self.uptime_seconds: int | None = uptime_seconds
        self.eureka_status: int = 200
        self.eureka_raw_body: str | None = None
        self.max_multi_query_length = max_multi_query_length

        # RSA provisioning state
        self.rsa_private_key = _TEST_RSA_PRIVATE_KEY
        self.rsa_public_pem = _TEST_RSA_PUBLIC_PEM
        self.wlan_scan_triggered = False
        self.selected_ap: str | int | None = None
        self.raw_passphrase: str | None = None
        self.decrypted_passphrase: str | None = None
        self.wlan_committed = False

        # Telemetry / request logs for test assertions
        self.get_multiple_calls: list[dict[str, Any]] = []
        self.set_calls: list[tuple[str, str]] = []
        self.list_calls: list[tuple[str, int, int]] = []
        self.last_selected_radio_item: tuple[list[int], int, str | None] | None = None

        # Scalar nodes
        self.nodes: dict[str, Any] = {
            "netRemote.sys.power": 1,
            "netRemote.sys.mode": 5,
            "netRemote.sys.audio.volume": 14,
            "netRemote.sys.caps.volumeSteps": 33,
            "netRemote.sys.audio.mute": 0,
            "netRemote.sys.audio.eqPreset": 0,
            "netRemote.sys.audio.eqCustom.param0": 2,
            "netRemote.sys.audio.eqCustom.param1": -1,
            "netRemote.sys.info.friendlyName": friendly_name,
            "netRemote.sys.info.modelName": model,
            "netRemote.sys.info.version": firmware,
            "netRemote.sys.info.radioId": radio_id,
            "netRemote.sys.info.serialNumber": serial,
            "netRemote.sys.net.wlan.rssi": 65,
            "netRemote.sys.net.wlan.connectedSSID": "TestNetwork",
            "netRemote.platform.OEM.ledIntensity": 5,
            "netRemote.platform.OEM.ledIntensitySteps": 11,
            "netRemote.platform.OEM.colorProduct": color_product,
            "netRemote.play.status": 2,
            "netRemote.play.control": 0,
            "netRemote.play.caps": 255,
            "netRemote.play.position": 42000,
            "netRemote.play.info.duration": 180000,
            "netRemote.play.info.name": "BBC Radio 6 Music",
            "netRemote.play.info.text": "Live Stream",
            "netRemote.play.info.artist": "Various Artists",
            "netRemote.play.info.album": "Live",
            "netRemote.play.info.graphicUri": "http://192.0.2.10/bbc6.png",
            "netRemote.play.shuffle": 0,
            "netRemote.play.repeat": 0,
            "netRemote.play.addPreset": 0,
            "netRemote.play.addPresetStatus": 1,
            "netRemote.nav.state": 0,
            "netRemote.nav.status": 1,
            "netRemote.nav.preset.currentPreset": 0,
            "netRemote.bluetooth.discoverableState": 0,
            "netRemote.multiroom.group.state": 0,
            "netRemote.multiroom.group.id": "",
            "netRemote.multiroom.group.masterVolume": 14,
            "netRemote.multiroom.singlegroup.state": 0,
            "netRemote.multiroom.device.transportOptimisation": 0,
            "netRemote.sys.rsa.publicKey": self.rsa_public_pem,
            "netRemote.sys.net.wlan.scan": 0,
        }

        # List nodes
        self.lists: dict[str, list[tuple[int, dict[str, Any]]]] = {
            "netRemote.sys.caps.validModes": [
                (0, {"id": "AUXIN", "label": "AUXIN", "selectable": 1}),
                (1, {"id": "Airplay", "label": "Airplay", "selectable": 0}),
                (2, {"id": "Audsync", "label": "Audsync", "selectable": 0}),
                (3, {"id": "Google Cast", "label": "Google Cast", "selectable": 0}),
                (4, {"id": "Bluetooth", "label": "Bluetooth", "selectable": 1}),
                (5, {"id": "IR", "label": "Internet Radio", "selectable": 1}),
                (6, {"id": "Spotify", "label": "Spotify", "selectable": 0}),
                (7, {"id": "Standby", "label": "Standby", "selectable": 0}),
            ],
            "netRemote.sys.caps.eqPresets": [
                (0, {"label": "My EQ"}),
                (1, {"label": "Normal"}),
                (2, {"label": "Flat"}),
                (3, {"label": "Jazz"}),
                (4, {"label": "Rock"}),
                (5, {"label": "Movie"}),
                (6, {"label": "Classic"}),
                (7, {"label": "Pop"}),
                (8, {"label": "News"}),
            ],
            "netRemote.sys.caps.eqBands": [
                (0, {"label": "Bass", "min": -6, "max": 6}),
                (1, {"label": "Treble", "min": -6, "max": 6}),
            ],
            "netRemote.multiroom.device.listAll": [
                (
                    0,
                    {
                        "friendlyname": friendly_name,
                        "grouprole": 0,
                        "udn": radio_id.replace(":", ""),
                    },
                ),
                (
                    1,
                    {
                        "friendlyname": "Kitchen Stammen",
                        "grouprole": 0,
                        "udn": "020000445566",
                    },
                ),
            ],
            "netRemote.sys.net.wlan.scanList": [
                (0, {"ssid": "HomeWiFi-24G", "rssi": 82, "privacy": 3, "encryption": "WPA2"}),
                (1, {"ssid": "StudioNet", "rssi": 64, "privacy": 3, "encryption": "WPA2"}),
                (2, {"ssid": "OpenGuest", "rssi": 45, "privacy": 0, "encryption": "NONE"}),
            ],
        }

        self.list_timeouts: dict[tuple[str, int], int] = {}
        # Presets (slots 0..6 for presets 1..7)
        self.presets: dict[int, dict[str, Any]] = {
            0: {
                "name": "BBC Radio 6 Music",
                "type": "IR",
                "artworkurl": "http://192.0.2.10/bbc6.png",
            },
            1: {
                "name": "FIP Radio",
                "type": "IR",
                "artworkurl": "http://192.0.2.10/fip.png",
            },
            2: {
                "name": "KEXP 90.3 FM",
                "type": "IR",
                "artworkurl": "",
            },
            3: {"name": "", "type": "", "artworkurl": ""},
            4: {"name": "", "type": "", "artworkurl": ""},
            5: {"name": "", "type": "", "artworkurl": ""},
            6: {"name": "", "type": "", "artworkurl": ""},
        }

        # Radio directory state
        self.radio_tree: list[RadioNode] = _default_radio_tree()
        self._nav_path: list[int] = []
        self._nav_search_term: str | None = None

        # Synthetic crash reports
        blob_all = build_all_signatures_incident_tar_gz()
        blob_clean = build_clean_incident_tar_gz()
        self.incident_blobs: dict[str, bytes] = {
            "/fsir/report_001/crash_all.tar.gz": blob_all,
            "/fsir/report_002/crash_clean.tar.gz": blob_clean,
        }
        self.lists["netremote.debug.incidentReport.list"] = [
            (
                0,
                {
                    "time": 1735500000,
                    "path": "/fsir/report_001/crash_all.tar.gz",
                    "size": len(blob_all),
                },
            ),
            (
                1,
                {
                    "time": 1735600000,
                    "path": "/fsir/report_002/crash_clean.tar.gz",
                    "size": len(blob_clean),
                },
            ),
        ]

    # Radio directory helpers

    def _all_stations(self) -> list[RadioNode]:
        stations: list[RadioNode] = []

        def _walk(nodes: list[RadioNode]) -> None:
            for node in nodes:
                if node.item_type == 1:
                    stations.append(node)
                if node.children:
                    _walk(node.children)

        _walk(self.radio_tree)
        return stations

    def _current_nav_items(self) -> list[RadioNode]:
        nodes = self.radio_tree
        current: RadioNode | None = None
        for step in self._nav_path:
            if not (0 <= step < len(nodes)):
                return []
            current = nodes[step]
            if current.item_type == 2:
                term = (self._nav_search_term or "").strip().casefold()
                if not term:
                    return []
                return [
                    station
                    for station in self._all_stations()
                    if term in station.name.casefold()
                ]
            nodes = current.children
        return nodes

    def _get_list_items(self, node: str) -> list[tuple[int, dict[str, Any]]] | None:
        if node == "netRemote.nav.presets":
            return [(slot, dict(fields)) for slot, fields in sorted(self.presets.items())]
        if node == "netRemote.nav.list":
            items = self._current_nav_items()
            result: list[tuple[int, dict[str, Any]]] = []
            for idx, item in enumerate(items):
                fields: dict[str, Any] = {"name": item.name, "type": item.item_type}
                if item.artwork:
                    fields["artworkurl"] = item.artwork
                result.append((idx, fields))
            return result
        if node in self.lists:
            return self.lists[node]
        return None

    def _try_decrypt_passphrase(self, value: str) -> str | None:
        candidates: list[bytes] = []
        try:
            candidates.append(base64.b64decode(value, validate=True))
        except Exception:
            pass
        try:
            candidates.append(bytes.fromhex(value))
        except Exception:
            pass
        for ciphertext in candidates:
            for pad in (
                padding.PKCS1v15(),
                padding.OAEP(
                    mgf=padding.MGF1(algorithm=hashes.SHA256()),
                    algorithm=hashes.SHA256(),
                    label=None,
                ),
                padding.OAEP(
                    mgf=padding.MGF1(algorithm=hashes.SHA1()),
                    algorithm=hashes.SHA1(),
                    label=None,
                ),
            ):
                try:
                    return self.rsa_private_key.decrypt(ciphertext, pad).decode("utf-8")
                except Exception:
                    continue
        return None

    # HTTP handlers

    def _check_pin(self, request: web.Request) -> web.Response | None:
        if request.query.get("pin") != self.pin:
            return web.Response(status=403, text="Forbidden")
        return None

    def _read_node(self, node: str) -> tuple[str, Any]:
        if node == "netRemote.nav.numItems":
            return "FS_OK", len(self._current_nav_items())
        if node in self.nodes:
            return "FS_OK", self.nodes[node]
        return "FS_NODE_DOES_NOT_EXIST", None

    def _write_node(self, node: str, raw_value: str) -> str:
        self.set_calls.append((node, raw_value))

        # Action & validated nodes
        if node == "netRemote.sys.audio.volume":
            val = int(raw_value)
            steps = int(self.nodes["netRemote.sys.caps.volumeSteps"])
            if not 0 <= val < steps:
                return "FS_NODE_BLOCKED"
            self.nodes[node] = val
            return "FS_OK"

        if node == "netRemote.platform.OEM.ledIntensity":
            val = int(raw_value)
            steps = int(self.nodes["netRemote.platform.OEM.ledIntensitySteps"])
            if not 0 <= val < steps:
                return "FS_NODE_BLOCKED"
            self.nodes[node] = val
            return "FS_OK"

        if node in ("netRemote.sys.audio.eqCustom.param0", "netRemote.sys.audio.eqCustom.param1"):
            val = int(raw_value)
            if not -6 <= val <= 6:
                return "FS_NODE_BLOCKED"
            self.nodes[node] = val
            return "FS_OK"

        if node == "netRemote.multiroom.singlegroup.state":
            val = int(raw_value)
            self.nodes[node] = val
            if val == 1:
                self.nodes["netRemote.multiroom.group.state"] = 2
                self.nodes["netRemote.multiroom.group.id"] = "020000112233-grp"
            else:
                self.nodes["netRemote.multiroom.group.state"] = 0
                self.nodes["netRemote.multiroom.group.id"] = ""
            return "FS_OK"

        if node == "netRemote.nav.state":
            val = int(raw_value)
            self.nodes[node] = val
            if val == 0:
                self._nav_path = []
                self._nav_search_term = None
            return "FS_OK"

        if node == "netRemote.nav.action.navigate":
            step = int(raw_value)
            if step == NAV_ROOT:
                if self._nav_path:
                    self._nav_path.pop()
            else:
                self._nav_path.append(step)
            self._nav_search_term = None
            return "FS_OK"

        if node == "netRemote.nav.searchTerm":
            self._nav_search_term = raw_value
            return "FS_OK"

        if node == "netRemote.nav.action.selectItem":
            key = int(raw_value)
            items = self._current_nav_items()
            if not (0 <= key < len(items)) or items[key].item_type != 1:
                return "FS_FAIL"
            chosen = items[key]
            self.nodes["netRemote.play.info.name"] = chosen.name
            self.nodes["netRemote.play.info.graphicUri"] = chosen.artwork or ""
            self.nodes["netRemote.play.status"] = 2
            self.last_selected_radio_item = (
                list(self._nav_path),
                key,
                self._nav_search_term,
            )
            return "FS_OK"

        if node == "netRemote.nav.action.selectPreset":
            slot = int(raw_value)
            preset = self.presets.get(slot)
            if not preset or not preset.get("name"):
                return "FS_FAIL"
            self.nodes["netRemote.nav.preset.currentPreset"] = slot
            self.nodes["netRemote.play.info.name"] = preset["name"]
            self.nodes["netRemote.play.info.graphicUri"] = preset.get("artworkurl", "")
            self.nodes["netRemote.play.status"] = 2
            return "FS_OK"

        if node == "netRemote.play.addPreset":
            slot = int(raw_value)
            if not 0 <= slot <= 6:
                return "FS_FAIL"
            self.presets[slot] = {
                "name": str(self.nodes.get("netRemote.play.info.name") or "Station"),
                "type": "IR",
                "artworkurl": str(self.nodes.get("netRemote.play.info.graphicUri") or ""),
            }
            self.nodes["netRemote.play.addPreset"] = slot
            self.nodes["netRemote.play.addPresetStatus"] = 1
            return "FS_OK"

        if node == "netRemote.nav.preset.delete":
            slot = int(raw_value)
            if not 0 <= slot <= 6:
                return "FS_FAIL"
            self.presets[slot] = {"name": "", "type": "", "artworkurl": ""}
            return "FS_OK"

        if node == "netRemote.sys.net.wlan.scan":
            val = int(raw_value)
            if val == 1:
                self.wlan_scan_triggered = True
                # Real speaker returns 0 once the scan finishes.
                self.nodes[node] = 0
            else:
                self.nodes[node] = val
            return "FS_OK"

        if node == "netRemote.sys.net.wlan.selectAP":
            try:
                self.selected_ap = int(raw_value)
            except ValueError:
                self.selected_ap = raw_value
            return "FS_OK"

        if node == "netRemote.sys.net.wlan.setPassphrase":
            self.raw_passphrase = raw_value
            self.decrypted_passphrase = self._try_decrypt_passphrase(raw_value)
            return "FS_OK"

        if node == "netRemote.sys.net.commitChanges":
            if int(raw_value) == 1:
                self.wlan_committed = True
                if isinstance(self.selected_ap, int):
                    for key, fields in self.lists["netRemote.sys.net.wlan.scanList"]:
                        if key == self.selected_ap:
                            self.nodes["netRemote.sys.net.wlan.connectedSSID"] = fields["ssid"]
                            break
                elif isinstance(self.selected_ap, str) and self.selected_ap:
                    self.nodes["netRemote.sys.net.wlan.connectedSSID"] = self.selected_ap
            return "FS_OK"

        if node not in self.nodes:
            return "FS_NODE_DOES_NOT_EXIST"

        existing = self.nodes[node]
        if isinstance(existing, int):
            try:
                self.nodes[node] = int(raw_value)
            except ValueError:
                return "FS_FAIL"
        else:
            self.nodes[node] = raw_value
        return "FS_OK"

    async def handle_get(self, request: web.Request) -> web.Response:
        if denied := self._check_pin(request):
            return denied
        node = request.match_info["node"]
        status, value = self._read_node(node)
        if status != "FS_OK":
            body = f"<fsapiResponse><status>{status}</status></fsapiResponse>"
        else:
            body = (
                f"<fsapiResponse><status>FS_OK</status>"
                f"<value>{_xml_typed(value)}</value></fsapiResponse>"
            )
        return web.Response(text=body, content_type="text/xml")

    async def handle_set(self, request: web.Request) -> web.Response:
        if denied := self._check_pin(request):
            return denied
        node = request.match_info["node"]
        raw_value = unquote(request.query.get("value", ""))
        status = self._write_node(node, raw_value)
        body = f"<fsapiResponse><status>{status}</status></fsapiResponse>"
        return web.Response(text=body, content_type="text/xml")

    async def handle_get_multiple(self, request: web.Request) -> web.Response:
        if denied := self._check_pin(request):
            return denied
        query_len = len(request.query_string)
        nodes = request.query.getall("node", [])
        self.get_multiple_calls.append(
            {"query_length": query_len, "nodes": list(nodes)}
        )
        # Replicate Baggen firmware 1.3.26 empty reply when query string exceeds ~380 chars.
        if query_len > self.max_multi_query_length:
            return web.Response(text="", content_type="text/xml")

        parts = ["<fsapiGetMultipleResponse>"]
        for node in nodes:
            status, value = self._read_node(node)
            if status == "FS_OK":
                parts.append(
                    f"<fsapiResponse><node>{escape(node)}</node>"
                    f"<status>FS_OK</status><value>{_xml_typed(value)}</value></fsapiResponse>"
                )
            else:
                parts.append(
                    f"<fsapiResponse><node>{escape(node)}</node>"
                    f"<status>{status}</status></fsapiResponse>"
                )
        parts.append("</fsapiGetMultipleResponse>")
        return web.Response(text="".join(parts), content_type="text/xml")

    async def handle_list_get_next(self, request: web.Request) -> web.Response:
        if denied := self._check_pin(request):
            return denied
        node = request.match_info["node"]
        start_key = int(request.match_info["start_key"])
        max_items = int(request.query.get("maxItems", "100"))
        self.list_calls.append((node, start_key, max_items))
        # Real speakers answer FS_TIMEOUT while the next radio batch downloads.
        if self.list_timeouts.get((node, start_key), 0) > 0:
            self.list_timeouts[(node, start_key)] -= 1
            return web.Response(
                text="<fsapiResponse><status>FS_TIMEOUT</status></fsapiResponse>",
                content_type="text/xml",
            )

        all_items = self._get_list_items(node)
        if all_items is None:
            return web.Response(
                text="<fsapiResponse><status>FS_NODE_DOES_NOT_EXIST</status></fsapiResponse>",
                content_type="text/xml",
            )

        remaining = [(k, f) for k, f in all_items if k > start_key]
        if not remaining:
            return web.Response(
                text="<fsapiResponse><status>FS_LIST_END</status></fsapiResponse>",
                content_type="text/xml",
            )

        page = remaining[:max_items]
        is_end = len(remaining) <= max_items

        parts = ["<fsapiResponse><status>FS_OK</status>"]
        for key, fields in page:
            parts.append(f'<item key="{key}">')
            for name, value in fields.items():
                parts.append(f'<field name="{escape(name)}">{_xml_typed(value)}</field>')
            parts.append("</item>")
        if is_end:
            parts.append("<listend/>")
        parts.append("</fsapiResponse>")
        return web.Response(text="".join(parts), content_type="text/xml")

    async def handle_eureka_info(self, request: web.Request) -> web.Response:
        if self.eureka_status != 200:
            return web.Response(status=self.eureka_status, text="Error")
        if self.eureka_raw_body is not None:
            return web.Response(text=self.eureka_raw_body, content_type="application/json")
        return web.json_response(
            {
                "device_info": {
                    "uptime": self.uptime_seconds,
                    "name": self.nodes["netRemote.sys.info.friendlyName"],
                }
            }
        )

    async def handle_fsir_download(self, request: web.Request) -> web.Response:
        path = f"/fsir/{request.match_info['folder']}/{request.match_info['filename']}"
        blob = self.incident_blobs.get(path)
        if blob is None:
            return web.Response(status=404, text="Not Found")
        return web.Response(body=blob, content_type="application/gzip")

    def create_app(self) -> web.Application:
        """Create an aiohttp web application wired to this fake speaker."""
        app = web.Application()
        app.router.add_get("/fsapi/GET/{node:.+}", self.handle_get)
        app.router.add_get("/fsapi/SET/{node:.+}", self.handle_set)
        app.router.add_get("/fsapi/GET_MULTIPLE", self.handle_get_multiple)
        app.router.add_get(
            r"/fsapi/LIST_GET_NEXT/{node:.+}/{start_key:-?\d+}",
            self.handle_list_get_next,
        )
        app.router.add_get("/setup/eureka_info", self.handle_eureka_info)
        app.router.add_get("/fsir/{folder}/{filename}", self.handle_fsir_download)
        return app
