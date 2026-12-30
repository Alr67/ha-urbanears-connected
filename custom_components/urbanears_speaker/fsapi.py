"""Async FSAPI and Google Cast telemetry client for Urbanears Connected speakers."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
import ipaddress
import json
import re
from typing import Any
from urllib.parse import quote
from xml.etree.ElementTree import Element, ParseError

import aiohttp
from defusedxml import DefusedXmlException, ElementTree as ET
from yarl import URL

from .const import (
    CAST_PORT,
    DEFAULT_PIN,
    DEFAULT_PORT,
    NODE_INCIDENT_REPORTS_FULL,
    NODE_NAV_DELETE_PRESET,
    NODE_NAV_LIST,
    NODE_NAV_NAVIGATE,
    NODE_NAV_NUM_ITEMS,
    NODE_NAV_PRESETS,
    NODE_NAV_SEARCH_TERM,
    NODE_NAV_SELECT_ITEM,
    NODE_NAV_SELECT_PRESET,
    NODE_NAV_STATE,
    NODE_NAV_STATUS,
    NODE_PLAY_ADD_PRESET,
    NODE_PLAY_ADD_PRESET_STATUS,
)

NODE_PREFIX = "netRemote."
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=10)
DOWNLOAD_TIMEOUT = aiohttp.ClientTimeout(total=60, sock_connect=10, sock_read=10)

# Firmware 1.3.26 returns an empty reply for overly long GET_MULTIPLE queries (~400+ chars).
MAX_MULTI_QUERY_LENGTH = 340
MAX_XML_BYTES = 1 * 1024 * 1024
MAX_REPORT_BYTES = 8 * 1024 * 1024
MAX_JSON_BYTES = 256 * 1024

NAV_ROOT = 0xFFFFFFFF
NAV_READY_STATES = {"1", "4"}
NAV_WAIT_STATE = "0"
LIST_ATTEMPTS = 4
LIST_RETRY_DELAY = 0.5
MAX_BROWSE_ITEMS = 200
MAX_LIST_ITEMS = 1000

_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_REPORT_PATH = re.compile(r"/fsir/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+\.tar\.gz")
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")
_FORBIDDEN_HOST_CHARS = frozenset("@:/?#")
_RFC1123_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_LOCAL_HOST_RE = re.compile(
    rf"^(?:{_RFC1123_LABEL}|(?:{_RFC1123_LABEL}\.)+local)$",
    re.IGNORECASE,
)
_BARE_HEX_INT_RE = re.compile(r"^0x[0-9a-f]+$", re.IGNORECASE)

type FsValue = int | str | None


class FsApiError(Exception):
    """The speaker rejected an FSAPI request."""

    def __init__(self, message: str, status: str | None = None) -> None:
        super().__init__(message)
        self.status = status


class FsApiConnectionError(FsApiError):
    """The speaker could not be reached or returned an invalid HTTP response."""


class FsApiAuthError(FsApiError):
    """The speaker rejected the configured PIN."""


@dataclass(frozen=True, slots=True)
class NavItem:
    """An entry inside the speaker's internet radio directory."""

    key: int
    name: str
    item_type: int
    artwork: str | None = None

    @property
    def is_folder(self) -> bool:
        """Return True if this item is a navigable folder."""
        return self.item_type == 0

    @property
    def is_playable(self) -> bool:
        """Return True if this item is a playable radio station."""
        return self.item_type == 1

    @property
    def is_search(self) -> bool:
        """Return True if this item accepts a search query."""
        return self.item_type == 2


def validate_local_host(host: str, *, allow_loopback: bool = False) -> str:
    """Validate that a host is a private/local IP address or local hostname."""
    cleaned = host.strip()
    if not cleaned:
        raise FsApiError("Host cannot be empty")

    bracketed = cleaned.startswith("[") and cleaned.endswith("]")
    candidate = cleaned[1:-1] if bracketed else cleaned
    if "%" in candidate:
        raise FsApiError("Invalid host")

    addr: ipaddress.IPv4Address | ipaddress.IPv6Address | None
    try:
        addr = ipaddress.ip_address(candidate)
    except ValueError:
        addr = None

    if addr is not None:
        if bracketed and addr.version != 6:
            raise FsApiError("Bracketed host syntax is only valid for IPv6 addresses")
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        if addr.is_loopback:
            if not allow_loopback:
                raise FsApiError("Loopback hosts are not allowed")
            return str(addr)
        if (
            not addr.is_private
            or addr.is_link_local
            or addr.is_unspecified
            or addr.is_multicast
            or addr.is_reserved
        ):
            raise FsApiError("Only speakers on a private local network are supported")
        return str(addr)

    if bracketed:
        raise FsApiError("Invalid host")
    if any(ch in _FORBIDDEN_HOST_CHARS or ch.isspace() for ch in cleaned):
        raise FsApiError("Invalid characters in host")

    lower = cleaned.lower()
    if lower == "localhost":
        if not allow_loopback:
            raise FsApiError("Loopback hosts are not allowed")
        return cleaned

    if lower.isdigit() or _BARE_HEX_INT_RE.fullmatch(lower):
        raise FsApiError("Numeric hostnames are not supported")

    if len(cleaned) > 253 or not _LOCAL_HOST_RE.fullmatch(cleaned):
        raise FsApiError(
            "Only local hostnames (single label or .local) and private IPs are supported"
        )
    return cleaned


def _validate_port(port: int, name: str) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise FsApiError(f"Invalid {name}: {port}")
    return port


def estimate_rssi_dbm(percent: int) -> int:
    """Convert FSAPI Wi-Fi signal percentage (0..100) to estimated dBm."""
    return round(percent * 0.6 - 80)


def _qualify_node(node: str) -> str:
    """Ensure a node path carries a netRemote prefix (preserving lowercase netremote.*)."""
    if node.startswith(("netRemote.", "netremote.")):
        return node
    return f"{NODE_PREFIX}{node}"


def _parse_typed_value(value_el: Element | None) -> FsValue:
    """Convert an FSAPI <value> XML element into an int, str, or None."""
    if value_el is None or len(value_el) == 0:
        return None
    typed = value_el[0]
    text = typed.text or ""
    if typed.tag == "c8_array":
        return text.strip()
    if typed.tag == "array":
        raw = text.strip()
        if raw and len(raw) % 2 == 0 and all(ch in _HEX_CHARS for ch in raw):
            try:
                decoded = bytes.fromhex(raw).decode("utf-8")
            except ValueError:
                return raw
            if all(ch.isprintable() for ch in decoded):
                return decoded
        return raw
    try:
        return int(text)
    except ValueError:
        return text.strip() or None


def _parse_list_items(root: Element) -> tuple[list[tuple[int, dict[str, FsValue]]], bool]:
    """Extract (key, fields) tuples and whether <listend/> was reached."""
    items: list[tuple[int, dict[str, FsValue]]] = []
    for item_el in root.findall("item"):
        raw_key = item_el.attrib.get("key")
        if raw_key is None:
            continue
        try:
            key = int(raw_key)
        except ValueError:
            continue
        fields: dict[str, FsValue] = {}
        for field_el in item_el.findall("field"):
            name = field_el.attrib.get("name")
            if name:
                fields[name] = _parse_typed_value(field_el)
        items.append((key, fields))
    return items, root.find("listend") is not None


class UrbanearsApi:
    """Async FSAPI & local telemetry client for a single Urbanears Connected speaker."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        pin: str = DEFAULT_PIN,
        *,
        port: int = DEFAULT_PORT,
        cast_port: int = CAST_PORT,
        allow_loopback: bool = False,
    ) -> None:
        self._session = session
        self.host = validate_local_host(host, allow_loopback=allow_loopback)
        self.pin = pin
        self.port = _validate_port(port, "port")
        self.cast_port = _validate_port(cast_port, "cast_port")
        # The speaker's embedded HTTP server handles sequential requests much more reliably.
        self._request_lock = asyncio.Lock()
        # Internet radio directory browsing uses stateful navigation on the speaker.
        self._nav_lock = asyncio.Lock()

    @property
    def _url_host(self) -> str:
        """Return host formatted for URL authority (bracketed if IPv6)."""
        return f"[{self.host}]" if ":" in self.host else self.host

    @property
    def base_url(self) -> str:
        """Return the base HTTP URL for FSAPI and incident downloads."""
        return f"http://{self._url_host}:{self.port}"

    @property
    def cast_url(self) -> str:
        """Return the base HTTP URL for Google Cast eureka_info."""
        return f"http://{self._url_host}:{self.cast_port}"

    async def _fetch_text(self, path: str) -> str:
        """Fetch an FSAPI URL without re-encoding percent escapes."""
        url = URL(f"{self.base_url}/fsapi/{path}", encoded=True)
        async with self._request_lock:
            try:
                async with self._session.get(
                    url, timeout=REQUEST_TIMEOUT, allow_redirects=False
                ) as response:
                    if response.status == 403:
                        raise FsApiAuthError("The speaker rejected the PIN")
                    if response.status != 200:
                        raise FsApiConnectionError(
                            f"Unexpected HTTP status {response.status}"
                        )
                    buf = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        buf += chunk
                        if len(buf) > MAX_XML_BYTES:
                            raise FsApiError("FSAPI response exceeded size limit")
                    return buf.decode("utf-8", "replace")
            except (aiohttp.ClientError, TimeoutError) as err:
                raise FsApiConnectionError(
                    f"Cannot reach speaker: {err or type(err).__name__}"
                ) from err

    async def _request_xml(self, operation: str, query: str = "") -> Element:
        """Send an FSAPI request and parse its XML response."""
        pin_q = quote(self.pin, safe="")
        raw = await self._fetch_text(f"{operation}?pin={pin_q}{query}")
        cleaned = _ILLEGAL_XML.sub("", raw)
        try:
            return ET.fromstring(cleaned)
        except (ParseError, DefusedXmlException) as err:
            raise FsApiConnectionError(
                f"Invalid XML response from speaker ({type(err).__name__})"
            ) from err

    @staticmethod
    def _check_status(root: Element, node: str) -> None:
        status = root.findtext("status")
        if status != "FS_OK":
            raise FsApiError(
                f"FSAPI error on {node}: {status or 'unknown'}",
                status=status,
            )

    async def get(self, node: str) -> FsValue:
        """Read a single scalar FSAPI node."""
        full_node = _qualify_node(node)
        root = await self._request_xml(f"GET/{full_node}")
        self._check_status(root, full_node)
        return _parse_typed_value(root.find("value"))

    async def get_optional(self, node: str) -> FsValue:
        """Read a node, returning None if the speaker reports it unsupported/blocked."""
        try:
            return await self.get(node)
        except (FsApiAuthError, FsApiConnectionError):
            raise
        except FsApiError:
            return None

    async def set(self, node: str, value: int | str) -> None:
        """Write a value to a single FSAPI node."""
        full_node = _qualify_node(node)
        encoded = quote(str(value), safe="")
        root = await self._request_xml(f"SET/{full_node}", f"&value={encoded}")
        self._check_status(root, full_node)

    async def get_multiple(self, nodes: Iterable[str]) -> dict[str, FsValue]:
        """Read multiple nodes using length-safe GET_MULTIPLE batches."""
        node_list = list(nodes)
        results: dict[str, FsValue] = {}
        pin_len = len(f"pin={quote(self.pin, safe='')}")
        chunk: list[tuple[str, str, str]] = []
        chunk_len = pin_len

        async def _flush() -> None:
            nonlocal chunk, chunk_len
            if not chunk:
                return
            query = "".join(f"&node={quoted_full}" for _, _, quoted_full in chunk)
            root = await self._request_xml("GET_MULTIPLE", query)
            if root.tag != "fsapiGetMultipleResponse":
                status = root.findtext("status")
                raise FsApiError(
                    f"Unexpected GET_MULTIPLE response ({root.tag}): {status or 'unknown'}",
                    status=status,
                )
            # Map responses back by their normalized full node name.
            by_full: dict[str, FsValue] = {}
            for resp in root.findall("fsapiResponse"):
                resp_node = resp.findtext("node")
                if not resp_node:
                    continue
                norm_node = resp_node.strip().lower()
                if resp.findtext("status") == "FS_OK":
                    by_full[norm_node] = _parse_typed_value(resp.find("value"))
                else:
                    by_full[norm_node] = None
            for orig, full, _ in chunk:
                results[orig] = by_full.get(full.strip().lower())
            chunk = []
            chunk_len = pin_len

        for orig in node_list:
            full = _qualify_node(orig)
            quoted_full = quote(full, safe=".")
            part_len = len(quoted_full) + 6  # "&node="
            if chunk and chunk_len + part_len > MAX_MULTI_QUERY_LENGTH:
                await _flush()
            chunk.append((orig, full, quoted_full))
            chunk_len += part_len

        await _flush()
        return results

    async def get_list(
        self,
        node: str,
        *,
        max_items: int = 100,
        limit: int | None = None,
    ) -> list[tuple[int, dict[str, FsValue]]]:
        """Read a paginated FSAPI list node."""
        if max_items <= 0:
            raise ValueError("max_items must be positive")
        if limit is not None and limit <= 0:
            return []

        full_node = _qualify_node(node)
        effective_limit = MAX_LIST_ITEMS if limit is None else limit
        collected: list[tuple[int, dict[str, FsValue]]] = []
        seen_keys: set[int] = set()
        start_key = -1

        while True:
            remaining = effective_limit - len(collected)
            if remaining <= 0:
                break
            page_size = min(max_items, remaining)

            root: Element | None = None
            for attempt in range(LIST_ATTEMPTS):
                try:
                    root = await self._request_xml(
                        f"LIST_GET_NEXT/{full_node}/{start_key}",
                        f"&maxItems={page_size}",
                    )
                    break
                except FsApiConnectionError:
                    if attempt == LIST_ATTEMPTS - 1:
                        raise
                    await asyncio.sleep(LIST_RETRY_DELAY)

            assert root is not None
            status = root.findtext("status")
            if status == "FS_LIST_END":
                break
            if status != "FS_OK":
                raise FsApiError(
                    f"FSAPI list error on {full_node}: {status or 'unknown'}",
                    status=status,
                )

            items, list_end = _parse_list_items(root)
            if not items:
                break
            new_items = [
                (key, fields) for key, fields in items if key not in seen_keys
            ]
            if not new_items:
                break
            for key, _ in new_items:
                seen_keys.add(key)
            collected.extend(new_items)
            last_key = items[-1][0]
            if (
                list_end
                or len(collected) >= effective_limit
                or last_key <= start_key
            ):
                break
            start_key = last_key

        return collected

    # Presets (1..7, zero-indexed 0..6 on the speaker)

    async def get_presets(self) -> dict[int, dict[str, Any]]:
        """Return stored presets keyed by 0-based slot index (0..6)."""
        async with self._nav_lock:
            await self.set(NODE_NAV_STATE, 1)
            await self._wait_nav_ready()
            raw_items = await self.get_list(NODE_NAV_PRESETS, max_items=20)
        presets: dict[int, dict[str, Any]] = {}
        for key, fields in raw_items:
            name = str(fields.get("name") or "").strip()
            if name:
                presets[key] = {
                    "name": name,
                    "type": fields.get("type"),
                    "artwork": fields.get("artworkUrl") or None,
                }
        return presets

    async def play_preset(self, slot: int) -> None:
        """Play a preset by 0-based slot index (0..6)."""
        async with self._nav_lock:
            await self.set(NODE_NAV_STATE, 1)
            await self.set(NODE_NAV_SELECT_PRESET, slot)

    async def save_preset(self, slot: int) -> None:
        """Store the currently playing item into a 0-based preset slot (0..6)."""
        async with self._nav_lock:
            await self.set(NODE_PLAY_ADD_PRESET, slot)
            # Poll addPresetStatus briefly if supported.
            for _ in range(6):
                status = await self.get_optional(NODE_PLAY_ADD_PRESET_STATUS)
                if status is None or status != 0:
                    break
                await asyncio.sleep(0.25)

    async def delete_preset(self, slot: int) -> None:
        """Delete a stored preset by 0-based slot index (0..6)."""
        async with self._nav_lock:
            await self.set(NODE_NAV_STATE, 1)
            await self.set(NODE_NAV_DELETE_PRESET, slot)

    # Internet Radio directory browsing & search

    async def _wait_nav_ready(self) -> None:
        for _ in range(20):
            status = await self.get_optional(NODE_NAV_STATUS)
            if status is None or str(status) in NAV_READY_STATES:
                return
            if str(status) != NAV_WAIT_STATE:
                raise FsApiError(
                    f"Navigation error status: {status}",
                    status=str(status),
                )
            await asyncio.sleep(0.25)
        raise FsApiError("Navigation timed out")

    async def _navigate_to(self, path: list[int], search_term: str | None = None) -> None:
        """Reset navigation to root and walk a folder path."""
        try:
            await self.set(NODE_NAV_STATE, 0)
        except (FsApiAuthError, FsApiConnectionError):
            raise
        except FsApiError:
            pass
        await self.set(NODE_NAV_STATE, 1)
        await self._wait_nav_ready()
        for step in path:
            await self.set(NODE_NAV_NAVIGATE, step)
            await self._wait_nav_ready()
        if search_term is not None:
            await self.set(NODE_NAV_SEARCH_TERM, search_term)
            await self._wait_nav_ready()

    @staticmethod
    def _to_nav_items(raw_items: list[tuple[int, dict[str, FsValue]]]) -> list[NavItem]:
        result: list[NavItem] = []
        for key, fields in raw_items:
            name = str(fields.get("name") or "").strip()
            raw_type = fields.get("type")
            item_type = raw_type if isinstance(raw_type, int) else 0
            artwork = fields.get("artworkUrl")
            result.append(
                NavItem(
                    key=key,
                    name=name or f"Item {key}",
                    item_type=item_type,
                    artwork=str(artwork) if artwork else None,
                )
            )
        return result

    async def browse_radio(
        self,
        path: list[int] | None = None,
        *,
        search_term: str | None = None,
        limit: int = MAX_BROWSE_ITEMS,
    ) -> list[NavItem]:
        """Browse an internet radio directory folder (requires Internet Radio mode)."""
        async with self._nav_lock:
            await self._navigate_to(path or [], search_term=search_term)
            raw_items = await self.get_list(NODE_NAV_LIST, max_items=100, limit=limit)
            return self._to_nav_items(raw_items)

    async def play_radio_item(
        self,
        path: list[int],
        item_key: int,
        *,
        search_term: str | None = None,
    ) -> None:
        """Navigate to a folder and select a playable radio station."""
        async with self._nav_lock:
            await self._navigate_to(path, search_term=search_term)
            await self.set(NODE_NAV_SELECT_ITEM, item_key)

    async def search_radio_stations(
        self, query: str, *, limit: int = 50
    ) -> tuple[list[int], list[NavItem]]:
        """Find the speaker's radio search entry and query it for stations."""
        async with self._nav_lock:
            await self._navigate_to([])
            root_items = self._to_nav_items(
                await self.get_list(NODE_NAV_LIST, max_items=100, limit=100)
            )
            search_path = await self._find_search_path(root_items)
            if search_path is None:
                return [], []
            await self._navigate_to(search_path, search_term=query)
            results = self._to_nav_items(
                await self.get_list(NODE_NAV_LIST, max_items=100, limit=limit)
            )
            return search_path, results

    async def _find_search_path(self, root_items: list[NavItem]) -> list[int] | None:
        """Locate the search entry in the root or one level beneath it."""
        for item in root_items:
            if item.is_search:
                return [item.key]
        for folder in root_items:
            if not folder.is_folder:
                continue
            if "station" in folder.name.lower() or "search" in folder.name.lower():
                await self._navigate_to([folder.key])
                children = self._to_nav_items(
                    await self.get_list(NODE_NAV_LIST, max_items=100, limit=100)
                )
                for child in children:
                    if child.is_search:
                        return [folder.key, child.key]
        return None

    async def get_nav_num_items(self) -> int | None:
        """Return item count of the current navigation folder, if available."""
        async with self._nav_lock:
            value = await self.get_optional(NODE_NAV_NUM_ITEMS)
        return value if isinstance(value, int) else None

    # Telemetry & Incident Reports

    async def get_uptime(self) -> int | None:
        """Read speaker uptime in seconds from Google Cast eureka_info."""
        try:
            raw = await self._download(
                f"{self.cast_url}/setup/eureka_info?params=device_info",
                MAX_JSON_BYTES,
            )
            data = json.loads(raw)
            return int(data["device_info"]["uptime"])
        except (FsApiError, ValueError, KeyError, TypeError):
            return None

    async def get_incidents(self) -> list[dict[str, Any]]:
        """Return stored crash report descriptors, newest first."""
        try:
            items = await self.get_list(NODE_INCIDENT_REPORTS_FULL, max_items=10)
        except (FsApiAuthError, FsApiConnectionError):
            raise
        except FsApiError:
            return []
        reports = [fields for _, fields in items]
        return sorted(
            reports,
            key=lambda item: item.get("time") if isinstance(item.get("time"), int) else 0,
            reverse=True,
        )

    async def download_incident(self, incident: dict[str, Any]) -> bytes:
        """Download a crash report archive into memory with strict path & size checks."""
        path = str(incident.get("path") or "")
        if not _REPORT_PATH.fullmatch(path):
            raise FsApiError("Unexpected incident report path")
        return await self._download(f"{self.base_url}{path}", MAX_REPORT_BYTES)

    async def _download(self, url: str, limit: int) -> bytes:
        """Download a bounded payload into memory without following redirects."""
        try:
            async with self._session.get(
                url, timeout=DOWNLOAD_TIMEOUT, allow_redirects=False
            ) as response:
                if response.status != 200:
                    raise FsApiConnectionError(
                        f"Download failed with HTTP status {response.status}"
                    )
                buf = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    buf += chunk
                    if len(buf) > limit:
                        raise FsApiError("Downloaded payload exceeded size limit")
                return bytes(buf)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise FsApiConnectionError(
                f"Download failed: {err or type(err).__name__}"
            ) from err
