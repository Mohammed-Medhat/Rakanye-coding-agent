from pydantic_ai.models.ollama import OllamaModel

from llm.factory import LLMFactory


def create_ollama_model(model_name: str, base_url: str) -> OllamaModel:
    return LLMFactory.from_env().create_model_for_name(model_name, base_url)
