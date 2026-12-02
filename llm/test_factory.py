import unittest
from unittest.mock import patch

from llm.factory import LLMConfig, LLMFactory
from reliability_config import OLLAMA_NUM_CTX


class LLMFactoryTests(unittest.TestCase):
    def test_environment_selects_models_by_role(self) -> None:
        factory = LLMFactory.from_env(
            {
                "OLLAMA_MODEL": "qwen2.5-coder:7b",
                "OLLAMA_EXECUTOR_MODEL": "qwen3.5:4b",
                "OLLAMA_BASE_URL": "http://ollama.local:11434/v1",
            }
        )

        self.assertEqual(factory.config.model_for("chat"), "qwen2.5-coder:7b")
        self.assertEqual(factory.config.model_for("planner"), "qwen2.5-coder:7b")
        self.assertEqual(factory.config.model_for("executor"), "qwen3.5:4b")
        self.assertEqual(factory.config.model_for("verifier"), "qwen3.5:4b")
        self.assertEqual(factory.config.base_url, "http://ollama.local:11434/v1")

    def test_gpu_layers_default_to_ollama_automatic_offloading(self) -> None:
        config = LLMConfig.from_env({"OLLAMA_NUM_GPU": "auto"})
        factory = LLMFactory(config)

        with (
            patch("llm.factory.OllamaProvider") as provider,
            patch("llm.factory.OllamaModel") as model,
        ):
            factory.create_model("executor")

        provider.assert_called_once_with(base_url=config.base_url)
        model.assert_called_once_with(
            config.executor_model,
            provider=provider.return_value,
            settings={
                "extra_body": {
                    "options": {
                        "num_ctx": OLLAMA_NUM_CTX,
                    }
                }
            },
        )

    def test_explicit_gpu_layer_count_is_passed_to_ollama(self) -> None:
        config = LLMConfig.from_env(
            {
                "OLLAMA_MODEL": "qwen2.5-coder:7b",
                "OLLAMA_NUM_GPU": "28",
            }
        )
        factory = LLMFactory(config)

        with (
            patch("llm.factory.OllamaProvider"),
            patch("llm.factory.OllamaModel") as model,
        ):
            factory.create_model("chat")

        self.assertEqual(
            model.call_args.kwargs["settings"]["extra_body"]["options"],
            {"num_ctx": OLLAMA_NUM_CTX, "num_gpu": 28},
        )

    def test_invalid_gpu_layer_setting_fails_clearly(self) -> None:
        with self.assertRaisesRegex(ValueError, "OLLAMA_NUM_GPU"):
            LLMConfig.from_env({"OLLAMA_NUM_GPU": "many"})

        with self.assertRaisesRegex(ValueError, "non-negative"):
            LLMConfig.from_env({"OLLAMA_NUM_GPU": "-1"})


if __name__ == "__main__":
    unittest.main()
