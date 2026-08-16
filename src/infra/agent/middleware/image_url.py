"""Middleware for converting model image_url blocks to base64 data URLs."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware.types import (
    AgentMiddleware,
    ContextT,
    ModelRequest,
    ModelResponse,
    ResponseT,
)

from src.agents.core.node_utils import (
    IMAGE_DATA_URL_INLINE_MAX_BYTES,
    _download_image_url_as_data_url,
)
from src.infra.logging import get_logger

logger = get_logger(__name__)


def _image_url_from_block(block: Any) -> str | None:
    if not isinstance(block, dict):
        return None
    if block.get("type") == "image_url":
        image_url = block.get("image_url")
        url = image_url.get("url") if isinstance(image_url, dict) else image_url
        return url if isinstance(url, str) and url else None
    if block.get("type") == "image":
        source = block.get("source")
        if isinstance(source, dict) and source.get("type") == "url":
            url = source.get("url")
            return url if isinstance(url, str) and url else None
    return None


def _with_data_url(block: dict, data_url: str) -> dict:
    if block.get("type") == "image":
        source = block.get("source")
        if isinstance(source, dict) and source.get("type") == "url":
            return {
                **block,
                "source": {
                    "type": "base64",
                    "media_type": source.get("media_type") or "image/jpeg",
                    "data": data_url.split(",", 1)[1] if "," in data_url else data_url,
                },
            }
    image_url = block.get("image_url")
    if isinstance(image_url, dict):
        return {**block, "image_url": {**image_url, "url": data_url}}
    return {**block, "image_url": {"url": data_url}}


def _mime_type_from_block(block: dict) -> str:
    image_url = block.get("image_url")
    if isinstance(image_url, dict):
        detail = image_url.get("mime_type") or image_url.get("media_type")
        if isinstance(detail, str) and detail.startswith("image/"):
            return detail
    source = block.get("source")
    if isinstance(source, dict):
        media_type = source.get("media_type")
        if isinstance(media_type, str) and media_type.startswith("image/"):
            return media_type
    return "image/jpeg"


class ImageUrlToBase64Middleware(AgentMiddleware):
    """Convert every outbound image_url block to a base64 data URL."""

    def __init__(self, *, max_inline_bytes: int = IMAGE_DATA_URL_INLINE_MAX_BYTES) -> None:
        super().__init__()
        self.max_inline_bytes = max_inline_bytes

    async def _convert_content_blocks(self, content: Any) -> Any:
        if not isinstance(content, list):
            return content
        converted: list[Any] = []
        changed = False
        for block in content:
            url = _image_url_from_block(block)
            if not url or url.startswith("data:") or not isinstance(block, dict):
                converted.append(block)
                continue
            try:
                data_url = await _download_image_url_as_data_url(
                    url,
                    _mime_type_from_block(block),
                    max_bytes=self.max_inline_bytes,
                )
            except Exception as e:
                logger.warning("Failed to convert image_url to base64: %s", e)
                data_url = None
            if data_url:
                converted.append(_with_data_url(block, data_url))
                changed = True
            else:
                converted.append(block)
        return converted if changed else content

    async def _convert_messages(self, messages: list[Any]) -> list[Any]:
        converted_messages: list[Any] = []
        changed = False
        for message in messages:
            content = getattr(message, "content", None)
            converted_content = await self._convert_content_blocks(content)
            if converted_content is content:
                converted_messages.append(message)
                continue
            changed = True
            if hasattr(message, "model_copy"):
                converted_messages.append(message.model_copy(update={"content": converted_content}))
            else:
                clone = message.copy()
                clone.content = converted_content
                converted_messages.append(clone)
        return converted_messages if changed else messages

    async def awrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], Awaitable[ModelResponse[ResponseT]]],
    ) -> ModelResponse[ResponseT]:
        messages = await self._convert_messages(request.messages)
        if messages is not request.messages:
            request = request.override(messages=messages)
        return await handler(request)
