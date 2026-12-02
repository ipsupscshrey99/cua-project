import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from src.llm_provider import LLMConfig, complete_chat, load_llm_config


class TestLLMProvider(unittest.TestCase):
    def test_loads_provider_settings_and_limits_from_environment(self):
        values = {
            "LLM_PROVIDER": "gemini",
            "LLM_MODEL": "gemini-test",
            "LLM_API_KEY": "test-secret",
            "LLM_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai",
            "LLM_TEMPERATURE": "0.4",
            "LLM_MAX_TOKENS": "2048",
            "LLM_TIMEOUT": "45",
        }
        with tempfile.TemporaryDirectory() as temporary, patch.dict("os.environ", values):
            config = load_llm_config(Path(temporary))

        self.assertEqual(config.provider, "gemini")
        self.assertEqual(config.model, "gemini-test")
        self.assertEqual(config.temperature, 0.4)
        self.assertEqual(config.max_tokens, 2048)
        self.assertEqual(config.timeout, 45)
        self.assertTrue(config.public_status()["configured"])
        self.assertNotIn("test-secret", json.dumps(config.public_status()))

    def test_ollama_does_not_require_an_api_key(self):
        config = LLMConfig("ollama", "local-model", "http://localhost:11434/v1", None)
        self.assertTrue(config.public_status()["configured"])

    def test_complete_chat_sends_configured_limits_and_keeps_secret_server_side(self):
        config = LLMConfig(
            "openai", "test-model", "https://example.test/v1", "test-secret",
            temperature=0.3, max_tokens=1234, timeout=7,
        )
        response = io.BytesIO(
            b'{"choices":[{"message":{"content":"Evidence-backed answer"}}]}'
        )
        captured = {}

        def fake_urlopen(request, timeout):
            captured["request"] = request
            captured["timeout"] = timeout
            return response

        with patch("src.llm_provider.urllib.request.urlopen", side_effect=fake_urlopen):
            answer = complete_chat(config, "system", "question")

        sent = json.loads(captured["request"].data.decode("utf-8"))
        self.assertEqual(answer, "Evidence-backed answer")
        self.assertEqual(captured["timeout"], 7)
        self.assertEqual(sent["temperature"], 0.3)
        self.assertEqual(sent["max_tokens"], 1234)
        self.assertEqual(
            captured["request"].get_header("Authorization"), "Bearer test-secret"
        )

    def test_provider_error_is_actionable(self):
        config = LLMConfig("openai", "test-model", "https://example.test/v1", "bad-key")
        error = urllib.error.HTTPError(
            "https://example.test/v1/chat/completions",
            401,
            "unauthorized",
            {},
            io.BytesIO(b""),
        )
        with patch("src.llm_provider.urllib.request.urlopen", side_effect=error):
            try:
                with self.assertRaisesRegex(RuntimeError, "rejected the API key"):
                    complete_chat(config, "system", "question")
            finally:
                error.close()

    def test_invalid_numeric_configuration_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(
            "os.environ",
            {
                "LLM_PROVIDER": "ollama",
                "LLM_MODEL": "local-model",
                "LLM_BASE_URL": "http://localhost:11434/v1",
                "LLM_TEMPERATURE": "3",
            },
        ):
            with self.assertRaisesRegex(ValueError, "LLM_TEMPERATURE"):
                load_llm_config(Path(temporary))


if __name__ == "__main__":
    unittest.main()
