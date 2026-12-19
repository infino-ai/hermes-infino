"""hermes-infino: Infino as the backend for Hermes Agent.

A directory memory-provider plugin (installed as `$HERMES_HOME/plugins/infino/`,
selected with `memory.provider: infino`). Besides the provider, it registers the
trace hooks, which run while the provider is active, the hook that asks the
Infino tools for each row's link, and the team's shared skills.

It is also a context engine, which a profile chooses with `context.engine:
infino` in its config.yaml (context.py): its requests carry what Infino ranks
for the agent's current step in place of the session's earlier turns and older
tool output. For that Hermes loads this same directory again, with a context
that collects only the engine.
"""


def register(ctx) -> None:
    # Hermes's engine-only context (plugins/context_engine) has register_context_engine
    # and no register_skill; the plugin and memory-provider contexts have both.
    if not hasattr(ctx, "register_skill") and hasattr(ctx, "register_context_engine"):
        from .context import InfinoContextEngine

        ctx.register_context_engine(InfinoContextEngine())
        return

    from .provider import InfinoMemoryProvider
    from .skills import register_team_skills
    from .links import register_hooks as register_link_hooks
    from .live import register_hooks as register_live_hooks
    from .traces import register_hooks

    ctx.register_memory_provider(InfinoMemoryProvider())  # a new instance per load
    register_hooks(ctx)
    register_live_hooks(ctx)
    register_link_hooks(ctx)
    register_team_skills(ctx)
