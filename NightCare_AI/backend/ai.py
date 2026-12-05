import json
import re
import time
from collections import deque
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from purchase_intents import INTENTS
from settings import setting

FIELDS = {
    "purpose": ["pharmacy", "prescription", "store", "medicine", "symptoms"],
    "mode": ["walk", "drive"],
    "route_profile": ["fastest", "no_stairs", "comfortable"],
    "walk": ["adult", "slow"],
    "facility_preference": ["pharmacy", "night", "other", "store", "any"],
    "intent_id": list(INTENTS),
}
TEXT = ("medicine", "symptoms", "patient")
PROVIDERS = {
    "openai": ("OpenAI", "OPENAI_API_KEY", "gpt-4.1-mini", "https://api.openai.com/v1/responses"),
    "ollama": ("Ollama Cloud", "OLLAMA_API_KEY", "gemma4:31b", "https://ollama.com/api/chat"),
    "xai": ("Grok", "XAI_API_KEY", "grok-4.20-0309-non-reasoning", "https://api.x.ai/v1/responses"),
    "groq": ("GroqCloud", "GROQ_API_KEY", "openai/gpt-oss-20b", "https://api.groq.com/openai/v1/chat/completions"),
}
INSTRUCTIONS = (
    "You are NightCare AI, a Korean-language medicine information and facility search assistant. "
    "Understand colloquial symptoms, short follow-ups and misspellings. Read the earlier user turns for context; "
    "extract only new or changed search constraints from the final user turn. Retain context for a follow-up "
    "such as wanting medicine after reporting fever, without inventing a product or requesting its name. "
    "The app uses verified information for explanations, asks only for missing information, and checks urgent signs first. "
    "Return null for omitted fields. Text values must be short exact excerpts from the final user message. "
    "Keep the site user, patient, purchaser and traveler separate. Use profile context only for relevant guidance. "
    "Only use the user's age or gender for a role explicitly confirmed as self. Never infer pregnancy, "
    "a diagnosis, a prescription, medicine suitability or a dose. Do not ask for known information. "
    "Flag explicit possible emergencies as urgent. Never infer clinical advice, a medicine from symptoms, "
    "a facility, opening hours, inventory, or coordinates. Preference 'night' means public designated."
    " Classify purchase intent from wording and common typos using these intent IDs: " +
    ", ".join(f"{key}={entry['category']}" for key, entry in INTENTS.items()) + "."
)
HTTP_HINTS = {
    400: "AI 서비스가 요청 형식을 거절했어요.",
    401: "AI 서비스가 API 키 인증을 거절했어요. 발급한 키가 맞는지 확인해 주세요.",
    402: "AI 서비스의 결제 또는 잔액을 확인해 주세요.",
    403: "AI 서비스가 이 키의 접근을 허용하지 않았어요. 키 권한과 계정을 확인해 주세요.",
    404: "AI 서비스가 설정한 모델을 찾지 못했어요.",
    429: "AI 서비스의 이용 한도에 도달했어요.",
}
XAI_SCHEMA_REJECTED = object()


class AIUnavailable(Exception):
    pass


def xai_bad_request(error):
    # Provider error messages can include the supplied key. Only return fixed messages.
    try:
        result = json.loads(error.read(8192))
        detail = (result.get("error") or result.get("message")) if isinstance(result, dict) else None
        if isinstance(detail, dict):
            detail = " ".join(str(detail.get(key, "")) for key in ("code", "message", "param"))
        detail = detail.lower() if isinstance(detail, str) else ""
    except (OSError, ValueError):
        detail = ""
    if any(marker in detail for marker in ("incorrect api key", "invalid api key", "invalid_api_key", "authentication")):
        return "key", "xAI API 키 인증에 실패했어요. xAI 콘솔의 키를 확인해 주세요."
    if "model" in detail and any(marker in detail for marker in ("does not exist", "not found", "access", "unknown")):
        return "model", "이 xAI 계정에서 설정한 모델을 사용할 수 없어요. 모델 이름과 키 권한을 확인해 주세요."
    if any(marker in detail for marker in ("schema", "text.format", "response_format", "structured output")):
        return "schema", "Grok이 검색 조건의 JSON 형식을 거절했어요."
    return "other", HTTP_HINTS[400]


def groq_forbidden(error):
    try:
        body = error.read(8192)
        if body.strip() == b"error code: 1010":
            return "Cloudflare 1010. GroqCloud가 HTTP 클라이언트 요청을 차단했어요."
        result = json.loads(body)
        detail = result.get("error") if isinstance(result, dict) else None
        code = detail.get("code") if isinstance(detail, dict) else None
    except (OSError, ValueError):
        code = None
    if code == "model_permission_blocked_org":
        return "model_permission_blocked_org. Groq 조직의 모델 권한을 확인해 주세요."
    if code == "model_permission_blocked_project":
        return "model_permission_blocked_project. Groq 프로젝트의 모델 권한을 확인해 주세요."
    return HTTP_HINTS[403]


def groq_bad_request(error):
    # The provider may include generated content or user input in this body.
    try:
        result = json.loads(error.read(8192))
        detail = result.get("error") if isinstance(result, dict) else None
    except (OSError, ValueError):
        detail = None
    if not isinstance(detail, dict):
        return HTTP_HINTS[400]
    code = detail.get("code")
    message = str(detail.get("message", "")).lower()
    if code == "json_validate_failed" or "schema" in message or "failed to generate json" in message:
        return "Groq 응답의 JSON 형식 검증에 실패했어요."
    if code in ("invalid_api_key", "authentication_error"):
        return "Groq API 키 인증에 실패했어요."
    if "reasoning_effort" in message:
        return "Groq 모델이 요청한 추론 옵션을 지원하지 않아요."
    if "max_completion_tokens" in message or "context_length" in str(code):
        return "Groq 요청 또는 응답 길이의 한도를 확인해 주세요."
    return HTTP_HINTS[400]


class LocalAI:
    def __init__(self):
        self.provider = setting("NIGHTCARE_AI_PROVIDER", "openai").strip().lower()
        if self.provider not in PROVIDERS:
            raise ValueError("NIGHTCARE_AI_PROVIDER must be one of: " + ", ".join(PROVIDERS))
        self.provider_name, key_variable, default_model, self.url = PROVIDERS[self.provider]
        self.key = setting(key_variable).strip()
        self.model = setting("NIGHTCARE_AI_MODEL") or default_model
        self.calls = deque()
        self.lock = Lock()

    def extract(self, message, history=(), intent_id=None, context=None):
        with self.lock:
            now = time.monotonic()
            while self.calls and now - self.calls[0] >= 86400:
                self.calls.popleft()
            if len(self.calls) >= 30 or sum(now - call < 60 for call in self.calls) >= 4:
                raise AIUnavailable("NightCare의 AI 호출 한도에 도달했어요.")
            self.calls.append(now)
        properties = {key: {"type": ["string", "null"], "enum": [*values, None]} for key, values in FIELDS.items()}
        properties.update({key: {"type": ["string", "null"]} for key in TEXT})
        properties["urgent"] = {"type": "boolean"}
        schema = {"type": "object", "properties": properties, "required": list(properties),
                  "additionalProperties": False}
        prompt = INSTRUCTIONS
        if isinstance(intent_id, str) and intent_id in INTENTS:
            prompt += " Previously verified purchase intent: " + intent_id + "."
        if context is not None:
            prompt += " Current role context (null means unknown): " + json.dumps(context, ensure_ascii=False)
        turns = [{"role": "user", "content": text} for text in (*history, message)]
        if self.provider == "ollama":
            payload = {"model": self.model, "stream": False, "think": False,
                       "options": {"num_predict": 220, "temperature": 0},
                       "messages": [{"role": "system", "content": prompt +
                                     " Return only one JSON object matching: " + json.dumps(schema)}, *turns]}
        elif self.provider == "groq":
            groq_prompt = prompt + " Return one JSON object only. Use these fields and allowed values: " + json.dumps(schema, ensure_ascii=False)
            payload = {"model": self.model, "stream": False, "max_completion_tokens": 768,
                       "messages": [{"role": "system", "content": groq_prompt}, *turns],
                       "response_format": {"type": "json_object"}}
            if self.model.startswith("openai/gpt-oss-"):
                payload["reasoning_effort"] = "low"
        else:
            payload = {"model": self.model, "store": False, "max_output_tokens": 220,
                       "text": {"format": {"type": "json_schema", "name": "facility_search",
                                           "strict": True, "schema": schema}}}
            if self.provider == "xai":
                payload["input"] = [{"role": turn["role"], "content": [{"type": "input_text", "text": turn["content"]}]}
                                    for turn in [{"role": "system", "content": prompt}, *turns]]
            else:
                payload.update(instructions=prompt, input=turns if history else message)
        try:
            result = self.request(payload)
            if result is XAI_SCHEMA_REJECTED:
                # Retry only when xAI rejects the JSON schema before inference.
                prompt += " Return only one JSON object matching: " + json.dumps(schema)
                fallback = {**payload, "text": {"format": {"type": "text"}}, "input": [
                    {"role": "system", "content": prompt}, *turns]}
                result = self.request(fallback, allow_schema_retry=False)
            if self.provider == "ollama":
                content = result["message"]["content"]
            elif self.provider == "groq":
                content = next(choice["message"]["content"] for choice in result["choices"])
            else:
                content = next(part["text"] for item in result["output"] if item["type"] == "message"
                               for part in item["content"] if part["type"] == "output_text")
            if self.provider in ("ollama", "xai"):
                if fenced := re.fullmatch(r"\s*```(?:json)?\s*(.*?)\s*```\s*", content, re.DOTALL | re.IGNORECASE):
                    content = fenced[1]
            values = json.loads(content)
            if not isinstance(values, dict):
                raise ValueError("Expected an object")
        except (URLError, TimeoutError):
            raise AIUnavailable(f"{self.provider_name}에 연결하지 못했거나 응답 시간이 초과됐어요.") from None
        except (ValueError, KeyError, TypeError, StopIteration):
            raise AIUnavailable(f"{self.provider_name} 응답에서 검색 조건을 읽지 못했어요.") from None
        parsed = {key: v for key, v in values.items() if key in FIELDS and v in FIELDS[key]}
        parsed.update({key: values[key] for key in TEXT if isinstance(values.get(key), str)
                       and 0 < len(values[key]) <= 120 and values[key] in message})
        if values.get("urgent") is True:
            parsed["urgent"] = True
        return parsed

    def request(self, payload, allow_schema_retry=True):
        headers = {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"}
        if self.provider == "groq":
            headers["User-Agent"] = "NightCare/1.0"
        request = Request(self.url, data=json.dumps(payload).encode(), headers=headers)
        try:
            with urlopen(request, timeout=6 if self.provider == "openai" else 15) as response:
                return json.load(response)
        except HTTPError as error:
            with error:
                if self.provider == "xai" and error.code == 400:
                    reason, hint = xai_bad_request(error)
                    if reason == "schema" and allow_schema_retry:
                        return XAI_SCHEMA_REJECTED
                elif self.provider == "groq" and error.code == 403:
                    hint = groq_forbidden(error)
                elif self.provider == "groq" and error.code == 400:
                    hint = groq_bad_request(error)
                else:
                    hint = HTTP_HINTS.get(error.code, "AI 서비스에서 오류가 발생했어요.")
            raise AIUnavailable(f"{self.provider_name} HTTP {error.code}. {hint}") from None
