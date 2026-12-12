"""A company's visit schedule: which times of the week it offers, and for how long ahead.

Stored as JSON on the tenant. An empty value means the original default (three times a
day, every day, two weeks ahead), so companies that never open the Calendar page behave
exactly as before.
"""

import re
from datetime import date

from pydantic import BaseModel, Field, field_validator, model_validator

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEFAULT_TIMES = ["11:00", "14:00", "16:30"]
MAX_TIMES_PER_DAY = 24
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def minutes(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:])


def _default_week() -> dict[str, list[str]]:
    return {d: list(DEFAULT_TIMES) for d in DAYS}


class Schedule(BaseModel):
    week: dict[str, list[str]] = Field(default_factory=_default_week)
    slot_minutes: int = Field(45, ge=15, le=180)
    horizon_days: int = Field(14, ge=1, le=60)
    same_day: bool = False  # may buyers book a time later today?
    min_notice_hours: int = Field(2, ge=0, le=72)  # only used with same_day
    closed_dates: list[date] = Field(default_factory=list, max_length=366)

    @field_validator("week")
    @classmethod
    def _week(cls, week: dict[str, list[str]]) -> dict[str, list[str]]:
        unknown = set(week) - set(DAYS)
        if unknown:
            raise ValueError(f"unknown day: {sorted(unknown)[0]} (use {', '.join(DAYS)})")
        out: dict[str, list[str]] = {}
        for d in DAYS:  # a day left out is a closed day
            times = week.get(d, [])
            if len(times) > MAX_TIMES_PER_DAY:
                raise ValueError(f"{d}: at most {MAX_TIMES_PER_DAY} visit times a day")
            for t in times:
                if not isinstance(t, str) or not _HHMM.match(t):
                    raise ValueError(f"{d}: '{t}' is not a time like 10:30")
            out[d] = sorted(set(times))
        return out

    @field_validator("closed_dates")
    @classmethod
    def _closed(cls, dates: list[date]) -> list[date]:
        return sorted(set(dates))

    @model_validator(mode="after")
    def _fits(self) -> "Schedule":
        for d, times in self.week.items():
            marks = [minutes(t) for t in times]
            if marks and marks[-1] + self.slot_minutes > 24 * 60:
                raise ValueError(
                    f"{d}: {times[-1]} plus a {self.slot_minutes} minute visit runs past midnight"
                )
            for a, b in zip(marks, marks[1:], strict=False):
                if b - a < self.slot_minutes:
                    raise ValueError(
                        f"{d}: visits at {times[marks.index(a)]} and {times[marks.index(b)]} overlap "
                        f"(a visit takes {self.slot_minutes} minutes)"
                    )
        return self

    def times_on(self, day: date) -> list[str]:
        if day in self.closed_dates:
            return []
        return self.week[DAYS[day.weekday()]]

    def as_json(self) -> dict:
        return self.model_dump(mode="json")


def load(raw: dict | None) -> Schedule:
    """The stored schedule, or the default if nothing is stored or it can no longer be read."""
    try:
        return Schedule.model_validate(raw or {})
    except ValueError:
        return Schedule()
