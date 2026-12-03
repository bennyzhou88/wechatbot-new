# -*- coding: utf-8 -*-
"""回复节奏：回复前随机等一会儿，按字数再加一点"打字时间"，上限封顶。"""
import random
import re
import time

from . import settings


def remove_banned_emojis(text):
    """去掉禁用表情（BANNED_EMOJIS），机器人发出的每条文字都要过一遍。

    默认禁用微信的「微笑」：微信里显示成黄色笑脸，领导说会显得嘲讽客户。
    同一个表情在微信里有几种写法：[微笑]、旧代码 /::)、系统表情 🙂。
    """
    text = str(text or '')
    for e in settings.get_list('BANNED_EMOJIS'):
        if e:
            text = text.replace(e, '')
    text = re.sub(r'[ \t]{2,}', ' ', text)
    return text.strip()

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


def relay_delay(rng=random):
    """同事的答复转给客户前等多久：同事是真人、已经花时间打过字，只随机停一下
    （RELAY_DELAY_MIN/MAX_SECONDS，默认 1~3 秒），不再加打字时间。"""
    lo = max(0.0, settings.get_float('RELAY_DELAY_MIN_SECONDS'))
    hi = max(lo, settings.get_float('RELAY_DELAY_MAX_SECONDS'))
    return rng.uniform(lo, hi)
