# -*- coding: utf-8 -*-
"""工作助理框架的单元测试：不需要微信、不需要真模型（全部用假的）。

运行：python -m pytest tests/test_assistant.py -q
"""
import json
import os
import sys
import threading
import time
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
def _cfg(tmp_path, monkeypatch):
    # 不读本机真实的 config.py（里面是用户的值班同事、名单等，会让测试结果因人而异）
    monkeypatch.setitem(sys.modules, 'config', types.ModuleType('config'))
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


def test_relay_delay_short(tmp_path):
    """同事的答复转给客户：只停 1~3 秒，不加打字时间（旧 config 里的 REPLY_DELAY_* 不再影响）。"""
    from assistant import humanize
    import random
    rng = random.Random(2)
    assert all(1 <= humanize.relay_delay(rng=rng) <= 3 for _ in range(50))
    slept = []
    m = FakeMessenger()
    desk = CustomerDesk(m, clock=lambda: 1000.0, sleeper=slept.append,
                        state_path=str(tmp_path / 'state.json'), scheduler=_now_scheduler)
    desk._send('客户A', 'x' * 300)
    assert len(slept) == 1 and 1 <= slept[0] <= 3


def test_takes_batch_only_assistant_roles(monkeypatch):
    """助理处理的人到点就分派，不等别的消息发完；其它人照旧。"""
    from assistant import integration
    monkeypatch.setattr(integration, 'role_of', lambda who: {'王总': roles.LEADER}.get(who, roles.OTHER))
    on = [True]
    monkeypatch.setattr(integration, 'enabled', lambda: on[0])
    assert integration.takes_batch('王总')
    assert not integration.takes_batch('路人')
    on[0] = False
    assert not integration.takes_batch('王总')


# ------------------------------------------------------------------ 客服前台
def _desk(tmp_path, clock):
    m = FakeMessenger()
    desk = CustomerDesk(m, clock=clock, sleeper=lambda s: None,
                        state_path=str(tmp_path / 'state.json'), scheduler=_now_scheduler)
    return m, desk


_scheduled = []


def _now_scheduler(delay, fn):
    """测试用：记下延迟，立即执行应答。"""
    _scheduled.append(delay)
    return fn()


def test_ack_delay_within_10_to_25_seconds(tmp_path):
    import random
    clock = Clock()
    _m, desk = _desk(tmp_path, clock)
    desk.rng = random.Random(7)
    ds = [desk.ack_delay() for _ in range(500)]
    assert 10 <= min(ds) and max(ds) <= 25 and max(ds) - min(ds) > 10   # 有随机、不超 25 秒
    # 新会话是扫描发现的：已经过去的时间要扣掉，总时长仍不超 25 秒
    for lag in (5, 8, 30):
        assert all(1 <= desk.ack_delay(lag) and desk.ack_delay(lag) <= max(1, 25 - lag)
                   for _ in range(200))


def test_ack_scheduled_once_for_split_messages(tmp_path):
    """客户分几段发：第一条就排好应答，后面几段不重复排，也不等合并。"""
    clock = Clock()
    m = FakeMessenger()
    timers = []
    desk = CustomerDesk(m, clock=clock, state_path=str(tmp_path / 's.json'),
                        scheduler=lambda d, fn: timers.append((d, fn)) or 'ack_scheduled')
    assert desk.schedule_ack('客户A') == 'ack_scheduled'
    desk.schedule_ack('客户A')
    assert desk.handle('客户A', ['你好', '在吗']) == ['ack_scheduled', 'notify']
    assert len(timers) == 1 and 10 <= timers[0][0] <= 25
    assert timers[0][1]() == 'ack'                 # 到点发应答
    assert m.sent[-1][0] == '客户A'
    # 同事在等待期间已经接手：到点也不说话
    desk.schedule_ack('客户B')
    desk.on_self_message('客户B', '您好，这款有货')
    assert timers[-1][1]() == 'skip_ack:human_active'


def test_customer_ack_once_then_notify(tmp_path):
    clock = Clock()
    m, desk = _desk(tmp_path, clock)
    acts = desk.handle('客户A', ['[2026-12-01 Tuesday 10:00:00] 你好', '[2026-12-01 Tuesday 10:00:03] 在吗'])
    assert acts == ['ack', 'notify']
    assert m.sent[0][0] == '客户A' and m.sent[0][2] == settings.DEFAULTS['CUSTOMER_AI_FALLBACK_MESSAGE']
    assert m.sent[1][0] == '文件传输助手' and '你好\n在吗' in m.sent[1][2]
    # 冷却期内再来消息：不重复"请稍等"，但仍通知真人
    clock.t += 60
    assert desk.handle('客户A', ['还有个问题']) == ['notify']
    # 冷却期过了再应答
    clock.t += 31 * 60
    assert desk.handle('客户A', ['在吗'])[0] == 'ack'


class MediaMessenger(FakeMessenger):
    """带结构化聊天记录和附件的假微信。"""

    def __init__(self, items):
        super().__init__()
        self.items = items
        self.since = []

    def recent_items(self, who, since_ts=0):
        self.since.append(since_ts)
        return [i for i in self.items if i['time'] > since_ts]

    def media_file(self, who, item):
        if item['kind'] == 'file':
            return None                       # 模拟微信没下载
        return f"C:/media/{item['local_id']}.jpg"


def test_forward_includes_5_days_and_real_media(tmp_path):
    clock = Clock(t=1_800_000_000.0)
    day = 86400
    t = clock.t
    items = [
        {'time': t - 6 * day, 'self': False, 'kind': 'text', 'text': '太早了不要', 'local_id': 1},
        {'time': t - 4 * day, 'self': True, 'kind': 'text', 'text': '这款 198', 'local_id': 2},
        {'time': t - 3 * day, 'self': True, 'kind': 'text', 'text': '在的，请稍等～', 'local_id': 3},
        {'time': t - 60, 'self': False, 'kind': 'image', 'text': '', 'local_id': 4},
        {'time': t - 50, 'self': False, 'kind': 'link', 'text': '[卡片] 新款沙发',
         'url': 'https://example.com/a', 'local_id': 5},
        {'time': t - 40, 'self': False, 'kind': 'file', 'text': '[文件] 报价.xlsx',
         'file_name': '报价.xlsx', 'local_id': 6},
        {'time': t - 30, 'self': False, 'kind': 'emotion', 'text': '[动画表情]', 'local_id': 7},
        {'time': t - 20, 'self': False, 'kind': 'text', 'text': '在吗？', 'local_id': 8},
    ]
    m = MediaMessenger(items)
    desk = CustomerDesk(m, clock=clock, state_path=str(tmp_path / 's.json'),
                        scheduler=lambda d, fn: None)
    desk.handle('思悦', ['在吗？'])
    note = m.sent[0][2]
    assert m.sent[0][0] == '文件传输助手'
    assert '太早了不要' not in note and '我：这款 198' in note            # 5 天内、双方都有
    assert '请稍等' not in note                                            # 机器人的应答不转
    assert '思悦：[图片 ①，见下方]' in note and '思悦：[表情 ②，见下方]' in note
    assert '[链接] 新款沙发 https://example.com/a' in note
    assert '[文件 报价.xlsx，微信里还没下载' in note
    assert '引用这条消息' not in note and '回复「#' not in note
    assert [x[1:] for x in m.sent[1:]] == [('file', 'C:/media/4.jpg'), ('file', 'C:/media/7.jpg')]

    # 客户接着发：只转新的，不再附历史，自己说的话也不转
    m.sent.clear()
    clock.t += 30
    m.items.append({'time': clock.t - 5, 'self': True, 'kind': 'text', 'text': '有货', 'local_id': 9})
    m.items.append({'time': clock.t - 1, 'self': False, 'kind': 'text', 'text': '要两件', 'local_id': 10})
    desk.handle('思悦', ['要两件'])
    from assistant.timezones import dual_stamp
    assert m.sent == [('文件传输助手', 'text', '【#1 客户：思悦】\n[' +
                       dual_stamp(clock.t - 1) + '] 思悦：要两件')]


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
    integration._S.desk.scheduler = lambda delay, fn: fn()    # 应答不真的等 10~25 秒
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
    assert '引用这条消息' not in wx.sent[1][1] and '回复「#1' not in wx.sent[1][1]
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
    assert ('王总', '已转给 新客户（#1）') not in wx.sent        # 成功不回执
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
    assert wx.sent == [('客户B', '您好，已安排')]                  # 成功不回执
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


# ------------------------------------------------------------------ WorkBuddy 技能
def _wb_tool():
    from assistant.skills import load_skills
    sk = {s.name: s for s in load_skills()}['workbuddy']
    return {t['name']: t['handler'] for t in sk.tools}['workbuddy_task']


def _wb_on(monkeypatch, tmp_path, runner, **extra):
    from assistant import workbuddy
    settings.configure(overrides={
        'ASSISTANT_ENABLE': True, 'LEADER_LIST': ['王总'], 'WORKBUDDY_ENABLE': True,
        'ASSISTANT_WORK_DIR': str(tmp_path / 'ws'), **extra})
    monkeypatch.setattr(workbuddy, 'runner', runner)
    return workbuddy


def test_workbuddy_task_returns_new_files_and_allows_sending(tmp_path, monkeypatch):
    calls = []

    def fake(args, prompt, cwd, timeout):
        calls.append((args, prompt, cwd))
        with open(os.path.join(cwd, '产品介绍.pptx'), 'wb') as f:
            f.write(b'ppt')
        return 0, '做好了，共 5 页。', ''

    _wb_on(monkeypatch, tmp_path, fake)
    ctx = _ctx(tmp_path)
    src = os.path.join(ctx.work_dir('inbox'), '资料.txt')
    with open(src, 'w', encoding='utf-8') as f:
        f.write('产品资料')
    out = _wb_tool()(ctx, task='做一个 5 页的产品介绍 PPT', input_files=[src], title='产品介绍 PPT')

    args, prompt, cwd = calls[0]
    assert os.path.exists(os.path.join(cwd, '资料.txt'))           # 输入文件复制进任务目录
    assert cwd in prompt and '只在这个目录里读写文件' in prompt
    assert '--dangerously-skip-permissions' not in args             # 默认不跳过确认
    assert '--allowedTools' in args and 'Bash' not in args[args.index('--allowedTools') + 1]
    assert '产品介绍.pptx' in out and '资料.txt' not in out          # 只报告新文件
    ppt = os.path.join(cwd, '产品介绍.pptx')
    assert ctx.resolve_file(ppt) == ppt                             # 可以发给领导
    assert ctx.messenger.sent[0][0] == '王总' and '正在处理' in ctx.messenger.sent[0][2]


def test_workbuddy_errors_are_reported_not_raised(tmp_path, monkeypatch):
    def need_login(args, prompt, cwd, timeout):
        return 1, 'Authentication required. Please use /login command', ''

    _wb_on(monkeypatch, tmp_path, need_login)
    assert '没有登录' in _wb_tool()(_ctx(tmp_path), task='做图')

    def slow(args, prompt, cwd, timeout):
        raise TimeoutError

    _wb_on(monkeypatch, tmp_path, slow, WORKBUDDY_TIMEOUT_SECONDS=5)
    assert '超过 5 秒' in _wb_tool()(_ctx(tmp_path), task='做图')


def test_workbuddy_disabled_and_sandboxed_inputs(tmp_path, monkeypatch):
    wb = _wb_on(monkeypatch, tmp_path, lambda *a: (0, 'ok', ''), WORKBUDDY_ENABLE=False)
    assert '没有启用' in _wb_tool()(_ctx(tmp_path), task='做图')
    _wb_on(monkeypatch, tmp_path, lambda *a: (0, 'ok', ''))
    secret = tmp_path / 'secret.txt'
    secret.write_text('x', encoding='utf-8')
    with pytest.raises(PermissionError):                 # 工作目录外的文件不能交给它
        _wb_tool()(_ctx(tmp_path), task='看看', input_files=[str(secret)])
    assert wb.build_args('cb')[:2] == ['cb', '-p']


def test_workbuddy_model_effort_per_expert():
    """每个专家可以单独选模型/思考深度，没选的跟通用设置；通用也空就不传（WorkBuddy 默认）。"""
    from assistant import workbuddy as wb
    clerk = {'agent': 'order-clerk', 'path': 'p'}
    other = {'agent': 'other', 'path': 'q'}
    args = wb.build_args('cb', clerk)
    assert '--model' not in args and '--effort' not in args
    settings.configure(overrides={'WORKBUDDY_MODEL': 'glm-5.4', 'WORKBUDDY_EFFORT': 'medium',
                                  'WORKBUDDY_EXPERT_MODELS': {'order-clerk': 'deepseek-v4.1-flash'},
                                  'WORKBUDDY_EXPERT_EFFORTS': {'order-clerk': 'low', 'other': 'bogus'}})
    a = wb.build_args('cb', clerk)
    assert a[a.index('--model') + 1] == 'deepseek-v4.1-flash' and a[a.index('--effort') + 1] == 'low'
    b = wb.build_args('cb', other)
    assert b[b.index('--model') + 1] == 'glm-5.4' and '--effort' not in b   # 不合法的深度不传
    c = wb.build_args('cb')
    assert c[c.index('--model') + 1] == 'glm-5.4' and c[c.index('--effort') + 1] == 'medium'


def _fake_workbuddy_home(tmp_path):
    """仿 WorkBuddy 的目录：storage/<用户>/global/expert.json + 插件目录里的 agents/<名>.md。"""
    home = tmp_path / 'wbhome'
    plugins = home / 'plugins'
    for agent in ('order-clerk', 'office-meeting-minutes-advisor'):
        (plugins / agent / 'agents').mkdir(parents=True)
        (plugins / agent / 'agents' / f'{agent}.md').write_text('---\nname: x\n---\n', encoding='utf-8')
    g = home / 'storage' / 'user-1' / 'global'
    g.mkdir(parents=True)
    recents = [
        {'name': '跟单文员', 'profession': '跟单文员', 'agentName': 'order-clerk',
         'localPath': str(plugins / 'order-clerk'), 'expertType': 'agent'},
        {'name': '会议纪要整理', 'profession': '会议纪要', 'agentName': 'office-meeting-minutes-advisor',
         'localPath': str(plugins / 'office-meeting-minutes-advisor'), 'expertType': 'agent'},
        {'name': '没下载的', 'agentName': 'ghost', 'localPath': str(plugins / 'ghost')},
        {'name': '没有 agentName 的'},
    ]
    (g / 'expert.json').write_text(json.dumps({'recents': recents}, ensure_ascii=False), encoding='utf-8')
    return str(home)


def test_workbuddy_experts_listed_and_passed_to_codebuddy(tmp_path, monkeypatch):
    from assistant import workbuddy_experts as X
    home = _fake_workbuddy_home(tmp_path)
    ex = X.list_experts(home)
    assert [e['agent'] for e in ex] == ['order-clerk', 'office-meeting-minutes-advisor', 'ghost']
    assert ex[0]['usable'] and not ex[2]['usable'] and '找不到' in ex[2]['note']

    calls = []

    def fake(args, prompt, cwd, timeout):
        calls.append(args)
        return 0, '跟单表做好了', ''

    _wb_on(monkeypatch, tmp_path, fake, WORKBUDDY_HOME=home,
           WORKBUDDY_EXPERTS=['order-clerk', 'office-meeting-minutes-advisor', 'ghost'],
           WORKBUDDY_DEFAULT_EXPERT='order-clerk')
    # 不点名：用默认专家（跟单文员）
    out = _wb_tool()(_ctx(tmp_path), task='整理今天的订单')
    i = calls[-1].index('--agent')
    assert calls[-1][i + 1] == 'order-clerk' and '--plugin-dir' in calls[-1]
    assert '跟单文员' in out
    # 点名：按中文名找
    _wb_tool()(_ctx(tmp_path), task='整理会议', expert='会议纪要')
    assert calls[-1][calls[-1].index('--agent') + 1] == 'office-meeting-minutes-advisor'
    # 不存在 / 没勾选的专家：不调用，告诉它有哪些
    n = len(calls)
    out = _wb_tool()(_ctx(tmp_path), task='x', expert='律师')
    assert len(calls) == n and '找不到专家' in out and '跟单文员' in out
    # 列专家的工具
    from assistant.skills import load_skills
    sk = {s.name: s for s in load_skills()}['workbuddy']
    lister = {t['name']: t['handler'] for t in sk.tools}['list_workbuddy_experts']
    text = lister(_ctx(tmp_path))
    assert '跟单文员（默认）' in text and '没下载的' not in text
    # 没有默认专家：普通 WorkBuddy，不带 --agent
    _wb_on(monkeypatch, tmp_path, fake, WORKBUDDY_HOME=home, WORKBUDDY_EXPERTS=['order-clerk'])
    _wb_tool()(_ctx(tmp_path), task='做图')
    assert '--agent' not in calls[-1]


def test_colleague_tasks_go_to_workbuddy_expert_with_memory(tmp_path, monkeypatch):
    from assistant.colleague import ColleagueDesk
    home = _fake_workbuddy_home(tmp_path)
    calls = []

    def fake(args, prompt, cwd, timeout):
        calls.append((args, prompt, cwd))
        if '整理' in prompt:
            with open(os.path.join(cwd, '订单跟踪表.xlsx'), 'wb') as f:
                f.write(b'x')
        if '--resume' in args and 'stale' in args:
            return 0, 'No conversation found with session ID: stale', ''
        return 0, '已整理好 3 张订单。', ''

    _wb_on(monkeypatch, tmp_path, fake, WORKBUDDY_HOME=home,
           WORKBUDDY_EXPERTS=['order-clerk', 'office-meeting-minutes-advisor'],
           WORKBUDDY_DEFAULT_EXPERT='office-meeting-minutes-advisor', WORK_COLLEAGUE_LIST=['小李'])
    m = FakeMessenger()
    desk = ColleagueDesk(m, state_path=str(tmp_path / 'c.json'))
    # 同事发来的文件先放进他的目录
    src = tmp_path / '订单.pdf'
    src.write_bytes(b'pdf')
    desk.add_file('小李', str(src))
    # 点名跟单文员
    desk.handle('小李', ['找跟单文员：把今天的订单整理一下'])
    args, prompt, cwd = calls[-1]
    assert args[args.index('--agent') + 1] == 'order-clerk'
    assert '--session-id' in args and '--resume' not in args
    assert prompt.startswith('把今天的订单整理一下') and '订单.pdf' in prompt
    assert cwd.endswith(os.path.join('colleagues', '小李'))
    # 很快做完：不先说「收到/稍等」，直接回结果；交给专家的话里带上「像同事聊天」的要求
    assert m.sent[0] == ('小李', 'text', '已整理好 3 张订单。')
    assert '不要说自己是 AI' in prompt and 'WorkBuddy' not in ''.join(t for _, k, t in m.sent if k == 'text')
    assert m.sent[-1][1] == 'file' and m.sent[-1][2].endswith('订单跟踪表.xlsx')
    sid = args[args.index('--session-id') + 1]
    # 接着说：还是跟单文员，续上同一段对话，文件不再重复提
    desk.handle('小李', ['第二张单的数量改成 5'])
    args, prompt, _ = calls[-1]
    assert args[args.index('--agent') + 1] == 'order-clerk'
    assert args[args.index('--resume') + 1] == sid and '订单.pdf' not in prompt
    # 新任务：开新对话
    m.sent.clear()
    desk.handle('小李', ['跟单文员，新任务'])          # 点名 + 新任务：还找它，对话从头开始
    assert '开始新的对话' in m.sent[-1][2]
    desk.handle('小李', ['再看看'])
    assert '--session-id' in calls[-1][0] and calls[-1][0][calls[-1][0].index('--agent') + 1] == 'order-clerk'
    # 只说「换个话题」：不再找跟单文员，回到默认专家
    desk.handle('小李', ['[2026-12-03 Thursday 23:26:55] 换个话题'])
    assert m.sent[-1][2].startswith('好的，换个新话题。接下来交给') and '跟单文员' not in m.sent[-1][2]
    desk.handle('小李', ['再看看'])
    assert calls[-1][0][calls[-1][0].index('--agent') + 1] == 'office-meeting-minutes-advisor'
    desk.handle('小李', ['跟单文员：看下单子'])
    # 专家列表
    desk.handle('小李', ['专家列表'])
    assert '跟单文员（跟单文员）（现在找的是它）' not in m.sent[-1][2] and '现在找的是它' in m.sent[-1][2]
    # 新同事没点名：默认专家
    desk.handle('小王', ['帮我整理会议'])
    assert calls[-1][0][calls[-1][0].index('--agent') + 1] == 'office-meeting-minutes-advisor'
    # 续不上的旧对话：自动开新对话重做
    desk._state['小王']['sessions']['office-meeting-minutes-advisor'] = 'stale'
    n = len(calls)
    desk.handle('小王', ['继续'])
    assert len(calls) == n + 2 and '--session-id' in calls[-1][0]
    # bot.py 给消息加的时间戳前缀不影响点名（2026-12-03 实机：「[… 22:52:26] 跟单文员，…」被当成默认专家）
    desk.handle('小王', ['[2026-12-03 Thursday 22:52:26] 跟单文员，把刚刚说的做成 XLS'])
    args, prompt, _ = calls[-1]
    assert args[args.index('--agent') + 1] == 'order-clerk' and prompt.startswith('把刚刚说的做成 XLS')


def test_colleague_slow_task_says_wait_once(tmp_path, monkeypatch):
    from assistant.colleague import ColleagueDesk
    home = _fake_workbuddy_home(tmp_path)

    def slow(args, prompt, cwd, timeout):
        time.sleep(0.4)
        return 0, '做好了。', ''

    _wb_on(monkeypatch, tmp_path, slow, WORKBUDDY_HOME=home, WORKBUDDY_EXPERTS=['order-clerk'],
           WORK_COLLEAGUE_LIST=['小李'], COLLEAGUE_ACK_AFTER_SECONDS=0.1)
    m = FakeMessenger()
    desk = ColleagueDesk(m, state_path=str(tmp_path / 'c.json'))
    desk.handle('小李', ['整理表格'])
    texts = [t for _, _, t in m.sent]
    assert texts[0] in settings.DEFAULTS['COLLEAGUE_ACK_MESSAGES'] and texts[1:] == ['做好了。']
    time.sleep(0.2)
    assert len(m.sent) == 2
    # 0 = 从不先回「稍等」，做多久都只回结果
    settings.configure(overrides=dict(settings._overrides, COLLEAGUE_ACK_AFTER_SECONDS=0))
    m.sent.clear()
    desk.handle('小李', ['再整理一次'])
    time.sleep(0.2)
    assert [t for _, _, t in m.sent] == ['做好了。']


def test_colleague_merge_wait_per_person(tmp_path, monkeypatch):
    monkeypatch.setitem(settings._overrides, 'WORK_COLLEAGUE_LIST', ['小李', '小王'])
    monkeypatch.setitem(settings._overrides, 'COLLEAGUE_MERGE_WAIT_SECONDS', 12)
    monkeypatch.setitem(settings._overrides, 'WORK_COLLEAGUE_WAIT', {'小李': 5})
    from assistant import integration
    monkeypatch.setattr(integration, 'role_of', lambda who: roles.WORKER)
    assert integration.wait_seconds('小李', 99, ['整理表格']) == 5
    assert integration.wait_seconds('小王', 99, ['整理表格']) == 12
    assert integration.wait_seconds('小李', 99, ['#3 好的']) == settings.get_float('RELAY_WAIT_SECONDS')
    monkeypatch.setitem(settings._overrides, 'WORK_COLLEAGUE_WAIT', {'小李': 0})   # 0 = 不等
    assert integration.wait_seconds('小李', 99, ['整理表格']) == 0


def test_work_colleague_routed_to_workbuddy(tmp_path, monkeypatch):
    from assistant import colleague, roles
    got = []
    monkeypatch.setattr(colleague.ColleagueDesk, 'handle', lambda self, who, msgs: got.append((who, msgs)))
    cfg = {'WORK_COLLEAGUE_LIST': ['小李', '同事甲'], 'CUSTOMER_FORWARD_TARGET': '同事甲'}
    integration, wx, user_names = _setup_integration(tmp_path, monkeypatch, cfg)
    assert '小李' in wx.listening
    assert integration.role_of('小李') == roles.WORKER
    assert integration.bypass_legacy_features('小李')
    before = set(threading.enumerate())
    assert integration.handle_batch('小李', ['找跟单文员：整理订单'])
    _join_new_threads(before)
    assert got == [('小李', ['找跟单文员：整理订单'])]
    # 定时 / 提醒：交给定时任务，不交给专家；定时不认的照样交给专家
    sched = []
    monkeypatch.setattr(integration._S.schedules, 'handle',
                        lambda who, msgs: sched.append(msgs) or '提醒' in msgs[0])
    before = set(threading.enumerate())
    integration.handle_batch('小李', ['下午3点提醒我开会'])
    integration.handle_batch('小李', ['帮我整理表格'])
    _join_new_threads(before)
    assert sorted(sched) == sorted([['下午3点提醒我开会'], ['帮我整理表格']])   # 两个线程，先后不定
    assert got[-1] == ('小李', ['帮我整理表格']) and len(got) == 2
    # 点名了专家的话不当定时
    monkeypatch.setattr(integration._S.colleagues, 'names_expert', lambda msgs: True)
    before = set(threading.enumerate())
    integration.handle_batch('小李', ['跟单文员，提醒客户付款'])
    _join_new_threads(before)
    assert len(sched) == 2 and got[-1] == ('小李', ['跟单文员，提醒客户付款'])
    got.clear()
    # 既是值班同事又是工作同事：「#编号」照样转客户，其它交给专家
    integration._on_new_chat('wxid_c', '客户C', False)
    got.clear()
    before = set(threading.enumerate())
    integration.handle_batch('同事甲', ['#1 有货的', '帮我做个表'])
    _join_new_threads(before)
    assert ('客户C', '有货的') in wx.sent and got == [('同事甲', ['帮我做个表'])]
    integration._S = None


def test_voice_waits_until_transcribed():
    from assistant.voice import wait_transcript
    settings.configure(overrides={'VOICE_TRANSCRIPT_WAIT_SECONDS': 30})
    t = [0.0]
    answers = iter(['', '', '帮我整理订单'])
    msg = types.SimpleNamespace(voice_text=lambda: next(answers))
    slept = []

    def sleep(s):
        slept.append(s)
        t[0] += s
    assert wait_transcript(msg, sleep=sleep, clock=lambda: t[0]) == '帮我整理订单'
    assert len(slept) == 2                               # 转好就走
    t[0] = 0.0
    never = types.SimpleNamespace(voice_text=lambda: '')
    assert wait_transcript(never, sleep=sleep, clock=lambda: t[0]) == ''
    assert t[0] == 30                                    # 最多等 30 秒


def test_worker_voice_resolved_before_task(tmp_path, monkeypatch):
    from assistant import colleague
    got = []
    monkeypatch.setattr(colleague.ColleagueDesk, 'handle', lambda self, who, msgs: got.append(msgs))
    integration, wx, _ = _setup_integration(tmp_path, monkeypatch, {'WORK_COLLEAGUE_LIST': ['小李']})
    monkeypatch.setattr(integration, 'wait_transcript', lambda msg: '帮我整理今天的订单')
    voice = types.SimpleNamespace(type='voice', voice_text=lambda: '')
    token = integration.annotate_incoming(voice, '小李', '[语音消息]: （音频不可用）')
    assert token.startswith('[语音待转文字:')
    ready = types.SimpleNamespace(type='voice', voice_text=lambda: '已经转好的')
    assert integration.annotate_incoming(ready, '小李', 'x') == '[语音] 已经转好的'
    before = set(threading.enumerate())
    integration.handle_batch('小李', [f'[2026-12-03 10:00:00] {token}'])
    _join_new_threads(before)
    assert got == [['[2026-12-03 10:00:00] [语音] 帮我整理今天的订单']]
    integration._S = None


def _wait_until(cond, seconds=8):
    end = time.time() + seconds
    while time.time() < end and not cond():
        time.sleep(0.05)
    return cond()


def test_colleague_media_follows_last_ticket(tmp_path, monkeypatch):
    integration, wx, _ = _setup_integration(tmp_path, monkeypatch,
                                            {'CUSTOMER_FORWARD_TARGET': '同事甲', 'LEADER_LIST': []})
    pic = tmp_path / '报价.jpg'
    pic.write_bytes(b'jpg')
    wx.DownloadItemMedia = lambda who, item, save_dir=None: str(pic)
    integration._on_new_chat('wxid_c', '客户C', False)          # 客户C = #1
    wx.sent.clear()
    # 没回编号就发图：不转，提醒同事
    img = types.SimpleNamespace(type='image', local_id=9)
    assert integration.annotate_incoming(img, '同事甲', '') == ''
    assert wx.sent and wx.sent[-1][0] == '同事甲' and '#编号' in wx.sent[-1][1]
    wx.sent.clear()
    # 先回「#1 …」，紧接着发图：图跟着 #1 转给客户C，而且排在文字后面
    integration.annotate_incoming(types.SimpleNamespace(type='text'), '同事甲', '#1 报价单如下')
    assert integration.annotate_incoming(img, '同事甲', '') == ''
    before = set(threading.enumerate()) - {t for t in threading.enumerate() if t.name == 'media-relay'}
    integration.handle_batch('同事甲', ['#1 报价单如下'])
    assert _wait_until(lambda: ('客户C', str(pic)) in wx.sent)
    assert wx.sent.index(('客户C', '报价单如下')) < wx.sent.index(('客户C', str(pic)))
    # 超过 2 分钟：不再跟着转
    integration._relay_cursor['同事甲'] = (1, time.time() - 121)
    wx.sent.clear()
    assert integration.annotate_incoming(img, '同事甲', '') == ''
    assert ('客户C', str(pic)) not in wx.sent and '#编号' in wx.sent[-1][1]
    integration._S = None


def test_workbuddy_runs_one_task_at_a_time(tmp_path, monkeypatch):
    started, release, running, peak = threading.Event(), threading.Event(), [0], [0]

    def fake(args, prompt, cwd, timeout):
        running[0] += 1
        peak[0] = max(peak[0], running[0])
        started.set()
        release.wait(5)
        running[0] -= 1
        return 0, 'ok', ''

    wb = _wb_on(monkeypatch, tmp_path, fake)
    queued = []
    t1 = threading.Thread(target=wb.run_task, args=('a', str(tmp_path / 't1')))
    t1.start()
    started.wait(5)
    t2 = threading.Thread(target=wb.run_task, args=('b', str(tmp_path / 't2')),
                          kwargs={'on_queued': queued.append})
    t2.start()
    for _ in range(100):
        if queued:
            break
        threading.Event().wait(0.02)
    release.set()
    t1.join(5)
    t2.join(5)
    assert queued == [1] and peak[0] == 1


# ------------------------------------------------------------------ 语音转文字
def _pb_len(field, payload):
    def varint(v):
        out = b''
        while True:
            b = v & 0x7F
            v >>= 7
            out += bytes([b | (0x80 if v else 0)])
            if not v:
                return out
    return varint(field << 3 | 2) + varint(len(payload)) + payload


def test_voice_transcript_from_packed_info():
    wxbot = pytest.importorskip('wxbot')
    text = '我明天应该有空，下午过来看货。'
    inner = b'\x08\x02' + _pb_len(2, text.encode('utf-8'))
    # 和真实库里的结构一样：08 05 10 01 2a <子消息> 58 00
    packed = b'\x08\x05\x10\x01' + _pb_len(5, inner) + b'X\x00'
    assert wxbot.voice_transcript(packed) == text
    assert wxbot.voice_transcript(b'\x08\x01\x10\x04') == ''        # 没转写过
    assert wxbot.voice_transcript(None) == '' and wxbot.voice_transcript(b'\xff\xff') == ''


def test_forward_voice_with_transcript(tmp_path):
    clock = Clock(t=1_800_000_000.0)
    m = MediaMessenger([
        {'time': clock.t - 9, 'self': False, 'kind': 'voice', 'text': '下午过来看货', 'local_id': 1},
        {'time': clock.t - 5, 'self': False, 'kind': 'voice', 'text': '', 'local_id': 2},
    ])
    desk = CustomerDesk(m, clock=clock, state_path=str(tmp_path / 's.json'),
                        scheduler=lambda d, fn: None)
    desk.handle('客户A', ['[语音]'])
    note = m.sent[0][2]
    assert '客户A：[语音] 下午过来看货' in note
    assert '客户A：[语音，没有转文字，请到电脑微信里听]' in note
    assert len(m.sent) == 1                    # 语音不发原件


# ------------------------------------------------------------------ 总开关：运行中打开
def test_assistant_switch_on_at_runtime(tmp_path, monkeypatch):
    import contextlib
    from assistant import integration
    cfg = {'ASSISTANT_ENABLE': False, 'LEADER_LIST': ['王总'], 'CUSTOMER_AUTO_DISCOVER': False,
           'ASSISTANT_WORK_DIR': str(tmp_path / 'ws')}
    wx = FakeWx()
    user_names = []
    monkeypatch.setattr(integration, '_S', None)
    monkeypatch.setattr(integration.time, 'sleep', lambda s: None)   # 别真等开关轮询
    assert integration.setup(wx, lambda k, d=None: cfg.get(k, settings.DEFAULTS.get(k, d)), user_names,
                             add_listen=lambda n: wx.listening.append(n) or True,
                             sending_guard=contextlib.nullcontext,
                             llm_factory=lambda: (ScriptedLLM([]), 'x')) is None
    assert integration.role_of('王总') == roles.OTHER            # 关着：走原逻辑
    cfg['ASSISTANT_ENABLE'] = True                                # 在配置页打开
    assert integration.enabled() and integration.role_of('王总') == roles.LEADER
    assert '王总' in wx.listening
    cfg['ASSISTANT_ENABLE'] = False                               # 再关掉：立即放行
    assert not integration.enabled() and integration.role_of('王总') == roles.OTHER
    integration._S = None
    integration._deferred = None


def test_customer_image_not_dropped_as_empty(tmp_path, monkeypatch):
    """客户只发一张图片：文字内容是空的，不能被 bot.py 当成「消息内容为空」丢掉。"""
    integration, wx, _names = _setup_integration(tmp_path, monkeypatch)
    integration._S.roles.add_customer('客户A')
    img = types.SimpleNamespace(type='image')
    assert integration.annotate_incoming(img, '客户A', '') == '[图片]'
    assert integration.annotate_incoming(types.SimpleNamespace(type='emotion'), '客户A', '') == '[表情]'
    assert integration.annotate_incoming(img, '客户A', '在吗') == '在吗'     # 有文字就不动
    assert integration.annotate_incoming(img, '老朋友', '') == ''           # 非客户：原样
    integration._S = None


def test_ai_ack_replies_to_each_batch_with_context(tmp_path):
    clock = Clock()
    m, desk = _desk(tmp_path, clock)
    calls = []

    def writer(context, new):
        calls.append((list(context), list(new)))
        return '「您好，在的～请问有什么可以帮您？」' if len(calls) == 1 else '收到图片啦，我帮您看一下～'
    desk.ack_writer = writer
    desk.schedule_ack('客户A', text='Hello')
    assert m.sent == [('客户A', 'text', '您好，在的～请问有什么可以帮您？')]     # 引号去掉
    assert calls[0] == ([], ['Hello'])
    # 一分钟后客户发问题+图片：也要回，而且 AI 能看到前面的对话
    clock.t += 60
    desk.schedule_ack('客户A', text='你们有没有这个奶粉？')
    m.sent.clear()
    clock.t += 50
    desk.schedule_ack('客户A', text='[图片]')
    assert m.sent == [('客户A', 'text', '收到图片啦，我帮您看一下～')]
    ctx, new = calls[-1]
    assert ctx[:2] == ['客户：Hello', '我：您好，在的～请问有什么可以帮您？'] and new == ['[图片]']
    # 45 秒内又来一批：不刷屏
    m.sent.clear()
    clock.t += 10
    desk.schedule_ack('客户A', text='在吗')
    assert m.sent == []
    # 同一批里客户接着说的话不再触发应答（收消息时排过，handle 不重复排）
    assert desk.handle('客户A', ['在吗']) == ['notify']


def test_ai_ack_fallbacks(tmp_path):
    clock = Clock()
    m, desk = _desk(tmp_path, clock)

    def broken(context, new):
        raise TimeoutError('模型超时')
    desk.ack_writer = broken
    desk.schedule_ack('客户A', text='你好')
    assert m.sent[0][2] == settings.DEFAULTS['CUSTOMER_AI_FALLBACK_MESSAGE']     # 出错 → 固定应答语
    m.sent.clear()
    clock.t += 100
    desk.ack_writer = lambda c, n: '不回复'
    desk.schedule_ack('客户A', text='嗯')
    assert m.sent == []                                                  # AI 判断不用回
    clock.t += 100
    desk.ack_writer = lambda c, n: '这款奶粉 299 元，' + '详细说明' * 20
    desk.schedule_ack('客户A', text='多少钱')
    assert m.sent[0][2] == settings.DEFAULTS['CUSTOMER_AI_FALLBACK_MESSAGE']     # 太长/跑题 → 固定应答语
    # AI 模式给模型留出时间：到点时刻最晚 25-6=19 秒
    import random
    desk.rng = random.Random(3)
    assert max(desk.ack_delay() for _ in range(300)) <= 19


def test_make_ack_writer_uses_prompt_file(tmp_path, monkeypatch):
    from assistant import integration
    prompt = tmp_path / '客服应答.md'
    prompt.write_text('你是前台，只回一句。', encoding='utf-8')
    monkeypatch.setattr(integration, 'ACK_PROMPT_FILE', str(prompt))
    llm = ScriptedLLM(['在的，马上帮您看～'])
    write = integration.make_ack_writer(lambda: (llm, 'chat-model'))
    assert write(['客户：Hello'], ['[图片]']) == '在的，马上帮您看～'
    sent = llm.calls[0]
    assert sent['model'] == 'chat-model'
    assert sent['messages'][0] == {'role': 'system', 'content': '你是前台，只回一句。'}
    assert '客户：Hello' in sent['messages'][1]['content'] and '[图片]' in sent['messages'][1]['content']


class GroupMessenger:
    def __init__(self):
        self.sent = []

    def send_text(self, who, text, at=None):
        self.sent.append((who, text, at))
        return True

    def send_file(self, who, path):
        self.sent.append((who, 'file', path))
        return True


def _group_desk(clock, overrides=None):
    from assistant.group import GroupDesk
    cfg = {'ASSISTANT_ENABLE': True, 'GROUP_REPLY_PREFIXES': ['EWE', '客服群'],
           'GROUP_STAFF_LIST': ['小王'], 'DUTY_COLLEAGUE_OPTIONS': ['美杜莎Heidi'],
           # 这些老测试测的是「到点交给 AI」那一段：不等「客户不急时多少分钟才回」（另见 test_group_memory）
           'GROUP_QUIET_MINUTES': 0}
    cfg.update(overrides or {})
    settings.configure(overrides=cfg)
    timers = []
    m = GroupMessenger()
    desk = GroupDesk(m, clock=clock, scheduler=lambda d, fn: timers.append((d, fn)))
    return m, desk, timers


def test_group_prefix_matching():
    from assistant.group import group_matches
    settings.configure(overrides={'GROUP_REPLY_PREFIXES': ['EWE', '客服群']})
    assert group_matches('EWE & ozzder 客服群') and group_matches('客服群-悉尼')
    assert not group_matches('布里斯班Kitty奶粉采购群') and not group_matches('')
    settings.configure(overrides={'GROUP_REPLY_PREFIXES': []})
    assert not group_matches('EWE & ozzder 客服群')          # 没勾选任何前缀 → 不管群


def test_group_reply_when_no_staff_answers():
    clock = Clock()
    m, desk, timers = _group_desk(clock)
    desk.ack_writer = lambda ctx, new: '收到，我帮您看一下～'
    assert desk.on_message('EWE群', '张三', '这个还有吗') == 'scheduled'
    assert desk.on_message('EWE群', '张三', '[图片]') == 'merged'      # 同一个客户接着说：只回一次
    assert len(timers) == 1 and 25 <= timers[0][0] <= 35            # 设定 30 秒，上下随机 5 秒
    clock.t += 32
    assert timers[0][1]() == 'ai_reply'
    assert m.sent == [('EWE群', '收到，我帮您看一下～', None)]         # 客户群里不 @ 客户（2026-12-05）


def test_group_reply_forwarded_to_duty_and_relayed_back_with_at(tmp_path):
    from assistant.integration import parse_relay
    clock = Clock()
    m, gdesk, timers = _group_desk(clock, {'CUSTOMER_FORWARD_TARGET': '美杜莎Heidi',
                                           'CUSTOMER_FORWARD_DUAL_TIME': False})
    desk = CustomerDesk(m, clock=clock, sleeper=lambda s: None,
                        state_path=str(tmp_path / 'state.json'), scheduler=_now_scheduler)
    gdesk.on_replied = desk.forward_group
    gdesk.ack_writer = lambda ctx, new: '在的，我看一下～'
    gdesk.on_message('EWE群', '张三', '这个还有货吗')
    clock.t += 31
    assert timers[0][1]() == 'ai_reply'
    assert m.sent[0] == ('EWE群', '在的，我看一下～', None)
    who, note, at = m.sent[1]
    assert who == '美杜莎Heidi' and at is None
    assert note.startswith('【#1 群客户：张三｜群：EWE群】')
    assert '张三：这个还有货吗' in note
    assert '机器人' not in note and '引用' not in note
    # 同事引用转发回复 → 发回群里，不 @ 张三
    ticket, text = parse_relay(f'[引用<{note.splitlines()[0]}>消息]: 有的，今天发货')
    ok, info = desk.relay(ticket, text)
    assert ok and m.sent[-1] == ('EWE群', '有的，今天发货', None) and '张三' in info
    # 没设值班同事：不转
    settings.configure(overrides={'CUSTOMER_FORWARD_TARGET': '', 'OWNER_NOTIFY_TARGET': ''})
    assert desk.forward_group('EWE群', '李四', ['在吗'], clock.t) is False


def test_vision_url_and_group_image_forwarded(tmp_path):
    from assistant.media_reader import api_base
    # 配置里填成了完整地址：不能再拼一次 /chat/completions
    assert api_base('https://api.siliconflow.cn/v1/chat/completions/') == 'https://api.siliconflow.cn/v1'
    assert api_base('https://api.siliconflow.cn/v1/') == 'https://api.siliconflow.cn/v1'
    clock = Clock()
    m, gdesk, timers = _group_desk(clock, {'CUSTOMER_FORWARD_TARGET': '美杜莎Heidi',
                                           'CUSTOMER_FORWARD_DUAL_TIME': False})
    desk = CustomerDesk(m, clock=clock, sleeper=lambda s: None,
                        state_path=str(tmp_path / 'state.json'), scheduler=_now_scheduler)
    gdesk.on_replied = desk.forward_group
    gdesk.ack_writer = lambda ctx, new: '收到，我帮您看一下～'
    gdesk.on_message('EWE群', '张三', '这个什么价？')
    gdesk.on_message('EWE群', '张三', '[图片：一罐奶粉]', media='C:/m/1.jpg')
    clock.t += 31
    timers[0][1]()
    note = m.sent[1][1]
    assert '张三：[图片：一罐奶粉] [图片 ①，见下方]' in note
    assert m.sent[2] == ('美杜莎Heidi', 'file', 'C:/m/1.jpg')


class GroupHistoryMessenger(GroupMessenger):
    def __init__(self, items):
        super().__init__()
        self.items = items

    def recent_items(self, who, since_ts=0):
        return [i for i in self.items if i['time'] > since_ts]

    def media_file(self, who, item):
        return f"C:/g/{item['local_id']}.jpg"


def test_group_forward_first_round_includes_5_days_of_whole_group(tmp_path):
    clock = Clock(t=1_800_000_000.0)
    day, t = 86400, clock.t
    items = [
        {'time': t - 6 * day, 'self': False, 'kind': 'text', 'text': '太早了', 'sender': '王五', 'local_id': 1},
        {'time': t - 2 * day, 'self': False, 'kind': 'text', 'text': '上次的奶粉到了吗', 'sender': '王五', 'local_id': 2},
        {'time': t - 2 * day + 60, 'self': False, 'kind': 'text', 'text': '明天到', 'sender': '小王', 'local_id': 3},
        {'time': t - 2 * day + 90, 'self': True, 'kind': 'text', 'text': '你好，在的', 'local_id': 4},
        {'time': t - 2 * day + 99, 'self': True, 'kind': 'text', 'text': '我帮你查了已发货', 'local_id': 5},
        {'time': t - 100, 'self': False, 'kind': 'image', 'text': '', 'sender': '旧图', 'local_id': 6},
        {'time': t - 40, 'self': False, 'kind': 'text', 'text': '这个什么价？', 'sender': '张三', 'local_id': 7},
        {'time': t - 35, 'self': False, 'kind': 'image', 'text': '', 'sender': '张三', 'local_id': 8},
    ]
    m = GroupHistoryMessenger(items)
    settings.configure(overrides={'CUSTOMER_FORWARD_TARGET': '美杜莎Heidi', 'CUSTOMER_FORWARD_DUAL_TIME': False,
                                  'CUSTOMER_AI_FALLBACK_MESSAGE': '你好，在的', 'CUSTOMER_ACK_MODE': 'ai',
                                  'CUSTOMER_FORWARD_MAX_MEDIA': 1})
    desk = CustomerDesk(m, clock=clock, sleeper=lambda s: None,
                        state_path=str(tmp_path / 'state.json'), scheduler=_now_scheduler)
    desk.forward_group('EWE群', '张三', ['这个什么价？', '[图片]'], t - 40)
    who, note, _ = m.sent[0]
    assert who == '美杜莎Heidi' and note.startswith('【#1 群客户：张三｜群：EWE群】')
    assert '太早了' not in note                                     # 5 天以前的不带
    assert '王五：上次的奶粉到了吗' in note and '小王：明天到' in note  # 全群的人都带
    assert '我：我帮你查了已发货' in note and '你好，在的' not in note  # 固定应答语不带
    assert '旧图：[图片，太多了没转' in note                          # 原件名额留给最新的
    assert '张三：[图片 ①，见下方]' in note
    assert m.sent[1] == ('美杜莎Heidi', 'file', 'C:/g/8.jpg')
    # 之后只转新消息
    clock.t += 60
    items.append({'time': clock.t - 5, 'self': True, 'kind': 'text', 'text': '稍等', 'local_id': 9})
    items.append({'time': clock.t - 3, 'self': False, 'kind': 'text', 'text': '还有别的颜色吗', 'sender': '张三', 'local_id': 10})
    desk.forward_group('EWE群', '张三', ['还有别的颜色吗'], clock.t - 3)
    note2 = m.sent[-1][1]
    assert note2.splitlines()[1:] == [f"[{time.strftime('%m-%d %H:%M', time.localtime(clock.t - 3))}] 张三：还有别的颜色吗"]


def test_emoji_caption_from_message_xml(monkeypatch):
    from assistant import media_reader
    # 两种存法（本机真实数据的格式）：emojiattr = {1: 文字}；desc = {1: {1: 'default', 2: 文字}}
    assert media_reader.emoji_caption('<emoji emojiattr="ChLov5nlsLHlj6vlgZrkuJPkuJo=" desc=""/>') == '这就叫做专业'
    assert media_reader.emoji_caption('<emoji emojiattr="" desc="ChcKB2RlZmF1bHQSDOaBreWWnOWPkei0og=="/>') == '恭喜发财'
    assert media_reader.emoji_caption('<emoji emojiattr="" desc=""/>') == ''
    # 有自带文字：直接用，不识图
    monkeypatch.setattr(media_reader, 'describe_image', lambda *a: pytest.fail('不该识图'))
    msg = types.SimpleNamespace(type='emotion', _row={'content': '<emoji desc="Cg4KB2RlZmF1bHQSA+aXqQ=="/>'})
    assert media_reader.read_message(msg) == '[表情：早]'


def test_receipt_for_waybill_and_pdf(tmp_path, monkeypatch):
    from assistant import media_reader
    # PDF 文件、识图认出快递单 → 标记
    pdf = types.SimpleNamespace(type='file', file_name=lambda: '运单.PDF')
    assert media_reader.read_message(pdf) == '[PDF文件 运单.PDF]'
    p = tmp_path / 'a.png'
    p.write_bytes(b'x')
    pic = types.SimpleNamespace(type='image', download=lambda: str(p))
    monkeypatch.setattr(media_reader, 'describe_image', lambda path, kind: '快递单')
    assert media_reader.read_message(pic) == '[快递单图片]'
    monkeypatch.setattr(media_reader, 'describe_image', lambda path, kind: '打招呼（Hello）')
    assert media_reader.read_message(types.SimpleNamespace(type='image', download=lambda: str(p))) \
        == '[图片：打招呼（Hello）]'
    # 群里：全是快递单/PDF → 只回「收到，谢谢」，不问 AI
    clock = Clock()
    m, gdesk, timers = _group_desk(clock)
    gdesk.ack_writer = lambda ctx, new: 'AI 不该被调用'
    gdesk.on_message('EWE群', '张三', '[快递单图片]')
    gdesk.on_message('EWE群', '张三', '[PDF文件 运单.pdf]')
    clock.t += 40
    assert timers[0][1]() == 'receipt'
    assert m.sent == [('EWE群', '收到，谢谢', None)]
    # 快递单 + 提问：交给 AI
    gdesk.on_message('EWE群', '王五', '[快递单图片]')
    gdesk.on_message('EWE群', '王五', '这个到哪了')
    clock.t += 40
    assert timers[-1][1]() == 'ai_reply'
    # 私聊同样
    m2, desk = _desk(tmp_path, clock)
    desk.schedule_ack('客户A', text='[PDF文件 发票.pdf]')
    assert m2.sent[0][2] == '收到，谢谢'


def test_group_ai_failure_uses_fallback_message():
    clock = Clock()
    m, desk, timers = _group_desk(clock)

    def broken(ctx, new):
        raise RuntimeError('Model is unavailable')
    desk.ack_writer = broken
    desk.on_message('EWE群', '张三', '在吗？')
    clock.t += 31
    assert timers[0][1]() == 'skip:quiet' and m.sent == []          # AI 没响应、客户不急 → 不出声
    desk.on_message('EWE群', '张三', '人呢？？怎么还没回')
    clock.t += 31
    assert timers[1][1]() == 'reply'
    assert m.sent == [('EWE群', '你好，在的', None)]                 # 客户急了 → 固定回答
    # 固定模式还是用客户应答语
    m2, desk2, timers2 = _group_desk(clock, {'CUSTOMER_ACK_MODE': 'fixed'})
    desk2.on_message('EWE群', '李四', '急用，在吗？')
    clock.t += 31
    timers2[0][1]()
    assert m2.sent[0][1] in settings.DEFAULTS['CUSTOMER_ACK_MESSAGES']


def test_group_no_reply_when_staff_answers():
    clock = Clock()
    m, desk, timers = _group_desk(clock)
    desk.on_message('EWE群', '张三', '这个还有吗')
    clock.t += 10
    assert desk.on_message('EWE群', '小王', '有的，稍等') == 'staff'   # 员工名单里的人
    clock.t += 22
    assert timers[0][1]() == 'skip:staff_replied' and m.sent == []
    # 值班同事也算员工；账号自己（真人）在群里说话也算
    desk.on_message('EWE群', '李四', '在吗')
    clock.t += 5
    assert desk.on_self_message('EWE群', '在的在的')
    clock.t += 30
    assert timers[1][1]() == 'skip:staff_replied' and m.sent == []
    assert desk.on_message('EWE群', '美杜莎Heidi', '我来') == 'staff'


def test_banned_smile_emoji_never_sent():
    from assistant.humanize import remove_banned_emojis
    settings.configure(overrides={})
    assert remove_banned_emojis('好的[微笑]稍等') == '好的稍等'
    assert remove_banned_emojis('收到 🙂 马上看') == '收到 马上看'
    assert remove_banned_emojis('在的/::)') == '在的'
    assert remove_banned_emojis('[微笑]') == ''
    assert remove_banned_emojis('收到～') == '收到～'
    # 发群消息时也过滤：只剩表情就不发
    clock = Clock()
    m, desk, timers = _group_desk(clock)
    from assistant.integration import BotMessenger
    import contextlib
    sent = []
    wx = type('W', (), {'SendMsg': lambda self, msg, who, at=None: sent.append(msg)})()
    bm = BotMessenger(wx, contextlib.nullcontext)
    assert bm.send_text('EWE群', '收到[微笑]') and sent == ['收到']
    assert bm.send_text('EWE群', '🙂') is False and sent == ['收到']


def test_group_wecom_members_as_staff_option():
    clock = Clock()
    # 没勾选：企业微信账号也按名单判断
    m, desk, timers = _group_desk(clock)
    assert desk.on_message('EWE群', '客服一号', '在的', sender_id='wo_abc@openim') == 'scheduled'
    # 勾选后：@openim 结尾的都算员工，普通微信客户照样排队应答
    m, desk, timers = _group_desk(clock, {'GROUP_WECOM_AS_STAFF': True})
    assert desk.on_message('EWE群', '客服一号', '在的', sender_id='wo_abc@openim') == 'staff'
    assert desk.on_message('EWE群', '张三', '这个还有吗', sender_id='wxid_zhang') == 'scheduled'
    assert desk.on_message('EWE群', '李四', '在吗') == 'scheduled'     # 拿不到 ID：按客户处理


def test_group_bot_echo_is_not_staff_and_recent_staff_blocks():
    clock = Clock()
    m, desk, timers = _group_desk(clock)
    desk.ack_writer = lambda ctx, new: '在的'
    desk.on_message('EWE群', '张三', '你好')
    clock.t += 35
    timers[0][1]()
    assert m.sent and not desk.on_self_message('EWE群', '@张三 ' + m.sent[0][1])  # 机器人自己的回流
    # 员工 3 分钟前刚在群里聊过 → 有人在跟，机器人不插嘴
    clock.t += 600
    desk.on_message('EWE群', '小王', '大家好')
    clock.t += 180
    desk.on_message('EWE群', '王五', '请问发货了吗')
    clock.t += 35
    assert timers[-1][1]() == 'skip:staff_active'


def test_group_hook_in_integration(tmp_path, monkeypatch):
    integration, wx, names = _setup_integration(
        tmp_path, monkeypatch, cfg_extra={'GROUP_REPLY_PREFIXES': ['EWE'], 'GROUP_STAFF_LIST': ['小王']})
    integration._S.group.scheduler = lambda d, fn: None
    monkeypatch.setattr(integration, '_run_async', lambda fn: fn())
    img = types.SimpleNamespace(type='image')
    assert integration.on_group_message(img, 'EWE 客服群', '张三', '') is True       # 图片不丢
    assert integration._S.group._pending[('EWE 客服群', '张三')]['texts'] == ['[图片]']
    # 表情先识图：按意思交给 AI
    monkeypatch.setattr(integration, 'read_media', lambda msg: ('[表情：打招呼（Hello）]', 'C:/e.gif'))
    emo = types.SimpleNamespace(type='emotion')
    integration.on_group_message(emo, 'EWE 客服群', '李四', '')
    p = integration._S.group._pending[('EWE 客服群', '李四')]
    assert p['texts'] == ['[表情：打招呼（Hello）]'] and p['media'] == [None]   # 表情不转原件
    monkeypatch.setattr(integration, 'read_media', lambda msg: ('[图片：奶粉]', 'C:/m/2.jpg'))
    integration.on_group_message(img, 'EWE 客服群', '李四', '')
    assert p['media'] == [None, 'C:/m/2.jpg']                                   # 图片原件留着转给同事
    assert integration.on_group_message(img, '别的群', '张三', '你好') is False      # 不管的群：原逻辑
    assert integration.bypass_legacy_features('EWE 客服群')                         # 不走陪聊功能
    # 会话列表里匹配前缀的群自动加监听
    rows = [{'username': '1@chatroom'}, {'username': '2@chatroom'}, {'username': 'wxid_a'}]
    nick = {'1@chatroom': 'EWE 悉尼群', '2@chatroom': '家人群'}.get
    assert integration.listen_customer_groups(rows, nick) == ['EWE 悉尼群']
    assert 'EWE 悉尼群' in wx.listening and '家人群' not in wx.listening
    assert integration.listen_customer_groups(rows, nick) == []                     # 不重复加
    # 机器人运行中新建的群：刚出现时库里还没群名（get_nickname 原样返回 id）/ 还是默认名，
    # 改名后过一会儿重查就能接上，不用重启机器人
    names3 = {'3@chatroom': '3@chatroom'}
    rows3 = [{'username': '3@chatroom'}]
    clock = [1000.0]
    monkeypatch.setattr(integration.time, 'time', lambda: clock[0])
    assert integration.listen_customer_groups(rows3, names3.get) == []
    names3['3@chatroom'] = '张三、李四'
    clock[0] += 61
    assert integration.listen_customer_groups(rows3, names3.get) == []
    names3['3@chatroom'] = 'EWE 新客户群'
    clock[0] += 10
    assert integration.listen_customer_groups(rows3, names3.get) == []              # 还没到重查时间
    clock[0] += 55
    assert integration.listen_customer_groups(rows3, names3.get) == ['EWE 新客户群']
    # 监听失败的群：过一会儿再试，不是永远放弃
    wx_add = integration._S.add_listen
    integration._S.add_listen = lambda name: False
    rows4, names4 = [{'username': '4@chatroom'}], {'4@chatroom': 'EWE 四群'}.get
    assert integration.listen_customer_groups(rows4, names4) == []
    integration._S.add_listen = wx_add
    clock[0] += 5
    assert integration.listen_customer_groups(rows4, names4) == []                  # 刚失败，先不试
    clock[0] += 60
    assert integration.listen_customer_groups(rows4, names4) == ['EWE 四群']
    integration._S = None


def test_dual_time_shanghai_sydney():
    import datetime as dt
    from assistant.timezones import dual_stamp

    def ts(y, mo, d, h, mi):       # 上海时间 → 时间戳
        return dt.datetime(y, mo, d, h, mi, tzinfo=dt.timezone(dt.timedelta(hours=8))).timestamp()
    # 12 月：悉尼夏令时 UTC+11，比上海快 3 小时
    assert dual_stamp(ts(2026, 12, 2, 11, 0)) == '12-02 11:00 SHA | 14:00 SYD'
    # 上海晚上 22:30，悉尼已经是第二天 → 悉尼也写日期
    assert dual_stamp(ts(2026, 12, 2, 22, 30)) == '12-02 22:30 SHA | 12-03 01:30 SYD'
    # 7 月：悉尼标准时间 UTC+10，快 2 小时
    assert dual_stamp(ts(2026, 7, 1, 9, 5)) == '07-01 09:05 SHA | 11:05 SYD'
    # 切换时刻：2026 年夏令时 4/5 03:00 结束、10/4 02:00 开始（悉尼当地时间）
    assert dual_stamp(ts(2026, 4, 5, 0, 0) - 60) == '04-04 23:59 SHA | 04-05 02:59 SYD'
    assert dual_stamp(ts(2026, 4, 5, 0, 0)) == '04-05 00:00 SHA | 02:00 SYD'
    assert dual_stamp(ts(2026, 10, 4, 0, 0) - 60) == '10-03 23:59 SHA | 10-04 01:59 SYD'
    assert dual_stamp(ts(2026, 10, 4, 0, 0)) == '10-04 00:00 SHA | 03:00 SYD'


def test_private_self_ids_no_fallback_to_2(monkeypatch):
    """新客户刚说一句、窗口里没有「我」的证据时，不能把客户（sender_id 2）当成「我」。"""
    wxbot = pytest.importorskip('wxbot')
    rows = [{'sender_id': 2, 'create_time': 100, 'content': '你好'}]
    # 最近 400 条里我一条没发过（status=2 计数为 0）→ 谁都不是我
    monkeypatch.setattr(wxbot, 'status_votes', lambda db, u, **kw: {'2': [3, 0]})
    assert '2' not in wxbot.private_self_ids(object(), 'wxid_c', rows)
    # 我之前发过（新分片里我是 4，客户是 2）→ 以 400 条的证据为准
    monkeypatch.setattr(wxbot, 'status_votes', lambda db, u, **kw: {'2': [5, 0], '4': [6, 6]})
    assert wxbot.private_self_ids(object(), 'wxid_c', rows) == {'4'}
    # 读不到 status 时保持原来的判定
    monkeypatch.setattr(wxbot, 'status_votes', lambda db, u, **kw: {})
    assert wxbot.private_self_ids(object(), 'wxid_c', rows) == {'2'}


def test_workbuddy_mcp_allow_rules():
    import json
    from assistant import workbuddy as wb
    assert wb.mcp_allow_rules(['google-drive', 'bad name', 'google-drive', 'x;rm']) == \
        ['DeferExecuteTool(mcp__google-drive__*)']
    settings.configure(overrides={'WORKBUDDY_MCP_ALLOW': []})
    assert '--settings' not in wb.build_args('cb')
    settings.configure(overrides={'WORKBUDDY_MCP_ALLOW': ['google-drive']})
    args = wb.build_args('cb')
    allow = json.loads(args[args.index('--settings') + 1])['permissions']['allow']
    assert allow == ['DeferExecuteTool(mcp__google-drive__*)']
    settings.configure(overrides={'WORKBUDDY_MCP_ALLOW': ['google-drive'], 'WORKBUDDY_SKIP_PERMISSIONS': True})
    assert '--settings' not in wb.build_args('cb')
    settings.configure()


def test_workbuddy_mcp_config_from_workbuddy_home(tmp_path):
    import json
    from assistant import workbuddy as wb
    home = tmp_path / 'wbhome'
    home.mkdir()
    (home / 'mcp.json').write_text(json.dumps({'mcpServers': {
        'google-drive': {'command': 'npx', 'args': ['-y', 'gd']},
        'off': {'command': 'x', 'disabled': True},
        'other': {'command': 'y'}}}), encoding='utf-8')
    settings.configure(overrides={'WORKBUDDY_HOME': str(home), 'ASSISTANT_WORK_DIR': str(tmp_path / 'ws'),
                                  'WORKBUDDY_MCP_ALLOW': ['google-drive', 'off', 'missing']})
    args = wb.build_args('cb')
    path = args[args.index('--mcp-config') + 1]
    assert list(json.load(open(path, encoding='utf-8'))['mcpServers']) == ['google-drive']   # 只带放行的、开着的
    settings.configure(overrides={'WORKBUDDY_HOME': str(home), 'ASSISTANT_WORK_DIR': str(tmp_path / 'ws'),
                                  'WORKBUDDY_MCP_ALLOW': ['off']})
    assert '--mcp-config' not in wb.build_args('cb')
    settings.configure()


def test_workbuddy_web_launch_args(tmp_path):
    import json
    from assistant import workbuddy as wb
    home = tmp_path / 'wbhome'
    home.mkdir()
    (home / 'mcp.json').write_text(json.dumps({'mcpServers': {'google-drive': {'command': 'npx'}}}), encoding='utf-8')
    out = tmp_path / 'out'
    args = wb.web_launch_args(['google-drive'], home=str(home), out_dir=str(out))
    st = json.load(open(args[args.index('--settings') + 1], encoding='utf-8'))
    assert st['permissions']['allow'] == ['DeferExecuteTool(mcp__google-drive__*)']
    assert 'google-drive' in json.load(open(args[args.index('--mcp-config') + 1], encoding='utf-8'))['mcpServers']
    assert wb.web_launch_args([], home=str(home), out_dir=str(out)) == []
