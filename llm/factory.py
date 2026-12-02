import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit, urlunsplit
from urllib.request import urlopen

from pydantic_ai.models.ollama import OllamaModel
from pydantic_ai.providers.ollama import OllamaProvider

from reliability_config import OLLAMA_NUM_CTX

ModelRole = Literal["chat", "planner", "executor", "verifier"]


@dataclass(frozen=True)
class LLMConfig:
    chat_model: str = "qwen3.5:4b"
    executor_model: str = "qwen3.5:4b"
    verifier_model: str = "qwen3.5:4b"
    base_url: str = "http://localhost:11434/v1"
    num_gpu: int | None = None

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "LLMConfig":
        values = os.environ if environ is None else environ
        chat_model = values.get("OLLAMA_MODEL", "").strip() or "qwen3.5:4b"
        executor_model = (
            values.get("OLLAMA_EXECUTOR_MODEL", "").strip() or chat_model
        )
        verifier_model = (
            values.get("OLLAMA_VERIFIER_MODEL", "").strip() or executor_model
        )
        base_url = (
            values.get("OLLAMA_BASE_URL", "").strip()
            or "http://localhost:11434/v1"
        )
        raw_num_gpu = values.get("OLLAMA_NUM_GPU", "").strip()
        if not raw_num_gpu or raw_num_gpu.casefold() == "auto":
            num_gpu = None
        else:
            try:
                num_gpu = int(raw_num_gpu)
            except ValueError as error:
                raise ValueError(
                    "OLLAMA_NUM_GPU must be 'auto' or a non-negative integer."
                ) from error
            if num_gpu < 0:
                raise ValueError(
                    "OLLAMA_NUM_GPU must be 'auto' or a non-negative integer."
                )

        return cls(
            chat_model=chat_model,
            executor_model=executor_model,
            verifier_model=verifier_model,
            base_url=base_url,
            num_gpu=num_gpu,
        )

    def model_for(self, role: ModelRole) -> str:
        if role in {"chat", "planner"}:
            return self.chat_model
        if role == "executor":
            return self.executor_model
        if role == "verifier":
            return self.verifier_model
        raise ValueError(f"Unknown model role: {role}")


class LLMFactory:
    """Resolve model roles and create Ollama models with shared runtime settings."""

    def __init__(self, config: LLMConfig | None = None) -> None:
        self.config = config or LLMConfig.from_env()
        self._selected_model: str | None = None

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "LLMFactory":
        return cls(LLMConfig.from_env(environ))

    def create_model(self, role: ModelRole) -> OllamaModel:
        return self.create_model_for_name(self.model_for(role))

    def model_for(self, role: ModelRole) -> str:
        return self._selected_model or self.config.model_for(role)

    def select_model(self, model_name: str) -> None:
        selected = model_name.strip()
        if not selected:
            raise ValueError("A model name is required.")
        self._selected_model = selected

    def reset_model(self) -> None:
        self._selected_model = None

    def available_models(self) -> list[str]:
        parsed_url = urlsplit(self.config.base_url)
        path = parsed_url.path.rstrip("/")
        if path.endswith("/v1"):
            path = path[:-3].rstrip("/")
        tags_url = urlunsplit(
            parsed_url._replace(
                path=f"{path}/api/tags",
                query="",
                fragment="",
            )
        )
        with urlopen(tags_url, timeout=5) as response:
            payload = json.load(response)
        if not isinstance(payload, dict) or not isinstance(payload.get("models"), list):
            raise ValueError("Ollama /api/tags returned an invalid model list.")
        models = payload["models"]
        names = {
            entry["name"]
            for entry in models
            if isinstance(entry, dict) and isinstance(entry.get("name"), str)
        }
        return sorted(names, key=str.casefold)

    def create_model_for_name(
        self,
        model_name: str,
        base_url: str | None = None,
    ) -> OllamaModel:
        options: dict[str, int] = {"num_ctx": OLLAMA_NUM_CTX}
        if self.config.num_gpu is not None:
            options["num_gpu"] = self.config.num_gpu
        return OllamaModel(
            model_name,
            provider=OllamaProvider(base_url=base_url or self.config.base_url),
            settings={"extra_body": {"options": options}},
        )
