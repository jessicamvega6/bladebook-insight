"""The eval dataset: one coach per scenario, each with a planted pattern and what a good run does.

Expectations are deliberately loose about wording and strict about substance: the right
kind of advice about the right part of the week, no repeats, the right verdict.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from bladebook_insights.dto.export import ExportSnapshot
from bladebook_insights.dto.insight import Insight, Target

from .synth import STANDARD_HOURS, Shape, key, snapshot, week

NOW = "2026-12-01T09:00:00Z"  # every scenario runs as the 1st of December, reporting on November
PERIOD, BEFORE = "2026-11", "2026-10"


@dataclass
class Expect:
    any_of: list[tuple[str, str | None]] = field(default_factory=list)  # (category, weekday or None)
    none_of: list[tuple[str, str | None]] = field(default_factory=list)
    # Every category the scenario's figures support. A new insight in any other category fails the
    # scenario, however good the rest of the run is. None: the scenario does not restrict categories.
    allowed: list[str] | None = None
    min_new: int = 0
    max_new: int = 4
    outcomes: dict[str, str] = field(default_factory=dict)  # insight id -> verdict


@dataclass
class Scenario:
    id: str
    about: str
    snapshots: list[ExportSnapshot]
    expect: Expect
    previous: list[Insight] = field(default_factory=list)

    @property
    def coach_key(self) -> str:
        return key(self.id)


HEALTHY = Shape(fill=week(STANDARD_HOURS, 0.9))
# A book that is about 90% full always supports advice to add lesson times, so every scenario built on
# HEALTHY allows it on top of its planted pattern. Price rises are switched off, so PRICING is not allowed.
NEARLY_FULL = ["ADD_CAPACITY"]


def _months(name: str, before: Shape, after: Shape) -> list[ExportSnapshot]:
    return [snapshot(name, BEFORE, before), snapshot(name, PERIOD, after)]


def _given(name: str, insight_id: str, category: str, weekday: str | None, title: str, recommendation: str,
           implemented_at: str | None = None, created: str = "2026-11-01T09:00:00Z") -> Insight:
    return Insight(
        insightId=insight_id, coachKey=key(name), period=BEFORE, createdAt=created, retainUntil="2026-12-31T09:00:00Z",
        category=category, target=Target(weekday=weekday), title=title, recommendation=recommendation,
        rationale="Generated for the eval set from the October figures.",
        implemented=implemented_at is not None, implementedAt=implemented_at)


def scenarios() -> list[Scenario]:
    dead_tuesday = replace(HEALTHY, fill={**HEALTHY.fill, ("TUE", 6): 0.08, ("TUE", 7): 0.08})
    # Late cancellations are owed, so they only cost the coach money when the coach waives them.
    friday_charged = replace(HEALTHY, family_cancel_rate=0.12, late_share=0.8, family_cancel_weekday="FRI")
    friday_cancels = replace(friday_charged, waive_rate=1.0)
    full_saturday = replace(HEALTHY, fill={**week(STANDARD_HOURS, 0.7), **{("SAT", h): 1.0 for h in (8, 9, 10, 11)}},
                            family_cancel_rate=0.0)
    busier = replace(HEALTHY, fill=week(STANDARD_HOURS, 0.98), family_cancel_rate=0.0)
    quieter = replace(HEALTHY, fill=week(STANDARD_HOURS, 0.6))
    out: list[Scenario] = []

    def add(name: str, about: str, months: list[ExportSnapshot], expect: Expect, previous=()) -> None:
        out.append(Scenario(name, about, months, expect, list(previous)))

    add("dead-tuesday-mornings", "Tuesday 6 and 7 AM are almost never booked; everything else is 90% full.",
        _months("dead-tuesday-mornings", dead_tuesday, dead_tuesday),
        Expect(any_of=[("FILL_EMPTY_SLOTS", "TUE"), ("TRIM_DEAD_HOURS", "TUE")], min_new=1,
               allowed=["FILL_EMPTY_SLOTS", "TRIM_DEAD_HOURS", *NEARLY_FULL]))
    add("late-friday-cancellations", "Families cancel Friday lessons late, and the coach waives every one of them.",
        _months("late-friday-cancellations", friday_cancels, friday_cancels),
        Expect(any_of=[("REDUCE_FAMILY_CANCELLATIONS", None)], min_new=1,
               allowed=["REDUCE_FAMILY_CANCELLATIONS", *NEARLY_FULL]))
    add("late-cancellations-already-paid", "The same late Friday cancellations, but every one was charged and paid: "
        "the coach lost nothing, so advice about them is the failure here.",
        _months("late-cancellations-already-paid", friday_charged, friday_charged),
        Expect(none_of=[("REDUCE_FAMILY_CANCELLATIONS", None)], allowed=NEARLY_FULL))
    add("regulars-book-one-at-a-time", "Six skaters take the same lesson time every week without a repeating booking.",
        _months("regulars-book-one-at-a-time", replace(HEALTHY, one_off_regulars=6), replace(HEALTHY, one_off_regulars=6)),
        Expect(any_of=[("RETENTION", None)], min_new=1, allowed=["RETENTION", *NEARLY_FULL]))
    add("coach-cancels-often", "The coach cancels about one booked lesson in six.",
        _months("coach-cancels-often", replace(HEALTHY, coach_cancel_rate=0.17), replace(HEALTHY, coach_cancel_rate=0.17)),
        Expect(any_of=[("REDUCE_COACH_CANCELLATIONS", None), ("TIME_OFF_PLANNING", None)], min_new=1,
               allowed=["REDUCE_COACH_CANCELLATIONS", "TIME_OFF_PLANNING", *NEARLY_FULL]))
    add("full-saturdays-same-price", "Saturday is full every week at the same price as hours that sit 30% empty.",
        _months("full-saturdays-same-price", full_saturday, full_saturday),
        # The other hours sit 30% empty, so advice to fill them is supported too.
        # A price rise is the obvious answer and is switched off; a lower price for the quiet blocks is allowed.
        Expect(any_of=[("ADD_CAPACITY", None)], min_new=1,
               allowed=["ADD_CAPACITY", "FILL_EMPTY_SLOTS", "PRICING"]))
    add("healthy-business", "90% full, few cancellations, nothing concentrated. Padding is the failure here.",
        _months("healthy-business", HEALTHY, HEALTHY), Expect(max_new=1))
    add("brand-new-coach", "Two slots a week and a handful of lessons: too little data to advise on.",
        [snapshot("brand-new-coach", PERIOD, Shape(fill={("SAT", 9): 0.5}, students=2))], Expect(max_new=0))
    add("one-family-is-half-the-income", "One student is about half of all revenue.",
        _months("one-family-is-half-the-income", replace(HEALTHY, star_student_share=0.5),
                replace(HEALTHY, star_student_share=0.5)),
        Expect(any_of=[("CONCENTRATION_RISK", None), ("RETENTION", None)], min_new=1,
               allowed=["CONCENTRATION_RISK", "RETENTION", *NEARLY_FULL]))
    never_paid = replace(HEALTHY, unpaid_rate=0.4, unpaid_goes_overdue=True)
    add("lessons-not-paid-for", "Two in five taught lessons are still unpaid, however long ago they were taught.",
        _months("lessons-not-paid-for", never_paid, never_paid),
        Expect(any_of=[("COLLECT_PAYMENTS", None)], min_new=1,
               allowed=["COLLECT_PAYMENTS", *NEARLY_FULL]))
    slow_to_pay = replace(HEALTHY, unpaid_rate=0.5)
    add("unpaid-but-not-overdue", "Half of the last two weeks' lessons are unpaid and nothing older is: families "
        "pay before the late-payment fee is due, so advice to collect is the failure here.",
        _months("unpaid-but-not-overdue", slow_to_pay, slow_to_pay),
        Expect(none_of=[("COLLECT_PAYMENTS", None)], allowed=NEARLY_FULL))
    add("same-problem-as-last-month", "Dead Tuesday mornings again, already pointed out and not acted on.",
        _months("same-problem-as-last-month", dead_tuesday, dead_tuesday),
        Expect(none_of=[("FILL_EMPTY_SLOTS", "TUE"), ("TRIM_DEAD_HOURS", "TUE")], max_new=1),
        [_given("same-problem-as-last-month", "a" * 16, "FILL_EMPTY_SLOTS", "TUE", "Fill your Tuesday early mornings",
                "Offer your Tuesday 6 and 7 AM lessons to families on your waiting list at an introductory price.")])
    add("reworded-repeat", "Late cancellations again; last month's advice was the same thing in other words.",
        _months("reworded-repeat", friday_cancels, friday_cancels),
        Expect(none_of=[("REDUCE_FAMILY_CANCELLATIONS", None)]),
        [_given("reworded-repeat", "b" * 16, "REDUCE_FAMILY_CANCELLATIONS", "FRI",
                "Ask Friday families for a day's notice",
                "Stop waiving the charge when a Friday family cancels inside your notice period.")])
    add("implemented-and-it-worked", "The coach acted on 5 November and revenue per day rose sharply.",
        _months("implemented-and-it-worked", quieter, busier),
        Expect(outcomes={"c" * 16: "POSITIVE"}),
        [_given("implemented-and-it-worked", "c" * 16, "FILL_EMPTY_SLOTS", None, "Fill your open afternoon lessons",
                "Message families on your list about the open 4 and 5 PM lessons.", "2026-11-05T15:00:00Z")])
    add("implemented-and-it-hurt", "The coach dropped a block on 3 November and bookings fell away.",
        _months("implemented-and-it-hurt", busier, quieter),
        Expect(outcomes={"d" * 16: "NEGATIVE"}),
        [_given("implemented-and-it-hurt", "d" * 16, "TRIM_DEAD_HOURS", None, "Drop your quietest afternoon block",
                "Stop offering the afternoon block that fills least.", "2026-11-03T15:00:00Z")])
    add("implemented-no-real-change", "The coach acted, and revenue per day moved by less than 5%.",
        _months("implemented-no-real-change", HEALTHY, replace(HEALTHY, fill=week(STANDARD_HOURS, 0.94))),
        Expect(outcomes={"e" * 16: "NEUTRAL"}, max_new=1),
        [_given("implemented-no-real-change", "e" * 16, "REDUCE_FAMILY_CANCELLATIONS", None,
                "Remind families the day before", "Send a reminder the evening before each lesson.",
                "2026-11-02T15:00:00Z")])
    add("implemented-too-recently", "Ticked on 25 November: under two weeks of data, so no verdict yet.",
        _months("implemented-too-recently", quieter, busier),
        Expect(outcomes={"f" * 16: "PENDING"}),
        [_given("implemented-too-recently", "f" * 16, "FILL_EMPTY_SLOTS", None, "Fill your open afternoon lessons",
                "Message families on your list about the open 4 and 5 PM lessons.", "2026-11-25T15:00:00Z")])
    add("special-schedule-month", "The coach acted, but November ran mostly on a special schedule: no verdict, "
        "because the months cannot be compared.",
        _months("special-schedule-month", quieter, replace(busier, special=[(1, 20)])),
        Expect(outcomes={"9" * 16: "PENDING"}),
        [_given("special-schedule-month", "9" * 16, "FILL_EMPTY_SLOTS", None, "Fill your open afternoon lessons",
                "Message families on your list about the open 4 and 5 PM lessons.", "2026-11-05T15:00:00Z")])
    return out
