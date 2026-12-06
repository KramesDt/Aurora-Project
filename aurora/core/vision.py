"""Looking at images (screenshots): a one-off question to a vision-capable model.

Kept separate from the agent loop, which stays text-only: tools call ask_about_image()
and hand the model's answer back as plain text. DeepSeek's deepseek-flash accepts images;
Claude is the fallback (or the first choice, per [vision] provider).
"""

from __future__ import annotations

import base64
import io
import json
import re
from dataclasses import dataclass
from pathlib import Path

from aurora.config import Config
from aurora.tools.registry import ToolError

MAX_WIDTH = 1600  # screenshots are scaled down to this before upload

SYSTEM = ("You are looking at a screenshot of the user's Linux desktop (GNOME). Answer the question "
          "about it concisely and factually. Read any text exactly. If something isn't visible, say so.")


@dataclass
class Image:
    jpeg: bytes
    width: int    # size of the uploaded image (after scaling)
    height: int
    scale: float  # multiply uploaded-image coordinates by this to get original pixels


def load_image(path: Path) -> Image:
    from PIL import Image as PILImage
    with PILImage.open(path) as im:
        im = im.convert("RGB")
        scale = 1.0
        if im.width > MAX_WIDTH:
            scale = im.width / MAX_WIDTH
            im = im.resize((MAX_WIDTH, round(im.height / scale)), PILImage.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        return Image(buf.getvalue(), im.width, im.height, scale)


def _providers(config: Config) -> list[str]:
    order = [config.vision_provider] + [p for p in ("deepseek", "claude") if p != config.vision_provider]
    keys = {"deepseek": config.deepseek_key, "claude": config.anthropic_key}
    return [p for p in order if keys.get(p)]


def _ask_deepseek(config: Config, image: Image, question: str, max_tokens: int) -> str:
    from openai import OpenAI
    client = OpenAI(api_key=config.deepseek_key, base_url=config.deepseek_base_url, timeout=90)
    data_url = "data:image/jpeg;base64," + base64.b64encode(image.jpeg).decode()
    response = client.chat.completions.create(
        model=config.vision_deepseek_model,
        max_tokens=max_tokens,
        messages=[
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": data_url, "detail": "high"}},
                {"type": "text", "text": question},
            ]},
        ],
    )
    return (response.choices[0].message.content or "").strip()


def _ask_claude(config: Config, image: Image, question: str, max_tokens: int) -> str:
    import anthropic
    client = anthropic.Anthropic(api_key=config.anthropic_key, timeout=90)
    response = client.messages.create(
        model=config.claude_model,
        max_tokens=max_tokens,
        system=SYSTEM,
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                         "data": base64.b64encode(image.jpeg).decode()}},
            {"type": "text", "text": question},
        ]}],
    )
    if response.stop_reason == "refusal":
        raise ToolError("The vision model declined to describe this image.")
    return "".join(b.text for b in response.content if b.type == "text").strip()


def ask_about_image(config: Config, image: Image, question: str, max_tokens: int = 1200) -> str:
    providers = _providers(config)
    if not providers:
        raise ToolError("No vision model available: add DEEPSEEK_API_KEY or ANTHROPIC_API_KEY.")
    errors = []
    for name in providers:
        try:
            ask = _ask_deepseek if name == "deepseek" else _ask_claude
            return ask(config, image, question, max_tokens)
        except ToolError:
            raise
        except Exception as e:  # try the next provider
            errors.append(f"{name}: {type(e).__name__}: {str(e)[:200]}")
    raise ToolError("Couldn't look at the image. " + "; ".join(errors))


def locate(config: Config, image: Image, description: str) -> tuple[float, float, str] | None:
    """Find an on-screen element. Returns (x, y) in original-image pixels plus what the model
    saw there, or None if it isn't visible."""
    question = (
        f"Find this on the screenshot: {description}\n"
        f"The image is {image.width}x{image.height} pixels. Reply with only JSON: "
        '{"found": true, "x": <int>, "y": <int>, "what": "<the element\'s visible label>"} '
        "where x,y are the pixel coordinates of the CENTER of the element, or "
        '{"found": false, "what": "<why>"} if it is not visible.')
    answer = ask_about_image(config, image, question, max_tokens=2000)
    m = re.search(r"\{.*\}", answer, re.S)
    if not m:
        raise ToolError(f"The vision model gave no position: {answer[:200]}")
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        raise ToolError(f"The vision model gave no position: {answer[:200]}") from None
    if not data.get("found"):
        return None
    x, y = float(data["x"]), float(data["y"])
    if not (0 <= x <= image.width and 0 <= y <= image.height):
        raise ToolError(f"The vision model gave a position outside the screen ({x:.0f}, {y:.0f}).")
    return x * image.scale, y * image.scale, str(data.get("what", description))
