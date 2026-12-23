"""A quiet mower keeps its last values, its controls for ``OFFLINE_GRACE``, and is asked for news.

Docked mowers sleep, and the cloud reports them offline for it, so going offline
alone says little about whether the last known state still holds.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import create_autospec

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.lawn_mower import LawnMowerActivity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from pymammotion.aliyun.exceptions import DeviceOfflineException
from pymammotion.data.model.device import MowingDevice
from pymammotion.device.handle import DeviceHandle
from pymammotion.transport.base import TransportAvailability, TransportType
from pymammotion.utility.constant.device_constant import WorkMode
from user_command_support import make_cloud_report_coordinator

from custom_components.mammotion.binary_sensor import (
    BINARY_SENSORS,
    MammotionBinarySensorEntity,
)
from custom_components.mammotion.config import MammotionConfigStore
from custom_components.mammotion.coordinator import (
    JOB_STATE_LIMIT,
    OFFLINE_GRACE,
    OFFLINE_PROBE_INTERVAL,
    MammotionReportUpdateCoordinator,
)
from custom_components.mammotion.device_tracker import MammotionTracker
from custom_components.mammotion.entity import MammotionBaseEntity
from custom_components.mammotion.event import MammotionNotificationEventEntity
from custom_components.mammotion.lawn_mower import MammotionLawnMowerEntity
from custom_components.mammotion.notifications import MowerNotifier
from custom_components.mammotion.sensor import (
    SENSOR_TYPES,
    WORK_SENSOR_TYPES,
    MammotionSensorEntity,
    MammotionWorkSensorEntity,
)
from custom_components.mammotion.update import MammotionUpdate, MammotionUpdateEntity

_DEVICE_NAME = "Luba-VS1000001"
_NOW = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
_MOMENT = timedelta(seconds=1)


@pytest.fixture(autouse=True)
def _frozen_now(freezer: FrozenDateTimeFactory) -> None:
    """Hold the clock still, so an age is exact."""
    freezer.move_to(_NOW)


def _offline_coordinator() -> MammotionReportUpdateCoordinator:
    """Return a coordinator whose mower the cloud reports offline."""
    return make_cloud_report_coordinator(_DEVICE_NAME, reported_offline=True)


@pytest.mark.parametrize(
    ("silent_for", "available"),
    [
        pytest.param(OFFLINE_GRACE - _MOMENT, True, id="within"),
        pytest.param(OFFLINE_GRACE, False, id="over"),
        pytest.param(-_MOMENT, False, id="in the future"),
    ],
)
def test_an_offline_mower_keeps_its_controls_for_the_grace_period(
    silent_for: timedelta, available: bool
) -> None:
    """The age counts from the stored contact, so a restart does not extend it.

    A contact in the future is a wrong clock, and must not hold the controls open.
    """
    coordinator = _offline_coordinator()
    coordinator._store.last_contact_at.return_value = _NOW - silent_for

    assert MammotionBaseEntity(coordinator, "any").available is available


def _value_entities(
    coordinator: MammotionReportUpdateCoordinator,
) -> list[MammotionBaseEntity]:
    """Return one shipped entity of every kind that only shows what the mower reported."""
    return [
        MammotionSensorEntity(coordinator, SENSOR_TYPES[0]),
        MammotionBinarySensorEntity(coordinator, BINARY_SENSORS[0]),
        MammotionTracker(coordinator),
        MammotionLawnMowerEntity(coordinator),
        MammotionUpdateEntity(coordinator, MammotionUpdate),
        MammotionNotificationEventEntity(
            coordinator, create_autospec(MowerNotifier, instance=True)
        ),
    ]


def test_the_last_values_of_an_offline_mower_never_expire() -> None:
    """A mower stored for the winter still shows its battery, position and map."""
    coordinator = _offline_coordinator()
    coordinator._store.last_contact_at.return_value = _NOW - timedelta(days=200)

    unavailable = [
        type(entity).__name__
        for entity in _value_entities(coordinator)
        if not entity.available
    ]

    assert unavailable == []


@pytest.mark.parametrize(
    ("mode", "charge_state", "silent_for", "expected"),
    [
        pytest.param(
            WorkMode.MODE_WORKING,
            0,
            JOB_STATE_LIMIT - _MOMENT,
            LawnMowerActivity.MOWING,
            id="mowing a moment ago",
        ),
        pytest.param(
            WorkMode.MODE_WORKING, 0, JOB_STATE_LIMIT, None, id="mowing long ago"
        ),
        pytest.param(
            WorkMode.MODE_RETURNING, 0, JOB_STATE_LIMIT, None, id="returning long ago"
        ),
        pytest.param(
            WorkMode.MODE_PAUSE, 0, JOB_STATE_LIMIT, None, id="paused long ago"
        ),
        pytest.param(
            WorkMode.MODE_MANUAL_MOWING, 0, JOB_STATE_LIMIT, None, id="driven long ago"
        ),
        pytest.param(
            WorkMode.MODE_READY,
            1,
            timedelta(days=200),
            LawnMowerActivity.DOCKED,
            id="docked for the winter",
        ),
    ],
)
def test_only_a_job_under_way_stops_being_believed(
    mode: WorkMode,
    charge_state: int,
    silent_for: timedelta,
    expected: LawnMowerActivity | None,
) -> None:
    """A mower lost mid-job would show as mowing until it is heard from again."""
    coordinator = _offline_coordinator()
    coordinator._store.last_contact_at.return_value = _NOW - silent_for
    coordinator.data.report_data.dev.sys_status = mode
    coordinator.data.report_data.dev.charge_state = charge_state

    assert MammotionLawnMowerEntity(coordinator).activity == expected


def test_a_reachable_mower_is_believed_however_quiet() -> None:
    """The connection stands, so the next report is on its way."""
    coordinator = make_cloud_report_coordinator(_DEVICE_NAME)
    coordinator._store.last_contact_at.return_value = _NOW - JOB_STATE_LIMIT
    coordinator.data.report_data.dev.sys_status = WorkMode.MODE_WORKING

    assert MammotionLawnMowerEntity(coordinator).activity == LawnMowerActivity.MOWING


@pytest.mark.parametrize(
    ("contact", "shown"),
    [
        pytest.param(
            _NOW - timedelta(days=60, seconds=5),
            datetime(2025, 11, 11, 11, 59, tzinfo=UTC),
            id="to the minute",
        ),
        pytest.param(_NOW + timedelta(days=60), None, id="in the future"),
    ],
)
def test_the_last_contact_is_shown_while_the_mower_is_offline(
    contact: datetime, shown: datetime | None
) -> None:
    """It dates every other value on the page, so it must not go blank with the mower."""
    coordinator = _offline_coordinator()
    coordinator._store.last_contact_at.return_value = contact
    description = next(d for d in WORK_SENSOR_TYPES if d.key == "last_contact")

    sensor = MammotionWorkSensorEntity(coordinator, description)

    assert sensor.available is True
    assert sensor.native_value == shown


def test_a_mower_never_heard_from_shows_no_values() -> None:
    """The model's defaults would read as an empty battery and zero totals."""
    coordinator = _offline_coordinator()
    coordinator._store.last_contact_at.return_value = None

    available = [
        type(entity).__name__
        for entity in _value_entities(coordinator)
        if entity.available
    ]

    assert available == []


def test_the_mqtt_status_is_not_a_last_value() -> None:
    """With the cloud connection down, nobody knows what the cloud would say now."""
    coordinator = _offline_coordinator()
    coordinator._store.last_contact_at.return_value = _NOW - OFFLINE_GRACE
    coordinator.manager.mower(_DEVICE_NAME).update_availability(
        TransportType.CLOUD_ALIYUN, TransportAvailability.DISCONNECTED
    )
    description = next(d for d in WORK_SENSOR_TYPES if d.key == "mqtt_status")

    assert MammotionWorkSensorEntity(coordinator, description).available is False


def test_contact_in_this_run_outranks_the_stored_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The store is only written now and then."""
    coordinator = _offline_coordinator()
    coordinator._store.last_contact_at.return_value = _NOW - OFFLINE_GRACE
    monkeypatch.setattr(DeviceHandle, "report_age", 60.0)

    assert coordinator.last_contact == _NOW - timedelta(seconds=60)


def test_saving_the_state_records_the_last_contact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What is stored is when the mower spoke, not when the save ran."""
    coordinator = _offline_coordinator()
    monkeypatch.setattr(DeviceHandle, "report_age", 60.0)

    coordinator.async_save_data(MowingDevice())

    coordinator._store.async_set_last_contact.assert_called_once_with(
        _DEVICE_NAME, _NOW - timedelta(seconds=60)
    )


def test_saving_the_state_of_a_silent_mower_records_no_contact() -> None:
    """A mower never heard from must not look recently seen."""
    coordinator = _offline_coordinator()

    coordinator.async_save_data(MowingDevice())

    coordinator._store.async_set_last_contact.assert_not_called()


async def test_a_stored_contact_survives_a_restart(
    hass: HomeAssistant, hass_storage: dict
) -> None:
    """It is written with the device state and read back."""
    store = MammotionConfigStore(hass, "entry1")
    await store.async_load_device_data()
    store.async_set_last_contact(_DEVICE_NAME, _NOW)
    await store.async_flush()

    reloaded = MammotionConfigStore(hass, "entry1")
    await reloaded.async_load_device_data()

    assert reloaded.last_contact_at(_DEVICE_NAME) == _NOW


async def test_a_removed_device_leaves_no_contact_behind(
    hass: HomeAssistant, hass_storage: dict
) -> None:
    """Nor does a coordinator still running until the reload bring it back."""
    store = MammotionConfigStore(hass, "entry1")
    await store.async_load_device_data()
    store.async_set_last_contact(_DEVICE_NAME, _NOW)

    await store.async_remove_device(_DEVICE_NAME)
    store.async_set_last_contact(_DEVICE_NAME, _NOW)

    assert store.last_contact_at(_DEVICE_NAME) is None
    assert hass_storage["mammotion.entry1"]["data"]["last_contacts"] == {}


async def test_an_offline_mower_is_asked_once_per_interval(
    freezer: FrozenDateTimeFactory,
) -> None:
    """The poll runs every few minutes; the request must not."""
    coordinator = _offline_coordinator()
    refresh = coordinator.manager.refresh_status

    await coordinator._async_probe_offline_mower()
    freezer.tick(OFFLINE_PROBE_INTERVAL - _MOMENT)
    await coordinator._async_probe_offline_mower()
    assert refresh.await_count == 1

    freezer.tick(_MOMENT)
    await coordinator._async_probe_offline_mower()
    assert refresh.await_count == 2


async def test_a_reachable_mower_is_not_probed() -> None:
    """The library polls it already."""
    coordinator = make_cloud_report_coordinator(_DEVICE_NAME)

    await coordinator._async_probe_offline_mower()

    coordinator.manager.refresh_status.assert_not_awaited()


async def test_nothing_is_asked_while_updates_are_off() -> None:
    """The updates switch promises silence."""
    coordinator = _offline_coordinator()
    coordinator.data.enabled = False

    await coordinator._async_probe_offline_mower()

    coordinator.manager.refresh_status.assert_not_awaited()


async def test_a_mower_that_is_still_offline_does_not_fail_the_poll() -> None:
    """That is the expected answer, not an error."""
    coordinator = _offline_coordinator()
    coordinator.manager.refresh_status.side_effect = DeviceOfflineException(
        "offline", "iot-id"
    )

    await coordinator._async_probe_offline_mower()

    coordinator.manager.refresh_status.assert_awaited_once()


async def test_a_dead_login_found_by_the_probe_still_asks_for_a_new_one() -> None:
    """Home Assistant starts the re-authentication from this exception."""
    coordinator = _offline_coordinator()
    coordinator.manager.refresh_status.side_effect = ConfigEntryAuthFailed

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_probe_offline_mower()
