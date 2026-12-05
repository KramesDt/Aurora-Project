"""Tool registry. Tools register with @tool and declare a risk level."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable

from aurora.core.llm.base import ToolSpec


class Risk(str, Enum):
    SAFE = "safe"        # read-only or easily undone: runs without asking
    CONFIRM = "confirm"  # changes things or runs arbitrary code: user must approve


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    risk: Risk
    func: Callable[..., str]

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, self.description, self.parameters)


class ToolError(Exception):
    """Raised by a tool to report a failure the model should see and handle."""


_REGISTRY: dict[str, Tool] = {}


def tool(name: str, description: str, properties: dict[str, Any] | None = None,
         required: list[str] | None = None, risk: Risk = Risk.SAFE):
    def decorator(func: Callable[..., str]) -> Callable[..., str]:
        _REGISTRY[name] = Tool(
            name=name,
            description=description,
            parameters={
                "type": "object",
                "properties": properties or {},
                "required": required or [],
            },
            risk=risk,
            func=func,
        )
        return func

    return decorator


def all_tools() -> dict[str, Tool]:
    # Importing the modules registers their tools.
    from aurora.tools import apps, files, media, shell, system  # noqa: F401

    return dict(_REGISTRY)


def validate_args(t: Tool, args: dict[str, Any]) -> str | None:
    """Return an error message if args don't fit the schema, else None."""
    if "__invalid_json__" in args:
        return "Arguments were not valid JSON."
    props = t.parameters["properties"]
    for key in t.parameters["required"]:
        if key not in args:
            return f"Missing required argument '{key}'."
    for key in args:
        if key not in props:
            return f"Unknown argument '{key}'."
    type_map = {"string": str, "integer": int, "number": (int, float), "boolean": bool}
    for key, value in args.items():
        expected = type_map.get(props[key].get("type"))
        if expected and not isinstance(value, expected):
            return f"Argument '{key}' should be {props[key]['type']}."
        if expected is int and isinstance(value, bool):
            return f"Argument '{key}' should be integer."
        if "enum" in props[key] and value not in props[key]["enum"]:
            return f"Argument '{key}' must be one of {props[key]['enum']}."
    return None
