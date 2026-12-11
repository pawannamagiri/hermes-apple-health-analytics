"""Hermes entry point for Apple Health analytics."""

from pathlib import Path

from .health_analytics.mobile import CONNECTOR, TOOL_SCHEMA, health_analytics


def register(ctx):
    source = ctx.get_config("source", "mobile")
    if source == "mobile":
        toolset, dependency = "mobile_device", CONNECTOR
    elif source == "conduit":
        toolset, dependency = "conduit", "conduit_push"
    else:
        return

    def handler(args, *, session_id=None):
        return health_analytics(ctx, args, registered_source=source, session_id=session_id)

    ctx.register_tool(
        name="health_analytics",
        toolset=toolset,
        schema=TOOL_SCHEMA,
        handler=handler,
        check_fn=lambda: ctx.get_config("source", "mobile") == source and ctx.has_plugin(dependency),
    )
    ctx.register_skill("analytics", Path(__file__).resolve().parent / "skills" / "analytics" / "SKILL.md")
