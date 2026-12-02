# -*- coding: utf-8 -*-
"""上海 / 悉尼双时间。

用户的微信在上海（UTC+8，没有夏令时），领导在悉尼：
悉尼标准时间 UTC+10，夏令时 UTC+11——每年 10 月第一个星期日凌晨 2 点开始，
次年 4 月第一个星期日凌晨 3 点结束（两个切换时刻换算成 UTC 都是前一天 16:00）。

Windows 上的 Python 没有自带 IANA 时区库（要另装 tzdata），所以规则直接写在这里，
不依赖 zoneinfo。澳洲夏令时规则自 2008 年起没有变过。
"""
import datetime as dt

UTC = dt.timezone.utc
SHA = dt.timezone(dt.timedelta(hours=8), 'SHA')


def _first_sunday_utc_switch(year, month):
    """某年某月第一个星期日当地切换时刻，换算成 UTC（= 前一天 16:00 UTC）。"""
    d = dt.date(year, month, 1)
    d += dt.timedelta(days=(6 - d.weekday()) % 7)        # 第一个星期日
    return dt.datetime(d.year, d.month, d.day, tzinfo=UTC) - dt.timedelta(hours=8)


def sydney_offset_hours(ts):
    """时间戳 ts 时悉尼比 UTC 快几小时（10 或 11）。"""
    t = dt.datetime.fromtimestamp(ts, UTC)
    dst_end = _first_sunday_utc_switch(t.year, 4)       # 当年 4 月：夏令时结束
    dst_start = _first_sunday_utc_switch(t.year, 10)    # 当年 10 月：夏令时开始
    return 10 if dst_end <= t < dst_start else 11


def to_sha(ts):
    return dt.datetime.fromtimestamp(ts, SHA)


def to_syd(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone(dt.timedelta(hours=sydney_offset_hours(ts)), 'SYD'))


def dual_stamp(ts):
    """'12-02 11:00 SHA | 14:00 SYD'；悉尼已经是第二天时把日期也写上。"""
    a, b = to_sha(ts), to_syd(ts)
    syd = f'{b:%H:%M}' if b.date() == a.date() else f'{b:%m-%d %H:%M}'
    return f'{a:%m-%d %H:%M} SHA | {syd} SYD'
