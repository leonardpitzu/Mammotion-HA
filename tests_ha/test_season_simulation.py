"""A mower's year as Home Assistant shows it: mowing, rain, lost contact, winter, spring.

Run against a new upstream or library version, these say whether the behaviour the
owner relies on is still there without a mower that is awake to try it on.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.lawn_mower import (
    DOMAIN as LAWN_MOWER_DOMAIN,
)
from homeassistant.components.lawn_mower import (
    SERVICE_DOCK,
    SERVICE_START_MOWING,
    LawnMowerActivity,
)
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pymammotion.utility.constant.device_constant import WorkMode
from season_support import Season, report_frame, simulated_season

from custom_components.mammotion.coordinator import (
    JOB_STATE_LIMIT,
    OFFLINE_GRACE,
    OFFLINE_PROBE_INTERVAL,
)

_AUTUMN = datetime(2026, 10, 1, 10, 0, tzinfo=UTC)
_MOMENT = timedelta(minutes=1)
#: What still helps with a mower nobody can reach.
_CONTROLS_THAT_NEED_NO_MOWER = {
    "button.garden_luba_vs1000001_refresh_status",
    "switch.garden_luba_vs1000001_bluetooth",
    "switch.garden_luba_vs1000001_turn_updates_on_off",
}
#: ``bp_info`` of a job the rain interrupted.
_RAIN = 11


@pytest.fixture
def season(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, enable_bluetooth: None
) -> Iterator[Season]:
    """Yield a mower asleep on its dock, Home Assistant not yet started."""
    freezer.move_to(_AUTUMN)
    with simulated_season(hass, freezer) as simulated:
        yield simulated


def _activity(season: Season) -> str:
    return season.mower().state


async def _press(season: Season, action: str) -> None:
    """Press *action* on the mower the way the dashboard does."""
    await season.hass.services.async_call(
        LAWN_MOWER_DOMAIN,
        action,
        {ATTR_ENTITY_ID: season.mower().entity_id},
        blocking=True,
    )
    await season.settle()


async def test_a_rainy_mowing_day(season: Season) -> None:
    """Each report is on the dashboard at once, the interrupted job included."""
    await season.start_home_assistant()
    shown = []

    await season.mower_reports(WorkMode.MODE_WORKING, battery=90)
    shown.append(_activity(season))
    await season.mower_reports(WorkMode.MODE_PAUSE, battery=80, breakpoint_info=_RAIN)
    shown.append(_activity(season))
    await season.mower_reports(
        WorkMode.MODE_RETURNING, battery=78, breakpoint_info=_RAIN
    )
    shown.append(_activity(season))
    await season.mower_reports(
        WorkMode.MODE_READY, battery=77, charging=True, breakpoint_info=_RAIN
    )
    shown.append(_activity(season))
    await season.mower_reports(WorkMode.MODE_WORKING, battery=100)
    shown.append(_activity(season))

    assert shown == [
        LawnMowerActivity.MOWING,
        LawnMowerActivity.PAUSED,
        LawnMowerActivity.RETURNING,
        LawnMowerActivity.DOCKED,
        LawnMowerActivity.MOWING,
    ]
    assert season.state("sensor", "battery_percent").state == "100"


async def test_the_owner_docks_the_mower_and_later_resumes_the_job(
    season: Season,
) -> None:
    """Dock brings a mowing mower home, and Start carries on with what is left."""
    season.answers = {
        "pause_execute_task": report_frame(
            WorkMode.MODE_PAUSE, battery=60, breakpoint_info=1
        ),
        "return_to_dock": report_frame(
            WorkMode.MODE_RETURNING, battery=60, breakpoint_info=1
        ),
        "start_job": report_frame(WorkMode.MODE_WORKING, battery=99),
    }
    await season.start_home_assistant()
    await season.mower_reports(WorkMode.MODE_WORKING, battery=60)

    await _press(season, SERVICE_DOCK)
    going_home = _activity(season)
    await season.mower_reports(
        WorkMode.MODE_READY, battery=99, charging=True, breakpoint_info=1
    )
    await _press(season, SERVICE_START_MOWING)

    assert (going_home, _activity(season)) == (
        LawnMowerActivity.RETURNING,
        LawnMowerActivity.MOWING,
    )
    asked_for = ("pause_execute_task", "return_to_dock", "start_job")
    assert tuple(c for c in season.obeyed if c in asked_for) == asked_for


async def test_a_mower_lost_while_mowing(season: Season) -> None:
    """It shows as mowing for an hour, then as unknown, and is right again when back."""
    await season.start_home_assistant()
    await season.mower_reports(WorkMode.MODE_WORKING, battery=55)
    heard_at = season.state("sensor", "last_contact").state
    await season.cloud_loses_the_mower()

    await season.time_passes(JOB_STATE_LIMIT - _MOMENT)
    shortly_after = _activity(season)
    await season.time_passes(timedelta(minutes=10))
    long_after = _activity(season)
    kept = (
        season.state("sensor", "battery_percent").state,
        season.state("sensor", "last_contact").state,
    )
    await season.mower_reports(WorkMode.MODE_READY, battery=20)

    assert (shortly_after, long_after) == (LawnMowerActivity.MOWING, STATE_UNKNOWN)
    assert kept == ("55", heard_at)
    assert _activity(season) == LawnMowerActivity.IDLE
    assert season.state("sensor", "battery_percent").state == "20"


async def test_a_winter_on_the_dock(season: Season) -> None:
    """The last values outlast months of silence and a restart; the controls do not."""
    await season.start_home_assistant()
    await season.mower_reports(WorkMode.MODE_READY, battery=95, charging=True)
    in_use = season.usable_controls()
    await season.cloud_loses_the_mower()
    asleep = season.values()

    await season.time_passes(OFFLINE_GRACE - _MOMENT)
    in_grace = season.usable_controls()
    await season.time_passes(timedelta(days=150), steps=5)
    in_winter = (season.values(), season.usable_controls())
    await season.restart_home_assistant()
    restarted = (season.values(), season.usable_controls())

    assert _activity(season) == LawnMowerActivity.DOCKED
    assert STATE_UNAVAILABLE not in asleep.values()
    assert in_grace == in_use
    assert in_winter == (asleep, _CONTROLS_THAT_NEED_NO_MOWER)
    assert restarted == (asleep, _CONTROLS_THAT_NEED_NO_MOWER)

    await season.mower_reports(WorkMode.MODE_WORKING, battery=70)

    assert _activity(season) == LawnMowerActivity.MOWING
    assert season.usable_controls() == in_use


async def test_a_sleeping_mower_is_asked_for_news_a_few_times_a_day(
    season: Season,
) -> None:
    """The cloud can miss a return, so silence is checked, but sparingly."""
    await season.start_home_assistant()
    await season.mower_reports(WorkMode.MODE_READY, battery=95, charging=True)
    await season.cloud_loses_the_mower()
    season.client.reset_mock()

    await season.time_passes(timedelta(days=1), steps=24)

    assert season.client.refresh_status.await_count == (
        timedelta(days=1) / OFFLINE_PROBE_INTERVAL
    )
    season.client.send_command_with_args.assert_not_awaited()
    season.client.send_command_and_wait.assert_not_awaited()


@pytest.mark.parametrize("action", [SERVICE_START_MOWING, SERVICE_DOCK])
async def test_pressing_a_button_on_a_sleeping_mower_says_so(
    season: Season, action: str
) -> None:
    """Nothing reaches it, and the press fails instead of seeming to work."""
    await season.start_home_assistant()
    await season.mower_reports(WorkMode.MODE_READY, battery=95)
    await season.cloud_loses_the_mower()
    season.obeyed.clear()

    with pytest.raises(HomeAssistantError) as raised:
        await _press(season, action)

    assert raised.value.translation_key
    assert season.obeyed == []
    assert _activity(season) == LawnMowerActivity.IDLE
