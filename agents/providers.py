from urllib.parse import quote, urlsplit

import httpx

from agents.base_agent import Reply
from app.config import Settings


class ProviderUnavailable(Exception):
    pass


class HTTPProvider:
    def __init__(self, name: str, settings: Settings, transport=None):
        self.name = name
        self.settings = settings
        self.transport = transport

    async def evaluate(self, model: str, instruction: str, payload: str) -> Reply:
        url, headers, body = self.request(model, instruction, payload)
        async with httpx.AsyncClient(
            timeout=90, trust_env=False, follow_redirects=False, transport=self.transport
        ) as client:
            response = await client.post(url, headers=headers, json=body)
        if response.status_code != 200:
            raise ProviderUnavailable(f"{self.name} returned HTTP {response.status_code}")
        return self.parse(response.json())

    def request(self, model: str, instruction: str, payload: str) -> tuple[str, dict, dict]:
        name, settings = self.name, self.settings
        messages = [{"role": "system", "content": instruction}, {"role": "user", "content": payload}]
        if name == "ollama":
            base = settings.ollama_base_url.rstrip("/")
            locator = urlsplit(base)
            if locator.scheme not in {"http", "https"} or locator.username or not locator.hostname:
                raise ProviderUnavailable("Invalid Ollama endpoint")
            is_local = locator.hostname in {"localhost", "127.0.0.1", "::1"}
            if not settings.allow_cloud_profile and (not is_local or "cloud" in model.casefold()):
                raise ProviderUnavailable("External Ollama processing requires explicit consent")
            return (
                base + "/api/chat",
                {},
                {
                    "model": model,
                    "messages": messages,
                    "stream": False,
                    "format": "json",
                    "options": {"num_predict": 2500},
                },
            )
        if name == "openai":
            key = settings.openai_api_key.get_secret_value()
            url = "https://api.openai.com/v1/responses"
            headers = bearer(key)
            body = {
                "model": model,
                "instructions": instruction,
                "input": payload,
                "store": False,
                "max_output_tokens": 2500,
                "text": {"format": {"type": "json_object"}},
            }
        elif name == "compatible":
            key = settings.compatible_api_key.get_secret_value()
            base = settings.compatible_base_url.rstrip("/")
            if (
                urlsplit(base).scheme != "https"
                or not urlsplit(base).hostname
                or urlsplit(base).username
            ):
                raise ProviderUnavailable("Configure a trusted HTTPS OpenAI-compatible base URL")
            url = base + "/chat/completions"
            headers = bearer(key)
            body = {"model": model, "messages": messages, "response_format": {"type": "json_object"}}
        elif name == "anthropic":
            key = settings.anthropic_api_key.get_secret_value()
            url = "https://api.anthropic.com/v1/messages"
            headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
            body = {
                "model": model,
                "system": instruction,
                "max_tokens": 2500,
                "messages": [{"role": "user", "content": payload}],
            }
        elif name == "gemini":
            key = settings.gemini_api_key.get_secret_value()
            identifier = quote(model.removeprefix("models/"), safe="")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{identifier}:generateContent"
            headers = {"x-goog-api-key": key}
            body = {
                "systemInstruction": {"parts": [{"text": instruction}]},
                "contents": [{"role": "user", "parts": [{"text": payload}]}],
                "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 2500},
            }
        else:
            raise ProviderUnavailable("Provider is unrecognised")
        if not key:
            raise ProviderUnavailable(f"A credential is required for {name}")
        return url, headers, body

    def parse(self, body: dict) -> Reply:
        usage = body.get("usage") or {}
        if self.name == "ollama":
            return Reply(
                body["message"]["content"], body.get("prompt_eval_count"), body.get("eval_count")
            )
        if self.name == "openai":
            content = "".join(
                part["text"]
                for item in body.get("output", [])
                for part in item.get("content", [])
                if part.get("type") == "output_text"
            )
            return Reply(content, usage.get("input_tokens"), usage.get("output_tokens"))
        if self.name == "anthropic":
            return Reply(
                "".join(item["text"] for item in body["content"] if item.get("type") == "text"),
                usage.get("input_tokens"),
                usage.get("output_tokens"),
            )
        if self.name == "gemini":
            metadata = body.get("usageMetadata") or {}
            content = "".join(
                part.get("text", "")
                for part in body["candidates"][0]["content"]["parts"]
                if not part.get("thought")
            )
            return Reply(content, metadata.get("promptTokenCount"), metadata.get("candidatesTokenCount"))
        return Reply(
            body["choices"][0]["message"]["content"],
            usage.get("prompt_tokens"),
            usage.get("completion_tokens"),
        )


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}
