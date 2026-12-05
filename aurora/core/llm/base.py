"""Provider-neutral conversation types.

The agent keeps one history in this neutral form so it can switch models
mid-conversation. Each assistant turn also keeps the provider's native
message in `raw`, so the provider that produced it can replay it exactly
(Claude needs its thinking blocks passed back unchanged; DeepSeek may
return reasoning_content).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Union


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ToolResult:
    call_id: str
    content: str
    is_error: bool = False


@dataclass
class UserTurn:
    text: str


@dataclass
class AssistantTurn:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    provider: str = ""
    raw: Any = None  # provider-native message, replayed only to the same provider
    refused: bool = False


@dataclass
class ToolResultsTurn:
    results: list[ToolResult]


Turn = Union[UserTurn, AssistantTurn, ToolResultsTurn]


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema object


class LLMError(Exception):
    """A provider call failed (network, auth, rate limit, bad response)."""


class Provider(ABC):
    name: str

    @abstractmethod
    def complete(self, system: str, history: list[Turn], tools: list[ToolSpec]) -> AssistantTurn:
        """Send the conversation and return the model's next turn."""
