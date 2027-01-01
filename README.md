# bladebook-insights

A monthly agent that studies a skating coach's BladeBook data (normal schedule, special schedules, time off,
cancellations by coach and by families, booked lessons) and suggests a few changes likely to raise their lesson
revenue. It runs outside BladeBook, on AWS, with models on Amazon Bedrock. BladeBook shows the results on the
coach's Insights page.

- **Tutorial** (what was built, why, the easy-to-miss details, how it was deployed): `docs/tutorial/index.html`
- **The contract with BladeBook** (export format and API): `docs/contract.md`
  Every export field is required, none may be null and none has a default; fields no metric reads yet are
  listed there with what each was added for
- **The BladeBook side** lives in the BladeBook repo, branch `feature/insights`: `InsightsExportJob` (the export),
  `core/insights` + `InsightsController` (the endpoints), `web/src/coach/pages/Insights.tsx` (the page)

## How BladeBook's schedule shapes the figures

These rules came from BladeBook's owner (2026-12-30) and replaced assumptions the first build got wrong:

- **Figures are per block, never per clock hour.** A day holds blocks; a block has one lesson length and one
  price, and its lessons run back to back. Blocks on one day can differ, so they are compared by hourly rate.
- **A shared lesson earns what a private one earns.** At most two skaters split one price. Money is counted once
  per lesson time. A skater who leaves in time costs nothing (the other pays the whole price); one who leaves
  late owes their half, and it is a loss only if the coach waives it. This follows BladeBook's code, which
  differs from the owner's first description.
- **A block is one row per weekday, plus one total across its weekdays.** A block with a time switched off in
  the middle is still one row. Price, lesson length and sharing are set once for all a block's days, so advice
  about those is judged on the total (`get_block_totals`).
- **Block names never leave BladeBook.** An insight carries the block's number; BladeBook adds the coach's own
  name for it when it draws the page.
- **A late cancellation is income.** A family that cancels inside the notice period owes the lesson unless the
  coach waives it. Owed and paid ones count as revenue; a cancellation is a loss only when less comes in for
  that lesson time than its price. "Late" is read from the cancellation's own charge, decided when it was made.
- **Held and unselected times are not on offer.** Neither counts against the fill rate.
- **Special schedules are exceptions.** Their dates are left out of the per-block figures, and a month with
  more than half its days under one is not compared with other months: its verdicts stay "pending".
- **A repeating booking** (every 1 to 4 weeks) is worth more than the same lessons booked one at a time.
- **The agent may only suggest what a coach can change:** a block's hours, lesson length, price, whether it
  can be shared, and the late-payment fee. The notice period is fixed.
- **Price rises are switched off.** There are no local rates to judge a realistic amount against. The
  instructions forbid them and a wording check drops any that get through (see G-17).

## How it works

```
BladeBook (its own AWS stack)                      bladebook-insights (this repo's stack)
─────────────────────────────                      ──────────────────────────────────────
sched-insights-export, 1st 4:00 AM ──PutObject──▶  S3  exports/v1/<month>/<coachKey>.json
  one file per coach, no names, no IDs             + _manifest.json (written last)
                                                        │
                                                   EventBridge Scheduler, 1st 7:00 AM
                                                        ▼
                                                   dispatcher Lambda ─▶ SQS (one message per coach)
                                                        ▼
                                                   worker Lambda: the LangGraph agent
                                                     analyst (Claude Opus) ⇄ tools ─▶ dedupe (Claude Haiku)
                                                        ▼
api-coach ───────lambda:InvokeFunction──────────▶  api Lambda ◀──▶ DynamoDB (insights, runs)
  GET/PUT/DELETE /api/coach/insights
Insights page: last checked, checkbox, dismiss
```

Each month, per coach: load up to three months of exports, let the agent investigate through tools that return
totals (never rows), check what it submits, drop anything the coach has already been told, store the rest. For
each insight the coach ticked as done, compare revenue per day before and after and record a verdict.

## Layout

```
src/bladebook_insights/
  controller/   Lambda handlers: api, dispatch, worker. Thin.
  service/      run_service (one monthly run), insight_service (list / tick / dismiss),
                metrics_service (every number), outcome_service (the verdict), dispatch_service
  repository/   ports (interfaces), s3_exports, dynamo, memory (tests and evals)
  dto/          export (what BladeBook may send), insight (what is stored), api (what BladeBook gets back)
  agent/        graph (LangGraph), tools, guardrails, prompts, models, state, context
  config/       settings (environment variables)
evals/          scenarios (the dataset), synth (data generator), graders, run, reference_analyst
infra/          AWS CDK (TypeScript): one stack, tests, the Lambda bundle build
scripts/        seed_synthetic_export.py
tests/          pytest
```

## Run it locally

Needs Python 3.13 and Node 24. Tests that touch DynamoDB use DynamoDB Local on port 8000 and are skipped if it
is not running.

```sh
python3.13 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/pytest                 # 230 tests
.venv/bin/ruff check .
cd infra && npm ci && npm run typecheck && npm test    # 11 infrastructure tests, two of them cdk-nag on the synthesized stack
```

## Evals

`evals/scenarios.py` is the dataset: 18 synthetic coaches, each with a planted pattern (dead Tuesday mornings,
late Friday cancellations the coach waives, the same cancellations already paid for where advice is the failure,
regulars who book one lesson at a time, lessons unpaid but not yet overdue where advice to collect is the
failure, a healthy business where the right answer is nothing, a repeat of last
month, implemented insights that helped, hurt, did nothing, are too recent to judge, or fall in a month run on
a special schedule) and what a good run does.

```sh
.venv/bin/python -m evals.run --models reference        # free; checks the dataset and graders, not the agent
AWS_PROFILE=bladebook-dev .venv/bin/python -m evals.run --models bedrock --judge   # the real agent; costs money
AWS_PROFILE=bladebook-dev .venv/bin/python -m evals.run --models bedrock --analyst us.amazon.nova-pro-v1:0
```

Code grades what code can check (right kind of advice about the right day, nothing in a category the
scenario's figures do not support, no price rise, no repeats, right verdict, no contact details or ids in the
text, evidence cited). With `--judge`, a model from a different vendor (Amazon
Nova) scores each insight for being specific, grounded in the figures, and plainly written. The judge is shown,
for the reported month, everything the analyst's eight data tools return (summary, blocks, block totals,
cancellations, pricing, students, payments, time off) and the insight with its cited evidence; it is not shown the
analyst's instructions, its conversation or the scenario's expected answer, and it sees no earlier month, so a
cited figure for another month is taken as given. Scores from before the judge saw more than the summary are not
comparable with later ones. A scenario fails if
the judge leaves any insight ungraded, if any one insight scores under 3 on "grounded", or if the average is
under 3.5. Reports are written
to `evals/reports/`.

## CI/CD

`.github/workflows/ci.yml` and `codeql.yml` run on every pull request, on every push to `main`, and weekly.
`main` is protected: changes arrive by pull request, and every check below must pass on an up-to-date branch.

| Check | What it is |
|---|---|
| Lint and SAST (ruff) | Style, plus Bandit's security rules (the `S` set in `pyproject.toml`) |
| CodeQL | SAST over the Python service, the TypeScript infrastructure and the workflow files |
| Tests and API fuzzing | pytest with DynamoDB Local, so no repository test is skipped. `tests/test_api_fuzz.py` is the dynamic check: generated requests against the API handler. There is no HTTP endpoint for a web scanner to crawl |
| Infrastructure | Type check, stack tests, and cdk-nag on the synthesized stack |
| Agent evals | The eval set on scripted models. Proves the dataset, graders and run service agree; says nothing about a real model |
| AI agent scan | Semgrep's `p/ai-best-practices` rules, and Agentic Radar's scan of the LangGraph graph and its tools. Either fails the build on a finding. Radar's report is linked from the pull request's checks ("Agentic Radar report"). It lists the agent's tools by their `@tool` decorator and raises a finding for a ready-made tool of a risky kind (a shell or code interpreter, web search, a document loader, another model); it does not judge what the agent's own tools do |
| Dependency audit | pip-audit on the pinned Lambda bundle, `npm audit` on the infrastructure |
| Dependency review | Blocks a pull request that adds a dependency with a known high-severity advisory |
| Secret scan | gitleaks over the whole history |

Not in the pipeline: an attack run against the live agent (prompt injection, jailbreaks). It needs a model
that answers, and none does yet (G-1).

**Deploy.** The `deploy-dev` job runs `cdk deploy` after every check passes on `main`. It is off until the
repository variable `AWS_DEPLOY_ROLE_ARN` holds a role in the dev account that trusts GitHub's OIDC provider
for this repository and may assume the CDK bootstrap roles. It has never run.

## Deploy

```sh
aws sso login --sso-session bladebook
cd infra && npm ci && npm test
npx cdk diff   bladebook-insights-dev --profile bladebook-dev
npx cdk deploy bladebook-insights-dev --profile bladebook-dev    # add -c alarmEmail=you@example.com for alarm emails
```

Deploy this stack before BladeBook's: BladeBook's stack grants itself access to this stack's bucket and API
function by their fixed names (`infra/lib/config.ts`).

Run a month by hand:

```sh
aws lambda invoke --function-name bladebook-insights-dev-dispatcher --cli-binary-format raw-in-base64-out \
  --payload '{"period":"2026-11"}' out.json --profile bladebook-dev
```

## State of the build (2026-12-30)

| | |
|---|---|
| Insights service code, 223 tests, lint | Done, passing |
| Infrastructure, 11 tests, cdk-nag | Done, passing |
| Deployed to dev (`bladebook-insights-dev`, account 793581837527, us-east-1) | Done |
| API, dispatcher, queue, storage verified in dev | Done |
| **The agent run against real Bedrock models** | **Not done. Blocked: see G-1** |
| **Evals against real models** | **Not run. Blocked: see G-1** |
| BladeBook side (export job, three endpoints, Insights page) | Built and tested on the local branch `feature/insights` of the BladeBook repo (backend 1,636 tests, web 534, infra 215, all passing). Not pushed, not merged, not deployed. See G-2 |

## Gaps & shortcuts

What this build leaves out (**gaps**) or fakes (**shortcuts**). Writing a gap down doesn't count as building it.

### Gaps (left out)

| ID | What |
|---|---|
| G-1 | **No model has ever answered.** The dev AWS account cannot call any Bedrock model: Anthropic's one-time use-case form has not been submitted for the account, and its Bedrock quotas for Amazon Nova and Claude Haiku are zero. The deployed worker reaches the Bedrock call and is refused (`AccessDeniedException: anthropic.claude-opus-5-6 is not available for this account`); the run is recorded as FAILED, as designed. So the prompts, the tool loop on real models, the duplicate checker, the Bedrock guardrail and the judge are **untested against a real model**, and no real eval score exists. Everything else is tested with scripted models. |
| G-2 | **BladeBook is not wired up in any environment.** The export job (`sched-insights-export`), the three `api-coach` endpoints and the Insights page exist on the local branch `feature/insights` of the BladeBook repo (worktree `BladeBook/.claude/worktrees/insights`). The branch is not pushed, merged or deployed, so nothing exports real data and no coach can see an Insights page. Dev was exercised with synthetic exports only. BladeBook's call to the deployed API function and the export job's write to the real bucket have never been run; each side is tested against a hand-written copy of `docs/contract.md`, and no shared test fails if the two drift apart. BladeBook's own README lists its side's gaps (G-52 to G-58, SC-30). |
| G-3 | **"Profit" is lesson revenue only**: the price of every seat not cancelled, plus every late cancellation the family owes or has paid. No costs such as ice fees, and the late-payment fee itself is not counted. An insight that raises revenue and raises costs more would be judged positive. |
| G-4 | **The outcome verdict cannot prove cause.** It compares revenue per calendar day in the insight's month with the latest month, with a ±5% neutral band. It does not correct for how many Saturdays each month has, the season, days off, price changes or anything else that changed at the same time. Two identical months can differ by a few percent on calendar alone. |
| G-5 | **Numbers written in an insight's text are not checked.** The guardrail verifies that every cited evidence key is a number the code really computed, and the page shows those values from code. A wrong figure typed into the recommendation or rationale would pass. Only the eval judge looks at that, against every figure the tools return for the reported month; nothing checks it in production. |
| G-6 | **No hard dollar cap.** Spend is bounded by turns per run (14), tokens per reply, two concurrent runs, one run per coach per month and two attempts. There is no AWS Budget or automatic shut-off. |
| G-7 | **Alarms notify nobody by default.** The three alarms post to an SNS topic that has no subscriber unless the stack is deployed with `-c alarmEmail=…`. It was not. |
| G-8 | **Deleting a coach in BladeBook deletes nothing here.** Their exports stay until the 400-day lifecycle removes them and their insights stay indefinitely. The data has no names or BladeBook IDs, but there is no erase path. |
| G-9 | **Stand-in keys are plain SHA-256 hashes, with no secret.** They are hashes of random UUIDs, so they cannot be reversed by guessing; but someone who already holds BladeBook's list of coach or student IDs could recompute the keys. A keyed hash (HMAC with a secret in Secrets Manager) would close that. |
| G-10 | **The agent's conversation is not kept.** Only counts and token totals are logged, to keep data out of logs. So there is no record of why a given insight was produced beyond its cited evidence, and no tracing. |
| G-11 | **A late export is not picked up automatically after six hours.** If BladeBook's export has not landed by 1:00 PM on the 1st, the schedule gives up, an alarm fires, and someone must start the month by hand. |
| G-12 | **The eval set is small and synthetic.** 18 generated scenarios, one run each (no repeat runs to measure variation), one judge model, no real coach's data, and no human-labelled examples. |
| G-13 | **Dev only.** No prod environment is defined, and there is no CI pipeline for this repo. |
| G-14 | **Dependencies are pinned by version, not by hash** (`infra/requirements-lambda.txt`). |
| G-15 | **Dates in insights are UTC.** "60 days" and "implemented at" are measured in UTC, not the coach's time zone, so the dismiss button can appear up to a day early or late by the coach's clock. The two-week minimum before a verdict has the same looseness. |
| G-16 | **One currency per coach is assumed.** A coach who changed currency mid-history would have months compared as if they were the same currency. |
| G-17 | **Price rises are blocked by wording, not by meaning.** The instructions forbid them, and the guardrail drops an insight whose title or action reads like one ("raise your price", "charge more"). An unusual phrasing would pass, and the reason text is not checked live (the eval grader does check it). No local-rate benchmark exists; building one (a location on the coach profile, a median per area with a minimum group size) was discussed and deferred, and would need a legal check before it suggested prices. |
| G-18 | **"Only what the coach can change" is an instruction, not a check.** Apart from price rises, nothing in code stops advice the coach cannot act on in BladeBook, such as changing the notice period. |
| G-19 | **Blocks are rebuilt from lesson times.** Lesson times are grouped by weekday, `blockSeq`, length and price. A block changed mid-month shows as two rows (BladeBook applies a price increase only to lessons further out than the notice period, so this is expected for a while after any increase). A row's hours span a switched-off time without saying so. Special-schedule dates are recognised from the ranges still stored when the export runs, so a special schedule deleted before then is treated as normal weeks. |
| G-20 | **A late cancellation's status is read once.** The export records owed, paid or waived as it stands on the 1st. One waived or paid afterwards is not corrected in that month's figures. Cancellations from before BladeBook recorded charges count as not owed. |
| G-21 | **The exception-month rule is blunt.** More than half the days under a special schedule makes the month an exception; the 50% is a choice, not a measurement. An insight whose baseline or latest month is an exception stays "pending" instead of being compared with a different month. |
| G-22 | **"Regulars without a repeating booking" is a one-month guess:** the same weekday and time in at least three weeks of the month. A skater who comes every two weeks without a repeat is missed. |
| G-23 | **Lessons longer than an hour and mixed lesson lengths have no eval scenario.** Unit tests cover the block figures for them; every synthetic coach in the eval set teaches 30-minute lessons in one-hour blocks. |
| G-24 | **Shared lessons trust BladeBook's split.** The reader takes each skater's share as sent and does not recompute it. No synthetic coach in the eval set shares lessons; unit tests cover the cases. |
| G-25 | **A block's name is matched by number only.** BladeBook looks the insight's block number up in the weekly schedule as it is today. A block deleted since shows no name. A block number in a special schedule is a different block, but special-schedule dates are kept out of block insights, so this should not arise; nothing enforces it. If the schedule cannot be read, the page shows the insight without a name and reports nothing. |
| G-26 | **The agent is asked, not made, to give a block number.** The guardrail refuses a number that is not one of the month's blocks, but an insight about a block that omits the number passes and shows without a name. |
| G-27 | **Every analyst turn pays full price for the whole conversation.** The model keeps nothing between turns, so the instructions, the tool descriptions and every earlier tool result are sent again each time: one eval scenario on Nova Pro took 5 turns and about 30,000 input tokens against under 2,000 output. Two things to do, in this order. First, ask the analyst in its instructions to request all the figures it needs in one turn, which cuts the number of turns. Second, add prompt caching to the analyst call in `agent/graph.py`, so the unchanged start of the conversation is billed at the cached rate; check the model's minimum cacheable size first, and measure both with the token counts in an eval report. |

### Shortcuts (faked for now)

| ID | What |
|---|---|
| SC-1 | **Tests use scripted models.** `ScriptedChatModel` plays back prepared replies; no test calls Bedrock. |
| SC-2 | **`evals.run --models reference` is not the agent.** It is a rule-based stand-in that proves each scenario's pattern can be found and that the graders work. Its 18/18 says nothing about the real agent. |
| SC-3 | **Dev runs on generated data.** `scripts/seed_synthetic_export.py` uploads synthetic months. It overwrites a month's manifest, so it must not be used in an environment with real exports. |
