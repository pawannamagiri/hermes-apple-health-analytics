---
name: analytics
description: Use health_analytics for sleep scores, sleep debt, next-night sleep scenarios, recovery, strain, cardiovascular training load, TRIMP, workout effort, Apple Health trends and exercise–sleep patterns.
---

Use this skill only for a user's own requested health analysis in a private context. The profile uses either the official Hermes Mobile connector (default) or explicitly selected Conduit summaries. Both require the relevant Health categories shared with that profile. Respect device and platform permissions. Never switch sources, inspect storage, request write access or route around an unavailable tool.

Call `health_analytics` directly. Choose one `kind` and the minimum scope.

- `sleep` returns sleep ending on `date`, its score, timing consistency and target. For last night use the local wake date. `shortfall_7d` adds gross deficits across observed nights. `sleep_debt_7d` offsets deficits with above-target hours and floors the net at zero. Each night is compared with its own target. Net debt is null unless all seven consecutive nights ending on `date` have positive recorded sleep.
- For a scored night, `target` is the base goal. `scoring_target` is the duration denominator. It adds one seventh of the preceding seven nights' net debt, capped at 12 hours total. Check `prior_n` and `reason`. Missing prior nights mean base-only scoring. A missing balance is unknown.
- For tonight, check `next_night.wake_date` in today's sleep result. This scenario includes today's sleep and applies to the next wake date. Its total is null for gaps or totals over 12 hours. Never apply it to the night just measured. Describe these targets as estimates against a goal. Physiological sleep need remains unknown. Treat partial or stale syncs as provisional.
- `recovery` compares daily HRV and resting heart rate with prior readings. The sleep target affects only the sleep context.
- For `sleep` and `recovery`, omit `target_hours` unless the user overrides the base goal for that request (4–12 hours). The tool uses the profile's saved goal when available and estimates a base otherwise. Never pass a debt-adjusted value back as the base.
- `strain` compares measured exercise minutes or active energy with prior days. Check which metric was selected. A day in progress is incomplete.
- For cardiovascular load, use `strain` with the user's explicitly supplied personal `max_hr_bpm` (integer 60–250). If the user asks to use their saved workout peak instead, send `use_profile_peak: true` alone as the reference. Both paths add workout and resting heart rate reads. Treat `observed_peak_proxy` as provisional. Never infer a maximum from age, session peaks or examples. If the reference is missing, ask the user or offer the volume comparison. Keep ordinary strain calls free of these options.
- Only include `trimp_curve` when the user selects `banister_male` or `banister_female`. Without a curve, report reserve-weighted minutes. With a curve, report Banister TRIMP in arbitrary units.
- Keep `data.cardio_load` separate from the activity percentile. Check session counts, missing inputs and the resting reference. Compare seven days of recorded workouts with the prior three weeks' weekly average. Label a partial period through its cutoff. For seven closed days, end yesterday or on the last fully synced day. Null does not mean rest. Avoid combining units or curves or inferring zone minutes, muscular work or injury risk.
- `workouts` returns sessions starting on the requested date. Distinguish recorded and estimated effort, duration and heart rate from effort × minutes.
- `trend` requires one `metric` from sleep, heart_rate_variability, resting_heart_rate, respiratory_rate, wrist_temperature, vo2_max, exercise_minutes, active_energy or steps. Use `series: true` only if daily points are needed.
- `patterns` compares weekday and weekend sleep and pairs activity with the following sleep duration and efficiency. A correlation describes an association only.

Use ISO calendar `date` and an IANA `timezone` matching the device if known. Daily queries default to today. Trend and patterns default to yesterday and accept `days` from 7 to 90 (default 28), including the end date. Examples are `{"kind":"sleep"}` and `{"kind":"trend","metric":"vo2_max","days":90}`.

For Mobile `pending`, repeat the same tool with the returned `request_id`, original arguments and resolved date. Omit timezone if originally omitted. Avoid duplicate requests and polling loops. Conduit uses the last sync, requires a main session and may lag. Never assign a daily effort score to an individual workout. Do not paste raw connector payloads into chat. On `ambiguous_device`, use the authorized device selection from the configured source's device list and pass `device_id`. When sharing is unavailable, stop and explain the relevant sharing setting.

Check status, observation time, partial flag, coverage, quality flags, missing values and effective component weights. Null means unknown. A score is a heuristic estimate. Use SDNN for Apple Health HRV, never convert to RMSSD. Distinguish relative activity volume from cardiovascular or muscular load. Do not infer physiological stress, fitness age, diagnoses, recovery time, causal effects or WHOOP equivalence.
