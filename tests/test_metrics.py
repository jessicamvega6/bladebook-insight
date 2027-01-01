from bladebook_insights.dto.export import ExportSnapshot
from bladebook_insights.service import metrics_service as metrics

A, B, C = "a" * 40, "b" * 40, "d" * 40
TUESDAYS = ["2026-11-03", "2026-11-10", "2026-11-17", "2026-11-24"]
FRIDAYS = ["2026-11-06", "2026-11-13", "2026-11-20", "2026-11-27"]


def month(lesson_times=(), seats=(), cancellations=(), time_off=(), special=(), notice=24, fee=True) -> ExportSnapshot:
    return ExportSnapshot.model_validate({
        "schemaVersion": 1, "coachKey": "c" * 40, "period": "2026-11", "timezone": "America/Chicago",
        "currency": "USD", "generatedAt": "2026-12-01T05:00:00Z",
        "settings": {"requiredNoticeHours": notice, "lateFeeEnabled": fee, "lateFeeMinor": 1000 if fee else 0,
                     "lateFeeAfterDays": 14 if fee else 0},
        "weeklySchedule": [],
        "specialSchedules": [{"startDate": a, "endDate": b, "blockCount": 1} for a, b in special],
        "timeOff": [{"startDate": a, "endDate": b} for a, b in time_off],
        "lessonTimes": list(lesson_times), "seats": list(seats), "cancellations": list(cancellations),
        "students": {"active": 2, "pending": 0}})


def slot(date, start, status, price=4000, minutes=30, block=1, skaters=1, taken=None):
    return {"date": date, "start": start, "durationMinutes": minutes, "priceMinor": price, "maxSkaters": skaters,
            "seatsTaken": (1 if status == "BOOKED" else 0) if taken is None else taken, "status": status,
            "blockSeq": block, "iceType": "BFSC_FREESTYLE"}


def seat(date, start, student=A, share=4000, paid="PAID", every=0, minutes=30):
    return {"date": date, "start": start, "studentKey": student, "durationMinutes": minutes, "shareMinor": share,
            "status": "CHECKED_IN", "bookedAt": "2026-10-20T15:00:00Z", "paymentStatus": paid,
            "recurringEveryWeeks": every}


def cancel(date, cause, notice, student=A, start="06:00", share=4000, charge="NONE", at="2026-11-01T00:00:00Z"):
    return {"date": date, "start": start, "studentKey": student, "durationMinutes": 30, "shareMinor": share,
            "cause": cause, "cancelledAt": at, "noticeHours": notice, "charge": charge}


def blocks(data) -> dict:
    taken: set[str] = set()
    return {metrics.block_key(row, taken): row for row in metrics.block_utilization(data)}


def test_revenue_is_the_seats_that_were_not_cancelled_and_held_times_are_not_offered():
    data = month(
        [slot("2026-11-03", "06:00", "BOOKED"), slot("2026-11-03", "06:30", "OPEN"), slot("2026-11-03", "07:00", "HELD")],
        [seat("2026-11-03", "06:00")], [cancel("2026-11-03", "FAMILY", 50, start="06:30")])
    summary = metrics.summary(data)
    assert summary["revenue_minor"] == 4000 and summary["daily_revenue_minor"] == 133
    assert (summary["lessons_offered"], summary["lessons_booked"], summary["lessons_held_back"]) == (2, 1, 1)
    assert summary["utilization_pct"] == 50.0 and summary["open_lesson_value_minor"] == 4000
    assert summary["lost_to_family_cancellations_minor"] == 4000 and summary["lessons_never_booked"] == 0


def test_a_block_is_one_row_however_its_lessons_fall_across_clock_hours():
    # A 6:00-8:15 block of 45-minute lessons: its three lesson times start in two different clock hours.
    starts = ["06:00", "06:45", "07:30"]
    data = month([slot(day, start, "BOOKED" if start != "07:30" else "OPEN", price=6000, minutes=45)
                  for day in TUESDAYS for start in starts],
                 [seat(day, start, share=6000, minutes=45) for day in TUESDAYS for start in starts[:2]])
    rows = blocks(data)
    assert list(rows) == ["TUE.0600-0815"]
    row = rows["TUE.0600-0815"]
    assert (row["offered"], row["booked"], row["never_booked"], row["start_hour"]) == (12, 8, 4, 6)
    assert (row["lesson_minutes"], row["price_minor"], row["hourly_rate_minor"]) == (45, 6000, 8000)
    assert row["utilization_pct"] == 66.7 and row["revenue_minor"] == 48000 and row["open_value_minor"] == 24000


def test_two_blocks_on_one_day_stay_apart_and_are_compared_by_hourly_rate_not_lesson_price():
    # Morning: 30-minute lessons at $45. Afternoon: 60-minute lessons at $90. The same rate per hour.
    data = month([slot(day, "06:00", "BOOKED", price=4500, block=1) for day in TUESDAYS]
                 + [slot(day, "16:00", "OPEN", price=9000, minutes=60, block=2) for day in TUESDAYS])
    rows = blocks(data)
    assert list(rows) == ["TUE.0600-0630", "TUE.1600-1700"]
    assert rows["TUE.0600-0630"]["hourly_rate_minor"] == rows["TUE.1600-1700"]["hourly_rate_minor"] == 9000
    pricing = metrics.pricing(data)
    assert (pricing["distinct_hourly_rates"], pricing["distinct_lesson_lengths"]) == (1, 2)
    assert pricing["full_block_hourly_rate_minor"] == pricing["quiet_block_hourly_rate_minor"] == 9000


def test_every_offered_time_ends_one_of_four_ways_so_an_empty_block_is_not_mistaken_for_an_unwanted_one():
    # Friday 6 AM: three times booked then cancelled by families, one by the coach. Tuesday 6 AM: never booked.
    data = month([slot(day, "06:00", "OPEN") for day in FRIDAYS + TUESDAYS],
                 cancellations=[cancel(day, "FAMILY", 30) for day in FRIDAYS[:3]] + [cancel(FRIDAYS[3], "COACH", 20)])
    rows = blocks(data)
    friday, tuesday = rows["FRI.0600-0630"], rows["TUE.0600-0630"]
    assert friday["utilization_pct"] == tuesday["utilization_pct"] == 0.0  # the fill rate cannot tell them apart
    assert (friday["never_booked"], friday["open_after_family_cancelled"], friday["open_after_coach_cancelled"]) == (0, 3, 1)
    assert (tuesday["never_booked"], tuesday["open_after_family_cancelled"]) == (4, 0)
    for row in rows.values():
        assert row["offered"] == (row["booked"] + row["never_booked"] + row["open_after_family_cancelled"]
                                  + row["open_after_coach_cancelled"])


def test_a_late_cancellation_the_family_owes_is_revenue_and_a_waived_one_is_a_loss():
    data = month([slot(day, "06:00", "OPEN") for day in FRIDAYS],
                 cancellations=[cancel(FRIDAYS[0], "FAMILY", 3, charge="PAID"),
                                cancel(FRIDAYS[1], "FAMILY", 5, charge="UNPAID"),
                                cancel(FRIDAYS[2], "FAMILY", 2, charge="WAIVED"), cancel(FRIDAYS[3], "FAMILY", 90)])
    summary, found = metrics.summary(data), metrics.cancellation_breakdown(data)
    assert summary["revenue_minor"] == summary["revenue_from_late_cancellations_minor"] == 8000
    assert summary["lost_to_family_cancellations_minor"] == 8000  # the waived one and the one with enough notice
    assert (found["family_inside_notice_period"], found["family_with_enough_notice"]) == (3, 1)
    assert found["late_owed_and_paid"] == {"count": 1, "value_minor": 4000}
    assert found["late_owed_not_yet_paid"] == {"count": 1, "value_minor": 4000}
    assert found["late_waived_by_coach"] == {"count": 1, "value_minor": 4000} and found["late_waived_pct"] == 33.3
    row = blocks(data)["FRI.0600-0630"]
    assert (row["late_cancellations_charged"], row["revenue_minor"], row["booked"]) == (2, 8000, 0)


def test_late_is_measured_against_the_coachs_own_notice_period():
    data = month(cancellations=[cancel(FRIDAYS[0], "FAMILY", 30)], notice=48)
    assert metrics.cancellation_breakdown(data)["family_inside_notice_period"] == 1
    assert metrics.cancellation_breakdown(month(cancellations=[cancel(FRIDAYS[0], "FAMILY", 30)]))[
        "family_inside_notice_period"] == 0


def test_one_skater_leaving_a_shared_lesson_costs_the_coach_nothing():
    # A $60 lesson shared by two: B cancels, A stays and now pays the whole price.
    shared = month([slot(FRIDAYS[0], "06:00", "BOOKED", price=6000, skaters=2, taken=1)],
                   [seat(FRIDAYS[0], "06:00", A, share=6000)],
                   [cancel(FRIDAYS[0], "FAMILY", 90, student=B, share=3000)])
    assert metrics.summary(shared)["revenue_minor"] == 6000
    assert metrics.summary(shared)["lost_to_cancellations_minor"] == 0
    assert metrics.cancellation_breakdown(shared)["lesson_times_that_lost_money_by_family"] == 0
    # Both cancel, B first at half the price and then A at the whole of it: the loss is one lesson, not $90.
    both = month([slot(FRIDAYS[0], "06:00", "OPEN", price=6000, skaters=2)],
                 cancellations=[cancel(FRIDAYS[0], "FAMILY", 90, student=B, share=3000, at="2026-11-01T00:00:00Z"),
                                cancel(FRIDAYS[0], "FAMILY", 80, student=A, share=6000, at="2026-11-02T00:00:00Z")])
    assert metrics.summary(both)["lost_to_family_cancellations_minor"] == 6000
    assert metrics.cancellation_breakdown(both)["lesson_times_that_lost_money_by_family"] == 1


def test_a_skater_who_leaves_a_shared_lesson_late_owes_their_half_and_only_a_waived_half_is_lost():
    # A late leave does not make the lesson private: the one who stays keeps paying half.
    def lesson(charge):
        return month([slot(FRIDAYS[0], "06:00", "BOOKED", price=6000, skaters=2, taken=1)],
                     [seat(FRIDAYS[0], "06:00", A, share=3000)],
                     [cancel(FRIDAYS[0], "FAMILY", 3, student=B, share=3000, charge=charge)])
    owed, waived = metrics.summary(lesson("UNPAID")), metrics.summary(lesson("WAIVED"))
    assert (owed["revenue_minor"], owed["lost_to_cancellations_minor"]) == (6000, 0)
    assert (waived["revenue_minor"], waived["lost_to_family_cancellations_minor"]) == (3000, 3000)
    assert metrics.cancellation_breakdown(lesson("WAIVED"))["lesson_times_that_lost_money_by_family"] == 1


def test_a_cancellation_with_a_charge_is_late_whatever_the_notice_period_is_now():
    # Decided when it was cancelled, under a 48-hour notice period; the coach's setting has since gone back to 24.
    data = month(cancellations=[cancel(FRIDAYS[0], "FAMILY", 30, charge="PAID"), cancel(FRIDAYS[1], "FAMILY", 30)])
    found = metrics.cancellation_breakdown(data)
    assert (found["family_inside_notice_period"], found["family_with_enough_notice"]) == (1, 1)


def test_a_block_with_a_time_switched_off_in_the_middle_is_still_one_row():
    # Mondays 6:00-8:00 with 7:00 switched off: BladeBook stores two pieces with the same block number.
    mondays = ["2026-11-02", "2026-11-09", "2026-11-16", "2026-11-23", "2026-11-30"]
    data = month([slot(day, start, "BOOKED") for day in mondays for start in ("06:00", "06:30", "07:30")])
    rows = blocks(data)
    assert list(rows) == ["MON.0600-0800"]
    assert (rows["MON.0600-0800"]["offered"], rows["MON.0600-0800"]["block_seq"]) == (15, 1)


def test_a_block_is_also_added_up_across_the_weekdays_it_runs_on():
    # Block 1 runs Tuesday and Friday at one price; block 2 is a different block on Tuesday afternoons.
    data = month([slot(day, "06:00", "BOOKED") for day in TUESDAYS] + [slot(day, "06:00", "OPEN") for day in FRIDAYS]
                 + [slot(day, "16:00", "OPEN", price=9000, minutes=60, block=2) for day in TUESDAYS],
                 [seat(day, "06:00") for day in TUESDAYS])
    totals = metrics.block_totals(data)
    assert list(totals) == ["B1", "B2"]
    one = totals["B1"]
    assert (one["weekdays"], one["offered"], one["booked"], one["never_booked"]) == (2, 8, 4, 4)
    assert (one["utilization_pct"], one["revenue_minor"], one["hourly_rate_minor"]) == (50.0, 16000, 8000)
    assert totals["B2"]["weekdays"] == 1 and totals["B2"]["lesson_minutes"] == 60
    # A price changed part-way through the month: the block is two rows, never one row at a blended price.
    changed = month([slot(TUESDAYS[0], "06:00", "OPEN"), slot(TUESDAYS[1], "06:00", "OPEN", price=3500)])
    assert list(metrics.block_totals(changed)) == ["B1", "B1-2"]


def test_a_cancelled_time_that_was_booked_again_is_not_a_loss():
    data = month([slot(FRIDAYS[0], "06:00", "BOOKED")], [seat(FRIDAYS[0], "06:00", B)],
                 [cancel(FRIDAYS[0], "FAMILY", 90, student=A)])
    assert metrics.summary(data)["lost_to_cancellations_minor"] == 0
    assert blocks(data)["FRI.0600-0630"]["booked"] == 1


def test_time_off_and_schedule_changes_count_against_the_coach_even_though_the_times_are_gone():
    data = month(cancellations=[cancel(FRIDAYS[0], "TIME_OFF", 240), cancel(FRIDAYS[1], "SCHEDULE", 240),
                                cancel(FRIDAYS[2], "COACH", 20)])
    found = metrics.time_off(data)
    assert (found["bookings_cancelled_by_coach"], found["bookings_cancelled_by_time_off"],
            found["bookings_cancelled_by_schedule_change"], found["bookings_cancelled_one_at_a_time"]) == (3, 1, 1, 1)
    assert found["lost_to_coach_cancellations_minor"] == 12000 and metrics.block_utilization(data) == []


def test_cancellations_split_by_cause_and_never_name_a_student():
    data = month(cancellations=[cancel(FRIDAYS[0], "FAMILY", 3, start="06:00"),
                                cancel(FRIDAYS[0], "FAMILY", 30, start="06:30"),
                                cancel(FRIDAYS[0], "FAMILY", 100, start="07:00"), cancel("2026-11-09", "COACH", 20),
                                cancel("2026-11-09", "TIME_OFF", 0, start="06:30")])
    found = metrics.cancellation_breakdown(data)
    assert found["by_cause"]["FAMILY"] == {"count": 3} and found["family_by_weekday"] == {"FRI": 3}
    assert found["students_with_3_or_more_family_cancellations"] == 1
    assert A not in str(found)


def test_special_schedule_dates_are_kept_out_of_the_block_rows_and_can_make_the_month_an_exception():
    lessons = [slot(day, "06:00", "BOOKED") for day in TUESDAYS]
    week = month(lessons, special=[("2026-11-09", "2026-11-15")])
    assert blocks(week)["TUE.0600-0630"]["offered"] == 3  # the Tuesday inside the special schedule is left out
    found = metrics.time_off(week)
    assert (found["special_schedule_days"], found["special_schedule_lessons_offered"]) == (7, 1)
    assert found["exception_month"] == "no"
    assert metrics.summary(week)["lessons_offered"] == 4  # the month's totals still count it
    most = month(lessons, special=[("2026-10-20", "2026-11-16")])
    assert metrics.is_exception_month(most) and metrics.summary(most)["exception_month"] == "yes"
    assert not metrics.is_exception_month(month(lessons, special=[("2026-11-01", "2026-11-15")]))  # exactly half


def test_regulars_who_book_one_lesson_at_a_time_are_counted_and_repeating_skaters_are_not():
    data = month(seats=[seat(day, "06:00", A) for day in TUESDAYS[:3]]            # a regular, booked one at a time
                 + [seat(day, "06:30", B, every=1) for day in TUESDAYS]           # on a weekly repeat
                 + [seat(TUESDAYS[0], "07:00", C), seat(FRIDAYS[0], "07:00", C)])  # no habit
    found = metrics.students(data, None)
    assert found["regulars_without_a_repeating_booking"] == 1
    assert found["lessons_by_regulars_without_a_repeating_booking"] == 3
    assert (found["students_with_a_repeating_booking"], found["repeating_lesson_pct"]) == (1, 44.4)
    assert A not in str(found)


def test_a_booking_that_repeats_less_often_than_weekly_is_shown_on_its_block():
    data = month([slot(TUESDAYS[0], "06:00", "BOOKED"), slot(TUESDAYS[1], "06:00", "OPEN"),
                  slot(TUESDAYS[2], "06:00", "BOOKED"), slot(TUESDAYS[3], "06:00", "OPEN")],
                 [seat(TUESDAYS[0], "06:00", every=2), seat(TUESDAYS[2], "06:00", every=2)])
    row = blocks(data)["TUE.0600-0630"]
    assert (row["utilization_pct"], row["booked_on_2_to_4_week_repeat"], row["never_booked"]) == (50.0, 2, 2)


def test_students_are_counted_not_listed():
    before = month(seats=[seat("2026-11-03", "06:00", A), seat("2026-11-03", "06:30", B)])
    now = month(seats=[seat("2026-11-03", "06:00", A, share=9000), seat("2026-11-04", "06:00", C, share=1000,
                                                                       paid="UNPAID")], fee=False)
    found = metrics.students(now, before)
    assert (found["new_students"], found["lapsed_students"], found["retention_pct"]) == (1, 1, 50.0)
    assert found["top_student_revenue_share_pct"] == 90.0 and found["unpaid_value_minor"] == 1000
    assert found["late_payment_fee"] == "off" and A not in str(found)


def test_time_off_days_are_clipped_to_the_month():
    assert metrics.time_off_days(month(time_off=[("2026-10-28", "2026-11-02"), ("2026-11-02", "2026-11-03")])) == 3


def test_unpaid_is_split_into_overdue_and_the_normal_wait_for_payment():
    # Exported at 05:00 UTC on 1 December, which is still 30 November for the coach. With the fee due after
    # 14 days, a lesson on 16 November is exactly 14 days old and not overdue yet; one on the 15th is.
    data = month(seats=[seat("2026-11-03", "06:00", A, paid="UNPAID"), seat("2026-11-15", "06:00", B, paid="UNPAID"),
                        seat("2026-11-16", "06:00", B, paid="UNPAID"), seat("2026-11-24", "06:00", C, paid="UNPAID"),
                        seat("2026-11-04", "06:00", C), seat("2026-11-05", "06:00", C, paid="WAIVED")],
                 cancellations=[cancel("2026-11-06", "FAMILY", 2, A, charge="UNPAID"),
                                cancel("2026-11-27", "FAMILY", 2, C, charge="UNPAID"),
                                cancel("2026-11-07", "FAMILY", 2, C, charge="PAID"),
                                cancel("2026-11-09", "FAMILY", 2, C, charge="WAIVED")])
    found = metrics.payments(data)
    assert (found["as_of"], found["overdue_after_days"], found["late_payment_fee"]) == ("2026-11-30", 14, "on")
    assert found["unpaid"] == {"count": 6, "value_minor": 24000}
    assert found["overdue"] == {"count": 3, "value_minor": 12000}
    assert found["not_yet_overdue"] == {"count": 3, "value_minor": 12000}
    assert (found["lessons_overdue"]["count"], found["lessons_not_yet_overdue"]["count"]) == (2, 2)
    assert (found["late_cancellations_overdue"]["count"], found["late_cancellations_not_yet_overdue"]["count"]) == (1, 1)
    assert (found["oldest_unpaid_days"], found["students_with_overdue_payments"]) == (27, 2)
    assert found["overdue_pct_of_revenue"] == metrics._pct(12000, metrics.revenue_minor(data))
    assert A not in str(found) and B not in str(found)


def test_with_the_late_fee_off_payment_is_overdue_after_two_weeks_and_nothing_owed_is_all_zeroes():
    data = month(seats=[seat("2026-11-03", "06:00", A, paid="UNPAID"), seat("2026-11-24", "06:00", A, paid="UNPAID")],
                 fee=False)
    found = metrics.payments(data)
    assert (found["late_payment_fee"], found["overdue_after_days"]) == ("off", metrics.OVERDUE_DAYS_WITHOUT_FEE)
    assert (found["overdue"]["count"], found["not_yet_overdue"]["count"]) == (1, 1)
    empty = metrics.payments(month(seats=[seat("2026-11-03", "06:00", A)]))
    assert empty["unpaid"] == empty["overdue"] == {"count": 0, "value_minor": 0}
    assert (empty["oldest_unpaid_days"], empty["overdue_pct_of_revenue"]) == (0, 0.0)
