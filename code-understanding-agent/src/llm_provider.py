"""Configurable OpenAI-compatible, Gemini, and Ollama chat-completion client."""

import json
import math
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit


DEFAULT_BASE_URLS = {
    "openai": "https://api.openai.com/v1",
    "ollama": "http://localhost:11434/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
}
SUPPORTED_PROVIDERS = {"openai", "openai-compatible", "gemini", "ollama"}


@dataclass(frozen=True)
class LLMConfig:
    provider: str
    model: str
    base_url: str
    api_key: Optional[str]
    temperature: float = 0.2
    max_tokens: int = 4096
    timeout: float = 120.0

    def configuration_error(self) -> Optional[str]:
        if self.provider not in SUPPORTED_PROVIDERS:
            if not self.provider:
                return f"LLM is not configured. {llm_setup_instructions()}"
            return (
                f"Unsupported LLM_PROVIDER '{self.provider}'. Use openai, "
                "openai-compatible, gemini, or ollama."
            )
        if not self.model:
            return "LLM_MODEL is required."
        if not self.base_url:
            return "LLM_BASE_URL is required for the selected provider."
        try:
            parsed_url = urlsplit(self.base_url)
        except ValueError:
            return "LLM_BASE_URL must be a valid absolute HTTP or HTTPS URL."
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            return "LLM_BASE_URL must be an absolute HTTP or HTTPS URL."
        if self.provider != "ollama" and not self.api_key:
            return f"LLM API key is missing. {llm_setup_instructions()}"
        if not math.isfinite(self.temperature) or not 0 <= self.temperature <= 2:
            return "LLM_TEMPERATURE must be between 0 and 2."
        if self.max_tokens < 1:
            return "LLM_MAX_TOKENS must be a positive integer."
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            return "LLM_TIMEOUT must be greater than zero."
        return None

    def public_status(self) -> Dict[str, Any]:
        configuration_error = self.configuration_error()
        return {
            "configured": configuration_error is None,
            "provider": self.provider or None,
            "model": self.model or None,
            "configuration_error": configuration_error,
        }


def _read_dotenv(path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip().strip("\"'")
    return values


def load_llm_config(project_root: Optional[Path] = None) -> LLMConfig:
    env_file = _read_dotenv((project_root or Path(__file__).resolve().parents[1]) / ".env")

    def setting(key: str, default: str = "") -> str:
        return os.environ.get(key, env_file.get(key, default)).strip()

    provider = setting("LLM_PROVIDER").casefold()
    model = setting("LLM_MODEL")
    base_url = setting("LLM_BASE_URL", DEFAULT_BASE_URLS.get(provider, "")).rstrip("/")
    api_key = setting("LLM_API_KEY") or None
    try:
        temperature = float(setting("LLM_TEMPERATURE", "0.2"))
        max_tokens = int(setting("LLM_MAX_TOKENS", "4096"))
        timeout = float(setting("LLM_TIMEOUT", "120"))
    except ValueError as error:
        raise ValueError(
            "LLM_TEMPERATURE, LLM_MAX_TOKENS, and LLM_TIMEOUT must be numeric values."
        ) from error
    config = LLMConfig(provider, model, base_url, api_key, temperature, max_tokens, timeout)
    configuration_error = config.configuration_error()
    if configuration_error and configuration_error.startswith(
        ("LLM_TEMPERATURE", "LLM_MAX_TOKENS", "LLM_TIMEOUT")
    ):
        raise ValueError(configuration_error)
    return config


def llm_setup_instructions() -> str:
    return (
        "Configure an LLM in code-understanding-agent/.env using .env.example. "
        "Set LLM_PROVIDER, LLM_MODEL, and LLM_API_KEY for a hosted OpenAI-compatible "
        "or Gemini endpoint; Ollama can run locally without an API key."
    )


def complete_chat(
    config: LLMConfig,
    system_prompt: str,
    user_prompt: str,
    history: Optional[List[Dict[str, str]]] = None,
    timeout: Optional[float] = None,
) -> str:
    configuration_error = config.configuration_error()
    if configuration_error:
        raise RuntimeError(configuration_error)
    effective_timeout = config.timeout if timeout is None else timeout
    if not math.isfinite(effective_timeout) or effective_timeout <= 0:
        raise RuntimeError("LLM request timeout must be greater than zero.")

    messages = [{"role": "system", "content": system_prompt}]
    for item in (history or [])[-8:]:
        role = item.get("role")
        content = item.get("content")
        if role in {"user", "assistant"} and isinstance(content, str):
            messages.append({"role": role, "content": content[:4000]})
    messages.append({"role": "user", "content": user_prompt})
    payload = json.dumps({
        "model": config.model,
        "messages": messages,
        "temperature": config.temperature,
        "max_tokens": config.max_tokens,
    }).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if config.api_key:
        headers["Authorization"] = f"Bearer {config.api_key}"
    request = urllib.request.Request(
        config.base_url + "/chat/completions",
        data=payload,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(
            request, timeout=effective_timeout
        ) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code in {401, 403}:
            detail = "The LLM provider rejected the API key. Check LLM_API_KEY."
        elif error.code == 404:
            detail = "The LLM model or endpoint was not found. Check LLM_MODEL and LLM_BASE_URL."
        elif error.code == 429:
            detail = "The LLM provider rate limit was reached. Wait briefly and try again."
        elif error.code in {400, 413}:
            detail = (
                "The LLM request was rejected. Verify the model and context window, "
                "or ask a narrower question."
            )
        else:
            detail = f"LLM provider returned HTTP {error.code}. Check provider settings."
        raise RuntimeError(detail) from error
    except urllib.error.URLError as error:
        if config.provider == "ollama":
            raise RuntimeError(
                f"Could not connect to Ollama at {urlsplit(config.base_url).hostname or config.base_url}. "
                "Start Ollama and verify the configured model is available."
            ) from error
        raise RuntimeError(f"Could not connect to the configured LLM provider: {error.reason}") from error
    except (TimeoutError, json.JSONDecodeError) as error:
        raise RuntimeError(f"LLM provider response was invalid or timed out: {error}") from error

    try:
        answer = result["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as error:
        raise RuntimeError("LLM provider returned an unsupported response format.") from error
    if not isinstance(answer, str) or not answer.strip():
        raise RuntimeError("LLM provider returned an empty answer.")
    return answer.strip()
