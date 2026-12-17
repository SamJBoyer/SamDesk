"""The one MCP prompt: how to compose a SamDesk graph."""

from __future__ import annotations

from typing import Mapping

import mcp_types as types

BUILD_WORKFLOW = "build_workflow"

PROMPTS = (
    types.Prompt(
        name=BUILD_WORKFLOW,
        title="Build a SamDesk workflow",
        description="A short guide to composing, checking, and saving a SamDesk graph for a goal.",
        arguments=[
            types.PromptArgument(
                name="goal",
                description="What the workflow should do, in a sentence or two.",
                required=True,
            )
        ],
    ),
)

_GUIDE = """Build a SamDesk graph that does this:

{goal}

SamDesk runs each graph in its own runner, and a person may be watching it on the canvas while you work, so every step you take is visible. Every graph tool takes `graph`, the graph's name. Work in this order.

1. Read. Call list_catalog for the nodes, their pins, parameters, and actions. Call list_graphs to see the graph files and which are running, and get_graph to see what a running graph holds. Start from new_graph unless you were asked to change an existing graph (open_graph starts a saved one).
2. Add. Call add_node for each node you need. Always give a nickname that says what the node is for in this workflow ("Bug intake", "Every 5 min"), not the node's type.
3. Connect by pin kind. connect takes an output pin and an input pin of the same kind: repo to repo (the repository URL), target to target (a branch or issue), command to command, when to when (a trigger), model to model, work_order to work_order (a work order: repo, target, and command), task to task (the task Task Stage hands a factory), json to json, folder to folder. If a cable is refused, the error lists the pins that fit.

A task is a work order plus a model. Task Stage joins them.

- Direct path. Issue Selector in WORK_ORDER mode cables work_order straight into Task Stage. Leave Task Stage's WHEN unconnected and the task goes out when the issue is clicked. This is the path saved graphs already use.
- Composed path. A COMMAND (Cursor Skill or Freehand Command) and a TARGET (Branch Selector, or Issue Selector in TARGET mode) meet Work Stage (WorkOrderStage) together with the REPO. Work Stage's work_order feeds Task Stage. Work Stage sends only when its own WHEN fires, never on a value change: cable the selector's WHEN (or a Pulse) into Work Stage's WHEN, and into Task Stage's WHEN, so one click sends and releases one task. WHEN and the work order may arrive in either order: Task Stage holds the order, or arms a short window and takes the next order that arrives inside it.

4. Set values with set_parameters. Parameters are plain settings. Never put a secret or a host path in one.
5. arrange, then describe_graph. Read its "Needs attention" list and fix every line (an unconnected required pin, a node reporting an error, a back-end that is not running) before running anything. Repeat until it reads the way the goal reads.
6. screenshot with target "graph", and look at it: tidy, labelled, readable. It works only for the graph the canvas is showing; otherwise trust describe_graph.
7. save_graph. Every edit is already in the graph file; saving also captures parameter values that actions changed.

Running the graph: use list_actions and call_action. Read-only actions are always safe. Before calling an action marked external (it writes to GitHub, launches or aborts a cloud agent, costs money, or opens a pull request) or destructive, tell the user exactly what it will do and wait for their go-ahead. After an action, use wait and read_node to see the effect instead of assuming it (wait's status_contains matches the node's published status line; text_contains matches anywhere in its published state).

When you finish, give the user the describe_graph text and the screenshot, and say what you saved and where.
"""


def render_prompt(name: str, arguments: Mapping[str, str]) -> types.GetPromptResult:
    if name != BUILD_WORKFLOW:
        raise ValueError(f"Unknown prompt {name!r}. Prompts: {BUILD_WORKFLOW}.")
    goal = " ".join(str(arguments.get("goal") or "").split())
    if not goal:
        raise ValueError("build_workflow needs a goal: what should the workflow do?")
    return types.GetPromptResult(
        description="Compose, check, and save a SamDesk graph.",
        messages=[
            types.PromptMessage(
                role="user", content=types.TextContent(type="text", text=_GUIDE.format(goal=goal))
            )
        ],
    )
