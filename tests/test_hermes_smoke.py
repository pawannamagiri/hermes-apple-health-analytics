"""Exercise native Hermes discovery and dispatch with a synthetic connector."""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


PLUGIN = "hermes-health-analytics"
CONNECTOR = "hermes-mobile-app-connector"

# Run after the child's working directory and environment have been isolated.
DISPATCH_SOURCE = '''\
import json
from hermes_cli.plugins import discover_plugins, get_plugin_manager
from tools.registry import registry

discover_plugins()
result = registry.dispatch("health_analytics", {
    "kind": "trend", "metric": "steps", "date": "2026-01-31", "days": 7, "timezone": "UTC",
})
print(json.dumps([get_plugin_manager().list_plugins(), result]))
'''

# The connector's receipt echoes only the health query, excluding transport options.
CONNECTOR_SOURCE = '''\
import json
from datetime import datetime


ACCESS = {
    "profile": "smoke",
    "devices": [{"id": "synthetic-phone", "grants": ["health.read"],
                 "scope": {"health_metrics": ["steps"]}}],
}


async def devices(args):
    return json.dumps(ACCESS)


async def summary(args):
    assert datetime.fromisoformat(args["start"]).isoformat() == "2026-01-25T00:00:00+00:00"
    assert datetime.fromisoformat(args["end"]).isoformat() == "2026-02-01T00:00:00+00:00"
    assert args["metrics"] == ["steps"] and args["interval"] == "day"
    assert args["device_id"] == "synthetic-phone"
    bounds = [f"2026-01-{day:02d}T00:00:00Z" for day in range(25, 32)]
    bounds.append("2026-02-01T00:00:00Z")
    counts = [100, 200, 300, 400, 500, 600, 700]
    return json.dumps({
        "id": "0123456789abcdef0123456789abcdef",
        "status": "succeeded",
        "operation": "health.summary",
        "profile": ACCESS["profile"],
        "device_id": "synthetic-phone",
        "current_access": ACCESS,
        "arguments": {key: args[key] for key in ("start", "end", "metrics", "interval")},
        "result": {
            "status": "succeeded",
            "observed_at": "2026-02-01T00:00:00Z",
            "data": {
                "interval": "day",
                "time_zone": "UTC",
                "buckets": [{"start": start, "end": end} for start, end in zip(bounds, bounds[1:])],
                "metrics": {"steps": {"unit": "steps", "total": sum(counts), "series": counts}},
            },
        },
    })


def register(ctx):
    for name, handler in (("mobile_devices", devices), ("mobile_health_summary", summary)):
        ctx.register_tool(
            name=name, toolset="mobile_device", handler=handler, is_async=True,
            schema={"name": name, "description": "Synthetic connector response",
                    "parameters": {"type": "object", "additionalProperties": True}},
        )
'''


class HermesSmokeTest(unittest.TestCase):
    def test_discovers_and_dispatches_steps_trend(self):
        hermes = importlib.util.find_spec("hermes_cli")
        if hermes is None:
            self.skipTest("Run with Hermes's Python to exercise native plugin discovery")

        source = Path(__file__).resolve().parents[1]
        with TemporaryDirectory(prefix="hermes-health-smoke-") as directory:
            home = Path(directory)
            plugins = home / "plugins"
            plugin = plugins / PLUGIN
            plugin.mkdir(parents=True)
            for name in ("__init__.py", "plugin.yaml"):
                shutil.copyfile(source / name, plugin / name)
            for name in ("health_analytics", "skills"):
                shutil.copytree(source / name, plugin / name, ignore=shutil.ignore_patterns("__pycache__"))

            connector = plugins / CONNECTOR
            connector.mkdir()
            (connector / "plugin.yaml").write_text(
                f'name: {CONNECTOR}\nversion: "2.0.3"\nkind: standalone\n'
                'description: Synthetic mobile connector for the smoke test.\n'
                'provides_tools: [mobile_devices, mobile_health_summary]\n',
                encoding="utf-8",
            )
            (connector / "__init__.py").write_text(CONNECTOR_SOURCE, encoding="utf-8")
            (home / "config.yaml").write_text(
                f"plugins:\n  enabled: [{PLUGIN}, {CONNECTOR}]\n", encoding="utf-8"
            )
            env = {
                "HOME": directory,
                "USERPROFILE": directory,
                "HERMES_HOME": directory,
                "HERMES_BUNDLED_PLUGINS": str(home / "no-bundled-plugins"),
                "PATH": os.defpath,
                "PYTHONNOUSERSITE": "1",
                "PYTHONPATH": str(Path(hermes.origin).resolve().parents[1]),
            }
            if "SYSTEMROOT" in os.environ:
                env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
            child = subprocess.run(
                [sys.executable, "-B", "-c", DISPATCH_SOURCE], cwd=directory, env=env,
                capture_output=True, text=True, encoding="utf-8", timeout=30,
            )
            self.assertEqual(child.returncode, 0, child.stderr + child.stdout)

        plugins, raw = json.loads(child.stdout)
        discovered = {plugin["name"]: plugin for plugin in plugins}
        for name, version in ((PLUGIN, "0.1.0"), (CONNECTOR, "2.0.3")):
            self.assertIn(name, discovered)
            self.assertEqual(discovered[name]["version"], version)
            self.assertEqual(discovered[name]["source"], "user")
            self.assertTrue(discovered[name]["enabled"], discovered[name])
            self.assertIsNone(discovered[name]["error"])

        self.assertIsInstance(raw, str)
        result = json.loads(raw)
        self.assertEqual(raw, json.dumps(result, separators=(",", ":"), allow_nan=False))
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["provenance"]["observed_at"], "2026-02-01T00:00:00+00:00")
        data = result["data"]
        self.assertEqual(data["metric"], "steps")
        self.assertEqual(data["window"], {"start": "2026-01-25", "end": "2026-01-31"})
        self.assertEqual(data["coverage"], {"n": 7, "expected": 7, "missing": 0})
        self.assertEqual(data["median"], 400)


if __name__ == "__main__":
    unittest.main()
