# -*- coding: utf-8 -*-
"""任何群里自己人 @机器人：发现、过滤、交给专家（带最近聊天和图片）、群里设提醒。用假微信。"""
import datetime as dt
import os
import sys
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from assistant import settings  # noqa: E402
from assistant.group_at import GroupAtDesk, SHARED, at_wxids, mentions_me, strip_mention  # noqa: E402
from assistant.schedule import ScheduleDesk  # noqa: E402

ME = 'wxid_bot'
G = '123@chatroom'
GN = '喵喵整理订单群'


@pytest.fixture(autouse=True)
def _cfg(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'config', types.ModuleType('config'))
    settings.configure(overrides={
        'ASSISTANT_ENABLE': True, 'GROUP_AT_ENABLE': True, 'GROUP_AT_QUIET_SECONDS': 0,
        'WORK_COLLEAGUE_LIST': ['benny'], 'GROUP_STAFF_LIST': ['美杜莎Heidi'],
        'LEADER_LIST': [], 'DUTY_COLLEAGUE_OPTIONS': [], 'CUSTOMER_FORWARD_TARGET': '',
        'ASSISTANT_WORK_DIR': str(tmp_path / 'ws')})
    yield
    settings.configure()


class Msg:
    def __init__(self, ats=()):
        self._src = ('<msgsource><atuserlist><![CDATA[%s]]></atuserlist></msgsource>' % ','.join(ats)) if ats else ''

    def _full_row(self):
        return {'source': self._src}


def item(lid, sender, text, ats=(), kind='text', t=1000, me=False):
    return {'local_id': lid, 'sender': sender, 'sender_wxid': 'wxid_' + sender, 'text': text,
            'kind': kind, 'time': t, 'self': me, 'file_name': '', '_msg': Msg(ats)}


class Msgr:
    def __init__(self):
        self.sent = []

    def send_text(self, who, text, at=None):
        self.sent.append((who, text, at))
        return True

    def send_file(self, who, path):
        self.sent.append((who, 'FILE:' + os.path.basename(path), None))
        return True


class FakeColleagues:
    def __init__(self, root):
        self.root = root
        self.calls = []

    def names_expert(self, msgs):
        return any(m.startswith('找') for m in msgs)

    def work_dir(self, who):
        return os.path.join(self.root, who)

    def handle(self, who, messages, reply=None, speaker=None, context='', files=(), passive=False):
        self.calls.append((who, messages, speaker, context, list(files)))
        reply.text('好的，学会了')
        reply.text('第二句')


def _desk(tmp_path, items, clock=1000.0):
    m = Msgr()
    col = FakeColleagues(str(tmp_path / 'col'))
    sched = ScheduleDesk(m, parse=lambda text, owner, now: {
        'is_schedule': True, 'target_type': 'self', 'target': '', 'text': '交报表', 'repeat': 'none',
        'weekdays': [], 'monthday': 0, 'time': '09:00', 'date': '2026-12-05', 'missing': ''},
        path=str(tmp_path / 's.json'), now=lambda: dt.datetime(2026, 12, 4, 14, 0))
    store = {'items': items}

    def recent(u, since, limit):
        return [x for x in store['items'] if x['time'] > since]

    def download(u, x, d):
        p = os.path.join(d, f"{x['local_id']}.jpg")
        open(p, 'wb').write(b'img')
        return p
    desk = GroupAtDesk(m, col, sched, recent, download, ME, self_names=['A0喵喵代发 澳洲直邮代购'],
                       clock=lambda: clock, sleeper=lambda s: None, spawn=lambda fn: fn())
    return desk, m, col, sched, store


def rows(t):
    return [{'username': G, 'last_time': t}, {'username': 'wxid_x', 'last_time': t}]


def test_helpers():
    assert at_wxids(Msg([ME, 'wxid_b'])) == [ME, 'wxid_b']
    assert at_wxids(Msg()) == []
    assert strip_mention('@A0喵喵代发 澳洲直邮代购 你把这份学一下', ['A0喵喵代发 澳洲直邮代购']) == '你把这份学一下'
    assert strip_mention('@小秘 提醒@张三 交表', []) == '提醒@张三 交表'.strip()


def test_staff_at_goes_to_expert_with_context(tmp_path):
    items = [item(1, '悉尼:喵喵生活管家', '[图片]', kind='image', t=990),
             item(2, '美杜莎Heidi', '这是同行的', t=995)]
    desk, m, col, _s, store = _desk(tmp_path, items)
    names = lambda u: GN  # noqa: E731
    desk.scan(rows(995), names)                       # 第一次：只记基线
    store['items'].append(item(3, 'benny', '@A0喵喵代发 澳洲直邮代购 把这份清洁表学习一下', [ME], t=1000))
    desk.scan(rows(1000), names)
    assert len(col.calls) == 1
    who, msgs, speaker, ctx, files = col.calls[0]
    assert who == SHARED and msgs == ['把这份清洁表学习一下'] and GN in speaker and 'benny' in speaker
    assert '这是同行的' in ctx and '已存成文件' in ctx and len(files) == 1 and os.path.exists(files[0])
    assert m.sent[0] == (GN, '好的，学会了', 'benny') and m.sent[1] == (GN, '第二句', None)
    desk.scan(rows(1000), names)                      # 没变化：不重复
    desk.scan(rows(1001), names)                      # 变了但还是那条：也不重复
    assert len(col.calls) == 1


def test_customer_at_and_plain_messages_ignored(tmp_path):
    desk, m, col, _s, store = _desk(tmp_path, [])
    desk.scan(rows(1), lambda u: GN)
    store['items'] += [item(5, '客户张三', '@小秘 多少钱', [ME], t=10),
                       item(6, 'benny', '大家好', t=11),
                       item(7, 'benny', '@别人 看下', ['wxid_other'], t=12)]
    desk.scan(rows(12), lambda u: GN)
    assert col.calls == [] and m.sent == []


def test_skip_legacy_group(tmp_path):
    desk, m, col, _s, store = _desk(tmp_path, [])
    desk.skip_group = lambda name: True
    desk.scan(rows(1), lambda u: GN)
    store['items'].append(item(5, 'benny', '@小秘 干活', [ME], t=10))
    desk.scan(rows(10), lambda u: GN)
    assert col.calls == []


def test_reminder_in_group_goes_back_with_at(tmp_path):
    desk, m, col, sched, store = _desk(tmp_path, [])
    desk.scan(rows(1), lambda u: GN)
    store['items'].append(item(5, 'benny', '@小秘 明天 9 点提醒我交报表', [ME], t=10))
    desk.scan(rows(10), lambda u: GN)
    assert col.calls == []
    assert m.sent[-1][0] == GN and m.sent[-1][2] == 'benny' and '提醒你：交报表' in m.sent[-1][1]
    t = sched.tasks()[0]
    sched.now = lambda: dt.datetime(2026, 12, 5, 9, 0)
    sched.tick()
    assert m.sent[-1] == (GN, '交报表', 'benny')
    assert t['kind'] == 'self'


def test_remind_everyone_no_at(tmp_path):
    desk, m, col, sched, store = _desk(tmp_path, [])
    desk.scan(rows(1), lambda u: GN)
    store['items'].append(item(5, 'benny', '@小秘 明天 9 点提醒大家交报表', [ME], t=10))
    desk.scan(rows(10), lambda u: GN)
    sched.now = lambda: dt.datetime(2026, 12, 5, 9, 0)
    sched.tick()
    assert m.sent[-1] == (GN, '交报表', None)


def test_confirm_without_at(tmp_path):
    """发给别人要确认：他在群里直接回「确认」（不 @）也认。"""
    desk, m, col, sched, store = _desk(tmp_path, [])
    sched.parse = lambda text, owner, now: {
        'is_schedule': True, 'target_type': 'person', 'target': '小李', 'text': '开会', 'repeat': 'none',
        'weekdays': [], 'monthday': 0, 'time': '09:00', 'date': '2026-12-05', 'missing': ''}
    desk.scan(rows(1), lambda u: GN)
    store['items'].append(item(5, 'benny', '@小秘 明天 9 点给小李发：开会', [ME], t=10))
    desk.scan(rows(10), lambda u: GN)
    assert '回「确认」' in m.sent[-1][1] and m.sent[-1][2] == 'benny'
    store['items'].append(item(6, 'benny', '确认', t=11))
    desk.scan(rows(11), lambda u: GN)
    assert '定好了' in m.sent[-1][1] and len(sched.tasks()) == 1

class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def _emp_desk(tmp_path, monkeypatch=None):
    settings.configure(overrides={
        'ASSISTANT_ENABLE': True, 'GROUP_AT_ENABLE': True, 'GROUP_AT_QUIET_SECONDS': 0,
        'WORK_COLLEAGUE_LIST': [], 'GROUP_STAFF_LIST': [], 'LEADER_LIST': [], 'DUTY_COLLEAGUE_OPTIONS': [],
        'CUSTOMER_FORWARD_TARGET': '', 'EMPLOYEE_GROUP_LIST': [GN], 'EMPLOYEE_GROUP_WAIT_SECONDS': 60,
        'EMPLOYEE_GROUP_MAX_WAIT_MINUTES': 5, 'GROUP_AT_ORIGINAL_MAX': 1,
        'ASSISTANT_WORK_DIR': str(tmp_path / 'ws')})
    clock = Clock(1000.0)
    m = Msgr()
    col = FakeColleagues(str(tmp_path / 'col'))
    store = {'items': []}
    clicked = []

    def recent(u, since, limit):
        return [x for x in store['items'] if x['time'] > since]

    def download(u, x, d):                      # 本机只有缩略图
        p = os.path.join(d, f"{x['local_id']}_thumb.jpg")
        open(p, 'wb').write(b't')
        return p

    def fetch(u, x, d, g):
        clicked.append(x['local_id'])
        p = os.path.join(d, f"{x['local_id']}.jpg")
        open(p, 'wb').write(b'big')
        return p
    desk = GroupAtDesk(m, col, None, recent, download, ME, clock=clock, sleeper=lambda s: None,
                       spawn=lambda fn: fn(), fetch_original=fetch)
    return desk, m, col, store, clock, clicked


def test_employee_group_archives_and_batches(tmp_path):
    desk, m, col, store, clock, clicked = _emp_desk(tmp_path)
    names = lambda u: GN  # noqa: E731
    desk.scan(rows(1), names)
    store['items'] += [item(1, '路人甲', '这个价格表大家看下', t=10),
                       item(2, '路人甲', '[图片]', kind='image', t=11),
                       item(3, '路人乙', '[图片]', kind='image', t=12)]
    desk.scan(rows(12), names)
    arch = os.path.join(col.work_dir(SHARED), '员工群资料', GN)
    day = [f for f in os.listdir(arch) if f.endswith('.md')]
    text = open(os.path.join(arch, day[0]), encoding='utf-8').read()
    assert '路人甲：这个价格表大家看下' in text and '已存成文件' in text
    assert col.calls == [] and clicked == []          # 还没停够 60 秒；存档不点界面
    clock.t += 61
    desk.scan(rows(12), names)
    assert len(col.calls) == 1
    who, msgs, speaker, ctx, files = col.calls[0]
    assert who == SHARED and '这个价格表大家看下' in msgs[0] and GN in speaker
    assert clicked == [3]                              # 只有 1 个名额，给最新那张
    assert any(f.endswith('3.jpg') for f in files)
    assert m.sent[0] == (GN, '好的，学会了', None)     # 员工群旁听：回的话不 @ 人
    store['items'].append(item(4, '路人丙', '@小秘 帮我查下', [ME], t=20))   # 员工群里人人都能 @
    desk.scan(rows(20), names)
    assert len(col.calls) == 2 and col.calls[1][1] == ['帮我查下']


def test_at_then_quote_old_images(tmp_path):
    """2026-12-04 实测：图片一小时前发的，@ 之后才接着引用「这张」「还有这张」；
    取到的文件在微信缓存目录里（不在 save_dir）。专家要拿到这两张，并知道「这张」是哪张。"""
    settings.configure(overrides={
        'ASSISTANT_ENABLE': True, 'GROUP_AT_ENABLE': True, 'GROUP_AT_QUIET_SECONDS': 25,
        'GROUP_AT_FOLLOW_MAX_SECONDS': 60, 'WORK_COLLEAGUE_LIST': [], 'GROUP_STAFF_LIST': [],
        'LEADER_LIST': [], 'DUTY_COLLEAGUE_OPTIONS': [], 'CUSTOMER_FORWARD_TARGET': '',
        'EMPLOYEE_GROUP_LIST': [GN], 'EMPLOYEE_GROUP_WAIT_SECONDS': 60, 'GROUP_AT_ORIGINAL_MAX': 0,
        'ASSISTANT_WORK_DIR': str(tmp_path / 'ws')})
    clock = Clock(10000.0)
    m = Msgr()
    col = FakeColleagues(str(tmp_path / 'col'))
    cache = tmp_path / 'wechat_cache'
    cache.mkdir()
    img7 = item(7, 'Heidi 2', '[图片]', kind='image', t=10000 - 3640)
    img8 = item(8, 'Heidi 2', '[图片]', kind='image', t=10000 - 3637)
    other = item(16, 'Heidi 2', '[图片]', kind='image', t=10000 - 1840)
    store = {'items': [img7, img8, other]}
    later = [item(18, 'benny', '[引用消息] 这张', kind='quote', t=10020),
             item(19, 'benny', '[引用消息] 还有这张', kind='quote', t=10029)]
    refs = {18: img7, 19: img8}

    def recent(u, since, limit):
        return [x for x in store['items'] if x['time'] > since]

    def download(u, x, d):                       # 真实情况：文件在微信自己的缓存里
        p = cache / f"{x['local_id']}.jpg"
        p.write_bytes(b'img')
        return str(p)

    def sleeper(s):                              # 等的时候他接着引用
        clock.t += s
        for x in list(later):
            if x['time'] <= clock.t:
                store['items'].append(x)
                later.remove(x)
    desk = GroupAtDesk(m, col, None, recent, download, ME, clock=clock, sleeper=sleeper,
                       spawn=lambda fn: fn(), quoted=lambda u, x: refs.get(x['local_id']))
    names = lambda u: GN  # noqa: E731
    desk.scan(rows(1), names)
    store['items'].append(item(17, 'benny', '@小秘 上面两张同行报价分析一下', [ME], t=10000))
    desk.scan(rows(10000), names)
    assert len(col.calls) == 1
    who, msgs, speaker, ctx, files = col.calls[0]
    assert '这张' in msgs[0] and '还有这张' in msgs[0]              # 接着说的算进任务
    assert '引用 Heidi 2' in msgs[0] and '已存成文件' in msgs[0]
    names_ = sorted(os.path.basename(f) for f in files)
    assert names_ == ['16.jpg', '7.jpg', '8.jpg']                    # 一小时前的也在
    assert all(os.path.dirname(f) != str(cache) for f in files)      # 都复制进了专家的目录
    assert '..' not in msgs[0] and '..' not in ctx
    # 员工群存档：附件复制进「附件」，不写缓存目录的相对路径
    arch = os.path.join(col.work_dir(SHARED), '员工群资料', GN)
    day = [f for f in os.listdir(arch) if f.endswith('.md')][0]
    assert '..' not in open(os.path.join(arch, day), encoding='utf-8').read()
    # 后面接着说的两句已经算进 @ 任务，员工群旁听不再交一遍
    clock.t += 120
    desk.scan(rows(10029), names)
    assert len(col.calls) == 1


def test_archive_copies_media_into_folder(tmp_path):
    desk, m, col, store, clock, clicked = _emp_desk(tmp_path)
    cache = tmp_path / 'cache'
    cache.mkdir()

    def download(u, x, d):
        p = cache / f"{x['local_id']}.jpg"
        p.write_bytes(b'big')
        return str(p)
    desk.download = download
    desk.scan(rows(1), lambda u: GN)
    store['items'].append(item(2, '路人甲', '[图片]', kind='image', t=11))
    desk.scan(rows(11), lambda u: GN)
    att = os.path.join(col.work_dir(SHARED), '员工群资料', GN, '附件')
    assert os.listdir(att) == ['2.jpg']
    md = [f for f in os.listdir(os.path.dirname(att)) if f.endswith('.md')][0]
    assert '员工群资料' in open(os.path.join(os.path.dirname(att), md), encoding='utf-8').read()


def test_group_answer_still_at_after_ack(tmp_path, monkeypatch):
    """群里 @ 它：先回的「稍等」@ 他，做完的答复也要 @ 他（以前「稍等」把 @ 用掉了）。"""
    import time as _t
    from assistant import colleague, workbuddy
    from assistant.group_at import GroupReply
    settings.configure(overrides={'ASSISTANT_WORK_DIR': str(tmp_path / 'ws'), 'WORKBUDDY_ENABLE': True,
                                  'COLLEAGUE_ACK_AFTER_SECONDS': 0.05, 'COLLEAGUE_ACK_MESSAGES': ['稍等']})

    def slow(prompt, d, **kw):
        _t.sleep(0.3)
        return {'text': '报价整理好了', 'files': [], 'expert': ''}
    monkeypatch.setattr(workbuddy, 'run_task', slow)
    m = Msgr()
    desk = colleague.ColleagueDesk(m, state_path=str(tmp_path / 'st.json'))
    desk.handle(SHARED, ['分析一下'], reply=GroupReply(m, GN, 'benny'))
    assert m.sent == [(GN, '稍等', 'benny'), (GN, '报价整理好了', 'benny')]


def test_passive_colleague_silent(tmp_path, monkeypatch):
    """旁听：专家说「不回复」就什么都不发，也不回「稍等」、不认口令。"""
    from assistant import colleague, workbuddy
    settings.configure(overrides={'ASSISTANT_WORK_DIR': str(tmp_path / 'ws'), 'WORKBUDDY_ENABLE': True,
                                  'COLLEAGUE_ACK_AFTER_SECONDS': 0.05})
    answers = ['不回复。', '这个我来，报价 120']
    monkeypatch.setattr(workbuddy, 'run_task', lambda prompt, d, **kw: {'text': answers.pop(0), 'files': [], 'expert': ''})
    m = Msgr()
    desk = colleague.ColleagueDesk(m, state_path=str(tmp_path / 'st.json'))
    from assistant.group_at import GroupReply
    desk.handle(SHARED, ['换个话题'], reply=GroupReply(m, GN, None), passive=True)
    assert m.sent == []
    desk.handle(SHARED, ['谁能报个价'], reply=GroupReply(m, GN, None), passive=True)
    assert m.sent == [(GN, '这个我来，报价 120', None)]


def test_expert_images_prefer_local_full(tmp_path):
    """给专家的图本机有大图就给大图、放进专家的文件夹；点原图超时后再读一次本地。"""
    import wxbot

    class Media:
        def __init__(self):
            self.full = {1: True, 2: False}
            self.calls = []

        def download_image(self, u, lid, save_dir=None, tier=None, shard=None):
            self.calls.append((lid, tier))
            if tier == 'full' and self.full.get(lid):
                p = os.path.join(save_dir, '%s.jpg' % lid)
                open(p, 'wb').write(b'big')
                return p
            return None

        def download_image_original(self, u, lid, save_dir=None, **kw):
            self.full[lid] = True           # 点开后原图晚一点才到，这次没等到
            return None

    w = wxbot.WeChat.__new__(wxbot.WeChat)
    w._media = Media()
    w._as_session_username = lambda who: who
    p = w.DownloadItemMedia('g@chatroom', {'kind': 'image', 'local_id': 1}, save_dir=str(tmp_path), prefer_full=True)
    assert p == os.path.join(str(tmp_path), '1.jpg')
    p = w.FetchImageOriginal('g@chatroom', {'kind': 'image', 'local_id': 2}, save_dir=str(tmp_path))
    assert p == os.path.join(str(tmp_path), '2.jpg')


def test_mention_with_space_in_name_and_newline():
    # 2026-12-04 实机：「@A0喵喵代发 澳洲直邮代购」后面是换行，名字中间有空格，以前只去掉了前半截
    name = ['A0喵喵代发 澳洲直邮代购']
    text = '@A0喵喵代发 澳洲直邮代购\n跟单文员：把这三个客户整理到 sheet'
    assert strip_mention(text, name) == '跟单文员：把这三个客户整理到 sheet'
    assert mentions_me(text, name)
    assert mentions_me('@A0喵喵代发 澳洲直邮代购\u2005在吗', name)
    assert not mentions_me('@A0喵喵代发 澳洲直邮代购的人呢', name)    # 名字后面紧跟别的字不算
    assert not mentions_me('跟单文员：整理一下', name)


def test_custom_wechat_id_prefix_removed():
    import wxbot

    class Chat:
        _wxid = '123@chatroom'
        who = '喵喵整理订单群'

    class Db:
        def nickname_map(self, refresh=False):
            return {'bennyzhou88': 'benny'}

        def get_self_info(self):
            return {'nick_name': 'A0'}

    row = {'local_id': 1, 'type': '文本', 'sender_id': 7, 'sender_username': 'bennyzhou88',
           'content': 'bennyzhou88:\n@A0喵喵代发 澳洲直邮代购\n跟单文员：整理', 'create_time': 0}
    m = wxbot.WxMessage(row, Chat(), Db(), None, 'wxid_bot', self_ids={'2'})
    assert m.content.startswith('@A0喵喵代发') and m.sender_wxid == 'bennyzhou88'
