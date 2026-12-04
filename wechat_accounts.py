# -*- coding: utf-8 -*-
"""电脑上开了几个个人微信时，认清「哪个窗口是哪个号」，并让这套程序只管配置里写的那一个。

怎么认：每个微信主窗口属于一个 Weixin.exe 进程；这个进程打开着自己账号的数据库文件
（…\\<账号目录>\\db_storage\\*.db）。所以「窗口 → 进程 → 打开的数据库 → 账号」是确定的，
不靠窗口标题（两个都叫「微信」），也不靠「哪个号最近有消息」去猜。

config.py 的 WECHAT_ACCOUNT 填这套程序要管的号：微信昵称、wxid、或账号目录名都行。
  * 只开一个微信时可以不填；
  * 开了多个微信却没填、填的号没在运行、填的名字对上了多个号 —— 一律拒绝启动并列出所有号，
    宁可不启动，也不拿错号收发消息。
"""
import ctypes
import os
import re
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

MAIN_TITLES = ('微信', 'Weixin', 'WeChat')
MIN_SIDE = 300


@dataclass
class Account:
    pid: int
    hwnd: int
    account: str                  # 账号目录名（如 wxid_abc123_1a2b）
    db_root: str                  # 账号目录的上一级（xwechat_files）
    rect: Tuple[int, int, int, int] = (0, 0, 0, 0)
    wxid: str = ''
    nickname: str = ''
    remark: str = ''
    extra: Dict = field(default_factory=dict)

    def label(self):
        name = self.nickname or '（昵称未读到）'
        return f'{name}（{self.wxid or self.account}）'

    def describe(self):
        l, t, r, b = self.rect
        return (f'{self.label()}  账号目录={self.account}  进程={self.pid}  '
                f'窗口位置=({l},{t}) 大小 {r - l}×{b - t}')


# ------------------------------------------------------------------ 找窗口
def _proc_name(pid):
    try:
        import psutil
        return psutil.Process(pid).name().lower()
    except Exception:
        return ''


def main_windows():
    """所有个人微信主窗口：{pid: (hwnd, rect)}，每个进程取面积最大的那个。"""
    user32 = ctypes.windll.user32
    found = {}
    names = {}

    def cb(h, _):
        if not user32.IsWindowVisible(h):
            return True
        buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(h, buf, 256)
        if buf.value.strip() not in MAIN_TITLES:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        pid = int(pid.value)
        if pid not in names:
            names[pid] = _proc_name(pid)
        if names[pid] != 'weixin.exe':
            return True
        r = wintypes.RECT()
        user32.GetWindowRect(h, ctypes.byref(r))
        rect = (r.left, r.top, r.right, r.bottom)
        w, ht = r.right - r.left, r.bottom - r.top
        iconic = bool(user32.IsIconic(h))
        if not iconic and max(w, ht) < MIN_SIDE:
            return True
        area = 1 if iconic else w * ht
        if pid not in found or area > found[pid][2]:
            found[pid] = (int(h), rect, area)
        return True

    CB = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows(CB(cb), 0)
    return {pid: (h, rect) for pid, (h, rect, _a) in found.items()}


_DB_PATH = re.compile(r'^(?P<root>.+)[\\/](?P<acc>[^\\/]+)[\\/]db_storage[\\/]', re.I)


def accounts_from_open_files(paths):
    """进程打开的文件路径 → {(数据根目录, 账号目录名)}。"""
    out = set()
    for p in paths:
        m = _DB_PATH.match(p or '')
        if m:
            out.add((os.path.normpath(m.group('root')), m.group('acc')))
    return out


def open_file_paths(pid):
    """进程打开的文件路径。

    psutil.Process.open_files() 会对每个路径做 os.stat，遇到系统文件（C:\\$Extend\\$Deleted\\…）
    拒绝访问就整个失败（2026-12-02 本机实测），所以先用它底层的原始列表，不做 stat。
    """
    import psutil
    try:
        from psutil import _psplatform as P
        return [P.convert_dos_path(p) for p in P.cext.proc_open_files(pid)]
    except Exception:
        pass
    try:
        return [f.path for f in psutil.Process(pid).open_files()]
    except Exception:
        return []


def account_of_pid(pid):
    """进程正在用的账号 (根目录, 账号目录名)；认不出或不止一个返回 None。"""
    hits = accounts_from_open_files(open_file_paths(pid))
    return next(iter(hits)) if len(hits) == 1 else None


def wxid_of(account_dir):
    """账号目录名去掉末尾 4 位哈希后缀（和 wechatauto 的规则一致）。"""
    return re.sub(r'_\w{4}$', '', account_dir or '')


def _read_names(acc):
    """读这个号自己的昵称（要解密 contact.db，第一次几秒，之后有缓存）。"""
    try:
        from wechatauto.db import WeChatDB
        db = WeChatDB(db_dir=acc.db_root, account=acc.account)
        info = db.get_self_info() or {}
        acc.wxid = info.get('username') or acc.wxid
        acc.nickname = info.get('nick_name') or ''
        acc.remark = info.get('remark') or ''
        acc.extra['db'] = db
    except Exception as e:
        acc.extra['name_error'] = str(e)
    return acc


def running_accounts(with_names=True):
    """所有正在运行、已登录的个人微信号。"""
    out = []
    seen = set()
    for pid, (hwnd, rect) in sorted(main_windows().items()):
        hit = account_of_pid(pid)
        if not hit or hit in seen:
            continue
        seen.add(hit)
        root, acc_dir = hit
        acc = Account(pid=pid, hwnd=hwnd, account=acc_dir, db_root=root, rect=rect,
                      wxid=wxid_of(acc_dir))
        out.append(_read_names(acc) if with_names else acc)
    return out


# ------------------------------------------------------------------ 选号
def _norm(s):
    return re.sub(r'\s+', '', str(s or '')).lower()


def matches(acc, target):
    t = _norm(target)
    return bool(t) and t in {_norm(acc.account), _norm(acc.wxid), _norm(acc.nickname)} - {''}


def choose(accounts, target):
    """按 WECHAT_ACCOUNT 选号。返回 (Account, '') 或 (None, 给用户看的原因)。"""
    target = str(target or '').strip()
    listing = '\n'.join('  · ' + a.describe() for a in accounts) or '  （无）'
    if not accounts:
        return None, '没找到已登录的个人微信窗口：请先登录微信，并把主窗口打开（可以最小化，不要退出）。'
    if not target:
        if len(accounts) == 1:
            return accounts[0], ''
        return None, ('电脑上开着 %d 个微信，但 config.py 里没写这套程序管哪一个（WECHAT_ACCOUNT）。\n'
                      '正在运行的微信：\n%s\n请在配置页「微信账号」里选一个，或在 config.py 里写 '
                      "WECHAT_ACCOUNT = '昵称或 wxid'。" % (len(accounts), listing))
    hits = [a for a in accounts if matches(a, target)]
    if len(hits) == 1:
        return hits[0], ''
    if not hits:
        return None, ('config.py 里写的 WECHAT_ACCOUNT = %r 没有在运行（或没登录）。\n'
                      '正在运行的微信：\n%s' % (target, listing))
    return None, ('WECHAT_ACCOUNT = %r 同时对上了 %d 个号（昵称重名？），请改填 wxid。\n'
                  '正在运行的微信：\n%s' % (target, len(hits), listing))


# ------------------------------------------------------------------ 一个号只能被一套程序管
_held = []


def claim(acc):
    """用 Windows 命名互斥量占住这个号；已经被另一套程序占着返回 False。"""
    import win32api
    import win32event
    import winerror
    name = 'Local\\WechatBot_account_' + re.sub(r'[^0-9A-Za-z_]', '_', acc.account)
    h = win32event.CreateMutex(None, False, name)
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        win32api.CloseHandle(h)
        return False
    _held.append(h)       # 进程退出时系统自动释放
    return True


def find_window_for_account(account_dir):
    """按账号重新找主窗口（微信重启后窗口句柄会变）。找不到返回 0。"""
    for pid, (hwnd, _rect) in main_windows().items():
        hit = account_of_pid(pid)
        if hit and hit[1] == account_dir:
            return hwnd
    return 0


# ------------------------------------------------------------------ 从微信里挑人（配置页用）
def display_name(member):
    """机器人看到的名字：有备注用备注，没有用昵称（和 WxMessage.sender、聊天列表一致）。"""
    return str(member.get('remark') or member.get('nick_name') or '').strip()


def is_wecom_id(username):
    return str(username or '').lower().endswith('@openim')


def open_people_db(target):
    """配置页用：打开这套程序管的那个号的数据库（只读）。返回 (db, 错误说明)。"""
    accounts = running_accounts()
    acc, err = choose(accounts, target)
    if acc is None:
        if not accounts and not str(target or '').strip():
            try:        # 认不出窗口时和机器人一样退回自动连接
                from wechatauto.db import WeChatDB
                return WeChatDB(), ''
            except Exception as e:
                return None, '读取微信数据失败：%s' % e
        return None, err
    db = acc.extra.get('db')
    if db is None:
        return None, '读取微信数据失败：%s' % acc.extra.get('name_error', '未知原因')
    return db, ''


def search_people(db, keyword, limit=30):
    """按名字搜联系人（好友、企业微信联系人）。返回 [{name, nick, wecom}]，name 是机器人看到的名字。"""
    keyword = str(keyword or '').strip()
    if not keyword:
        return []
    out, seen = [], set()
    for c in db.search_contact(keyword) or []:
        user = str(c.get('username') or '')
        name = display_name(c)
        if not name or user.endswith('@chatroom') or name in seen:
            continue
        seen.add(name)
        out.append({'name': name, 'nick': str(c.get('nick_name') or ''), 'wecom': is_wecom_id(user)})
        if len(out) >= limit:
            break
    return out


def search_groups(db, keyword, limit=30):
    """按名字搜群（名字里含这几个字，不分大小写）。返回 [{name}]。"""
    keyword = str(keyword or '').strip().lower()
    if not keyword:
        return []
    out = []
    for g in db.get_groups() or []:
        name = str(g.get('name') or '')
        if name and keyword in name.lower():
            out.append({'name': name, 'nick': '', 'wecom': False})
            if len(out) >= limit:
                break
    return out


def prefix_group_members(db, prefixes, self_wxid=''):
    """群名以这些前缀开头的群，以及群里的成员（不含自己）。

    返回 [{group, members: [{name, nick, wecom}]}]。
    """
    prefixes = [p for p in (prefixes or []) if p]
    if not prefixes:
        return []
    out = []
    for g in db.get_groups() or []:
        gname = str(g.get('name') or '')
        if not any(gname.startswith(p) for p in prefixes):
            continue
        members = g.get('members')
        if members is None:
            members = db.get_group_members(g.get('username')) or []
        people = []
        for m in members:
            user = str(m.get('username') or '')
            name = display_name(m)
            if not name or (self_wxid and user == self_wxid):
                continue
            people.append({'name': name, 'nick': str(m.get('nick_name') or ''), 'wecom': is_wecom_id(user)})
        people.sort(key=lambda p: (not p['wecom'], p['name']))
        out.append({'group': gname, 'members': people})
    out.sort(key=lambda x: x['group'])
    return out


def list_text(accounts: Optional[List[Account]] = None):
    accounts = running_accounts() if accounts is None else accounts
    if not accounts:
        return '没找到已登录的个人微信窗口。'
    return '\n'.join('%d. %s' % (i + 1, a.describe()) for i, a in enumerate(accounts))


if __name__ == '__main__':
    print('正在识别电脑上的个人微信（第一次要几秒）……')
    print(list_text())
