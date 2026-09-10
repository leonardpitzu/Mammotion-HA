"""A failed working-number command must not suppress the next identical request."""

from unittest.mock import AsyncMock, call

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from user_command_support import make_cloud_report_coordinator, without_state_machine

from custom_components.mammotion.number import (
    MammotionConfigNumberEntityDescription,
    MammotionWorkingNumberEntity,
)


def _number(hass: HomeAssistant, send: AsyncMock) -> MammotionWorkingNumberEntity:
    """Return a working number whose command is *send*."""
    description = MammotionConfigNumberEntityDescription(
        key="any", native_min_value=0.2, native_max_value=0.6, set_async_fn=send
    )
    coordinator = make_cloud_report_coordinator("Luba-VS1000001")
    return without_state_machine(
        MammotionWorkingNumberEntity(coordinator, description, None), hass
    )


@pytest.mark.regression
async def test_a_failed_value_can_be_set_again(hass: HomeAssistant) -> None:
    """The second try was dropped: the failed one had already claimed the value."""
    send = AsyncMock(side_effect=[HomeAssistantError, None])
    number = _number(hass, send)

    with pytest.raises(HomeAssistantError):
        await number.async_set_native_value(0.4)
    await number.async_set_native_value(0.4)

    assert send.await_args_list == [call(number.coordinator, 0.4)] * 2


async def test_a_value_already_set_is_not_sent_again(hass: HomeAssistant) -> None:
    """Only a failure re-opens it."""
    send = AsyncMock()
    number = _number(hass, send)

    await number.async_set_native_value(0.4)
    await number.async_set_native_value(0.4)

    send.assert_awaited_once()
