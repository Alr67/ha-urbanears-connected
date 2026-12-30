"""Config and options flows for Urbanears Connected speakers."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import ipaddress
import logging
from typing import Any
from urllib.parse import urlparse

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

try:
    from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
    from homeassistant.helpers.service_info.ssdp import SsdpServiceInfo
    from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
except ImportError:  # pragma: no cover - HA < 2025.1 compatibility
    from homeassistant.components.dhcp import DhcpServiceInfo  # type: ignore[no-redef]
    from homeassistant.components.ssdp import SsdpServiceInfo  # type: ignore[no-redef]
    from homeassistant.components.zeroconf import (  # type: ignore[no-redef]
        ZeroconfServiceInfo,
    )

from .const import (
    CONF_PIN,
    CONF_REPAIR_ALERTS,
    CONF_SCAN_CRASH_REPORTS,
    DEFAULT_PIN,
    DEFAULT_REPAIR_ALERTS,
    DEFAULT_SCAN_CRASH_REPORTS,
    DOMAIN,
    NODE_FRIENDLY_NAME,
    NODE_MODEL_NAME,
    NODE_RADIO_ID,
)
from .fsapi import (
    FsApiAuthError,
    FsApiConnectionError,
    FsApiError,
    UrbanearsApi,
    validate_local_host,
)
from .provisioning import (
    DEFAULT_SETUP_HOST,
    ProvisioningError,
    SpeakerProvisioner,
)

_LOGGER = logging.getLogger(__name__)

CONF_PROVISION = "provision"
CONF_SSID = "ssid"
CONF_PASSPHRASE = "passphrase"
CONF_NAME = "name"
CONF_DEVICE = "device"

CHOICE_MANUAL = "__manual__"
CHOICE_PROVISION = "__provision__"

_SUPPORTED_MODEL_PREFIXES = ("baggen", "stammen", "lotsen")
_CAST_SERVICE = "_googlecast._tcp.local."
_DISCOVERY_TIMEOUT = 2.5


async def _async_discover_speakers(hass: HomeAssistant) -> list[dict[str, str]]:
    """Actively scan mDNS for Urbanears speakers on the LAN using HA's shared Zeroconf."""
    try:
        from homeassistant.components import zeroconf as ha_zeroconf
        from zeroconf import IPVersion, ServiceStateChange
        from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo
    except ImportError:
        return []

    try:
        aiozc = await ha_zeroconf.async_get_async_instance(hass)
    except Exception:
        return []

    names: set[str] = set()

    def _on_state_change(
        zeroconf: Any,
        service_type: str,
        name: str,
        state_change: Any,
    ) -> None:
        if state_change is ServiceStateChange.Added:
            names.add(name)

    browser: Any = None
    try:
        browser = AsyncServiceBrowser(
            aiozc.zeroconf, _CAST_SERVICE, handlers=[_on_state_change]
        )
        await asyncio.sleep(_DISCOVERY_TIMEOUT)
    except Exception:
        return []
    finally:
        if browser is not None:
            try:
                await browser.async_cancel()
            except Exception:
                _LOGGER.debug(
                    "Failed to cancel mDNS discovery browser", exc_info=True
                )

    if not names:
        return []

    try:
        infos = [AsyncServiceInfo(_CAST_SERVICE, name) for name in names]
        await asyncio.gather(
            *(info.async_request(aiozc.zeroconf, 1500) for info in infos),
            return_exceptions=True,
        )
    except Exception:
        return []

    found: dict[str, dict[str, str]] = {}
    for info in infos:
        try:
            props = {
                (
                    k.decode("utf-8", "replace") if isinstance(k, bytes) else str(k)
                ).lower(): (
                    v.decode("utf-8", "replace")
                    if isinstance(v, bytes)
                    else str(v or "")
                )
                for k, v in (info.properties or {}).items()
            }
            model = props.get("md", "").strip()
            service_name = info.name.lower()
            if not (
                model.lower().startswith(_SUPPORTED_MODEL_PREFIXES)
                or service_name.startswith(_SUPPORTED_MODEL_PREFIXES)
            ):
                continue
            addresses = info.parsed_addresses(IPVersion.V4Only)
            host: str | None = None
            for addr in addresses:
                host = _validate_ipv4_host(addr)
                if host is not None:
                    break
            if host is None:
                continue
            friendly = props.get("fn", "").strip() or model or host
            found[host] = {
                "host": host,
                "name": friendly,
                "model": model or "Urbanears Connected",
            }
        except Exception:
            continue

    return sorted(found.values(), key=lambda item: (item["name"].casefold(), item["host"]))


class _InvalidHostError(Exception):
    """Raised when the user supplies an invalid or non-local host."""


def _validate_ipv4_host(host: str) -> str | None:
    """Return a cleaned private local IPv4 address, or None if invalid or IPv6."""
    cleaned = host.strip()
    if not cleaned:
        return None
    try:
        ipaddress.IPv4Address(cleaned)
    except ValueError:
        return None
    try:
        return validate_local_host(cleaned)
    except FsApiError:
        return None


async def _async_get_setup_choice_labels(hass: HomeAssistant) -> tuple[str, str]:
    """Return localized labels for the manual and Wi-Fi provisioning choices."""
    language = str(
        getattr(getattr(hass, "config", None), "language", "en") or "en"
    ).strip()
    default_manual = (
        "IP-Adresse manuell eingeben"
        if language.lower().startswith("de")
        else "Enter IP address manually"
    )
    default_provision = (
        "Neuen Lautsprecher per WLAN einrichten"
        if language.lower().startswith("de")
        else "Set up a new speaker over Wi-Fi"
    )
    try:
        from homeassistant.helpers.translation import async_get_translations

        translations = await async_get_translations(
            hass, language, "selector", {DOMAIN}
        )
    except Exception:
        return default_manual, default_provision

    manual_key = f"component.{DOMAIN}.selector.setup_choice.options.manual"
    provision_key = f"component.{DOMAIN}.selector.setup_choice.options.provision"
    return (
        translations.get(manual_key, default_manual),
        translations.get(provision_key, default_provision),
    )


def _normalize_id(value: str) -> str:
    """Normalize a MAC / radioId string for comparison."""
    return value.strip().lower().replace(":", "").replace("-", "")


async def _async_validate_speaker(
    hass: HomeAssistant, host: str, pin: str
) -> dict[str, str]:
    """Validate host & PIN against the speaker and return its identity."""
    try:
        cleaned_host = validate_local_host(host)
    except FsApiError as err:
        raise _InvalidHostError(str(err)) from err

    api = UrbanearsApi(async_get_clientsession(hass), cleaned_host, pin)
    info = await api.get_multiple(
        (NODE_FRIENDLY_NAME, NODE_RADIO_ID, NODE_MODEL_NAME)
    )

    radio_id = str(info.get(NODE_RADIO_ID) or "").strip()
    if not radio_id:
        raise FsApiConnectionError("Speaker did not return a radioId")

    model = str(info.get(NODE_MODEL_NAME) or "Urbanears Connected").strip()
    title = str(info.get(NODE_FRIENDLY_NAME) or model or cleaned_host).strip()
    return {
        "host": cleaned_host,
        "radio_id": radio_id,
        "model": model,
        "title": title,
    }


class UrbanearsConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Urbanears Connected speakers."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovered_host: str = ""
        self._discovered_name: str = "Urbanears Speaker"
        self._discovered_model: str = "Urbanears Connected"
        self._discovered_speakers: list[dict[str, str]] = []
        self._provision_host: str = DEFAULT_SETUP_HOST
        self._provision_pin: str = DEFAULT_PIN
        self._provision_info: dict[str, str] = {}
        self._provision_networks: list[dict[str, Any]] = []

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> UrbanearsOptionsFlow:
        """Return the options flow handler."""
        return UrbanearsOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Discover speakers on the LAN for 1-click setup, falling back to manual IP."""
        errors: dict[str, str] = {}

        if user_input is not None:
            choice = str(user_input.get(CONF_DEVICE) or "")
            pin = str(user_input.get(CONF_PIN) or DEFAULT_PIN)

            if choice == CHOICE_MANUAL:
                return await self.async_step_manual()
            if choice == CHOICE_PROVISION:
                self._provision_pin = pin
                return await self.async_step_provision()

            try:
                validated = await _async_validate_speaker(self.hass, choice, pin)
            except _InvalidHostError:
                errors["base"] = "invalid_host"
            except FsApiAuthError:
                errors["base"] = "invalid_auth"
            except (FsApiConnectionError, FsApiError):
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error connecting to Urbanears speaker")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(
                    validated["radio_id"], raise_on_progress=False
                )
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=validated["title"],
                    data={CONF_HOST: validated["host"], CONF_PIN: pin},
                )
        else:
            configured_hosts = {
                str(entry.data.get(CONF_HOST, "")).strip()
                for entry in self._async_current_entries()
            }
            discovered = await _async_discover_speakers(self.hass)
            self._discovered_speakers = [
                item for item in discovered if item["host"] not in configured_hosts
            ]
            if not self._discovered_speakers:
                return await self.async_step_manual()

        manual_label, provision_label = await _async_get_setup_choice_labels(self.hass)
        options = [
            SelectOptionDict(
                value=item["host"],
                label=f"{item['name']} ({item['model']}) — {item['host']}",
            )
            for item in self._discovered_speakers
        ]
        options.append(SelectOptionDict(value=CHOICE_MANUAL, label=manual_label))
        options.append(SelectOptionDict(value=CHOICE_PROVISION, label=provision_label))

        default_device = (user_input or {}).get(
            CONF_DEVICE, self._discovered_speakers[0]["host"]
        )
        default_pin = (user_input or {}).get(CONF_PIN, DEFAULT_PIN)

        schema = vol.Schema(
            {
                vol.Required(CONF_DEVICE, default=default_device): SelectSelector(
                    SelectSelectorConfig(
                        options=options,
                        mode=SelectSelectorMode.LIST,
                    )
                ),
                vol.Optional(CONF_PIN, default=default_pin): str,
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=schema,
            errors=errors,
        )

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle manual speaker IP entry or branch to setup-AP Wi-Fi provisioning."""
        errors: dict[str, str] = {}

        if user_input is not None:
            if user_input.get(CONF_PROVISION):
                host_hint = str(user_input.get(CONF_HOST) or "").strip()
                if host_hint:
                    self._provision_host = host_hint
                self._provision_pin = str(user_input.get(CONF_PIN) or DEFAULT_PIN)
                return await self.async_step_provision()

            host = str(user_input.get(CONF_HOST) or "").strip()
            pin = str(user_input.get(CONF_PIN) or DEFAULT_PIN)
            try:
                validated = await _async_validate_speaker(self.hass, host, pin)
            except _InvalidHostError:
                errors["base"] = "invalid_host"
            except FsApiAuthError:
                errors["base"] = "invalid_auth"
            except (FsApiConnectionError, FsApiError):
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error connecting to Urbanears speaker")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(
                    validated["radio_id"], raise_on_progress=False
                )
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=validated["title"],
                    data={CONF_HOST: validated["host"], CONF_PIN: pin},
                )

        default_host = (user_input or {}).get(CONF_HOST, "")
        default_pin = (user_input or {}).get(CONF_PIN, DEFAULT_PIN)
        default_provision = bool((user_input or {}).get(CONF_PROVISION, False))

        schema = vol.Schema(
            {
                vol.Optional(CONF_HOST, default=default_host): str,
                vol.Optional(CONF_PIN, default=default_pin): str,
                vol.Optional(CONF_PROVISION, default=default_provision): bool,
            }
        )
        return self.async_show_form(
            step_id="manual",
            data_schema=schema,
            errors=errors,
        )

    async def async_step_provision(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Connect to a speaker in Wi-Fi setup AP mode and scan nearby networks."""
        errors: dict[str, str] = {}

        if user_input is not None:
            host = str(user_input.get(CONF_HOST) or DEFAULT_SETUP_HOST).strip()
            pin = str(user_input.get(CONF_PIN) or DEFAULT_PIN)
            try:
                cleaned_host = validate_local_host(host)
            except FsApiError:
                errors["base"] = "invalid_host"
            else:
                provisioner = SpeakerProvisioner(
                    async_get_clientsession(self.hass), cleaned_host, pin
                )
                try:
                    self._provision_info = await provisioner.identify()
                    self._provision_networks = await provisioner.scan_networks()
                except FsApiAuthError:
                    errors["base"] = "invalid_auth"
                except (FsApiConnectionError, ProvisioningError, FsApiError):
                    errors["base"] = "cannot_connect"
                except Exception:
                    _LOGGER.exception("Unexpected error scanning Wi-Fi on setup speaker")
                    errors["base"] = "unknown"
                else:
                    if not self._provision_networks:
                        errors["base"] = "no_networks"
                    else:
                        self._provision_host = cleaned_host
                        self._provision_pin = pin
                        return await self.async_step_provision_wifi()

        default_host = (user_input or {}).get(CONF_HOST, self._provision_host)
        default_pin = (user_input or {}).get(CONF_PIN, self._provision_pin)

        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=default_host): str,
                vol.Optional(CONF_PIN, default=default_pin): str,
            }
        )
        return self.async_show_form(
            step_id="provision",
            data_schema=schema,
            errors=errors,
        )

    async def async_step_provision_wifi(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select a Wi-Fi network, passphrase, and friendly name for the setup speaker."""
        errors: dict[str, str] = {}
        default_name = self._provision_info.get("friendly_name", "")

        if user_input is not None:
            ssid = str(user_input.get(CONF_SSID) or "").strip()
            passphrase = str(user_input.get(CONF_PASSPHRASE) or "")
            friendly_name = str(user_input.get(CONF_NAME) or "").strip() or None

            provisioner = SpeakerProvisioner(
                async_get_clientsession(self.hass),
                self._provision_host,
                self._provision_pin,
            )
            try:
                await provisioner.configure_wifi(
                    ssid=ssid,
                    passphrase=passphrase,
                    friendly_name=friendly_name,
                )
            except FsApiAuthError:
                errors["base"] = "invalid_auth"
            except FsApiConnectionError:
                errors["base"] = "cannot_connect"
            except (ProvisioningError, FsApiError):
                errors["base"] = "provision_failed"
            except Exception:
                _LOGGER.exception("Unexpected error provisioning Urbanears speaker")
                errors["base"] = "unknown"
            else:
                return self.async_abort(
                    reason="provisioned",
                    description_placeholders={
                        "ssid": ssid,
                        "name": friendly_name or default_name or "Urbanears speaker",
                    },
                )

        if self._provision_networks:
            options = []
            for net in self._provision_networks:
                rssi = net.get("rssi")
                if isinstance(rssi, int):
                    signal = f"{rssi} dBm" if rssi < 0 else f"{rssi}%"
                    label = f"{net['ssid']} ({net['security']}, {signal})"
                else:
                    label = f"{net['ssid']} ({net['security']})"
                options.append(SelectOptionDict(value=net["ssid"], label=label))
            ssid_selector: Any = SelectSelector(
                SelectSelectorConfig(
                    options=options,
                    mode=SelectSelectorMode.DROPDOWN,
                    custom_value=True,
                )
            )
        else:
            ssid_selector = str

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SSID, default=(user_input or {}).get(CONF_SSID, "")
                ): ssid_selector,
                vol.Optional(
                    CONF_PASSPHRASE,
                    default=(user_input or {}).get(CONF_PASSPHRASE, ""),
                ): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Optional(
                    CONF_NAME,
                    default=(user_input or {}).get(CONF_NAME, default_name),
                ): str,
            }
        )
        return self.async_show_form(
            step_id="provision_wifi",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "model": self._provision_info.get("model", "Urbanears Connected"),
                "host": self._provision_host,
            },
        )

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle Zeroconf discovery via Google Cast (_googlecast._tcp.local.)."""
        candidates = [
            getattr(discovery_info, "ip_address", None),
            *(getattr(discovery_info, "ip_addresses", ()) or ()),
        ]
        cleaned_host: str | None = None
        for candidate in candidates:
            if candidate is None or isinstance(candidate, ipaddress.IPv6Address):
                continue
            cleaned_host = _validate_ipv4_host(str(candidate))
            if cleaned_host is not None:
                break
        if cleaned_host is None:
            return self.async_abort(reason="cannot_connect")

        props = discovery_info.properties or {}
        friendly_name = (
            str(props.get("fn") or "").strip()
            or discovery_info.name.split(".", 1)[0]
            or cleaned_host
        )
        model_hint = str(props.get("md") or "Urbanears Connected").strip()

        self._discovered_host = cleaned_host
        self._discovered_name = friendly_name
        self._discovered_model = model_hint

        try:
            validated = await _async_validate_speaker(
                self.hass, cleaned_host, DEFAULT_PIN
            )
        except FsApiAuthError:
            # Custom PIN is set on the speaker: avoid duplicate entries and
            # deduplicate concurrent Zeroconf/SSDP discovery flows on this host
            # before proceeding to the confirmation form so the user can enter their PIN.
            self._async_abort_entries_match({CONF_HOST: cleaned_host})
            await self.async_set_unique_id(f"host:{cleaned_host}")
        except (FsApiConnectionError, FsApiError):
            return self.async_abort(reason="cannot_connect")
        else:
            await self.async_set_unique_id(validated["radio_id"])
            self._abort_if_unique_id_configured(updates={CONF_HOST: cleaned_host})
            self._discovered_name = validated["title"] or friendly_name
            self._discovered_model = validated["model"] or model_hint

        self.context["title_placeholders"] = {"name": self._discovered_name}
        return await self.async_step_zeroconf_confirm()

    async def async_step_ssdp(
        self, discovery_info: SsdpServiceInfo
    ) -> ConfigFlowResult:
        """Handle UPnP/SSDP discovery."""
        host = urlparse(discovery_info.ssdp_location or "").hostname or ""
        cleaned_host = _validate_ipv4_host(host)
        if cleaned_host is None:
            return self.async_abort(reason="cannot_connect")

        upnp = discovery_info.upnp or {}
        friendly_name = str(upnp.get("friendlyName") or cleaned_host).strip()
        model_hint = str(upnp.get("modelName") or "Urbanears Connected").strip()

        self._discovered_host = cleaned_host
        self._discovered_name = friendly_name
        self._discovered_model = model_hint

        try:
            validated = await _async_validate_speaker(
                self.hass, cleaned_host, DEFAULT_PIN
            )
        except FsApiAuthError:
            self._async_abort_entries_match({CONF_HOST: cleaned_host})
            await self.async_set_unique_id(f"host:{cleaned_host}")
        except (FsApiConnectionError, FsApiError):
            return self.async_abort(reason="cannot_connect")
        else:
            await self.async_set_unique_id(validated["radio_id"])
            self._abort_if_unique_id_configured(updates={CONF_HOST: cleaned_host})
            self._discovered_name = validated["title"] or friendly_name
            self._discovered_model = validated["model"] or model_hint

        self.context["title_placeholders"] = {"name": self._discovered_name}
        return await self.async_step_zeroconf_confirm()

    async def async_step_zeroconf_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm adding a Zeroconf-discovered speaker and collect its PIN."""
        errors: dict[str, str] = {}

        if user_input is not None:
            pin = str(user_input.get(CONF_PIN) or DEFAULT_PIN)
            try:
                validated = await _async_validate_speaker(
                    self.hass, self._discovered_host, pin
                )
            except _InvalidHostError:
                errors["base"] = "invalid_host"
            except FsApiAuthError:
                errors["base"] = "invalid_auth"
            except (FsApiConnectionError, FsApiError):
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error confirming Urbanears speaker")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(
                    validated["radio_id"], raise_on_progress=False
                )
                self._abort_if_unique_id_configured(
                    updates={CONF_HOST: validated["host"]}
                )
                return self.async_create_entry(
                    title=validated["title"],
                    data={CONF_HOST: validated["host"], CONF_PIN: pin},
                )

        default_pin = (user_input or {}).get(CONF_PIN, DEFAULT_PIN)
        schema = vol.Schema({vol.Required(CONF_PIN, default=default_pin): str})
        return self.async_show_form(
            step_id="zeroconf_confirm",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "name": self._discovered_name,
                "host": self._discovered_host,
                "model": self._discovered_model,
            },
        )

    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """Update the configured speaker's IP address on DHCP lease changes."""
        cleaned_host = _validate_ipv4_host(discovery_info.ip or "")
        if cleaned_host is None:
            return self.async_abort(reason="cannot_connect")

        # Match existing entries directly by normalized MAC/radio_id first (works even
        # when the speaker uses a custom PIN).
        target_mac = _normalize_id(discovery_info.macaddress)
        for entry in self._async_current_entries(include_ignore=True):
            if entry.unique_id and _normalize_id(entry.unique_id) == target_mac:
                await self.async_set_unique_id(
                    entry.unique_id, raise_on_progress=False
                )
                self._abort_if_unique_id_configured(updates={CONF_HOST: cleaned_host})

        # Fallback: check formatted MAC unique_id and probe radioId if reachable.
        formatted = format_mac(discovery_info.macaddress)
        await self.async_set_unique_id(formatted, raise_on_progress=False)
        self._abort_if_unique_id_configured(updates={CONF_HOST: cleaned_host})

        try:
            validated = await _async_validate_speaker(
                self.hass, cleaned_host, DEFAULT_PIN
            )
        except (FsApiAuthError, FsApiConnectionError, FsApiError):
            return self.async_abort(reason="cannot_connect")

        await self.async_set_unique_id(
            validated["radio_id"], raise_on_progress=False
        )
        self._abort_if_unique_id_configured(updates={CONF_HOST: cleaned_host})
        return self.async_abort(reason="not_configured")

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow updating host and PIN for an existing config entry."""
        reconfigure_entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            host = str(user_input.get(CONF_HOST) or "").strip()
            pin = str(user_input.get(CONF_PIN) or DEFAULT_PIN)
            try:
                validated = await _async_validate_speaker(self.hass, host, pin)
            except _InvalidHostError:
                errors["base"] = "invalid_host"
            except FsApiAuthError:
                errors["base"] = "invalid_auth"
            except (FsApiConnectionError, FsApiError):
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error reconfiguring Urbanears speaker")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(
                    validated["radio_id"], raise_on_progress=False
                )
                self._abort_if_unique_id_mismatch(reason="wrong_device")
                return self.async_update_reload_and_abort(
                    reconfigure_entry,
                    data_updates={CONF_HOST: validated["host"], CONF_PIN: pin},
                )

        default_host = (user_input or {}).get(
            CONF_HOST, reconfigure_entry.data.get(CONF_HOST, "")
        )
        default_pin = (user_input or {}).get(
            CONF_PIN, reconfigure_entry.data.get(CONF_PIN, DEFAULT_PIN)
        )
        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=default_host): str,
                vol.Required(CONF_PIN, default=default_pin): str,
            }
        )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=schema,
            errors=errors,
            description_placeholders={"name": reconfigure_entry.title},
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication when the speaker PIN has changed."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Collect an updated PIN for an existing config entry."""
        reauth_entry = self._get_reauth_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            host = str(reauth_entry.data.get(CONF_HOST, ""))
            pin = str(user_input.get(CONF_PIN) or DEFAULT_PIN)
            try:
                validated = await _async_validate_speaker(self.hass, host, pin)
            except _InvalidHostError:
                errors["base"] = "invalid_host"
            except FsApiAuthError:
                errors["base"] = "invalid_auth"
            except (FsApiConnectionError, FsApiError):
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error reauthenticating Urbanears speaker")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(
                    validated["radio_id"], raise_on_progress=False
                )
                self._abort_if_unique_id_mismatch(reason="wrong_device")
                return self.async_update_reload_and_abort(
                    reauth_entry,
                    data_updates={CONF_PIN: pin},
                )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_PIN, default=(user_input or {}).get(CONF_PIN, DEFAULT_PIN)
                ): str
            }
        )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "name": reauth_entry.title,
                "host": str(reauth_entry.data.get(CONF_HOST, "")),
            },
        )


class UrbanearsOptionsFlow(OptionsFlow):
    """Handle options flow for Urbanears Connected speakers."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage integration options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        options = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_SCAN_CRASH_REPORTS,
                    default=options.get(
                        CONF_SCAN_CRASH_REPORTS, DEFAULT_SCAN_CRASH_REPORTS
                    ),
                ): bool,
                vol.Optional(
                    CONF_REPAIR_ALERTS,
                    default=options.get(CONF_REPAIR_ALERTS, DEFAULT_REPAIR_ALERTS),
                ): bool,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
