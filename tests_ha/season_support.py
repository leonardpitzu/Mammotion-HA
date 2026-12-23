"""A simulated mower over a simulated season, seen through a really set up entry.

The entry, its coordinators and every platform are the shipped ones, and so is the
library's ``DeviceHandle``: the mower talks to it in protobuf frames.  Doubles stand
in for the client (what goes out) and for the MQTT transport (what carries it).
Each ``start_home_assistant`` is a fresh client and handle, so whatever survives a
restart came from storage.
"""

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from cloud_login_support import make_cloud_client, make_cloud_entry
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from pymammotion.aliyun.exceptions import DeviceOfflineException
from pymammotion.data.model.device import Device, MowingDevice
from pymammotion.device.handle import DeviceHandle
from pymammotion.proto import (
    LubaMsg,
    MctlSys,
    MsgAttr,
    MsgCmdType,
    MsgDevice,
    ReportInfoData,
    RptDevStatus,
    RptWork,
)
from pymammotion.transport.base import TransportAvailability, TransportType
from pymammotion.utility.constant.device_constant import WorkMode
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from user_command_support import make_cloud_handle

import custom_components.mammotion as integration
from custom_components.mammotion import _create_ble_only_device
from custom_components.mammotion.const import DOMAIN

MOWER = "Luba-VS1000001"
_CLOUD = TransportType.CLOUD_ALIYUN
_CONTROLS = (
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SWITCH,
    Platform.TIME,
)


def report_frame(
    mode: WorkMode, *, battery: int, charging: bool = False, breakpoint_info: int = 0
) -> bytes:
    """Return the status report the mower sends in *mode*."""
    return bytes(
        LubaMsg(
            msgtype=MsgCmdType.EMBED_SYS,
            sender=MsgDevice.DEV_MAINCTL,
            rcver=MsgDevice.DEV_MOBILEAPP,
            msgattr=MsgAttr.REPORT,
            sys=MctlSys(
                toapp_report_data=ReportInfoData(
                    dev=RptDevStatus(
                        sys_status=mode,
                        charge_state=int(charging),
                        battery_val=battery,
                    ),
                    work=RptWork(bp_info=breakpoint_info),
                )
            ),
        )
    )


class Season:
    """One mower, its account entry, and the clock both live by."""

    def __init__(self, hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
        """Add the entry; nothing runs until ``start_home_assistant``."""
        self.hass = hass
        self.freezer = freezer
        self.entry: MockConfigEntry = make_cloud_entry(hass)
        #: The report the mower answers each command with; any other gets none.
        self.answers: Mapping[str, bytes] = {}
        #: Every command that reached the mower, oldest first.
        self.obeyed: list[str] = []
        self.client: MagicMock
        self.handle: DeviceHandle

    def new_client(self, **_kwargs: object) -> MagicMock:
        """Return the client of one Home Assistant run: signed in, the mower asleep."""
        handle = make_cloud_handle(MOWER, MowingDevice(), reported_offline=True)
        client = make_cloud_client(None)
        client.aliyun_device_list = [_create_ble_only_device(MOWER)]
        client.device_registry.all_devices = [handle]
        client.mower.side_effect = {MOWER: handle}.get
        client.get_device_by_name.side_effect = lambda _name: handle.snapshot.raw
        client.wait_for.side_effect = self._wait_for
        client.send_command_with_args.side_effect = self._deliver
        client.send_command_and_wait.side_effect = self._deliver
        client.refresh_status.side_effect = self._deliver
        self.client = client
        self.handle = handle
        return client

    async def _wait_for(
        self, _name: str, predicate: Callable[[Device], bool], **kwargs: Any
    ) -> Device:
        """Wait on the real handle, as the client does."""
        return await self.handle.wait_for(predicate, **kwargs)

    async def _deliver(
        self, _name: str, command: str = "refresh_status", *_args: object, **_: object
    ) -> None:
        """Carry one command to the mower, which a sleeping one never gets."""
        if self.handle.availability.mqtt_reported_offline:
            raise DeviceOfflineException(29003, "iot-1")
        self.obeyed.append(command)
        if (answer := self.answers.get(command)) is not None:
            await self.handle.on_raw_message(answer, _CLOUD)

    async def start_home_assistant(self) -> None:
        """Set the entry up and let its bring-up finish."""
        assert await self.hass.config_entries.async_setup(self.entry.entry_id)
        await self.settle()

    async def restart_home_assistant(self) -> None:
        """Unload the entry and set it up again from what was stored."""
        assert await self.hass.config_entries.async_unload(self.entry.entry_id)
        await self.start_home_assistant()

    async def settle(self) -> None:
        """Wait for everything under way, the background refreshes included."""
        await self.hass.async_block_till_done(wait_background_tasks=True)

    async def mower_reports(
        self,
        mode: WorkMode,
        *,
        battery: int,
        charging: bool = False,
        breakpoint_info: int = 0,
    ) -> None:
        """Deliver one status report the way a cloud frame arrives."""
        await self.handle.on_raw_message(
            report_frame(
                mode,
                battery=battery,
                charging=charging,
                breakpoint_info=breakpoint_info,
            ),
            _CLOUD,
        )
        await self.settle()

    async def cloud_loses_the_mower(self) -> None:
        """Have the cloud report the mower offline."""
        self.handle.update_availability(
            _CLOUD, TransportAvailability.CONNECTED, mqtt_reported_offline=True
        )
        await self.settle()

    async def time_passes(self, span: timedelta, *, steps: int = 1) -> None:
        """Move the clock on by *span* in *steps*, running the timers due at each."""
        for _ in range(steps):
            self.freezer.tick(span / steps)
            async_fire_time_changed(self.hass)
            await self.settle()

    def state(self, platform: str, key: str) -> State:
        """Return the state of the mower's *key* entity."""
        entity_id = er.async_get(self.hass).async_get_entity_id(
            platform, DOMAIN, f"{MOWER}_{key}"
        )
        assert entity_id, f"{platform} {key} is not registered"
        state = self.hass.states.get(entity_id)
        assert state, f"{entity_id} has no state"
        return state

    def mower(self) -> State:
        """Return the state of the lawn mower entity."""
        (state,) = self.hass.states.async_all(Platform.LAWN_MOWER)
        return state

    def values(self) -> dict[str, str]:
        """Return every state that only shows what the mower or the cloud reported."""
        return {
            state.entity_id: state.state
            for state in self.hass.states.async_all()
            if state.domain not in _CONTROLS
        }

    def usable_controls(self) -> set[str]:
        """Return the mower's controls that can be operated now."""
        return {
            state.entity_id
            for state in self.hass.states.async_all(_CONTROLS)
            if state.state != STATE_UNAVAILABLE
        }


@contextmanager
def simulated_season(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> Iterator[Season]:
    """Yield a season whose setups get its client, without the wait for a stable link."""
    season = Season(hass, freezer)
    with (
        patch.object(integration, "MammotionClient", side_effect=season.new_client),
        patch.object(
            integration, "_await_device_connection", AsyncMock(return_value=False)
        ),
    ):
        yield season
