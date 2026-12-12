import importlib.util
import json
import sys
import unittest
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from health_analytics import dip, mobile


DEVICE = "synthetic-device"
REQUEST_ID = "2b1d1c95617f4c94a73b350115554168"
NOW = datetime(2026, 3, 9, 16, tzinfo=UTC)


def device(metrics, device_id=DEVICE, grants=None):
    return {
        "id": device_id,
        "name": "private-name",
        "grants": ["health.read"] if grants is None else grants,
        "scope": {"health_metrics": metrics, "health_write_metrics": ["weight"]},
    }


def overnight_payload(cutoff):
    start = datetime.fromisoformat("2026-03-08T22:00:00+05:30")
    hour = timedelta(hours=1)
    bounds = [start + index * hour for index in range(9)]
    partial_start = datetime.fromisoformat("2026-03-09T07:00:00+05:30")
    return {
        "interval": "hour",
        "time_zone": "Asia/Kolkata",
        "buckets": [
            *({"start": lower.isoformat(), "end": upper.isoformat()} for lower, upper in zip(bounds, bounds[1:])),
            {"start": partial_start.isoformat(), "end": cutoff.isoformat()},
        ],
        "metrics": {
            "sleep": {"nights": [
                {"start": "2026-03-08T00:00:00+05:30", "end": "2026-03-08T06:00:00+05:30", "asleep_hours": 6},
                {"start": start.isoformat(), "end": bounds[-1].isoformat(), "asleep_hours": 8},
            ]},
            "heart_rate": {"unit": "bpm", "series": [60] * 8 + [99]},
            "heart_rate_variability": {"unit": "ms", "series": [45] * 8 + [99]},
        },
    }


class Connector:
    def __init__(self, *devices, enabled=True):
        self.enabled = enabled
        self.settings = {}
        self.access = {"profile": "private-profile", "devices": list(devices)}
        self.calls = []
        self.status = "succeeded"
        self.change_receipt = None
        self.saved_query = None

    def get_config(self, key, default=None):
        return self.settings.get(key, default)

    def has_plugin(self, name):
        return self.enabled and name == mobile.CONNECTOR

    def dispatch_tool(self, name, args):
        self.calls.append((name, deepcopy(args)))
        if name == "mobile_devices":
            return json.dumps(self.access)
        if name == "mobile_health_summary":
            selected = args["device_id"]
            self.saved_query = {key: args[key] for key in ("start", "end", "metrics", "interval")}
        elif name == "mobile_request_result":
            selected = DEVICE
        else:
            raise AssertionError(name)
        receipt = {
            "id": REQUEST_ID,
            "profile": self.access["profile"],
            "operation": "health.summary",
            "device_id": selected,
            "current_access": deepcopy(self.access),
            "arguments": deepcopy(self.saved_query),
            "status": self.status,
            "created_at": NOW.timestamp(),
            "result": {"status": "succeeded", "observed_at": "2026-03-09T16:00:01Z", "data": {"raw": "private-sample"}},
        }
        if self.change_receipt:
            self.change_receipt(receipt)
        return json.dumps(receipt)


class MobileTests(unittest.TestCase):
    def run_tool(self, ctx, now=NOW, **args):
        with patch.object(mobile, "_now", return_value=now):
            raw = mobile.health_analytics(ctx, args)
        for private in (DEVICE, "private-name", "private-profile", "private-sample", "private-error"):
            self.assertNotIn(private, raw)
        return json.loads(raw)

    def load_plugin(self):
        source = Path(__file__).resolve().parents[1] / "__init__.py"
        spec = importlib.util.spec_from_file_location("test_plugin", source, submodule_search_locations=[str(source.parent)])
        package = importlib.util.module_from_spec(spec)
        self.enterContext(patch.dict(sys.modules, {spec.name: package}))
        spec.loader.exec_module(package)
        return package

    def test_registers_native_tool_and_skill(self):
        package = self.load_plugin()
        source = Path(package.__file__)
        tools, skills = [], []
        ctx = Connector(enabled=False)
        ctx.register_tool = lambda **entry: tools.append(entry)
        ctx.register_skill = lambda *args: skills.append(args)
        package.register(ctx)
        self.assertEqual(len(tools), 1)
        self.assertEqual((tools[0]["name"], tools[0]["toolset"]), ("health_analytics", "mobile_device"))
        self.assertEqual(json.loads(tools[0]["handler"]({"kind": "workouts"}))["code"], "connector_unavailable")
        self.assertEqual(skills, [("analytics", source.parent / "skills" / "analytics" / "SKILL.md")])

    def test_registers_conduit_and_forwards_session_and_validated_dates(self):
        package = self.load_plugin()
        ctx = Connector(device(["workouts"]))
        ctx.settings["source"] = "conduit"
        ctx.register_tool = Mock()
        ctx.register_skill = Mock()
        available = {mobile.CONNECTOR}
        ctx.has_plugin = Mock(side_effect=lambda name: name in available)
        package.register(ctx)
        ctx.register_tool.assert_called_once()
        entry = ctx.register_tool.call_args.kwargs
        self.assertEqual((entry["name"], entry["toolset"]), ("health_analytics", "conduit"))
        self.assertNotIn("source", entry["schema"]["parameters"]["properties"])
        self.assertFalse(entry["check_fn"]())
        ctx.has_plugin.assert_called_once_with("conduit_push")

        def complete(_ctx, _args, envelope, *_context):
            envelope.update(status="ok")
            envelope["provenance"]["source"] = "conduit_health"

        apply_conduit = Mock(side_effect=complete)
        plugin_mobile = sys.modules[f"{package.__name__}.health_analytics.mobile"]
        modules = {f"{package.__name__}.health_analytics.conduit": SimpleNamespace(apply_conduit=apply_conduit)}
        args = {"kind": "workouts", "timezone": "UTC"}
        with patch.dict(sys.modules, modules), patch.object(plugin_mobile, "_now", return_value=NOW):
            handler = entry["handler"]
            available.add("conduit_push")
            self.assertTrue(entry["check_fn"]())
            self.assertEqual(json.loads(handler({**args, "request_id": REQUEST_ID}))["code"], "invalid_arguments")
            apply_conduit.assert_not_called()

            for query, requested_day in ((args, None), ({**args, "date": "2026-03-08"}, date(2026, 3, 8))):
                with self.subTest(requested_day=requested_day):
                    result = json.loads(handler(query, session_id="synthetic-session"))
                    self.assertEqual(result["status"], "ok")
                    self.assertEqual(result["provenance"]["source"], "conduit_health")
                    forwarded = apply_conduit.call_args.args
                    self.assertEqual(forwarded[:2], (ctx, query))
                    self.assertEqual(forwarded[3:], (mobile.ZoneInfo("UTC"), requested_day, NOW, "synthetic-session"))

            apply_conduit.side_effect = RuntimeError("private-error")
            self.assertEqual(json.loads(handler(args))["code"], "analytics_failed")
            ctx.settings["source"] = "mobile"
            self.assertFalse(entry["check_fn"]())
            self.assertEqual(json.loads(handler(args))["code"], "source_changed")
            self.assertEqual(apply_conduit.call_count, 3)
        self.assertEqual(ctx.calls, [])

    def test_rejects_invalid_source_and_model_override_without_dispatch(self):
        package = self.load_plugin()
        ctx = Connector(device(["workouts"]))
        ctx.register_tool = Mock()
        ctx.register_skill = Mock()
        ctx.settings["source"] = "unknown"
        package.register(ctx)
        ctx.register_tool.assert_not_called()

        ctx.settings["source"] = "mobile"
        package.register(ctx)
        entry = ctx.register_tool.call_args.kwargs
        self.assertTrue(entry["check_fn"]())
        handler = entry["handler"]
        args = {"kind": "workouts"}
        self.assertEqual(json.loads(handler({**args, "source": "conduit"}))["code"], "invalid_arguments")
        ctx.settings["source"] = "conduit"
        with patch.object(ctx, "get_config", wraps=ctx.get_config) as config:
            result = json.loads(handler({"kind": "strain", "use_profile_peak": True}))
        self.assertEqual(result["code"], "source_changed")
        config.assert_called_once_with("source", "mobile")
        ctx.settings["source"] = "unknown"
        self.assertFalse(entry["check_fn"]())
        self.assertEqual(json.loads(handler(args))["code"], "invalid_source")
        self.assertEqual(ctx.calls, [])

    def test_uses_one_scoped_query_spanning_dst(self):
        ctx = Connector(device(["sleep", "resting_heart_rate", "steps"]))
        with patch.object(mobile, "_analytics", return_value=({"score": 73}, ["synthetic_flag"])) as calculate:
            result = self.run_tool(ctx, kind="recovery", date="2026-03-08", timezone="America/Chicago", target_hours=8)
        self.assertEqual(ctx.calls, [
            ("mobile_devices", {}),
            ("mobile_health_summary", {
                "metrics": ["sleep", "resting_heart_rate"], "interval": "day", "device_id": DEVICE,
                "start": "2026-02-07T00:00:00-06:00", "end": "2026-03-09T00:00:00-05:00",
                "wait_seconds": 15, "notify_when_ready": False,
            }),
        ])
        self.assertEqual(calculate.call_args.args[2:5], (["sleep", "resting_heart_rate"], date(2026, 2, 8), date(2026, 3, 8)))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["range"]["start_date"], "2026-02-08")
        self.assertFalse(result["range"]["partial"])
        self.assertEqual(result["missing_categories"], ["heart_rate_variability"])
        self.assertEqual(result["quality_flags"], ["synthetic_flag"])
        self.assertEqual(result["provenance"], {
            "source": "hermes_mobile_health_summary", "assumed_platform": "apple_health",
            "metrics": ["sleep", "resting_heart_rate"], "observed_at": "2026-03-09T16:00:01+00:00",
        })
        self.assertEqual(result["data"], {"score": 73})

    def test_automatic_recovery_reads_oldest_sleep_for_prior_debt(self):
        ctx = Connector(device(["sleep", "resting_heart_rate"]))
        day = date(2026, 3, 8)
        # D-35 gives D-7 its 14th prior observation and changes its base goal.
        nights = [
            {"end": f"{day - timedelta(days=offset)}T12:00:00Z", "asleep_hours": 6 if 1 <= offset <= 7 else 7}
            for offset in (*range(21), 35)
        ]
        nights[-1]["start"] = "2026-02-01T04:00:00Z"
        ctx.change_receipt = lambda receipt: receipt["result"]["data"].update(sleep={"nights": nights})

        result = self.run_tool(ctx, kind="recovery", date=day.isoformat(), timezone="America/Chicago")
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual([name for name, _ in ctx.calls], ["mobile_devices", "mobile_health_summary"])
        self.assertEqual(ctx.saved_query, {
            "start": "2026-01-31T00:00:00-06:00", "end": "2026-03-09T00:00:00-05:00",
            "metrics": ["sleep", "resting_heart_rate"], "interval": "day",
        })
        self.assertEqual(result["range"]["start_date"], "2026-02-01")
        sleep = result["data"]["components"]["sleep"]
        self.assertEqual(sleep["target"], {"value": 7, "unit": "h", "source": "prior_q75", "estimated": True})
        self.assertEqual(sleep["scoring_target"], {
            "value": 8, "unit": "h", "method": "prior_net_debt_7d", "prior_n": 7,
            "prior_debt": 7, "extra": 1, "reason": None,
        })
        self.assertEqual(sleep["score"], 87.5)

    def test_heart_only_recovery_keeps_28_day_window(self):
        ctx = Connector(device(["resting_heart_rate"]), device(["sleep"], "write-only", ["health.write"]))
        result = self.run_tool(ctx, kind="recovery", date="2026-03-08", timezone="America/Chicago")
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["missing_categories"], ["sleep", "heart_rate_variability"])
        self.assertEqual(result["range"]["start_date"], "2026-02-08")
        self.assertEqual(ctx.saved_query, {
            "start": "2026-02-08T00:00:00-06:00", "end": "2026-03-09T00:00:00-05:00",
            "metrics": ["resting_heart_rate"], "interval": "day",
        })

    def test_vitals_requests_only_selected_granted_metrics_for_today_and_28_prior_days(self):
        respiratory, wrist = "respiratory_rate", "wrist_temperature"
        payload = {
            "buckets": [{"start": "2026-03-09T00:00:00Z", "end": "2026-03-09T16:00:00Z"}],
            "metrics": {
                respiratory: {"unit": "breaths/min", "series": [15.2]},
                wrist: {"unit": "°C", "series": [34.7]},
            },
        }
        cases = (
            ([wrist, respiratory], {}, [respiratory, wrist], []),
            ([wrist, respiratory], {"metric": wrist}, [wrist], []),
            ([wrist, respiratory], {"metric": respiratory}, [respiratory], []),
            ([respiratory], {}, [respiratory], [wrist]),
            ([wrist], {}, [wrist], [respiratory]),
        )
        for grants, options, metrics, missing in cases:
            with self.subTest(grants=grants, options=options):
                ctx = Connector(device(["sleep", "steps", *grants]))
                ctx.change_receipt = lambda receipt: receipt["result"]["data"].update(payload)
                result = self.run_tool(ctx, kind="vitals", timezone="UTC", **options)
                self.assertEqual(result["status"], "ok", result)
                self.assertEqual(result["date"], "2026-03-09")
                self.assertEqual([name for name, _ in ctx.calls], ["mobile_devices", "mobile_health_summary"])
                self.assertEqual(ctx.saved_query, {
                    "start": "2026-02-09T00:00:00+00:00", "end": "2026-03-09T16:00:00+00:00",
                    "metrics": metrics, "interval": "day",
                })
                self.assertEqual(result["provenance"]["metrics"], metrics)
                self.assertEqual(result["missing_categories"], missing)
                data = result["data"]
                wanted = [options["metric"]] if options else [respiratory, wrist]
                self.assertEqual([metric for metric in data if metric in (respiratory, wrist)], wanted)
                for metric in metrics:
                    self.assertEqual(data[metric]["value"], payload["metrics"][metric]["series"][0])
                for metric in missing:
                    self.assertIsNone(data[metric]["value"])
                    self.assertEqual(data[metric]["reason"], "missing_value")

    def test_recovery_adds_vitals_only_when_requested_and_preserves_score(self):
        recovery_metrics = ["sleep", "heart_rate_variability", "resting_heart_rate"]
        vitals_metrics = ["respiratory_rate", "wrist_temperature"]
        ctx = Connector(device(["steps", *vitals_metrics, *recovery_metrics]))
        days = [NOW.date() - timedelta(days=offset) for offset in range(14, -1, -1)]
        payload = {
            "buckets": [
                {"start": f"{day}T00:00:00Z", "end": f"{day + timedelta(days=1)}T00:00:00Z"}
                for day in days[:-1]
            ] + [{"start": f"{days[-1]}T00:00:00Z", "end": NOW.isoformat()}],
            "metrics": {
                "heart_rate_variability": {"unit": "ms", "series": [50] * 14 + [55]},
                "resting_heart_rate": {"unit": "bpm", "series": [65] * 14 + [62]},
                "respiratory_rate": {"unit": "breaths/min", "series": [15] * 14 + [16]},
                "wrist_temperature": {"unit": "°C", "series": [34] * 14 + [35]},
            },
        }
        ctx.change_receipt = lambda receipt: receipt["result"]["data"].update(payload)
        options = {"kind": "recovery", "timezone": "UTC", "target_hours": 8}

        ordinary = self.run_tool(ctx, **options)
        self.assertEqual(ordinary["status"], "ok", ordinary)
        self.assertEqual(ctx.saved_query["metrics"], recovery_metrics)
        self.assertNotIn("vitals", ordinary["data"])
        self.assertIsNotNone(ordinary["data"]["score"])
        self.assertEqual(self.run_tool(ctx, **options, include_vitals=False), ordinary)
        self.assertEqual(ctx.saved_query["metrics"], recovery_metrics)

        ctx.calls.clear()
        combined = self.run_tool(ctx, **options, include_vitals=True)
        self.assertEqual(combined["status"], "ok", combined)
        self.assertEqual([name for name, _ in ctx.calls], ["mobile_devices", "mobile_health_summary"])
        self.assertEqual(ctx.saved_query["metrics"], recovery_metrics + vitals_metrics)
        vitals = self.run_tool(ctx, kind="vitals", timezone="UTC")
        self.assertEqual(vitals["status"], "ok", vitals)
        self.assertEqual(combined["data"], {**ordinary["data"], "vitals": vitals["data"]})

    def test_sleep_goal_precedence_and_queries_across_profiles(self):
        first, second = (Connector(device(["sleep"])) for _ in range(2))
        first.settings["sleep_goal_hours"] = 7.5
        second.access["profile"] = "another-private-profile"
        night = {
            "end": "2026-03-09T07:00:00Z", "asleep_hours": 6,
            "deep_hours": 1.5, "core_hours": 3.3, "rem_hours": 1.2,
        }
        for ctx, unspecified in ((first, 0), (second, 0.02)):
            payload = {"sleep": {"nights": [{**night, "unspecified_hours": unspecified}]}}
            ctx.change_receipt = lambda receipt, payload=payload: receipt["result"].update(data=payload)

        cases = (
            (first, {}, 7.5, "profile", 80, 1.5, "2026-02-08", "2026-02-09"),
            (second, {}, 8, "adult_default", 75, 2, "2026-02-01", "2026-02-02"),
            (first, {"target_hours": 10}, 10, "explicit", 60, 4, "2026-02-08", "2026-02-09"),
        )
        for ctx, options, target, source, score, shortfall, query_start, start_date in cases:
            with self.subTest(source=source):
                ctx.calls.clear()
                result = self.run_tool(ctx, kind="sleep", timezone="UTC", **options)
                self.assertEqual(result["status"], "ok", result)
                self.assertEqual(result["range"]["start_date"], start_date)
                self.assertEqual(ctx.calls, [
                    ("mobile_devices", {}),
                    ("mobile_health_summary", {
                        "start": f"{query_start}T00:00:00+00:00", "end": "2026-03-09T16:00:00+00:00",
                        "metrics": ["sleep"], "interval": "day", "device_id": DEVICE,
                        "wait_seconds": 15, "notify_when_ready": False,
                    }),
                ])
                data = result["data"]
                stages = data["stage_comparison"]
                expected = ("incomplete_stages", None, None) if ctx is second else ("insufficient_history", 25, 20)
                self.assertEqual((stages["status"], stages["deep"]["share_pct"], stages["rem"]["share_pct"]), expected)
                self.assertEqual(stages["score_weight"], 0)
                self.assertEqual(data["target"], {
                    "value": target, "source": source, "unit": "h", "estimated": source == "adult_default",
                })
                self.assertEqual(data["scoring_target"], {
                    "value": target, "unit": "h", "method": "base_only", "prior_n": 0,
                    "prior_debt": None, "extra": 0, "reason": "incomplete_window",
                })
                self.assertEqual(data["score"], score)
                self.assertEqual(data["shortfall_7d"]["value"], shortfall)
                self.assertIsNone(data["sleep_debt_7d"]["value"])
                scenario = data["next_night"]
                self.assertEqual(scenario["wake_date"], "2026-03-10")
                self.assertEqual(scenario["base_target"], data["target"])
                self.assertIsNone(scenario["value"])

    def test_mobile_sleep_leaves_awake_segments_unavailable(self):
        ctx = Connector(device(["sleep", "steps"]))
        payload = {"sleep": {"nights": [{
            "end": "2026-03-09T07:00:00Z", "asleep_hours": 7.5, "in_bed_hours": 8,
            "awake_hours": 0.5, "wake_count": 4, "awake_segments": 4,
        }]}}
        ctx.change_receipt = lambda receipt: receipt["result"].update(data=payload)
        result = self.run_tool(ctx, kind="sleep", timezone="UTC", target_hours=8)

        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(ctx.calls, [
            ("mobile_devices", {}),
            ("mobile_health_summary", {
                "start": "2026-02-08T00:00:00+00:00", "end": "2026-03-09T16:00:00+00:00",
                "metrics": ["sleep"], "interval": "day", "device_id": DEVICE,
                "wait_seconds": 15, "notify_when_ready": False,
            }),
        ])
        continuity = result["data"]["continuity"]
        for metric, value in (("awake_minutes", 30), ("awake_segments", None), ("efficiency_pct", 93.75)):
            self.assertEqual(continuity[metric], {"value": value, "prior_n": 0, "median": None, "delta": None})

    def test_mobile_sleep_timing_uses_existing_summary(self):
        ctx = Connector(device(["sleep", "steps"]))
        day = NOW.date()
        nights = [{
            "start": f"{day}T07:30:00Z", "end": f"{day}T14:15:00Z", "asleep_hours": 6.5,
        }]
        for offset in (*range(1, 14), 28):
            wake_day = day - timedelta(days=offset)
            # Local starts alternate between 23:30 and 00:10, with a 23:50 circular mean.
            start_time = "06:30" if offset % 2 else "07:10"
            nights.append({
                "start": f"{wake_day}T{start_time}:00Z", "end": f"{wake_day}T14:30:00Z", "asleep_hours": 7,
            })
        ctx.change_receipt = lambda receipt: receipt["result"]["data"].update(sleep={"nights": nights})

        options = {"timezone": "America/Phoenix", "target_hours": 8}
        sleep = self.run_tool(ctx, kind="sleep", **options)
        recovery = self.run_tool(ctx, kind="recovery", **options)
        expected_calls = [
            ("mobile_devices", {}),
            ("mobile_health_summary", {
                "start": "2026-02-08T00:00:00-07:00", "end": "2026-03-09T09:00:00-07:00",
                "metrics": ["sleep"], "interval": "day", "device_id": DEVICE,
                "wait_seconds": 15, "notify_when_ready": False,
            }),
        ]
        self.assertEqual(ctx.calls, expected_calls * 2)
        self.assertEqual(sleep["status"], "ok", sleep)
        self.assertEqual(recovery["status"], "ok", recovery)
        self.assertNotIn("timing_baseline_28d", recovery["data"])

        data = sleep["data"]
        self.assertEqual(data["timing_consistency_14d"], {
            "unit": "min",
            "night_start": {"median_change": 40, "pair_n": 13},
            "night_end": {"median_change": 0, "pair_n": 13},
        })
        baseline = data["timing_baseline_28d"]
        for label, value, mean, delta in (("night_start", 30, 1430, 40), ("night_end", 435, 450, -15)):
            with self.subTest(label=label):
                expected = {"value": value, "mean": mean, "prior_n": 14, "delta": delta}
                self.assertEqual({key: baseline[label][key] for key in expected}, expected)

    def test_invalid_sleep_goal_is_scoped_and_validated_before_dispatch(self):
        ctx = Connector(device(["sleep", "workouts"]))
        for goal in (True, "8", None, 3.99, 12.01, float("nan"), float("inf"), -float("inf")):
            with self.subTest(goal=goal):
                ctx.settings["sleep_goal_hours"] = goal
                result = self.run_tool(ctx, kind="sleep", timezone="UTC")
                self.assertEqual((result["status"], result["code"], result["data"]), ("error", "invalid_sleep_goal", None))
        self.assertEqual(ctx.calls, [])

        with patch.object(ctx, "get_config", wraps=ctx.get_config) as config:
            result = self.run_tool(ctx, kind="workouts", timezone="UTC")
            config.assert_called_once_with("source", "mobile")
        self.assertEqual(result["status"], "ok", result)
        self.assertNotIn("target", result["data"])

    def test_pending_resume_uses_earlier_today_cutoff(self):
        ctx = Connector(device(["workouts"]))
        ctx.status = "running"
        pending = self.run_tool(ctx, NOW.replace(microsecond=654321), kind="workouts", timezone="UTC")
        self.assertEqual(pending["status"], "pending")
        self.assertEqual(pending["request_id"], REQUEST_ID)
        self.assertEqual(ctx.saved_query["end"], "2026-03-09T16:00:00+00:00")
        still_pending = self.run_tool(ctx, NOW.replace(minute=11), kind="workouts", timezone="UTC", request_id=REQUEST_ID)
        self.assertEqual(still_pending["status"], "pending")
        self.assertEqual(still_pending["range"]["as_of"], pending["range"]["as_of"])

        ctx.status = "succeeded"
        with patch.object(mobile, "_analytics", return_value=({"workouts": []}, [])) as calculate:
            resumed = self.run_tool(ctx, NOW.replace(minute=12), kind="workouts", timezone="UTC", request_id=REQUEST_ID)
        self.assertEqual([name for name, _ in ctx.calls], [
            "mobile_devices", "mobile_health_summary", "mobile_devices", "mobile_request_result",
            "mobile_devices", "mobile_request_result",
        ])
        self.assertEqual(ctx.calls[-1][1], {"request_id": REQUEST_ID, "wait_seconds": 15})
        self.assertEqual(resumed["status"], "ok")
        self.assertEqual(calculate.call_args.args[1]["end"], pending["range"]["as_of"])
        self.assertNotIn(REQUEST_ID, json.dumps(resumed))
        self.assertTrue(resumed["range"]["partial"])
        self.assertEqual(resumed["range"]["as_of"], pending["range"]["as_of"])

        with patch.object(mobile, "_analytics", return_value=({"workouts": []}, [])):
            after_midnight = self.run_tool(
                ctx, datetime(2026, 3, 10, 0, 1, tzinfo=UTC), kind="workouts", timezone="UTC",
                date=pending["date"], request_id=REQUEST_ID,
            )
        self.assertEqual(after_midnight["status"], "ok")
        self.assertTrue(after_midnight["range"]["partial"])
        self.assertEqual(after_midnight["range"]["as_of"], pending["range"]["as_of"])

    def test_heart_rate_dip_resumes_one_hourly_query_at_the_verified_cutoff(self):
        cutoff = NOW.replace(minute=20)
        zone = mobile.ZoneInfo("Asia/Kolkata")
        nights = [
            {"start": "2026-03-07T22:00:00+05:30", "end": "2026-03-08T06:00:00+05:30", "asleep_hours": 7},
            {"start": "2026-03-08T22:00:00+05:30", "end": "2026-03-09T06:00:00+05:30", "asleep_hours": 7},
        ]
        waking = datetime.fromisoformat(nights[0]["end"])
        hour = timedelta(hours=1)
        buckets = [
            {"start": (waking + index * hour).isoformat(), "end": (waking + (index + 1) * hour).isoformat()}
            for index in range(24)
        ]
        partial = {"start": "2026-03-09T21:00:00+05:30", "end": "2026-03-09T21:50:00+05:30"}
        payload = {
            "interval": "hour",
            "sleep": {"nights": nights},
            "metrics": {"heart_rate": {"unit": "count/min", "series": [None] + [75] * 15 + [60] * 8 + [99]}},
            "buckets": [*buckets, partial],
        }
        ctx = Connector(device(["sleep", "heart_rate", "steps"]), device(["sleep"], "sleep-only"))
        ctx.status = "running"

        def complete(receipt):
            receipt["created_at"] = cutoff.timestamp()
            receipt["result"].update(data=payload, observed_at=cutoff.isoformat())

        ctx.change_receipt = complete
        args = {"kind": "heart_rate_dip", "timezone": zone.key}
        with patch.object(dip, "heart_rate_dip", wraps=dip.heart_rate_dip) as calculate:
            pending = self.run_tool(ctx, cutoff, **args)
            self.assertEqual((pending["status"], pending["request_id"]), ("pending", REQUEST_ID))
            self.assertEqual(pending["date"], "2026-03-09")
            self.assertEqual(pending["range"]["start_date"], "2026-03-08")
            calculate.assert_not_called()
            self.assertEqual(ctx.saved_query, {
                "start": "2026-03-07T00:00:00+05:30", "end": "2026-03-09T21:50:00+05:30",
                "metrics": ["sleep", "heart_rate"], "interval": "hour",
            })

            ctx.status = "succeeded"
            resumed = self.run_tool(ctx, cutoff + timedelta(minutes=10), request_id=REQUEST_ID, **args)

        self.assertEqual(resumed["status"], "ok", resumed)
        data = resumed["data"]
        self.assertEqual(data["value"], 20)
        self.assertEqual(data["waking"], {"eligible_hours": 16, "observed_hours": 15, "minimum_hours": 8, "mean_bpm": 75})
        self.assertEqual(data["night"], {"eligible_hours": 8, "observed_hours": 8, "minimum_hours": 4, "mean_bpm": 60})
        self.assertEqual(resumed["range"]["as_of"], pending["range"]["as_of"])
        self.assertNotIn(REQUEST_ID, json.dumps(resumed))
        self.assertNotIn(nights[0]["start"], json.dumps(resumed))
        self.assertEqual([name for name, _ in ctx.calls], [
            "mobile_devices", "mobile_health_summary", "mobile_devices", "mobile_request_result",
        ])
        calculate.assert_called_once()
        hourly = calculate.call_args.args[1]
        self.assertEqual(len(hourly), 24)
        self.assertNotIn(datetime(2026, 3, 9, 15, 30, tzinfo=UTC), hourly)

    def test_heart_rate_dip_requires_both_grants_on_one_device(self):
        for devices, options, missing in (
            ((device(["sleep"]),), {}, ["heart_rate"]),
            ((device(["heart_rate"]),), {}, ["sleep"]),
            ((device(["sleep"]), device(["sleep", "heart_rate"], "other")), {"device_id": DEVICE}, ["heart_rate"]),
            ((device(["sleep"]), device(["heart_rate"], "other")), {}, ["sleep", "heart_rate"]),
            ((device(["sleep", "heart_rate"], grants=["health.write"]),), {}, ["sleep", "heart_rate"]),
        ):
            with self.subTest(devices=devices, options=options):
                ctx = Connector(*devices)
                result = self.run_tool(ctx, kind="heart_rate_dip", timezone="UTC", **options)
                self.assertEqual((result["status"], result["code"]), ("unavailable", "no_health_access"))
                self.assertEqual(result["missing_categories"], missing)
                self.assertEqual(ctx.calls, [("mobile_devices", {})])

    def test_heart_rate_dip_rejects_invalid_receipts_and_revoked_grants(self):
        cases = (
            (lambda receipt: receipt["arguments"].update(interval="day"), "error", "request_mismatch"),
            (lambda receipt: receipt["result"].update(data={"interval": "day"}), "error", "request_mismatch"),
            (lambda receipt: receipt["result"].update(data={}), "error", "request_mismatch"),
            (lambda receipt: receipt["result"]["data"].update(interval="hour", time_zone="private-error"),
             "unavailable", "invalid_time_zone"),
            (lambda receipt: receipt["result"]["data"].update(interval="hour", time_zone=None),
             "unavailable", "invalid_time_zone"),
            (lambda receipt: receipt["result"]["data"].update(interval="hour", time_zone="Etc/UTC"),
             "unavailable", "time_zone_mismatch"),
            (lambda receipt: receipt["current_access"]["devices"][0]["scope"].update(health_metrics=["sleep"]),
             "unavailable", "access_changed"),
        )
        for change, status, code in cases:
            with self.subTest(change=change, code=code):
                ctx = Connector(device(["sleep", "heart_rate"]))
                ctx.change_receipt = change
                with patch.object(mobile, "_mobile_heart_rate_dip") as calculate:
                    result = self.run_tool(ctx, kind="heart_rate_dip", timezone="UTC")
                self.assertEqual((result["status"], result["code"]), (status, code))
                self.assertIsNone(result["data"])
                calculate.assert_not_called()

    def test_heart_rate_dip_rejects_invalid_hourly_buckets(self):
        start, cutoff = NOW.replace(hour=14), NOW.replace(minute=20)
        full = {"start": "2026-03-09T15:00:00Z", "end": "2026-03-09T16:00:00Z"}
        partial = {"start": full["end"], "end": cutoff.isoformat()}
        cases = (
            ([full], []),
            ([full, full], [70, 70]),
            ([partial, full], [70, 70]),
            ([{**full, "start": "2026-03-09T15:00:00"}], [70]),
            ([{**full, "start": "2026-03-09T13:00:00Z", "end": "2026-03-09T14:00:00Z"}], [70]),
            ([{**full, "start": "2026-03-09T15:10:00Z", "end": "2026-03-09T16:10:00Z"}], [70]),
            ([{**partial, "end": "2026-03-09T16:10:00Z"}], [70]),
            ([{**partial, "end": "2026-03-09T16:21:00Z"}], [70]),
        )
        for buckets, series in cases:
            with self.subTest(buckets=buckets, series=series):
                with self.assertRaisesRegex(mobile.AnalyticsError, "^invalid_response$"):
                    mobile._hourly_heart_rates(buckets, series, start, cutoff, UTC)

    def test_overnight_resumes_one_hourly_query_at_the_verified_cutoff(self):
        from health_analytics import overnight

        cutoff = NOW.replace(hour=2, minute=20)
        metrics = ["sleep", "heart_rate", "heart_rate_variability"]
        ctx = Connector(device(metrics))
        ctx.status = "pending"

        def complete(receipt):
            receipt["created_at"] = cutoff.timestamp()
            receipt["result"].update(data=overnight_payload(cutoff), observed_at=cutoff.isoformat())

        ctx.change_receipt = complete
        args = {"kind": "overnight", "date": "2026-03-09", "timezone": "Asia/Kolkata", "use_hrv_samples": False}
        with patch.object(overnight, "overnight", wraps=overnight.overnight) as calculate:
            pending = self.run_tool(ctx, cutoff, **args)
            self.assertEqual((pending["status"], pending["request_id"]), ("pending", REQUEST_ID))
            self.assertEqual(pending["range"]["start_date"], args["date"])
            self.assertEqual(ctx.saved_query, {
                "start": "2026-03-08T00:00:00+05:30", "end": "2026-03-09T07:50:00+05:30",
                "metrics": metrics, "interval": "hour",
            })
            calculate.assert_not_called()

            ctx.status = "succeeded"
            result = self.run_tool(ctx, cutoff + timedelta(minutes=10), request_id=REQUEST_ID, **args)

        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["range"]["as_of"], pending["range"]["as_of"])
        self.assertIn("overnight_history_unavailable", result["quality_flags"])
        self.assertEqual(result["data"]["heart_rate"]["value"], 60)
        self.assertEqual(result["data"]["hrv_sdnn"]["value"], 45)
        self.assertEqual([name for name, _ in ctx.calls], [
            "mobile_devices", "mobile_health_summary", "mobile_devices", "mobile_request_result",
        ])
        calculate.assert_called_once()
        windows, day, _, heart_rates, hrv_hourly = calculate.call_args.args
        self.assertEqual(list(windows), [day])
        first = datetime(2026, 3, 8, 16, 30, tzinfo=UTC)
        hours = [first + timedelta(hours=index) for index in range(8)]
        self.assertEqual(heart_rates, dict.fromkeys(hours, 60))
        self.assertEqual(hrv_hourly, dict.fromkeys(hours, 45))

    def test_overnight_ignores_optional_hrv_without_granted_ms_series(self):
        cutoff = NOW.replace(hour=2, minute=20)
        hrv = "heart_rate_variability"
        for granted, unit in ((False, "ms"), (True, None), (True, "s")):
            with self.subTest(granted=granted, unit=unit):
                metrics = ["sleep", "heart_rate", hrv] if granted else ["sleep", "heart_rate"]
                ctx = Connector(device(metrics), device([hrv], "hrv-only"))
                payload = overnight_payload(cutoff)
                if unit is None:
                    del payload["metrics"][hrv]
                else:
                    payload["metrics"][hrv]["unit"] = unit
                ctx.change_receipt = lambda receipt: receipt["result"].update(data=payload, observed_at=cutoff.isoformat())

                result = self.run_tool(ctx, cutoff, kind="overnight", timezone="Asia/Kolkata")

                self.assertEqual(result["status"], "ok", result)
                self.assertEqual(ctx.saved_query["metrics"], metrics)
                self.assertEqual(result["missing_categories"], [] if granted else [hrv])
                self.assertEqual(result["data"]["heart_rate"]["value"], 60)
                self.assertIsNone(result["data"]["hrv_sdnn"]["value"])

    def test_overnight_requires_sleep_and_heart_rate_on_one_device(self):
        ctx = Connector(device(["sleep", "heart_rate_variability"]), device(["heart_rate"], "heart-rate-only"))

        result = self.run_tool(ctx, kind="overnight", timezone="UTC")

        self.assertEqual((result["status"], result["code"]), ("unavailable", "no_health_access"))
        self.assertEqual(ctx.calls, [("mobile_devices", {})])

    def test_overnight_hrv_sample_opt_in_is_boolean_and_conduit_only(self):
        ctx = Connector(device(["sleep", "heart_rate", "heart_rate_variability"]))
        for kind, option in (("sleep", False), ("overnight", "true"), ("overnight", 1), ("overnight", True)):
            with self.subTest(kind=kind, option=option):
                result = self.run_tool(ctx, kind=kind, use_hrv_samples=option)
                self.assertEqual(result["code"], "invalid_arguments")
                self.assertEqual(ctx.calls, [])

        ctx.settings["source"] = "conduit"
        args = {"kind": "overnight", "use_hrv_samples": True}
        with patch("health_analytics.conduit.apply_conduit") as apply:
            result = self.run_tool(ctx, **args)
        self.assertNotIn("code", result)
        apply.assert_called_once()
        self.assertEqual(apply.call_args.args[1], args)
        self.assertEqual(mobile._lookback(args, ()), 28)

    def test_workout_sample_opt_in_never_calls_mobile(self):
        ctx = Connector(device(["workouts", "resting_heart_rate", "heart_rate"]))
        for reference in ({"max_hr_bpm": 190}, {"use_profile_peak": True}):
            with self.subTest(reference=reference):
                result = self.run_tool(ctx, kind="strain", use_workout_samples=True, **reference)
                self.assertEqual((result["status"], result["code"]), ("error", "invalid_arguments"))
        self.assertEqual(ctx.calls, [])

    def test_conduit_forwards_workout_sample_opt_in_and_does_not_inject_default(self):
        ctx = Connector()
        ctx.settings.update(source="conduit", observed_peak_hr_bpm=180)
        schema = mobile.TOOL_SCHEMA["parameters"]
        self.assertEqual(schema["properties"]["use_workout_samples"]["type"], "boolean")
        self.assertNotIn("default", schema["properties"]["use_workout_samples"])
        self.assertNotIn("use_workout_samples", schema["required"])
        cases = (
            ({}, {}),
            ({"use_workout_samples": False}, {}),
            ({"use_workout_samples": True, "max_hr_bpm": 190}, {}),
            ({"use_workout_samples": True, "use_profile_peak": True}, {"max_hr_bpm": 180}),
        )
        with (
            patch("health_analytics.conduit.apply_conduit") as apply,
            patch("health_analytics.conduit._authorize") as authorize,
        ):
            for options, resolved in cases:
                with self.subTest(options=options):
                    args = {"kind": "strain", **options}
                    result = self.run_tool(ctx, **args)
                    self.assertNotIn("code", result)
                    self.assertEqual(apply.call_args.args[1], {**args, **resolved})
        authorize.assert_called_once_with(ctx, None)
        self.assertEqual(apply.call_count, len(cases))
        self.assertEqual(ctx.calls, [])

    def test_refuses_inconsistent_receipts_before_processing_payload(self):
        changes = {
            "id": lambda receipt: receipt.update(id="b4602b485b014413a6e2abdca74d20e8"),
            "device": lambda receipt: receipt.update(device_id="another-device"),
            "profile": lambda receipt: receipt.update(profile="another-profile"),
            "operation": lambda receipt: receipt.update(operation="calendar.events"),
            "current_access": lambda receipt: receipt.pop("current_access"),
            "grant": lambda receipt: receipt["current_access"]["devices"][0].update(grants=[]),
            "scope": lambda receipt: receipt["current_access"]["devices"][0]["scope"].update(health_metrics=[]),
            "interval": lambda receipt: receipt["arguments"].update(interval="week"),
            "metrics": lambda receipt: receipt["arguments"].update(metrics=["workouts", "sleep"]),
            "start": lambda receipt: receipt["arguments"].update(start="2026-03-08T00:00:00Z"),
            "future_end": lambda receipt: receipt["arguments"].update(end="2026-03-09T16:13:00Z"),
            "earlier_end": lambda receipt: receipt["arguments"].update(end="2026-03-08T23:59:00Z"),
            "end_after_creation": lambda receipt: receipt["arguments"].update(end="2026-03-09T16:01:00Z"),
        }
        for field, change in changes.items():
            with self.subTest(field=field):
                ctx = Connector(device(["workouts"]))
                ctx.saved_query = {"start": "2026-03-09T00:00:00Z", "end": "2026-03-09T16:00:00Z", "metrics": ["workouts"], "interval": "day"}
                ctx.change_receipt = change
                with patch.object(mobile, "_analytics") as calculate:
                    result = self.run_tool(ctx, NOW.replace(minute=12), kind="workouts", timezone="UTC", request_id=REQUEST_ID)
                self.assertIn(result["code"], {"request_mismatch", "invalid_response", "access_changed"})
                self.assertIsNone(result["data"])
                self.assertNotIn("request_id", result)
                calculate.assert_not_called()

    def test_rejects_ambiguous_devices_until_explicitly_selected(self):
        ctx = Connector(device(["steps"]), device(["steps"], "second-device"), device(["steps"], "write-only", ["health.write"]))
        result = self.run_tool(ctx, kind="trend", metric="steps", timezone="UTC")
        self.assertEqual(result["code"], "ambiguous_device")
        self.assertEqual(ctx.calls, [("mobile_devices", {})])
        ctx.status = "pending"
        result = self.run_tool(ctx, kind="trend", metric="steps", timezone="UTC", device_id="second-device")
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["date"], "2026-03-08")
        self.assertEqual(ctx.saved_query["start"], "2026-02-09T00:00:00+00:00")
        self.assertEqual(ctx.calls[-1][1]["device_id"], "second-device")

    def test_passes_only_verified_payload_and_arguments_to_analytics_modules(self):
        ctx = Connector(device(["steps"]))
        day = date(2026, 3, 8)
        rows = {day: {"steps": 42}}
        normalize = Mock(return_value=(rows, {}, []))
        history = Mock(return_value={"count": 1})
        modules = {
            "health_analytics.normalize": SimpleNamespace(normalize=normalize),
            "health_analytics.history": SimpleNamespace(history=history),
        }
        with patch.dict(sys.modules, modules):
            result = self.run_tool(ctx, kind="trend", metric="steps", days=7, series=True, timezone="UTC")
        normalize.assert_called_once_with(
            {"raw": "private-sample", "end": "2026-03-09T00:00:00+00:00"},
            ["steps"], date(2026, 3, 2), day, mobile.ZoneInfo("UTC"),
        )
        history.assert_called_once_with("trend", rows, day, 7, "steps", True)
        self.assertEqual(result["data"], {"count": 1})

    def test_verifies_terminal_payload_bounds_and_device_zone(self):
        cases = (
            ({}, "ok", None),
            ({"interval": "day", "start": "2026-01-31T05:59:59Z", "end": "2026-03-09T05:00:01Z",
              "time_zone": "America/Winnipeg"}, "ok", None),
            ({"interval": "week"}, "error", "request_mismatch"),
            ({"start": "2026-01-31T06:00:01.000001Z"}, "error", "request_mismatch"),
            ({"end": "2026-03-09T05:00:02Z"}, "error", "request_mismatch"),
            ({"start": "private-error"}, "error", "invalid_response"),
            ({"end": None}, "error", "invalid_response"),
            ({"time_zone": "America/Regina"}, "unavailable", "time_zone_mismatch"),
            ({"time_zone": "America/Bogota"}, "unavailable", "time_zone_mismatch"),
            ([], "error", "invalid_response"),
        )
        for payload, status, code in cases:
            with self.subTest(payload=payload):
                ctx = Connector(device(["sleep"]))
                ctx.change_receipt = lambda receipt: receipt["result"].update(data=payload)
                with patch.object(mobile, "_analytics", return_value=({"score": 73}, [])) as calculate:
                    result = self.run_tool(ctx, kind="recovery", date="2026-03-08", timezone="America/Chicago")
                self.assertEqual((result["status"], result.get("code")), (status, code))
                if status == "ok":
                    calculate.assert_called_once()
                else:
                    calculate.assert_not_called()
                    self.assertIsNone(result["data"])
                    self.assertNotIn("request_id", result)
                    if code == "time_zone_mismatch":
                        self.assertNotIn(payload["time_zone"], json.dumps(result))

    def test_observation_uses_only_result_timestamp_with_five_minutes_of_skew(self):
        cases = (
            (None, "ok", None),
            ("private-error", "error", "invalid_response"),
            ("2026-03-09T15:59:59Z", "ok", None),
            ("2026-03-09T15:55:00Z", "ok", None),
            ("2026-03-09T15:54:59Z", "unavailable", "observation_time_out_of_range"),
            ("2026-03-09T16:05:00Z", "ok", None),
            ("2026-03-09T16:05:01Z", "unavailable", "observation_time_out_of_range"),
        )
        for timestamp, status, code in cases:
            with self.subTest(timestamp=timestamp):
                ctx = Connector(device(["workouts"]))

                def change(receipt):
                    result = receipt["result"]
                    result["data"]["observed_at"] = "2026-03-09T16:00:01Z"
                    if timestamp is None:
                        del result["observed_at"]
                    else:
                        result["observed_at"] = timestamp

                ctx.change_receipt = change
                with patch.object(mobile, "_analytics", return_value=({"workouts": []}, [])) as calculate:
                    result = self.run_tool(ctx, kind="workouts", timezone="UTC")
                self.assertEqual((result["status"], result.get("code")), (status, code))
                if status == "ok":
                    calculate.assert_called_once()
                    expected = datetime.fromisoformat(timestamp).isoformat() if timestamp else None
                    self.assertEqual(result["provenance"]["observed_at"], expected)
                    self.assertEqual(result["quality_flags"], [] if timestamp else ["observation_time_unknown"])
                else:
                    calculate.assert_not_called()
                    self.assertIsNone(result["data"])

    def test_strain_cardio_load_keeps_volume_score_and_scopes_summary(self):
        volume = ["exercise_minutes", "active_energy"]
        cardio = ["resting_heart_rate", "workouts"]
        ctx = Connector(device([*volume, *cardio, "steps"]))
        starts = [NOW.replace(hour=0) - timedelta(days=offset) for offset in range(14, -1, -1)]
        workout = {
            "start": "2026-03-09T15:30:00Z", "end": "2026-03-09T16:00:00Z",
            "activity_type": "running", "duration_minutes": 30,
            "statistics": {"heart_rate_bpm": {"average": 125}}, "source": "private-sample",
        }
        warmup = {**workout, "start": "2026-02-09T15:30:00Z", "end": "2026-02-09T16:00:00Z"}
        prior = {**workout, "start": "2026-02-10T15:30:00Z", "end": "2026-02-10T16:00:00Z"}
        payload = {
            "buckets": [
                {"start": start.isoformat(), "end": end.isoformat()}
                for start, end in zip(starts, [*starts[1:], NOW])
            ],
            "metrics": {
                "exercise_minutes": {"unit": "min", "series": [20] * 14 + [40]},
                "resting_heart_rate": {"unit": "bpm", "series": [60] * 14 + [90]},
                "steps": "private-sample",
            },
            "workouts": [workout, prior, warmup, warmup],
            "workouts_count": 4,
        }
        ctx.change_receipt = lambda receipt: receipt["result"].update(data=payload)
        ctx.settings["observed_peak_hr_bpm"] = 180

        with patch.object(ctx, "get_config", wraps=ctx.get_config) as config:
            default = self.run_tool(ctx, kind="strain", timezone="UTC")
            self.assertEqual(ctx.saved_query["metrics"], volume)
            for opt_in in ("use_profile_peak", "use_workout_samples"):
                disabled = self.run_tool(ctx, kind="strain", timezone="UTC", **{opt_in: False})
                self.assertEqual(ctx.saved_query["metrics"], volume)
                self.assertEqual(default, disabled)
            ctx.calls.clear()
            opted_in = self.run_tool(ctx, kind="strain", timezone="UTC", max_hr_bpm=190)
        self.assertEqual([call.args[0] for call in config.call_args_list], ["source"] * 4)
        self.assertEqual(default["data"]["score"], 100)
        self.assertNotIn("cardio_load", default["data"])

        self.assertEqual(ctx.saved_query, {
            "metrics": [*volume, *cardio], "interval": "day",
            "start": "2026-02-09T00:00:00+00:00", "end": "2026-03-09T16:00:00+00:00",
        })
        self.assertEqual(opted_in["status"], "ok", opted_in)
        self.assertEqual(opted_in["algorithm_version"], "1.1.0")
        self.assertEqual(opted_in["provenance"]["metrics"], [*volume, *cardio])
        self.assertEqual(opted_in["missing_categories"], [])
        self.assertEqual(opted_in["quality_flags"], ["partial_day_bucket"])
        load = opted_in["data"].pop("cardio_load")
        self.assertEqual(opted_in["data"], default["data"])
        self.assertEqual((load["method"], load["total"]), ("hrr_minutes", 15))
        self.assertEqual(load["comparison_7d_vs_prior_21d"]["prior_21d"]["total"], 15)
        self.assertEqual(load["reference"]["resting_heart_rate_bpm"], 60)
        self.assertEqual(load["reference"]["max_hr_bpm"], 190)
        self.assertEqual(load["reference"]["max_hr_source"], "explicit_max_hr")
        self.assertNotIn("observed_peak_proxy", load["flags"])

        explicit_calls = ctx.calls[:]
        ctx.calls.clear()
        profile = self.run_tool(ctx, kind="strain", timezone="UTC", use_profile_peak=True, trimp_curve="banister_male")
        self.assertEqual(ctx.calls, explicit_calls)
        self.assertEqual(profile["status"], "ok", profile)
        load = profile["data"]["cardio_load"]
        self.assertEqual(load["method"], "banister_male")
        self.assertEqual(load["reference"]["max_hr_bpm"], 180)
        self.assertEqual(load["reference"]["max_hr_source"], "profile_observed_peak")
        self.assertEqual(load["flags"], ["observed_peak_proxy"])

    def test_strain_cardio_load_ignores_ungranted_workouts(self):
        ctx = Connector(device(["resting_heart_rate"]))
        ctx.change_receipt = lambda receipt: receipt["result"].update(data={"workouts": "private-sample"})
        result = self.run_tool(ctx, kind="strain", timezone="UTC", max_hr_bpm=60)
        self.assertEqual(ctx.saved_query["metrics"], ["resting_heart_rate"])
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["missing_categories"], ["exercise_minutes", "active_energy", "workouts"])
        self.assertEqual(result["quality_flags"], [])
        self.assertIsNone(result["data"]["score"])
        self.assertEqual(result["data"]["cardio_load"]["reason"], "workouts_unknown")

    def test_profile_peak_is_isolated_and_requires_valid_config_before_dispatch(self):
        first, second = (Connector(device(["resting_heart_rate"])) for _ in range(2))
        args = {"kind": "strain", "timezone": "UTC", "use_profile_peak": True}
        for ctx, maximum in ((first, 60), (second, 250), (first, 175)):
            ctx.settings["observed_peak_hr_bpm"] = maximum
            result = self.run_tool(ctx, **args)
            self.assertEqual(ctx.saved_query["metrics"], ["resting_heart_rate"])
            load = result["data"]["cardio_load"]
            self.assertEqual(load["reference"]["max_hr_bpm"], maximum)
            self.assertIn("workouts_unknown", load["flags"])

        second.calls.clear()
        del second.settings["observed_peak_hr_bpm"]
        result = self.run_tool(second, **args)
        self.assertEqual((result["status"], result["code"], result["data"]), ("unavailable", "profile_peak_unavailable", None))
        for maximum in (True, 190.0, "190", None, 59, 251, "private-error"):
            with self.subTest(maximum=maximum):
                second.settings["observed_peak_hr_bpm"] = maximum
                result = self.run_tool(second, **args)
                self.assertEqual((result["status"], result["code"], result["data"]), ("error", "invalid_profile_peak", None))
        self.assertEqual(second.calls, [])

    def test_strain_cardio_load_limits_workouts_to_verified_cutoff(self):
        ctx = Connector(device(["workouts"]))
        payload = {
            "end": "2026-03-09T16:00:01Z",
            "metrics": "private-sample",
            "workouts": [
                {"start": "2026-03-09T15:00:00Z", "duration_minutes": 15},
                {"start": "2026-03-09T15:30:00Z", "end": "2026-03-09T16:00:01Z", "duration_minutes": 30},
            ],
        }
        ctx.change_receipt = lambda receipt: receipt["result"].update(data=payload)
        result = self.run_tool(ctx, kind="strain", timezone="UTC", max_hr_bpm=250)
        self.assertEqual(ctx.saved_query["metrics"], ["workouts"])
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["quality_flags"], ["invalid_workout_bounds"])
        load = result["data"]["cardio_load"]
        self.assertEqual(load["reason"], "workouts_incomplete")
        self.assertEqual([item["duration_minutes"] for item in load["items"]], [15])

    def test_sleep_score_history_uses_minimum_scope_at_the_day_limit(self):
        ctx = Connector(device(["sleep", "resting_heart_rate", "workouts"]))
        day = NOW.date() - timedelta(days=1)
        nights = [
            {
                "start": f"{day - timedelta(days=offset + 1)}T23:00:00Z",
                "end": f"{day - timedelta(days=offset)}T07:00:00Z",
                "asleep_hours": 7,
            }
            for offset in range(89)
        ]

        for settings, options, warmup, source, median in (
            ({}, {}, 35, "automatic", 100),
            ({"sleep_goal_hours": 8}, {}, 7, "profile", 77.7778),
            ({"sleep_goal_hours": 8}, {"target_hours": 7.5}, 7, "explicit", 87.5),
        ):
            with self.subTest(source=source):
                ctx.settings = settings
                ctx.change_receipt = lambda receipt: receipt["result"]["data"].update(
                    sleep={"nights": nights[:54 + warmup]},
                )
                result = self.run_tool(
                    ctx, kind="score_history", metric="sleep", days=54, series=True, timezone="UTC", **options,
                )
                self.assertEqual(result["status"], "ok", result)
                start = NOW.replace(hour=0) - timedelta(days=54 + warmup + 1)
                self.assertEqual(ctx.saved_query, {
                    "metrics": ["sleep"], "interval": "day", "start": start.isoformat(),
                    "end": NOW.replace(hour=0).isoformat(),
                })
                self.assertEqual(result["date"], day.isoformat())
                self.assertEqual(result["range"]["start_date"], (start.date() + timedelta(days=1)).isoformat())
                data = result["data"]
                self.assertEqual((data["target_source"], data["median"]), (source, median))
                self.assertEqual(data["incomplete_debt_n"], 0)
                self.assertEqual(data["series"], [
                    {"date": (day - timedelta(days=offset)).isoformat(), "value": median, "basis": "duration_only"}
                    for offset in reversed(range(54))
                ])

    def test_longitudinal_daily_reads_use_only_score_or_measurement_inputs(self):
        hrv, rhr = "heart_rate_variability", "resting_heart_rate"
        ctx = Connector(device(["sleep", hrv, rhr, "exercise_minutes", "active_energy", "steps"]))
        ctx.settings["sleep_goal_hours"] = "invalid-unused-goal"
        end = NOW.replace(hour=0)
        for kind, metric, inputs, days in (
            ("score_history", "recovery", [hrv, rhr], 56),
            ("score_history", "strain", ["exercise_minutes", "active_energy"], 56),
            ("changes", "steps", ["steps"], 42),
        ):
            with self.subTest(kind=kind, metric=metric):
                result = self.run_tool(ctx, kind=kind, metric=metric, timezone="UTC")
                self.assertEqual(result["status"], "ok", result)
                self.assertEqual(ctx.saved_query, {
                    "metrics": inputs, "interval": "day", "start": (end - timedelta(days=days)).isoformat(),
                    "end": end.isoformat(),
                })
                self.assertEqual(result["data"]["metric"], metric)
                self.assertNotIn("series", result["data"])

    def test_balance_limits_reads_and_requires_same_device_consent(self):
        hrv, rhr = "heart_rate_variability", "resting_heart_rate"
        ctx = Connector(device([hrv, rhr, "exercise_minutes", "workouts", "sleep", "active_energy"]))
        ctx.settings["observed_peak_hr_bpm"] = 180
        end = NOW.replace(hour=0)
        for options, activity, days, max_source in (
            ({}, "exercise_minutes", 56, None),
            ({"use_profile_peak": False}, "exercise_minutes", 56, None),
            ({"max_hr_bpm": 190}, "workouts", 57, "explicit_max_hr"),
            ({"use_profile_peak": True, "trimp_curve": "banister_male"}, "workouts", 57, "profile_observed_peak"),
        ):
            with self.subTest(options=options):
                result = self.run_tool(ctx, kind="balance", timezone="UTC", **options)
                self.assertEqual(result["status"], "ok", result)
                self.assertEqual(ctx.saved_query, {
                    "metrics": [hrv, rhr, activity], "interval": "day",
                    "start": (end - timedelta(days=days)).isoformat(), "end": end.isoformat(),
                })
                exposure = result["data"]["exposure"]
                if max_source is None:
                    self.assertEqual(exposure["metric"], "exercise_minutes")
                else:
                    self.assertEqual(exposure["reference"]["max_hr_source"], max_source)
                    self.assertEqual(exposure["method"], options.get("trimp_curve", "hrr_minutes"))
                self.assertEqual(exposure["coverage"]["expected"], 28)

                # Sharing HRV with workouts does not remove the resting HR requirement.
                activity_grants = [activity] if max_source is None else [activity, hrv]
                split = Connector(device(activity_grants), device([rhr], device_id="other-device"))
                split.settings = ctx.settings
                denied = self.run_tool(split, kind="balance", timezone="UTC", **options)
                self.assertEqual((denied["status"], denied["code"]), ("unavailable", "no_health_access"))
                self.assertEqual(split.calls, [("mobile_devices", {})])

        single = Connector(device([hrv, "exercise_minutes"]))
        result = self.run_tool(single, kind="balance", timezone="UTC")
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(single.saved_query["metrics"], [hrv, "exercise_minutes"])
        self.assertEqual(result["missing_categories"], [rhr])

    def test_balance_cardio_uses_validated_workouts_only_in_paired_dates(self):
        ctx = Connector(device(["resting_heart_rate", "workouts"]))
        end = NOW.replace(hour=0)
        starts = [end - timedelta(days=offset) for offset in range(57, 0, -1)]
        day = starts[-1]
        workouts = [
            {
                "start": (day + timedelta(days=-offset, hours=9)).isoformat(), "duration_minutes": 30,
                "statistics": {"heart_rate_bpm": {"average": 125}}, "source": "private-sample",
            }
            for offset in (1, 28, 45, 45, 0, 0)
        ]
        payload = {
            "buckets": [
                {"start": start.isoformat(), "end": stop.isoformat()}
                for start, stop in zip(starts, [*starts[1:], end])
            ],
            "metrics": {"resting_heart_rate": {"unit": "bpm", "series": [60] * len(starts)}},
            "workouts": workouts,
            "workouts_count": len(workouts),
        }
        ctx.change_receipt = lambda receipt: receipt["result"].update(data=payload)

        result = self.run_tool(ctx, kind="balance", timezone="UTC", max_hr_bpm=190)
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["quality_flags"], [])
        self.assertEqual(result["data"]["coverage"]["basis_counts"], {"rhr_only": 28})
        comparison = result["data"]["comparison_7d_vs_prior_21d"]
        for name, value in (("recent_7d", 15), ("prior_21d", 5)):
            load = comparison[name]["load"]
            self.assertEqual(load["value"], value)
            self.assertEqual(load["coverage"]["n"], 1)

        invalid_interval = {**workouts[0], "end": workouts[0]["start"]}
        capped = workouts + [workouts[-1]] * (60 - len(workouts))
        for entries, total, flag in (
            ([invalid_interval, *workouts[1:]], len(workouts), "invalid_workout_bounds"),
            ([*workouts, {"start": "malformed"}], len(workouts) + 1, "invalid_workout_date"),
            (workouts, len(workouts) + 1, "workouts_truncated"),
            (capped, len(capped), "workouts_maybe_truncated"),
        ):
            with self.subTest(flag=flag):
                payload.update(workouts=entries, workouts_count=total)
                result = self.run_tool(ctx, kind="balance", timezone="UTC", max_hr_bpm=190)
                self.assertEqual(result["status"], "ok", result)
                self.assertEqual(result["quality_flags"], [flag])
                load = result["data"]["comparison_7d_vs_prior_21d"]["recent_7d"]["load"]
                self.assertIsNone(load["value"])
                self.assertEqual(load["reason"], "workouts_incomplete")

    def test_complete_day_kinds_reject_today_and_pending_partial_cutoffs(self):
        ctx = Connector(device(["steps", "resting_heart_rate", "exercise_minutes"]))
        today = NOW.date().isoformat()
        for options in (
            {"kind": "score_history", "metric": "recovery"}, {"kind": "changes", "metric": "steps"},
            {"kind": "balance"},
        ):
            with self.subTest(options=options):
                result = self.run_tool(ctx, date=today, timezone="UTC", **options)
                self.assertEqual((result["status"], result["code"]), ("unavailable", "incomplete_day"))
                self.assertTrue(result["range"]["partial"])
        self.assertEqual(ctx.calls, [])

        # A previously submitted summary can have today's partial cutoff in its receipt.
        ctx.status = "running"
        pending = self.run_tool(ctx, kind="trend", metric="steps", days=42, date=today, timezone="UTC")
        self.assertEqual(pending["status"], "pending")
        tomorrow = NOW.replace(hour=1) + timedelta(days=1)
        result = self.run_tool(
            ctx, tomorrow, kind="changes", metric="steps", date=today, timezone="UTC", request_id=pending["request_id"],
        )
        self.assertEqual((result["status"], result["code"]), ("unavailable", "incomplete_day"))
        self.assertTrue(result["range"]["partial"])
        self.assertIsNone(result["data"])
        self.assertNotIn("request_id", result)

        ctx.status = "succeeded"
        almost_midnight = NOW.replace(hour=0) - timedelta(milliseconds=500)
        ctx.change_receipt = lambda receipt: receipt["result"]["data"].update(end=almost_midnight.isoformat())
        result = self.run_tool(ctx, kind="changes", metric="steps", timezone="UTC")
        self.assertEqual((result["status"], result["code"]), ("unavailable", "incomplete_day"))
        self.assertEqual(result["range"]["as_of"], almost_midnight.isoformat())

    def test_complete_day_kinds_reject_a_partial_bucket_within_payload_time_tolerance(self):
        ctx = Connector(device(["steps", "resting_heart_rate", "exercise_minutes"]))
        midnight = NOW.replace(hour=0)
        start = midnight - timedelta(days=1)
        end = midnight - timedelta(seconds=1)
        payload = {
            "end": end.isoformat(),
            "buckets": [{"start": start.isoformat(), "end": end.isoformat()}],
            "metrics": {
                "steps": {"unit": "steps", "series": [100]},
                "resting_heart_rate": {"unit": "bpm", "series": [60]},
                "exercise_minutes": {"unit": "min", "series": [20]},
            },
        }
        ctx.change_receipt = lambda receipt: receipt["result"].update(data=payload)
        for options in (
            {"kind": "score_history", "metric": "recovery"}, {"kind": "changes", "metric": "steps"},
            {"kind": "balance"},
        ):
            with self.subTest(options=options):
                result = self.run_tool(ctx, timezone="UTC", **options)
                self.assertEqual((result["status"], result.get("code"), result["data"]),
                                 ("unavailable", "incomplete_day", None))
                self.assertEqual(result["range"]["as_of"], end.isoformat())
                self.assertTrue(result["range"]["partial"])
                self.assertIn("incomplete_day", result["quality_flags"])

        trend = self.run_tool(ctx, kind="trend", metric="steps", series=True, timezone="UTC")
        self.assertEqual(trend["status"], "ok", trend)
        self.assertIn("partial_day_bucket", trend["quality_flags"])
        self.assertEqual(trend["data"]["series"], [{"date": start.date().isoformat(), "value": 100}])

    def test_patterns_requires_sleep_access_on_the_selected_device(self):
        activity = device(["exercise_minutes"])
        ctx = Connector(activity)
        result = self.run_tool(ctx, kind="patterns", timezone="UTC")
        self.assertEqual((result["status"], result["code"]), ("unavailable", "no_health_access"))
        self.assertEqual(result["missing_categories"], ["sleep"])
        self.assertEqual(ctx.calls, [("mobile_devices", {})])

        ctx = Connector(activity, device(["sleep"], device_id="sleep-device"))
        result = self.run_tool(ctx, kind="patterns", timezone="UTC", device_id=DEVICE)
        self.assertEqual((result["status"], result["code"]), ("unavailable", "no_health_access"))
        self.assertEqual(ctx.calls, [("mobile_devices", {})])

        result = self.run_tool(ctx, kind="patterns", timezone="UTC")
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(ctx.saved_query["metrics"], ["sleep"])
        self.assertEqual(result["missing_categories"], ["exercise_minutes"])

    def test_rejects_invalid_arguments_before_dispatch(self):
        invalid = (
            {"kind": []}, {"kind": "trend"}, {"kind": "trend", "metric": "workouts"},
            {"kind": "trend", "metric": "steps", "series": 1}, {"kind": "sleep", "metric": "sleep"},
            *({"kind": "vitals", "metric": metric} for metric in ("steps", "heart_rate_variability", None)),
            {"kind": "vitals", "series": False}, {"kind": "vitals", "days": 28},
            {"kind": "recovery", "metric": "respiratory_rate"},
            {"kind": "sleep", "include_vitals": True}, {"kind": "vitals", "include_vitals": False},
            *({"kind": "recovery", "include_vitals": opt_in} for opt_in in (1, "true", None)),
            {"kind": "patterns", "series": True}, {"kind": "patterns", "days": True},
            {"kind": "patterns", "days": 91}, {"kind": "recovery", "target_hours": float("nan")},
            {"kind": "strain", "target_hours": 8}, {"kind": "workouts", "days": 7},
            {"kind": "recovery", "max_hr_bpm": 190}, {"kind": "strain", "trimp_curve": "banister_male"},
            *({"kind": "strain", "max_hr_bpm": maximum} for maximum in (True, 190.0, "190", None, 59, 251)),
            *({"kind": "strain", "max_hr_bpm": 190, "trimp_curve": curve} for curve in (True, None, [], "automatic")),
            {"kind": "recovery", "use_profile_peak": True}, {"kind": "workouts", "use_profile_peak": False},
            {"kind": "strain", "use_profile_peak": True, "max_hr_bpm": 190},
            {"kind": "strain", "use_profile_peak": True, "trimp_curve": "automatic"},
            {"kind": "strain", "use_profile_peak": False, "trimp_curve": "banister_male"},
            *({"kind": "strain", "use_profile_peak": opt_in} for opt_in in (1, "true", None)),
            {"kind": "strain", "use_workout_samples": True},
            {"kind": "strain", "use_workout_samples": True, "use_profile_peak": False},
            {"kind": "balance", "use_workout_samples": True, "max_hr_bpm": 190},
            {"kind": "workouts", "use_workout_samples": False},
            *({"kind": "strain", "max_hr_bpm": 190, "use_workout_samples": opt_in}
              for opt_in in (0, 1, "true", None)),
            {"kind": "score_history"}, {"kind": "score_history", "metric": "steps"},
            *({"kind": "score_history", "metric": "sleep", "days": days} for days in (True, 6, 55)),
            {"kind": "score_history", "metric": "sleep", "series": 1},
            {"kind": "score_history", "metric": "recovery", "target_hours": 8},
            {"kind": "score_history", "metric": "strain", "max_hr_bpm": 190},
            {"kind": "changes"}, {"kind": "changes", "metric": "recovery"},
            {"kind": "changes", "metric": "steps", "series": False}, {"kind": "changes", "metric": "steps", "days": 42},
            {"kind": "changes", "metric": "sleep", "target_hours": 8},
            {"kind": "balance", "days": 28}, {"kind": "balance", "metric": "exercise_minutes"},
            {"kind": "balance", "max_hr_bpm": 190, "use_profile_peak": True},
            {"kind": "balance", "use_profile_peak": 1}, {"kind": "balance", "max_hr_bpm": 59},
            {"kind": "balance", "trimp_curve": "banister_female"},
            {"kind": "workouts", "date": "20260309"}, {"kind": "workouts", "timezone": "Unknown/Zone"},
            {"kind": "workouts", "request_id": "private-error"}, {"kind": "workouts", "unknown": "private-error"},
        )
        ctx = Connector(device(["workouts"]))
        with patch.object(ctx, "get_config", wraps=ctx.get_config) as config:
            for args in invalid:
                with self.subTest(args=args):
                    self.assertEqual(self.run_tool(ctx, **args)["code"], "invalid_arguments")
        self.assertEqual([call.args[0] for call in config.call_args_list], ["source"] * len(invalid))
        self.assertEqual(ctx.calls, [])

    def test_dispatch_errors_remain_machine_codes(self):
        ctx = Connector(device(["workouts"]))
        ctx.change_receipt = lambda receipt: receipt.update(id=None, status="failed", error="private-error")
        result = self.run_tool(ctx, kind="workouts", timezone="UTC")
        self.assertEqual(result["code"], "request_failed")
        self.assertIsNone(result["data"])


if __name__ == "__main__":
    unittest.main()
