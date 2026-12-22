from __future__ import annotations

from typing import Any

from .link_guard import neutralize_links


def _sanitize_items(items: Any, seen: set[int]) -> int:
    identity = id(items)
    if identity in seen:
        return 0
    seen.add(identity)

    if hasattr(items, "chain"):
        return _sanitize_items(items.chain, seen)
    if not isinstance(items, (list, tuple)):
        return 0

    changed = 0
    for component in items:
        if isinstance(component, dict):
            if component.get("type") == "Plain":
                data = component.get("data")
                if isinstance(data, dict) and isinstance(data.get("text"), str):
                    safe = neutralize_links(data["text"])
                    changed += safe != data["text"]
                    data["text"] = safe
            changed += _sanitize_items(component.get("content"), seen)
            changed += _sanitize_items(component.get("chain"), seen)
            continue

        if getattr(component, "type", None) == "Plain":
            text = getattr(component, "text", None)
            if isinstance(text, str):
                safe = neutralize_links(text)
                changed += safe != text
                component.text = safe

        for attribute in ("chain", "content", "nodes"):
            nested = getattr(component, attribute, None)
            if isinstance(nested, str) and attribute == "content":
                safe = neutralize_links(nested)
                changed += safe != nested
                component.content = safe
            elif nested is not None:
                changed += _sanitize_items(nested, seen)
    return changed


def sanitize_chain(chain: Any) -> int:
    """原地净化 AstrBot 消息链中的纯文本，返回改写的文本段数量。"""
    return _sanitize_items(chain, set())


def sanitize_llm_response(response: Any) -> int:
    """净化 LLM 响应文本及消息链，以覆盖流式结果装饰阶段之外的路径。"""
    changed = 0
    text = getattr(response, "completion_text", None)
    if isinstance(text, str):
        safe = neutralize_links(text)
        changed += safe != text
        response.completion_text = safe
    changed += sanitize_chain(getattr(response, "result_chain", None))
    return changed
