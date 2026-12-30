"""Optional Wi-Fi provisioning helper for Urbanears Connected speakers in setup mode.

Works on all Home Assistant installation types without host Wi-Fi access:
connect to the speaker's setup access point (or provide the speaker's setup IP,
typically 192.168.1.1 or 10.10.10.1), scan available networks, and submit
RSA-encrypted Wi-Fi credentials over FSAPI.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import time
from typing import Any

import aiohttp
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey, RSAPublicNumbers

from .const import (
    DEFAULT_PIN,
    DEFAULT_PORT,
    NODE_FRIENDLY_NAME,
    NODE_MODEL_NAME,
    NODE_RADIO_ID,
)
from .fsapi import (
    FsApiAuthError,
    FsApiConnectionError,
    FsApiError,
    UrbanearsApi,
)

_LOGGER = logging.getLogger(__name__)

DEFAULT_SETUP_HOSTS: tuple[str, ...] = ("192.168.1.1", "10.10.10.1")
DEFAULT_SETUP_HOST: str = DEFAULT_SETUP_HOSTS[0]

NODE_RSA_PUBLIC_KEY = "sys.rsa.publicKey"
NODE_RSA_STATUS = "sys.rsa.status"
NODE_WLAN_SCAN = "sys.net.wlan.scan"
NODE_WLAN_SCAN_LIST = "sys.net.wlan.scanList"
NODE_WLAN_SELECT_AP = "sys.net.wlan.selectAP"
NODE_WLAN_SET_PASSPHRASE = "sys.net.wlan.setPassphrase"
NODE_NET_COMMIT_CHANGES = "sys.net.commitChanges"

_HEX_CHARS = frozenset("0123456789abcdefABCDEF")

_SECURITY_LABELS: dict[int, str] = {
    0: "Open",
    1: "WEP",
    2: "WPA",
    3: "WPA2",
    4: "WPA/WPA2",
}


class ProvisioningError(Exception):
    """Raised when speaker Wi-Fi provisioning fails."""


def _is_hex(text: str) -> bool:
    """Return True if text is a non-empty hexadecimal string."""
    return bool(text) and all(ch in _HEX_CHARS for ch in text)


def _load_rsa_public_key(public_key_hex_or_b64: str) -> RSAPublicKey:
    """Load an RSA public key from Frontier raw hex e:n, PEM, hex DER, or base64 DER."""
    cleaned = public_key_hex_or_b64.strip()
    if not cleaned:
        raise ProvisioningError("Speaker returned an empty RSA public key")

    key: Any = None
    if cleaned.startswith("-----BEGIN"):
        try:
            key = serialization.load_pem_public_key(cleaned.encode("ascii"))
        except (ValueError, TypeError, UnsupportedAlgorithm) as err:
            raise ProvisioningError(f"Invalid PEM RSA public key: {err}") from err
    else:
        compact = "".join(cleaned.split())

        # Detect Frontier Silicon's native raw hex exponent:modulus format before
        # stripping colons for DER parsing.
        if compact.count(":") == 1:
            part_a, part_b = compact.split(":", 1)
            if _is_hex(part_a) and _is_hex(part_b):
                val_a = int(part_a, 16)
                val_b = int(part_b, 16)
                e, n = (val_a, val_b) if val_a < val_b else (val_b, val_a)
                if e >= 3 and n.bit_length() >= 512:
                    try:
                        key = RSAPublicNumbers(e, n).public_key()
                    except (ValueError, TypeError, UnsupportedAlgorithm) as err:
                        raise ProvisioningError(
                            f"Invalid raw RSA public key parameters: {err}"
                        ) from err

        if key is None:
            der_candidates: list[bytes] = []

            # Try hex-encoded DER when the payload is strictly hexadecimal.
            hex_candidate = compact.replace(":", "")
            if len(hex_candidate) % 2 == 0 and _is_hex(hex_candidate):
                try:
                    der_candidates.append(bytes.fromhex(hex_candidate))
                except ValueError:
                    pass

            # Also try base64-encoded DER (handling missing padding gracefully).
            padded_b64 = compact + ("=" * (-len(compact) % 4))
            try:
                der_candidates.append(base64.b64decode(padded_b64, validate=True))
            except (binascii.Error, ValueError):
                pass

            last_err: Exception | None = None
            for der_bytes in der_candidates:
                try:
                    key = serialization.load_der_public_key(der_bytes)
                    break
                except (ValueError, TypeError, UnsupportedAlgorithm) as err:
                    last_err = err

            if key is None:
                raise ProvisioningError(
                    f"Unable to parse speaker RSA public key: {last_err or 'invalid encoding'}"
                ) from last_err

    if not isinstance(key, RSAPublicKey):
        raise ProvisioningError("Speaker public key is not an RSA key")

    return key


def encrypt_passphrase(public_key_hex_or_b64: str, passphrase: str) -> str:
    """Encrypt a Wi-Fi passphrase using the speaker's RSA public key (PKCS1v15).

    Accepts Frontier raw hex ``exponent:modulus``, PEM, hex-encoded DER, or
    base64-encoded DER from ``sys.rsa.publicKey`` and returns a lowercase
    hex-encoded ciphertext string suitable for ``sys.net.wlan.setPassphrase``.
    """
    public_key = _load_rsa_public_key(public_key_hex_or_b64)
    try:
        ciphertext = public_key.encrypt(
            passphrase.encode("utf-8"),
            padding.PKCS1v15(),
        )
    except (ValueError, TypeError, UnsupportedAlgorithm) as err:
        raise ProvisioningError(f"Failed to encrypt Wi-Fi passphrase: {err}") from err
    return ciphertext.hex()


def _decode_scan_ssid(raw: Any) -> str:
    """Decode an SSID from scanList (handles both plain c8_array and hex-encoded array)."""
    text = str(raw or "").strip()
    if not text:
        return ""
    if (
        len(text) >= 4
        and len(text) % 2 == 0
        and all(ch in "0123456789abcdefABCDEF" for ch in text)
    ):
        try:
            decoded = bytes.fromhex(text).decode("utf-8")
            if decoded and all(ch.isprintable() for ch in decoded):
                return decoded.strip()
        except ValueError:
            pass
    return text


def _format_security(fields: dict[str, Any]) -> str:
    """Extract a readable Wi-Fi security description from scanList fields."""
    for key in ("security", "encType", "authType", "encryption"):
        raw = fields.get(key)
        if raw is not None:
            if isinstance(raw, int):
                return _SECURITY_LABELS.get(raw, str(raw))
            if isinstance(raw, str) and raw.strip():
                return raw.strip()
    privacy = fields.get("privacy")
    if privacy is not None:
        if isinstance(privacy, int):
            if privacy == 0:
                return "Open"
            if privacy == 1:
                return "Secured"
            return str(privacy)
        if isinstance(privacy, str) and privacy.strip():
            stripped = privacy.strip()
            if stripped == "0":
                return "Open"
            if stripped == "1":
                return "Secured"
            return stripped
    return "unknown"


class SpeakerProvisioner:
    """Manage Wi-Fi setup for an Urbanears speaker in AP/provisioning mode."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str = DEFAULT_SETUP_HOST,
        pin: str = DEFAULT_PIN,
        *,
        port: int = DEFAULT_PORT,
        allow_loopback: bool = False,
    ) -> None:
        self.api = UrbanearsApi(
            session, host, pin, port=port, allow_loopback=allow_loopback
        )

    async def identify(self) -> dict[str, str]:
        """Read basic speaker identity in setup mode."""
        values = await self.api.get_multiple(
            (NODE_FRIENDLY_NAME, NODE_MODEL_NAME, NODE_RADIO_ID)
        )
        return {
            "friendly_name": str(
                values.get(NODE_FRIENDLY_NAME)
                or values.get(NODE_MODEL_NAME)
                or "Urbanears Speaker"
            ).strip(),
            "model": str(values.get(NODE_MODEL_NAME) or "Urbanears Connected").strip(),
            "radio_id": str(values.get(NODE_RADIO_ID) or "").strip(),
        }

    async def scan_networks(self, *, wait_seconds: float = 4.0) -> list[dict[str, Any]]:
        """Trigger a Wi-Fi scan on the speaker and return discovered networks."""
        try:
            await self.api.set(NODE_WLAN_SCAN, 1)
        except (FsApiAuthError, FsApiConnectionError):
            raise
        except FsApiError as err:
            raise ProvisioningError(f"Failed to start Wi-Fi scan: {err}") from err

        deadline = time.monotonic() + max(0.0, wait_seconds)
        # Wait briefly for the speaker to complete the wireless scan.
        initial_pause = min(1.5, max(0.0, deadline - time.monotonic()))
        if initial_pause > 0:
            await asyncio.sleep(initial_pause)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            state = await self.api.get_optional(NODE_WLAN_SCAN)
            if state is not None and state == 0:
                break
            await asyncio.sleep(min(0.5, max(0.0, deadline - time.monotonic())))

        # Read scanList, retrying briefly before the deadline if empty or temporarily blocked.
        last_err: ProvisioningError | None = None
        while True:
            try:
                networks = await self._read_scan_list()
                if networks:
                    return networks
                last_err = None
            except ProvisioningError as err:
                last_err = err
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if last_err is not None:
                    raise last_err
                return []
            await asyncio.sleep(min(0.5, remaining))

    async def _read_scan_list(self) -> list[dict[str, Any]]:
        """Read and normalize the speaker's current ``sys.net.wlan.scanList``."""
        try:
            raw_items = await self.api.get_list(NODE_WLAN_SCAN_LIST, max_items=50)
        except (FsApiAuthError, FsApiConnectionError):
            raise
        except FsApiError as err:
            raise ProvisioningError(f"Failed to read Wi-Fi scan list: {err}") from err

        best_by_ssid: dict[str, dict[str, Any]] = {}
        for key, fields in raw_items:
            ssid = _decode_scan_ssid(fields.get("ssid") or fields.get("SSID"))
            if not ssid:
                continue
            raw_rssi = fields.get("rssi")
            if raw_rssi is None:
                raw_rssi = fields.get("signal")
            rssi = raw_rssi if isinstance(raw_rssi, int) else None
            entry: dict[str, Any] = {
                "key": key,
                "ssid": ssid,
                "rssi": rssi,
                "security": _format_security(fields),
            }
            existing = best_by_ssid.get(ssid)
            if existing is None or (
                rssi is not None
                and (existing["rssi"] is None or rssi > existing["rssi"])
            ):
                best_by_ssid[ssid] = entry

        return sorted(
            best_by_ssid.values(),
            key=lambda item: (
                item["rssi"] is None,
                -(item["rssi"] or 0),
                item["ssid"].casefold(),
            ),
        )

    async def _read_rsa_public_key(self) -> str:
        """Read the speaker's RSA public key, polling sys.rsa.status briefly if generating."""
        deadline = time.monotonic() + 3.0
        last_err: FsApiError | None = None
        while True:
            try:
                public_key = await self.api.get(NODE_RSA_PUBLIC_KEY)
                if isinstance(public_key, str) and public_key.strip():
                    return public_key
                last_err = None
            except (FsApiAuthError, FsApiConnectionError):
                raise
            except FsApiError as err:
                last_err = err

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break

            rsa_status = await self.api.get_optional(NODE_RSA_STATUS)
            if rsa_status is None or rsa_status != 0:
                if rsa_status == 1:
                    try:
                        public_key = await self.api.get(NODE_RSA_PUBLIC_KEY)
                        if isinstance(public_key, str) and public_key.strip():
                            return public_key
                    except (FsApiAuthError, FsApiConnectionError):
                        raise
                    except FsApiError as err:
                        last_err = err
                break

            await asyncio.sleep(min(0.25, max(0.0, deadline - time.monotonic())))

        if last_err is not None:
            raise ProvisioningError(
                f"Speaker did not provide an RSA public key: {last_err}"
            ) from last_err
        raise ProvisioningError(
            "Speaker did not provide an RSA public key for passphrase encryption"
        )

    async def configure_wifi(
        self,
        ssid: str,
        passphrase: str,
        friendly_name: str | None = None,
    ) -> None:
        """Select the target SSID, send encrypted credentials, and commit changes."""
        target_ssid = ssid.strip()
        if not target_ssid:
            raise ProvisioningError("Wi-Fi network name (SSID) cannot be empty")

        try:
            networks = await self._read_scan_list()
        except ProvisioningError:
            networks = []
        match = next((net for net in networks if net["ssid"] == target_ssid), None)
        if match is None:
            networks = await self.scan_networks()
            match = next((net for net in networks if net["ssid"] == target_ssid), None)
        if match is None:
            raise ProvisioningError(
                f"Wi-Fi network '{target_ssid}' was not found in the speaker's scan list"
            )

        is_open = str(match.get("security") or "").lower() == "open"
        if not is_open and not passphrase:
            raise ProvisioningError(
                "A Wi-Fi passphrase is required for this secured network"
            )

        try:
            await self.api.set(NODE_WLAN_SELECT_AP, match["key"])

            if not is_open and passphrase:
                public_key = await self._read_rsa_public_key()
                encrypted = encrypt_passphrase(public_key, passphrase)
                await self.api.set(NODE_WLAN_SET_PASSPHRASE, encrypted)

            if friendly_name and friendly_name.strip():
                await self.api.set(NODE_FRIENDLY_NAME, friendly_name.strip())
        except (FsApiAuthError, FsApiConnectionError, ProvisioningError):
            raise
        except FsApiError as err:
            raise ProvisioningError(f"Speaker rejected Wi-Fi configuration: {err}") from err

        try:
            await self.api.set(NODE_NET_COMMIT_CHANGES, 1)
        except FsApiConnectionError:
            # Expected: the speaker drops its setup AP immediately as it switches networks.
            _LOGGER.debug(
                "Connection closed while committing Wi-Fi settings for '%s'; speaker is switching networks",
                target_ssid,
            )
        except FsApiAuthError:
            raise
        except FsApiError as err:
            raise ProvisioningError(f"Failed to commit Wi-Fi settings: {err}") from err
