"""Claude adapter (Anthropic Python SDK)."""

from __future__ import annotations

import anthropic

from .base import (
    AssistantTurn,
    LLMError,
    Provider,
    ToolCall,
    ToolResultsTurn,
    ToolSpec,
    Turn,
    UserTurn,
)


class ClaudeProvider(Provider):
    name = "claude"

    def __init__(self, api_key: str, model: str = "claude-opus-5-5", effort: str = "medium"):
        self.client = anthropic.Anthropic(api_key=api_key)
        self.model = model
        self.effort = effort

    def _messages(self, history: list[Turn]) -> list[dict]:
        out: list[dict] = []
        for turn in history:
            if isinstance(turn, UserTurn):
                out.append({"role": "user", "content": turn.text})
            elif isinstance(turn, AssistantTurn):
                if turn.provider == self.name and turn.raw is not None:
                    # Replay Claude's own content unchanged (keeps thinking blocks valid).
                    out.append({"role": "assistant", "content": turn.raw})
                    continue
                blocks: list[dict] = []
                if turn.text:
                    blocks.append({"type": "text", "text": turn.text})
                for call in turn.tool_calls:
                    blocks.append(
                        {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
                    )
                out.append({"role": "assistant", "content": blocks or [{"type": "text", "text": "(no reply)"}]})
            elif isinstance(turn, ToolResultsTurn):
                # All results for one assistant turn go back in a single user message.
                out.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": r.call_id,
                                "content": r.content,
                                "is_error": r.is_error,
                            }
                            for r in turn.results
                        ],
                    }
                )
        return out

    def complete(self, system: str, history: list[Turn], tools: list[ToolSpec]) -> AssistantTurn:
        try:
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                system=system,
                tools=[
                    {"name": t.name, "description": t.description, "input_schema": t.parameters}
                    for t in tools
                ],
                messages=self._messages(history),
                thinking={"type": "adaptive"},
                output_config={"effort": self.effort},
                # If a safety classifier declines, the API retries on a fallback model.
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.AuthenticationError as e:
            raise LLMError(f"Claude rejected the API key: {e.message}") from e
        except anthropic.RateLimitError as e:
            raise LLMError(f"Claude rate limit hit: {e.message}") from e
        except anthropic.APIStatusError as e:
            raise LLMError(f"Claude API error {e.status_code}: {e.message}") from e
        except anthropic.APIConnectionError as e:
            raise LLMError(f"Can't reach the Claude API: {e}") from e
        except Exception as e:  # SDK or dependency bug: report it instead of crashing
            raise LLMError(f"Claude call failed unexpectedly: {type(e).__name__}: {e}") from e

        if response.stop_reason == "refusal":
            return AssistantTurn(
                text="I can't help with that one.", provider=self.name, raw=response.content, refused=True
            )

        text = "".join(b.text for b in response.content if b.type == "text").strip()
        calls = [
            ToolCall(id=b.id, name=b.name, arguments=dict(b.input or {}))
            for b in response.content
            if b.type == "tool_use"
        ]
        return AssistantTurn(text=text, tool_calls=calls, provider=self.name, raw=response.content)
