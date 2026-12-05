"""Command-line interface.

    aurora                      interactive chat
    aurora "open firefox"       one request, then exit
    aurora --model claude ...   force a model for this session
    aurora --tools              list tools
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from aurora.config import CONFIG_DIR, load_config
from aurora.core.agent import Agent
from aurora.core.llm.base import LLMError
from aurora.tools.registry import Risk, Tool, all_tools

DIM, BOLD, YELLOW, RED, CYAN, RESET = "\033[2m", "\033[1m", "\033[33m", "\033[31m", "\033[36m", "\033[0m"
if not sys.stdout.isatty():
    DIM = BOLD = YELLOW = RED = CYAN = RESET = ""


def confirm_in_terminal(tool: Tool, args: dict[str, Any]) -> bool:
    if tool.name == "run_command":
        print(f"{YELLOW}Aurora wants to run:{RESET} {BOLD}{args.get('command')}{RESET}")
        if args.get("reason"):
            print(f"{DIM}  why: {args['reason']}{RESET}")
    else:
        print(f"{YELLOW}Aurora wants to use {tool.name}:{RESET} {json.dumps(args)}")
    try:
        answer = input("Allow? [y/N] ").strip().lower()
    except EOFError:
        return False
    return answer in ("y", "yes")


def print_event(event: str, data: dict[str, Any]) -> None:
    if event == "tool_start":
        args = ", ".join(f"{k}={v!r}" for k, v in data["args"].items())
        print(f"{DIM}  → {data['name']}({args}){RESET}")
    elif event == "tool_end" and data["error"]:
        print(f"{DIM}{RED}  ✗ {data['output'][:200]}{RESET}")
    elif event == "escalate":
        print(f"{DIM}  ↑ switching {data['from']} → {data['to']} ({data['why'][:120]}){RESET}")


def run_once(agent: Agent, text: str) -> int:
    try:
        reply = agent.ask(text)
    except LLMError as e:
        print(f"{RED}{e}{RESET}", file=sys.stderr)
        return 1
    print(f"{CYAN}{reply}{RESET}")
    return 0


def repl(agent: Agent) -> int:
    print(f"{BOLD}Aurora{RESET} {DIM}(model: {agent.default}; available: {', '.join(agent.providers)}). "
          f"Commands: /reset, /model <name>, /quit{RESET}")
    while True:
        try:
            text = input(f"{BOLD}> {RESET}").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not text:
            continue
        if text in ("/quit", "/exit", "/q"):
            return 0
        if text == "/reset":
            agent.reset()
            print(f"{DIM}Conversation cleared.{RESET}")
            continue
        if text.startswith("/model"):
            name = text.removeprefix("/model").strip()
            if name in agent.providers:
                agent.default = name
                print(f"{DIM}Now using {name}.{RESET}")
            else:
                print(f"{DIM}Available models: {', '.join(agent.providers)}{RESET}")
            continue
        try:
            run_once(agent, text)
        except KeyboardInterrupt:
            print(f"\n{DIM}Interrupted.{RESET}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="aurora", description="Aurora desktop assistant")
    parser.add_argument("request", nargs="*", help="What to do. Omit for interactive chat.")
    parser.add_argument("--model", choices=["deepseek", "claude"], help="Model to use first.")
    parser.add_argument("--tools", action="store_true", help="List available tools and exit.")
    args = parser.parse_args(argv)

    if args.tools:
        for t in all_tools().values():
            flag = " [asks first]" if t.risk is Risk.CONFIRM else ""
            print(f"{BOLD}{t.name}{RESET}{flag}: {t.description}")
        return 0

    config = load_config()
    try:
        agent = Agent(config, confirm_in_terminal, print_event, provider_override=args.model)
    except LLMError as e:
        print(f"{RED}{e}{RESET}\nConfig folder: {CONFIG_DIR}", file=sys.stderr)
        return 1

    if args.request:
        return run_once(agent, " ".join(args.request))
    return repl(agent)


if __name__ == "__main__":
    sys.exit(main())
