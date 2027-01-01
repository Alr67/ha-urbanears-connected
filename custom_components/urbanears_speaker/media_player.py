"""Media player platform for Urbanears Connected speakers."""

from __future__ import annotations

from datetime import datetime
from enum import IntFlag
import logging
from typing import Any

from homeassistant.components.media_player import (
    BrowseMedia,
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    RepeatMode,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

try:
    from homeassistant.components.media_player import (
        SearchMedia,
        SearchMediaQuery,
    )
except ImportError:  # Home Assistant < 2025.6
    SearchMedia = None  # type: ignore[assignment, misc]
    SearchMediaQuery = None  # type: ignore[assignment, misc]

from .browse_media import (
    async_browse_speaker_media,
    async_play_speaker_media,
    async_search_speaker_media,
)
from .const import (
    NODE_MODE,
    NODE_RSSI,
    DOMAIN,
    GROUP_LEADER,
    GROUP_SOLO,
    NODE_GROUP_ID,
    NODE_MUTE,
    NODE_PLAY_ALBUM,
    NODE_PLAY_ARTIST,
    NODE_PLAY_CAPS,
    NODE_PLAY_CONTROL,
    NODE_PLAY_DURATION,
    NODE_PLAY_GRAPHIC,
    NODE_PLAY_NAME,
    NODE_PLAY_POSITION,
    NODE_PLAY_REPEAT,
    NODE_PLAY_SHUFFLE,
    NODE_PLAY_STATUS,
    NODE_PLAY_TEXT,
    NODE_POWER,
    NODE_VOLUME,
    SIGNAL_GROUP_CHANGED,
)
from .fsapi import FsValue
from .coordinator import UrbanearsConfigEntry, UrbanearsCoordinator
from .entity import UrbanearsEntity

PARALLEL_UPDATES = 1

_LOGGER = logging.getLogger(__name__)

# Frontier Silicon netRemote.play.control action codes
CONTROL_STOP = 0
CONTROL_PLAY = 1
CONTROL_PAUSE = 2
CONTROL_NEXT = 3
CONTROL_PREVIOUS = 4

# Frontier Silicon netRemote.play.status states
PLAY_STATUS_IDLE = 0
PLAY_STATUS_BUFFERING = 1
PLAY_STATUS_PLAYING = 2
PLAY_STATUS_PAUSED = 3
PLAY_STATUS_REBUFFERING = 4
PLAY_STATUS_ERROR = 5
PLAY_STATUS_STOPPED = 6
_ACTIVE_PLAY_STATUSES = (
    PLAY_STATUS_PLAYING,
    PLAY_STATUS_BUFFERING,
    PLAY_STATUS_REBUFFERING,
)
_HALTED_PLAY_STATUSES = (PLAY_STATUS_PAUSED, PLAY_STATUS_IDLE, PLAY_STATUS_STOPPED)

_SEARCH_MEDIA_FEATURE: MediaPlayerEntityFeature = getattr(
    MediaPlayerEntityFeature, "SEARCH_MEDIA", MediaPlayerEntityFeature(0)
)

_BASE_FEATURES: MediaPlayerEntityFeature = (
    MediaPlayerEntityFeature.TURN_ON
    | MediaPlayerEntityFeature.TURN_OFF
    | MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_STEP
    | MediaPlayerEntityFeature.VOLUME_MUTE
    | MediaPlayerEntityFeature.GROUPING
    | MediaPlayerEntityFeature.BROWSE_MEDIA
    | MediaPlayerEntityFeature.PLAY_MEDIA
    | _SEARCH_MEDIA_FEATURE
)


class PlayCaps(IntFlag):
    """Bitmask flags reported by Frontier Silicon netRemote.play.caps."""

    PAUSE = 1 << 0
    STOP = 1 << 1
    SKIP_NEXT = 1 << 2
    SKIP_PREVIOUS = 1 << 3
    FAST_FORWARD = 1 << 4
    REWIND = 1 << 5
    SHUFFLE = 1 << 6
    REPEAT = 1 << 7
    SEEK = 1 << 8
    APPLY_FEEDBACK = 1 << 9
    SCROBBLING = 1 << 10
    ADD_PRESET = 1 << 11
    THUMBS_UP = 1 << 12
    THUMBS_DOWN = 1 << 13
    SKIP_FORWARD = 1 << 14
    SKIP_BACKWARD = 1 << 15
    REPEAT_ONE = 1 << 16


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UrbanearsConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Urbanears Connected media player entity."""
    async_add_entities([UrbanearsMediaPlayer(entry.runtime_data)])


class UrbanearsMediaPlayer(UrbanearsEntity, MediaPlayerEntity):
    """Main media player entity representing an Urbanears Connected speaker."""

    _attr_name = None
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER

    def __init__(self, coordinator: UrbanearsCoordinator) -> None:
        super().__init__(coordinator, key=None)
        self._media_position: int | None = None
        self._media_position_updated_at: datetime | None = None
        self._last_play_state: MediaPlayerState | None = None
        self._sync_media_position()

    async def async_added_to_hass(self) -> None:
        """Subscribe to multiroom group state updates."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_GROUP_CHANGED,
                self._handle_group_changed,
            )
        )

    @callback
    def _handle_group_changed(self) -> None:
        """Refresh entity state when any speaker changes multiroom group membership."""
        self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Update tracked media position whenever fresh poll data arrives."""
        self._sync_media_position()
        super()._handle_coordinator_update()

    def _sync_media_position(self) -> None:
        current_state = self.state
        duration = self.media_duration
        pos_ms = self.coordinator.int_value(NODE_PLAY_POSITION)

        if (
            duration is None
            or pos_ms is None
            or pos_ms < 0
            or current_state
            not in (
                MediaPlayerState.PLAYING,
                MediaPlayerState.PAUSED,
                MediaPlayerState.BUFFERING,
            )
        ):
            self._media_position = None
            self._media_position_updated_at = None
            self._last_play_state = current_state
            return

        now = dt_util.utcnow()
        pos_sec = pos_ms // 1000
        state_changed = current_state != self._last_play_state

        if (
            self._media_position is None
            or self._media_position_updated_at is None
            or state_changed
        ):
            self._media_position = pos_sec
            self._media_position_updated_at = now
            self._last_play_state = current_state
            return

        if current_state == MediaPlayerState.PLAYING:
            elapsed = max(0.0, (now - self._media_position_updated_at).total_seconds())
            expected = self._media_position + elapsed
            if abs(pos_sec - expected) > 3:
                self._media_position = pos_sec
                self._media_position_updated_at = now
        elif abs(pos_sec - self._media_position) > 3:
            self._media_position = pos_sec
            self._media_position_updated_at = now

        self._last_play_state = current_state

    @property
    def _max_volume_step(self) -> int:
        return max(self.coordinator.info.volume_steps - 1, 1)

    @property
    def _play_caps(self) -> PlayCaps:
        raw = self.coordinator.int_value(NODE_PLAY_CAPS)
        if not raw or raw < 0:
            return PlayCaps(0)
        return PlayCaps(raw)

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        """Return supported features combining static capabilities and play.caps."""
        features = _BASE_FEATURES
        if self.source_list:
            features |= MediaPlayerEntityFeature.SELECT_SOURCE
        if self.coordinator.info.eq_presets:
            features |= MediaPlayerEntityFeature.SELECT_SOUND_MODE
        caps = self._play_caps
        if PlayCaps.PAUSE in caps:
            features |= MediaPlayerEntityFeature.PAUSE | MediaPlayerEntityFeature.PLAY
        if PlayCaps.STOP in caps:
            features |= MediaPlayerEntityFeature.STOP | MediaPlayerEntityFeature.PLAY
        if self.state == MediaPlayerState.PAUSED:
            features |= MediaPlayerEntityFeature.PLAY
        if PlayCaps.SKIP_NEXT in caps:
            features |= MediaPlayerEntityFeature.NEXT_TRACK
        if PlayCaps.SKIP_PREVIOUS in caps:
            features |= MediaPlayerEntityFeature.PREVIOUS_TRACK
        if PlayCaps.SEEK in caps:
            features |= MediaPlayerEntityFeature.SEEK
        if PlayCaps.SHUFFLE in caps:
            features |= MediaPlayerEntityFeature.SHUFFLE_SET
        if PlayCaps.REPEAT in caps or PlayCaps.REPEAT_ONE in caps:
            features |= MediaPlayerEntityFeature.REPEAT_SET
        return features

    @property
    def state(self) -> MediaPlayerState:
        """Return the current playback/power state."""
        if not self.coordinator.is_on:
            return MediaPlayerState.OFF

        play_status = self.coordinator.int_value(NODE_PLAY_STATUS)
        if play_status == PLAY_STATUS_PLAYING:
            return MediaPlayerState.PLAYING
        if play_status == PLAY_STATUS_PAUSED:
            return MediaPlayerState.PAUSED
        if play_status in (PLAY_STATUS_BUFFERING, PLAY_STATUS_REBUFFERING):
            return MediaPlayerState.BUFFERING
        if play_status in (
            PLAY_STATUS_IDLE,
            PLAY_STATUS_ERROR,
            PLAY_STATUS_STOPPED,
            None,
        ):
            return MediaPlayerState.IDLE
        return MediaPlayerState.IDLE

    @property
    def volume_level(self) -> float | None:
        """Return volume level in 0.0..1.0."""
        raw = self.coordinator.int_value(NODE_VOLUME)
        if raw is None:
            return None
        clamped = min(max(raw, 0), self._max_volume_step)
        return round(clamped / self._max_volume_step, 4)

    @property
    def volume_step(self) -> float:
        """Return the step size for one hardware volume tick."""
        return 1.0 / self._max_volume_step

    @property
    def is_volume_muted(self) -> bool | None:
        """Return True if volume is muted."""
        raw = self.coordinator.int_value(NODE_MUTE)
        return None if raw is None else bool(raw)

    @property
    def source(self) -> str | None:
        """Return the currently active source label."""
        if not self.coordinator.is_on:
            return None
        mode = self.coordinator.current_mode
        return mode.label if mode is not None else None

    @property
    def source_list(self) -> list[str]:
        """Return selectable input sources by friendly label."""
        return [mode.label for mode in self.coordinator.info.modes if mode.selectable]

    @property
    def sound_mode(self) -> str | None:
        """Return the active equalizer preset label."""
        preset = self.coordinator.current_eq_preset
        return preset.label if preset is not None else None

    @property
    def sound_mode_list(self) -> list[str]:
        """Return all available equalizer preset labels."""
        return [preset.label for preset in self.coordinator.info.eq_presets]

    @property
    def media_title(self) -> str | None:
        """Return the current track title or station name."""
        return self.coordinator.text_value(
            NODE_PLAY_NAME
        ) or self.coordinator.text_value(NODE_PLAY_TEXT)

    @property
    def media_artist(self) -> str | None:
        """Return the current artist or secondary station text."""
        artist = self.coordinator.text_value(NODE_PLAY_ARTIST)
        if artist:
            return artist
        name = self.coordinator.text_value(NODE_PLAY_NAME)
        text = self.coordinator.text_value(NODE_PLAY_TEXT)
        if name and text and text != name:
            return text
        return None

    @property
    def media_album_name(self) -> str | None:
        """Return the current album name."""
        return self.coordinator.text_value(NODE_PLAY_ALBUM)

    @property
    def media_image_url(self) -> str | None:
        """Return the current cover art or station logo URL."""
        url = self.coordinator.text_value(NODE_PLAY_GRAPHIC)
        if url and url.startswith(("http://", "https://")):
            return url
        return None

    @property
    def media_duration(self) -> int | None:
        """Return the duration of the current track in seconds."""
        dur_ms = self.coordinator.int_value(NODE_PLAY_DURATION)
        if dur_ms is None or dur_ms <= 0:
            return None
        return dur_ms // 1000

    @property
    def media_position(self) -> int | None:
        """Return the playback position of the current track in seconds."""
        return self._media_position

    @property
    def media_position_updated_at(self) -> datetime | None:
        """Return the UTC timestamp when media_position was last updated."""
        return self._media_position_updated_at

    @property
    def shuffle(self) -> bool | None:
        """Return True if shuffle is enabled."""
        raw = self.coordinator.int_value(NODE_PLAY_SHUFFLE)
        return None if raw is None else bool(raw)

    @property
    def repeat(self) -> RepeatMode | None:
        """Return the current repeat mode."""
        raw = self.coordinator.int_value(NODE_PLAY_REPEAT)
        if raw is None:
            return None
        if raw == 2:
            return RepeatMode.ONE
        if raw == 1:
            return RepeatMode.ALL
        return RepeatMode.OFF

    def _loaded_coordinators(self) -> list[UrbanearsCoordinator]:
        """Return all loaded Urbanears coordinators across config entries."""
        coordinators: list[UrbanearsCoordinator] = []
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if entry.state is not ConfigEntryState.LOADED:
                continue
            coord = getattr(entry, "runtime_data", None)
            if isinstance(coord, UrbanearsCoordinator):
                coordinators.append(coord)
        return coordinators

    def _entity_id_for_coordinator(self, coord: UrbanearsCoordinator) -> str | None:
        if coord is self.coordinator and self.entity_id:
            return self.entity_id
        registry = er.async_get(self.hass)
        return registry.async_get_entity_id("media_player", DOMAIN, coord.info.radio_id)

    def _same_group(self, other: UrbanearsCoordinator) -> bool:
        if other.group_role == GROUP_SOLO:
            return False
        my_gid = self.coordinator.group_id
        other_gid = other.group_id
        if my_gid or other_gid:
            return my_gid == other_gid
        return True

    @property
    def group_members(self) -> list[str] | None:
        """Return grouped speaker entity IDs with the group leader listed first."""
        if (
            not self.coordinator.last_update_success
            or self.coordinator.group_role == GROUP_SOLO
        ):
            return None

        leaders: list[str] = []
        members: list[str] = []
        for coord in self._loaded_coordinators():
            if not coord.last_update_success or not self._same_group(coord):
                continue
            ent_id = self._entity_id_for_coordinator(coord)
            if not ent_id:
                continue
            if coord.group_role == GROUP_LEADER:
                leaders.append(ent_id)
            else:
                members.append(ent_id)

        ordered = leaders + members
        if self.entity_id and self.entity_id not in ordered:
            if self.coordinator.group_role == GROUP_LEADER:
                ordered.insert(0, self.entity_id)
            else:
                ordered.append(self.entity_id)
        return ordered or None

    async def async_turn_on(self) -> None:
        """Wake the speaker from standby."""
        await self.coordinator.async_set(NODE_POWER, 1)

    async def async_turn_off(self) -> None:
        """Put the speaker into standby."""
        await self.coordinator.async_set(NODE_POWER, 0)

    async def async_set_volume_level(self, volume: float) -> None:
        """Set volume level (0.0..1.0)."""
        clamped = min(max(volume, 0.0), 1.0)
        step = round(clamped * self._max_volume_step)
        await self.coordinator.async_set(NODE_VOLUME, step)

    async def _get_current_volume_step(self) -> int:
        current = self.coordinator.int_value(NODE_VOLUME)
        if current is None:
            live = await self.coordinator.async_run(
                lambda: self.coordinator.api.get_optional(NODE_VOLUME),
                refresh=False,
            )
            if not isinstance(live, int):
                raise HomeAssistantError("Unable to read current speaker volume")
            current = live
        return current

    async def async_volume_up(self) -> None:
        """Increase volume by one hardware step."""
        current = await self._get_current_volume_step()
        await self.coordinator.async_set(
            NODE_VOLUME, min(current + 1, self._max_volume_step)
        )

    async def async_volume_down(self) -> None:
        """Decrease volume by one hardware step."""
        current = await self._get_current_volume_step()
        await self.coordinator.async_set(NODE_VOLUME, max(current - 1, 0))

    async def async_mute_volume(self, mute: bool) -> None:
        """Mute or unmute the speaker."""
        await self.coordinator.async_set(NODE_MUTE, 1 if mute else 0)

    async def async_select_source(self, source: str) -> None:
        """Wake the speaker and switch to the requested source."""
        mode = self.coordinator.find_mode_by_label(source)
        if mode is None or not mode.selectable:
            raise HomeAssistantError(f"Source '{source}' is not available")
        await self.coordinator.async_run(
            lambda: self.coordinator.async_activate_mode(mode.id)
        )

    async def async_select_sound_mode(self, sound_mode: str) -> None:
        """Select an equalizer preset."""
        await self.coordinator.async_set_eq_preset(sound_mode)

    async def _async_live_play_status(self) -> int | None:
        status = await self.coordinator.async_run(
            lambda: self.coordinator.api.get_optional(NODE_PLAY_STATUS),
            refresh=False,
        )
        return status if isinstance(status, int) else None

    # Firmware 1.3.26 treats play.control as a toggle on Internet Radio (both Play and
    # Stop flip playing <-> stopped), so only send a command when it changes something.

    async def async_media_play(self) -> None:
        """Send Play command unless already playing."""
        if await self._async_live_play_status() in _ACTIVE_PLAY_STATUSES:
            return
        await self.coordinator.async_set(NODE_PLAY_CONTROL, CONTROL_PLAY)

    async def async_media_pause(self) -> None:
        """Send Pause command unless nothing is playing."""
        if await self._async_live_play_status() in _HALTED_PLAY_STATUSES:
            return
        await self.coordinator.async_set(NODE_PLAY_CONTROL, CONTROL_PAUSE)

    async def async_media_stop(self) -> None:
        """Send Stop command unless already stopped."""
        if await self._async_live_play_status() in (PLAY_STATUS_IDLE, PLAY_STATUS_STOPPED):
            return
        await self.coordinator.async_set(NODE_PLAY_CONTROL, CONTROL_STOP)

    async def async_media_next_track(self) -> None:
        """Send Next Track command."""
        await self.coordinator.async_set(NODE_PLAY_CONTROL, CONTROL_NEXT)

    async def async_media_previous_track(self) -> None:
        """Send Previous Track command."""
        await self.coordinator.async_set(NODE_PLAY_CONTROL, CONTROL_PREVIOUS)

    async def async_media_seek(self, position: float) -> None:
        """Seek to a playback position in seconds."""
        position_ms = max(0, round(position * 1000))
        await self.coordinator.async_set(NODE_PLAY_POSITION, position_ms)

    async def async_set_shuffle(self, shuffle: bool) -> None:
        """Enable or disable shuffle."""
        await self.coordinator.async_set(NODE_PLAY_SHUFFLE, 1 if shuffle else 0)

    async def async_set_repeat(self, repeat: RepeatMode) -> None:
        """Set repeat mode."""
        if repeat == RepeatMode.ONE:
            value = 2
        elif repeat == RepeatMode.ALL:
            value = 1
        else:
            value = 0
        await self.coordinator.async_set(NODE_PLAY_REPEAT, value)

    @staticmethod
    async def _async_read_group_id(coord: UrbanearsCoordinator) -> str | None:
        raw = await coord.async_run(
            lambda: coord.api.get_optional(NODE_GROUP_ID),
            refresh=False,
        )
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
        return None

    async def async_join_players(self, group_members: list[str]) -> None:
        """Make this speaker the multiroom leader and join the requested speakers."""
        by_entity_id: dict[str, UrbanearsCoordinator] = {}
        for coord in self._loaded_coordinators():
            ent_id = self._entity_id_for_coordinator(coord)
            if ent_id:
                by_entity_id[ent_id] = coord

        targets: list[UrbanearsCoordinator] = []
        for member_id in group_members:
            if member_id == self.entity_id:
                continue
            target = by_entity_id.get(member_id)
            if target is None:
                raise HomeAssistantError(
                    f"Cannot group '{member_id}': speaker is not a loaded Urbanears device"
                )
            if target not in targets:
                targets.append(target)

        if not targets:
            return

        # The group keeps playing what the requested speaker plays, else what the
        # current group leader plays.
        carry_source: str | None = None
        own_mode = self.coordinator.current_mode
        if own_mode is not None and own_mode.selectable:
            carry_source = own_mode.id
        else:
            for coord in self._loaded_coordinators():
                mode = coord.current_mode
                if (
                    coord.group_role == GROUP_LEADER
                    and mode is not None
                    and mode.selectable
                    and self.coordinator.find_mode_by_id(mode.id) is not None
                ):
                    carry_source = mode.id
                    break

        # A speaker already playing keeps leading; otherwise the best Wi-Fi leads.
        leader = await self._async_pick_leader([self.coordinator, *targets])
        members = [c for c in (self.coordinator, *targets) if c is not leader]
        _LOGGER.debug(
            "Forming multiroom group led by %s with %s",
            leader.info.friendly_name,
            ", ".join(m.info.friendly_name for m in members),
        )

        # If the leader is not already the group leader, clear any existing group
        # first so it reliably becomes the leader (first to join leads).
        leader_role = await leader.async_run(leader.async_read_group_role, refresh=False)
        leader_group_id: str | None = None
        if leader_role == GROUP_LEADER:
            leader_group_id = await self._async_read_group_id(leader)
        else:
            for other in self._loaded_coordinators():
                if other is leader:
                    continue
                try:
                    other_role = await other.async_run(
                        other.async_read_group_role, refresh=False
                    )
                    if other_role is not None and other_role != GROUP_SOLO:
                        await other.async_run(lambda o=other: o.async_set_multi(False))
                except HomeAssistantError as err:
                    if other in members:
                        raise
                    _LOGGER.warning(
                        "Ignoring unreachable peer %s while forming multiroom group: %s",
                        other.info.friendly_name,
                        err,
                    )

        await leader.async_run(lambda: leader.async_lead_group(carry_source))
        for member in members:
            if leader_role == GROUP_LEADER:
                target_role = await member.async_run(
                    member.async_read_group_role, refresh=False
                )
                target_gid = await self._async_read_group_id(member)
                in_other_group = (
                    target_role is not None
                    and target_role != GROUP_SOLO
                    and (
                        target_role == GROUP_LEADER
                        or (
                            bool(leader_group_id or target_gid)
                            and target_gid != leader_group_id
                        )
                    )
                )
                if in_other_group:
                    await member.async_run(
                        lambda m=member: m.async_set_multi(False), refresh=False
                    )
            await member.async_run(lambda m=member: m.async_set_multi(True))

        for coord in (leader, *members):
            if coord is not self.coordinator:
                await coord.async_request_refresh()
        await self.coordinator.async_request_refresh()
        async_dispatcher_send(self.hass, SIGNAL_GROUP_CHANGED)

    @staticmethod
    async def _async_pick_leader(
        candidates: list[UrbanearsCoordinator],
    ) -> UrbanearsCoordinator:
        """Pick the multiroom leader.

        1. A speaker already playing its own source (Spotify, radio, AUX,
           Bluetooth) keeps leading: the stream, the Spotify session, a paired
           phone or a plugged-in cable belong to that speaker and cannot move.
        2. Otherwise the speaker with the strongest Wi-Fi leads, because the
           leader streams to every member.
        Ties keep the earlier candidate (the requested speaker). Speakers whose
        signal cannot be read rank last.
        """

        async def _read(coord: UrbanearsCoordinator, node: str) -> FsValue:
            try:
                return await coord.async_run(
                    lambda: coord.api.get_optional(node), refresh=False
                )
            except HomeAssistantError:
                return None

        best: UrbanearsCoordinator | None = None
        best_rank: tuple[int, int] = (-1, -1)
        for coord in candidates:
            mode_key = await _read(coord, NODE_MODE)
            own_source = any(
                mode.key == mode_key and mode.selectable for mode in coord.info.modes
            )
            playing = (
                own_source
                and await _read(coord, NODE_PLAY_STATUS) in _ACTIVE_PLAY_STATUSES
            )
            raw = await _read(coord, NODE_RSSI)
            signal = raw if isinstance(raw, int) else coord.int_value(NODE_RSSI)
            rank = (int(playing), signal if isinstance(signal, int) else -1)
            if best is None or rank > best_rank:
                best, best_rank = coord, rank
        assert best is not None
        return best

    async def async_unjoin_player(self) -> None:
        """Remove this speaker from its multiroom group (dissolving it if leader)."""
        role = await self.coordinator.async_run(
            self.coordinator.async_read_group_role, refresh=False
        )
        if role == GROUP_LEADER:
            my_gid = await self._async_read_group_id(self.coordinator)
            if my_gid is None:
                my_gid = self.coordinator.group_id
            for peer in self._loaded_coordinators():
                if peer is self.coordinator or not peer.last_update_success:
                    continue
                try:
                    peer_role = await peer.async_run(
                        peer.async_read_group_role, refresh=False
                    )
                    if peer_role is None or peer_role == GROUP_SOLO:
                        continue
                    peer_gid = await self._async_read_group_id(peer)
                    if peer_gid is None:
                        peer_gid = peer.group_id
                    if (my_gid or peer_gid) and my_gid != peer_gid:
                        continue
                    await peer.async_run(lambda p=peer: p.async_set_multi(False))
                except HomeAssistantError as err:
                    _LOGGER.warning(
                        "Ignoring unreachable peer %s while dissolving multiroom group: %s",
                        peer.info.friendly_name,
                        err,
                    )

        await self.coordinator.async_run(lambda: self.coordinator.async_set_multi(False))
        async_dispatcher_send(self.hass, SIGNAL_GROUP_CHANGED)

    async def async_browse_media(
        self,
        media_content_type: str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia:
        """Browse stored presets and the Internet Radio directory."""
        return await async_browse_speaker_media(
            self.coordinator, media_content_type, media_content_id
        )

    async def async_search_media(
        self,
        query: SearchMediaQuery,
    ) -> SearchMedia:
        """Search presets and Internet Radio stations."""
        if SearchMedia is None:
            raise HomeAssistantError(
                "Media search requires Home Assistant 2025.6 or newer"
            )
        results = await async_search_speaker_media(
            self.coordinator,
            query.search_query,
            media_content_type=getattr(query, "media_content_type", None),
            media_content_id=getattr(query, "media_content_id", None),
            media_filter_classes=getattr(query, "media_filter_classes", None),
        )
        return SearchMedia(result=results)

    async def async_play_media(
        self,
        media_type: str,
        media_id: str,
        **kwargs: Any,
    ) -> None:
        """Play a preset, browsed radio station, or station searched by name."""
        await async_play_speaker_media(self.coordinator, media_type, media_id)
