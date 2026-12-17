"""hermes-infino: Infino as the backend for Hermes Agent.

A directory memory-provider plugin (installed as `$HERMES_HOME/plugins/infino/`,
selected with `memory.provider: infino`). Besides the provider, it registers the
trace hooks, which run while the provider is active, the hook that asks the
Infino tools for each row's link, and the team's shared skills.
"""


def register(ctx) -> None:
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
