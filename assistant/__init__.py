# -*- coding: utf-8 -*-
"""工作助理框架：在原聊天机器人之上加「客服前台」和「领导任务智能体」两条通道。

    微信消息 ──► 身份路由（roles）
                  ├─ customer：客服前台（customer.py）——只做"在的/请稍等"这类
                  │            应答 + 通知真人接手，具体业务不让模型自己答
                  ├─ leader  ：任务智能体（agent.py）——tool calling + 技能库
                  │            （skills/ 下每个子目录一个技能，逐步补充）
                  └─ 其他    ：走原来的聊天逻辑，不受影响

bot.py 只通过 integration.py 里的几个钩子接入，ASSISTANT_ENABLE = False 时
所有钩子都直接放行，行为与原版一致。
"""
