"""Builds synthetic export snapshots with a known pattern planted in them.

No real coach's data is used anywhere in the evals or tests. Everything is generated from a
seed, so a scenario is the same on every machine and every run.
"""

from __future__ import annotations

import calendar
import hashlib
import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from bladebook_insights.dto.export import ExportSnapshot

WEEKDAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
NOTICE_HOURS = 24  # every synthetic coach asks for a day's notice
LATE_FEE_AFTER_DAYS = 14  # and, with the late-payment fee on, charges it after two weeks
EXPORT_DAY = 28  # the day of the month every synthetic export is generated on


def key(label: str) -> str:
    return hashlib.sha256(label.encode()).hexdigest()[:40]


@dataclass
class Shape:
    """What one month of a coach's business looks like."""

    # (weekday, hour) -> chance a lesson in the block that starts at that hour is booked. Unless the two
    # dicts below say otherwise, a block is one hour long and holds two 30-minute lessons.
    fill: dict[tuple[str, int], float]
    block_minutes: dict[tuple[str, int], int] = field(default_factory=dict)
    lesson_minutes: dict[tuple[str, int], int] = field(default_factory=dict)
    price_minor: dict[tuple[str, int], int] = field(default_factory=dict)
    default_price_minor: int = 4500
    family_cancel_rate: float = 0.04
    late_share: float = 0.3  # of family cancellations, how many came inside the 24-hour notice period
    waive_rate: float = 0.0  # of those late cancellations, how many the coach waived; the rest were paid
    family_cancel_weekday: str | None = None  # concentrate family cancellations here
    coach_cancel_rate: float = 0.0
    time_off: list[tuple[int, int]] = field(default_factory=list)  # (first day, last day) of the month
    special: list[tuple[int, int]] = field(default_factory=list)  # the same, for special schedules
    late_fee_on: bool = True
    # This many skaters each take the same lesson time every week, booked one at a time, never as a repeat.
    one_off_regulars: int = 0
    students: int = 14
    star_student_share: float = 0.0  # one student takes this share of all booked slots
    unpaid_rate: float = 0.05
    # False: families pay before the late-payment fee is due, so only lessons from the last two weeks before
    # the export are still unpaid. True: a lesson stays unpaid however old it is, which makes payments overdue.
    unpaid_goes_overdue: bool = False
    slots_per_hour: int = 2


def week(hours: dict[str, list[int]], fill: float) -> dict[tuple[str, int], float]:
    return {(day, hour): fill for day, listed in hours.items() for hour in listed}


STANDARD_HOURS = {"MON": [6, 7, 16, 17], "TUE": [6, 7, 16, 17], "WED": [6, 7, 16, 17],
                  "THU": [6, 7, 16, 17], "FRI": [6, 7, 16], "SAT": [8, 9, 10, 11]}


def snapshot(coach: str, period: str, shape: Shape, seed: int = 7) -> ExportSnapshot:
    rng = random.Random(f"{coach}|{period}|{seed}")  # noqa: S311 - test data, not security
    year, month = (int(part) for part in period.split("-"))
    off_days = {day for first, last in shape.time_off for day in range(first, last + 1)}
    pool = [key(f"{coach}|student|{n}") for n in range(shape.students)]
    star = pool[0]
    hours = sorted({hour for _, hour in shape.fill})
    regulars = {slot: pool[-(n + 1)] for n, slot in enumerate(sorted(shape.fill)[:shape.one_off_regulars])}
    others = pool[1:len(pool) - len(regulars)] or pool
    lesson_times, seats, cancellations = [], [], []
    for day in range(1, calendar.monthrange(year, month)[1] + 1):
        today = date(year, month, day)
        weekday = WEEKDAYS[today.weekday()]
        for (slot_day, hour), chance in sorted(shape.fill.items()):
            if slot_day != weekday:
                continue
            price = shape.price_minor.get((slot_day, hour), shape.default_price_minor)
            minutes = shape.lesson_minutes.get((slot_day, hour), 60 // shape.slots_per_hour)
            for part in range(shape.block_minutes.get((slot_day, hour), 60) // minutes):
                starts = datetime(year, month, day, hour) + timedelta(minutes=part * minutes)
                start = starts.strftime("%H:%M")
                booked = rng.random() < chance
                student = star if rng.random() < shape.star_student_share else rng.choice(others)
                regular = regulars.get((slot_day, hour)) if part == 0 else None
                student = regular or student
                row = {"date": today.isoformat(), "start": start, "durationMinutes": minutes}
                if day in off_days:
                    if booked:
                        cancellations.append({**row, "studentKey": student, "shareMinor": price, "cause": "TIME_OFF",
                                              "cancelledAt": _iso(starts - timedelta(days=10)), "noticeHours": 240,
                                              "charge": "NONE"})
                    continue  # time off removes the lesson time altogether
                cancel_chance = shape.family_cancel_rate
                if shape.family_cancel_weekday:
                    cancel_chance = cancel_chance * 4 if weekday == shape.family_cancel_weekday else cancel_chance / 3
                status = "OPEN"
                if booked and rng.random() < shape.coach_cancel_rate:
                    cancellations.append({**row, "studentKey": student, "shareMinor": price, "cause": "COACH",
                                          "cancelledAt": _iso(starts - timedelta(hours=20)), "noticeHours": 20,
                                          "charge": "NONE"})
                elif booked and rng.random() < cancel_chance:
                    notice = rng.choice([2, 6, 12, 20]) if rng.random() < shape.late_share else rng.choice([30, 48, 96, 200])
                    charge = "NONE"
                    if notice < NOTICE_HOURS:  # inside the notice period: owed unless the coach waived it
                        charge = "WAIVED" if shape.waive_rate and rng.random() < shape.waive_rate else "PAID"
                    cancellations.append({**row, "studentKey": student, "shareMinor": price, "cause": "FAMILY",
                                          "cancelledAt": _iso(starts - timedelta(hours=notice)), "noticeHours": notice,
                                          "charge": charge})
                elif booked:
                    status = "BOOKED"
                    seats.append({**row, "studentKey": student, "shareMinor": price, "status": "CHECKED_IN",
                                  "bookedAt": _iso(starts - timedelta(days=rng.choice([3, 7, 14, 21]))),
                                  "paymentStatus": "UNPAID" if rng.random() < shape.unpaid_rate and (
                                      shape.unpaid_goes_overdue or EXPORT_DAY - day <= LATE_FEE_AFTER_DAYS) else "PAID",
                                  "recurringEveryWeeks": int(rng.random() < 0.6 and not regular)})
                lesson_times.append({**row, "priceMinor": price, "maxSkaters": 1,
                                     "seatsTaken": 1 if status == "BOOKED" else 0, "status": status,
                                     "blockSeq": hours.index(hour) + 1, "iceType": "BFSC_FREESTYLE"})
    return ExportSnapshot.model_validate({
        "schemaVersion": 1, "coachKey": key(coach), "period": period, "timezone": "America/Chicago",
        "currency": "USD", "generatedAt": f"{period}-{EXPORT_DAY}T06:00:00Z",
        "settings": {"requiredNoticeHours": NOTICE_HOURS, "lateFeeEnabled": shape.late_fee_on,
                     "lateFeeMinor": 1000 if shape.late_fee_on else 0,
                     "lateFeeAfterDays": LATE_FEE_AFTER_DAYS if shape.late_fee_on else 0},
        "weeklySchedule": [{"weekday": day, "seq": hours.index(hour) + 1, "start": f"{hour:02d}:00",
                            "end": _iso(datetime(year, month, 1, hour)
                                        + timedelta(minutes=shape.block_minutes.get((day, hour), 60)))[11:16],
                            "lessonMinutes": shape.lesson_minutes.get((day, hour), 60 // shape.slots_per_hour),
                            "priceMinor": shape.price_minor.get((day, hour), shape.default_price_minor),
                            "maxSkaters": 1, "iceType": "BFSC_FREESTYLE"} for (day, hour) in sorted(shape.fill)],
        "specialSchedules": [{"startDate": date(year, month, a).isoformat(), "endDate": date(year, month, b).isoformat(),
                              "blockCount": len(hours)} for a, b in shape.special],
        "timeOff": [{"startDate": date(year, month, a).isoformat(), "endDate": date(year, month, b).isoformat()}
                    for a, b in shape.time_off],
        "lessonTimes": lesson_times, "seats": seats, "cancellations": cancellations,
        "students": {"active": shape.students, "pending": 0},
    })


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")
