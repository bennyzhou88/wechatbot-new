# -*- coding: utf-8 -*-
"""工作助理框架的单元测试：不需要微信、不需要真模型（全部用假的）。

运行：python -m pytest tests/test_assistant.py -q
"""
import json
import os
import sys
import types

import pytest
from openpyxl import Workbook, load_workbook

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from assistant import roles, settings  # noqa: E402
from assistant.customer import CustomerDesk  # noqa: E402
from assistant.discovery import SessionWatcher  # noqa: E402


# ------------------------------------------------------------------ 公共假对象
class FakeMessenger:
    def __init__(self):
        self.sent = []      # (who, kind, payload)
        self.histories = {}

    def send_text(self, who, text):
        self.sent.append((who, 'text', text))
        return True

    def send_file(self, who, path):
        self.sent.append((who, 'file', path))
        return True

    def history(self, who, limit=50):
        return self.histories.get(who, '')


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture(autouse=True)
def _cfg(tmp_path):
    settings.configure(overrides={
        'ASSISTANT_ENABLE': True,
        'LEADER_LIST': ['王总'],
        'OWNER_NOTIFY_TARGET': '文件传输助手',
        'ASSISTANT_WORK_DIR': str(tmp_path / 'ws'),
        'REPLY_DELAY_MIN_SECONDS': 3,
        'REPLY_DELAY_MAX_SECONDS': 10,
    })
    yield
    settings.configure()


# ------------------------------------------------------------------ 身份
def test_roles():
    rb = roles.RoleBook()
    rb.add_customer('客户A')
    assert rb.role_of('王总') == roles.LEADER
    assert rb.role_of('客户A') == roles.CUSTOMER
    assert rb.role_of('客户A', is_group=True) == roles.OTHER
    assert rb.role_of('路人') == roles.OTHER
    settings.configure(overrides={'ASSISTANT_ENABLE': False, 'LEADER_LIST': ['王总']})
    assert rb.role_of('王总') == roles.OTHER     # 总开关关闭 → 一律走原逻辑


def test_system_sessions():
    assert roles.is_system_session('12345@chatroom')
    assert roles.is_system_session('gh_abcdef')
    assert roles.is_system_session('filehelper')
    assert not roles.is_system_session('wxid_abc')


# ------------------------------------------------------------------ 回复节奏
def test_reply_delay_bounds():
    from assistant import humanize
    import random
    rng = random.Random(1)
    for text in ('', '在的', 'x' * 500):
        d = humanize.reply_delay(text, rng=rng)
        assert 3 <= d <= 10 + 8      # 思考 3~10 秒 + 打字最多 8 秒


# ------------------------------------------------------------------ 客服前台
def _desk(tmp_path, clock):
    m = FakeMessenger()
    desk = CustomerDesk(m, clock=clock, sleeper=lambda s: None,
                        state_path=str(tmp_path / 'state.json'))
    return m, desk


def test_customer_ack_once_then_notify(tmp_path):
    clock = Clock()
    m, desk = _desk(tmp_path, clock)
    acts = desk.handle('客户A', ['[2026-12-01 Tuesday 10:00:00] 你好', '[2026-12-01 Tuesday 10:00:03] 在吗'])
    assert acts == ['ack', 'notify']
    assert m.sent[0][0] == '客户A' and m.sent[0][2] in settings.DEFAULTS['CUSTOMER_ACK_MESSAGES']
    assert m.sent[1][0] == '文件传输助手' and '你好\n在吗' in m.sent[1][2]
    # 冷却期内再来消息：不重复"请稍等"，但仍通知真人
    clock.t += 60
    assert desk.handle('客户A', ['还有个问题']) == ['notify']
    # 冷却期过了再应答
    clock.t += 31 * 60
    assert desk.handle('客户A', ['在吗'])[0] == 'ack'


def test_customer_new_friend_greeting_only_once(tmp_path):
    clock = Clock()
    m, desk = _desk(tmp_path, clock)
    assert desk.handle('新客户', ['我是李四'], is_new_friend=True) == ['greet', 'notify']
    assert '很高兴认识您' in m.sent[0][2]
    clock.t += 3600
    assert desk.handle('新客户', ['在吗'], is_new_friend=True)[0] == 'ack'


def test_customer_bot_silent_when_human_replies(tmp_path):
    clock = Clock()
    m, desk = _desk(tmp_path, clock)
    desk.handle('客户A', ['你好'])
    bot_ack = m.sent[0][2]
    # 机器人自己发的"请稍等"回流：不算真人
    assert desk.on_self_message('客户A', bot_ack) is False
    # 真人回了具体内容
    assert desk.on_self_message('客户A', '这款现在有货，198 一件') is True
    clock.t += 31 * 60   # 应答冷却已过，但真人刚聊过（30 分钟内算活跃）……
    clock.t -= 2 * 60
    assert desk.handle('客户A', ['好的，那我要两件']) == ['skip_ack:human_active', 'notify']


def test_customer_state_persists(tmp_path):
    clock = Clock()
    _m, desk = _desk(tmp_path, clock)
    desk.handle('新客户', ['hi'], is_new_friend=True)
    _m2, desk2 = _desk(tmp_path, clock)    # 模拟重启
    clock.t += 3600
    assert desk2.handle('新客户', ['hi'], is_new_friend=True)[0] == 'ack'


# ------------------------------------------------------------------ 新会话发现
def test_session_watcher_baseline_then_new():
    rows = [{'username': 'wxid_old', 'last_timestamp': 1},
            {'username': 'g@chatroom', 'last_timestamp': 1}]
    events = []
    w = SessionWatcher(lambda: rows, lambda u: {'wxid_old': '老客户', 'wxid_new': '新客户'}.get(u, u),
                       lambda u, n, new: events.append((u, n, new)),
                       is_listened=lambda n: n == '已监听')
    assert w.scan() == []                       # 第一次只记基线
    rows = [{'username': 'wxid_old', 'last_timestamp': 2},     # 老会话有新消息
            {'username': 'g@chatroom', 'last_timestamp': 2},   # 群：忽略
            {'username': 'wxid_new', 'last_timestamp': 2},     # 新好友
            {'username': 'gh_news', 'last_timestamp': 2}]      # 公众号：忽略
    w.list_sessions = lambda: rows
    w.scan()
    assert sorted(events) == [('wxid_new', '新客户', True), ('wxid_old', '老客户', False)]
    events.clear()
    w.scan()                                    # 没变化 → 不重复触发
    assert events == []


# ------------------------------------------------------------------ Excel 技能
def _ctx(tmp_path):
    from assistant.agent import LeaderAgent, ToolContext
    agent = LeaderAgent(FakeMessenger(), llm_client=None, model='x', skills=[])
    return ToolContext(agent, '王总', 1)


def _excel_tools():
    from assistant.skills import load_skills
    sk = {s.name: s for s in load_skills()}
    return {t['name']: t['handler'] for t in sk['excel_template'].tools}


def _make_template(path):
    wb = Workbook()
    ws = wb.active
    ws['A1'] = '华东区订单汇总'
    for i, h in enumerate(['客户', '品名', '数量', '单价', '金额', '备注'], 1):
        ws.cell(row=3, column=i, value=h)
    ws.cell(row=4, column=3).number_format = '0'
    wb.save(path)


def test_excel_template_roundtrip(tmp_path):
    ctx = _ctx(tmp_path)
    tools = _excel_tools()
    tpl = os.path.join(ctx.work_dir('inbox'), '订单模板.xlsx')
    _make_template(tpl)

    info = json.loads(tools['inspect_excel'](ctx, tpl))
    assert info['header_row'] == 3 and info['headers'][0] == '客户'

    assert '已存为模板「华东订单」' in tools['save_template'](ctx, tpl, '华东订单')
    assert '华东订单' in tools['list_templates'](ctx)

    out = tools['fill_excel'](ctx, '订单汇总_2026-12-01', template='华东订单', rows=[
        {'客户': '张三', '品名': 'A款', '数量': 10, '单价': 5.5, '金额': 55},
        {'客户：': '李四', '品名': 'B款', '数量': 2, '颜色': '红'},   # 冒号容错 + 未知字段
    ])
    assert '写入 2 行' in out and "'颜色'" in out
    path = out.split('已生成 ', 1)[1].split('，', 1)[0]
    ws = load_workbook(path).active
    assert ws['A1'].value == '华东区订单汇总'           # 模板其它内容保留
    assert [ws.cell(row=4, column=c).value for c in range(1, 6)] == ['张三', 'A款', 10, 5.5, 55]
    assert ws.cell(row=5, column=1).value == '李四'


def test_excel_without_template(tmp_path):
    ctx = _ctx(tmp_path)
    out = _excel_tools()['fill_excel'](ctx, '清单', rows=[{'名称': '笔', '数量': 3}])
    path = out.split('已生成 ', 1)[1].split('，', 1)[0]
    ws = load_workbook(path).active
    assert [c.value for c in ws[1]] == ['名称', '数量'] and ws['A2'].value == '笔'


def test_file_access_is_sandboxed(tmp_path):
    ctx = _ctx(tmp_path)
    outside = tmp_path / 'secret.xlsx'
    _make_template(str(outside))
    with pytest.raises(PermissionError):
        ctx.resolve_file(str(outside))
    ctx.allow_file(str(outside))      # 收到的附件会被显式放行
    assert ctx.resolve_file(str(outside))


# ------------------------------------------------------------------ 日程技能
def test_calendar_ics(tmp_path):
    from assistant.skills import load_skills
    sk = {s.name: s for s in load_skills()}['calendar_event']
    create = sk.tools[0]['handler']
    ctx = _ctx(tmp_path)
    out = create(ctx, title='项目周会, 第3期', start='2026-12-03 14:00', location='3楼会议室',
                 attendees=['张三', '李四'], description='过一下订单进度')
    path = out.split('已生成日历文件：', 1)[1].split('\n', 1)[0]
    ics = open(path, encoding='utf-8', newline='').read()
    assert 'DTSTART;TZID=Asia/Shanghai:20261203T140000' in ics
    assert 'DTEND;TZID=Asia/Shanghai:20261203T150000' in ics       # 默认 1 小时
    assert 'SUMMARY:项目周会\\, 第3期' in ics     # 英文逗号要转义
    assert 'TRIGGER:-PT15M' in ics
    lines = ics.split('\r\n')
    assert len(lines) > 10 and all(len(line.encode('utf-8')) <= 75 for line in lines)
    assert '2026-12-03（周四）14:00-15:00' in out and '参与人：张三、李四' in out
    assert '结束时间必须晚于' in create(ctx, title='x', start='2026-12-03 14:00', end='2026-12-03 13:00')


# ------------------------------------------------------------------ 智能体主循环
def _call(cid, name, args):
    return types.SimpleNamespace(id=cid, function=types.SimpleNamespace(
        name=name, arguments=json.dumps(args, ensure_ascii=False)))


class ScriptedLLM:
    """按脚本依次返回：一组 tool_calls，或一段最终文字。记录每次收到的 messages。"""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls.append({**kw, 'messages': list(kw['messages'])})  # 快照：convo 会继续被追加
        step = self.script.pop(0)
        if isinstance(step, str):
            msg = types.SimpleNamespace(content=step, tool_calls=None)
        else:
            msg = types.SimpleNamespace(content='', tool_calls=step)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])


def test_agent_orders_to_excel_flow(tmp_path):
    from assistant.agent import LeaderAgent
    m = FakeMessenger()
    llm = ScriptedLLM([
        [_call('1', 'load_skill', {'name': 'excel_template'})],
        [_call('2', 'fill_excel', {'output_name': '订单汇总', 'columns': ['客户', '数量'],
                                   'rows': [{'客户': '张三', '数量': 3}]})],
        '已整理好，共 1 条订单。',
    ])
    agent = LeaderAgent(m, llm, 'test-model')
    final = agent.handle('王总', ['[合并转发消息]:\n张三: 要3箱'])
    assert final == '已整理好，共 1 条订单。'
    assert m.sent[-1] == ('王总', 'text', '已整理好，共 1 条订单。')
    # 技能说明真的被喂给了模型
    tool_msgs = [x for x in llm.calls[1]['messages'] if x['role'] == 'tool']
    assert '按模板整理 Excel' in tool_msgs[0]['content']
    # 工具表里有内置工具和技能工具
    names = {t['function']['name'] for t in llm.calls[0]['tools']}
    assert {'reply_to_leader', 'fill_excel', 'create_calendar_event', 'load_skill'} <= names
    # 对话记忆写盘
    assert os.listdir(settings.work_dir('agent_sessions'))


def test_agent_no_duplicate_final_when_already_replied(tmp_path):
    from assistant.agent import LeaderAgent
    m = FakeMessenger()
    llm = ScriptedLLM([[_call('1', 'reply_to_leader', {'text': '好的，收到'})], '好的，收到'])
    LeaderAgent(m, llm, 'x').handle('王总', ['辛苦了'])
    assert m.sent == [('王总', 'text', '好的，收到')]


def test_agent_send_to_others_needs_leader_confirmation(tmp_path):
    from assistant.agent import LeaderAgent
    m = FakeMessenger()
    llm = ScriptedLLM([
        # 第一批消息：登记待发，并且试图立刻执行（必须被拒绝）
        [_call('1', 'send_to_contact', {'contact': '张三', 'text': '周四下午2点开会'})],
        [_call('2', 'confirm_and_send', {'pending_id': 1})],
        [_call('3', 'reply_to_leader', {'text': '要发给张三：周四下午2点开会，确认吗？'})],
        '',
        # 第二批消息（领导回复"确认"）：这时才能执行
        [_call('4', 'confirm_and_send', {'pending_id': 1})],
        '已发给张三。',
    ])
    agent = LeaderAgent(m, llm, 'x')
    agent.handle('王总', ['通知张三周四下午2点开会'])
    assert not any(w == '张三' for w, _k, _p in m.sent)
    second_round_tool_results = [x['content'] for x in llm.calls[2]['messages'] if x['role'] == 'tool']
    assert '必须等领导下一条消息确认' in second_round_tool_results[-1]

    agent.handle('王总', ['确认'])
    assert ('张三', 'text', '周四下午2点开会') in m.sent


def test_agent_bad_tool_args_do_not_crash(tmp_path):
    from assistant.agent import LeaderAgent
    m = FakeMessenger()
    bad = types.SimpleNamespace(id='1', function=types.SimpleNamespace(name='fill_excel', arguments='{not json'))
    llm = ScriptedLLM([[bad], [_call('2', 'no_such_tool', {})], '抱歉，没做成。'])
    assert LeaderAgent(m, llm, 'x').handle('王总', ['做个表']) == '抱歉，没做成。'
    results = [x['content'] for x in llm.calls[2]['messages'] if x['role'] == 'tool']
    assert results[0].startswith('参数解析失败') and results[1].startswith('没有这个工具')


def test_agent_step_limit(tmp_path):
    from assistant.agent import LeaderAgent
    settings._overrides['AGENT_MAX_STEPS'] = 2
    m = FakeMessenger()
    llm = ScriptedLLM([[_call(str(i), 'list_templates', {})] for i in range(2)])
    out = LeaderAgent(m, llm, 'x').handle('王总', ['做个表'])
    assert '步骤太多' in out


# ------------------------------------------------------------------ 胶水层（假微信）
class FakeWx:
    def __init__(self):
        self.sent = []
        self.listening = []
        self._db = types.SimpleNamespace(get_sessions=lambda limit=200: [],
                                         get_nickname=lambda u: u)

    def SendMsg(self, msg, who=None):
        self.sent.append((who, msg))

    def SendFiles(self, filepath, who=None):
        self.sent.append((who, filepath))
        return True

    def GetHistoryText(self, who, limit=30, max_chars=4000):
        return who, '[12-01 10:00] %s：你好，想问下价格' % who


def _setup_integration(tmp_path, monkeypatch, cfg_extra=None, llm=None):
    import contextlib
    from assistant import integration, humanize

    monkeypatch.setattr(humanize, 'reply_delay', lambda text='', rng=None: 0)
    cfg = {'ASSISTANT_ENABLE': True, 'LEADER_LIST': ['王总'], 'CUSTOMER_AUTO_DISCOVER': False,
           'ASSISTANT_WORK_DIR': str(tmp_path / 'ws'), 'OWNER_NOTIFY_TARGET': '文件传输助手',
           'CUSTOMER_FORWARD_TARGET': '王总'}
    cfg.update(cfg_extra or {})
    wx = FakeWx()
    user_names = ['老朋友']
    integration.setup(wx, lambda k, d=None: cfg.get(k, settings.DEFAULTS.get(k, d)), user_names,
                      add_listen=lambda n: wx.listening.append(n) or True,
                      sending_guard=contextlib.nullcontext,
                      llm_factory=lambda: (llm or ScriptedLLM([]), 'test-model'))
    return integration, wx, user_names


def _join_new_threads(before):
    import threading
    for t in set(threading.enumerate()) - before:
        t.join(5)


def test_parse_relay():
    from assistant.integration import parse_relay
    assert parse_relay('[2026-12-01 Tuesday 10:00:00] #3 有货，198一件') == (3, '有货，198一件')
    assert parse_relay('＃12：明天发货') == (12, '明天发货')
    assert parse_relay('#3\n第一行\n第二行') == (3, '第一行\n第二行')
    assert parse_relay('[引用<【#7 客户：张三】\n在吗>消息]: 在的，您说') == (7, '在的，您说')
    assert parse_relay('[引用<随便一条 #7 号订单>消息]: 好的') is None   # 引用的不是转发通知
    assert parse_relay('把今天的订单整理一下') is None
    assert parse_relay('3号那单怎么样了') is None


def test_integration_end_to_end(tmp_path, monkeypatch):
    import threading
    llm = ScriptedLLM(['收到，马上整理。'])
    integration, wx, user_names = _setup_integration(tmp_path, monkeypatch, llm=llm)
    assert '王总' in user_names and '王总' in wx.listening

    # 原名单里的人：仍走原逻辑
    assert integration.role_of('老朋友') == roles.OTHER
    assert integration.handle_batch('老朋友', ['hi']) is False
    assert integration.wait_seconds('老朋友', 7) == 7

    # 新好友出现 → 开始监听、打招呼、转给同事（带编号）
    integration._on_new_chat('wxid_x', '新客户', True)
    assert '新客户' in user_names and integration.role_of('新客户') == roles.CUSTOMER
    assert wx.sent[0][0] == '新客户' and '很高兴认识您' in wx.sent[0][1]
    assert wx.sent[1][0] == '王总' and wx.sent[1][1].startswith('【#1 新好友：新客户】')
    assert '回复「#1 内容」' in wx.sent[1][1]
    assert integration.wait_seconds('新客户', 7) == 10

    # 同事的答复：只等 3 秒，转给客户，并回执
    assert integration.wait_seconds('王总', 7, ['#1 有货的']) == 3
    assert integration.wait_seconds('王总', 7, ['#1 有货的', '另外把订单整理下']) == 20
    wx.sent.clear()
    before = set(threading.enumerate())
    assert integration.handle_batch('王总', ['[2026-12-01 Tuesday 10:01:00] #1 有货的，198一件',
                                            '把今天的订单整理一下']) is True
    _join_new_threads(before)
    assert wx.sent[0] == ('新客户', '有货的，198一件')
    assert wx.sent[1] == ('王总', '已转给 新客户（#1）')
    # 剩下的那条交给智能体
    assert ('王总', '收到，马上整理。') in wx.sent
    assert llm.calls[0]['messages'][-1]['content'] == '把今天的订单整理一下'

    # 同事接手后，客户再来消息：机器人不再回"请稍等"，但仍转给同事
    wx.sent.clear()
    integration._S.desk.handle('新客户', ['那我要两件'])
    assert [w for w, _ in wx.sent] == ['王总']
    assert '【#1 客户：新客户】' in wx.sent[0][1] and '回复「#1' not in wx.sent[0][1]

    # 编号不存在：明确告诉同事
    wx.sent.clear()
    before = set(threading.enumerate())
    integration.handle_batch('王总', ['#99 你好'])
    _join_new_threads(before)
    assert wx.sent == [('王总', '找不到客户 #99，请核对编号。')]
    integration._S = None


def test_forward_target_not_leader_only_relays(tmp_path, monkeypatch):
    import threading
    integration, wx, user_names = _setup_integration(
        tmp_path, monkeypatch, {'LEADER_LIST': [], 'CUSTOMER_FORWARD_TARGET': '客服主管'})
    assert '客服主管' in user_names
    assert integration.role_of('客服主管') == integration.RELAYER
    integration._on_new_chat('wxid_y', '客户B', False)
    wx.sent.clear()
    before = set(threading.enumerate())
    integration.handle_batch('客服主管', ['#1 您好，已安排', '今天中午吃啥'])
    _join_new_threads(before)
    assert wx.sent == [('客户B', '您好，已安排'), ('客服主管', '已转给 客户B（#1）')]
    integration._S = None


def test_ticket_ids_are_stable(tmp_path):
    clock = Clock()
    m, desk = _desk(tmp_path, clock)
    assert desk.ticket_for('A') == (1, True)
    assert desk.ticket_for('B') == (2, True)
    _m2, desk2 = _desk(tmp_path, clock)            # 重启后编号不变
    assert desk2.ticket_for('A') == (1, False)
    assert desk2.customer_of(2) == 'B'


def test_parse_config_value_with_comments():
    from assistant.settings import parse_config_value as p
    assert p('True') == (True, True)
    assert p('True   # 总开关') == (True, True)
    assert p("'王总'  # 同事备注") == (True, '王总')
    assert p("['妈妈', '老婆']   # 测试期间不想被回") == (True, ['妈妈', '老婆'])
    assert p("['a#1', 'b']  # 名单") == (True, ['a#1', 'b'])
    assert p("'#3 号'") == (True, '#3 号')
    assert p('10  # 秒') == (True, 10)
    assert p("'没闭合") == (False, None)


def test_switch_duty_colleague_at_runtime(tmp_path, monkeypatch):
    import threading
    cfg = {'CUSTOMER_FORWARD_TARGET': '同事甲', 'LEADER_LIST': []}
    integration, wx, user_names = _setup_integration(tmp_path, monkeypatch, cfg)
    assert '同事甲' in user_names
    integration._on_new_chat('wxid_c', '客户C', False)
    # 配置页里把值班同事换成同事乙（机器人运行中）
    integration.settings._getter = lambda k, d=None: {
        **{'ASSISTANT_ENABLE': True, 'CUSTOMER_AUTO_DISCOVER': False,
           'ASSISTANT_WORK_DIR': str(tmp_path / 'ws'), 'LEADER_LIST': []},
        'CUSTOMER_FORWARD_TARGET': '同事乙',
        'DUTY_COLLEAGUE_OPTIONS': ['同事甲', '同事乙']}.get(k, settings.DEFAULTS.get(k, d))
    wx.sent.clear()
    before = set(threading.enumerate())
    integration.handle_batch('客户C', ['还在吗'])
    _join_new_threads(before)
    assert '同事乙' in user_names and '同事乙' in wx.listening
    assert any(w == '同事乙' and '【#1 客户：客户C】' in t for w, t in wx.sent)
    assert integration.role_of('同事乙') == integration.RELAYER
    # 上一班的同事甲仍能用「#编号」答复，不会落到原来的陪聊逻辑
    assert integration.role_of('同事甲') == integration.RELAYER
    wx.sent.clear()
    before = set(threading.enumerate())
    integration.handle_batch('同事甲', ['#1 稍等我查一下'])
    _join_new_threads(before)
    assert ('客户C', '稍等我查一下') in wx.sent
    integration._S = None
