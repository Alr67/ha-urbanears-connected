"""Pytest fixtures and lightweight Home Assistant stubs for unit/integration tests."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum, IntFlag, StrEnum
import importlib.util
import sys
import types
from typing import Any, Generic, TypeVar

import aiohttp
from aiohttp.test_utils import TestServer
import pytest
import pytest_asyncio

from fake_speaker import FakeSpeaker

T = TypeVar("T")


def _install_ha_stubs() -> None:
    """Install minimal homeassistant module stubs if Home Assistant is not installed."""
    if importlib.util.find_spec("homeassistant") is not None:
        return

    def _make_module(name: str, *, is_pkg: bool = False) -> types.ModuleType:
        mod = types.ModuleType(name)
        if is_pkg:
            mod.__path__ = []  # type: ignore[attr-defined]
        sys.modules[name] = mod
        if "." in name:
            parent_name, attr = name.rsplit(".", 1)
            parent = sys.modules.get(parent_name)
            if parent is not None:
                setattr(parent, attr, mod)
        return mod

    # Root package
    _make_module("homeassistant", is_pkg=True)

    # homeassistant.const
    ha_const = _make_module("homeassistant.const")
    ha_const.CONF_HOST = "host"
    ha_const.CONF_PORT = "port"
    ha_const.CONF_PIN = "pin"
    ha_const.CONF_NAME = "name"
    ha_const.CONF_PASSWORD = "password"
    ha_const.PERCENTAGE = "%"
    ha_const.SIGNAL_STRENGTH_DECIBELS_MILLIWATT = "dBm"
    ha_const.STATE_ON = "on"
    ha_const.STATE_OFF = "off"
    ha_const.STATE_PLAYING = "playing"
    ha_const.STATE_PAUSED = "paused"
    ha_const.STATE_IDLE = "idle"
    ha_const.STATE_STANDBY = "standby"
    ha_const.STATE_BUFFERING = "buffering"
    ha_const.STATE_UNAVAILABLE = "unavailable"
    ha_const.STATE_UNKNOWN = "unknown"

    class EntityCategory(StrEnum):
        CONFIG = "config"
        DIAGNOSTIC = "diagnostic"

    class Platform(StrEnum):
        MEDIA_PLAYER = "media_player"
        NUMBER = "number"
        SELECT = "select"
        SWITCH = "switch"
        BUTTON = "button"
        TEXT = "text"
        SENSOR = "sensor"

    ha_const.EntityCategory = EntityCategory
    ha_const.Platform = Platform

    # homeassistant.exceptions
    ha_exc = _make_module("homeassistant.exceptions")

    class HomeAssistantError(Exception):
        pass

    class ConfigEntryAuthFailed(HomeAssistantError):
        pass

    class ConfigEntryNotReady(HomeAssistantError):
        pass

    class ServiceValidationError(HomeAssistantError):
        pass

    ha_exc.HomeAssistantError = HomeAssistantError
    ha_exc.ConfigEntryAuthFailed = ConfigEntryAuthFailed
    ha_exc.ConfigEntryNotReady = ConfigEntryNotReady
    ha_exc.ServiceValidationError = ServiceValidationError

    # homeassistant.core
    ha_core = _make_module("homeassistant.core")

    class SupportsResponse(StrEnum):
        NONE = "none"
        OPTIONAL = "optional"
        ONLY = "only"

    @dataclass
    class ServiceCall:
        domain: str = ""
        service: str = ""
        data: dict[str, Any] = field(default_factory=dict)
        context: Any = None
        return_response: bool = False

    @dataclass
    class Event:
        event_type: str = ""
        data: dict[str, Any] = field(default_factory=dict)

    class _FakeServiceRegistry:
        def __init__(self) -> None:
            self._services: dict[tuple[str, str], Callable[..., Any]] = {}

        def async_register(
            self,
            domain: str,
            service: str,
            service_func: Callable[..., Any],
            schema: Any = None,
            supports_response: SupportsResponse = SupportsResponse.NONE,
        ) -> None:
            self._services[(domain, service)] = service_func

        def async_remove(self, domain: str, service: str) -> None:
            self._services.pop((domain, service), None)

        def has_service(self, domain: str, service: str) -> bool:
            return (domain, service) in self._services

        async def async_call(
            self,
            domain: str,
            service: str,
            service_data: dict[str, Any] | None = None,
            blocking: bool = False,
            return_response: bool = False,
        ) -> Any:
            func = self._services[(domain, service)]
            call = ServiceCall(
                domain=domain,
                service=service,
                data=dict(service_data or {}),
                return_response=return_response,
            )
            result = func(call)
            if asyncio.iscoroutine(result):
                return await result
            return result

    class _FakeConfigEntriesManager:
        def __init__(self) -> None:
            self._entries: dict[str, Any] = {}

        def add(self, entry: Any) -> None:
            self._entries[entry.entry_id] = entry

        def async_entries(self, domain: str | None = None) -> list[Any]:
            if domain is None:
                return list(self._entries.values())
            return [e for e in self._entries.values() if e.domain == domain]

        def async_get_entry(self, entry_id: str) -> Any | None:
            return self._entries.get(entry_id)

        async def async_forward_entry_setups(
            self, entry: Any, platforms: Iterable[Any]
        ) -> None:
            return None

        async def async_unload_platforms(
            self, entry: Any, platforms: Iterable[Any]
        ) -> bool:
            return True

        async def async_reload(self, entry_id: str) -> bool:
            return True

    class _FakeBus:
        def __init__(self) -> None:
            self._listeners: dict[str, list[Callable[[Event], None]]] = {}

        def async_listen(
            self, event_type: str, listener: Callable[[Event], None]
        ) -> Callable[[], None]:
            self._listeners.setdefault(event_type, []).append(listener)
            return lambda: self._listeners[event_type].remove(listener)

        def async_fire(self, event_type: str, event_data: dict[str, Any] | None = None) -> None:
            event = Event(event_type=event_type, data=dict(event_data or {}))
            for listener in list(self._listeners.get(event_type, [])):
                listener(event)

    class HomeAssistant:
        def __init__(self) -> None:
            self.data: dict[str, Any] = {}
            self.services = _FakeServiceRegistry()
            self.config_entries = _FakeConfigEntriesManager()
            self.bus = _FakeBus()
            self._dispatcher_listeners: dict[str, list[Callable[..., Any]]] = {}
            self._issues: dict[tuple[str, str], dict[str, Any]] = {}
            self._session: aiohttp.ClientSession | None = None

        async def async_add_executor_job(
            self, target: Callable[..., T], *args: Any
        ) -> T:
            return target(*args)

        def async_create_task(self, coro: Any) -> asyncio.Task[Any]:
            return asyncio.create_task(coro)

    def callback(func: T) -> T:
        return func

    ha_core.HomeAssistant = HomeAssistant
    ha_core.ServiceCall = ServiceCall
    ha_core.ServiceResponse = dict[str, Any] | None
    ha_core.SupportsResponse = SupportsResponse
    ha_core.Event = Event
    ha_core.callback = callback

    # homeassistant.config_entries
    ha_ce = _make_module("homeassistant.config_entries")
    ha_ce.SOURCE_USER = "user"
    ha_ce.SOURCE_REAUTH = "reauth"
    ha_ce.SOURCE_RECONFIGURE = "reconfigure"
    ha_ce.SOURCE_ZEROCONF = "zeroconf"
    ha_ce.SOURCE_DHCP = "dhcp"
    ha_ce.ConfigFlowResult = dict[str, Any]

    class ConfigEntryState(Enum):
        LOADED = "loaded"
        NOT_LOADED = "not_loaded"
        SETUP_IN_PROGRESS = "setup_in_progress"
        SETUP_RETRY = "setup_retry"
        SETUP_ERROR = "setup_error"
        MIGRATION_ERROR = "migration_error"
        FAILED_UNLOAD = "failed_unload"

    ha_ce.ConfigEntryState = ConfigEntryState

    class ConfigEntry(Generic[T]):
        def __init__(
            self,
            *,
            entry_id: str = "test_entry",
            domain: str = "urbanears_speaker",
            title: str = "Living Room Baggen",
            data: dict[str, Any] | None = None,
            options: dict[str, Any] | None = None,
            unique_id: str | None = "02:00:00:11:22:33",
            source: str = "user",
            version: int = 1,
            minor_version: int = 1,
            state: ConfigEntryState = ConfigEntryState.LOADED,
        ) -> None:
            self.entry_id = entry_id
            self.domain = domain
            self.title = title
            self.data = dict(data or {})
            self.options = dict(options or {})
            self.unique_id = unique_id
            self.source = source
            self.version = version
            self.minor_version = minor_version
            self.state = state
            self.runtime_data: T = None  # type: ignore[assignment]
            self._on_unload: list[Callable[[], Any]] = []

        def async_on_unload(self, func: Callable[[], Any]) -> Callable[[], Any]:
            self._on_unload.append(func)
            return func

        def add_update_listener(self, listener: Callable[..., Any]) -> Callable[[], None]:
            return lambda: None

    class ConfigFlow:
        VERSION = 1
        MINOR_VERSION = 1
        hass: Any = None
        context: dict[str, Any]

        def __init_subclass__(cls, domain: str | None = None, **kwargs: Any) -> None:
            super().__init_subclass__(**kwargs)
            cls.domain = domain

        def __init__(self) -> None:
            self.context = {}
            self._unique_id: str | None = None

        async def async_set_unique_id(
            self, unique_id: str | None = None, *, raise_on_progress: bool = True
        ) -> None:
            self._unique_id = unique_id

        def _abort_if_unique_id_configured(
            self, updates: dict[str, Any] | None = None, reload_on_update: bool = True
        ) -> None:
            return None

        def _async_current_entries(self, include_ignore: bool | None = None) -> list[Any]:
            return self.hass.config_entries.async_entries(self.domain) if self.hass else []

        def async_show_form(
            self,
            *,
            step_id: str,
            data_schema: Any = None,
            errors: dict[str, str] | None = None,
            description_placeholders: dict[str, str] | None = None,
        ) -> dict[str, Any]:
            return {
                "type": "form",
                "step_id": step_id,
                "data_schema": data_schema,
                "errors": errors or {},
                "description_placeholders": description_placeholders or {},
            }

        def async_create_entry(
            self, *, title: str, data: dict[str, Any], options: dict[str, Any] | None = None
        ) -> dict[str, Any]:
            return {
                "type": "create_entry",
                "title": title,
                "data": data,
                "options": options or {},
            }

        def async_abort(
            self, *, reason: str, description_placeholders: dict[str, str] | None = None
        ) -> dict[str, Any]:
            return {
                "type": "abort",
                "reason": reason,
                "description_placeholders": description_placeholders or {},
            }

        def async_update_reload_and_abort(
            self,
            entry: Any,
            *,
            data: dict[str, Any] | None = None,
            data_updates: dict[str, Any] | None = None,
            reason: str = "reconfigure_successful",
        ) -> dict[str, Any]:
            if data is not None:
                entry.data = dict(data)
            if data_updates:
                entry.data.update(data_updates)
            return {"type": "abort", "reason": reason}

    class OptionsFlow:
        def __init__(self, config_entry: Any = None) -> None:
            self._config_entry = config_entry

        @property
        def config_entry(self) -> Any:
            return self._config_entry

        def async_show_form(
            self, *, step_id: str, data_schema: Any = None, errors: dict[str, str] | None = None
        ) -> dict[str, Any]:
            return {
                "type": "form",
                "step_id": step_id,
                "data_schema": data_schema,
                "errors": errors or {},
            }

        def async_create_entry(
            self, *, title: str = "", data: dict[str, Any]
        ) -> dict[str, Any]:
            return {"type": "create_entry", "title": title, "data": data}

    class OptionsFlowWithReload(OptionsFlow):
        pass

    ha_ce.ConfigEntry = ConfigEntry
    ha_ce.ConfigFlow = ConfigFlow
    ha_ce.OptionsFlow = OptionsFlow
    ha_ce.OptionsFlowWithReload = OptionsFlowWithReload

    # homeassistant.util & dt
    _make_module("homeassistant.util", is_pkg=True)
    ha_dt = _make_module("homeassistant.util.dt")
    ha_dt.utcnow = lambda: datetime.now(UTC)

    # homeassistant.helpers
    _make_module("homeassistant.helpers", is_pkg=True)

    # homeassistant.helpers.device_registry
    ha_dr = _make_module("homeassistant.helpers.device_registry")
    ha_dr.CONNECTION_NETWORK_MAC = "mac"

    class DeviceInfo(dict):
        pass

    def format_mac(mac: str) -> str:
        cleaned = mac.replace("-", ":").lower()
        return cleaned

    ha_dr.DeviceInfo = DeviceInfo
    ha_dr.format_mac = format_mac
    ha_dr.async_get = lambda hass: types.SimpleNamespace(devices={})

    # homeassistant.helpers.entity
    ha_entity = _make_module("homeassistant.helpers.entity")

    @dataclass(frozen=True, kw_only=True)
    class EntityDescription:
        key: str
        device_class: Any = None
        entity_category: Any = None
        entity_registry_enabled_default: bool = True
        entity_registry_visible_default: bool = True
        force_update: bool = False
        icon: str | None = None
        has_entity_name: bool = False
        name: str | None = None
        translation_key: str | None = None
        unit_of_measurement: str | None = None

    class Entity:
        _attr_unique_id: str | None = None
        _attr_name: str | None = None
        _attr_translation_key: str | None = None
        _attr_has_entity_name: bool = False
        _attr_device_info: DeviceInfo | None = None
        _attr_entity_category: Any = None
        _attr_entity_registry_enabled_default: bool = True
        _attr_icon: str | None = None
        _attr_available: bool = True
        _attr_should_poll: bool = True
        _attr_extra_state_attributes: dict[str, Any] | None = None
        entity_id: str | None = None
        hass: Any = None
        platform: Any = None

        @property
        def unique_id(self) -> str | None:
            return self._attr_unique_id

        @property
        def name(self) -> str | None:
            return self._attr_name

        @property
        def translation_key(self) -> str | None:
            return self._attr_translation_key

        @property
        def has_entity_name(self) -> bool:
            return self._attr_has_entity_name

        @property
        def device_info(self) -> DeviceInfo | None:
            return self._attr_device_info

        @property
        def entity_category(self) -> Any:
            return self._attr_entity_category

        @property
        def icon(self) -> str | None:
            return self._attr_icon

        @property
        def available(self) -> bool:
            return self._attr_available

        @property
        def extra_state_attributes(self) -> dict[str, Any] | None:
            return self._attr_extra_state_attributes

        async def async_added_to_hass(self) -> None:
            return None

        async def async_will_remove_from_hass(self) -> None:
            return None

        def async_on_remove(self, func: Callable[[], Any]) -> None:
            return None

        def async_write_ha_state(self) -> None:
            return None

    ha_entity.Entity = Entity
    ha_entity.EntityDescription = EntityDescription
    ha_entity.DeviceInfo = DeviceInfo

    # homeassistant.helpers.entity_platform
    ha_ep = _make_module("homeassistant.helpers.entity_platform")
    ha_ep.AddEntitiesCallback = Callable[[Iterable[Any], bool], None]
    ha_ep.AddConfigEntryEntitiesCallback = Callable[[Iterable[Any], bool], None]
    ha_ep.async_get_current_platform = lambda: types.SimpleNamespace(
        async_register_entity_service=lambda *a, **kw: None
    )

    # homeassistant.helpers.entity_registry
    ha_er = _make_module("homeassistant.helpers.entity_registry")
    ha_er.async_get = lambda hass: types.SimpleNamespace(entities={})

    # homeassistant.helpers.dispatcher
    ha_disp = _make_module("homeassistant.helpers.dispatcher")

    def async_dispatcher_connect(
        hass: Any, signal: str, target: Callable[..., Any]
    ) -> Callable[[], None]:
        listeners = hass._dispatcher_listeners.setdefault(signal, [])
        listeners.append(target)

        def _unsub() -> None:
            if target in listeners:
                listeners.remove(target)

        return _unsub

    def async_dispatcher_send(hass: Any, signal: str, *args: Any) -> None:
        for target in list(hass._dispatcher_listeners.get(signal, [])):
            res = target(*args)
            if asyncio.iscoroutine(res):
                asyncio.create_task(res)

    ha_disp.async_dispatcher_connect = async_dispatcher_connect
    ha_disp.async_dispatcher_send = async_dispatcher_send

    # homeassistant.helpers.issue_registry
    ha_ir = _make_module("homeassistant.helpers.issue_registry")

    class IssueSeverity(StrEnum):
        WARNING = "warning"
        ERROR = "error"
        CRITICAL = "critical"

    def async_create_issue(
        hass: Any, domain: str, issue_id: str, **kwargs: Any
    ) -> None:
        hass._issues[(domain, issue_id)] = {"domain": domain, "issue_id": issue_id, **kwargs}

    def async_delete_issue(hass: Any, domain: str, issue_id: str) -> None:
        hass._issues.pop((domain, issue_id), None)

    ha_ir.IssueSeverity = IssueSeverity
    ha_ir.async_create_issue = async_create_issue
    ha_ir.async_delete_issue = async_delete_issue

    # homeassistant.helpers.update_coordinator
    ha_uc = _make_module("homeassistant.helpers.update_coordinator")

    class UpdateFailed(Exception):
        pass

    class DataUpdateCoordinator(Generic[T]):
        def __init__(
            self,
            hass: Any,
            logger: Any,
            *,
            config_entry: Any = None,
            name: str = "",
            update_interval: Any = None,
            always_update: bool = True,
        ) -> None:
            self.hass = hass
            self.logger = logger
            self.config_entry = config_entry
            self.name = name
            self.update_interval = update_interval
            self.always_update = always_update
            self.data: T = None  # type: ignore[assignment]
            self.last_update_success: bool = True
            self._listeners: list[Callable[[], None]] = []

        async def _async_setup(self) -> None:
            return None

        async def _async_update_data(self) -> T:
            raise NotImplementedError

        async def async_config_entry_first_refresh(self) -> None:
            try:
                await self._async_setup()
                self.data = await self._async_update_data()
                self.last_update_success = True
            except UpdateFailed as err:
                self.last_update_success = False
                raise ConfigEntryNotReady(str(err)) from err

        async def async_refresh(self) -> None:
            try:
                self.data = await self._async_update_data()
                self.last_update_success = True
            except UpdateFailed:
                self.last_update_success = False
            self.async_update_listeners()

        async def async_request_refresh(self) -> None:
            await self.async_refresh()

        def async_add_listener(
            self, update_callback: Callable[[], None], context: Any = None
        ) -> Callable[[], None]:
            self._listeners.append(update_callback)
            return lambda: (
                self._listeners.remove(update_callback)
                if update_callback in self._listeners
                else None
            )

        def async_update_listeners(self) -> None:
            for listener in list(self._listeners):
                listener()

    class CoordinatorEntity(Entity, Generic[T]):
        _attr_should_poll = False

        def __init__(self, coordinator: T, context: Any = None) -> None:
            self.coordinator: T = coordinator
            self.coordinator_context = context

        @property
        def available(self) -> bool:
            return bool(getattr(self.coordinator, "last_update_success", True))

        def _handle_coordinator_update(self) -> None:
            self.async_write_ha_state()

    ha_uc.UpdateFailed = UpdateFailed
    ha_uc.DataUpdateCoordinator = DataUpdateCoordinator
    ha_uc.CoordinatorEntity = CoordinatorEntity

    # homeassistant.helpers.aiohttp_client
    ha_http = _make_module("homeassistant.helpers.aiohttp_client")
    ha_http.async_get_clientsession = lambda hass: getattr(hass, "_session", None)

    # homeassistant.helpers.config_validation
    ha_cv = _make_module("homeassistant.helpers.config_validation")
    ha_cv.string = str
    ha_cv.boolean = bool
    ha_cv.positive_int = int
    ha_cv.entity_id = str
    ha_cv.entity_ids = lambda val: [val] if isinstance(val, str) else list(val)
    ha_cv.config_entry_only_config_schema = lambda domain: (lambda cfg: cfg)

    def _make_entity_service_schema(
        schema: dict[Any, Any], *, extra: Any = None
    ) -> Any:
        try:
            import voluptuous as vol

            base: dict[Any, Any] = {
                vol.Optional("entity_id"): ha_cv.entity_ids,
                vol.Optional("device_id"): ha_cv.entity_ids,
                vol.Optional("area_id"): ha_cv.entity_ids,
                **schema,
            }
            return vol.Schema(base, extra=vol.ALLOW_EXTRA if extra is None else extra)
        except ImportError:
            return schema

    ha_cv.make_entity_service_schema = _make_entity_service_schema

    # homeassistant.helpers.service
    ha_svc = _make_module("homeassistant.helpers.service")

    async def _async_extract_entity_ids(
        hass: Any, call: Any, expand_group: bool = True
    ) -> set[str]:
        raw = call.data.get("entity_id")
        if raw is None:
            return set()
        if isinstance(raw, str):
            return {raw}
        return set(raw)

    ha_svc.async_extract_entity_ids = _async_extract_entity_ids

    # homeassistant.helpers.selector
    ha_sel_mod = _make_module("homeassistant.helpers.selector")

    class SelectSelectorMode(StrEnum):
        LIST = "list"
        DROPDOWN = "dropdown"

    class TextSelectorType(StrEnum):
        TEXT = "text"
        PASSWORD = "password"
        URL = "url"
        EMAIL = "email"
        SEARCH = "search"

    SelectOptionDict = dict[str, Any]

    @dataclass
    class SelectSelectorConfig:
        options: list[Any] = field(default_factory=list)
        mode: SelectSelectorMode = SelectSelectorMode.DROPDOWN
        custom_value: bool = False
        multiple: bool = False
        sort: bool = False
        translation_key: str | None = None

    class SelectSelector:
        def __init__(self, config: SelectSelectorConfig | None = None) -> None:
            self.config = config or SelectSelectorConfig()

        def __call__(self, value: Any) -> Any:
            return value

    @dataclass
    class TextSelectorConfig:
        type: TextSelectorType = TextSelectorType.TEXT
        multiline: bool = False
        prefix: str | None = None
        suffix: str | None = None
        autocomplete: str | None = None

    class TextSelector:
        def __init__(self, config: TextSelectorConfig | None = None) -> None:
            self.config = config or TextSelectorConfig()

        def __call__(self, value: Any) -> Any:
            return value

    ha_sel_mod.SelectOptionDict = SelectOptionDict
    ha_sel_mod.SelectSelector = SelectSelector
    ha_sel_mod.SelectSelectorConfig = SelectSelectorConfig
    ha_sel_mod.SelectSelectorMode = SelectSelectorMode
    ha_sel_mod.TextSelector = TextSelector
    ha_sel_mod.TextSelectorConfig = TextSelectorConfig
    ha_sel_mod.TextSelectorType = TextSelectorType

    # homeassistant.helpers.typing
    ha_typing = _make_module("homeassistant.helpers.typing")
    ha_typing.ConfigType = dict[str, Any]

    # homeassistant.helpers.service_info.{zeroconf, dhcp}
    _make_module("homeassistant.helpers.service_info", is_pkg=True)
    ha_zc_info = _make_module("homeassistant.helpers.service_info.zeroconf")

    @dataclass
    class ZeroconfServiceInfo:
        host: str = ""
        port: int | None = None
        hostname: str = ""
        type: str = ""
        name: str = ""
        properties: dict[str, Any] = field(default_factory=dict)

    ha_zc_info.ZeroconfServiceInfo = ZeroconfServiceInfo

    ha_dhcp_info = _make_module("homeassistant.helpers.service_info.dhcp")

    @dataclass
    class DhcpServiceInfo:
        ip: str = ""
        hostname: str = ""
        macaddress: str = ""

    ha_dhcp_info.DhcpServiceInfo = DhcpServiceInfo

    # homeassistant.components
    _make_module("homeassistant.components", is_pkg=True)

    # homeassistant.components.media_player
    ha_mp = _make_module("homeassistant.components.media_player", is_pkg=True)

    class MediaPlayerState(StrEnum):
        OFF = "off"
        ON = "on"
        IDLE = "idle"
        PLAYING = "playing"
        PAUSED = "paused"
        STANDBY = "standby"
        BUFFERING = "buffering"

    class MediaPlayerDeviceClass(StrEnum):
        TV = "tv"
        SPEAKER = "speaker"
        RECEIVER = "receiver"

    class MediaPlayerEntityFeature(IntFlag):
        PAUSE = 1
        SEEK = 2
        VOLUME_SET = 4
        VOLUME_MUTE = 8
        PREVIOUS_TRACK = 16
        NEXT_TRACK = 32
        TURN_ON = 128
        TURN_OFF = 256
        PLAY_MEDIA = 512
        VOLUME_STEP = 1024
        SELECT_SOURCE = 2048
        STOP = 4096
        CLEAR_PLAYLIST = 8192
        PLAY = 16384
        SHUFFLE_SET = 32768
        SELECT_SOUND_MODE = 65536
        BROWSE_MEDIA = 131072
        REPEAT_SET = 262144
        GROUPING = 524288
        MEDIA_ANNOUNCE = 1048576
        MEDIA_ENQUEUE = 2097152

    class MediaType(StrEnum):
        MUSIC = "music"
        CHANNEL = "channel"
        PLAYLIST = "playlist"
        PODCAST = "podcast"
        URL = "url"
        APP = "app"
        ALBUM = "album"
        ARTIST = "artist"
        TRACK = "track"

    class MediaClass(StrEnum):
        DIRECTORY = "directory"
        MUSIC = "music"
        CHANNEL = "channel"
        PLAYLIST = "playlist"
        PODCAST = "podcast"
        ALBUM = "album"
        ARTIST = "artist"
        TRACK = "track"
        URL = "url"
        APP = "app"

    class RepeatMode(StrEnum):
        ALL = "all"
        OFF = "off"
        ONE = "one"

    class BrowseError(HomeAssistantError):
        pass

    class SearchError(HomeAssistantError):
        pass

    @dataclass
    class BrowseMedia:
        media_class: Any
        media_content_id: str
        media_content_type: Any
        title: str
        can_play: bool
        can_expand: bool
        children: list[BrowseMedia] | None = None
        children_media_class: Any = None
        thumbnail: str | None = None
        not_shown: int = 0

        def as_dict(self) -> dict[str, Any]:
            return {
                "title": self.title,
                "media_class": str(self.media_class),
                "media_content_type": str(self.media_content_type),
                "media_content_id": self.media_content_id,
                "can_play": self.can_play,
                "can_expand": self.can_expand,
                "thumbnail": self.thumbnail,
                "children": [c.as_dict() for c in (self.children or [])],
            }

    @dataclass
    class SearchMediaQuery:
        search_query: str
        media_content_type: Any = None
        media_content_id: str | None = None
        media_filter_classes: Any = None

    @dataclass
    class SearchMedia:
        result: list[BrowseMedia]

    class MediaPlayerEntity(Entity):
        _attr_device_class: Any = None
        _attr_supported_features: MediaPlayerEntityFeature = MediaPlayerEntityFeature(0)
        _attr_state: MediaPlayerState | None = None
        _attr_volume_level: float | None = None
        _attr_is_volume_muted: bool | None = None
        _attr_source: str | None = None
        _attr_source_list: list[str] | None = None
        _attr_sound_mode: str | None = None
        _attr_sound_mode_list: list[str] | None = None
        _attr_media_title: str | None = None
        _attr_media_artist: str | None = None
        _attr_media_album_name: str | None = None
        _attr_media_image_url: str | None = None
        _attr_media_duration: int | None = None
        _attr_media_position: int | None = None
        _attr_media_position_updated_at: datetime | None = None
        _attr_media_content_type: Any = None
        _attr_shuffle: bool | None = None
        _attr_repeat: RepeatMode | None = None
        _attr_group_members: list[str] | None = None

        @property
        def supported_features(self) -> MediaPlayerEntityFeature:
            return self._attr_supported_features

        @property
        def state(self) -> MediaPlayerState | None:
            return self._attr_state

        @property
        def volume_level(self) -> float | None:
            return self._attr_volume_level

        @property
        def is_volume_muted(self) -> bool | None:
            return self._attr_is_volume_muted

        @property
        def source(self) -> str | None:
            return self._attr_source

        @property
        def source_list(self) -> list[str] | None:
            return self._attr_source_list

        @property
        def sound_mode(self) -> str | None:
            return self._attr_sound_mode

        @property
        def sound_mode_list(self) -> list[str] | None:
            return self._attr_sound_mode_list

    for attr_name, attr_val in (
        ("MediaPlayerEntity", MediaPlayerEntity),
        ("MediaPlayerEntityFeature", MediaPlayerEntityFeature),
        ("MediaPlayerState", MediaPlayerState),
        ("MediaPlayerDeviceClass", MediaPlayerDeviceClass),
        ("MediaType", MediaType),
        ("MediaClass", MediaClass),
        ("RepeatMode", RepeatMode),
        ("BrowseMedia", BrowseMedia),
        ("BrowseError", BrowseError),
        ("SearchMedia", SearchMedia),
        ("SearchMediaQuery", SearchMediaQuery),
        ("SearchError", SearchError),
    ):
        setattr(ha_mp, attr_name, attr_val)

    ha_mp_const = _make_module("homeassistant.components.media_player.const")
    ha_mp_const.MediaClass = MediaClass
    ha_mp_const.MediaType = MediaType
    ha_mp_const.MediaPlayerEntityFeature = MediaPlayerEntityFeature
    ha_mp_const.MediaPlayerState = MediaPlayerState
    ha_mp_const.RepeatMode = RepeatMode

    ha_mp_err = _make_module("homeassistant.components.media_player.errors")
    ha_mp_err.BrowseError = BrowseError
    ha_mp_err.SearchError = SearchError

    # homeassistant.components.number
    ha_num = _make_module("homeassistant.components.number")

    class NumberMode(StrEnum):
        AUTO = "auto"
        BOX = "box"
        SLIDER = "slider"

    class NumberDeviceClass(StrEnum):
        SIGNAL_STRENGTH = "signal_strength"

    @dataclass(frozen=True, kw_only=True)
    class NumberEntityDescription(EntityDescription):
        native_max_value: float | None = None
        native_min_value: float | None = None
        native_step: float | None = None
        native_unit_of_measurement: str | None = None
        mode: NumberMode = NumberMode.AUTO

    class NumberEntity(Entity):
        _attr_native_value: float | None = None
        _attr_native_min_value: float = 0.0
        _attr_native_max_value: float = 100.0
        _attr_native_step: float | None = None
        _attr_native_unit_of_measurement: str | None = None
        _attr_mode: NumberMode = NumberMode.AUTO

        @property
        def native_value(self) -> float | None:
            return self._attr_native_value

        @property
        def native_min_value(self) -> float:
            return self._attr_native_min_value

        @property
        def native_max_value(self) -> float:
            return self._attr_native_max_value

        @property
        def native_step(self) -> float | None:
            return self._attr_native_step

        @property
        def mode(self) -> NumberMode:
            return self._attr_mode

    ha_num.NumberEntity = NumberEntity
    ha_num.NumberEntityDescription = NumberEntityDescription
    ha_num.NumberMode = NumberMode
    ha_num.NumberDeviceClass = NumberDeviceClass

    # homeassistant.components.select
    ha_sel = _make_module("homeassistant.components.select")

    @dataclass(frozen=True, kw_only=True)
    class SelectEntityDescription(EntityDescription):
        options: list[str] | None = None

    class SelectEntity(Entity):
        _attr_options: list[str] = []
        _attr_current_option: str | None = None

        @property
        def options(self) -> list[str]:
            return self._attr_options

        @property
        def current_option(self) -> str | None:
            return self._attr_current_option

    ha_sel.SelectEntity = SelectEntity
    ha_sel.SelectEntityDescription = SelectEntityDescription

    # homeassistant.components.switch
    ha_sw = _make_module("homeassistant.components.switch")

    class SwitchDeviceClass(StrEnum):
        SWITCH = "switch"
        OUTLET = "outlet"

    @dataclass(frozen=True, kw_only=True)
    class SwitchEntityDescription(EntityDescription):
        pass

    class SwitchEntity(Entity):
        _attr_is_on: bool | None = None

        @property
        def is_on(self) -> bool | None:
            return self._attr_is_on

    ha_sw.SwitchEntity = SwitchEntity
    ha_sw.SwitchEntityDescription = SwitchEntityDescription
    ha_sw.SwitchDeviceClass = SwitchDeviceClass

    # homeassistant.components.button
    ha_btn = _make_module("homeassistant.components.button")

    class ButtonDeviceClass(StrEnum):
        IDENTIFY = "identify"
        RESTART = "restart"
        UPDATE = "update"

    @dataclass(frozen=True, kw_only=True)
    class ButtonEntityDescription(EntityDescription):
        pass

    class ButtonEntity(Entity):
        pass

    ha_btn.ButtonEntity = ButtonEntity
    ha_btn.ButtonEntityDescription = ButtonEntityDescription
    ha_btn.ButtonDeviceClass = ButtonDeviceClass

    # homeassistant.components.text
    ha_txt = _make_module("homeassistant.components.text")

    class TextMode(StrEnum):
        TEXT = "text"
        PASSWORD = "password"

    @dataclass(frozen=True, kw_only=True)
    class TextEntityDescription(EntityDescription):
        native_max: int = 255
        native_min: int = 0
        mode: TextMode = TextMode.TEXT
        pattern: str | None = None

    class TextEntity(Entity):
        _attr_native_value: str | None = None
        _attr_native_min: int = 0
        _attr_native_max: int = 255
        _attr_mode: TextMode = TextMode.TEXT
        _attr_pattern: str | None = None

        @property
        def native_value(self) -> str | None:
            return self._attr_native_value

    ha_txt.TextEntity = TextEntity
    ha_txt.TextEntityDescription = TextEntityDescription
    ha_txt.TextMode = TextMode

    # homeassistant.components.sensor
    ha_sen = _make_module("homeassistant.components.sensor")

    class SensorDeviceClass(StrEnum):
        SIGNAL_STRENGTH = "signal_strength"
        TIMESTAMP = "timestamp"
        ENUM = "enum"
        DURATION = "duration"

    class SensorStateClass(StrEnum):
        MEASUREMENT = "measurement"
        TOTAL = "total"
        TOTAL_INCREASING = "total_increasing"

    @dataclass(frozen=True, kw_only=True)
    class SensorEntityDescription(EntityDescription):
        native_unit_of_measurement: str | None = None
        state_class: SensorStateClass | None = None
        options: list[str] | None = None

    class SensorEntity(Entity):
        _attr_native_value: Any = None
        _attr_native_unit_of_measurement: str | None = None
        _attr_device_class: Any = None
        _attr_state_class: Any = None
        _attr_options: list[str] | None = None

        @property
        def native_value(self) -> Any:
            return self._attr_native_value

        @property
        def native_unit_of_measurement(self) -> str | None:
            return self._attr_native_unit_of_measurement

    ha_sen.SensorEntity = SensorEntity
    ha_sen.SensorEntityDescription = SensorEntityDescription
    ha_sen.SensorDeviceClass = SensorDeviceClass
    ha_sen.SensorStateClass = SensorStateClass

    # homeassistant.components.diagnostics
    ha_diag = _make_module("homeassistant.components.diagnostics")

    def async_redact_data(data: Any, to_redact: Iterable[str]) -> Any:
        redact_set = set(to_redact)
        if isinstance(data, dict):
            return {
                k: ("**REDACTED**" if k in redact_set else async_redact_data(v, redact_set))
                for k, v in data.items()
            }
        if isinstance(data, list):
            return [async_redact_data(item, redact_set) for item in data]
        return data

    ha_diag.async_redact_data = async_redact_data

    # homeassistant.helpers.service_info.ssdp + legacy homeassistant.components.ssdp
    ha_si_ssdp = _make_module("homeassistant.helpers.service_info.ssdp")

    @dataclass
    class SsdpServiceInfo:
        ssdp_location: str | None = None
        upnp: dict[str, Any] = field(default_factory=dict)
        ssdp_usn: str = ""
        ssdp_st: str = ""

    ha_si_ssdp.SsdpServiceInfo = SsdpServiceInfo

    # homeassistant.components.zeroconf, ssdp & dhcp (legacy import paths)
    ha_zc = _make_module("homeassistant.components.zeroconf")
    ha_zc.ZeroconfServiceInfo = ZeroconfServiceInfo
    ha_ssdp = _make_module("homeassistant.components.ssdp")
    ha_ssdp.SsdpServiceInfo = SsdpServiceInfo
    ha_dhcp = _make_module("homeassistant.components.dhcp")
    ha_dhcp.DhcpServiceInfo = DhcpServiceInfo


_install_ha_stubs()

from custom_components.urbanears_speaker.fsapi import UrbanearsApi  # noqa: E402
from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402


@pytest.fixture
def fake_speaker() -> FakeSpeaker:
    """Return a fresh fake Urbanears Baggen speaker."""
    return FakeSpeaker()


@pytest_asyncio.fixture
async def speaker_server(fake_speaker: FakeSpeaker) -> AsyncIterator[TestServer]:
    """Run the fake speaker on an ephemeral local HTTP TestServer."""
    server = TestServer(fake_speaker.create_app())
    await server.start_server()
    try:
        yield server
    finally:
        await server.close()


@pytest_asyncio.fixture
async def api(
    fake_speaker: FakeSpeaker,
    speaker_server: TestServer,
) -> AsyncIterator[UrbanearsApi]:
    """Return an UrbanearsApi client pointed at the local fake speaker server."""
    async with aiohttp.ClientSession() as session:
        yield UrbanearsApi(
            session,
            host="127.0.0.1",
            pin=fake_speaker.pin,
            port=speaker_server.port,
            cast_port=speaker_server.port,
            allow_loopback=True,
        )


@pytest.fixture
def hass() -> HomeAssistant:
    """Return a lightweight HomeAssistant instance for coordinator/entity tests."""
    return HomeAssistant()


@pytest.fixture
def config_entry(speaker_server: TestServer, fake_speaker: FakeSpeaker) -> ConfigEntry[Any]:
    """Return a ConfigEntry pointing at the fake speaker."""
    return ConfigEntry(
        entry_id="baggen_test_entry",
        domain="urbanears_speaker",
        title="Living Room Baggen",
        data={
            "host": "127.0.0.1",
            "port": speaker_server.port,
            "pin": fake_speaker.pin,
        },
        unique_id=fake_speaker.nodes["netRemote.sys.info.radioId"],
    )
