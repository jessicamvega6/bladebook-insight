"""Every number the agent sees is computed here, in plain code, from the export.

The model never does arithmetic over raw rows: its tools call these functions and get back
small aggregates. That keeps the numbers right, keeps the prompt small, and means no row
(and so no student key) has to be shown to the model at all.

How BladeBook's schedule shapes these numbers:
- A coach's day holds blocks. A block has one lesson length and one price, and its lessons run
  back to back. So the unit a coach can act on is the block, and figures are grouped by block,
  never by clock hour.
- A shared lesson (at most two skaters) splits one price, so it earns what a private one earns.
  Money is therefore counted per lesson time, not per skater.
- A family that cancels inside the notice period still owes the lesson unless the coach waives
  it. An owed cancellation is income, not a loss.
- A time the coach holds back is not on offer. A date under a special schedule is an exception
  and is kept out of the block figures.
"""

from __future__ import annotations

import calendar
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..dto.export import CancelCause, Cancellation, Charge, ExportSnapshot, LessonStatus, LessonTime, PaymentStatus, Weekday

WEEKDAYS = list(Weekday)
OWED = (Charge.UNPAID, Charge.PAID)
# A month with more than this share of its days under a special schedule is not compared with other months.
EXCEPTION_MONTH_PCT = 50.0
# A skater with no repeating booking who takes the same weekday and time in at least this many weeks.
REGULAR_WEEKS = 3
# A coach with the late-payment fee off has named no deadline, so payment counts as overdue after this many days.
OVERDUE_DAYS_WITHOUT_FEE = 14

Slot = tuple[str, str]  # (date, start): one lesson time


def _weekday(day: str) -> Weekday:
    return WEEKDAYS[date.fromisoformat(day).weekday()]


def _pct(part: float, whole: float) -> float:
    return round(100.0 * part / whole, 1) if whole else 0.0


def _end(start: str, minutes: int) -> str:
    total = int(start[:2]) * 60 + int(start[3:]) + minutes
    return f"{total // 60 % 24:02d}:{total % 60:02d}"


def days_in(period: str) -> int:
    year, month = (int(part) for part in period.split("-"))
    return calendar.monthrange(year, month)[1]


def _days(snapshot: ExportSnapshot, ranges: list) -> set[str]:
    """The dates of the snapshot's month that fall inside any of `ranges`."""
    year, month = (int(part) for part in snapshot.period.split("-"))
    first, last = date(year, month, 1), date(year, month, days_in(snapshot.period))
    days: set[str] = set()
    for item in ranges:
        start, end = max(first, date.fromisoformat(item.startDate)), min(last, date.fromisoformat(item.endDate))
        days.update((start + timedelta(days=n)).isoformat() for n in range((end - start).days + 1))
    return days


def time_off_days(snapshot: ExportSnapshot) -> int:
    """Whole days off that fall inside the snapshot's month."""
    return len(_days(snapshot, snapshot.timeOff))


def special_days(snapshot: ExportSnapshot) -> set[str]:
    return _days(snapshot, snapshot.specialSchedules)


def is_exception_month(snapshot: ExportSnapshot) -> bool:
    """Mostly run on a special schedule: not a month to compare others with."""
    return _pct(len(special_days(snapshot)), days_in(snapshot.period)) > EXCEPTION_MONTH_PCT


def charged_cancellations(snapshot: ExportSnapshot) -> list[Cancellation]:
    """Late cancellations the family still owes or has paid for."""
    return [item for item in snapshot.cancellations if item.charge in OWED]


def revenue_minor(snapshot: ExportSnapshot) -> int:
    """Lesson revenue, which is "profit" here: every seat that was not cancelled, plus every late
    cancellation the family owes or has paid. Paid or not yet paid, both count; a waived one does not."""
    return sum(seat.shareMinor for seat in snapshot.seats) + sum(item.shareMinor for item in charged_cancellations(snapshot))


def daily_revenue_minor(snapshot: ExportSnapshot) -> int:
    return round(revenue_minor(snapshot) / days_in(snapshot.period))


def _last_cancellations(snapshot: ExportSnapshot) -> dict[Slot, list[Cancellation]]:
    """For each lesson time, each skater's latest cancellation, oldest first."""
    latest: dict[Slot, dict[str, Cancellation]] = defaultdict(dict)
    for item in sorted(snapshot.cancellations, key=lambda row: row.cancelledAt):
        latest[(item.date, item.start)][item.studentKey] = item
    return {slot: sorted(rows.values(), key=lambda row: row.cancelledAt) for slot, rows in latest.items()}


def losses(snapshot: ExportSnapshot) -> dict[Slot, dict]:
    """What each cancelled lesson time cost the coach, counted once per lesson time.

    The loss is the lesson's price less everything still coming in for that time: the seats that remain
    and whatever a late-cancelling family owes. It is put down to whoever cancelled last. So:
    - a time that was booked again costs nothing: someone else paid for it;
    - a skater who leaves a shared lesson in time costs nothing: the one who stays pays the whole price;
    - a skater who leaves a shared lesson late owes their half, and it costs the coach that half only if
      the coach waives it.
    A time that is gone (time off removed it) has no price to compare with, so its loss is what the
    cancelled skaters would have paid, less what they owe.
    """
    times = {(slot.date, slot.start): slot for slot in snapshot.lessonTimes}
    kept: Counter = Counter()
    for seat in snapshot.seats:
        kept[(seat.date, seat.start)] += seat.shareMinor
    out: dict[Slot, dict] = {}
    for slot, rows in _last_cancellations(snapshot).items():
        time = times.get(slot)
        owed = sum(row.shareMinor for row in rows if row.charge in OWED)
        full = time.priceMinor if time is not None else sum(row.shareMinor for row in rows)
        lost = max(0, full - kept[slot] - owed)
        if lost:
            out[slot] = {"by_family": rows[-1].cause is CancelCause.FAMILY, "lost_minor": lost}
    return out


def summary(snapshot: ExportSnapshot) -> dict:
    offered = [slot for slot in snapshot.lessonTimes if slot.status is not LessonStatus.HELD]
    booked = [slot for slot in offered if slot.status is LessonStatus.BOOKED]
    cancelled = {(item.date, item.start) for item in snapshot.cancellations}
    offered_minutes = sum(slot.durationMinutes for slot in offered)
    booked_minutes = sum(slot.durationMinutes for slot in booked)
    revenue = revenue_minor(snapshot)
    lost = losses(snapshot).values()
    special = len(special_days(snapshot))
    settings = snapshot.settings
    return {
        "period": snapshot.period,
        "currency": snapshot.currency.value,
        "days_in_month": days_in(snapshot.period),
        "time_off_days": time_off_days(snapshot),
        "special_schedule_days": special,
        "exception_month": "yes" if is_exception_month(snapshot) else "no",
        "revenue_minor": revenue,
        "daily_revenue_minor": daily_revenue_minor(snapshot),
        "revenue_from_late_cancellations_minor": sum(item.shareMinor for item in charged_cancellations(snapshot)),
        "lessons_offered": len(offered),
        "lessons_booked": len(booked),
        "lessons_open": len(offered) - len(booked),
        "lessons_never_booked": sum(1 for slot in offered if slot.status is LessonStatus.OPEN
                                    and (slot.date, slot.start) not in cancelled),
        "lessons_held_back": len(snapshot.lessonTimes) - len(offered),
        "utilization_pct": _pct(booked_minutes, offered_minutes),
        "hours_offered": round(offered_minutes / 60, 1),
        "hours_booked": round(booked_minutes / 60, 1),
        "revenue_per_hour_offered_minor": round(revenue / (offered_minutes / 60)) if offered_minutes else 0,
        "open_lesson_value_minor": sum(slot.priceMinor for slot in offered if slot.status is LessonStatus.OPEN),
        "cancellations": len(snapshot.cancellations),
        "lost_to_cancellations_minor": sum(item["lost_minor"] for item in lost),
        "lost_to_family_cancellations_minor": sum(item["lost_minor"] for item in lost if item["by_family"]),
        "lost_to_coach_cancellations_minor": sum(item["lost_minor"] for item in lost if not item["by_family"]),
        "active_students": snapshot.students.active,
        "students_with_lessons": len({seat.studentKey for seat in snapshot.seats}),
        "required_notice_hours": settings.requiredNoticeHours,
        "late_payment_fee": "on" if settings.lateFeeEnabled else "off",
        "late_payment_fee_minor": settings.lateFeeMinor,
        "late_payment_fee_after_days": settings.lateFeeAfterDays,
    }


def block_utilization(snapshot: ExportSnapshot) -> list[dict]:
    """One row per block of the weekly schedule: what was offered, and what became of each lesson time.

    Every lesson time on offer ends in exactly one of four ways, so the four counts add up to `offered`:
    booked, never booked, left open after a family cancelled, or left open after the coach cancelled. A
    low fill rate alone cannot tell a block nobody wants from one that families book and then drop.

    A block the coach switched a time off in is still one row: the pieces share the block's number, and the
    switched-off time was never a lesson time, so it is not in `offered`. The row's start and end are the
    earliest start and latest end, so they span the gap.

    Left out: times the coach held back, and every date under a special schedule (an exception, not the
    coach's normal week). A block whose length or price changed during the month shows as two rows.
    """
    special = special_days(snapshot)
    last = _last_cancellations(snapshot)
    groups: dict[tuple, list[LessonTime]] = defaultdict(list)
    for slot in snapshot.lessonTimes:
        if slot.status is not LessonStatus.HELD and slot.date not in special:
            groups[(_weekday(slot.date), slot.blockSeq, slot.durationMinutes, slot.priceMinor)].append(slot)
    income: Counter = Counter()
    for seat in snapshot.seats:
        income[(seat.date, seat.start)] += seat.shareMinor
    charged: Counter = Counter()
    for item in charged_cancellations(snapshot):
        income[(item.date, item.start)] += item.shareMinor
        charged[(item.date, item.start)] += 1
    repeats: Counter = Counter()
    for seat in snapshot.seats:
        if seat.recurringEveryWeeks >= 2:
            repeats[(seat.date, seat.start)] += 1

    rows = []
    for (weekday, seq, minutes, price), slots in groups.items():
        start = min(slot.start for slot in slots)
        row = {"weekday": weekday.value, "block_seq": seq, "start": start,
               "end": max(_end(slot.start, minutes) for slot in slots),
               "start_hour": int(start[:2]), "lesson_minutes": minutes, "price_minor": price,
               "hourly_rate_minor": round(price * 60 / minutes), "max_skaters": max(slot.maxSkaters for slot in slots),
               "offered": len(slots), "booked": 0, "never_booked": 0, "open_after_family_cancelled": 0,
               "open_after_coach_cancelled": 0, "late_cancellations_charged": 0, "booked_on_2_to_4_week_repeat": 0,
               "revenue_minor": 0, "open_value_minor": 0}
        for slot in slots:
            at = (slot.date, slot.start)
            row["revenue_minor"] += income[at]
            row["late_cancellations_charged"] += charged[at]
            row["booked_on_2_to_4_week_repeat"] += repeats[at]
            if slot.status is LessonStatus.BOOKED:
                row["booked"] += 1
                continue
            row["open_value_minor"] += slot.priceMinor
            if at not in last:
                row["never_booked"] += 1
            elif last[at][-1].cause is CancelCause.FAMILY:
                row["open_after_family_cancelled"] += 1
            else:
                row["open_after_coach_cancelled"] += 1
        row["utilization_pct"] = _pct(row["booked"], row["offered"])
        rows.append(row)
    return sorted(rows, key=lambda row: (WEEKDAYS.index(Weekday(row["weekday"])), row["start"], row["end"],
                                         row["lesson_minutes"], row["price_minor"]))


_COUNTS = ("offered", "booked", "never_booked", "open_after_family_cancelled", "open_after_coach_cancelled",
           "late_cancellations_charged", "booked_on_2_to_4_week_repeat", "revenue_minor", "open_value_minor")


def block_totals(snapshot: ExportSnapshot) -> dict[str, dict]:
    """Each block across all the weekdays it runs on, keyed `B<number>`.

    The coach sets a block's price, lesson length and sharing once, for every day it runs. Advice about
    those settings has to be judged on the whole block, not on one weekday's row.
    """
    out: dict[str, dict] = {}
    for row in block_utilization(snapshot):
        name, n = f"B{row['block_seq']}", 1
        same = ("lesson_minutes", "price_minor")
        while name in out and any(out[name][field] != row[field] for field in same):
            n += 1
            name = f"B{row['block_seq']}-{n}"  # the block's length or price changed during the month
        total = out.setdefault(name, {"block_seq": row["block_seq"], "weekdays": 0, "lesson_minutes": row["lesson_minutes"],
                                      "price_minor": row["price_minor"], "hourly_rate_minor": row["hourly_rate_minor"],
                                      "max_skaters": row["max_skaters"], **dict.fromkeys(_COUNTS, 0)})
        total["weekdays"] += 1
        for field in _COUNTS:
            total[field] += row[field]
        total["utilization_pct"] = _pct(total["booked"], total["offered"])
    return out


def block_key(row: dict, taken: set[str]) -> str:
    """`FRI.0600-0730`: how a block is named in fact keys. A second row with the same hours gets `-2`."""
    name = f"{row['weekday']}.{row['start'].replace(':', '')}-{row['end'].replace(':', '')}"
    key, n = name, 1
    while key in taken:
        n += 1
        key = f"{name}-{n}"
    taken.add(key)
    return key


def cancellation_breakdown(snapshot: ExportSnapshot) -> dict:
    notice_period = snapshot.settings.requiredNoticeHours
    by_cause: dict[str, dict] = {cause.value: {"count": 0} for cause in CancelCause}
    by_weekday: Counter = Counter()
    family = [item for item in snapshot.cancellations if item.cause is CancelCause.FAMILY]
    for item in snapshot.cancellations:
        by_cause[item.cause.value]["count"] += 1
    # Late is decided when the family cancels, with the notice period in force then, and kept as the
    # cancellation's charge. Only a cancellation with no charge recorded falls back to the hours of notice.
    late = [item for item in family if item.charge is not Charge.NONE or item.noticeHours < notice_period]
    for item in family:
        by_weekday[_weekday(item.date).value] += 1
    status = {charge: [item for item in family if item.charge is charge] for charge in Charge}
    lost = losses(snapshot).values()
    per_student = Counter(item.studentKey for item in family)
    booked_or_cancelled = len(snapshot.seats) + len(snapshot.cancellations)

    def value(rows: list[Cancellation]) -> int:
        return sum(row.shareMinor for row in rows)

    charged = status[Charge.UNPAID] + status[Charge.PAID] + status[Charge.WAIVED]
    return {
        "period": snapshot.period,
        "by_cause": by_cause,
        "cancellation_rate_pct": _pct(len(snapshot.cancellations), booked_or_cancelled),
        "family_cancellation_rate_pct": _pct(len(family), booked_or_cancelled),
        "family_by_weekday": dict(by_weekday),
        "required_notice_hours": notice_period,
        "family_inside_notice_period": len(late),
        "family_with_enough_notice": len(family) - len(late),
        "family_late_cancel_pct": _pct(len(late), len(family)),
        # A late cancellation is owed. These say what became of that money.
        "late_owed_and_paid": {"count": len(status[Charge.PAID]), "value_minor": value(status[Charge.PAID])},
        "late_owed_not_yet_paid": {"count": len(status[Charge.UNPAID]), "value_minor": value(status[Charge.UNPAID])},
        "late_waived_by_coach": {"count": len(status[Charge.WAIVED]), "value_minor": value(status[Charge.WAIVED])},
        "late_waived_pct": _pct(len(status[Charge.WAIVED]), len(charged)),
        # Counted once per lesson time, and nothing when the time was still taught or was booked again.
        "lost_to_family_cancellations_minor": sum(item["lost_minor"] for item in lost if item["by_family"]),
        "lost_to_coach_cancellations_minor": sum(item["lost_minor"] for item in lost if not item["by_family"]),
        "lesson_times_that_lost_money_by_family": sum(1 for item in lost if item["by_family"]),
        "lesson_times_that_lost_money_by_coach": sum(1 for item in lost if not item["by_family"]),
        # Counts only: which student is never shown to the model.
        "students_with_3_or_more_family_cancellations": sum(1 for count in per_student.values() if count >= 3),
        "share_of_family_cancellations_from_top_student_pct": _pct(max(per_student.values(), default=0), len(family)),
    }


def pricing(snapshot: ExportSnapshot) -> dict:
    """Hourly rates across the coach's blocks, so blocks of different lesson lengths can be compared.

    A 30-minute lesson at $45 and a 60-minute lesson at $90 are the same rate, so every comparison here
    is per hour. Nothing here says what a lesson should cost: BladeBook has no local rates to judge by.
    """
    rows = [row for row in block_utilization(snapshot) if row["offered"] >= 3]
    rates = sorted(row["hourly_rate_minor"] for row in rows)
    full = [row for row in rows if row["utilization_pct"] >= 90]
    quiet = [row for row in rows if row["utilization_pct"] <= 40]

    def mean(items: list[dict]) -> int:
        return round(sum(row["hourly_rate_minor"] for row in items) / len(items)) if items else 0

    return {
        "period": snapshot.period,
        "hourly_rate_min_minor": rates[0] if rates else 0,
        "hourly_rate_median_minor": rates[len(rates) // 2] if rates else 0,
        "hourly_rate_max_minor": rates[-1] if rates else 0,
        "distinct_hourly_rates": len(set(rates)),
        "distinct_lesson_lengths": len({row["lesson_minutes"] for row in rows}),
        "full_blocks": len(full),
        "full_block_hourly_rate_minor": mean(full),
        "quiet_blocks": len(quiet),
        "quiet_block_hourly_rate_minor": mean(quiet),
        "shareable_blocks": sum(1 for row in rows if row["max_skaters"] > 1),
    }


def students(snapshot: ExportSnapshot, previous: ExportSnapshot | None) -> dict:
    spend = Counter()
    for seat in snapshot.seats:
        spend[seat.studentKey] += seat.shareMinor
    total = sum(spend.values())
    top = sorted(spend.values(), reverse=True)
    now = set(spend)
    before = {seat.studentKey for seat in previous.seats} if previous else set()
    unpaid = [seat for seat in snapshot.seats if seat.paymentStatus is PaymentStatus.UNPAID]
    repeating = [seat for seat in snapshot.seats if seat.recurringEveryWeeks > 0]
    on_repeat = {seat.studentKey for seat in repeating}
    # A regular without a repeating booking: the same weekday and time in several weeks, booked one at a time.
    habit: dict[tuple, set] = defaultdict(set)
    for seat in snapshot.seats:
        if seat.studentKey not in on_repeat:
            day = date.fromisoformat(seat.date)
            habit[(seat.studentKey, day.weekday(), seat.start)].add(day.isocalendar()[:2])
    regulars = {key[0] for key, weeks in habit.items() if len(weeks) >= REGULAR_WEEKS}
    return {
        "period": snapshot.period,
        "students_with_lessons": len(now),
        "new_students": len(now - before) if previous else None,
        "lapsed_students": len(before - now) if previous else None,
        "retention_pct": _pct(len(now & before), len(before)) if previous else None,
        "top_student_revenue_share_pct": _pct(top[0] if top else 0, total),
        "top_3_students_revenue_share_pct": _pct(sum(top[:3]), total),
        "lessons_per_student": round(len(snapshot.seats) / len(now), 1) if now else 0,
        "students_with_a_repeating_booking": len(on_repeat),
        "repeating_lesson_pct": _pct(len(repeating), len(snapshot.seats)),
        "regulars_without_a_repeating_booking": len(regulars),
        "lessons_by_regulars_without_a_repeating_booking": sum(1 for seat in snapshot.seats
                                                               if seat.studentKey in regulars),
        "unpaid_lessons": len(unpaid),
        "unpaid_value_minor": sum(seat.shareMinor for seat in unpaid),
        "unpaid_pct": _pct(len(unpaid), len(snapshot.seats)),
        "late_payment_fee": "on" if snapshot.settings.lateFeeEnabled else "off",
    }


def taken_on(snapshot: ExportSnapshot) -> date:
    """The coach's local date when the export was generated: the day its payment statuses were true."""
    moment = datetime.fromisoformat(snapshot.generatedAt.replace("Z", "+00:00"))
    try:
        return moment.astimezone(ZoneInfo(snapshot.timezone)).date()
    except ZoneInfoNotFoundError:
        return moment.date()


def payments(snapshot: ExportSnapshot) -> dict:
    """What families still owe, split by whether it is overdue, so normal lag is not read as a collection problem.

    Owed: a lesson that was taught and a late cancellation the coach did not waive. Overdue: still unpaid more
    days after the lesson's date than the coach's late-payment fee allows (the export carries no other due
    date), or than OVERDUE_DAYS_WITHOUT_FEE when the fee is off. Ages are counted to the day the export was made.
    """
    settings = snapshot.settings
    allowed = settings.lateFeeAfterDays if settings.lateFeeEnabled else OVERDUE_DAYS_WITHOUT_FEE
    as_of = taken_on(snapshot)
    lessons = [seat for seat in snapshot.seats if seat.paymentStatus is PaymentStatus.UNPAID]
    late = [item for item in snapshot.cancellations if item.charge is Charge.UNPAID]

    def age(row) -> int:
        return (as_of - date.fromisoformat(row.date)).days

    def total(rows: list) -> dict:
        return {"count": len(rows), "value_minor": sum(row.shareMinor for row in rows)}

    def overdue(rows: list) -> list:
        return [row for row in rows if age(row) > allowed]

    def in_time(rows: list) -> list:
        return [row for row in rows if age(row) <= allowed]

    owed = lessons + late
    return {
        "period": snapshot.period,
        "as_of": as_of.isoformat(),
        "late_payment_fee": "on" if settings.lateFeeEnabled else "off",
        "late_payment_fee_minor": settings.lateFeeMinor,
        "overdue_after_days": allowed,
        "unpaid": total(owed),
        "overdue": total(overdue(owed)),
        "not_yet_overdue": total(in_time(owed)),
        "overdue_pct_of_revenue": _pct(total(overdue(owed))["value_minor"], revenue_minor(snapshot)),
        "oldest_unpaid_days": max((age(row) for row in owed), default=0),
        "students_with_overdue_payments": len({row.studentKey for row in overdue(owed)}),
        "lessons_overdue": total(overdue(lessons)),
        "lessons_not_yet_overdue": total(in_time(lessons)),
        "late_cancellations_overdue": total(overdue(late)),
        "late_cancellations_not_yet_overdue": total(in_time(late)),
    }


def time_off(snapshot: ExportSnapshot) -> dict:
    """Days off, special schedules, and what the coach's own cancellations cost."""
    own = [item for item in snapshot.cancellations if item.cause is not CancelCause.FAMILY]
    by_cause = Counter(item.cause.value for item in own)
    by_weekday = Counter(_weekday(item.date).value for item in own)
    special = special_days(snapshot)
    on_special = [slot for slot in snapshot.lessonTimes if slot.date in special and slot.status is not LessonStatus.HELD]
    return {
        "period": snapshot.period,
        "time_off_days": time_off_days(snapshot),
        "time_off_ranges": len(snapshot.timeOff),
        "special_schedules": len(snapshot.specialSchedules),
        "special_schedule_days": len(special),
        "exception_month": "yes" if is_exception_month(snapshot) else "no",
        "special_schedule_lessons_offered": len(on_special),
        "special_schedule_lessons_booked": sum(1 for slot in on_special if slot.status is LessonStatus.BOOKED),
        "bookings_cancelled_by_coach": len(own),
        "bookings_cancelled_one_at_a_time": by_cause[CancelCause.COACH.value],
        "bookings_cancelled_by_time_off": by_cause[CancelCause.TIME_OFF.value],
        "bookings_cancelled_by_schedule_change": by_cause[CancelCause.SCHEDULE.value],
        "lost_to_coach_cancellations_minor": sum(item["lost_minor"] for item in losses(snapshot).values()
                                                 if not item["by_family"]),
        "coach_cancellations_by_weekday": dict(by_weekday),
    }


def flatten(prefix: str, value: object, out: dict[str, float | int | str]) -> None:
    """Turns a tool result into `key -> number` facts the agent can cite by key."""
    if isinstance(value, dict):
        for key, item in value.items():
            flatten(f"{prefix}.{key}", item, out)
    elif isinstance(value, bool) or value is None:
        return
    elif isinstance(value, (int, float, str)):
        out[prefix] = value
