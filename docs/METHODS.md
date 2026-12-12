# Methods and limitations · algorithm 1.1.0

These are descriptive estimates for adults. All weights, stability floors, fallback values, windows and coverage thresholds below are engineering decisions. The references support the choice of signals or describe their limitations. They do not validate this score scale. No diagnostic thresholds, population percentiles, medication guidance or training prescriptions are implied.

## Measurements and dates

The [official mobile connector](https://github.com/NousResearch/hermes-official-plugins/tree/49283ed8d9b2e96918cc732e631fa49234dfacbb/hermes-mobile-app-connector) exposes summaries. Its phone-side source selection, aggregation and deduplication are upstream. A day may contain observations from several devices or apps. A series can change because a device, wear schedule, sampling frequency or provider changed. Daily aggregates lack the raw intervals and observation counts needed to correct these effects.

A date means a calendar day in the requested zone. For sleep, use the date of the night record's end. Query an extra leading day for nights spanning midnight. Use calendar days across clock changes, never a fixed 86,400-second calendar. Do not move the last observed value to today. Missing observations stay missing, even when the surrounding days have data. [HealthKit read permissions](https://developer.apple.com/documentation/healthkit/authorizing-access-to-health-data) can make withheld observations indistinguishable from an empty history.

Only dates before the score date enter its reference distribution. The usual reference window is the preceding 28 calendar days, excluding the current day. A median and difference can be descriptive even when the sample is too small to score. Day coverage says nothing about sampling density within a day. A current-day result can change as new data arrives. Comparing partial volume with full prior days gives a rank **so far**, without projecting the final total.

### Reproduction and input checks

Given identical normalized observations, dates and options, the calculations are deterministic. Repeating a phone query can yield different inputs after synchronization or correction. Daily and history calculations keep full precision until the output, then round calculated values to at most four decimal places. A fixed sleep target retains the supplied precision so it can be reused. For a synthetic example with no prior adjustment, 7 hours asleep, 8 in bed and an 8-hour target, duration adequacy and efficiency are both 87.5, so the sleep score is 87.5. If the previous 28 valid resting rates were all 60 bpm and today's value is 60, its contribution is 50. If 10 of 20 prior days had lower exercise time and four were tied with today's positive value, strain is 60.

Hermes Mobile's day interval supports up to 92 days. Queries use at most 90 analysis days plus one overnight boundary day. Dates come from the ordered bucket boundaries paired with each metric's positional series. A duplicate date is ambiguous. A length mismatch invalidates that series. Range totals, averages and latest observations never substitute for missing daily values. A final partial bucket needs a matching summary cutoff. The three completed-day analyses reject partial end dates. If supplied, summary bounds must agree with the request within one second. A five-minute clock tolerance applies to observation time around the cutoff and server receipt. Missing observation time is flagged. The device time zone determines the bucket dates. A conflicting UTC offset at either request boundary prevents scoring.

The following numerical limits are input sanity checks on the connector's wire units. They have no medical interpretation. All values must be finite. A blank or incompatible unit invalidates the corresponding daily series.

| Series | Unit | Accepted values |
|---|---|---|
| HRV | ms | (0, 1000] |
| Resting heart rate | bpm | (0, 300] |
| Respiration | breaths/min | (0, 100] |
| Wrist temperature | °C | (0, 50] |
| VO₂ max | ml/kg/min | (0, 150] |
| Exercise time | min | [0, 1500] |
| Active energy | kcal | [0, 30000] |
| Steps | steps | [0, 250000] |

Hermes Mobile returns at most 60 workouts. A missing list has unknown count. A returned empty list has count zero. The plugin keeps a small vocabulary of activity types to avoid forwarding arbitrary text. Unrecognized types can still contribute measured duration and effort. Prefer recorded effort over estimated effort when both are present.

### Alternative source for synced profiles

[Conduit](https://github.com/kaishi00/hermes-conduit-notifier) exposes inclusive local dates and a last-sync time. Its daily activity totals include `exercise_time` in minutes. Discrete readings use the daily `avg` field. The adapter maps `count/min` to bpm or breaths/min according to the metric, `mL/(kg*min)` to mL/kg/min and `degC` to °C. The nightly key `night_ending` already identifies the wake day. Divide stage, asleep, awake and in-bed minutes by 60 for scoring. The date alone cannot establish a night's start and end clocks.

Conduit can expose individual observations for opt-in overnight SDNN and workout heart rate. A field in a connector's supported vocabulary does not guarantee measurements exist. In particular, the presence of a separate RMSSD identifier cannot turn an SDNN series into RMSSD. The two paths never pool observations. Their rounding, update times and sleep grouping can differ even when the data originated on the same iPhone.

For detailed reads, require the same device's detailed Heart grant. Check the registered `conduit_health` schema in the dispatching profile for [time windows and pagination](https://github.com/kaishi00/hermes-conduit-notifier/pull/1496). Use local dates covering each interval and an inclusive start and exclusive end in UTC. Conduit accepts whole-second bounds. Round fractional starts up and ends down to keep the request inside the recorded window. Use the original duration for coverage. Only fully contained readings contribute.

A page contains at most 500 records. Keep the query fixed across pages except for the offset. Require the expected next offset, ordered timestamps at the connector's one-second resolution and a stable reported sync. Bound the whole request at 64 sample pages. Discard the result on inconsistent paging or access changes. Overnight SDNN rejects multiple identified sources. Workout heart rate uses the per-session selection below. The sync check cannot guarantee a transactional snapshot across calls.

Both workout summaries and cardiovascular load use the same activity labels. In [Conduit's activity mapping](https://github.com/kaishi00/hermes-conduit/blob/193cef9f6d2e74a4aa1f065d66f3c3ed40eeca33/Conduit/Health/HealthKitSource.swift#L874-L912), `strength_training` specifically means traditional strength training and `hiit` means high-intensity interval training. Conduit encodes some sports as `other_` followed by a HealthKit activity code. Code [4 is badminton](https://app.unpkg.com/@kingstinct/react-native-healthkit@15.1.0/files/src/generated/healthkit-schema.json). The adapter maps `other_4` only for Conduit. Unrecognized codes and free text produce a null label. The label has no weight in scoring.

## Sleep, target and shortfall

Let A be reported hours asleep. Use the request’s `target_hours` first, then the profile’s `sleep_goal_hours` (both 4–12 hours). Either sets a fixed target T across the requested night and its shortfall window. When neither is set, estimate T from at least 14 recorded nights in the preceding 28. Use the inclusive 75th percentile, linearly interpolated at index 0.75(n−1) in sorted observations, bounded to 7–9 hours. Otherwise use 8 hours and label the fallback. The upper quartile reduces the influence of occasional short nights, but chronic restriction, catch-up sleep and selective tracking can bias it. The adult range reflects [NSF recommendations](https://pubmed.ncbi.nlm.nih.gov/29073398/) and [AASM/SRS consensus](https://aasm.org/resources/pdf/adultsleepdurationconsensus.pdf). Individual need requires stronger evidence, such as [sleep extension measurements](https://pubmed.ncbi.nlm.nih.gov/27775095/).

* For wake date D, calculate prior debt P = max(0, Σ(Tᵢ − Aᵢ)) over D−7 through D−1. Use each night's base target. The measured night and future observations cannot enter P. With all seven nights usable, the scoring target S = min(12, T + P / 7) hours. Otherwise P is unknown and S = T.
* Duration adequacy U = 100 × min(A / S, 1). Given positive reported time in bed B ≥ A, efficiency E = 100 × A / B. Score = 0.85 U + 0.15 E. Without a defensible efficiency denominator the score is U alone. A missing night has no score.
* Seven-night gross shortfall = sum of max(Tᵢ − Aᵢ, 0) over observed nights ending on the requested date or six preceding dates. For automatic targets, fit each Tᵢ using only earlier observations, so the earliest reference may start 34 days before the requested date. No observations means null. With gaps the sum covers only recorded nights. For an 8 h target, nights of 6, 9 and 7 h contribute 2, 0 and 1 h. This is a historical exposure measure. It cannot predict how many hours will restore performance. [Recovery sleep research](https://pubmed.ncbi.nlm.nih.gov/20815182/) does not establish one-for-one repayment. No activity bonus is assumed.

[Apple sleep categories](https://developer.apple.com/documentation/healthkit/hkcategoryvaluesleepanalysis) overlap with time in bed. Total asleep already includes any staged and unspecified sleep. Stage duration and wake time are descriptive. Missing in-bed time is common, and observed wake time alone can omit latency and terminal waking. No interruption counts, deep/REM targets or extra restorative credits are inferred. [Consumer tracker agreement with polysomnography varies by stage](https://pubmed.ncbi.nlm.nih.gov/33378539/).

Mobile accepts nights ending by the cutoff. Supplied intervals must be positive and no longer than 24 elapsed hours. An asleep duration exceeding that interval by more than 0.05 hours invalidates the Mobile night. Both adapters apply the same rounding tolerance to the sum of stages plus unspecified sleep relative to total sleep. An inconsistent breakdown is suppressed independently of a credible total. Untracked stages stay unknown. Partial coverage can span several nights, so check the requested night's details as well as the window flags.

### Sleep timing

Version 0.9.0 adds personal clock baselines and enables Conduit timing on `sleep` requests. [Conduit](https://github.com/kaishi00/hermes-conduit/blob/01ec3a0520315be9a3a7cf0823639ce67d5d9d34/Conduit/Health/HealthSyncBatch.swift#L289-L318) reports the earliest start and latest end of the selected source's segments. Those boundaries can include naps, gaps and time awake in bed. Both connectors can therefore differ from actual sleep onset and final awakening.

For Conduit, require positive sleep and both `bedtime` and `wake_time` as ISO timestamps with offsets. Check elapsed time in UTC, require a positive interval of at most 24 hours ending by the cutoff, and allow at most three minutes of excess reported sleep for rounding. The local end date must match `night_ending`. Missing clocks leave the totals available. Invalid pairs flag `invalid_sleep_bounds` and exclude only the clocks. Use local wall time for the following calculations, even across daylight saving changes.

* `timing_consistency_14d` measures absolute changes in start and end times separately. For adjacent calendar nights in the 14 ending on D, take the absolute difference d in clock minutes and use min(d, 1440 − d). Report the median with at least five valid pairs. Gaps break pairs. A shift from 23:55 to 00:10 is 15 minutes.
* `timing_baseline_28d` uses positive sleep of at most 24 hours and valid clocks for each boundary independently. The requested night supplies `value` only. Use D−28 through D−1 to estimate the [circular mean](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.circmean.html). Map local minutes m to θ = 2πm/1440. Average the vectors (cos θ, sin θ) with equal weight per night. Convert the angle of the average vector back to local minutes after midnight. Its length `resultant` ranges from 0 to 1, with 1 indicating identical clock times. Withhold the mean below 14 observations or a length of 0.5.
* `delta` is the shortest signed displacement from the mean to the requested clock in minutes. Positive means later. With a usable overall mean, `weekend_shift` measures the same displacement from weekday to weekend means, grouped by wake date. Require at least ten Monday–Friday and four Saturday–Sunday observations from the same prior window, each group with resultant length at least 0.5. Exactly 12 hours has no unique direction, so return null for that difference.

These coverage and concentration thresholds are engineering choices. A single mean can obscure alternating shifts, travel or multiple sleep periods. Timing has zero score weight. Nightly boundaries cannot reproduce an epoch-based [Sleep Regularity Index](https://pubmed.ncbi.nlm.nih.gov/37995126/).

### Sleep continuity

Version 0.8.0 adds `continuity` to `sleep` using the existing nightly summaries. Each measure requires positive recorded sleep of at most 24 hours. For each measure separately, `prior_n` counts usable nights on D−28 through D−1. Return the current `value` even with sparse history. Return the `median` with at least 14 prior observations and `delta` as the current value minus that median when both exist. Unavailable values are null.

* `awake_minutes` uses reported awake time. Exclude awake time when sleep plus awake time exceeds 24 hours by more than the three-minute rounding allowance. When Mobile supplies start and end times, apply the same check against actual elapsed time and flag impossible awake time as `invalid_sleep_value`. Subtracting sleep from time in bed would mix unclassified time and rounding with recorded awake time.
* `awake_segments` uses Conduit's optional `wake_count`. [Conduit's nightly aggregation](https://github.com/kaishi00/hermes-conduit/blob/01ec3a0520315be9a3a7cf0823639ce67d5d9d34/Conduit/Health/HealthSyncBatch.swift#L289-L318) counts awake samples from the selected source and rounds their combined duration to minutes. Adjacent samples can belong to one awakening. A positive count can accompany zero rounded minutes. A zero count with positive awake time is inconsistent and the count is excluded. Mobile leaves this count unknown.
* `efficiency_pct` repeats the score's sleep-to-bed ratio, with changes in percentage points. Conduit can substitute the full span of recorded segments for missing time in bed. [The denominator affects interpretation](https://pmc.ncbi.nlm.nih.gov/articles/PMC4751425/).

These comparisons have limited precision. Recorded zeros enter the baseline, even though some sources may omit awake intervals. Night length, device selection and changes in tracking can affect the comparisons. The [National Sleep Foundation consensus](https://escholarship.org/uc/item/9xc5x5h2) considers awakenings longer than five minutes and wake time after sleep onset separately. Neither connector supplies the event boundaries needed to measure those outcomes here. Efficiency already contributes to the score, so the comparisons add no further penalty.

### Deep and REM comparisons

Version 0.7.0 adds `stage_comparison` to sleep results. `details` retains the available stage totals in hours. The comparison uses the requested wake date D and the preceding 28 local dates D−28 through D−1. It reuses the same connector summary. A window-level warning can refer to an earlier night even when D has complete staging.

1. Require positive reported sleep and explicit, nonnegative deep, REM and core durations. Their sum must be positive, at most 24 hours, and within 0.05 hours of reported sleep to allow for rounding. Exclude nights with any reported unspecified sleep. An explicit zero on an otherwise complete night counts as a reported zero. A missing stage stays unknown.
2. Compute each nightly share as 100 × stage duration / (deep + REM + core). Using the sum of classified stages keeps the composition consistent when reported totals are rounded separately. Give each usable night equal weight.
3. With at least 14 usable prior nights, return the median duration in hours and the 25th, 50th and 75th percentiles of that stage's nightly shares. Use inclusive linear interpolation at index p × (n − 1) in sorted observations. Calculate `delta_pp` as the current share minus the prior median share. The duration and share medians are independent. The coverage rule follows the plugin's baseline convention.
4. With fewer observations, keep valid current shares and return null for unavailable baseline estimates. With incomplete current staging, return null for the current shares and differences. A device, app or algorithm change can shift these estimates. The summaries cannot guarantee that every observation came from the same source.

`status` is `ok` when both the current composition and enough prior nights are available. `insufficient_history` means the current shares are available without a baseline. `incomplete_stages` means there are stage observations but no usable composition. `unavailable` means the current sleep total or the stage breakdown is absent. Check `prior_n` independently of the current night. Confidence describes the comparison and remains limited even with a full history.

**Why the score weight is zero.** Stage minutes already contribute to total duration. A second duration penalty could count short sleep twice, while a stage's percentage can rise simply because another stage got shorter. In a [single-night validation study of three wearables, Table 5](https://pmc.ncbi.nlm.nih.gov/articles/PMC11511193/#sensors-24-06532-t005), agreement with polysomnography was weaker for individual deep and REM totals than for total sleep time. A [sleep quality consensus panel](https://pubmed.ncbi.nlm.nih.gov/28346153/) also found less agreement on sleep architecture as a quality indicator than on sleep continuity. Personal quartiles describe recorded variation. They provide no clinical thresholds or validated score weights. Adding or removing stage estimates alone leaves sleep and recovery scores unchanged.

### Interpreting the duration adjustment

`target` records T and its source. `scoring_target.value` records S, with `prior_n` usable nights, `prior_debt` in hours and `extra` = S − T. A complete window uses `prior_net_debt_7d`. The `capped_at_12h` reason marks the software ceiling. The cap prevents a large deficit from triggering a return to the lower base denominator. With a gap, `base_only` and `incomplete_window` distinguish missing evidence from a measured zero deficit. The sleep component in recovery reports the same calculation with zero weight.

Version 0.5.0 always used T for duration. Version 0.6.0 uses S to make a run of short nights visible in the score. The seven-night divisor matches the existing scenario horizon. This choice and the component weights are heuristics. The underlying [recovery evidence](https://pubmed.ncbi.nlm.nih.gov/37193276/) does not establish an individual dose or a seven-night repayment schedule. Changes in coverage can produce jumps. In particular, a missing night can remove the adjustment while the deficit remains unknown.

For automatic goals the earliest scored gap, D−7, may depend on sleep from D−35. Fixed goals need only 28 prior dates for the descriptive baseline. Conduit limits recovery heart summaries to the 28 prior days plus D. Mobile uses a single range for all selected categories, including a leading boundary date when sleep is shared. Only the preceding 28 days enter autonomic baselines.

### Seven-night net sleep debt

For the seven local wake dates ending on D, use the same nightly targets Tᵢ as gross shortfall. A fixed goal applies retrospectively across the window. An automatic target for each night uses only observations before that night. Work in hours and round only after calculation.

* `sleep_debt_7d.surplus` = Σ max(Aᵢ − Tᵢ, 0).
* `sleep_debt_7d.value` = max(0, Σ(Tᵢ − Aᵢ)). A longer night can offset a shorter one anywhere in the same window. No surplus carries into an unrelated window. A night dropping out of the window can change the result even if the latest night meets its goal.
* Require seven usable totals greater than zero and at most 24 hours. A zero summary cannot verify a sleepless night. From version 0.5.0 onward, daily scores, automatic sleep targets and shortfall calculations exclude zero sleep totals. With a gap, report counts and `incomplete_window`, leaving both net debt and surplus null. Gross shortfall can still report a partial sum. Count each dated total once, with no separate nap credit. The upstream source determines what each total includes.

The result describes time relative to a goal. A zero balance establishes only that the seven-night total met the summed targets. A [review of recovery studies](https://pubmed.ncbi.nlm.nih.gov/37193276/) found that outcomes such as alertness and mood can recover at different rates.

### Next-night scenario

Use the next local wake date D+1. Calculate its `base_target` with the same rules, allowing sleep observations through D. A fixed goal remains fixed. For a complete window, `extra` = net debt / 7 and `value` = base target + extra, in hours. The window here spans D−6 through D. With unchanged observations and settings, a non-null scenario equals the next wake date's scoring target to output precision. The engine recomputes it from the dated observations. Adjustments never enter the base goal or debt calculation.

An incomplete window leaves the adjustment and scenario total null. A total above the tool's supported 12-hour target range also leaves both null (`outside_target_range`). The range is a software constraint. Check the sync cutoff and quality flags because a recorded night can still be revised. To evaluate what was known before a particular night, request the preceding wake date. Later edits and the current profile goal can affect a retrospective calculation.

The plugin makes no claim that the body needs exactly these additional hours. [Athlete sleep research](https://bjsm.bmj.com/content/55/7/356) identifies multiple factors affecting sleep. We found no validated conversion from the available daily exercise minutes or workout estimates to extra minutes of required sleep. Use `patterns` to study recorded activity and subsequent sleep separately.

## Overnight heart rate dip

Version 0.10.0 adds `heart_rate_dip` as a separate, descriptive estimate. [Bevel describes a comparison of sleeping and waking averages](https://help.bevel.health/en/articles/11258625). The same percentage reduction appears in [ambulatory monitoring research](https://jamanetwork.com/journals/jamainternalmedicine/fullarticle/486862). The following choices about recording windows and coverage are specific to this plugin.

1. Use two consecutive local wake dates D−1 and D with one usable night each. Require offset-aware boundaries, positive elapsed time of at most 24 hours, sleep duration within the interval plus three minutes for rounding, and an end by the verified cutoff. Require positive sleep and at least 70% of the current interval recorded asleep to limit contamination by long gaps. Skip clock-change dates because a local hour can repeat or disappear.
2. The waking window runs from the prior night's end to the current night's start, up to 24 hours. The night window runs from the current start to end. These are proxies. Daytime naps, awake periods in bed and interruptions can all affect the estimates.
3. Count only local clock hours that fit entirely inside one window. For example, a night spanning 23:20 to 06:40 contributes six eligible hours, midnight to 06:00. Drop boundary hours, even when readings exist, to avoid mixing waking and sleeping data. Accept finite hourly averages above zero and at most 300 bpm. Give each observed hour equal weight. Do not interpolate gaps. Each mean needs at least 75% of its eligible hours and a minimum of eight observed waking hours or four observed night hours.
4. With both means available, compute `value` = 100 × (1 − night mean / waking mean). Positive means lower overnight. Calculate from full precision before rounding to four decimal places. A null value with `insufficient_hourly_coverage` means at least one mean is unavailable. Check each window's `observed_hours` and `eligible_hours`.

Mobile supplies timestamped hourly buckets in a single request, including a leading day for the first night's start. Conduit supplies local hour labels without their original UTC offsets. The calculation assumes the synced device zone applied on both dates. Travel can invalidate this assumption even if the sleep boundaries appear consistent. The tool withholds estimates on days with an offset change in the resolved zone.

An observed hour can contain very few measurements. [Background sampling varies with activity](https://support.apple.com/en-us/120277), and the summaries lack reliable within-hour coverage. Giving hours equal weight limits the influence of densely sampled workouts across hours. Exercise can still raise the waking mean and inflate the dip. The calculation uses neither resting heart rate nor individual sleep stages. Confidence is limited even with full hourly coverage. No diagnostic bands or scoring weights apply.

## Overnight heart rate and HRV

Version 0.11.0 adds `overnight` for a local wake date D. It needs one usable night on D. Prior nights can have gaps. A recording window can include time awake, so the result describes the recorded interval. Each usable night has offset-aware start and end times, positive elapsed time of at most 24 hours, and an end by the verified cutoff. Reported sleep must cover at least 70% of the interval and can exceed it by at most three minutes for rounding. Exclude ambiguous or overlapping nights and clock changes. As with the dip, Conduit's historical hourly labels assume the current device zone.

* **Heart rate** uses the equally weighted mean of complete local hourly averages inside the night. Require at least four observed hours and 75% of eligible hours. This repeats the night calculation used for the dip without needing the preceding waking interval. [Apple resting heart rate](https://developer.apple.com/documentation/healthkit/hkquantitytypeidentifier/restingheartrate) is a separate estimate based on periods of rest.
* **HRV** uses the median of hourly SDNN averages in complete hours, or the median of individual SDNN readings when explicitly selected. Require at least three observations spanning both halves of the interval. Use the observation midpoint to assign halves. Starting in 1.0.0, require the first and last midpoints to be at least one quarter of the recording window apart. This guards against three readings clustered around the midpoint. Apply the same rule to prior nights. Accept finite positive values up to 1,000 ms. Never mix aggregation methods within a comparison.
* **Detailed SDNN** requires Conduit detailed Heart access and `use_hrv_samples: true`. Request each usable night separately on hosts with window support. On older hosts use contiguous ranges of dates intersecting usable nights, with at most 500 records per response including daytime readings. Reject incomplete results and multiple identified overnight recording sources. Missing source labels limit the ability to detect a change of device. Use only fully contained recordings lasting 45–75 seconds. This tolerance groups roughly one-minute recordings to improve comparability. Overlapping qualifying readings invalidate that night's HRV. A median of short recordings cannot reconstruct SDNN over the entire night. [Recording duration affects HRV interpretation](https://pmc.ncbi.nlm.nih.gov/articles/PMC7082649/).
* **Personal reference** uses a separate median for each metric across D−28 through D−1 on Conduit. Give each eligible night equal weight. With at least 14 prior nights, report the median and, if the current value is available, the current value minus that median. Mobile uses one request for D and the preceding calendar day to capture overnight boundaries. Its hourly limit precludes this baseline in one request. The plugin stores no readings between calls.

Both the recorded start date of each detailed reading and its date in the synced device zone must fall within the requested dates. Travel can make readings unavailable. The duration, spread and coverage checks are engineering choices. [Research on nocturnal training responses](https://pubmed.ncbi.nlm.nih.gov/35894977/) used measures including log RMSSD and high-frequency power. Those results do not validate scoring a handful of SDNN readings. Neither overnight comparison changes the daily recovery score. The same observations may already contribute to daily summaries.

## Recovery

The proxy measures how favorable daily autonomic readings are relative to the person's usual readings under a directional assumption. [Apple HRV](https://developer.apple.com/documentation/healthkit/hkquantitytypeidentifier/heartratevariabilitysdnn) uses SDNN. [WHOOP](https://support.whoop.com/s/article/Heart-Rate-Variability-HRV-Insights-WHOOP-Metrics?language=en_US) uses sleep-derived RMSSD. A daily average of available SDNN samples cannot be converted to overnight RMSSD. [Resting heart rate sampling](https://support.apple.com/en-us/120277) can vary too. Use only sources with comparable definitions over time.

For each positive signal with a current value and at least 14 valid prior days, transform SDNN in ms with the natural logarithm and resting heart rate in bpm by negation. Let m be the median of transformed history and MAD the median of |x − m|.

* z = (x_today − m) / max(1.4826 × MAD, floor).
* The floor is 0.10 for log SDNN and 2 bpm for resting heart rate. The factor makes MAD comparable to standard deviation for a normal distribution. The floors limit amplification of small changes in flat histories.
* Component = 50 + 50 × tanh(z / 2). A reading at the transformed median gives 50. The score is the equally weighted mean of eligible components. One signal is allowed, with reduced evidence. Zero signals gives null. Displayed medians and deltas use original units, so log-space centering can differ slightly for even sample sizes.

Sleep appears as context with zero recovery weight, avoiding an assumed causal penalty or double counting. This estimate does not establish readiness, fatigue, illness, or adequate rest between specific workouts. Higher HRV can occur during positive adaptation and during overload. See [Bellenger et al.](https://pubmed.ncbi.nlm.nih.gov/26888648/). There is no reliable overnight alignment for day-level respiration, temperature and heart rate. They cannot isolate psychological or physiological stress from activity, posture, illness and arousal. See the [ambulatory HRV study](https://pubmed.ncbi.nlm.nih.gov/38684167/).

### Recovery model evaluation

The model estimates where two autonomic signals stand relative to personal history. Its 0–100 scale has no calibrated relationship to next-day performance. The [synthetic evaluation](../tests/test_recovery_evaluation.py) holds 28 prior days at 40 ms SDNN and 60 bpm resting heart rate. With constant baselines the scale floors apply. Increasing SDNN to 40 × exp(0.3) and resting heart rate to 66 gives z = +3 and −3. The resulting 95.2574 and 4.7426 average to 50, the same aggregate as two readings at baseline. Removing the resting reading raises the result to 95.2574. The absence of a signal can therefore explain a change in score.

For two eligible signals, `quality.leave_one_out_points` gives the score using only the other signal minus the combined score. A positive difference means the named signal lowered the combined score. `opposing_signals` marks component scores strictly on opposite sides of 50. `sleep_below_target` marks recorded sleep shorter than the debt-adjusted target or the base goal if the prior window is incomplete. Both checks use values before rounding. With fewer than two signals the counterfactual is unavailable. Also check the component values and sleep score. In the synthetic example, changing sleep from ten hours to two changes the sleep context without changing the autonomic estimate.

We retained the two-signal model. Short overnight SDNN records can overlap daily observations. Activity can affect the heart signals already measured, and a second penalty for activity can count that response twice. Sleep debt depends on a chosen target. Wrist temperature and respiration lack consistent alignment across sources. The current datasets provide no independent outcome that would establish better weights. The sensitivity checks test the mathematics. They do not validate readiness. A predictive evaluation would require a prespecified independent outcome, such as a performance test or fatigue rating recorded before viewing the score, a fixed prediction time, and later held-out dates. Compare against personal-mean, sleep-only and heart-only baselines using only information available at prediction time. This plugin collects no additional outcomes.

## Daily vitals

Version 0.12.0 adds `vitals` and the optional `include_vitals` field on recovery requests. These share one calculation. The connector supplies daily respiratory rate in breaths per minute and absolute wrist temperature in degrees Celsius. Conduit uses the daily `avg` and Mobile uses the daily series. Neither path interpolates missing days or substitutes a previous value.

For each metric separately, use one valid value per date from D−28 through D−1. Report the number of measured days as `prior_n`. With at least 14, compute the median and the 25th and 75th percentiles using linear interpolation at zero-based positions (n−1)p in sorted order. Report `delta` as the value on D minus the prior median, in the original unit. Round only after calculation. With fewer than 14 days, leave all reference values and the difference null. If D is missing, keep any qualified baseline and return a null difference. The quartiles describe past observations. They do not define a healthy range.

The 14-day minimum is a coverage rule. [Apple records absolute sleeping wrist temperature](https://developer.apple.com/documentation/healthkit/hkquantitytypeidentifier/applesleepingwristtemperature) and Health displays changes using its own baseline. [Environment, device fit and physiology](https://support.apple.com/en-us/102674) can affect these readings. The plugin’s median can differ from Apple's reference. Wrist temperature cannot establish core temperature.

[HealthKit respiratory rate](https://developer.apple.com/documentation/healthkit/hkquantitytypeidentifier/respiratoryrate) can include readings from different contexts. [Research on nighttime respiratory rate](https://pmc.ncbi.nlm.nih.gov/articles/PMC8443549/) used sleep-specific measurements. Daily summaries cannot reliably isolate that interval. Partial days and changes in sources or sampling times can also affect comparisons. Neither measure has a validated directional weight for this recovery formula. Both contribute zero points.

## Activity and workouts

Use exercise minutes when scoreable, with active kcal as a separate fallback. Avoid adding overlapping activity totals or adding workout energy to a daily total. With n ≥ 14 observed prior days, positive activity receives 100 × (number below today's value + 0.5 × number tied) / n. Observed zero receives zero when eligible. Equal positive values in a constant baseline give 50. This rank can saturate and depends on activity history. A zero rank can also mean activity below every prior observation. Always check the measured quantity and selected metric. Energy expenditure is subject to [device error](https://pubmed.ncbi.nlm.nih.gov/28538708/).

Compare the mean on observed days in the latest seven days, including the target, with the preceding 21. Counts matter because missing rest days can inflate means. This is an activity-volume comparison. It cannot establish cardiovascular load, strength stimulus, acute injury risk or exercise tolerance.

Workout effort uses available 1–10 effort and duration in minutes. Their product has arbitrary units, inspired by [session RPE](https://pubmed.ncbi.nlm.nih.gov/11708692/). [Apple effort](https://www.apple.com/newsroom/2024/09/watchos-11-is-available-today/) can be estimated automatically or edited. The product has no established equivalence to a calibrated RPE interview or Apple's training load.

### Optional cardiovascular load from recorded workouts

With a heart rate reference M, a strain query also reads workouts and resting heart rate. The activity percentile keeps the same definition. Prefer a reliable maximum appropriate to the exercise. The tool accepts 60–250 bpm as a technical range. It never estimates M from age or selects the largest peak in the data.

An explicit `max_hr_bpm` supplies M for one call. Alternatively, `use_profile_peak: true` selects a user-configured observed peak as a proxy for M. This is a provisional calculation. A peak from one workout cannot establish a physiological maximum. For fixed H and R below M, a lower M increases the reserve fraction and load. To reproduce a result, keep the returned reference value, source and curve consistent. The profile setting is read afresh on a resumed request.

For target date D, set R to the median of at least 14 valid daily resting heart rates from D−28 through D−1. Use this one reference for the whole comparison, so equal workouts receive equal estimates. This retrospective calculation can differ from a score computed on an earlier day with a different reference. The [published protocol](https://journals.physiology.org/doi/full/10.1152/japplphysiol.00482.2003) measured resting heart rate lying down before rising and maximum heart rate during a maximal exercise test. Using a median of device estimates such as [Apple's background measurements](https://support.apple.com/en-us/105002) is an adaptation.

For a workout lasting t minutes with mean heart rate H, calculate the fraction of heart rate reserve x = (H − R) / (M − R). Require t > 0 and R < H ≤ M. The peak is optional. A malformed peak or one outside [H, M] invalidates the estimate. No clipping or substitution is applied.

Use the supplied active duration, which can be shorter than the elapsed time because of pauses. When both timestamps exist, allow up to 30 seconds of excess duration for rounding to the nearest minute. When the end is absent, infer it from the start and duration for overlap and cutoff checks. The tool excludes overlapping sessions from the calculation and flags incomplete lists. Mobile lists of exactly 60 items may be truncated. Conduit can return up to 200 workouts and indicates truncation explicitly.

| Option | Calculation | Unit |
|---|---|---|
| No curve | t × x | Heart rate reserve minutes |
| `banister_male` | t × x × 0.64 × exp(1.92 × x) | Arbitrary units |
| `banister_female` | t × x × 0.86 × exp(1.67 × x) | Arbitrary units |

The first measure is a descriptive intensity-weighted duration. The other two use the published [Banister training impulse equations](https://journals.physiology.org/doi/full/10.1152/japplphysiol.00482.2003). Their names refer to the original population coefficients. A curve is an explicit analysis choice. Its suitability for an individual is uncertain. Never compare outputs across curves or mix them with effort × minutes. For a synthetic 30-minute workout with R = 60, H = 125 and M = 190 bpm, x = 0.5. The three estimates are 15 reserve minutes, 25.0723 AU and 29.7321 AU, respectively.

Assign sessions to their local start date. Compare the sum for D−6 through D with the sum for D−27 through D−7 divided by three. The difference is recent minus previous weekly load. A partial day stays partial. Empty periods and periods containing an unscorable session have no total. Truncated or ambiguous lists can hide sessions or double count work, so the tool suppresses aggregate loads in those cases. Even an apparently complete list describes only recorded sessions. It cannot establish whether a day without workouts was a rest day.

Two sessions with the same duration and mean heart rate receive identical estimates even if one had repeated intervals. Summary data cannot recover [time in heart rate zones](https://pmc.ncbi.nlm.nih.gov/articles/PMC6135970/) or verify continuous sensor coverage. Strength work can produce substantial muscular fatigue at modest heart rates. These results cannot establish a safe training dose or recovery time.

### Workout intervals

Algorithm 1.1.0 adds an independent elapsed-time estimate under `data.cardio_load.intervals`. It requires `use_workout_samples: true` on a Conduit strain request, the reference R and M above, and explicit workout bounds. Only workouts starting on D are eligible for detailed reads. The summary comparison still uses workout averages for all 28 dates. Keeping these series separate avoids introducing an artificial change on the first day with detailed data.

Group fully contained readings by exact, case-sensitive source label within each workout across all pages. Treat missing and blank labels as one unknown group. These labels can identify a recording app and do not establish sensor identity. The plugin keeps labels in memory and reports only group counts and the selection rule. Assess coverage, reading count and heart rate validity independently for each group. Never fill gaps in one group with readings from another.

| Available streams | `selection_method` |
|---|---|
| One group, including a wholly unlabeled stream | `single_source`, subject to the usual quality checks |
| Several groups, with a qualifying exact match to the workout's nonblank label | `workout_source_match` |
| No qualifying match and exactly one qualifying group, with a known label | `only_eligible_source` |
| No reliable choice | `null`, with a reason and no interval estimate |

`source_count` counts groups and `excluded_sources` counts those left out. With multiple groups, `no_eligible_source` means all failed the checks. `ambiguous_sources` means several qualified without a match, or the only qualifying group was unlabeled and could contain readings from several devices. Both cases preserve the summary load and activity percentile. A session without an interval estimate prevents an interval total for the day.

For example, suppose one stream covers 85% of a session and another covers 99%. Both pass the other checks. If the workout label matches the first stream, the calculation uses its 85% coverage. If neither matches, the result is ambiguous.

Use a reading's start time as its observation time. Collapse equal times to the median bpm. For each adjacent pair separated by at most 30 seconds, allocate half of the elapsed minutes to each endpoint. Do not fill larger gaps or extend the first or last reading to a workout boundary. Coverage equals allocated time divided by the elapsed workout duration. Require at least three distinct observation times and 80% coverage. These are conservative engineering choices. They cannot establish that the sensor captured every short burst.

For each endpoint compute x = max(0, (H − R) / (M − R)). A reading above M or above the workout's reported peak disqualifies its stream. Sum minutes by the following [ACSM relative intensity bands](https://doi.org/10.1249/MSS.0b013e318213fefb) using heart rate reserve. These bands can differ from zones based on maximum heart rate or individual laboratory thresholds.

| Band | Reserve fraction |
|---|---|
| Very light | 0 to below 0.30 |
| Light | 0.30 to below 0.40 |
| Moderate | 0.40 to below 0.60 |
| Vigorous | 0.60 to below 0.90 |
| Near maximal | 0.90 to 1 inclusive |

High-intensity minutes combine the last two bands. For endpoint weight w in minutes, sum w × x, or w × x × a × exp(b × x) using the selected coefficients above. This trapezoidal integration of a Banister-style intensity function is an adaptation of the session-mean method. The exponential weighting makes intensity variation matter. The plugin never scales the integrated load to cover missing time. The day total requires a complete list and a usable estimate for every session.

For a synthetic 60-second session with R = 60 and M = 180 bpm, readings of 120, 150 and 120 bpm at seconds 0, 25 and 50 cover 50 seconds (83.33%). The middle reading receives 25 seconds and the two outer readings together receive 25 seconds. The result is 25 seconds moderate, 25 seconds vigorous and (25 × 0.5 + 25 × 0.75) / 60 = 0.5208 HRR-min. The final 10 seconds have no estimate.

The sampled window can include pauses. `elapsed_differs_from_active` marks a difference greater than 30 seconds. An elapsed-time estimate and an active-duration estimate should never be added. Heart rate can lag brief efforts, and [irregular movement can affect optical heart rate readings](https://support.apple.com/en-us/105002). Heart rate alone cannot estimate mechanical work or muscular fatigue.

## History

Trends use observed days, inclusive interpolated quartiles and disjoint first and last thirds, each spanning floor(days / 3) days. Change is the last median minus the first. The middle contributes to the overall distribution. Ordinarily each comparison group needs at least two observations and at least half of its dates. [VO₂ max](https://support.apple.com/en-us/108790) is an opportunistic estimate, so at least three distinct days per third can also support a sparse comparison. Gaps and changes in exercise type affect interpretation. No extrapolated fitness age is provided.

Patterns compare Saturday–Sunday with Monday–Friday sleep by end date. Duration variability is the unscaled median absolute deviation. Pair exercise minutes on day d with sleep duration and, separately, valid efficiency on d+1. Use Spearman's rank correlation (Pearson correlation of average ranks for ties) on at least ten complete calendar pairs with variation in both variables. No gap bridging, p-values or causal claims. Serial dependence, shift work, weekday schedules and individual selection can dominate these associations.

## Data quality

The `evidence` object summarizes availability of the requested result. `available` means that a result was calculated and the checks raised no relevant limitations. `partial` means that usable information is present with limitations. `unavailable` means the requested calculation lacks usable evidence. These labels are separate from connector success and from confidence in the model. Review `limitations`, the calculation's own coverage, `missing_categories` and `quality_flags`. Source or device consistency cannot always be verified from daily aggregates.

For daily sleep, recovery and strain, `quality.baseline_evidence` describes the preceding 28 dates for each primary measure. Count usable dates in D−28 through D−15 and D−14 through D−1. With at least seven in each half, `median_delta` is the newer median minus the older median in the original unit. This includes zero where zero is a measurement. A sparse half leaves the difference null. `longest_missing_gap_days` counts consecutive absent dates, including leading and trailing gaps. The split is a way to inspect how representative the reference window is. A small difference alone cannot establish stable physiology.

## Longitudinal analytics

All three queries end on a completed calendar day D. Their reference dates can precede the dates summarized. The connector envelope includes those earlier reads. The plugin recomputes history from the observations and settings available at query time. Later corrections to Health, a change of sleep goal or a different algorithm version can therefore change results for a past date.

### Historical scores

For each of N dates ending at D, apply the daily score using the date's own history. Require 7 ≤ N ≤ 54. Recovery reads daily HRV and resting heart rate alone because its sleep component has zero weight. Strain reads exercise minutes and active energy. Both need 28 additional calendar dates. Sleep needs seven additional dates with a fixed goal or 35 with an automatic goal to reconstruct the oldest debt window. Mobile also requests one leading day for sleep boundaries. Even the longest request uses at most 90 dates.

Daily values and their distribution are computed before rounding. The optional series includes only scored dates. A missing date never becomes zero. The usual first and last third coverage rule applies. A switch between duration-only sleep and sleep with efficiency, between different available autonomic signals, or between activity measures suppresses the comparison delta. The distribution can still describe a mixture. Inspect `basis_counts` and `mixed_bases`.

For sleep, `target_source` identifies a profile goal, an explicit override or automatic estimation. Fixed goals retain the supplied `target_hours`. Among scored nights, `fallback_target_n` counts uses of the eight-hour default and `incomplete_debt_n` counts missing seven-night windows. The comparison delta is withheld when the target switches between fallback and estimated, when the adjustment switches between complete and incomplete, or when the number of fallback goals inside complete debt windows changes. Identical sleep durations can otherwise appear to improve as history accumulates.

### Sustained shifts

For one raw metric, use D−41 through D−14 as the baseline and D−13 through D−7 and D−6 through D as two separate weeks. The baseline needs 14 measured days. Each week needs five. Compute inclusive baseline quartiles Q1 and Q3. Return `above` if both weekly medians exceed Q3, `below` if both are less than Q1, otherwise `no_shift`. With insufficient coverage or Q1 = Q3 the shift is unknown. The latest median minus the baseline median can still be available. A shift is a descriptive screen. A change of sensor or sampling schedule can produce one. Repeated queries overlap and cannot be interpreted as independent tests.

### Load and subsequent recovery

Pair each exposure date t from D−28 to D−1 with recovery on t+1. Keep the three combinations of heart signals separate. In the default mode, exposure is recorded exercise minutes. A measured zero counts. Also sum exercise minutes from t−6 through t when all seven dates are measured. Missing dates break a rolling window. The earliest recovery reference starts at D−55.

When a maximum heart rate is explicitly selected, use the cardiovascular equations above. For this retrospective analysis each workout uses the resting heart rate median from the 28 dates before its own start date. The earliest reference starts at D−56. This can differ from a `strain` request, which uses one resting reference across all workouts. Only recorded workout days with complete, scorable sessions supply exposures. Treat a missing or truncated list as unknown. A workout start outside the requested date range also invalidates list completeness. Extra workouts inside Mobile’s shared query range but outside the exposure dates are ignored. Heart rate alone cannot measure the muscular cost of resistance exercise.

Use Spearman correlations with average ranks for ties. Each group needs ten complete pairs with variation in both quantities. Compare the most recent seven exposure dates with the preceding 21. Exercise mode compares observed daily means. Workout mode compares recorded totals per week, dividing the earlier total by three. Recovery comparisons use the median of paired scores within each signal group. Differences are recent minus earlier. Require at least four recent and eleven earlier measured days for exercise comparisons, or two recent and three earlier workout days with usable totals in workout mode. Apply the same minimum counts to pairs for each recovery difference. These are reporting safeguards. Examine the counts even when a difference is available.

Exercise volume, internal load and performance are distinct concepts in the [training load consensus](https://doi.org/10.1123/IJSPP.2017-0208). Consecutive observations share baseline dates, rolling windows overlap, and the following day's heart readings can include other activity. These associations cannot establish a causal effect, predict injury or identify a safe dose. See also the [limitations of workload ratios](https://pubmed.ncbi.nlm.nih.gov/33332011/).

## Design references and licensing

We studied [NOOP's Swift analytics](https://github.com/ryanbr/noop/tree/2a1de7609843b095505274ad6fc811757210be80/Packages/StrandAnalytics), its [analytics guide](https://github.com/ryanbr/noop/blob/2a1de7609843b095505274ad6fc811757210be80/docs/ANALYTICS.md) and [discussion 2922](https://github.com/ryanbr/noop/issues/2922). Its [PolyForm Noncommercial license](https://github.com/ryanbr/noop/blob/2a1de7609843b095505274ad6fc811757210be80/LICENSE) covers code and documentation. This project implements its own methods and includes no NOOP code, documentation or fixtures.

NOOP can use beat intervals, sleep-stage quotas, weighted physiological deviations, reserve-based heart-rate zones, activity-filtered stress and modeled fitness age. The connector lacks comparable signal resolution. We chose transparent coverage, conservative missing-data handling, explicit sleep shortfall and descriptive fitness changes. The [community evaluation](https://github.com/LeonardSEO/wearable5.0/blob/a43505fa7357675ae4e48250188ce875cccf38b6/NOOP_HANDOFF.md) reported only one of nine held-out recoveries within three points of WHOOP. Matching one wearable's proprietary scores on a single person would not demonstrate validity for other people or devices.
