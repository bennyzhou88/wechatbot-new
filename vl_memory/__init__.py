# -*- coding: utf-8 -*-
"""陪聊的检索式记忆（v2026.12.4.10 合并进来，2026-12-04 用户要求）。

来自 Virtual Life（https://github.com/fanyuantaier/virtual-life ，MIT 协议，见同目录 LICENSE），
只取了记忆库 memory/store.py 和遗忘曲线 memory/forgetting.py（上游提交 16596b8）：
* forgetting.py 原样；
* store.py 改了：不再 import virtual-life 自己的 config（会和微信小秘的 config.py 撞名），
  文本向量（embedding）由调用方传进来；去掉了只给虚拟人生用的「反思」和改代理环境变量的代码。
"""
from .store import MemoryStore  # noqa: F401
