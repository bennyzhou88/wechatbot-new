# -*- coding: utf-8 -*-
"""定时任务：提醒自己、定时给别人发、确认/取消、查看、错过补发、重复。用假模型、假时钟、假微信。"""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from assistant import settings  # noqa: E402
from assistant.schedule import ScheduleDesk, describe_repeat, looks_like_schedule, next_time  # noqa: E402


class Msgr:
    def __init__(self):
        self.sent = []
        self.fail = set()

    def send_text(self, who, text, at=None):
        self.sent.append((who, text))
        return who not in self.fail


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def _desk(tmp_path, parsed, people=('小李',), groups=('澳洲订单群',)):
    clock = Clock(dt.datetime(2026, 12, 3, 14, 0))     # 周四下午 2 点
    m = Msgr()
    calls = []

    def parse(text, owner, now):
        calls.append(text)
        return parsed.pop(0)

    def find(name, kind):
        pool = groups if kind == 'group' else people
        return [(p, p) for p in pool if name.lower() in p.lower()]
    d = ScheduleDesk(m, parse=parse, find=find, path=str(tmp_path / 's.json'), now=clock)
    return d, m, clock, calls


def _p(**kw):
    base = {'is_schedule': True, 'target_type': 'self', 'target': '', 'text': '', 'repeat': 'none',
            'weekdays': [], 'monthday': 0, 'time': '', 'date': '', 'missing': ''}
    base.update(kw)
    return base


def test_remind_self_then_fire(tmp_path):
    d, m, clock, _ = _desk(tmp_path, [_p(text='给客户回电话', time='15:00', date='2026-12-03')])
    assert d.handle('benny', ['[2026-12-03 Thursday 14:00:00] 下午 3 点提醒我给客户回电话'])
    assert m.sent[-1][0] == 'benny' and '今天 15:00 提醒你：给客户回电话' in m.sent[-1][1] and '编号 1' in m.sent[-1][1]
    d.tick()
    assert len(m.sent) == 1                      # 还没到点
    clock.t = dt.datetime(2026, 12, 3, 15, 0, 5)
    d.tick()
    assert m.sent[-1] == ('benny', '给客户回电话')    # 格式 C：只发内容
    assert d.tasks() == []
    d.tick()
    assert len(m.sent) == 2                      # 不重复发


def test_send_to_other_needs_confirm_and_cancel(tmp_path):
    d, m, clock, _ = _desk(tmp_path, [_p(target_type='person', target='小李', text='记得交报价单',
                                         time='09:00', date='2026-12-04'),
                                      _p(target_type='person', target='小李', text='记得交报价单',
                                         time='09:00', date='2026-12-04')])
    assert d.handle('benny', ['明天 9 点给小李发：记得交报价单'])
    assert '明天 09:00 给「小李」发：记得交报价单' in m.sent[-1][1] and '回「确认」' in m.sent[-1][1]
    assert d.tasks() == [] and d.has_pending('benny') and d.is_reply_word('[2026-12-03 Thursday 14:00:00] 确认')
    assert d.handle('benny', ['取消'])
    assert m.sent[-1][1] == '好的，这条不定了。' and not d.has_pending('benny')
    d.handle('benny', ['明天 9 点给小李发：记得交报价单'])
    assert d.handle('benny', ['确认'])
    assert '定好了（编号 1）' in m.sent[-1][1]
    clock.t = dt.datetime(2026, 12, 4, 9, 0)
    d.tick()
    assert m.sent[-1] == ('小李', '记得交报价单')


def test_unknown_person_asks(tmp_path):
    d, m, _, _ = _desk(tmp_path, [_p(target_type='person', target='老王', text='开会', time='09:00', date='2026-12-04')],
                       people=('小李', '李总'))
    d.handle('benny', ['明天 9 点给老王发：开会'])
    assert '找不到名字里有「老王」的人' in m.sent[-1][1] and not d.has_pending('benny')


def test_fuzzy_name_choose_by_number(tmp_path):
    p = dict(target_type='person', target='heidi', text='开会', time='09:00', date='2026-12-04')
    d, m, clock, _ = _desk(tmp_path, [_p(**p), _p(**p), _p(**p)],
                           people=('Heidi', 'Heidi 2', '美杜莎Heidi', '小李'))
    d.handle('benny', ['明天 9 点给heidi发：开会'])
    ask = m.sent[-1][1]
    assert '找到 3 个名字里有「heidi」的人' in ask and '1. Heidi\n2. Heidi 2\n3. 美杜莎Heidi' in ask
    assert d.has_pending('benny') and d.is_reply_word('2') and d.tasks() == []
    assert d.handle('benny', ['5'])                      # 超出范围：提示，不定
    assert '1 到 3' in m.sent[-1][1]
    assert d.handle('benny', ['3'])
    assert '给「美杜莎Heidi」发：开会' in m.sent[-1][1] and '回「确认」' in m.sent[-1][1]
    assert d.handle('benny', ['确认']) and d.tasks()[0]['target'] == '美杜莎Heidi'
    # 回完整名字也行；回「取消」不定
    d.handle('benny', ['明天 9 点给heidi发：开会'])
    assert d.handle('benny', ['Heidi 2']) and '给「Heidi 2」发' in m.sent[-1][1]
    d.handle('benny', ['取消'])
    d.handle('benny', ['明天 9 点给heidi发：开会'])
    assert d.handle('benny', ['取消']) and m.sent[-1][1] == '好的，这条不定了。'
    assert len(d.tasks()) == 1 and not d.has_pending('benny')


def test_missing_time_gives_hints(tmp_path):
    d, m, _, _ = _desk(tmp_path, [_p(text='开会', missing='time')])
    assert d.handle('benny', ['提醒我开会'])
    assert '要几点' in m.sent[-1][1] and '30 分钟后提醒我开会' in m.sent[-1][1]


def test_not_schedule_falls_through(tmp_path):
    d, m, _, calls = _desk(tmp_path, [_p(is_schedule=False)])
    assert not d.handle('benny', ['帮我整理个表格'])          # 不像定时：连模型都不问
    assert calls == []
    assert not d.handle('benny', ['明天给客户发的报价单帮我做一下'])  # 像，但模型说不是
    assert m.sent == []


def test_list_cancel_help(tmp_path):
    d, m, _, _ = _desk(tmp_path, [_p(text='对账', repeat='weekly', weekdays=[1], time='09:00'),
                                  _p(text='开会', time='16:00', date='2026-12-03')])
    d.handle('benny', ['每周一 9 点提醒我对账'])
    assert '每周一 09:00（第一次 12 月 7 日（周一） 09:00）' in m.sent[-1][1]
    d.handle('benny', ['4 点提醒我开会'])
    d.handle('benny', ['我的定时'])
    text = m.sent[-1][1]
    assert '1. 每周一 09:00 提醒自己：对账' in text and '2. 12-03 16:00 提醒自己：开会' in text
    assert d.handle('benny', ['取消定时 2']) and '编号 2 取消了' in m.sent[-1][1]
    assert d.handle('小王', ['取消定时 1']) and '没有编号 1' in m.sent[-1][1]   # 只能取消自己的
    assert len(d.tasks()) == 1
    assert d.handle('benny', ['定时帮助']) and '给别人发' in m.sent[-1][1]


def test_missed_then_resend_and_failed_notice(tmp_path):
    d, m, clock, _ = _desk(tmp_path, [_p(target_type='group', target='澳洲订单群', text='请确认订单',
                                         time='15:00', date='2026-12-03'),
                                      _p(target_type='person', target='小李', text='在吗',
                                         time='16:00', date='2026-12-03')])
    d.handle('benny', ['3 点在「澳洲订单群」发：请确认订单'])
    assert '在群「澳洲订单群」里发' in m.sent[-1][1]
    d.handle('benny', ['确认'])
    clock.t = dt.datetime(2026, 12, 3, 16, 0)       # 晚了 1 小时（机器人没开着）
    d.tick()
    assert m.sent[-1][0] == 'benny' and '没发出去' in m.sent[-1][1] and '补发 1' in m.sent[-1][1]
    assert not any(w == '澳洲订单群' for w, _ in m.sent)
    assert d.handle('benny', ['补发 1'])
    assert ('澳洲订单群', '请确认订单') in m.sent and d.tasks() == []
    # 发送失败：告诉设的人
    m.fail.add('小李')
    clock.t = dt.datetime(2026, 12, 3, 15, 30)
    d.handle('benny', ['4 点给小李发：在吗'])
    d.handle('benny', ['确认'])
    clock.t = dt.datetime(2026, 12, 3, 16, 0)
    d.tick()
    assert m.sent[-1][0] == 'benny' and '没发出去' in m.sent[-1][1]


def test_recurring_advances_and_survives_reload(tmp_path):
    d, m, clock, _ = _desk(tmp_path, [_p(text='写日报', repeat='workday', time='18:00')])
    d.handle('benny', ['工作日 6 点提醒我写日报'])
    assert d.tasks()[0]['next'] == '2026-12-03 18:00'
    clock.t = dt.datetime(2026, 12, 3, 18, 0)        # 周四
    d.tick()
    assert m.sent[-1] == ('benny', '写日报')
    clock.t = dt.datetime(2026, 12, 4, 18, 0)        # 周五
    d.tick()
    assert m.sent[-1] == ('benny', '写日报')
    assert d.tasks()[0]['next'] == '2026-12-07 18:00'  # 跳过周末到周一
    d2 = ScheduleDesk(Msgr(), path=str(tmp_path / 's.json'), now=clock)  # 重启后还在
    assert len(d2.tasks()) == 1


def test_helpers():
    assert looks_like_schedule('下午三点提醒我开会')
    assert looks_like_schedule('明天 9 点给小李发：记得交表')
    assert not looks_like_schedule('帮我把两个表格合并')
    rep = {'kind': 'monthly', 'monthday': 31, 'time': '09:00'}
    assert next_time(rep, dt.datetime(2026, 2, 1)) == dt.datetime(2026, 2, 28, 9, 0)
    assert describe_repeat({'kind': 'weekly', 'weekdays': [1, 3]}) == '每周一、三'
    assert settings.DEFAULTS['SCHEDULE_LATE_GRACE_MINUTES'] == 30


def test_every_hours_with_and_without_window(tmp_path):
    # 下午 2 点说「每隔 2 小时提醒我喝水」：4 点第一次，之后 6 点、8 点……（不限白天）
    d, m, clock, _ = _desk(tmp_path, [_p(text='喝水', repeat='hours', every=2),
                                      _p(text='看订单', repeat='hours', every=1.5, window=['09:00', '12:00'])])
    d.handle('benny', ['每隔 2 小时提醒我喝水'])
    assert '每隔 2 小时（第一次 今天 16:00）' in m.sent[-1][1]
    clock.t = dt.datetime(2026, 12, 3, 16, 0)
    d.tick()
    assert m.sent[-1] == ('benny', '喝水') and d.tasks()[0]['next'] == '2026-12-03 18:00'
    clock.t = dt.datetime(2026, 12, 3, 19, 0)            # 18 点那次晚了 1 小时（超过 30 分钟宽限，不发）
    d.tick()
    assert d.tasks()[0]['next'] == '2026-12-03 20:00'     # 错过的不补、接着按格子走
    # 只在 9～12 点每隔 1.5 小时：9:00、10:30、12:00，然后第二天 9:00
    d.handle('benny', ['每天 9 点到 12 点每隔一个半小时提醒我看订单'])
    assert '每天 09:00～12:00 每隔 1.5 小时（第一次 明天 09:00）' in m.sent[-1][1]
    t2 = [t for t in d.tasks() if t['text'] == '看订单'][0]
    assert t2['next'] == '2026-12-04 09:00'
    for now, nxt in [((4, 9, 0), '2026-12-04 10:30'), ((4, 10, 30), '2026-12-04 12:00'), ((4, 12, 0), '2026-12-05 09:00')]:
        clock.t = dt.datetime(2026, 12, *now)
        d.tick()
        assert [t for t in d.tasks() if t['text'] == '看订单'][0]['next'] == nxt


def test_every_days_until_end_date(tmp_path):
    d, m, clock, _ = _desk(tmp_path, [_p(text='对账', repeat='days', every=3, time='10:00', until='2026-12-10'),
                                      _p(text='x', repeat='daily', time='10:00', until='2026-12-01'),
                                      _p(text='y', repeat='hours', every=0.2)])
    d.handle('benny', ['每隔 3 天 10 点提醒我对账，到 12 月 10 号为止'])
    assert '每隔 3 天 10:00，到 12-10 为止（第一次 明天 10:00）' in m.sent[-1][1]
    clock.t = dt.datetime(2026, 12, 4, 10, 0)
    d.tick()
    assert d.tasks()[0]['next'] == '2026-12-07 10:00'
    clock.t = dt.datetime(2026, 12, 7, 10, 0)
    d.tick()
    assert d.tasks()[0]['next'] == '2026-12-10 10:00'     # 结束那天当天还提醒
    d.handle('benny', ['我的定时'])
    assert '每隔 3 天 10:00，到 12-10 为止 提醒自己：对账' in m.sent[-1][1]
    clock.t = dt.datetime(2026, 12, 10, 10, 0)
    d.tick()
    assert m.sent[-2] == ('benny', '对账') and '结束了' in m.sent[-1][1] and d.tasks() == []
    d.handle('benny', ['每天 10 点提醒我 x 到 12 月 1 号'])
    assert '已经过了' in m.sent[-1][1] and d.tasks() == []
    d.handle('benny', ['每隔 10 分钟提醒我 y'])
    assert '最短每隔半小时' in m.sent[-1][1]


def test_interval_helpers():
    assert looks_like_schedule('每隔两小时在「澳洲订单群」发：记得回客户')
    rep = {'kind': 'days', 'every': 2, 'time': '09:00', 'start': '2026-12-01'}
    assert next_time(rep, dt.datetime(2026, 12, 4, 8)) == dt.datetime(2026, 12, 5, 9, 0)
    assert describe_repeat({'kind': 'hours', 'every': 0.5}) == '每隔 30 分钟'
    assert describe_repeat({'kind': 'days', 'every': 2}) == '每隔 2 天'

def test_interval_start_already_passed(tmp_path):
    # 下午 2 点说的，模型把日期写成今天、钟点已经过了：不报「已经过了」
    d, m, clock, _ = _desk(tmp_path, [_p(text='对账', repeat='days', every=3, time='10:00', date='2026-12-03'),
                                      _p(text='截单', repeat='days', every=2, time=None, window=['20:00', '20:00'],
                                         date='2026-12-04'),
                                      _p(text='看群', repeat='hours', every=2, time='09:00', date='2026-12-03')])
    d.handle('benny', ['每隔3天上午10点提醒我对账'])
    assert '每隔 3 天 10:00（第一次 明天 10:00）' in m.sent[-1][1]
    d.handle('benny', ['隔一天晚上8点提醒我截单'])           # 本机 Qwen3 把时间写进了 window
    assert '每隔 2 天 20:00（第一次 明天 20:00）' in m.sent[-1][1]
    d.handle('benny', ['从9点开始每隔2小时提醒我看群'])
    assert '每隔 2 小时（第一次 今天 15:00）' in m.sent[-1][1]