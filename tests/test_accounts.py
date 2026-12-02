# -*- coding: utf-8 -*-
"""多开个人微信：认号、选号、跨程序界面锁、第二套程序的复制规则。"""
import os
import subprocess
import sys
import textwrap

import pytest

import program_copy as PC
import wechat_accounts as WA
from drivers.base import ui_operation


def A(account, nickname, pid=1):
    return WA.Account(pid=pid, hwnd=pid * 10, account=account, db_root=r'C:\x\xwechat_files',
                      rect=(0, 0, 900, 640), wxid=WA.wxid_of(account), nickname=nickname)


def test_account_from_open_files():
    paths = [r'C:\Windows\System32\a.dll',
             r'C:\Users\u\xwechat_files\bennyzhou88_c39b\db_storage\message\message_0.db',
             r'C:\Users\u\xwechat_files\bennyzhou88_c39b\db_storage\contact\contact.db']
    assert WA.accounts_from_open_files(paths) == {(r'C:\Users\u\xwechat_files', 'bennyzhou88_c39b')}
    assert WA.wxid_of('bennyzhou88_c39b') == 'bennyzhou88'
    assert WA.wxid_of('wxid_abc123def_9f1e') == 'wxid_abc123def'


def test_choose_account():
    a, b = A('bennyzhou88_c39b', 'benny', 1), A('wxid_kefu01_a1b2', '客服小美', 2)
    assert WA.choose([a], '') == (a, '')                       # 只开一个：不填也行
    acc, err = WA.choose([a, b], '')                           # 开两个没填：拒绝并列出两个号
    assert acc is None and 'benny' in err and '客服小美' in err
    assert WA.choose([a, b], '客服小美')[0] is b               # 昵称
    assert WA.choose([a, b], 'bennyzhou88')[0] is a            # wxid
    assert WA.choose([a, b], 'wxid_kefu01_a1b2')[0] is b       # 账号目录名
    assert WA.choose([a, b], ' 客服 小美 ')[0] is b             # 多余空格
    acc, err = WA.choose([a, b], '别的号')
    assert acc is None and '没有在运行' in err
    c = A('wxid_other_ffff', 'benny', 3)                       # 昵称重名
    acc, err = WA.choose([a, c], 'benny')
    assert acc is None and 'wxid' in err
    assert WA.choose([], 'benny')[0] is None


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows 命名互斥量')
def test_ui_lock_is_shared_between_programs(tmp_path):
    """另一个程序拿着界面锁时，这边要排队（超时报错），不会同时操作鼠标。"""
    ready = tmp_path / 'ready'
    code = textwrap.dedent(f'''
        import sys, time
        sys.path.insert(0, {os.getcwd()!r})
        from drivers.base import ui_operation
        with ui_operation('另一套程序'):
            open({str(ready)!r}, 'w').close()
            time.sleep(2)
    ''')
    p = subprocess.Popen([sys.executable, '-c', code])
    try:
        for _ in range(100):
            if ready.exists():
                break
            import time
            time.sleep(0.05)
        assert ready.exists()
        with pytest.raises(TimeoutError):
            with ui_operation('这边', timeout=0.3):
                pass
    finally:
        p.wait(10)
    with ui_operation('这边', timeout=5):      # 对方放开后就能拿到
        pass


def _fake_program(root):
    files = {
        'bot.py': 'print(1)', 'version.py': "VERSION = '2026.12.2.11'\n",
        'config.py': "PORT = 5000\nLISTEN_LIST = [['a', 'b']]\nWECHAT_ACCOUNT = 'benny'\n",
        'assistant/group.py': 'x = 1', 'prompts/客服应答.md': '主程序的提示词',
        'workspace/customer_state.json': '{"secret": 1}', 'Memory_Temp/log.txt': '聊天记录',
        '.bot_instance.lock': '', 'bot.py.sync-conflict-1.py': '',
        '__pycache__/x.pyc': '', 'AGENTS.md': '',
    }
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding='utf-8')


def test_make_copy_then_update(tmp_path):
    src, dst = tmp_path / 'wechatbot-work', tmp_path / 'wechatbot-work-2'
    _fake_program(src)
    r = PC.make_or_update(str(src), str(dst))
    assert r['creating'] and r['port'] == 5001
    cfg = (dst / 'config.py').read_text(encoding='utf-8')
    assert 'PORT = 5001' in cfg and "WECHAT_ACCOUNT = ''" in cfg and 'LISTEN_LIST' in cfg
    assert (dst / 'assistant/group.py').exists() and (dst / 'prompts/客服应答.md').exists()
    assert (dst / 'workspace').is_dir() and not (dst / 'workspace/customer_state.json').exists()
    assert not (dst / 'Memory_Temp/log.txt').exists()
    for junk in ('.bot_instance.lock', 'bot.py.sync-conflict-1.py', '__pycache__', 'AGENTS.md'):
        assert not (dst / junk).exists()
    assert PC.outdated_notice(str(dst)) == ''

    # 副本自己改了配置和提示词；主程序更新了代码和提示词
    (dst / 'config.py').write_text("PORT = 5001\nWECHAT_ACCOUNT = 'kefu'\n", encoding='utf-8')
    (dst / 'prompts/客服应答.md').write_text('副本自己的提示词', encoding='utf-8')
    (src / 'assistant/group.py').write_text('x = 2', encoding='utf-8')
    (src / 'prompts/客服应答.md').write_text('主程序新提示词', encoding='utf-8')
    (src / 'version.py').write_text("VERSION = '2026.12.2.12'\n", encoding='utf-8')
    assert '2026.12.2.12' in PC.outdated_notice(str(dst))
    r = PC.make_or_update(str(src), str(dst))
    assert not r['creating'] and r['port'] == 5001
    assert (dst / 'assistant/group.py').read_text(encoding='utf-8') == 'x = 2'
    assert (dst / 'config.py').read_text(encoding='utf-8') == "PORT = 5001\nWECHAT_ACCOUNT = 'kefu'\n"
    assert (dst / 'prompts/客服应答.md').read_text(encoding='utf-8') == '副本自己的提示词'
    assert PC.outdated_notice(str(dst)) == ''


def test_make_copy_refuses_same_folder(tmp_path):
    _fake_program(tmp_path)
    with pytest.raises(ValueError):
        PC.make_or_update(str(tmp_path), str(tmp_path))


def test_set_config_value():
    t = "A = 1\nPORT = '5000'\n"
    assert PC.set_config_value(t, 'PORT', '5001') == "A = 1\nPORT = 5001\n"
    assert PC.set_config_value(t, 'WECHAT_ACCOUNT', "''").endswith("WECHAT_ACCOUNT = ''\n")
    assert PC.read_port("PORT = '5003'") == 5003


class FakePeopleDB:
    def get_groups(self):
        return [
            {'username': '1@chatroom', 'name': '喵888钻石客户群', 'members': [
                {'username': 'me', 'nick_name': 'benny', 'remark': ''},
                {'username': 'wxid_h', 'nick_name': '悉尼:喵喵生活管家', 'remark': 'Heidi 2'},
                {'username': '259@openim', 'nick_name': '客服一号', 'remark': ''},
                {'username': 'wxid_c', 'nick_name': 'A0喵喵代发', 'remark': ''}]},
            {'username': '2@chatroom', 'name': '布里斯班采购群', 'members': [
                {'username': 'wxid_x', 'nick_name': '路人', 'remark': ''}]},
        ]

    def search_contact(self, kw):
        return [{'username': 'wxid_h', 'nick_name': '悉尼:喵喵生活管家', 'remark': 'Heidi 2'},
                {'username': '3@chatroom', 'nick_name': 'Heidi群', 'remark': ''},
                {'username': '259@openim', 'nick_name': '客服一号', 'remark': ''}]


def test_prefix_group_members_uses_remark_and_skips_self():
    out = WA.prefix_group_members(FakePeopleDB(), ['喵'], self_wxid='me')
    assert [g['group'] for g in out] == ['喵888钻石客户群']
    names = [p['name'] for p in out[0]['members']]
    assert names[0] == '客服一号'                      # 企业微信的排前面
    assert 'Heidi 2' in names and '悉尼:喵喵生活管家' not in names   # 有备注用备注（机器人看到的名字）
    assert 'benny' not in names                      # 不含自己
    assert out[0]['members'][0]['wecom'] is True
    assert WA.prefix_group_members(FakePeopleDB(), [], 'me') == []


def test_search_people_skips_groups():
    out = WA.search_people(FakePeopleDB(), 'Heidi')
    assert [c['name'] for c in out] == ['Heidi 2', '客服一号']
    assert out[0]['nick'] == '悉尼:喵喵生活管家' and out[1]['wecom'] is True
    assert WA.search_people(FakePeopleDB(), '  ') == []
