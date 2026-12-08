from json import JSONDecodeError
from time import perf_counter
from typing import Any

import requests
from pydantic import BaseModel, ConfigDict

from customer_test.api_data import API_Data
from customer_test.data_preperation import Task


class AIResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    response: Any | None
    latency_ms: int
    tokens_in: int | None
    tokens_out: int | None
    error: str | None = None


def _token_count(
    response: Any,
    ollama_key: str,
    openai_key: str,
) -> int | None:
    if not isinstance(response, dict):
        return None

    usage = response.get("usage")
    value = response.get(ollama_key)
    if value is None and isinstance(usage, dict):
        value = usage.get(openai_key)
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


class AI_Requester:
    REQUEST_TIMEOUT_SECONDS = 30

    def __init__(
        self,
        task_list: list[Task],
        api_data: API_Data,
    ) -> None:
        self.task_list = task_list
        self.api_data = api_data

    # Builds the request body for Ollama's /api/generate endpoint.
    # "stream": False makes Ollama answer with a single JSON object
    # instead of one JSON line per generated token.
    def create_payload(self, index: int) -> dict[str, Any]:
        task = self.task_list[index]

        payload = {
            "model": self.api_data.model,
            "stream": False,
            "system": task.system_prompt,
            "prompt": task.user_prompt,
            "think": False,
        }

        return payload

    # schickt die einzelne request an die ki mit requests.post
    def request(self, index: int) -> AIResult:
        payload = self.create_payload(index)
        url = self.api_data.url

        started_at = perf_counter()
        try:
            response = requests.post(
                url=url,
                json=payload,
                timeout=self.REQUEST_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            response_json = response.json()
        except (requests.RequestException, JSONDecodeError) as error:
            return AIResult(
                response=None,
                latency_ms=round((perf_counter() - started_at) * 1000),
                tokens_in=None,
                tokens_out=None,
                error=f"{type(error).__name__}: {error}",
            )

        latency_ms = round((perf_counter() - started_at) * 1000)
        if not isinstance(response_json, dict):
            return AIResult(
                response=response_json,
                latency_ms=latency_ms,
                tokens_in=None,
                tokens_out=None,
                error="AI response JSON must be an object",
            )

        if not isinstance(response_json.get("response"), str):
            return AIResult(
                response=response_json,
                latency_ms=latency_ms,
                tokens_in=_token_count(
                    response_json, "prompt_eval_count", "prompt_tokens"
                ),
                tokens_out=_token_count(
                    response_json, "eval_count", "completion_tokens"
                ),
                error="AI response JSON is missing a string 'response' field",
            )

        return AIResult(
            response=response_json,
            latency_ms=latency_ms,
            tokens_in=_token_count(
                response_json, "prompt_eval_count", "prompt_tokens"
            ),
            tokens_out=_token_count(
                response_json, "eval_count", "completion_tokens"
            ),
        )

    # Runs through the task list and returns each response with its metadata.
    def run(self) -> list[AIResult]:
        results: list[AIResult] = []

        for task_index in range(len(self.task_list)):
            results.append(self.request(task_index))

        return results
