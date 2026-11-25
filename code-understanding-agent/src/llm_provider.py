"""Configurable OpenAI-compatible and Ollama chat-completion client."""

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional


DEFAULT_BASE_URLS = {
    "openai": "https://api.openai.com/v1",
    "ollama": "http://localhost:11434/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
}


@dataclass(frozen=True)
class LLMConfig:
    provider: str
    model: str
    base_url: str
    api_key: Optional[str]

    def public_status(self) -> Dict[str, Any]:
        return {
            "configured": bool(self.model and (self.api_key or self.provider == "ollama")),
            "provider": self.provider or None,
            "model": self.model or None,
            "base_url": self.base_url or None,
            "api_key_configured": bool(self.api_key),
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
    return LLMConfig(provider, model, base_url, api_key)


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
    timeout: float = 120.0,
) -> str:
    if not config.model or not config.base_url:
        raise RuntimeError(f"LLM is not configured. {llm_setup_instructions()}")
    if config.provider != "ollama" and not config.api_key:
        raise RuntimeError(f"LLM API key is missing. {llm_setup_instructions()}")
    if config.provider not in {"openai", "openai-compatible", "gemini", "ollama"}:
        raise RuntimeError(
            f"Unsupported LLM_PROVIDER '{config.provider}'. Use openai, openai-compatible, gemini, or ollama."
        )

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
        "temperature": 0.2,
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
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"LLM provider returned HTTP {error.code}. Check provider settings.") from error
    except urllib.error.URLError as error:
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
