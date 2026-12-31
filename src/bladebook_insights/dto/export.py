"""The export contract: what BladeBook is allowed to send.

Every model forbids unknown fields and every string is either an enum or matches a tight
pattern. That is deliberate: there is no free-text field anywhere in this contract, so a
name, an email or an instruction aimed at the model has no field to travel in. A snapshot
that carries anything else is rejected whole (see ExportRepository).

Every field is required and none has a default: a snapshot that leaves one out, or sends
null, is rejected whole. A default would turn an exporter bug into a believable number (a
dropped `paymentStatus` would read as "nobody paid"). "None this month" is an empty list.

A lesson is never longer than its block and a block holds one lesson length and one price, so
`blockSeq` (the block's number within the coach's schedule) is what ties a lesson time to its
block. It is a small counter, not a BladeBook id.

Some fields are in the contract but read by no metric yet. Each is marked "Not read yet"
with what it was added for. They stay required, so they are known to be good when a metric
starts using them.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

SCHEMA_VERSION = 1

Key = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32,64}$")]
Period = Annotated[str, StringConstraints(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]
Date = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}$")]
Clock = Annotated[str, StringConstraints(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]
Instant = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$")]
Timezone = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_]+(/[A-Za-z0-9_+\-]+){0,2}$", max_length=64)]
Money = Annotated[int, Field(ge=0, le=10_000_00)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Weekday(StrEnum):
    MON = "MON"
    TUE = "TUE"
    WED = "WED"
    THU = "THU"
    FRI = "FRI"
    SAT = "SAT"
    SUN = "SUN"


class Currency(StrEnum):
    USD = "USD"
    CAD = "CAD"


class IceType(StrEnum):
    BFSC_FREESTYLE = "BFSC_FREESTYLE"
    STICK_AND_PUCK = "STICK_AND_PUCK"
    PUBLIC = "PUBLIC"


class LessonStatus(StrEnum):
    OPEN = "OPEN"
    BOOKED = "BOOKED"
    HELD = "HELD"


class SeatStatus(StrEnum):
    BOOKED = "BOOKED"
    CHECKED_IN = "CHECKED_IN"
    NO_SHOW = "NO_SHOW"


class PaymentStatus(StrEnum):
    UNPAID = "UNPAID"
    PAID = "PAID"
    WAIVED = "WAIVED"


class Charge(StrEnum):
    """Whether a cancelled lesson is still owed. Only a family's cancellation inside the notice period is."""

    NONE = "NONE"
    UNPAID = "UNPAID"
    PAID = "PAID"
    WAIVED = "WAIVED"


class CancelCause(StrEnum):
    FAMILY = "FAMILY"
    COACH = "COACH"
    TIME_OFF = "TIME_OFF"
    SCHEDULE = "SCHEDULE"


class ScheduleBlock(Strict):
    """One stretch of a block on one weekday. A block with a time switched off in the middle is sent as
    two entries with the same `seq`, and the same block on two weekdays is one entry per weekday."""

    weekday: Weekday
    # The block's number in the weekly schedule: the same number a lesson time carries as `blockSeq`.
    seq: int = Field(ge=1, le=10_000)
    start: Clock
    end: Clock
    lessonMinutes: int = Field(ge=5, le=240)
    priceMinor: Money
    # 1, or 2 when the coach lets the lesson be shared. The price is split, so a shared lesson earns the same.
    maxSkaters: int = Field(ge=1, le=2)
    # Not read yet. Added to compare prices and fill rates between kinds of ice.
    iceType: IceType


class SpecialSchedule(Strict):
    """A range of dates on which the coach's special schedule replaced the weekly one.

    Not read yet: blockCount. Added to tell a special schedule with lessons from one with none.
    """

    startDate: Date
    endDate: Date
    blockCount: int = Field(ge=0, le=200)


class TimeOff(Strict):
    startDate: Date
    endDate: Date


class LessonTime(Strict):
    """One slot the coach offered, whether or not anyone booked it."""

    date: Date
    start: Clock
    durationMinutes: int = Field(ge=5, le=240)
    priceMinor: Money
    maxSkaters: int = Field(ge=1, le=2)
    seatsTaken: int = Field(ge=0, le=2)
    status: LessonStatus
    # The block this time belongs to: its number within the schedule in force on that date.
    blockSeq: int = Field(ge=0, le=10_000)
    # Not read yet. Added to compare prices and fill rates between kinds of ice.
    iceType: IceType


class Seat(Strict):
    """One skater's place in a lesson that was not cancelled."""

    date: Date
    start: Clock
    studentKey: Key
    durationMinutes: int = Field(ge=5, le=240)
    shareMinor: Money
    status: SeatStatus
    # Not read yet. Added to measure how far ahead families book, so that a slot which
    # only fills at the last minute could be told apart from one that fills early.
    bookedAt: Instant
    paymentStatus: PaymentStatus
    # 0 for a single booking; 1 to 4 for one that repeats every that many weeks.
    recurringEveryWeeks: int = Field(ge=0, le=4)


class Cancellation(Strict):
    date: Date
    start: Clock
    studentKey: Key
    durationMinutes: int = Field(ge=5, le=240)
    shareMinor: Money
    cause: CancelCause
    cancelledAt: Instant
    noticeHours: int = Field(ge=0, le=24 * 400)
    charge: Charge


class CoachSettings(Strict):
    # A family that cancels with less notice than this owes the lesson, unless the coach waives it.
    requiredNoticeHours: int = Field(ge=0, le=24 * 400)
    # The coach's late-payment fee. When it is off, the amount and the days are 0.
    lateFeeEnabled: bool
    lateFeeMinor: int = Field(ge=0, le=99_999_999)
    lateFeeAfterDays: int = Field(ge=0, le=36_500)


class StudentCounts(Strict):
    active: int = Field(ge=0, le=100_000)
    pending: int = Field(ge=0, le=100_000)


class ExportSnapshot(Strict):
    schemaVersion: int = Field(ge=SCHEMA_VERSION, le=SCHEMA_VERSION)
    coachKey: Key
    period: Period
    timezone: Timezone
    currency: Currency
    generatedAt: Instant
    settings: CoachSettings
    # Not read yet: the whole list. Added because the normal schedule is one of the data
    # sources named for this project, to compare the hours a coach plans to offer with the
    # lesson times that were really offered. Every metric today works from lessonTimes.
    weeklySchedule: list[ScheduleBlock] = Field(max_length=500)
    specialSchedules: list[SpecialSchedule] = Field(max_length=200)
    timeOff: list[TimeOff] = Field(max_length=200)
    lessonTimes: list[LessonTime] = Field(max_length=5000)
    seats: list[Seat] = Field(max_length=20000)
    cancellations: list[Cancellation] = Field(max_length=20000)
    students: StudentCounts


class ExportManifest(Strict):
    """Written last by the exporter, so its presence means the month is complete."""

    schemaVersion: int = Field(ge=SCHEMA_VERSION, le=SCHEMA_VERSION)
    period: Period
    generatedAt: Instant
    coachKeys: list[Key] = Field(max_length=100_000)
