# Release and catalog review

The project owner publishes the standalone repository. No network publication or submission runs as part of installation, testing or CI.

1. Review the source, MIT license, README and data handling disclosure. Run the tests in the README. Use synthetic inputs in issue reports, fixtures and recordings. Check the staged tree and branch history for identifiers, credentials, configuration, local caches and health records. Publish only the reviewed branch or a clean archive. Avoid mirroring private development refs.
2. Publish the reviewed tree to the public GitHub repository `pawannamagiri/hermes-apple-health-analytics`. Record the release version and the full commit from `git rev-parse HEAD`. Confirm a fresh checkout at that SHA passes `hermes plugins validate . --install-deps`. Review all warnings. Test an actual read with a consenting paired device in a private profile and confirm the returned dates, units and missing inputs against the phone.
3. Copy the entry below to `plugin-catalog/hermes-apple-health-analytics.yaml` in a fork of [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent). Replace `FULL_COMMIT_SHA`. Check the version, Hermes floor and capabilities against the pinned manifest. Open a one-file PR as the owner or major contributor, include the disclosure below, and wait for catalog CI and human review.
4. The [Marketplace](https://hermesagent.com/marketplace) uses that catalog entry and the README at the reviewed commit. Each update needs a new pin and review. Recheck the [admission rules](https://github.com/NousResearch/hermes-agent/blob/main/plugin-catalog/README.md) and [submission guide](https://hermesagent.com/docs/developer-guide/plugins/catalog-submission) before submitting.

## Catalog entry template

```yaml
name: hermes-apple-health-analytics
title: Hermes Apple Health Analytics
repo: https://github.com/pawannamagiri/hermes-apple-health-analytics
sha: FULL_COMMIT_SHA
description: "Sleep, recovery, activity and cardiovascular load estimates from Apple Health via Hermes Mobile or configured Conduit. Read-only. Derived health data enters the model conversation. Requires Health sharing."
maintainer: pawannamagiri
tier: community
category: tools
requires_hermes: ">=0.23.6"
version: "1.1.0"
docs_url: https://github.com/pawannamagiri/hermes-apple-health-analytics#readme
platforms: []
capabilities:
  provides_tools: [health_analytics]
  provides_hooks: []
  provides_middleware: []
  requires_env: []
```

## Suggested PR disclosure

This release adds opt-in workout heart rate zones and interval load on Conduit. Compatible connectors can now restrict detailed reads to individual workouts or sleep intervals and return additional pages. Historical requests still use summaries. The longest Mobile sleep history uses 90 calendar dates. No historical score cache is created.

Hermes Apple Health Analytics is a headless community plugin. It registers one tool and one bundled skill. It calculates deterministic, nonclinical estimates in memory. By default it reads the active profile's device permissions, requests relevant shared health categories and can retrieve a pending request through Hermes Mobile. A profile may explicitly select the Conduit tool instead. That path reads the device overview and selected daily, hourly, sleep or workout summaries from the existing Conduit sync. Individual readings require detailed Heart sharing and explicit opt-in. `use_hrv_samples` on overnight requests reads SDNN for eligible nights. Older connectors may also include daytime records. `use_workout_samples` on strain requests requires time-window support and reads heart rate within selected workouts. The plugin filters samples in memory and returns only aggregates. Each connector has independent consent and storage. The plugin never combines sources or writes Health records.

The connector may send a wake request to its configured relay and keep its own request and result records. The analytics tool returns sensitive measurements, estimates and metadata to the Hermes session, where the model provider, history, logging and delivery settings apply. Hermes stores an optional sleep goal and an optional observed heart rate peak in the profile's plain-text settings. Results include the selected target or peak when used. Neither value goes to the connector. The plugin adds no network clients, data store, credentials, shell commands, telemetry, background jobs, self-updates, UI or Python dependencies. The formulas are independent and have no clinical or WHOOP-equivalence validation.
