import json
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from threading import BoundedSemaphore
from time import monotonic
from typing import Protocol
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from pydantic import BaseModel

from .transport import NoRedirect

OPENAI_MODEL = "gpt-4.1-mini"
OPENAI_URL = "https://api.openai.com/v1/responses"
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
SONNET = "claude-sonnet-5-5"
HAIKU = "claude-haiku-5-5"
RECORDING = Path(__file__).with_name("fixtures") / "research-model.json"
VOICE_RECORDING = Path(__file__).with_name("fixtures") / "research-flow" / "voice-summary.json"


class ModelUnavailable(Exception):
    pass


class ResearchModel(Protocol):
    def complete(self, schema: type[BaseModel], instructions: str, inputs: dict) -> object: ...


def credential(value: bytes) -> str:
    try:
        key = value.decode("ascii")
    except UnicodeError:
        raise ModelUnavailable from None
    if not key or any(character.isspace() for character in key):
        raise ModelUnavailable
    return key


def request_json(url: str, payload: dict, headers: dict, timeout: float) -> dict:
    request = Request(url, data=json.dumps(payload).encode(), method="POST",
                      headers={**headers, "Content-Type": "application/json"})
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            document = json.loads(response.read(256 * 1024))
    except HTTPError as error:
        error.close()
        raise ModelUnavailable from None
    except (OSError, HTTPException, ValueError):
        raise ModelUnavailable from None
    if not isinstance(document, dict):
        raise ModelUnavailable
    return document


@dataclass(frozen=True)
class Usage:
    seconds: float
    tokens: int | None


class AnthropicResearchModel:
    def __init__(self, key: bytes, model: str, *, max_tokens: int, timeout: float):
        self._key = credential(key)
        self.model = model
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.slots = BoundedSemaphore(4)

    def complete(self, schema: type[BaseModel], instructions: str, inputs: dict) -> object:
        result, _ = self.complete_with_usage(schema, instructions, inputs)
        return result

    def complete_with_usage(self, schema: type[BaseModel], instructions: str, inputs: dict) -> tuple[object, Usage]:
        if not self.slots.acquire(blocking=False):
            raise ModelUnavailable
        try:
            payload = {"model": self.model, "system": instructions, "max_tokens": self.max_tokens,
                       "messages": [{"role": "user", "content": json.dumps(inputs, ensure_ascii=False)}],
                       "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": schema.model_json_schema()}}}
            if self.model == HAIKU:
                payload["thinking"] = {"type": "disabled"}
            started = monotonic()
            data = request_json(ANTHROPIC_URL, payload, {"x-api-key": self._key, "anthropic-version": "2023-06-01"},
                                self.timeout)
            usage = data.get("usage", {})
            counts = [usage.get(name) for name in ("input_tokens", "output_tokens")]
            metrics = Usage(monotonic() - started, sum(counts) if all(type(count) is int for count in counts) else None)
            if data.get("stop_reason") == "end_turn":
                for part in data["content"]:
                    if part.get("type") == "text":
                        return json.loads(part["text"]), metrics
        except (KeyError, TypeError, AttributeError, ValueError):
            raise ModelUnavailable from None
        finally:
            self.slots.release()
        raise ModelUnavailable


class OpenAIResearchModel:
    def __init__(self, key: bytes, model: str = OPENAI_MODEL):
        self._key = credential(key)
        self.model = model
        self.slots = BoundedSemaphore(4)

    def complete(self, schema: type[BaseModel], instructions: str, inputs: dict) -> object:
        if not self.slots.acquire(blocking=False):
            raise ModelUnavailable
        try:
            payload = {
                "model": self.model,
                "store": False,
                "max_output_tokens": 180,
                "instructions": instructions,
                "input": json.dumps(inputs, ensure_ascii=False),
                "text": {"format": {"type": "json_schema", "name": schema.__name__, "strict": True,
                                    "schema": schema.model_json_schema()}},
            }
            data = request_json(OPENAI_URL, payload, {"Authorization": f"Bearer {self._key}"}, 8)
            if data["status"] == "completed":
                for item in data["output"]:
                    if item.get("type") == "message":
                        for part in item.get("content", []):
                            if part.get("type") == "output_text":
                                return json.loads(part["text"])
        except (KeyError, TypeError, AttributeError, ValueError):
            raise ModelUnavailable from None
        finally:
            self.slots.release()
        raise ModelUnavailable


class RecordedResearchModel:
    def __init__(self, path: Path = RECORDING):
        self.responses = json.loads(path.read_text(encoding="utf-8"))

    def complete(self, schema: type[BaseModel], instructions: str, inputs: dict) -> object:
        if schema.__name__ == "AudioResearchSummary":
            return json.loads(VOICE_RECORDING.read_text(encoding="utf-8"))
        if schema.__name__ == "ResearchPlan":
            return self.responses.get(inputs["question"], {}).get("plan", {"tickers": []})
        recording = self.responses.get(inputs["question"], {}).get("draft")
        if recording is None:
            raise ModelUnavailable
        return recording
