# -*- coding: utf-8 -*-
"""
core/engines/__init__.py —— 3D 渲染引擎策略注册表与工厂入口
"""

from typing import Dict, Optional

from config.settings import settings
from .base import RenderEngineAdapter
from .ue5 import UE5EngineAdapter
from .webgl import WebGLEngineAdapter

ENGINE_REGISTRY: Dict[str, RenderEngineAdapter] = {
    "ue5": UE5EngineAdapter(),
    "webgl": WebGLEngineAdapter(),
}


def get_engine_adapter(engine_type: Optional[str] = None) -> RenderEngineAdapter:
    """根据引擎类型代号获取对应的渲染引擎适配器 (默认回退 UE5)"""
    key = (engine_type or "ue5").strip().lower()
    return ENGINE_REGISTRY.get(key) or ENGINE_REGISTRY["ue5"]


def get_engine_adapter_for_app(app_name: Optional[str] = None) -> RenderEngineAdapter:
    """根据矿山应用代号解析其配置的 3D 渲染引擎适配器"""
    target_app = app_name or getattr(settings, "active_app", "zhaiwan")
    if hasattr(settings, "get_app_engine_type"):
        engine_type = settings.get_app_engine_type(target_app)
    else:
        engine_type = getattr(settings, "engine_type", "ue5")
    return get_engine_adapter(engine_type)


__all__ = [
    "RenderEngineAdapter",
    "UE5EngineAdapter",
    "WebGLEngineAdapter",
    "ENGINE_REGISTRY",
    "get_engine_adapter",
    "get_engine_adapter_for_app",
]
