# -*- coding: utf-8 -*-
"""语音转文字要等一会（2026-12-03 用户要求）：微信「语音自动转文字」要几秒才出结果，
收到语音马上去读常常是空的。这里每秒看一次，转好就返回，最多等 VOICE_TRANSCRIPT_WAIT_SECONDS（30）秒。
"""
import time

from . import settings


def wait_transcript(msg, timeout=None, sleep=time.sleep, clock=time.monotonic):
    """等微信把这条语音转成文字。返回文字；等到上限还没有返回 ''。"""
    if timeout is None:
        timeout = settings.get_float('VOICE_TRANSCRIPT_WAIT_SECONDS')
    end = clock() + max(0.0, float(timeout))
    while True:
        try:
            text = (msg.voice_text() or '').strip()
        except Exception:
            text = ''
        if text:
            return text
        if clock() >= end:
            return ''
        sleep(1)


def voice_line(text):
    return f'[语音] {text}' if text else '[语音，没有转出文字，请到电脑微信里听]'
