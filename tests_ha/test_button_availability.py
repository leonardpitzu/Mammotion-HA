"""Which buttons stay available while the cloud reports the mower offline."""

import pytest
from pymammotion.transport.base import TransportAvailability, TransportType
from user_command_support import make_cloud_report_coordinator

from custom_components.mammotion.button import (
    BUTTON_SENSORS,
    BUTTON_WAKE_UP,
    MammotionButtonSensorEntity,
)
from custom_components.mammotion.coordinator import MammotionReportUpdateCoordinator

_DEVICE_NAME = "Luba-VS1000001"


def _button(
    coordinator: MammotionReportUpdateCoordinator, key: str
) -> MammotionButtonSensorEntity:
    """Return the shipped button *key* over *coordinator*."""
    description = next(d for d in (*BUTTON_WAKE_UP, *BUTTON_SENSORS) if d.key == key)
    return MammotionButtonSensorEntity(coordinator, description)


@pytest.mark.regression
@pytest.mark.parametrize("key", ["wake_up", "refresh_status"])
def test_buttons_that_bring_a_mower_back_work_while_it_is_offline(key: str) -> None:
    """They went unavailable with the mower, the one time they are needed.

    The wake goes over HTTP and the refresh passes the cloud's offline flag, so
    neither needs the mower to be reachable first.
    """
    coordinator = make_cloud_report_coordinator(_DEVICE_NAME, reported_offline=True)

    assert _button(coordinator, key).available is True


def test_other_buttons_are_unavailable_while_the_mower_is_offline() -> None:
    """A map sync needs the mower to answer."""
    coordinator = make_cloud_report_coordinator(_DEVICE_NAME, reported_offline=True)

    assert _button(coordinator, "start_map_sync").available is False


@pytest.mark.parametrize("key", ["wake_up", "refresh_status"])
def test_no_button_is_available_without_any_connection(key: str) -> None:
    """With the cloud connection down as well, a press has nowhere to go."""
    coordinator = make_cloud_report_coordinator(_DEVICE_NAME, reported_offline=True)
    coordinator.manager.mower(_DEVICE_NAME).update_availability(
        TransportType.CLOUD_ALIYUN, TransportAvailability.DISCONNECTED
    )

    assert _button(coordinator, key).available is False
