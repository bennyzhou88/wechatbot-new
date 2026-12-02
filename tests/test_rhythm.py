# -*- coding: utf-8 -*-
"""个人微信拟人节奏档位：config.py 的 WECHAT_RHYTHM → wechatauto.rhythm。"""
import sys
import types

import wxbot
from wechatauto import rhythm


def _config(monkeypatch, **attrs):
    mod = types.ModuleType('config')
    for k, v in attrs.items():
        setattr(mod, k, v)
    monkeypatch.setitem(sys.modules, 'config', mod)


def test_balanced_profile_registered_and_between_fast_and_natural():
    b, f, n = rhythm.PROFILES['balanced'], rhythm.PROFILES['fast'], rhythm.PROFILES['natural']
    assert f.steps[1] < b.steps[0]                 # 鼠标比 fast 平滑得多
    assert f.gap[0] < b.gap[0] < n.gap[0]          # 连发间隔介于两者之间
    assert b.burst >= 11                           # 一次转发 9 张图 + 文字 + 应答不触发冷却
    assert b.nap[0] >= 1.0                         # 只把等待加长，不缩短（不影响渲染稳定）


def test_configured_rhythm(monkeypatch):
    _config(monkeypatch, WECHAT_RHYTHM='Calm')
    assert wxbot.configured_rhythm() == 'calm'
    _config(monkeypatch, WECHAT_RHYTHM='乱写的')
    assert wxbot.configured_rhythm() == 'balanced'
    _config(monkeypatch)
    assert wxbot.configured_rhythm() == 'balanced'


def test_random_click_point_never_center_every_time():
    old = rhythm.profile()
    try:
        rhythm.set_profile('balanced')
        pts = {rhythm.point((100, 200, 300, 260)) for _ in range(100)}
        assert len(pts) > 30
        assert all(100 < x < 300 and 200 < y < 260 for x, y in pts)
    finally:
        rhythm.set_profile(old.name)
