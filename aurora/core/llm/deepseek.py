"""DeepSeek adapter. DeepSeek's API follows the OpenAI chat-completions format."""

from __future__ import annotations

import json

import openai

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


class DeepSeekProvider(Provider):
    name = "deepseek"

    def __init__(self, api_key: str, model: str = "deepseek-v4-flash", base_url: str = "https://api.deepseek.com"):
        self.client = openai.OpenAI(api_key=api_key, base_url=base_url, timeout=120)
        self.model = model

    def _messages(self, system: str, history: list[Turn]) -> list[dict]:
        out: list[dict] = [{"role": "system", "content": system}]
        for turn in history:
            if isinstance(turn, UserTurn):
                out.append({"role": "user", "content": turn.text})
            elif isinstance(turn, AssistantTurn):
                if turn.provider == self.name and turn.raw is not None:
                    out.append(turn.raw)
                    continue
                msg: dict = {"role": "assistant", "content": turn.text or ""}
                if turn.tool_calls:
                    msg["tool_calls"] = [
                        {
                            "id": c.id,
                            "type": "function",
                            "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                        }
                        for c in turn.tool_calls
                    ]
                out.append(msg)
            elif isinstance(turn, ToolResultsTurn):
                for r in turn.results:
                    content = f"ERROR: {r.content}" if r.is_error else r.content
                    out.append({"role": "tool", "tool_call_id": r.call_id, "content": content})
        return out

    def complete(self, system: str, history: list[Turn], tools: list[ToolSpec]) -> AssistantTurn:
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=self._messages(system, history),
                tools=[
                    {
                        "type": "function",
                        "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
                    }
                    for t in tools
                ],
            )
        except openai.AuthenticationError as e:
            raise LLMError(f"DeepSeek rejected the API key: {e.message}") from e
        except openai.RateLimitError as e:
            raise LLMError(f"DeepSeek rate limit hit: {e.message}") from e
        except openai.APIStatusError as e:
            raise LLMError(f"DeepSeek API error {e.status_code}: {e.message}") from e
        except openai.APIConnectionError as e:
            raise LLMError(f"Can't reach the DeepSeek API: {e}") from e
        except Exception as e:  # SDK or dependency bug: report it instead of crashing
            raise LLMError(f"DeepSeek call failed unexpectedly: {type(e).__name__}: {e}") from e

        if not response.choices:
            raise LLMError("DeepSeek returned no choices")
        msg = response.choices[0].message

        calls: list[ToolCall] = []
        for tc in msg.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {"__invalid_json__": tc.function.arguments}
            calls.append(ToolCall(id=tc.id, name=tc.function.name, arguments=args))

        # Keep the native message for replay; include reasoning_content if the
        # model returned one (DeepSeek's thinking mode expects it back during tool loops).
        raw: dict = {"role": "assistant", "content": msg.content or ""}
        if msg.tool_calls:
            raw["tool_calls"] = [tc.model_dump(exclude_none=True) for tc in msg.tool_calls]
        reasoning = getattr(msg, "reasoning_content", None)
        if reasoning:
            raw["reasoning_content"] = reasoning

        return AssistantTurn(text=(msg.content or "").strip(), tool_calls=calls, provider=self.name, raw=raw)
