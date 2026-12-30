"""Media browsing, search, and playback helpers for Urbanears Connected speakers."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
import time
from typing import Any
from urllib.parse import quote, unquote

from homeassistant.components.media_player import BrowseError, BrowseMedia, MediaClass
from homeassistant.exceptions import HomeAssistantError

from .const import MODE_RADIO, NODE_FRIENDLY_NAME, NODE_MODE, PRESET_SLOTS
from .coordinator import UrbanearsCoordinator
from .fsapi import FsApiError, NavItem

MEDIA_ID_ROOT = "root"
MEDIA_ID_PRESETS = "presets"
MEDIA_ID_RADIO = "radio"

PREFIX_PRESET = "preset:"
PREFIX_RADIO = "radio:"
PREFIX_RADIO_SEARCH = "radio_search:"
PREFIX_RADIO_PLAY = "radio_play:"
PREFIX_RADIO_SEARCH_PLAY = "radio_search_play:"

TYPE_ROOT = "root"
TYPE_PRESETS = "presets"
TYPE_PRESET = "preset"
TYPE_RADIO = "radio"
TYPE_RADIO_PLAY = "radio_play"
TYPE_RADIO_SEARCH_PLAY = "radio_search_play"
TYPE_STATION = "station"


def _safe_thumbnail(url: object) -> str | None:
    """Return an HTTP(S) artwork URL if valid, otherwise None."""
    if isinstance(url, str) and url.startswith(("http://", "https://")):
        return url
    return None


def _encode_path(path: list[int]) -> str:
    return "/".join(str(step) for step in path)


def _decode_path(raw: str) -> list[int]:
    if not raw:
        return []
    path: list[int] = []
    for part in raw.split("/"):
        try:
            path.append(int(part))
        except ValueError as err:
            raise BrowseError(f"Invalid radio folder path '{raw}'") from err
    return path


def _encode_radio_folder(path: list[int]) -> str:
    return f"{PREFIX_RADIO}{_encode_path(path)}" if path else MEDIA_ID_RADIO


def _encode_radio_search(path: list[int], query: str) -> str:
    return f"{PREFIX_RADIO_SEARCH}{_encode_path(path)}:{quote(query, safe='')}"


def _encode_radio_play(path: list[int], item_key: int) -> str:
    return f"{PREFIX_RADIO_PLAY}{_encode_path(path)}:{item_key}"


def _encode_radio_search_play(path: list[int], query: str, item_key: int) -> str:
    return (
        f"{PREFIX_RADIO_SEARCH_PLAY}{_encode_path(path)}"
        f":{quote(query, safe='')}:{item_key}"
    )


def _is_in_radio_mode(coordinator: UrbanearsCoordinator) -> bool:
    mode = coordinator.current_mode
    return coordinator.is_on and mode is not None and mode.id == MODE_RADIO


def _ensure_radio_mode_for_browse(coordinator: UrbanearsCoordinator) -> None:
    if not _is_in_radio_mode(coordinator):
        raise BrowseError(
            "Internet Radio browsing requires the speaker to be switched to the "
            "Internet Radio source first so active playback is not interrupted."
        )


def _preset_to_browse_media(slot_zero_based: int, preset: dict[str, object]) -> BrowseMedia:
    slot_display = slot_zero_based + 1
    name = str(preset.get("name") or f"Preset {slot_display}")
    return BrowseMedia(
        title=f"{slot_display}: {name}",
        media_class=MediaClass.CHANNEL,
        media_content_id=f"{PREFIX_PRESET}{slot_display}",
        media_content_type=TYPE_PRESET,
        can_play=True,
        can_expand=False,
        thumbnail=_safe_thumbnail(preset.get("artwork")),
    )


def _nav_items_to_children(
    items: list[NavItem],
    path: list[int],
    *,
    search_term: str | None = None,
) -> list[BrowseMedia]:
    children: list[BrowseMedia] = []
    for item in items:
        if item.is_folder:
            if search_term is not None:
                continue
            child_path = [*path, item.key]
            children.append(
                BrowseMedia(
                    title=item.name,
                    media_class=MediaClass.DIRECTORY,
                    media_content_id=_encode_radio_folder(child_path),
                    media_content_type=TYPE_RADIO,
                    can_play=False,
                    can_expand=True,
                    thumbnail=_safe_thumbnail(item.artwork),
                )
            )
        elif item.is_playable:
            if search_term is not None:
                media_id = _encode_radio_search_play(path, search_term, item.key)
                media_type = TYPE_RADIO_SEARCH_PLAY
            else:
                media_id = _encode_radio_play(path, item.key)
                media_type = TYPE_RADIO_PLAY
            children.append(
                BrowseMedia(
                    title=item.name,
                    media_class=MediaClass.CHANNEL,
                    media_content_id=media_id,
                    media_content_type=media_type,
                    can_play=True,
                    can_expand=False,
                    thumbnail=_safe_thumbnail(item.artwork),
                )
            )
    return children


async def async_browse_speaker_media(
    coordinator: UrbanearsCoordinator,
    media_content_type: str | None = None,
    media_content_id: str | None = None,
) -> BrowseMedia:
    """Browse presets and the Internet Radio directory on the speaker."""
    raw_id = (media_content_id or "").strip()
    if not raw_id and media_content_type == TYPE_PRESETS:
        content_id = MEDIA_ID_PRESETS
    else:
        content_id = raw_id or MEDIA_ID_ROOT

    if content_id == MEDIA_ID_ROOT:
        speaker_name = (
            coordinator.text_value(NODE_FRIENDLY_NAME) or coordinator.info.friendly_name
        )
        return BrowseMedia(
            title=speaker_name,
            media_class=MediaClass.DIRECTORY,
            media_content_id=MEDIA_ID_ROOT,
            media_content_type=TYPE_ROOT,
            can_play=False,
            can_expand=True,
            children=[
                BrowseMedia(
                    title="Presets",
                    media_class=MediaClass.PLAYLIST,
                    media_content_id=MEDIA_ID_PRESETS,
                    media_content_type=TYPE_PRESETS,
                    can_play=False,
                    can_expand=True,
                ),
                BrowseMedia(
                    title="Internet Radio",
                    media_class=MediaClass.DIRECTORY,
                    media_content_id=MEDIA_ID_RADIO,
                    media_content_type=TYPE_RADIO,
                    can_play=False,
                    can_expand=True,
                ),
            ],
        )

    if content_id == MEDIA_ID_PRESETS:
        children = [
            _preset_to_browse_media(slot, coordinator.presets[slot])
            for slot in sorted(coordinator.presets)
        ]
        return BrowseMedia(
            title="Presets",
            media_class=MediaClass.PLAYLIST,
            media_content_id=MEDIA_ID_PRESETS,
            media_content_type=TYPE_PRESETS,
            can_play=False,
            can_expand=True,
            children=children,
        )

    if content_id == MEDIA_ID_RADIO or content_id.startswith(
        (PREFIX_RADIO, PREFIX_RADIO_SEARCH)
    ):
        _ensure_radio_mode_for_browse(coordinator)

        search_term: str | None = None
        if content_id == MEDIA_ID_RADIO:
            path: list[int] = []
            title = "Internet Radio"
        elif content_id.startswith(PREFIX_RADIO):
            path = _decode_path(content_id.removeprefix(PREFIX_RADIO))
            title = "Internet Radio"
        else:
            payload = content_id.removeprefix(PREFIX_RADIO_SEARCH)
            if ":" not in payload:
                raise BrowseError(f"Malformed radio search id '{content_id}'")
            raw_path, encoded_query = payload.split(":", 1)
            path = _decode_path(raw_path)
            search_term = unquote(encoded_query).strip()
            if not search_term:
                raise BrowseError("Radio search term cannot be empty")
            title = f"Search: {search_term}"

        try:
            items = await coordinator.api.browse_radio(path, search_term=search_term)
        except FsApiError as err:
            raise BrowseError(f"Failed to browse Internet Radio: {err}") from err

        return BrowseMedia(
            title=title,
            media_class=MediaClass.DIRECTORY,
            media_content_id=content_id,
            media_content_type=TYPE_RADIO,
            can_play=False,
            can_expand=True,
            children=_nav_items_to_children(items, path, search_term=search_term),
        )

    raise BrowseError(f"Unknown media path '{content_id}'")


async def async_search_speaker_media(
    coordinator: UrbanearsCoordinator,
    query: str,
    *,
    media_content_type: Any = None,
    media_content_id: str | None = None,
    media_filter_classes: Iterable[Any] | None = None,
) -> list[BrowseMedia]:
    """Search stored presets and, when in Internet Radio mode, the radio directory."""
    cleaned = query.strip()
    if not cleaned:
        return []

    scope_type = (
        str(media_content_type).strip().casefold() if media_content_type else None
    )
    scope_id = (media_content_id or "").strip() or None
    scope_id_lower = scope_id.casefold() if scope_id is not None else None

    presets_only = (
        scope_id_lower == MEDIA_ID_PRESETS
        or (scope_id_lower is not None and scope_id_lower.startswith(PREFIX_PRESET))
        or scope_type in (TYPE_PRESETS, TYPE_PRESET, "favorite")
    )
    radio_only = (
        scope_id_lower == MEDIA_ID_RADIO
        or (
            scope_id_lower is not None
            and scope_id_lower.startswith((PREFIX_RADIO, PREFIX_RADIO_SEARCH))
        )
        or scope_type
        in (TYPE_RADIO, TYPE_STATION, TYPE_RADIO_PLAY, TYPE_RADIO_SEARCH_PLAY)
    )

    search_presets = not radio_only
    search_radio = not presets_only

    needle = cleaned.casefold()
    results: list[BrowseMedia] = []

    if search_presets:
        results.extend(
            _preset_to_browse_media(slot, coordinator.presets[slot])
            for slot in sorted(coordinator.presets)
            if needle in str(coordinator.presets[slot].get("name") or "").casefold()
        )

    if search_radio:
        if _is_in_radio_mode(coordinator):
            try:
                search_path, radio_items = await coordinator.api.search_radio_stations(
                    cleaned
                )
            except FsApiError as err:
                raise BrowseError(f"Internet Radio search failed: {err}") from err
            results.extend(
                _nav_items_to_children(radio_items, search_path, search_term=cleaned)
            )
        elif radio_only:
            _ensure_radio_mode_for_browse(coordinator)

    if media_filter_classes:
        allowed_classes = {str(cls).casefold() for cls in media_filter_classes}
        results = [
            item
            for item in results
            if str(item.media_class).casefold() in allowed_classes
        ]

    return results


def _strip_prefix_ci(value: str, prefix: str) -> str:
    if value.casefold().startswith(prefix.casefold()):
        return value[len(prefix) :]
    return value


def _parse_preset_slot(media_id: str) -> int:
    """Parse a 1-based preset slot ('1'..'7' or 'preset:1'..'preset:7') to 0-based."""
    raw = _strip_prefix_ci(media_id, PREFIX_PRESET).strip()
    try:
        slot = int(raw)
    except ValueError as err:
        raise HomeAssistantError(f"Invalid preset slot '{media_id}'") from err
    if not 1 <= slot <= PRESET_SLOTS:
        raise HomeAssistantError(
            f"Preset slot must be between 1 and {PRESET_SLOTS}, got {slot}"
        )
    return slot - 1


def _parse_path_and_key(raw_path: str, raw_key: str) -> tuple[list[int], int]:
    try:
        path = [int(step) for step in raw_path.split("/")] if raw_path else []
        item_key = int(raw_key)
    except ValueError as err:
        raise HomeAssistantError("Invalid radio item identifier") from err
    return path, item_key


async def _ensure_radio_ready(coordinator: UrbanearsCoordinator) -> None:
    """Wake the speaker and activate Internet Radio mode, polling until active."""
    radio_mode = coordinator.find_mode_by_id(MODE_RADIO)
    await coordinator.async_activate_mode(MODE_RADIO)
    if radio_mode is None:
        return
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        current = await coordinator.api.get_optional(NODE_MODE)
        if current == radio_mode.key:
            return
        await asyncio.sleep(0.25)


async def _async_play_radio_item_id(
    coordinator: UrbanearsCoordinator, media_id: str, target: str
) -> None:
    payload = _strip_prefix_ci(target, PREFIX_RADIO_PLAY)
    if ":" not in payload:
        raise HomeAssistantError(f"Malformed radio item '{media_id}'")
    raw_path, raw_key = payload.rsplit(":", 1)
    path, item_key = _parse_path_and_key(raw_path, raw_key)

    async def _play_browsed() -> None:
        await _ensure_radio_ready(coordinator)
        await coordinator.api.play_radio_item(path, item_key)

    await coordinator.async_run(_play_browsed)


async def _async_play_radio_search_item_id(
    coordinator: UrbanearsCoordinator, media_id: str, target: str
) -> None:
    payload = _strip_prefix_ci(target, PREFIX_RADIO_SEARCH_PLAY)
    if ":" not in payload:
        raise HomeAssistantError(f"Malformed radio search item '{media_id}'")
    raw_path, rest = payload.split(":", 1)
    if ":" not in rest:
        raise HomeAssistantError(f"Malformed radio search item '{media_id}'")
    encoded_query, raw_key = rest.rsplit(":", 1)
    path, item_key = _parse_path_and_key(raw_path, raw_key)
    search_term = unquote(encoded_query).strip()
    if not search_term:
        raise HomeAssistantError("Radio search term cannot be empty")

    async def _play_searched() -> None:
        await _ensure_radio_ready(coordinator)
        await coordinator.api.play_radio_item(
            path, item_key, search_term=search_term
        )

    await coordinator.async_run(_play_searched)


async def async_play_speaker_media(
    coordinator: UrbanearsCoordinator,
    media_type: str,
    media_id: str,
) -> None:
    """Play a preset, browsed radio station, or Internet Radio station by name."""
    kind = media_type.strip().casefold()
    target = media_id.strip()
    target_lower = target.casefold()

    if kind in (TYPE_PRESET, "favorite"):
        slot_zero_based = _parse_preset_slot(target)
        await coordinator.async_play_preset(slot_zero_based)
        return

    if kind == TYPE_RADIO_PLAY:
        await _async_play_radio_item_id(coordinator, media_id, target)
        return

    if kind == TYPE_RADIO_SEARCH_PLAY:
        await _async_play_radio_search_item_id(coordinator, media_id, target)
        return

    if kind in (TYPE_STATION, TYPE_RADIO, "channel", "music"):
        if kind == TYPE_RADIO and (
            target_lower == MEDIA_ID_RADIO or target_lower.startswith(PREFIX_RADIO)
        ):
            raise HomeAssistantError(f"Cannot play radio folder '{media_id}'")
        if not target:
            raise HomeAssistantError("Station name cannot be empty")

        async def _play_station_by_name() -> None:
            await _ensure_radio_ready(coordinator)
            search_path, items = await coordinator.api.search_radio_stations(target)
            match = next((item for item in items if item.is_playable), None)
            if match is None:
                raise HomeAssistantError(
                    f"No playable Internet Radio station found matching '{target}'"
                )
            await coordinator.api.play_radio_item(
                search_path, match.key, search_term=target
            )

        await coordinator.async_run(_play_station_by_name)
        return

    if target_lower.startswith(PREFIX_PRESET):
        slot_zero_based = _parse_preset_slot(target)
        await coordinator.async_play_preset(slot_zero_based)
        return

    if target_lower.startswith(PREFIX_RADIO_PLAY):
        await _async_play_radio_item_id(coordinator, media_id, target)
        return

    if target_lower.startswith(PREFIX_RADIO_SEARCH_PLAY):
        await _async_play_radio_search_item_id(coordinator, media_id, target)
        return

    raise HomeAssistantError(
        f"Unsupported media_content_type '{media_type}' for '{media_id}'"
    )
