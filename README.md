# FlowForge GTM Analytics

An end to end analytics engineering project built on a simulated SaaS company.

- **What it is:** a fake SaaS company running in real tools, and the data pipeline behind it. It shows who sales should call, which customers might leave, and where revenue growth comes from. [See the live app](https://flowforge-account-hub.lovable.app)
- **Stack:** Python, SQL, dbt, BigQuery, GitHub Actions, HubSpot API, Stripe API, Lovable
- **dbt:** 14 models, a subscription history snapshot, and 8 tests that run daily
- **Reverse ETL:** account health, usage and new sales leads go back into HubSpot every day
- **A bug worth reading about:** a revenue test caught a $20 mismatch, which led back to duplicate accounts from a five day outage. The full story is under "Things discovered while building"

---

A Python simulator runs a fictional business called FlowForge inside real
tools (HubSpot free CRM and Stripe test mode). A separate pipeline then does
what a real data team would do: extract that data into BigQuery, model it with
dbt, and push the results back into the tools where sales and customer success
actually work.

The point of building it this way is that the data has real causes underneath
it. Accounts behave differently for reasons, so the models have something
genuine to discover rather than random noise to describe. Those reasons live
in a separate dataset the models cannot read, which means every model can be
checked against the truth afterwards instead of simply asserted.

---

## Repo layout

```
flowforge/      the dbt project (models, tests, snapshots, seeds, macros)
scripts/        the simulator, the extractor and reverse ETL
.github/        the daily GitHub Actions workflow
```

---

## The company

FlowForge is a fictional AI app builder sold to small and mid-sized teams.
Free users can upgrade themselves. Larger accounts go through sales.

### Plans

| Plan | Price per month | Seats | AI credits per month |
|---|---|---|---|
| Free | $0 | 1 | 50 |
| Pro | $20 | 3 | 500 |
| Team | $100 | 10 | 3,000 |
| Enterprise | $1,000 | 50 | 20,000 |

All plans are monthly and priced in USD. One `prompt_run` costs one credit.
Nobody starts on Enterprise: you only get there by winning a deal.

### Customer archetypes

Every simulated account is assigned a hidden archetype that drives how it
behaves. This is the "answer key" and the dbt models never see it.

| Archetype | Share | Employees | Behaviour |
|---|---|---|---|
| Ghost | 50% | 1 to 10 | Tries it on day one, then disappears. Stays on Free. |
| Power Solo | 20% | 1 | Heavy daily use, never invites anyone, upgrades to Pro. |
| Skeptic Exec | 15% | 100 to 500 | Logs in once or twice a week, often cancels. |
| Champion | 15% | 50 to 300 | Grows over time, invites teammates, hits limits, upgrades. |

Half of signups being Ghosts is deliberate. Most people who sign up for a free
tool never come back, and data where everyone is active would not be realistic.

### Product events

Five event types, generated daily per account according to its archetype:

`session_started`, `prompt_run` (costs 1 credit), `project_created`,
`teammate_invited`, `project_published`

Events carry an account domain and a user email, not a CRM id. That mirrors
real life, where the product database knows nothing about the CRM, and it is
why identity resolution matters in this project.

### How plan changes happen

Upgrades, downgrades and cancellations are not random. Every day the simulator
checks how much of its plan each account has used over the last 30 days:

- pushing against the limits (80%+ of credits, or over the seat limit) makes an
  upgrade possible, with the odds set by archetype
- gone quiet on a paid plan (under 15% of credits) makes a downgrade or a
  cancellation possible

This is the most important design choice in the simulator. It is what makes
usage genuinely predictive of what happens next, so a model that spots the
pattern is finding a real cause rather than a coincidence.

---

## Definitions

### Product Qualified Lead (PQL)

> A company is a PQL if it has **50 or more employees** and shows **at least 2
> of these 3 signals in the last 14 days**:
> - 3 or more active users
> - Used 80% or more of its monthly credits
> - Invited a new teammate

Reasoning: sales time is expensive, so only companies big enough to justify an
Enterprise contract are worth a human call. One signal can be a fluke, two
together is a pattern. Fourteen days is recent enough to reflect what is
happening now, long enough that one quiet week does not remove an account.

A 0 to 100 points score was deliberately rejected. Simple rules are easier to
defend when someone asks why a weighting is what it is.

### Account health

For paying customers only:

- **Red**: no activity in 14 days, or usage down by more than half versus the
  previous 14 days
- **Yellow**: usage down by more than 25%
- **Green**: everything else

Rules rather than a model, because customer success needs to know *why* an
account is red in order to do something about it.

Failed payments would be a strong third red signal, but every invoice in test
mode is paid because Stripe's test card always succeeds. Planting declines is
a Version 2 item.

### Account segment

`mart_account_overview` reduces all of the above to one label answering "what
should we do about this account?": churned, sales opportunity, at risk, watch,
dormant free, active free, healthy paying.

### Sales pipeline

1. Qualified PQL (created automatically by reverse ETL)
2. Discovery call
3. Trial
4. Proposal sent
5. Closed Won / Closed Lost

---

## Architecture

```
THE SIMULATED WORLD
  seed_world.py       creates the starting 200 companies
  generate_usage.py   backfills 30 days of product usage
  daily_simulate.py   moves the world forward one day, every day

  writes to:  HubSpot (companies, contacts, deals)
              Stripe  (customers, subscriptions, invoices)
              BigQuery flowforge_raw.raw_usage_events
              BigQuery flowforge_sim.sim_accounts  <- answer key, off limits

THE DATA TEAM
  extract.py          HubSpot + Stripe APIs -> BigQuery raw tables
  dbt run             staging -> intermediate -> marts
  dbt snapshot        records subscription changes over time
  reverse_etl.py      health, usage and PQL deals back into HubSpot
  Lovable app         the front end, reading BigQuery directly

DAILY, VIA GITHUB ACTIONS
  simulate -> extract -> dbt snapshot -> dbt run -> reverse ETL -> dbt test
```

### BigQuery layout

| Dataset | Contents |
|---|---|
| `flowforge_raw` | raw JSON from the APIs, plus product usage events |
| `flowforge_sim` | the answer key (hidden archetypes). Not declared as a dbt source. |
| `staging` | one cleaned, typed view per raw table |
| `intermediate` | joins and reusable logic |
| `marts` | the tables the app and reverse ETL read |
| `snapshots` | subscription history (slowly changing dimension) |
| `seeds` | plan reference data |

GCP project: `flowforge-509421`, location EU.

### The models

**Staging** (7 views, one per raw table): `stg_hubspot__companies`,
`stg_hubspot__contacts`, `stg_hubspot__deals`, `stg_stripe__customers`,
`stg_stripe__subscriptions`, `stg_stripe__invoices`,
`stg_product__usage_events`. Parsing, casting and renaming only, no decisions.

**Intermediate** (3 views):

- `int_account_identity`: which HubSpot company, Stripe customer and product
  domain are the same business
- `int_account_daily_usage`: one row per account per day
- `int_account_subscription`: current plan, price and status per account

**Marts** (4 tables):

- `mart_account_health`: red / yellow / green per paying account
- `mart_product_qualified_leads`: accounts worth a sales call
- `mart_revenue_movements`: weekly new, expansion, contraction and churn
- `mart_account_overview`: one row per account with everything: plan, MRR,
  usage, limits, lifetime revenue, tenure, health, PQL status and segment.
  This is what the app reads, and what any summary is aggregated from.

**Snapshot**: `snap_subscriptions` records plan, price and status changes over
time, so "what was this account paying last week?" is answerable.

**Seed**: `plans.csv` maps Stripe price ids to plan names, ranks, seat limits
and monthly credits.

### Tests

Eight dbt tests run at the end of the daily workflow:

| Model | Test | What it protects |
|---|---|---|
| `int_account_identity` | `unique`, `not_null` on company id | one row per company |
| `int_account_subscription` | `unique`, `not_null` on company id | one subscription row per company, so MRR isn't counted twice |
| `mart_account_overview` | `unique`, `not_null` on company id | one row per account in the table the app reads |
| `mart_account_overview` | `relationships` to `int_account_identity` | every account is a real company |
| `mart_revenue_movements` and `mart_account_overview` | `assert_revenue_reconciles` (custom) | latest ending MRR equals total current MRR |

The first seven check the shape of the data. The last one checks the meaning:
two models work out MRR in different ways, and they have to agree. It was
written after a $160 to $280 revenue gap, and has since caught a $20 one. Both
are described under "Things discovered while building".

---

## The app: FlowForge Account Hub

Live at **https://flowforge-account-hub.lovable.app**

A three page internal tool built in Lovable, reading live from BigQuery
through Lovable's native connector. There is no copy of the data and no sync
step: whatever the pipeline produced that morning is what the app shows.

**Accounts.** The landing page. Four KPI cards (MRR with ARR, active paying
accounts, PQLs, accounts at risk), each clickable to filter the table. Search,
filters for segment, health, plan, PQL only and active in the last 14 days,
and a table of every account with health pills, credit usage bars and a copy
button on each contact email.

**Account detail.** Everything about one account: health, plan and MRR in the
header, four headline stats, a 30 day daily usage chart with toggles for
credits, prompt runs and sessions, and grouped sections for contact, limits,
sales, usage, revenue and company.

**Revenue.** Weekly new, expansion, contraction and churned MRR as bars above
and below zero, with ending MRR as a line, plus the figures in a table.

### How it reads the data

- Only ever runs SELECT statements
- Always names specific columns, never `select *`, since BigQuery bills by
  bytes scanned
- Every query carries a `maximumBytesBilled` cap, so a runaway query fails
  rather than costing money
- The account table (a few hundred rows) is fetched once and filtered in the browser, so
  searching and filtering are instant and cost nothing
- Days since last active is calculated in the app from `last_active_date`,
  rather than read from a precomputed column. The date is a fact that never
  goes stale. "How many days ago" depends on today, so precomputing it in dbt
  freezes it until the next pipeline run
- No sample or fallback data anywhere. Sparse charts are real

---

## Design decisions

**Why simulate a world instead of downloading a dataset.** Static datasets
have no causes underneath them, so any "insight" is really just a description.
Here, hidden archetypes drive behaviour, which means a health score can be
checked against the truth afterwards rather than simply asserted.

**Why the answer key lives in a separate dataset.** `flowforge_sim` is
deliberately not declared as a dbt source, so no model can read it even by
accident. The marts are compared against it afterwards, in the BigQuery
console, never inside dbt.

**Why GitHub Actions and not Airflow.** Airflow is free but is a server to run
and maintain. For a handful of scripts once a day it is unnecessary
complexity. At scale, Airflow would be the right call.

**Why a hand-written extractor and not a managed connector.** BigQuery's
native HubSpot and Stripe connectors were evaluated. Both were in preview, the
Stripe one only transfers pre-generated reports rather than pulling fresh data,
and the HubSpot one requires a private app with scopes the free plan does not
have. Writing the extractor meant learning pagination, rate limits and load
strategies firsthand. In a job, a managed tool like Fivetran or Airbyte would
usually be the better default for standard sources.

**Why full refresh.** Every extract run pulls everything and replaces the
table. At a few hundred records it takes seconds, and a rerun can't leave
duplicates behind. The catch is that anything the source stops listing also
disappears from the raw table, which is how cancelled subscriptions went
missing (see "Stripe stops listing old cancelled subscriptions" below).
Incremental loading would be the answer at a much larger scale,
using each object's last-modified timestamp.

**Why there is a snapshot as well as full refresh.** Those are two different
jobs. Full refresh is the right way to load current state, but it means
yesterday's state is overwritten and gone. A dbt snapshot separately records
what changed, closing off the old row with a valid_to date and opening a new
one. Without it, revenue expansion and contraction would be unknowable, since
an account's previous price disappears the moment they upgrade.

**Why the snapshot runs before `dbt run`.** The snapshot reads
`int_account_subscription`, which is a view, and views always read live data.
So the snapshot can run before the models rebuild and still see today's
changes. Running it afterwards meant today's upgrades showed in the Accounts
MRR immediately but only reached the revenue model the next day, so the two
pages disagreed by a day.

**Why the app reads BigQuery directly.** The original plan was to sync marts
into Supabase for the app. Lovable turned out to have a native BigQuery
connector, which removed a whole step and means the app can never drift out
of date with the warehouse. One fewer moving part is one fewer thing to break.

**Why raw JSON in the warehouse (ELT, not ETL).** The extractor stays dumb: it
copies records whole into a `raw_json` column and adds an `extracted_at`
timestamp. All parsing and business logic happens in dbt, where it is version
controlled and testable. If a field turns out to be needed later, it is already
there and only a model has to change.

**Why staging is views and marts are tables.** Staging only renames and casts,
so there is no point storing a copy. Marts are read repeatedly by the app and
reverse ETL, so they are materialised.

**Why time is compressed.** Deals move a stage every few days rather than every
few weeks, and revenue movements are tracked weekly rather than monthly. Real
sales cycles and monthly reporting would need months of history before anything
showed up on a chart. The logic is identical either way.

**Why billing history starts at day zero.** Stripe does not allow billing that
already happened to be created retroactively, so revenue history begins when
the simulation began. Usage was backfilled 30 days. HubSpot and Stripe records
therefore all share a creation date, which is expected.

**Why usage is stored sparse, not dense.** `int_account_daily_usage` only has
rows for days where something happened. Health and PQL logic sums over date
windows, where a missing day naturally contributes zero, so the rows are not
needed. Dense would mean thousands of rows of zeros that every downstream
model would have to filter out. Filling gaps for charting is a presentation
concern and belongs in the mart that feeds the chart.

**Why usage is dated by `occurred_at`, not `ingested_at`.** Around 5% of
events arrive up to two days late. Business questions are about when usage
happened. Ingestion time matters for pipeline decisions like what to
reprocess, not for reporting.

**Why plan details live in a dbt seed.** `plans.csv` is small, static,
manually maintained reference data, and both the subscription model and the
PQL rule need it, so keeping it in one version controlled place beats
hardcoding a case statement in two models.

**Why unattributable events are dropped.** Around 3% of events have no account
domain and are excluded by an inner join in `int_account_daily_usage`. They
could be reported separately as a data quality metric.

**Why `is_active` is derived once.** Stripe has several statuses (active,
canceled, past_due, unpaid, trialing). Downstream models only care whether the
account is paying right now, so that rule is defined once in
`int_account_subscription` rather than repeated everywhere.

**Why MRR is two separate columns.** `monthly_amount_usd` is what a
subscription is worth, including cancelled ones, because that stays a true
historical fact. `current_mrr_usd` zeroes out anything inactive and is the
column to sum for actual revenue. Cancelled accounts carrying a price is the
kind of detail that quietly inflates a dashboard number for months.

**Why reverse ETL writes the company id onto each deal.** HubSpot associations
come back empty for this account, so each deal carries
`flowforge_company_id` as a property. That is what lets the script read
existing deals and skip accounts that already have one, instead of creating a
fresh deal every morning for the same 24 PQLs.

**Why company updates are batched.** HubSpot accepts 100 records per batch
call, so around 550 accounts is 6 API calls rather than 550. Faster, and much kinder
to the rate limit.

---

## Deliberately planted data problems

Real pipelines deal with messy data, so the simulator creates some on purpose.

| Problem | Where | Rate |
|---|---|---|
| Duplicate contacts under slightly different emails | HubSpot | ~5% |
| Events with no account domain | usage events | 3% |
| Events arriving up to 2 days late | usage events | 5% |
| Stripe customers with no link back to the CRM | Stripe | ~10% |
| Refunds | Stripe | not yet implemented |

The duplicates use variations like `john.smith@` and `johnsmith@` because
HubSpot rejects two contacts with the identical email, which is how duplicates
appear in real CRMs too.

---

## Things discovered while building

**HubSpot associations come back empty.** Contacts are not linked to companies
in the API response, so contacts are matched to companies on email domain
instead. This is realistic, since CRM associations are often missing or
unreliable, and it makes the identity resolution work more meaningful.

**Deleting a Stripe customer does not delete their subscriptions or invoices.**
Eleven subscriptions and invoices survived from early test runs as cancelled
records with no customer. Stripe keeps financial history on purpose. The rule
going forward: subscriptions and invoices whose customer no longer exists are
treated as test data and excluded downstream. They drop out naturally because
the models start from HubSpot companies.

**Two systems, two ideas of "delete".** HubSpot archives and hides records.
Stripe keeps the financial trail. Worth knowing before trusting either one's
record counts.

**Stripe moves fields between API versions.** The subscription reference on an
invoice now sits at `parent.subscription_details.subscription`, and
`current_period_start` and `current_period_end` live on the subscription item
rather than the subscription. Always inspect the JSON rather than assuming.

**HubSpot sends almost everything as text**, including numbers and dates, so
everything needs casting. It is also inconsistent: the last-modified property
is `hs_lastmodifieddate` on companies and deals but `lastmodifieddate` on
contacts.

**HubSpot keeps internal stage ids after renaming.** Deal stages come back as
`appointmentscheduled` and similar rather than the display names, so reverse
ETL has to write the internal id, not the label.

**Always left join events onto accounts, never inner join.** Accounts with no
events at all are exactly the ones most likely to churn. An inner join silently
drops them, which would hide the most important rows in a health report. This
showed up concretely: 50 Ghost accounts signed up before event tracking began
and have no events at all, so an inner join made them vanish entirely.

**Wrong JSON paths never error, they return NULL.** Every parsed column needs a
`count(*)` versus `count(column)` check before moving on. A typo in a metadata
path produced a column that was 100% empty and looked exactly like the planted
missing-link problem.

**Identity resolution worked on the planted problem.** 203 of 225 accounts
matched directly on the id Stripe stores in its metadata. The remaining 22 had
no link at all and were recovered by matching on company name, giving full
coverage.

**The health model was validated against the hidden archetypes.** Every
account flagged red was a Skeptic Exec, the archetype designed to go quiet
before cancelling, and no Champion or Power Solo was ever flagged red. Of the
five paying Skeptic Execs, four came out red or yellow. The model only ever
saw credit usage across two 14 day windows and never had access to the
archetypes.

**The PQL model found 24 leads, all of them Champions.** Zero false positives.
Champions are the archetype designed to grow, invite teammates and burn
through credits. Power Solos are excluded by the 50 employee rule and Ghosts
generate almost no usage, both of which is correct behaviour rather than luck.

**Two 14 day windows have to be equal length.** An earlier version compared
the last 14 days against a 16 day window, which makes usage look like it
dropped even when it was flat. That was fixed, but the windows are still one
day apart (15 and 14), see "Known limitations".

**A case statement cannot reference an alias defined in the same select.**
The fix is a separate CTE that does the coalescing first, which also keeps
the health rules readable.

**The first day of the daily simulator produced 19 upgrades.** Accounts had 30
days of backfilled usage but no chance to act on it until the simulator
started, so every account already over its limits rolled the dice at once.
It settles from the second day.

**The revenue model double counted every upgrade, and the app exposed it.**
The Revenue page showed ending MRR of $4,380 while the Accounts page showed
$3,820, a gap of exactly the $560 of expansion that week. The model counted
new MRR at each subscription's current price, so an account that started on
Pro and upgraded to Team was counted as $100 of new revenue, and then the
snapshot added the $80 upgrade on top. New MRR now uses the price a
subscription had the first time the snapshot recorded it, and free to paid
conversions count as new rather than expansion. Ending MRR now reconciles
exactly with total current MRR. That check is now a dbt test,
`assert_revenue_reconciles`, since two pages showing different totals is the
kind of thing nobody notices for months.

**Growth is coming from existing customers.** In the week of 28 September,
$1,680 of the MRR increase came from upgrades and only $320 from new
customers. That is what a product led business looks like, with accounts
growing into the product rather than sales bringing in new logos, and it is
the Champion behaviour designed into the simulator being picked up from the
outside.

**GitHub Actions cron is best effort.** The workflow is scheduled for 05:00
UTC but actually runs anywhere between late morning and early afternoon
Stockholm time. Scheduled jobs are queued, and delays of several hours are
common, especially at the top of the hour. Fine here. For anything time
critical a proper scheduler would be the right tool.

**Credit usage can go over 100%, on purpose.** FlowForge has soft limits: going
over a plan's credits isn't blocked, it just makes an upgrade likely. Early on
the app compared 14 days of usage against a monthly allowance, which mixed two
time spans. It now compares 30 days against the monthly allowance, matching
how the simulator decides upgrades, and shows "Over limit" with a capped bar.
The PQL rule still uses 14 days on purpose: burning 80% of a month's credits
in two weeks is a stronger signal.

**Lifetime revenue was $0 on many paying accounts, and that's correct.** Most
paying accounts started on Free and upgraded. Stripe adds the prorated
difference to the next invoice instead of charging straight away, so they
hadn't paid anything yet. MRR is committed revenue, lifetime revenue is cash
collected, and they're supposed to differ. $0 invoices from Free plans no
longer count as paid.

**An unpushed change broke the app.** A new `credits_used_30d` column was built
locally and the app started using it, but the change was never pushed. The
next scheduled run rebuilt the mart from the older code on GitHub, the column
disappeared, and the app failed with `Unrecognized name: credits_used_30d`.
Fixed by pushing and rebuilding locally, not by rerunning the workflow, since
that would have simulated a second day. GitHub is what the pipeline runs, so
changes get pushed as soon as they check out.

**The company name pool ran out.** Names are built from two word lists, which
gives 420 combinations. With 5 to 10 signups a day, the generator would have
looped forever once every name was taken. It now tries random combinations
first and falls back to adding a number, like `AsterAI2`, which always ends.

**Zero accounts at risk turned out to be mostly real, with one gap.** A few
weeks in, the health score showed no red accounts. Checking against the answer
key: 8 of 9 Skeptic Execs had already cancelled, and the paying base was 47
Champions, 69 Power Solos and 1 Skeptic Exec, so there wasn't much risk left
to flag. But one paying account was using about 3% of its plan and still
showed green, because the health rule only catches drops. A customer who was
always quiet never looks like they dropped. Adding a "usage below 15% of the
plan" rule, the same line the simulator uses for cancellations, is next.

**The pipeline failed for five days when the Google Cloud trial ended.** From
10 to 14 November every run failed with `403 Billing has not been enabled for
this project`. Without billing attached, the project dropped into BigQuery's
sandbox mode, which caps tables at 60 days, so appends to the usage events
table were rejected. The simulator had already made changes in Stripe and
HubSpot before crashing each day, so the source systems and the answer key
drifted apart. Fixed by attaching billing with a budget alert and checking no
table had picked up an expiry date. The five day gap in usage also makes
health look worse than reality for a couple of weeks afterwards: an outage
shows up in the data as a fake change in customer behaviour.

**Stripe stops listing old cancelled subscriptions.** In test mode, Stripe
deletes a cancelled subscription and its invoices after 30 days, so it stops
coming back from the API. Live mode doesn't do this. Full refresh then dropped it from the raw table too. The revenue model
took starts and cancellations from current subscriptions but upgrades from the
snapshot, so the upgrades stayed behind with nothing to cancel them out, and
ending MRR drifted $160 to $280 above the real total. The model now takes
everything from the snapshot, which keeps every version even after Stripe
forgets it.

**Missing subscriptions made churned accounts look healthy.** The same
vanished subscriptions left 16 churned accounts with an empty status. Null
isn't false, so they slipped past the churned rule and landed in "healthy
paying". A missing status now counts as not active.

**The outage left orphans that caused trouble two weeks later.** During the
billing outage the simulator created 35 companies in HubSpot and Stripe, then
crashed before saving them to the answer key. The name generator only checks
the answer key, so it later reused some of those names. Name matching then
linked one company to two Stripe customers, and the overview had 703 rows for
685 companies. The reconciliation test caught it as a $20 gap. The orphans were
removed with `cleanup_orphans.py`. The duplicates had also reached the
snapshot, where the next run failed with `UPDATE/MERGE must match at most one
source row`. That was fixed by backing up the snapshot and deleting the four
extra rows. The reconciliation test only said that something was off, not where,
which is why the `unique` tests exist now.

**Stripe cancels test subscriptions after 90 days.** This is Stripe's data
retention policy for test mode, and live subscriptions aren't affected. The
companies created in the first week all reached 90 days in the week of 21
December: 208 subscriptions worth $6,040 a month were cancelled at exactly 90
days old, against 6 real cancellations. Every test still passed, because
both revenue models agreed on the same wrong picture: reconciling proves the
numbers match each other, not that they make sense. It keeps happening as each
day's signups reach 90 days. Subscriptions can be excluded by hand, but only
50 at a time, so the simulator needs to handle it.

---

## Current state

As of 28 December 2026, about three months into the daily simulation:

| Segment | Accounts | Current MRR |
|---|---|---|
| Healthy paying | 121 | $6,500 |
| Sales opportunity (PQL) | 63 | $5,000 |
| Watch | 3 | $60 |
| At risk | 2 | $40 |
| Active free | 159 | $0 |
| Dormant free | 284 | $0 |
| Churned | 259 | $0 |

891 accounts and $11,600 MRR, up from 230 accounts and $2,720 on 29 September.

**The churned number isn't real customer behaviour.** MRR reached $15,680 in
the week of 14 December, then $6,460 churned in the week of 21 December, when
a normal week is under $400. Stripe cancels every test subscription 90 days
after it was created, and that week the first 200 companies hit that age. See
"Stripe cancels test subscriptions after 90 days" above.

### Early snapshot

29 September 2026, a few days into the daily simulation:

| Segment | Accounts | MRR |
|---|---|---|
| Sales opportunity (PQL) | 24 | $1,220 |
| Healthy paying | 34 | $1,160 |
| Watch | 7 | $300 |
| At risk | 2 | $40 |
| Churned | 5 | $180 (at time of cancellation) |
| Active free | 55 | $0 |
| Dormant free | 103 | $0 |

230 accounts, $2,720 MRR. 45% of accounts signed up and never came back, which
is the Ghost archetype behaving exactly as designed.

---

## Known limitations

**Name matching is easier here than in real life.** The fallback match works
because the simulator writes identical company names to HubSpot and Stripe.
Real data would have "EmberWorks", "Ember Works AB" and "emberworks" for the
same company, and would need normalising (lowercase, strip punctuation and
company suffixes) before matching.

**Active users is approximated from daily aggregates.** The PQL model takes
`max(active_users)` across 14 days rather than a true distinct count over the
window, so three people each using the product alone on different days counts
as one rather than three. Counting distinct users from the raw events would be
more accurate.

**Accounts younger than 28 days have an empty comparison window**, so their
health status is based on incomplete history.

**Revenue history starts when the simulation started.** Stripe does not allow
backdated billing, so week over week revenue comparisons only become
meaningful after a few weeks of the daily job running. All revenue movements
come from the snapshot, which only records changes from the day it was first
run.

**Churned MRR uses the plan price at cancellation, not at peak.** An account
that downgraded from Team to Pro before leaving is recorded as $20 of churn
rather than the $100 it once paid. The snapshot could give the more accurate
figure once it has enough history.

**The snapshot only sees one change per day.** If an account went free to pro
to team in a single day, the snapshot would capture free to team and lose the
middle step. Not an issue at this cadence, but it is why snapshot frequency
matters in real systems.

**The app's BigQuery connection runs as the project owner.** It connects with
the owner's Google account, so it technically has write access even though the
app only ever runs SELECT queries. The cleaner setup is a separate identity
with only BigQuery Data Viewer and Job User, so IAM itself blocks writes.
Overkill for a single person project, but it would be the right call at work.

**Health only catches drops, not accounts that were always quiet.** See "Zero
accounts at risk" above.

**The two health windows are 15 and 14 days.** `>= current_date() - 14`
includes today, so the recent window is one day longer than the previous one.
Small, but it nudges accounts towards green. Both should be exactly 14 days.

**The daily simulator isn't safe to rerun.** It appends events and makes
changes in Stripe and HubSpot, so running it twice in a day doubles that day's
activity. Rerunning a failed workflow means rerunning it too. The fix is to
skip the run if today already has events.

**Reverse ETL never closes deals.** A PQL that later churns keeps its open
deal, and a company with any deal, even Closed Lost, never gets a new one.

**The name generator only checks the answer key.** A company that exists in
HubSpot or Stripe but not in the answer key can have its name reused, and name
matching could then link one company to two customers. The `unique` tests would
catch it, but it should be prevented at the source.

**Tests run after reverse ETL.** If a test caught bad data, it would already be
in HubSpot. Switching to `dbt build` before reverse ETL fixes that.

**Usage has a gap from 10 to 14 November** from the billing outage.

**Today shows as zero on the usage chart** until the pipeline runs, since the
day isn't over. The chart should end at yesterday or mark today as partial.

---

## Scope

### Version 1

- All four archetypes, all four plans
- Three questions answered: who should sales call, which paying customers are
  about to leave, and where revenue growth is coming from
- Planted problems 1 to 3
- Reverse ETL creating PQL deals and pushing account data into HubSpot
- One Lovable app

### Version 2 (later)

- Refunds and failed payments, the latter as a churn signal
- Deal funnel and expansion candidate analysis
- The simulator playing the sales rep, moving deals through stages
- Customer success onboarding route for Skeptic Execs
- Lost reasons and competitor analysis
- Alerts and annual billing

---

## Status

**Done**

- Seed script creating 200 companies across HubSpot, Stripe and the answer key
- Cleanup script to reset the world
- 30 day usage backfill (~31,700 events)
- Extract script with pagination for both APIs
- Seven dbt staging models, three intermediate models, four marts
- Plan reference data as a dbt seed
- Subscription history as a dbt snapshot
- Daily simulator: usage, upgrades, downgrades, cancellations, new signups
- Reverse ETL: 14 account fields written to every company, plus automatic
  deal creation for new PQLs with duplicate prevention
- Health and PQL models validated against the hidden archetypes
- GitHub Actions running the whole pipeline every morning
- Revenue double count found and fixed, with both pages reconciling
- FlowForge Account Hub, a three page Lovable app reading BigQuery live

- App published at https://flowforge-account-hub.lovable.app
- Credit usage on 30 days, soft limits, $0 invoices excluded
- Company name generator that can't run out
- Recovered from the November billing outage
- Revenue model rebuilt on the snapshot, so it survives Stripe dropping old
  cancelled subscriptions
- Eight dbt tests: grain, relationships and revenue reconciliation
- Orphan records from the outage cleaned up

**Next**

- dbt documentation: descriptions for models and columns
- Replace test subscriptions before Stripe's 90 day limit, without counting the
  switch as churn and new revenue
- A test that warns when weekly churn is far above normal
- `dbt build` before reverse ETL, so a failed test stops bad data reaching
  HubSpot
- A "usage below 15% of the plan" rule in the health score
- Make the daily simulator safe to rerun, and pin package versions
- Stop name matching from picking Stripe customers that already matched by id,
  and check new names against HubSpot too
- The simulator playing the sales rep, so deals move through the pipeline

---

## Scripts

| Script | What it does |
|---|---|
| `scripts/seed_world.py` | Creates the starting 200 companies. Run once. |
| `scripts/cleanup_seed.py` | Deletes everything the seed created. |
| `scripts/cleanup_orphans.py` | Finds and removes HubSpot and Stripe records missing from the answer key. Asks before deleting. |
| `scripts/generate_usage.py` | Backfills 30 days of usage events. Run once. |
| `scripts/daily_simulate.py` | Moves the world forward one day. |
| `scripts/extract.py` | Pulls HubSpot and Stripe into BigQuery. |
| `scripts/reverse_etl.py` | Pushes marts back into HubSpot. |
| `scripts/trial_script.py` | The first smoke test: one company in HubSpot, one customer in Stripe. |

## Running it locally

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Then create `.env` with the HubSpot service key, Stripe test key, the four
Stripe price ids, the path to the GCP service account key, and the BigQuery
project and dataset names.

```bash
python scripts/seed_world.py        # once
python scripts/generate_usage.py    # once

# then daily, in this order
python scripts/daily_simulate.py
python scripts/extract.py
cd flowforge && dbt snapshot && dbt run && dbt test && cd ..
python scripts/reverse_etl.py
```

Order matters: the snapshot reads views, so it can run first and capture
today's changes before the marts rebuild. Reverse ETL reads the marts, so it
has to come after `dbt run`.

Locally the tests run before reverse ETL, which is the safer order. The daily
workflow still runs them last, and changing that is on the "Next" list.

## Stack

Python, SQL, dbt, Google BigQuery, HubSpot API, Stripe API, GitHub Actions,
Lovable.