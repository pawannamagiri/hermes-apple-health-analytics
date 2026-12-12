# Hermes Apple Health Analytics

[![CI](https://github.com/pawannamagiri/hermes-apple-health-analytics/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/pawannamagiri/hermes-apple-health-analytics/actions/workflows/ci.yml)
[![Release v1.0.0](https://img.shields.io/badge/release-v1.0.0-blue)](https://github.com/pawannamagiri/hermes-apple-health-analytics/tree/v1.0.0)
[![License MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB)](#develop-and-review)
[![Hermes 0.23.6+](https://img.shields.io/badge/Hermes-0.23.6%2B-7354AC)](#set-up-in-a-private-profile)

Ask Hermes how last night's sleep compares with your usual nights, whether higher exercise volume tends to precede lower recovery scores, or how your recorded fitness has changed over 90 days. This standalone Python plugin calculates the numbers on the Hermes host and returns versioned JSON through one tool, `health_analytics`.

By default it reads Apple Health data through the official [Hermes Mobile connector](https://hermesagent.com/marketplace/hermes-mobile-app-connector). Profiles already using [Hermes Conduit](https://github.com/kaishi00/hermes-conduit-notifier) can explicitly select their synced summaries instead. No particular watch, data export, new server, API key or extra Python package is required. Available measurements depend on the phone, sources and permissions.

This plugin supports Apple Health only. Hermes Mobile on Android uses Health Connect, which this plugin does not support. Health Connect's RMSSD and Apple Health's SDNN are different measures of heart rate variability (HRV). See [Android Health Connect data types](https://developer.android.com/health-and-fitness/health-connect/data-types) and [Apple HealthKit SDNN](https://developer.apple.com/documentation/healthkit/hkquantitytypeidentifier/heartratevariabilitysdnn).

**These are nonclinical estimates for adults.** The scores are independent of WHOOP. A score of 80 is neither a probability nor a medical assessment. See [Methods](docs/METHODS.md) for equations, evidence and limitations.

## Set up in a private profile

1. Use Hermes Agent with the official `hermes-mobile-app-connector` 2.0.3 or compatible, enabled in the same profile. This release targets Hermes ≥0.23.6 and has been exercised on Hermes 0.23.6 and 1.0.1. If missing, install the connector with `hermes plugins install hermes-mobile-app-connector`.
2. In Hermes on iPhone, open Settings → Device Access, select that agent and grant Health **read** access only for desired categories. Allow the corresponding reads in Apple Health. Keep Health write access off unless another workflow needs it.
3. Review and install the plugin in the same profile. The local install below assumes a clean checkout and the default profile. For a named profile, replace the first path with `$HOME/.hermes/profiles/NAME` using the existing profile's exact directory. This explicitly selects the destination for both the files and the enable command. The copy stops if the plugin directory exists.

```sh
export HERMES_HOME="$HOME/.hermes"
dest="$HERMES_HOME/plugins/hermes-apple-health-analytics"
test -d "$HERMES_HOME" &&
  mkdir -p "$HERMES_HOME/plugins" &&
  mkdir "$dest" &&
  cp -R plugin.yaml __init__.py health_analytics skills LICENSE "$dest/" &&
  hermes plugins enable hermes-apple-health-analytics
```

For a public GitHub release, use `hermes plugins install pawannamagiri/hermes-apple-health-analytics --ref FULL_COMMIT_SHA --enable`. Replace `FULL_COMMIT_SHA` with the reviewed 40-character commit. After catalog acceptance, the shorter command is `hermes plugins install hermes-apple-health-analytics`.

4. Check that `mobile_device` is enabled for the intended private surface in `hermes tools`. Start a new session. The bundled skill is `hermes-apple-health-analytics:analytics`. Ask “Use health_analytics for my sleep score last night. Which inputs were missing?” or “Compare my estimated VO₂ max over the last 90 days.”

To stop using the tool, run `hermes plugins disable hermes-apple-health-analytics` and start a new session. Revoke sharing separately in the selected phone app. Disabling this plugin leaves the connector and its other tools available.

### Optional Conduit source

If you already sync Apple Health to this profile through Conduit, you can analyze the last sync while your phone is offline. Use Hermes 1.0.1 with `conduit_push` enabled and the `conduit` toolset available in the private session. In place of steps 1 and 2, enable Health sharing in Conduit for that same profile. After installation, run `hermes plugins config hermes-apple-health-analytics` in a terminal and set Source to `conduit`. You can also merge this setting into the profile's `config.yaml`, preserving other entries.

```yaml
plugins:
  entries:
    hermes-apple-health-analytics:
      settings:
        source: conduit
```

Reload the plugin or restart the relevant Hermes process after a source change, then open a new session. Set `source` back to `mobile` to return to the default. The manifest's Mobile dependency is advisory. The tool uses one configured source per profile. A model cannot select another source in a call, and a failed read never causes fallback.

Conduit requires a main conversation with a session ID. The plugin refuses delegated and detached runs. Check the sync timestamp before using recent data. A sync older than 24 hours adds `stale_sync`. A daily request beyond the most recently synced date returns `date_not_synced`. You can request an earlier date explicitly. Timing comparisons require a valid pair of bedtime and wake timestamps with UTC offsets. Nightly totals remain usable without those timestamps. Daily effort aggregates cannot be assigned to individual workouts.

## Pick the smallest query

| Kind | Read categories | Result |
|---|---|---|
| `sleep` | Sleep | Sleep score, target, continuity, deep and REM comparisons, timing consistency, seven-night shortfall and net debt, and a next-night scenario |
| `heart_rate_dip` | Sleep and heart rate | Estimated overnight percentage change, waking and overnight means, and hourly coverage |
| `overnight` | Sleep, heart rate and HRV when available | Mean overnight heart rate, median SDNN, coverage and Conduit personal baselines |
| `recovery` | Resting heart rate, HRV, sleep. Add respiratory rate and wrist temperature with `include_vitals: true` | Relative autonomic score, signal weights, baselines, differences and sleep context |
| `vitals` | Respiratory rate and wrist temperature, or just the selected metric | Daily values, prior medians, quartiles, differences and coverage |
| `strain` | Exercise minutes, active energy. A selected heart rate reference adds workouts and resting heart rate. Detailed workout readings require a separate Conduit opt-in | Activity-volume rank, optional workout load, 7 vs 21 day comparison and optional heart rate zones |
| `workouts` | Workouts | Sessions starting that day, duration, mean/peak HR and effort × minutes when available |
| `trend` | One metric | Distribution, coverage and change between first and last thirds, optional observed daily points |
| `patterns` | Sleep, exercise minutes | Weekend vs weekday sleep, duration variability and associations with the next sleep duration and efficiency |
| `score_history` | Sleep, daily heart signals or activity according to the requested score | Historical sleep, recovery or strain scores and their measurement basis |
| `changes` | One raw trend metric | Two weeks compared separately with four earlier weeks |
| `balance` | Daily heart signals and exercise minutes, or recorded workouts with a selected maximum heart rate | Load and next-day recovery, with paired coverage and rank correlations |

Daily questions default to today. History ends yesterday by default. Supply an inclusive ISO `date` and a device-matching IANA `timezone` when needed. Without a zone, Mobile uses the server calendar for the request and Conduit uses the synced device calendar. The phone groups buckets in its own zone. If a request fails with `time_zone_mismatch`, use the device's zone in a fresh request.

Each of these examples is a separate tool request.

```json
{"kind":"sleep","date":"2026-01-31","timezone":"America/Chicago","target_hours":8}
```

```json
{"kind":"trend","metric":"vo2_max","days":90}
```

```json
{"kind":"patterns","days":28}
```

- `target_hours` overrides the **base goal** for one sleep, recovery or sleep score history request (4–12 hours). The tool applies any eligible debt adjustment itself. Sleep has zero weight in the recovery score.
- `trend` and `patterns` accept 7–90 `days` (default 28). Both `trend` and `changes` require a `metric` from `sleep`, `exercise_minutes`, `active_energy`, `steps`, `heart_rate_variability`, `resting_heart_rate`, `respiratory_rate`, `vo2_max` or `wrist_temperature`. Use `series: true` for individual dates in `trend` or `score_history`.
- With multiple eligible devices, supply the intended `device_id` in a private session. A connector device listing may include other shared categories and device names. Results are never mixed across phones. Select an Apple Health device. The connector does not certify the underlying measurement method.

### Check changes over time

The following requests default to yesterday. Supply a closed local end date if a sync is behind. A day without a reading stays missing.

| Question | Tool arguments |
|---|---|
| How have my recovery scores changed over four weeks? | `{"kind":"score_history","metric":"recovery"}` |
| What was each night's sleep score last week? | `{"kind":"score_history","metric":"sleep","days":7,"series":true}` |
| Has my resting heart rate stayed above its usual range? | `{"kind":"changes","metric":"resting_heart_rate"}` |
| How does my exercise volume relate to next-day recovery? | `{"kind":"balance"}` |
| Compare recorded workout load with next-day recovery using my saved peak. | `{"kind":"balance","use_profile_peak":true}` |

Choose `score_history` for `sleep`, `recovery` or `strain` over 7–54 days (default 28). Each day uses its own preceding observations. The selected fixed sleep goal applies to the whole request. Automatic goals are recomputed per night. A change in available signals can change what a score measures. See `basis_counts` and `mixed_bases`. The tool withholds the trend difference when the basis changes. For sleep, check `fallback_target_n` and `incomplete_debt_n` for dates with a default goal or insufficient debt history. Use `trend` for up to 90 days of a raw metric.

Use `changes` with a single raw trend metric. Two successive seven-day medians must both be above the prior upper quartile or both below the lower quartile for a sustained shift. Sparse data or a flat reference can prevent this comparison.

`balance` matches 28 days of activity to the following days' recovery scores. It separates days scored with both heart signals from days scored with only one. In exercise mode it also checks seven-day totals. For cardiovascular load, explicitly select a maximum or saved peak using the same options as `strain`. A day without a recorded workout cannot establish a rest day. Check sample counts. Even a strong association cannot establish causality or prescribe a training load. See [methods and limitations](docs/METHODS.md#longitudinal-analytics).

### Save a sleep goal

To use the same goal across sessions, set `sleep_goal_hours` under `plugins.entries.hermes-apple-health-analytics.settings` in the private profile's `config.yaml`. Use a number from 4 to 12 in decimal hours. For example, `sleep_goal_hours: 8.25` means 8 hours 15 minutes. Hermes stores the setting in plain text and includes the goal in sleep, sleep history and recovery results. The plugin does not send it to either connector or sync it with another app.

Omit `target_hours` to use the saved goal. The returned `target.source` identifies a saved goal as `profile`. Sleep history uses `target_source` and reports the fixed `target_hours`. To restore automatic estimation, remove `sleep_goal_hours`. Historical requests use the current goal across the window. To repeat a calculation after changing your goal, pass the original fixed base goal as `target_hours` with the same observations. Keep the settings unchanged while a Mobile request is pending. Changing goal mode can change the requested dates and require a fresh query.

### Understand a sleep score

Starting with version 0.6.0, the duration component compares time asleep with `scoring_target.value`. The tool adds one seventh of the **previous** seven nights’ net deficit to the base goal, up to a total of 12 hours. If any of those nights is missing, it uses the base goal alone and returns `incomplete_window`. Check `scoring_target.prior_n`, `prior_debt` and `extra` for the coverage, prior deficit and applied adjustment.

For example, a base goal of 8 hours and a previous deficit of 3½ hours give a scoring target of 8½ hours. Sleeping 7 hours yields a duration component of 82.35. With 90% efficiency the combined score is 83.5. This is a heuristic for tracking sleep against a goal. A change in algorithm version or history coverage can change the score even for identical sleep durations.

### Compare deep and REM sleep

Ask “How did my deep and REM sleep compare with my usual nights?” The same `sleep` request returns recorded durations in `details` and personal comparisons in `stage_comparison`. No additional permissions or requests are needed.

For each stage, compare its share of the night's classified sleep with the median and middle 50% of your usable nights over the previous 28 days. `delta_pp` is the difference in percentage points. For example, a share of 15% against a median of 18% gives −3 percentage points. The comparison requires at least 14 earlier nights with complete staging. A partial night can still show recorded minutes even when its share is unavailable.

Stage estimates have zero score weight. The [methods and evidence](docs/METHODS.md#deep-and-rem-comparisons) explain why a difference from your own history cannot establish poor sleep quality.

### Compare sleep continuity

Ask “How much awake time did I record last night compared with usual?” The same `sleep` request returns `continuity` with awake minutes, recorded awake segments when available through Conduit, and sleep efficiency. Each measure has its own median based on at least 14 usable nights in the preceding 28 days.

One awakening can span several segments. Zero recorded segments can reflect gaps in tracking. Brief segments can also round to zero total minutes. The summaries omit individual segment lengths, so Hermes cannot count awakenings lasting a particular number of minutes. [Continuity comparisons](docs/METHODS.md#sleep-continuity) add no score weight. Efficiency already contributes when time in bed is available.

### Compare bedtime and wake time

Ask “How consistent is my sleep schedule?” or “How much later than usual did I go to bed?” Both connectors use the existing `sleep` request. The start and end of a recorded night can include time awake in bed.

- `timing_consistency_14d` measures the typical absolute change in minutes between consecutive nights. Smaller changes mean a more consistent schedule. At least five pairs are needed.
- `timing_baseline_28d` compares the requested night with at least 14 usable nights in the preceding 28 days. For `night_start` and `night_end`, `value` and `mean` are local minutes after midnight. A positive `delta` means later. For example, 00:15 is 25 minutes later than 23:50.
- `weekend_shift` compares weekend and weekday schedules by wake date. It needs at least four weekend nights and ten weekdays. Widely scattered times can leave a comparison unavailable.

[Timing comparisons](docs/METHODS.md#sleep-timing) leave sleep and recovery scores unchanged.

### Check overnight heart rate dip

Ask “How much did my heart rate drop overnight?” Use `{"kind":"heart_rate_dip"}` with an optional local wake date. This separate request requires both sleep and heart rate sharing. Regular `sleep` requests still read sleep alone.

The plugin compares the recorded night with the waking period between the previous night's end and this night's start. An average of 80 bpm while awake and 60 bpm overnight gives a 25% dip. A negative dip means the overnight average was higher. Check `waking` and `night` for observed and eligible hours. A missing estimate stays null.

The [calculation](docs/METHODS.md#overnight-heart-rate-dip) uses only whole clock hours inside each window. It needs two consecutive nights with usable boundaries, at least eight waking hours and four overnight hours with measurements, and at least 75% of the eligible hours in each window. Activity can raise the waking average. The dip has no effect on sleep or recovery scores.

If `sleep_windows_unavailable` appears, check that both nights have start and end times and that the latest sync covers the requested wake time. The plugin skips dates with a UTC offset change (`clock_change`). Conduit's hourly summaries lack original offsets, so comparisons during travel across time zones can be unreliable.

### Compare overnight heart rate and HRV

Ask “How did my overnight heart rate and HRV compare with usual?” Use `{"kind":"overnight"}` with an optional local wake date. Overnight heart rate averages the full clock hours inside the recorded night. Apple estimates resting heart rate separately. Both overnight comparisons carry zero weight in the `recovery` score.

Mobile returns the requested night from one hourly summary. Its hourly query limit prevents a 28-day baseline in that request. Conduit can compare each measurement with its own median over the preceding 28 nights if at least 14 qualify. Check `prior_n`, `median` and `delta` separately for `heart_rate` and `hrv_sdnn`.

Some devices supply individual HRV measurements without hourly HRV averages. **Only if you want to use detailed Conduit readings**, ask Hermes to use `{"kind":"overnight","use_hrv_samples":true}`. This requires detailed Heart sharing. The tool reports a median of short SDNN recordings in milliseconds. Missing or sparse HRV remains null. See [overnight methods and limitations](docs/METHODS.md#overnight-heart-rate-and-hrv).

For a null HRV value, check `hrv_sdnn.method`, `observed_n` and `both_halves`. The calculation needs at least three observations across both halves of the night, with the first and last midpoints at least a quarter of the night apart. A detailed request can return `hrv_samples_unavailable` when sharing is off, the response is truncated or several recording sources are present. The default request still works with hourly summaries alone.

### Compare respiratory rate and wrist temperature

Ask “How does my breathing rate today compare with usual?” Use `{"kind":"vitals","metric":"respiratory_rate"}`. Choose `wrist_temperature` for temperature alone. Omit `metric` to check both. This request uses daily summaries and needs no heart or sleep data.

For “What’s my recovery score, and how do my breathing rate and wrist temperature compare with usual?”, use `{"kind":"recovery","include_vitals":true}`. The same comparisons appear in `data.vitals` with zero scoring weight. Ordinary recovery calls omit them.

Each comparison needs 14 measured days in the preceding 28 calendar days. Check `prior_n` and `reason` when a comparison is missing. An incomplete day can change as new readings arrive. The [vitals method](docs/METHODS.md#daily-vitals) uses daily data. The connector cannot confirm that every reading belongs to the same sleep interval.

### Check sleep debt

Ask “How much sleep did I miss against my goal this week?” Use `{"kind":"sleep"}` for the seven wake dates ending today. For a historical calculation, set `date` to the **last wake date to include**.

- `shortfall_7d` adds the hours missed on short nights. Check the observation count because it can cover part of a week.
- `sleep_debt_7d` credits hours above the goal within the same week. Its value bottoms out at zero and requires seven usable nights. Missing nights leave the balance unknown.
- `next_night` includes the latest night in the balance and applies to the following wake date. It cannot change the score for the night just measured. The calculation cannot determine how long recovery will take.

For example, with an 8-hour goal, six 7-hour nights and one 9-hour night leave 6 hours of gross shortfall and 5 hours of net debt. The scenario adds about 43 minutes per night. All three results use the same sleep summaries. No activity or heart readings are needed.

### Estimate cardiovascular training load

Supply a personal maximum heart rate from a reliable assessment on a strain request. The number below is synthetic. A plain `{"kind":"strain"}` request reads activity volume alone.

```json
{"kind":"strain","date":"2026-01-31","max_hr_bpm":185}
```

The usual 0–100 activity percentile stays in `data.score`. The separate `data.cardio_load` estimate uses recorded workouts and the median resting heart rate from at least 14 of the prior 28 days. It reports each session on the selected date and compares the last seven days with the preceding three weeks on a per-week basis. The calculation uses workout summaries on either connector. It needs no detailed readings or Conduit update.

- `max_hr_bpm` accepts a whole number from 60 to 250 on `strain` or `balance`. The default estimate is minutes weighted by the fraction of heart rate reserve used.
- For a Banister training impulse estimate in arbitrary units, also specify `trimp_curve` as `banister_male` or `banister_female`. These select two published coefficient sets. Choose a curve explicitly and keep it consistent across comparisons. The plugin never infers one.
- A missing or unreliable input can leave a session or group total null. Check the coverage and quality flags. Compare like units and references. Workout averages cannot establish time spent in heart rate zones or the muscular load of lifting.

### Estimate time in heart rate zones

With [Conduit 0.260.1](https://github.com/kaishi00/hermes-conduit-notifier/pull/1496) or a compatible later version, share **Workouts** and **Heart** on the same device and enable detailed Heart readings. Ask Hermes to use detailed heart rate readings for workouts on a specific date. Supply your maximum heart rate or ask to use your saved peak. This example uses synthetic values.

```json
{"kind":"strain","date":"2026-01-31","max_hr_bpm":185,"use_workout_samples":true}
```

Read `data.cardio_load.intervals` for the workouts that started on that local date. Each session reports coverage, minutes in five heart rate reserve bands and minutes at or above 60% of reserve. The interval load uses reserve-weighted minutes by default. Selecting a `trimp_curve` applies the chosen weighting to the individual readings.

When several apps record heart rate, the plugin evaluates each stream separately for each workout. It prefers a qualifying stream with the same source label as the workout. Otherwise it uses a stream only when there is one clear choice. Check `source_count`, `selection_method` and `excluded_sources` on each interval item. If the choice is ambiguous, the strain score and workout summary remain available when their own inputs qualify. Source names stay private.

Check coverage before comparing sessions. The estimate needs at least three distinct observation times and 80% coverage. Gaps longer than 30 seconds are excluded, and pauses may contribute. A null interval load means the plugin could not estimate it reliably. Keep this estimate separate from the summary load, which uses the active duration and average heart rate. Neither the activity percentile nor the weekly comparison uses the interval result. [See the calculation and a worked example](docs/METHODS.md#workout-intervals).

Mobile and older Conduit versions still support summary load. Omit `use_workout_samples` for that calculation. If you see `sample_windows_unavailable` after updating Conduit, reload the relevant Hermes process so it sees the new tool parameters. For `workout_samples_unavailable`, check detailed Heart sharing on the device that recorded the workout.

### Use an observed peak as a provisional reference

If you only have a workout peak, you can choose to use it for a provisional estimate. In a private profile, run `hermes plugins config hermes-apple-health-analytics` and set `observed_peak_hr_bpm` to the observed whole number in bpm (60–250). There is no default. To use it, ask Hermes for cardiovascular load using your saved peak.

```json
{"kind":"strain","use_profile_peak":true}
```

A strain result marks `data.cardio_load.reference.max_hr_source` as `profile_observed_peak` and includes `observed_peak_proxy` in `data.cardio_load.flags`. For `balance`, the source appears in `data.exposure.reference.max_hr_source`. A workout peak may differ from your physiological maximum. For a single calculation with a known maximum, pass `max_hr_bpm` alone. This yields `explicit_max_hr` and leaves the profile unchanged. Supplying a maximum while requesting the saved peak is an error.

If you request a saved peak and none is configured, the tool returns `profile_peak_unavailable`. A configured value outside the integer range gives `invalid_profile_peak`. Neither case sends a health request. When resuming a pending Mobile call, the calculation uses the current setting.

Hermes stores the optional peak in plain text under `plugins.entries.hermes-apple-health-analytics.settings` in the profile's `config.yaml`. The calculation returns the reference in its JSON, which can reach the model and session history. Use a single-person profile. Remove the `observed_peak_hr_bpm` key to clear the saved value. Disabling the plugin leaves settings intact.

### Read the cardiovascular load fields

Within `cardio_load`, `reference.prior_n` counts prior days with a resting heart rate reading and `items` holds the selected day's session estimates. Each `hrr_fraction` is a fraction from 0 to 1. The day's `total` and each session's `load` use the top-level `unit`. In `comparison_7d_vs_prior_21d`, each window reports `session_n`, `scored_n`, `total` in the same units and `per_week` in weekly units. Compare the `per_week` values using `delta`. The 21-day total covers three weeks.

## Read the contract

Schema version 1 and algorithm version 1.1.0 identify the output contract and calculations separately. Every handler result includes `status`, `kind`, `date`, `range`, `provenance`, `missing_categories`, `quality_flags` and `data`. Hermes can reject invalid tool calls before the handler runs.

For a successful call, check `evidence.availability` (`available`, `partial` or `unavailable`), `limitations` and any `score_basis`. These describe the inputs. For example, `opposing_signals` means a middle recovery score can hide contrasting HRV and resting heart rate contributions. `data.quality.leave_one_out_points` shows how the score would change without each input. `sleep_below_target` flags short sleep separately.

- `ok` means a response was processed. Read `data` for coverage, missing values and component information. A null score means the required evidence was absent. Zero is a value. `missing_categories` identifies categories outside the current grant. Shared categories can still lack observations. Daily scores range from 0 to 100. Only strain interprets higher values as more volume. Confidence is a qualitative limitation, never a calibrated probability.
- `range.start_date` and `end_date` include any reference days. The timestamp `end` is exclusive. `partial` marks an incomplete period. `as_of` is the data cutoff and `provenance.observed_at` is the phone response or Conduit sync time. Sleep is assigned to the date the night ends. Mobile requests include a leading day when reading sleep.
- `pending` carries a `request_id`. Repeat the same analytics call with that ID and the resolved date. The tool checks the original request through `mobile_request_result`. It will not schedule a reply. Open the phone app if background wake is delayed. The connector normally expires requests in five minutes.
- `unavailable` or `error` carries a machine-readable `code`. Check pairing and per-profile grants for `no_health_access`. For expired or cancelled requests, confirm sharing and start a new query if still needed. Never use a pending request as evidence.

## Privacy and boundaries

A daily sleep request uses 28 prior dates with a saved or explicit base goal and up to 35 with automatic estimation. In recovery, Conduit requests only the preceding 28 dates plus the selected date for heart metrics and any requested vitals. Mobile uses one shared date range for every granted metric in a request, including an extra boundary day for sleep. Standalone `vitals` uses 29 dates on both connectors. Recovery and vitals baselines always use 28 prior dates.

`score_history` includes seven prior nights for a fixed sleep goal, 35 for an automatic goal or 28 prior dates for other scores. The longest sleep history spans 90 dates on Mobile. `changes` compares 42 dates, with an extra leading date for Mobile sleep. `balance` uses 56 dates for exercise or 57 for cardiovascular load, including baseline dates. Mobile can return workouts across that shared range. The calculation uses only the 28 exposure dates. Conduit restricts the workout read to those dates.

The default source calls only `mobile_devices`, `mobile_health_summary` and `mobile_request_result` through Hermes. It intersects categories with current grants and checks returned access again. The optional source calls only `conduit_health` for its permission and freshness overview, relevant summaries and any explicitly requested samples. It rechecks the overview before returning results. That overview includes metadata about other shared categories, which the plugin discards.

`heart_rate_dip` and `overnight` request hourly heart rate. For the dip, Mobile requests up to three calendar days to include the start of the previous night. Conduit requests two nights and hourly summaries for their two wake dates. For `overnight`, Mobile requests up to two calendar days. Conduit reads sleep summaries for the requested night and 28 prior wake dates, then hourly summaries for dates covering usable nights.

Individual observations require detailed Heart sharing and an explicit request. With window support, `use_hrv_samples: true` on `overnight` requests SDNN readings within eligible sleep windows. Older Conduit versions use calendar dates and can include daytime readings, which the plugin discards. On `strain`, `use_workout_samples: true` requires window support and requests heart rate only inside eligible workouts on the chosen date. Ordinary requests use summaries. Raw readings stay out of the tool result.

Conduit retains synced data under its own sharing controls. The adapter rejects reported cross-profile reads. Conduit currently indicates another profile's ownership in a text note, and its individual read responses lack a stable profile identifier. **For strict isolation, turn off Conduit's “Share with this host's other profiles” setting** and use the profile directly paired for Health.

Calculations run in memory. The plugin adds no database, credential handling, network client, telemetry, health writes, scheduled jobs or model calls. The analytics result omits raw envelopes, personal identifiers, workout source names, device names and unrelated categories. A pending Mobile request ID is needed to resume a request.

**Derived measurements and scores are sensitive.** Hermes can send tool results to the configured model provider and retain them in sessions, logs, tracing or backups. Use a trusted profile, model and delivery channel. The [connector](https://github.com/NousResearch/hermes-official-plugins/tree/49283ed8d9b2e96918cc732e631fa49234dfacbb/hermes-mobile-app-connector) maintains its own profile-scoped device queue, can contact its configured wake relay and prunes request arguments and results after 24 hours. Chat history can persist longer. This plugin cannot enforce deletion elsewhere or restrict independent use of other enabled tools.

## Maintainer and contributions

[@pawannamagiri](https://github.com/pawannamagiri) maintains Hermes Apple Health Analytics. See the [contribution guide](CONTRIBUTING.md) for how to report a bug, test a change with synthetic data and open a pull request.

## Develop and review

Use Python 3.11+ with IANA time-zone data. All committed test inputs are synthetic.

```sh
python3 -m unittest discover -s tests -v
hermes plugins validate . --install-deps
```

With Hermes importable, the suite also discovers the plugin in a temporary home and dispatches a request to a synthetic connector. Without Hermes that test is skipped. The [CI workflow](.github/workflows/ci.yml) runs the lightweight suite and two pinned Hermes integration jobs. See the [release notes and acceptance checks](docs/RELEASE.md) and the [release checklist and catalog template](docs/SUBMISSION.md). Licensed under [MIT](LICENSE).

## Acknowledgements

Inspired by [NOOP](https://github.com/ryanbr/noop) and its open exploration of wearable health analytics. All scoring algorithms are independently implemented for Hermes and Apple Health.
