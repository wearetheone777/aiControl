"""上游适配：每个池一个模块，接口见 base.py 的约定。"""
from . import badazi, codearts, qoder, trae, workbuddy  # noqa: F401  导入即注册
