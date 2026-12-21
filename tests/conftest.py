from __future__ import annotations

import importlib.util
import logging
import sys
import types
from pathlib import Path

if importlib.util.find_spec("astrbot") is None:
    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    event = types.ModuleType("astrbot.api.event")
    star = types.ModuleType("astrbot.api.star")

    class FakeChain:
        def __init__(self):
            self.parts: list[str] = []

        def message(self, text: str):
            self.parts.append(text)
            return self

    class FakeStar:
        def __init__(self, context, config=None):
            self.context = context
            self.config = config

    class FakeStarTools:
        @staticmethod
        def get_data_dir(plugin_name):
            return Path.cwd() / plugin_name

    def identity_decorator(*args, **kwargs):
        return lambda function: function

    api.AstrBotConfig = dict
    api.logger = logging.getLogger("astrbot-test")
    event.AstrMessageEvent = object
    event.MessageChain = FakeChain
    event.filter = types.SimpleNamespace(
        command=identity_decorator,
        on_llm_response=identity_decorator,
        on_decorating_result=identity_decorator,
    )
    star.Context = object
    star.Star = FakeStar
    star.StarTools = FakeStarTools
    astrbot.api = api
    api.event = event
    api.star = star
    sys.modules.update(
        {
            "astrbot": astrbot,
            "astrbot.api": api,
            "astrbot.api.event": event,
            "astrbot.api.star": star,
        }
    )
