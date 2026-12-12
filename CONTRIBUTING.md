# Contributing to Hermes Apple Health Analytics

## Report a bug

Search [existing issues](https://github.com/pawannamagiri/hermes-apple-health-analytics/issues) first. Include the plugin version, Hermes version, connector, expected result and actual result. For date or scoring problems, include the time zone and a small example that reproduces the problem.

**Use synthetic data only.** Keep personal health measurements, Apple Health exports, device and request IDs, profile settings, credentials and private conversations out of issues, pull requests and test fixtures. Reproduce the problem with invented values before sharing it.

## Propose a change

1. Fork the repository and create a topic branch from the latest `main`.
2. Keep the change focused. For a bug fix, add a small regression test that fails before the fix. Check how the change handles missing observations and measured zeros.
3. Run the relevant checks below. Open a pull request against `pawannamagiri/hermes-apple-health-analytics:main` and describe what changed, why and how you tested it.
4. Keep the branch up to date, address review comments and resolve conversations before merging. CI checks Python 3.11 and 3.14 and validates the plugin with two pinned Hermes versions.

## Run the checks

From the repository root, run the test suite with Python 3.11 or newer.

```sh
python3 -m unittest discover -s tests -v
```

The native discovery test runs when Hermes is importable. Otherwise it is skipped. With Hermes installed, also run the plugin validator.

```sh
hermes plugins validate . --install-deps
```

The tests use synthetic inputs. You can run them without pairing a phone or granting access to health data.

## Review analytics changes

- Keep calculations deterministic and return structured JSON. Leave presentation and interpretation to Hermes clients.
- For scoring changes, document the formula, assumptions, evidence and limitations in [Methods](docs/METHODS.md). Include a worked example and explain any effect on historical comparisons and algorithm versioning.
- For connector changes, check permission denial, revocation, profile isolation and the dates and categories requested. Keep reads limited to the inputs the calculation needs.
