"""Where chat models come from: Amazon Bedrock in AWS, a script in tests."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from ..config.settings import Settings


def bedrock_model(model_id: str, settings: Settings, max_tokens: int, guarded: bool = True) -> BaseChatModel:
    """A Bedrock Converse model.

    Easy to miss: no temperature and no forced tool choice. The newest Claude models reject
    both with a 400, so every structured answer in this project is "bind one tool and ask for
    it", which works on Claude and Nova alike.
    """
    from botocore.config import Config
    from langchain_aws import ChatBedrockConverse

    extra: dict[str, Any] = {}
    if guarded and settings.guardrail_id:
        extra["guardrail_config"] = {
            "guardrailIdentifier": settings.guardrail_id,
            "guardrailVersion": settings.guardrail_version,
        }
    return ChatBedrockConverse(
        model=model_id,
        region_name=settings.region,
        max_tokens=max_tokens,
        config=Config(read_timeout=300, retries={"max_attempts": 4, "mode": "adaptive"}),
        **extra,
    )


class ScriptedChatModel(BaseChatModel):
    """A stand-in model for tests: `script` sees the conversation and returns the next message."""

    script: Callable[[list[BaseMessage]], AIMessage]

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> ScriptedChatModel:
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self.script(messages))])
