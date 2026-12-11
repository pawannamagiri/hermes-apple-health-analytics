---
name: analytics
description: Use health_analytics for personal sleep scores, sleep need and debt, recovery, strain, workout effort, Apple Health trends, and exercise–sleep patterns.
---

Use this skill only for a user's own requested health analysis in a private context. The profile uses either the official Hermes Mobile connector (default) or explicitly selected Conduit summaries. Both require the relevant Health categories shared with that profile. Respect device and platform permissions. Never switch sources, inspect storage, request write access or route around an unavailable tool.

Call `health_analytics` directly. Choose one `kind` and the minimum scope.

- `sleep` returns sleep ending on `date`, its score, timing consistency, target and seven-night gross shortfall. For last night use the local wake date. Set `target_hours` (4–12) only for a user-specified target.
- `recovery` compares daily HRV and resting heart rate with prior readings. Sleep is context. An optional `target_hours` affects that context only.
- `strain` compares measured exercise minutes or active energy with prior days. Check which metric was selected. A day in progress is incomplete.
- `workouts` returns sessions starting on the requested date. Distinguish recorded and estimated effort, duration and heart rate from effort × minutes.
- `trend` requires one `metric` from sleep, heart_rate_variability, resting_heart_rate, respiratory_rate, wrist_temperature, vo2_max, exercise_minutes, active_energy or steps. Use `series: true` only if daily points are needed.
- `patterns` compares weekday and weekend sleep and pairs activity with the following sleep duration and efficiency. A correlation describes an association only.

Use ISO calendar `date` and an IANA `timezone` matching the device if known. Daily queries default to today. Trend and patterns default to yesterday and accept `days` from 7 to 90 (default 28), including the end date. Examples are `{"kind":"sleep"}` and `{"kind":"trend","metric":"vo2_max","days":90}`.

For Mobile `pending`, repeat the same tool with the returned `request_id`, original arguments and resolved date. Omit timezone if originally omitted. Avoid duplicate requests and polling loops. Conduit uses the last sync, requires a main session and may lag. Never assign a daily effort score to an individual workout. Do not paste raw connector payloads into chat. On `ambiguous_device`, use the authorized device selection from the configured source's device list and pass `device_id`. When sharing is unavailable, stop and explain the relevant sharing setting.

Check status, observation time, partial flag, coverage, quality flags, missing values and effective component weights. Null means unknown. A score is a heuristic estimate. Use SDNN for Apple Health HRV, never convert to RMSSD. Distinguish relative activity volume from cardiovascular or muscular load. Do not infer physiological stress, fitness age, diagnoses, recovery time, causal effects or WHOOP equivalence.
