# -*- coding: utf-8 -*-
"""回复节奏：回复前随机等一会儿，按字数再加一点"打字时间"，上限封顶。"""
import random
import time

from . import settings

# 打字时间每字 0.15~0.3 秒，最多再加 8 秒，避免长消息等太久
_PER_CHAR = (0.15, 0.3)
_TYPING_CAP = 8.0


def reply_delay(text='', rng=random):
    lo = max(0.0, settings.get_float('REPLY_DELAY_MIN_SECONDS'))
    hi = max(lo, settings.get_float('REPLY_DELAY_MAX_SECONDS'))
    think = rng.uniform(lo, hi)
    typing = min(_TYPING_CAP, len(text or '') * rng.uniform(*_PER_CHAR))
    return think + typing


def sleep_before_reply(text='', sleeper=time.sleep):
    d = reply_delay(text)
    sleeper(d)
    return d
