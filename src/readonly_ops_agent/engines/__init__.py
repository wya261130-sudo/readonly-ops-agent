"""底层可插拔大模型/推理引擎层。"""

from readonly_ops_agent.engines.base import BaseTroubleshootBackend, GuidancePopper, ProgressCallback
from readonly_ops_agent.engines.registry import BackendRegistry

# 提供语义更通用的开源别名
BaseTroubleshootEngine = BaseTroubleshootBackend
EngineRegistry = BackendRegistry

__all__ = [
    "BaseTroubleshootEngine",
    "BaseTroubleshootBackend",
    "EngineRegistry",
    "BackendRegistry",
    "ProgressCallback",
    "GuidancePopper",
]
