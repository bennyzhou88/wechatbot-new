# -*- coding: utf-8 -*-
"""日程：生成 .ics 文件 + 文字摘要。

后端目前只有 ics（通用日历文件）。以后接 WPS 365 开放平台或其它日历时，
在这里加一个后端，create_calendar_event 按配置 CALENDAR_BACKEND 分发即可。
"""
import datetime as dt
import os
import re
import uuid

_FORMATS = ('%Y-%m-%d %H:%M', '%Y-%m-%d %H:%M:%S', '%Y/%m/%d %H:%M', '%Y-%m-%dT%H:%M',
            '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d')

_VTIMEZONE = (
    'BEGIN:VTIMEZONE\r\nTZID:Asia/Shanghai\r\n'
    'BEGIN:STANDARD\r\nDTSTART:19700101T000000\r\nTZOFFSETFROM:+0800\r\n'
    'TZOFFSETTO:+0800\r\nTZNAME:CST\r\nEND:STANDARD\r\nEND:VTIMEZONE\r\n'
)


def parse_time(s):
    s = str(s or '').strip()
    for f in _FORMATS:
        try:
            return dt.datetime.strptime(s, f)
        except ValueError:
            continue
    raise ValueError(f'时间格式看不懂：{s!r}，请用 YYYY-MM-DD HH:MM')


def _esc(s):
    return (str(s or '').replace('\\', '\\\\').replace(';', '\\;')
            .replace(',', '\\,').replace('\r\n', '\\n').replace('\n', '\\n'))


def _fold(line):
    """iCalendar 规定每行不超过 75 字节，超出折行（续行以空格开头）。"""
    out, cur = [], b''
    for ch in line:
        b = ch.encode('utf-8')
        if len(cur) + len(b) > 74:
            out.append(cur.decode('utf-8'))
            cur = b' '
        cur += b
    out.append(cur.decode('utf-8'))
    return '\r\n'.join(out)


def build_ics(title, start, end, location='', description='', attendees=(), reminder_minutes=15,
              uid=None, now=None):
    fmt = '%Y%m%dT%H%M%S'
    now = now or dt.datetime.now()
    lines = [
        'BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//wechatbot-assistant//CN',
        'CALSCALE:GREGORIAN', 'METHOD:PUBLISH',
    ]
    body = '\r\n'.join(lines) + '\r\n' + _VTIMEZONE
    ev = [
        'BEGIN:VEVENT',
        f'UID:{uid or uuid.uuid4()}@wechatbot',
        f'DTSTAMP:{now.strftime(fmt)}',
        f'DTSTART;TZID=Asia/Shanghai:{start.strftime(fmt)}',
        f'DTEND;TZID=Asia/Shanghai:{end.strftime(fmt)}',
        f'SUMMARY:{_esc(title)}',
    ]
    if location:
        ev.append(f'LOCATION:{_esc(location)}')
    desc = description or ''
    if attendees:
        desc = (desc + '\n' if desc else '') + '参与人：' + '、'.join(attendees)
    if desc:
        ev.append(f'DESCRIPTION:{_esc(desc)}')
    if reminder_minutes and int(reminder_minutes) > 0:
        ev += ['BEGIN:VALARM', 'ACTION:DISPLAY', f'DESCRIPTION:{_esc(title)}',
               f'TRIGGER:-PT{int(reminder_minutes)}M', 'END:VALARM']
    ev.append('END:VEVENT')
    body += '\r\n'.join(_fold(x) for x in ev) + '\r\nEND:VCALENDAR\r\n'
    return body


def summary_text(title, start, end, location='', description='', attendees=()):
    wk = '一二三四五六日'[start.weekday()]
    same_day = start.date() == end.date()
    when = (f"{start:%Y-%m-%d}（周{wk}）{start:%H:%M}-{end:%H:%M}" if same_day
            else f"{start:%Y-%m-%d %H:%M} 至 {end:%Y-%m-%d %H:%M}")
    lines = [f'📅 {title}', f'时间：{when}']
    if location:
        lines.append(f'地点：{location}')
    if attendees:
        lines.append('参与人：' + '、'.join(attendees))
    if description:
        lines.append(f'事项：{description}')
    return '\n'.join(lines)


def create_calendar_event(ctx, title, start, end=None, location='', description='',
                          attendees=None, reminder_minutes=15):
    s = parse_time(start)
    e = parse_time(end) if end else s + dt.timedelta(hours=1)
    if e <= s:
        return '结束时间必须晚于开始时间。'
    attendees = [str(a).strip() for a in (attendees or []) if str(a).strip()]
    ics = build_ics(title, s, e, location, description, attendees, reminder_minutes)
    safe = re.sub(r'[\\/:*?"<>|\r\n]+', '_', title)[:40] or 'event'
    path = os.path.join(ctx.work_dir('calendar'), f'{s:%Y%m%d_%H%M}_{safe}.ics')
    with open(path, 'w', encoding='utf-8', newline='') as f:
        f.write(ics)
    ctx.allow_file(path)
    return (f'已生成日历文件：{path}\n摘要（可直接发给领导确认/发给参与人）：\n'
            + summary_text(title, s, e, location, description, attendees))


TOOLS = [
    {
        'name': 'create_calendar_event',
        'description': '生成一个日程的 .ics 日历文件和文字摘要（不会自动发给任何人）。',
        'parameters': {'type': 'object', 'properties': {
            'title': {'type': 'string'},
            'start': {'type': 'string', 'description': 'YYYY-MM-DD HH:MM'},
            'end': {'type': 'string', 'description': 'YYYY-MM-DD HH:MM，不填默认 1 小时'},
            'location': {'type': 'string'},
            'description': {'type': 'string'},
            'attendees': {'type': 'array', 'items': {'type': 'string'},
                          'description': '参与人的微信备注/昵称'},
            'reminder_minutes': {'type': 'integer', 'default': 15}},
            'required': ['title', 'start']},
        'handler': create_calendar_event,
    },
]
