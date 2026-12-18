"""Anthropic client + Tool Runner helper shared by all agent stages.

Each stage is a Claude agent that drives `@beta_tool` functions in a loop via
`client.beta.messages.tool_runner`. The tools do the deterministic work; the
model decides which to call and in what order, then calls a terminal `submit_*`
tool to hand back a validated result.
"""

from __future__ import annotations

from typing import Any, Optional

MAX_TOKENS = 16000


def get_client():
    import anthropic

    # Zero-arg client: picks up ANTHROPIC_API_KEY, else an `ant auth login` profile.
    return anthropic.Anthropic()


def run_agent(
    *,
    model: str,
    system: str,
    task: str,
    tools: list[Any],
    max_iterations: int = 14,
    effort: str = "medium",
) -> Optional[str]:
    """Run one agent to completion. Returns the final assistant text (if any).

    `tools` may mix `@beta_tool`-decorated functions and raw server-tool dicts
    (e.g. the web_search definition). Structured results are captured by the
    stage's own terminal tool, not parsed from this return value.
    """
    client = get_client()
    runner = client.beta.messages.tool_runner(
        model=model,
        max_tokens=MAX_TOKENS,
        system=system,
        tools=tools,
        messages=[{"role": "user", "content": task}],
        thinking={"type": "adaptive"},
        output_config={"effort": effort},
        max_iterations=max_iterations,
    )
    final = runner.until_done()
    if final is None:
        return None
    return "".join(b.text for b in final.content if getattr(b, "type", None) == "text")


WEB_SEARCH_TOOL = {"type": "web_search_20260318", "name": "web_search", "max_uses": 5}
