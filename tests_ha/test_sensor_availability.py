"""Which sensors stay available while the cloud reports the mower offline."""

import pytest
from pymammotion.transport.base import TransportAvailability, TransportType
from user_command_support import make_cloud_report_coordinator

from custom_components.mammotion.coordinator import MammotionReportUpdateCoordinator
from custom_components.mammotion.sensor import (
    WORK_SENSOR_TYPES,
    MammotionWorkSensorEntity,
)

_DEVICE_NAME = "Luba-VS1000001"


def _sensor(
    coordinator: MammotionReportUpdateCoordinator, key: str
) -> MammotionWorkSensorEntity:
    """Return the shipped work sensor *key* over *coordinator*."""
    description = next(d for d in WORK_SENSOR_TYPES if d.key == key)
    return MammotionWorkSensorEntity(coordinator, description)


@pytest.mark.regression
def test_mqtt_status_stays_available_to_say_the_mower_is_offline() -> None:
    """The sensor went unavailable in exactly the state it exists to report.

    It shared the availability of the sensors that need the mower itself, so
    ``reported_offline`` could never be shown.
    """
    coordinator = make_cloud_report_coordinator(_DEVICE_NAME, reported_offline=True)

    sensor = _sensor(coordinator, "mqtt_status")

    assert sensor.available is True
    assert sensor.native_value == "reported_offline"


def test_other_work_sensors_are_unavailable_while_the_mower_is_offline() -> None:
    """Their values come from the mower, so nothing current backs them."""
    coordinator = make_cloud_report_coordinator(_DEVICE_NAME, reported_offline=True)

    assert _sensor(coordinator, "map_sync_status").available is False


def test_mqtt_status_is_unavailable_without_a_cloud_connection() -> None:
    """With the connection down, the last status the cloud gave is only history."""
    coordinator = make_cloud_report_coordinator(_DEVICE_NAME, reported_offline=True)
    handle = coordinator.manager.mower(_DEVICE_NAME)
    handle.update_availability(
        TransportType.CLOUD_ALIYUN, TransportAvailability.DISCONNECTED
    )

    assert _sensor(coordinator, "mqtt_status").available is False
