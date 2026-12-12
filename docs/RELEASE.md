# Hermes Apple Health Analytics 1.1.0 (unreleased)

* Conduit users can request heart rate reserve zones, high-intensity minutes and interval load with `strain`, a selected heart rate reference and `use_workout_samples: true`.
* When several sources record a workout, the plugin selects one qualifying heart rate stream per session. Ambiguous sessions keep their summary results and report why detailed estimates are unavailable.
* On compatible hosts, detailed overnight SDNN uses individual sleep windows. Both detailed modes can read additional pages when the first 500 readings do not cover the window.
* The new workout option requires Conduit 0.260.1 or compatible window support. Summary requests, scores, historical comparisons and the response schema version stay unchanged. No settings migration is required.

## 1.0.0

This release adds three questions to the existing `health_analytics` tool. Each works with shared summaries and a completed local end date.

* `score_history` reconstructs sleep, recovery and strain scores using the personal baseline for each date. Choose one score and request individual days only when needed.
* `balance` pairs activity with the following day's recovery. An explicit heart rate reference enables recorded workout load. Correlations require enough pairs with comparable measurements.
* `changes` checks whether a measurement shifted in the same direction across two consecutive weeks.

The response schema stays at version 1. Successful results include evidence limitations. Daily scores report gaps and differences between the earlier and later halves of their reference periods. Recovery reports how much each heart signal contributes. The numerical recovery formula is unchanged. A tighter overnight HRV rule excludes readings clustered near the middle of the night.

## Installation and upgrades

Use the [installation guide](../README.md#set-up-in-a-private-profile) with a clean release tree. Verify the archive checksum against the release publisher's value. Choose one existing connector per profile. No database migration or additional Python package is needed.

If you installed the pre-release under `hermes-health-analytics`, disable that ID and move the old plugin directory outside the discovery path. In the profile's `config.yaml`, rename the key under `plugins.entries` to `hermes-apple-health-analytics` to carry over any saved settings. Install the release under the new ID and enable only that copy. Reload plugins and start a new session.

For a manual upgrade, stop or disable the plugin in the intended profile. Move the previous plugin directory outside the discovery path. Install the reviewed files into a new directory, preserve the profile settings and start a new session. Keep the previous directory until the new version is verified. To roll back, restore the previous directory and reload the plugin. A catalog installation follows the pinned version selected by Hermes.

## Acceptance checks

Run the checks in a private profile. Record the outcome without retaining device identifiers or health values in an issue or build log.

1. Run the test suite and Hermes validator from a fresh checkout. Confirm that the native discovery test runs when Hermes is importable. Confirm the tool and its bundled skill are available in the selected toolset.
2. With a paired iPhone and the official connector, grant only the requested read permission. Open Hermes on the phone. Ask for `{"kind":"trend","metric":"steps","days":7,"series":true}` over completed dates. Compare dates, time zone, units and missing days against Health. If pending, resume the same request with the returned ID and resolved end date. Never treat a queued request as a successful read.
3. Where shared, check sleep history and same-date sleep scores using the same goal. Check HRV units and the availability of hourly summaries before relying on overnight estimates. A phone can legitimately return no data.
4. For Conduit, use a profile paired directly to its own phone, with cross-profile sharing disabled. Check the last sync, metric grants and the end date of a closed-day query. Both detailed modes require detailed Heart sharing. On a compatible connector, verify that estimated zone minutes sum to covered time within rounding error. Check that omitting the detailed option leaves the activity score and summary load unchanged.
5. Confirm restrictions using synthetic fixtures for partial grants, changed or revoked access, date mismatch, truncation, missing observations and hidden identifiers. Run the [catalog checks](SUBMISSION.md) on the exact release revision.

The comparison methods have engineering coverage thresholds. Independent clinical outcomes have not been used to validate readiness, injury risk or training targets. See [the evaluation](METHODS.md#recovery-model-evaluation) and [privacy boundaries](../README.md#privacy-and-boundaries).
