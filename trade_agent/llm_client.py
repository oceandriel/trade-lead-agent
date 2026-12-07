"""Unified standard-library REST client for OpenAI-compatible and Gemini APIs."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class LLMError(RuntimeError):
    """Raised when an LLM API call fails or returns invalid output."""


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Parse JSON object from LLM text, tolerating markdown code fences."""
    text = (raw_text or "").strip()
    if not text:
        raise LLMError("Empty response from LLM.")

    # Strip ```json ... ``` wrapper if present
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1).strip()

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError as exc:
            raise LLMError(f"Failed to parse JSON from LLM output: {exc}") from exc

    raise LLMError(f"LLM output did not contain a JSON object: {text[:200]}")


class LLMClient:
    """Zero-dependency HTTP client supporting OpenAI-compatible and Gemini REST APIs."""

    def __init__(
        self,
        *,
        provider: str,
        api_key: str,
        model: str,
        base_url: str = "",
        timeout: int = 45,
    ) -> None:
        self.provider = (provider or "openai").strip().lower()
        self.api_key = api_key.strip()
        self.model = model.strip()
        self.timeout = timeout
        if base_url:
            self.base_url = base_url.strip().rstrip("/")
        elif self.provider == "gemini":
            self.base_url = "https://generativelanguage.googleapis.com/v1beta"
        else:
            self.base_url = "https://api.deepseek.com/v1"

    def chat_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.3,
    ) -> dict[str, Any]:
        """Send a prompt and return parsed JSON object."""
        raw = self.chat(
            system_prompt,
            user_prompt,
            temperature=temperature,
            json_mode=True,
        )
        return extract_json_object(raw)

    def chat(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.3,
        json_mode: bool = False,
    ) -> str:
        """Send chat completion request to configured provider."""
        if not self.api_key:
            raise LLMError("LLM_API_KEY is not configured in .env or environment.")

        if self.provider == "gemini":
            return self._call_gemini(
                system_prompt, user_prompt, temperature=temperature, json_mode=json_mode
            )
        if self.provider in ("openai", "deepseek", "openai_compatible"):
            return self._call_openai(
                system_prompt, user_prompt, temperature=temperature, json_mode=json_mode
            )
        raise LLMError(f"Unsupported LLM_PROVIDER: {self.provider}")

    def _post_json(self, url: str, headers: dict[str, str], payload: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            raise LLMError(f"LLM HTTP {exc.code}: {err_body[:400]}") from exc
        except urllib.error.URLError as exc:
            raise LLMError(f"LLM network error: {exc.reason}") from exc

    def _call_openai(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float,
        json_mode: bool,
    ) -> str:
        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        try:
            data = self._post_json(url, headers, payload)
        except LLMError as exc:
            # Fallback if a compatible relay rejects response_format.
            if json_mode and "HTTP 400" in str(exc):
                payload.pop("response_format", None)
                data = self._post_json(url, headers, payload)
            else:
                raise

        choices = data.get("choices") or []
        if not choices:
            raise LLMError(f"OpenAI-compatible response missing choices: {data}")
        message = choices[0].get("message") or {}
        content = message.get("content") or ""
        if not content:
            raise LLMError("LLM returned empty message content.")
        return str(content)

    def _call_gemini(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float,
        json_mode: bool,
    ) -> str:
        model_path = self.model
        if not model_path.startswith("models/"):
            model_path = f"models/{model_path}"
        encoded_key = urllib.parse.quote(self.api_key, safe="")
        url = f"{self.base_url}/{model_path}:generateContent?key={encoded_key}"
        headers = {"Content-Type": "application/json"}

        gen_cfg: dict[str, Any] = {"temperature": temperature}
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"

        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": gen_cfg,
        }
        data = self._post_json(url, headers, payload)
        candidates = data.get("candidates") or []
        if not candidates:
            raise LLMError(f"Gemini response missing candidates: {data}")
        parts = (candidates[0].get("content") or {}).get("parts") or []
        text = "".join(str(p.get("text") or "") for p in parts).strip()
        if not text:
            raise LLMError("Gemini returned empty text parts.")
        return text
