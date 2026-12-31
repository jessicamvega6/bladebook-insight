# The contract between BladeBook and bladebook-insights

Two things cross the line between the two systems, and nothing else does:

1. **The monthly export** — BladeBook writes it to S3, the insights service reads it.
2. **The insights API** — BladeBook invokes one Lambda to list insights and record what the coach did.

The code is the source of truth: `src/bladebook_insights/dto/export.py` and `dto/api.py`. This page says the
same thing in words, for whoever works on the BladeBook side.

## Stand-in keys

BladeBook's own IDs never leave it.

| Key | Value |
|---|---|
| `coachKey` | `sha256("bladebook-insights:v1:coach:" + coachId)`, 64 lower-case hex characters |
| `studentKey` | `sha256("bladebook-insights:v1:student:" + coachId + ":" + studentId)`, 64 lower-case hex characters |

In BladeBook these are `InsightsKeys.coach(coachId)` and `InsightsKeys.student(coachId, studentId)`.

## 1. The monthly export

- Bucket: `bladebook-insights-<env>-exports-<account>` (owned by the insights stack).
- One object per coach per month: `exports/v1/<YYYY-MM>/<coachKey>.json`.
- Then, last of all, `exports/v1/<YYYY-MM>/_manifest.json`. Its presence means the month is complete.
- A month is the coach's local calendar month (the profile's time zone).
- The reader **rejects the whole file** if it holds any field not listed here, any string outside the stated
  pattern, or a `coachKey`/`period` that does not match its object key. There is no free-text field. Names,
  emails, phone numbers, notes, block names, schedule names, BladeBook IDs and payment handles must never appear.
- **Every field shown is required, and none may be `null`.** The reader fills in nothing: a file that leaves a
  field out is rejected whole. A list with nothing in it is sent as `[]`. An exporter that cannot produce a
  field for one coach must skip that coach (and leave them out of the manifest), not send a partial file.

### Snapshot

```jsonc
{
  "schemaVersion": 1,
  "coachKey": "<64 hex>",
  "period": "2026-11",
  "timezone": "America/Chicago",          // IANA zone
  "currency": "USD",                      // USD | CAD
  "generatedAt": "2026-12-01T10:00:00Z",  // UTC, seconds, Z
  "settings": {                           // the coach's profile, as it is when the export runs
    "requiredNoticeHours": 24,            // a family cancelling with less notice owes the lesson
    "lateFeeEnabled": true,               // the late-payment fee (LatePaymentSettings.feeOn)
    "lateFeeMinor": 1000,                 // 0 when the fee is off
    "lateFeeAfterDays": 14                // 0 when the fee is off
  },
  "weeklySchedule": [                     // the normal schedule: one entry per stored block per weekday, so a block
                                          // with a time switched off in the middle is two entries with one seq
    { "weekday": "MON",
      "seq": 1,                           // the block's seq: the number its lesson times carry as blockSeq
      "start": "06:00", "end": "08:00", "lessonMinutes": 30,
      "priceMinor": 4500,                 // the price of one lesson, not of an hour
      "maxSkaters": 1,                    // 1, or 2 when the lesson can be shared
      "iceType": "BFSC_FREESTYLE" }       // BFSC_FREESTYLE | STICK_AND_PUCK | PUBLIC
  ],
  "specialSchedules": [                   // SCHEDULE#TEMP with tempKind SPECIAL that overlap the month
    { "startDate": "2026-11-23", "endDate": "2026-11-27", "blockCount": 3 }
  ],
  "timeOff": [                            // SCHEDULE#TEMP with tempKind TIME_OFF that overlap the month
    { "startDate": "2026-11-26", "endDate": "2026-11-27" }
  ],
  "lessonTimes": [                        // every LESSON# item dated in the month
    { "date": "2026-11-03", "start": "06:00", "durationMinutes": 30, "priceMinor": 4500,
      "maxSkaters": 1, "seatsTaken": 1,
      "status": "BOOKED",                 // OPEN | BOOKED | HELD
      "blockSeq": 1,                      // the lesson time's blockSeq: its block within the schedule in force that day
      "iceType": "BFSC_FREESTYLE" }
  ],
  "seats": [                              // every SEAT# item dated in the month, except INVITED ones
    { "date": "2026-11-03", "start": "06:00", "studentKey": "<64 hex>", "durationMinutes": 30,
      "shareMinor": 4500,                 // this skater's share of the lesson price (PriceShare)
      "status": "CHECKED_IN",             // BOOKED | CHECKED_IN | NO_SHOW
      "bookedAt": "2026-10-20T15:02:11Z", // the seat's joinedAt
      "paymentStatus": "PAID",            // UNPAID | PAID | WAIVED
      "recurringEveryWeeks": 1 }          // 0 for a single booking; else bookedIntervalWeeks, 1 to 4
  ],
  "cancellations": [                      // CANCELLED# lines with executionStatus EXECUTED whose lessonDate is in the month
    { "date": "2026-11-06", "start": "16:00", "studentKey": "<64 hex>", "durationMinutes": 30,
      "shareMinor": 4500,                 // the line's priceMinor
      "cause": "FAMILY",                  // FAMILY | COACH | TIME_OFF | SCHEDULE  (AttendanceService.cause)
      "cancelledAt": "2026-11-06T02:10:00Z",
      "noticeHours": 14,                  // whole hours, 0 to 9600; a longer notice is sent as 9600
      "charge": "UNPAID" }                // NONE | UNPAID | PAID | WAIVED: the line's charge, NONE when it has none
  ],
  "students": { "active": 14, "pending": 1 }   // counts only
}
```

How the reader uses the schedule fields (the rules BladeBook's owner gave on 2026-12-30):

- **Blocks.** A block has one lesson length and one price, and a day can hold several different blocks. Lesson
  times are grouped into a block by weekday, `blockSeq`, `durationMinutes` and `priceMinor`, never by clock hour.
  A slot the coach unselected has no lesson time, so it is never counted as offered. Neither is a `HELD` one.
- **Shared lessons.** At most two skaters, who split one price: `shareMinor` is each skater's part, as BladeBook
  works it out (`LessonTime.shareFor`). When one leaves in time the other's share is the whole price; when one
  leaves late the other keeps paying half and the leaver's cancellation carries the other half as its `charge`.
  The reader counts money once per lesson time: its loss is the price less the seats that remain and less what
  cancelled skaters still owe.
- **Late cancellations.** `charge` says whether a cancelled lesson is still owed. `UNPAID` and `PAID` count as
  revenue; `WAIVED` and `NONE` do not. A family cancellation is "late" when it has a charge; only one with
  `NONE` falls back to `noticeHours` below `settings.requiredNoticeHours`.
- **A block across its weekdays.** Lesson times with the same `blockSeq`, length and price are also added up
  over every weekday, because a block's price, length and sharing are set once for all its days.
- **Special schedules.** A lesson time dated inside a special schedule's range is left out of the per-block
  figures. A month with more than half its days inside one is treated as an exception and not compared.

Fields no metric reads yet. They are required like the rest, so they are known to be good when a metric
starts using them, and each says in `dto/export.py` what it was added for:

| Field | Added for |
|---|---|
| `weeklySchedule` (the whole list) | The normal schedule is one of the data sources named for the project. Meant for comparing the hours a coach plans to offer with the lesson times really offered, which `seq` makes possible: it ties each planned block to its lesson times. Today every metric works from `lessonTimes` |
| `iceType` (on `weeklySchedule` and `lessonTimes`) | Comparing prices and fill rates between kinds of ice |
| `seats[].bookedAt` | How far ahead families book, to tell a slot that fills at the last minute from one that fills early |
| `specialSchedules[].blockCount` | Telling a special schedule that has lessons from one with none |

Limits: money 0 to 1,000,000 minor units; `durationMinutes`/`lessonMinutes` 5 to 240; `maxSkaters` 1 to 2;
`seatsTaken` 0 to 2; `seq` 1 to 10,000; `blockSeq` 0 to 10,000; `recurringEveryWeeks` 0 to 4; `lateFeeMinor` 0 to 99,999,999;
`lateFeeAfterDays` 0 to 36,500; times `HH:MM`; dates `YYYY-MM-DD`; instants `YYYY-MM-DDTHH:MM:SS[.fff]Z`.

### Manifest

```json
{ "schemaVersion": 1, "period": "2026-11", "generatedAt": "2026-12-01T10:00:09Z", "coachKeys": ["<64 hex>", "..."] }
```

`coachKeys` lists exactly the coaches whose snapshot was written.

## 2. The insights API

BladeBook's `api-coach` invokes the Lambda `bladebook-insights-<env>-api` synchronously
(`lambda:InvokeFunction`, RequestResponse). There is no HTTP endpoint. The payload is one JSON object; the
answer is one JSON object. An answer with an `error` field is a failure.

`coachKey` always comes from the signed-in coach's token on the BladeBook side, never from the browser.

| Request | Answer |
|---|---|
| `{"action":"LIST","coachKey":K}` | the page, below |
| `{"action":"SET_IMPLEMENTED","coachKey":K,"insightId":I,"implemented":true}` | the changed insight |
| `{"action":"DISMISS","coachKey":K,"insightId":I}` | `{"dismissed":true}` |

`insightId` is 16 lower-case hex characters.

### The page

```jsonc
{
  "lastRunAt": "2026-12-01T13:02:44Z",   // null until the first run completes
  "lastRunPeriod": "2026-11",            // the month that run looked at; null with lastRunAt
  "noNewInsight": false,                 // true when the latest run finished and found nothing new
  "insights": [                          // newest first; dismissed ones are not returned
    {
      "insightId": "9f3c2a1b7d4e5f60",
      "period": "2026-11",
      "createdAt": "2026-12-01T13:02:44Z",
      "category": "FILL_EMPTY_SLOTS",    // FILL_EMPTY_SLOTS | TRIM_DEAD_HOURS | ADD_CAPACITY |
                                         // REDUCE_FAMILY_CANCELLATIONS | REDUCE_COACH_CANCELLATIONS | PRICING |
                                         // TIME_OFF_PLANNING | RETENTION | CONCENTRATION_RISK | COLLECT_PAYMENTS
      "target": { "weekday": "TUE", "startHour": 6,      // any may be null; startHour is the hour the block starts in
                  "blockSeq": 1 },                    // the block's seq in the weekly schedule; with no weekday,
                                                      // the insight is about the block on all its days
      "title": "Fill your Tuesday 6 AM lessons",          // up to 90 characters
      "recommendation": "…",             // up to 500
      "rationale": "…",                  // up to 700
      "estimatedMonthlyImpactMinor": 36000,              // may be null
      "evidence": [ { "key": "2026-11.blocks.TUE.0600-0800.utilization_pct", "value": 12.5 } ],
      "implemented": false,
      "implementedAt": null,
      "retainUntil": "2027-01-30T13:02:44Z",             // createdAt + 60 days
      "dismissible": false,              // true from retainUntil on: show the dismiss button only then
      "outcome": null                    // or the object below, once the coach has ticked the box
    }
  ]
}
```

The insights service never holds a block's name. BladeBook looks `blockSeq` up in the coach's weekly schedule
and adds `blockName` to what it sends its own page (`InsightsService.BlockNames`); a block no longer in the
schedule gets no name and the page shows the weekday and hour.

### Outcome

```jsonc
{
  "verdict": "POSITIVE",                 // POSITIVE | NEGATIVE | NEUTRAL | PENDING
  "explanation": "…",                    // up to 600 characters
  "baselinePeriod": "2026-11",
  "comparedPeriod": "2026-12",           // null while PENDING
  "baselineDailyRevenueMinor": 22200,    // null while PENDING
  "comparedDailyRevenueMinor": 25100,
  "changePct": 13.1,
  "assessedAt": "2027-01-01T13:01:10Z"
}
```

### Errors

```json
{ "error": "NOT_DISMISSIBLE", "message": "An insight can be dismissed 60 days after it was listed." }
```

| `error` | Means |
|---|---|
| `BAD_REQUEST` | the request did not match this contract |
| `NOT_FOUND` | no such insight for this coach (also for another coach's insight) |
| `NOT_DISMISSIBLE` | dismiss was asked for before `retainUntil` |
| `INTERNAL` | anything else; no detail is given |
