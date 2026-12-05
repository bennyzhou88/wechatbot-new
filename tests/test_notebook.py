# -*- coding: utf-8 -*-
"""同事的记事本：口令记/查/删、专家答复里的【记下】、每次任务自动带上、全公司一本。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from assistant import notebook, settings  # noqa: E402


class Msgr:
    def __init__(self):
        self.sent = []

    def send_text(self, who, text, at=None):
        self.sent.append((who, text))
        return True

    def send_file(self, who, path):
        self.sent.append((who, 'FILE ' + os.path.basename(path)))
        return True


def _desk(tmp_path, monkeypatch, answers):
    from assistant import colleague, workbuddy
    settings.configure(overrides={'ASSISTANT_WORK_DIR': str(tmp_path / 'ws'), 'WORKBUDDY_ENABLE': True,
                                  'COLLEAGUE_ACK_AFTER_SECONDS': 0})
    prompts = []

    def run(prompt, d, **kw):
        prompts.append(prompt)
        a = answers.pop(0)
        files = []
        if isinstance(a, tuple):                       # 专家顺手改了记事本：不当成品发出去
            a, fname = a
            files = [os.path.join(d, fname)]
        return {'text': a, 'files': files, 'expert': ''}
    monkeypatch.setattr(workbuddy, 'run_task', run)
    m = Msgr()
    return colleague.ColleagueDesk(m, state_path=str(tmp_path / 'st.json')), m, prompts


def test_commands_add_list_delete(tmp_path, monkeypatch):
    desk, m, prompts = _desk(tmp_path, monkeypatch, [])
    desk.handle('benny', ['[2026-12-05 Saturday 18:00:00] 记住：张三的快递只发顺丰'])
    assert m.sent[-1] == ('benny', '好，记下了（你的记事本第 1 条）')
    desk.handle('benny', ['帮我记一下 李四每周二要发票'])
    desk.handle('benny', ['记住：张三的快递只发顺丰'])             # 重复的不再记
    assert m.sent[-1][1].endswith('第 1 条）')
    desk.handle('benny', ['记到公司：周日不发货'])
    assert m.sent[-1] == ('benny', '好，记下了（公司记事本第 1 条）')
    desk.handle('benny', ['记事本'])
    t = m.sent[-1][1]
    assert '1. 张三的快递只发顺丰' in t and '2. 李四每周二要发票' in t and '公司记事本还有 1 条' in t
    desk.handle('benny', ['忘掉第 1 条'])
    assert '第 1 条删掉了：张三的快递只发顺丰' in m.sent[-1][1]
    desk.handle('benny', ['公司记事本'])
    assert '周日不发货' in m.sent[-1][1] and '（benny记）' not in m.sent[-1][1]
    own = os.path.join(desk.work_dir('benny'), notebook.NAME)
    assert [t for _, t in notebook.entries(own)][0].endswith('李四每周二要发票')
    shared = os.path.join(desk.work_dir('全公司'), notebook.NAME)
    assert notebook.entries(shared)[0][1].endswith('周日不发货（benny记）')
    assert prompts == []                               # 这些都不用问专家


def test_expert_notes_and_recall(tmp_path, monkeypatch):
    desk, m, prompts = _desk(tmp_path, monkeypatch, [
        '好的，王五的地址我存着了\n【记下】王五的收货地址：悉尼 1 号街\n【记到公司】雅培奶粉一次最多发 6 罐',
        ('王五是悉尼 1 号街', notebook.NAME),
        '【记下】赵六不要发票', '好\n【记下】钱七的单号 SF123'])
    desk.handle('benny', ['王五的地址是悉尼 1 号街，以后发货用这个'])
    assert m.sent[-1] == ('benny', '好的，王五的地址我存着了')        # 【记下】那几行不发出去
    assert '【记事本】\n' not in prompts[0] and '【记下】' in prompts[0] and '「【记到公司】' in prompts[0]
    desk.handle('benny', ['王五地址是啥'])
    assert '王五的收货地址：悉尼 1 号街' in prompts[1] and '【记事本】\n' in prompts[1] and '【公司记事本】\n' in prompts[1]
    assert '雅培奶粉一次最多发 6 罐' in prompts[1]
    assert m.sent[-1] == ('benny', '王五是悉尼 1 号街')                # 记事本文件不当成品发
    desk.handle('benny', ['赵六说不要发票'])
    assert m.sent[-1] == ('benny', '好，记下了')                      # 只记不说话
    # 「记住上面这个」要看上下文：交给专家，不直接记
    desk.handle('benny', ['记住上面这个'])
    assert len(prompts) == 4 and m.sent[-1] == ('benny', '好')
    own = os.path.join(desk.work_dir('benny'), notebook.NAME)
    assert [notebook._content(t) for _, t in notebook.entries(own)] == [
        '王五的收货地址：悉尼 1 号街', '赵六不要发票', '钱七的单号 SF123']


def test_group_shared_book_and_long_book(tmp_path, monkeypatch):
    from assistant.group_at import SHARED
    desk, m, prompts = _desk(tmp_path, monkeypatch, ['好的', '好的'])
    settings._overrides['COLLEAGUE_NOTEBOOK_INLINE_CHARS'] = 500
    # 群里 @ 机器人的话记在全公司那本，谁记的也写上
    from assistant.group_at import GroupReply
    desk.handle(SHARED, ['记住：喵249 群的 Ada 只要周五送'], reply=GroupReply(m, '员工群', 'Heidi'), speaker='Heidi')
    assert m.sent[-1][1].endswith('公司记事本第 1 条）')
    shared = os.path.join(desk.work_dir(SHARED), notebook.NAME)
    assert notebook.entries(shared)[0][1].endswith('（Heidi记）')
    for i in range(40):
        notebook.add(shared, f'第 {i} 件很长很长很长很长很长很长很长的事')
    desk.handle('benny', ['今天发什么'])
    p = prompts[-1]
    assert '第 39 件' in p and '第 0 件' not in p and '全部在「公司记事本.md」里' in p
    assert os.path.exists(os.path.join(desk.work_dir('benny'), notebook.SHARED_COPY))
    # 群里交给专家：只有一本（公司），提示里没有「记到公司」
    desk.handle(SHARED, ['今天发什么'], reply=GroupReply(m, '员工群', 'Heidi'), speaker='Heidi')
    assert '「【记到公司】' not in prompts[-1] and '【记事本】\n' not in prompts[-1] and '【公司记事本】\n' in prompts[-1]


def test_command_parsing():
    c = notebook.command
    assert c('记住：A') is None                       # 太短
    assert c('记住上面这个') is None and c('帮我记一下这张图') is None
    assert c('记一下 客户 Ada 怕冷') == ('add', False, '客户 Ada 怕冷')
    assert c('删掉记事本第3条') == ('del', False, 3) and c('忘掉公司第 2 条') == ('del', True, 2)
    assert c('删掉 3') is None                         # 不带「记事」不认（免得和「删掉定时」混）
    assert c('帮我把订单记到表格里') is None
    assert notebook.take_notes('好\n[记下] x 的事\n【记到公司】：y 的事') == ('好', [(False, 'x 的事'), (True, 'y 的事')])


def test_config_page_notebook_route(tmp_path, monkeypatch):
    """配置页记事本：列出公司本 + 同事的本，能加、改、删；别的文件夹不让碰。"""
    import config_editor as c
    monkeypatch.setattr(c, 'parse_config', lambda: {'ASSISTANT_WORK_DIR': str(tmp_path / 'ws'),
                                                     'WORK_COLLEAGUE_LIST': ['benny'], 'ENABLE_LOGIN_PASSWORD': False})
    cl = c.app.test_client()
    with cl.session_transaction() as s:
        s['logged_in'] = True
    r = cl.get('/colleague_notebook').get_json()
    assert [b['key'] for b in r['books']] == ['全公司', 'benny'] and r['items'] == []
    r = cl.post('/colleague_notebook', json={'book': 'benny', 'action': 'add', 'text': '王五只走 EMS'}).get_json()
    assert r['items'][0]['text'] == '王五只走 EMS' and r['books'][1]['count'] == 1
    r = cl.post('/colleague_notebook', json={'book': 'benny', 'action': 'edit', 'n': 1, 'text': '王五只走顺丰'}).get_json()
    assert r['items'][0]['text'] == '王五只走顺丰' and r['items'][0]['time']
    r = cl.post('/colleague_notebook', json={'book': 'benny', 'action': 'delete', 'n': 1}).get_json()
    assert r['items'] == []
    assert cl.post('/colleague_notebook', json={'book': '..', 'action': 'add', 'text': 'x'}).status_code == 404
    assert cl.post('/colleague_notebook', json={'book': 'benny', 'action': 'delete', 'n': 9}).status_code == 404