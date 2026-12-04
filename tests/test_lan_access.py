# -*- coding: utf-8 -*-
"""配置页给别的电脑访问：只有开了合格的登录密码才放行，别的电脑要先登录，密码错多了锁住。"""
import logging
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
logging.disable(logging.CRITICAL)
ce = None


@pytest.fixture(autouse=True)
def _ce():
    global ce
    if ce is None:
        ce = pytest.importorskip('config_editor')     # 收集阶段不导入：它会干扰别的测试的输出捕获
    return ce

REMOTE = {'REMOTE_ADDR': '192.168.1.50'}
LOCAL = {'REMOTE_ADDR': '127.0.0.1'}


@pytest.fixture
def cfg(monkeypatch):
    c = {'ENABLE_LOGIN_PASSWORD': True, 'LOGIN_PASSWORD': 'Miao-2026!'}
    monkeypatch.setattr(ce, 'parse_config', lambda: c)
    ce._LOGIN_FAILS.clear()
    return c


def test_password_rules():
    assert ce.lan_password_problem({'ENABLE_LOGIN_PASSWORD': False, 'LOGIN_PASSWORD': 'Miao-2026!'})
    assert ce.lan_password_problem({'ENABLE_LOGIN_PASSWORD': True, 'LOGIN_PASSWORD': '123456'})
    assert ce.lan_password_problem({'ENABLE_LOGIN_PASSWORD': True, 'LOGIN_PASSWORD': 'abc1234'})
    assert ce.lan_password_problem({'ENABLE_LOGIN_PASSWORD': True, 'LOGIN_PASSWORD': 'Miao-2026!'}) == ''


def test_remote_blocked_without_good_password(cfg):
    cfg['LOGIN_PASSWORD'] = '123456'
    c = ce.app.test_client()
    r = c.get('/bot_status', environ_base=REMOTE)
    assert r.status_code == 403
    r = c.post('/api/log', json={'x': 1}, environ_base=REMOTE)
    assert r.status_code == 403


def test_remote_needs_login_local_unaffected(cfg):
    c = ce.app.test_client()
    assert c.get('/', environ_base=REMOTE, headers={'Accept': 'text/html'}).status_code == 302
    assert c.post('/api/log', json={}, environ_base=REMOTE).status_code == 401
    assert c.get('/model_providers', environ_base=REMOTE).status_code in (302, 401)
    r = c.post('/login', data={'password': 'Miao-2026!'}, environ_base=REMOTE)
    assert r.status_code == 302 and c.get('/bot_status', environ_base=REMOTE).status_code != 401
    # 本机：照旧（这里开着密码，所以 login_required 的页面要登录，但不会被 403/401 挡）
    c2 = ce.app.test_client()
    assert c2.get('/login', environ_base=LOCAL).status_code == 200


def test_login_lockout(cfg):
    c = ce.app.test_client()
    for _ in range(5):
        c.post('/login', data={'password': 'wrong'}, environ_base=REMOTE)
    r = c.post('/login', data={'password': 'Miao-2026!'}, environ_base=REMOTE)
    assert '分钟后再试' in r.get_data(as_text=True)
