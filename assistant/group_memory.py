# -*- coding: utf-8 -*-
"""客户群记忆（2026-12-05 用户要求，v2026.12.5.0）。

客户群（群名匹配「群消息回复」勾选的前缀）的聊天先存下来，再用 Chat 模型整理成一份「档案」，
下次客户说话时机器人就知道前面的事。

* 存在哪：``workspace/colleagues/全公司/客户群资料/<群名>/``（放在全公司共享的专家文件夹里，
  群里 @ 机器人找专家时专家能直接打开，不会因为在文件夹外面被 CodeBuddy 拒绝）。
    - ``聊天记录/2026-12.md``：原始记录，一行一条，按月一份；
    - ``档案.md``：整理好的档案（客户、进行中的事、注意事项……），记事本能改；
    - ``待整理.txt``：还没交给模型整理的新聊天。
  所有群的进度在 ``客户群资料/state.json``；配置页的「立即整理」「重新整理」写 ``requests.json``，机器人来取。
* 怎么读：第一次见到一个群，把 GROUP_MEMORY_BACKFILL_DAYS（90）天内的聊天从微信本地库读出来（纯读库，
  不动微信界面）；之后会话扫描发现这个群有新消息就追加。
* 怎么整理：旧档案 + 一段新聊天（GROUP_MEMORY_CHUNK_CHARS 字以内）→ 模型输出新档案，一段段往后滚。
  新消息攒够 GROUP_MEMORY_MIN_NEW 条、群里安静 GROUP_MEMORY_QUIET_MINUTES 分钟才整理一次。
  每次只整理一段就让出来，别的群的新消息、追加不用等。
* 用在哪：群里机器人代答时带上档案和最近的聊天（GroupDesk）；这一轮第一次转给值班同事时，最前面附上
  「进行中的事」（CustomerDesk.forward_group）；群里 @ 机器人找专家时专家也能读到（GroupAtDesk）。
"""
import collections
import datetime as dt
import json
import logging
import os
import re
import shutil
import threading
import time

from . import settings
from .group import group_matches, staff_names

log = logging.getLogger('assistant.group_memory')

ROOT_PARTS = ('colleagues', '全公司', '客户群资料')
PROFILE = '档案.md'
PROFILE_NEW = '档案.重建中.md'        # 重新整理时新档案先写这里，整理完再换掉旧的
PAGES_DIR = '.读历史'                  # 分页读历史的中间文件，读完就删
BACKFILL_PAGE = 1000
QUEUE = '待整理.txt'
STATE = 'state.json'
BOT_SENT = 'bot_sent.json'
REQUESTS = 'requests.json'
OPEN_HEADING = '## 进行中的事'
PROMPT_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           'prompts', '客户群档案.md')

_LINE_TS = re.compile(r'^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2})\]')
_THINK = re.compile(r'<think>.*?</think>', re.S)
_KIND_CN = {'image': '图片', 'video': '视频', 'location': '位置', 'merge': '聊天记录',
            'card': '名片', 'mini': '小程序'}

_FALLBACK_PROMPT = """你是公司客服团队的记录员，负责维护一个微信客户群的「客户档案」。
给你现在的档案和一段新的群聊天记录，请输出更新后的完整档案（Markdown），格式固定：

# 客户档案：群名
## 负责的同事
## 客户
（每位客户一段：称呼、常买/关心的东西、收货信息、电话、偏好或忌讳）
## 进行中的事
（每条以日期开头，写清哪位客户、什么事、现在卡在哪一步；办完的删掉）
## 注意事项
## 最近聊天要点

规则：只写聊天里明确出现的事实，不猜、不编；拿不准是谁说的就写「不确定」。
「我方」是我们自己的号，标了「（员工）」的是我们的同事，其他人是客户。
整份档案不超过 3000 字；每位客户的地址、电话各最多留最近的 5 个，新的写在后面。只输出档案本身。"""


def root_dir(work_root=None):
    if work_root:
        path = os.path.join(work_root, *ROOT_PARTS)
        os.makedirs(path, exist_ok=True)
        return path
    return settings.work_dir(*ROOT_PARTS)


def safe(name):
    return re.sub(r'[\\/:*?"<>|\s]+', '_', name or '').strip('._')[:60] or 'group'


def group_dir(name, root):
    return os.path.join(root, safe(name))


def enabled():
    return bool(settings.get('GROUP_MEMORY_ENABLE'))


def load_prompt():
    try:
        with open(PROMPT_FILE, 'r', encoding='utf-8') as f:
            return f.read().strip() or _FALLBACK_PROMPT
    except OSError:
        return _FALLBACK_PROMPT


def strip_think(text):
    text = _THINK.sub('', text or '')
    if '</think>' in text:
        text = text.split('</think>', 1)[1]
    return text.strip()


def open_items(profile):
    """档案里「## 进行中的事」下面的条目（到下一个标题为止），去掉空行和「无」。"""
    out, inside = [], False
    for line in (profile or '').splitlines():
        s = line.strip()
        if s.startswith('#'):
            inside = s.replace(' ', '').startswith(OPEN_HEADING.replace(' ', ''))
            continue
        if inside and s and s.strip('-*· （）()') not in ('无', '暂无', '没有'):
            out.append(s if s.startswith(('-', '*', '·')) else '- ' + s)
    return out


_CUSTOMER_LINE = re.compile(r'^[-*·]\s*([^：:]{1,40})[：:]\s*(.*)$')


def tidy(profile, max_customers=25):
    """小模型常把同一位客户写好几行（本机 Qwen3-8B 实测）：「## 客户」里同名的行合并（内容按逗号去重），
    太多时只留后面的 max_customers 位（模型一般把新出现的写在后面）。其它部分原样不动。"""
    lines = (profile or '').splitlines()
    out, i = [], 0
    while i < len(lines):
        out.append(lines[i])
        if lines[i].strip().replace(' ', '') != '##客户':
            i += 1
            continue
        i += 1
        order, merged, other = [], {}, []
        while i < len(lines) and not lines[i].lstrip().startswith('#'):
            m = _CUSTOMER_LINE.match(lines[i].strip())
            if m:
                name = m.group(1).strip()
                if name not in merged:
                    order.append(name)
                    merged[name] = []
                for part in re.split(r'[，,；;]', m.group(2)):
                    part = part.strip().rstrip('。')
                    if part and part not in merged[name]:
                        merged[name].append(part)
            elif lines[i].strip():
                other.append(lines[i])
            i += 1
        order = order[-max_customers:] if max_customers else order
        out += other + [f'- {n}：' + '，'.join(merged[n]) for n in order] + ['']
    return '\n'.join(out).strip()


_AT_HEAD = re.compile(r'^(?:@[^\s @]{1,40}[  ]+)+')
BOT_WHO = '我方（自动回复）'
_ITEM_DATE = re.compile(r'(?:(\d{4})[-/.年])?(\d{1,2})[-/.月](\d{1,2})日?')
STAFF_MARK = '（员工）'


def _norm_name(s):
    return ''.join(str(s or '').replace('：', ':').replace(STAFF_MARK, '').split())


def _item_date(line, now):
    """「进行中的事」一行开头的日期（2026-11-09 / 11-09 / 11月9日）；没写年份按今年，比今天还晚就算去年。"""
    m = _ITEM_DATE.search(line.lstrip('-*· ')[:16])
    if not m:
        return None
    today = dt.date.fromtimestamp(now)
    try:
        d = dt.date(int(m.group(1) or today.year), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None
    if not m.group(1) and d > today + dt.timedelta(days=1):
        d = d.replace(year=d.year - 1)
    return d


def _sections(profile):
    """[(标题行或 None, [内容行…]), …]"""
    out = [(None, [])]
    for line in (profile or '').splitlines():
        if line.lstrip().startswith('#'):
            out.append((line, []))
        else:
            out[-1][1].append(line)
    return out


def _heading_is(head, title):
    return bool(head) and head.strip().lstrip('#').replace(' ', '') == title


_CONTACT_PART = re.compile(r'^(\s*(?:收货人[/／]?地址|收货人|收货地址|地址|电话|手机号?|联系电话)\s*[：:])(.*)$')


def cap_contacts(line, n):
    """客户行里「收货人/地址：A、B、C…」「电话：…」只留最后 n 个（模型把新的写在后面；全量整理后地址会很多）。"""
    if not n or n <= 0:
        return line
    m = re.match(r'^(\s*[-*·]\s*[^：:]{1,40}[：:])(.*)$', line)
    if not m:
        return line
    parts = re.split(r'([，,；;])', m.group(2))
    for i in range(0, len(parts), 2):
        pm = _CONTACT_PART.match(parts[i])
        if not pm:
            continue
        vals = [v for v in re.split(r'[、]', pm.group(2)) if v.strip()]
        if len(vals) > n:
            parts[i] = pm.group(1) + '、'.join(vals[-n:])
    return m.group(1) + ''.join(parts)


def clean(profile, now, staff=(), open_days=None, max_contacts=None):
    """小模型整理出的档案再用代码收拾一遍（测试机实测的毛病）：
    ① 「进行中的事」里超过 open_days 天的旧事去掉（模型常把几个月前「等客户确认」一直留着），一条不剩写「无」；
    ② 「客户」里不许有员工（名字带「（员工）」、员工名单里的、我方）；
    ③ 「负责的同事」里混进来的客户（客户里有、又不是员工）去掉；
    ④ 每一段里一模一样的行只留一行。"""
    if not profile:
        return profile or ''
    if open_days is None:
        open_days = settings.get_float('GROUP_MEMORY_OPEN_DAYS')
    if max_contacts is None:
        max_contacts = int(settings.get_float('GROUP_MEMORY_MAX_ADDRESSES'))
    staff_n = {_norm_name(s) for s in (staff or ()) if _norm_name(s)}
    cutoff = dt.date.fromtimestamp(now) - dt.timedelta(days=max(0, int(open_days or 0)))
    secs = _sections(profile)

    def is_staff_text(text):
        head = text.lstrip('-*· ').strip()
        n = _norm_name(head)
        return (bool(re.match(r'^[^，,；;]{0,40}（员工）[：:]', head)) or n.startswith('我方')
                or any(n.startswith(s + ':') or n == s for s in staff_n))

    customers = set()
    for head, body in secs:
        if _heading_is(head, '客户'):
            keep = []
            for ln in body:
                m = _CUSTOMER_LINE.match(ln.strip())
                if m and is_staff_text(ln):
                    continue
                if m:
                    customers.add(_norm_name(m.group(1)))
                    ln = cap_contacts(ln, max_contacts)
                keep.append(ln)
            body[:] = keep
    for head, body in secs:
        if _heading_is(head, '进行中的事') and open_days:
            keep = [ln for ln in body
                    if not (ln.strip() and (_item_date(ln, now) or cutoff) < cutoff)]
            if not any(ln.strip() for ln in keep):
                keep = ['无']
            body[:] = keep
        elif _heading_is(head, '负责的同事'):
            for k, ln in enumerate(body):
                parts = [p.strip() for p in re.split(r'[、，,；;]', ln) if p.strip()]
                good = [p for p in parts if STAFF_MARK in p or _norm_name(p) in staff_n
                        or _norm_name(p) not in customers]
                if parts and len(good) != len(parts):
                    body[k] = '、'.join(good) or '（不确定）'
        seen, keep = set(), []
        for ln in body:
            key = ln.strip()
            if key and key in seen:
                continue
            seen.add(key)
            keep.append(ln)
        body[:] = keep
    out = []
    for head, body in secs:
        if head is not None:
            out.append(head)
        out.extend(body)
    return '\n'.join(out).strip()
# 以前机器人发的话（还没开始记「哪些是机器人发的」之前）大多是这种客服腔：不拿来当同事口气的例子
_BOTTY = re.compile(r'稍等|核实|确认一下|帮您|为您|您好|亲[，,~～！!]|～|~')


def norm_text(text):
    """比较用：去掉开头的 @某某、空白。"""
    return ''.join(_AT_HEAD.sub('', str(text or '').strip()).split())


def render(item, staff=frozenset(), bot_texts=frozenset()):
    """GetRecentItems 的一项 → 「[2026-12-05 09:48] 名字：内容」。没内容返回 ''。
    机器人自己发的（bot_texts 里有）写成「我方（自动回复）」，真人用这个号发的写「我方」。"""
    kind = item.get('kind') or 'text'
    text = ' '.join(str(item.get('text') or '').split())
    if kind == 'emotion':
        from .customer import _emoji_caption_of
        try:
            cap = _emoji_caption_of(item)
        except Exception:
            cap = ''
        content = f'[表情：{cap}]' if cap else '[表情]'
    elif kind == 'file':
        content = f"[文件 {item.get('file_name') or ''}]".replace(' ]', ']')
    elif kind == 'voice':
        content = f'[语音] {text}' if text else '[语音]'
    elif kind == 'link':
        title = re.sub(r'^\[(卡片|链接)\]\s*', '', text)
        content = f"[链接] {title} {item.get('url') or ''}".strip()
    elif kind in _KIND_CN:
        content = f'[{_KIND_CN[kind]}]'
    else:
        content = text
    if not content:
        return ''
    if len(content) > 500:
        content = content[:500] + '…'
    sender = (item.get('sender') or '').strip()
    if item.get('self'):
        who = BOT_WHO if bot_texts and norm_text(item.get('text')) in bot_texts else '我方'
    elif sender and sender in staff:
        who = f'{sender}（员工）'
    else:
        who = sender or '群成员'
    stamp = dt.datetime.fromtimestamp(item.get('time') or 0).strftime('%Y-%m-%d %H:%M')
    return f'[{stamp}] {who}：{content}'


def _key(item):
    return '%s|%s|%s' % (item.get('time') or 0, item.get('local_id'), item.get('sender') or '')


def _line_ts(line):
    m = _LINE_TS.match(line or '')
    if not m:
        return 0.0
    try:
        return time.mktime(time.strptime(m.group(1), '%Y-%m-%d %H:%M'))
    except ValueError:
        return 0.0


def chunks(lines, limit):
    """按字数切段，每段至少一行。"""
    out, cur, size = [], [], 0
    for ln in lines:
        if cur and size + len(ln) + 1 > limit:
            out.append(cur)
            cur, size = [], 0
        cur.append(ln)
        size += len(ln) + 1
    if cur:
        out.append(cur)
    return out


def _read_json(path, default):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)
    os.replace(tmp, path)


def add_request(root, action, group):
    """配置页 → 机器人：action = 'rebuild'（重新补历史、重新整理）/ 'summarize'（现在就整理；group='*' 全部）。"""
    path = os.path.join(root, REQUESTS)
    data = _read_json(path, {})
    lst = data.setdefault(action, [])
    if group not in lst:
        lst.append(group)
    _write_text(path, json.dumps(data, ensure_ascii=False))


class GroupMemory:
    def __init__(self, recent, summarize, root=None, clock=time.time, is_bot_text=None, staff=None):
        """recent(群username, since时间戳, 条数) -> GetRecentItems 的列表；
        summarize(system, user) -> 模型输出的文字（出错就抛异常）。"""
        self.recent = recent
        self.summarize = summarize
        self.root = root or root_dir()
        self.clock = clock
        self.is_bot_text = is_bot_text or (lambda t: False)
        self.staff = staff or staff_names
        self._lock = threading.RLock()
        self._state = _read_json(os.path.join(self.root, STATE), {})
        if not isinstance(self._state, dict):
            self._state = {}
        self._tail = {}                     # 群名 -> deque[(时间, 行)]，给机器人代答当上下文
        self._bot = _read_json(os.path.join(self.root, BOT_SENT), [])   # 机器人发过的话（norm_text）
        if not isinstance(self._bot, list):
            self._bot = []
        self._bot_set = set(self._bot)
        self._examples = {}                 # 群名 -> (时间, [例句])
        self._wake = threading.Event()
        self._did = ''
        self._stop = False
        self._thread = None

    # ------------------------------------------------------------ 线程
    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name='group-memory', daemon=True)
            self._thread.start()

    def stop(self):
        self._stop = True
        self._wake.set()

    def _loop(self):
        while not self._stop:
            self._wake.wait(20)
            self._wake.clear()
            if not enabled():
                continue
            try:
                while not self._stop and self.step():
                    # 还有活就接着干（每次一小步，新消息能插进来）；每整理完一段歇一会儿，读历史每页也稍歇
                    self._rest(settings.get_float('GROUP_MEMORY_REST_SECONDS')
                               if self._did == 'summarize' else 0.5)
            except Exception:
                log.exception('[助理] 客户群记忆出错')

    def _save(self):
        with self._lock:
            _write_text(os.path.join(self.root, STATE), json.dumps(self._state, ensure_ascii=False, indent=1))

    # ------------------------------------------------------------ 会话扫描
    def scan(self, rows, name_of):
        """每次会话扫描调用（几秒一次）：认出客户群、记下有没有新消息。只改内存，活交给后台线程。"""
        if not enabled():
            return
        changed = False
        with self._lock:
            for row in rows or []:
                u = row.get('username') or ''
                if not u.endswith('@chatroom'):
                    continue
                try:
                    name = name_of(u) or ''
                except Exception:
                    name = ''
                if not name or name == u or not group_matches(name):
                    continue
                st = self._state.setdefault(u, {'name': name, 'backfilled': False, 'last_time': 0,
                                                'keys': [], 'pending': 0, 'last_new': 0, 'seen': 0})
                st['name'] = name
                lt = row.get('last_time') or row.get('last_timestamp') or 0
                if lt and lt > (st.get('seen') or 0):
                    st['seen'] = lt
                    changed = True
                if not st.get('backfilled'):
                    changed = True
        if changed:
            self._wake.set()

    # ------------------------------------------------------------ 一步
    def step(self):
        """做一小步活，返回是否还有活要做。测试里直接调用。"""
        self._handle_requests()
        with self._lock:
            groups = sorted(self._state.items(), key=lambda kv: -(kv[1].get('seen') or 0))
        # ① 追加新消息（快、纯读库）
        for u, st in groups:
            if st.get('backfilled') and (st.get('seen') or 0) > (st.get('last_time') or 0):
                self.pull(u)
        now = self.clock()
        # ② 补历史：一次一页
        for u, st in groups:
            if not st.get('backfilled') and now >= (st.get('retry_at') or 0):
                self._did = 'backfill'
                self.backfill(u)
                return True
        # ③ 整理：一次一段。哪个客户群刚有人说话就先等一会儿，模型先给机器人回客户用
        busy = settings.get_float('GROUP_MEMORY_BUSY_PAUSE_SECONDS')
        if busy > 0 and any(0 <= now - (st.get('seen') or 0) < busy for _u, st in groups):
            return False
        for u, st in groups:
            if self._due(st, now):
                self._did = 'summarize'
                self.summarize_step(u)
                return True
        return False

    def _rest(self, seconds):
        end = time.time() + max(0.0, seconds)
        while not self._stop and time.time() < end:
            time.sleep(min(0.5, max(0.0, end - time.time())))

    def _handle_requests(self):
        path = os.path.join(self.root, REQUESTS)
        if not os.path.exists(path):
            return
        data = _read_json(path, {})
        try:
            os.remove(path)
        except OSError:
            pass
        with self._lock:
            for u, st in self._state.items():
                name = st.get('name')
                if name in (data.get('rebuild') or []) or '*' in (data.get('rebuild') or []):
                    st['backfilled'] = False
                    st['rebuild'] = True
                    for k in ('bf', 'retry_at', 'shadow'):
                        st.pop(k, None)
                if name in (data.get('summarize') or []) or '*' in (data.get('summarize') or []):
                    st['force'] = True
                    st.pop('retry_at', None)
        self._save()

    def _due(self, st, now):
        if not st.get('backfilled') or (st.get('pending') or 0) <= 0:
            return False
        if now < (st.get('retry_at') or 0):
            return False
        if st.get('force'):
            return True
        quiet = now - (st.get('last_new') or 0)
        if st['pending'] >= max(1, int(settings.get_float('GROUP_MEMORY_MIN_NEW'))) and \
                quiet >= settings.get_float('GROUP_MEMORY_QUIET_MINUTES') * 60:
            return True
        return st['pending'] >= 200 and quiet >= 60      # 一直有人聊：攒多了也整理

    # ------------------------------------------------------------ 读消息
    def record_bot_send(self, who, text):
        """BotMessenger.on_sent 回调：记下机器人发过的话（最多 3000 条），之后在记录里标成「自动回复」。"""
        t = norm_text(text)
        if not t or t in self._bot_set:
            return
        with self._lock:
            self._bot.append(t)
            self._bot_set.add(t)
            if len(self._bot) > 3000:
                self._bot = self._bot[-3000:]
                self._bot_set = set(self._bot)
            try:
                _write_text(os.path.join(self.root, BOT_SENT), json.dumps(self._bot, ensure_ascii=False))
            except OSError:
                pass

    def _render_pairs(self, items):
        """[(原项, (时间, 行))]，没内容的和机器人的固定应答语不要。"""
        staff = frozenset(self.staff() or ())
        bot = frozenset(self._bot_set)
        out = []
        for it in items or []:
            if it.get('self') and self.is_bot_text(it.get('text') or ''):
                continue                    # 机器人的固定应答语不记
            ln = render(it, staff, bot)
            if ln:
                out.append((it, (it.get('time') or 0, ln)))
        return out

    def _render_items(self, items):
        return [pair for _it, pair in self._render_pairs(items)]

    def _read_page(self, u, since, limit, offset):
        """recent 的一页（offset = 从最新往前跳过几条）。老的 recent 不认 offset 时只能读第一页。"""
        try:
            return self.recent(u, since, limit, offset)
        except TypeError:
            if offset:
                return []
            return self.recent(u, since, limit)

    def backfill(self, u):
        """补历史（v2026.12.5.4 起分页、可全量）：每次调用读一页（从最新往前 BACKFILL_PAGE 条），
        读完一页就让出来（别的群的新消息照样追加）；读到头了再把各页按时间拼起来，写聊天记录和待整理。
        GROUP_MEMORY_BACKFILL_DAYS = 0 表示有多早读多早（上限 GROUP_MEMORY_FULL_MAX_ROWS 条）。
        重新整理（rebuild）且已有档案时：新档案先写在「档案.重建中.md」，旧档案照常给前台/同事/专家用，
        全部整理完再换上（shadow）。"""
        with self._lock:
            st = dict(self._state.get(u) or {})
        name = st.get('name') or u
        d = group_dir(name, self.root)
        pages_dir = os.path.join(d, PAGES_DIR)
        days = settings.get_float('GROUP_MEMORY_BACKFILL_DAYS')
        full = days <= 0
        cap = max(100, int(settings.get_float('GROUP_MEMORY_FULL_MAX_ROWS' if full
                                              else 'GROUP_MEMORY_BACKFILL_MAX_ROWS')))
        bf = dict(st.get('bf') or {})
        if not bf:
            shutil.rmtree(pages_dir, ignore_errors=True)
            bf = {'since': 0 if full else int(self.clock() - days * 86400), 'offset': 0, 'last': 0,
                  'keys': [], 'count': 0, 'page': 0, 'oldest': 0, 't': 0.0}
        limit = min(BACKFILL_PAGE, cap - bf['offset'])
        t0 = time.time()
        items = []
        if limit > 0:
            try:
                items = self._read_page(u, bf['since'], limit, bf['offset']) or []
            except Exception as e:
                log.warning('[助理] 客户群「%s」读历史失败，5 分钟后再试：%s', name, e)
                with self._lock:
                    self._state[u].update(retry_at=self.clock() + 300, bf=bf)
                self._save()
                return
        if bf['page'] == 0:
            bf['last'] = max([it.get('time') or 0 for it in items] or [bf['since']])
            bf['keys'] = [_key(it) for it in items if (it.get('time') or 0) == bf['last']]
        else:   # 读的时候又来了新消息，后面的页会往后错几条：比第一页还新的不要（之后 pull 会读到）
            items = [it for it in items if (it.get('time') or 0) <= bf['last']]
        bf['t'] += time.time() - t0
        if items:
            rows = [(_key(it), ln) for it, (_ts, ln) in self._render_pairs(items)]
            bf['page'] += 1
            _write_text(os.path.join(pages_dir, 'p%05d.json' % bf['page']),
                        json.dumps(rows, ensure_ascii=False))
            bf['offset'] += limit
            bf['count'] += len(items)
            bf['oldest'] = min(it.get('time') or 0 for it in items)
            with self._lock:
                self._state[u]['bf'] = bf
            self._save()
            if bf['page'] % 10 == 0:
                log.info('[助理] 客户群「%s」读历史中：已读 %d 条，读到 %s', name, bf['count'],
                         dt.datetime.fromtimestamp(bf['oldest']).strftime('%Y-%m-%d'))
            return
        # 读到头了：各页从旧到新拼起来（页之间可能重叠几条，按 key 去重）
        seen, lines = set(), []
        try:
            files = sorted(f for f in os.listdir(pages_dir) if f.endswith('.json'))
        except OSError:
            files = []
        for fn in reversed(files):
            for key, ln in _read_json(os.path.join(pages_dir, fn), []):
                if key not in seen:
                    seen.add(key)
                    lines.append(ln)
        months = collections.OrderedDict()
        for ln in lines:
            months.setdefault(ln[1:8], []).append(ln)
        for month, lst in months.items():
            _write_text(os.path.join(d, '聊天记录', month + '.md'), '\n'.join(lst) + '\n')
        _write_text(os.path.join(d, QUEUE), ''.join(ln + '\n' for ln in lines))
        # 一条历史都没读到就不动旧档案
        shadow = bool(st.get('rebuild')) and bool(lines) and os.path.exists(os.path.join(d, PROFILE))
        try:
            os.remove(os.path.join(d, PROFILE_NEW))
        except OSError:
            pass
        if st.get('rebuild') and lines and not shadow:
            try:
                os.remove(os.path.join(d, PROFILE))
            except OSError:
                pass
        shutil.rmtree(pages_dir, ignore_errors=True)
        with self._lock:
            cur = self._state[u]
            cur.update(backfilled=True, last_time=bf['last'], pending=len(lines), force=bool(lines),
                       keys=bf['keys'], last_new=self.clock(), shadow=shadow, done_to='')
            for k in ('rebuild', 'retry_at', 'bf'):
                cur.pop(k, None)
            cur['error'] = ''
            self._tail[name] = collections.deque(((_line_ts(x), x) for x in lines[-60:]), maxlen=60)
        self._save()
        log.info('[助理] 客户群「%s」读出%s %d 条聊天（%s 起，%.0f 秒），开始%s', name,
                 '全部' if full else ' %d 天内' % int(days), len(lines),
                 lines[0][1:11] if lines else '-', bf['t'],
                 '重新整理（整理完之前旧档案照用）' if shadow else '整理档案')

    def pull(self, u):
        """读这个群上次之后的新消息，追加到聊天记录和待整理。"""
        with self._lock:
            st = dict(self._state.get(u) or {})
        name = st.get('name') or u
        last = st.get('last_time') or 0
        try:
            items = self.recent(u, max(0, last - 1), 300) or []
        except Exception as e:
            log.warning('[助理] 客户群「%s」读新消息失败：%s', name, e)
            return
        keys = set(st.get('keys') or [])
        new = [it for it in items if (it.get('time') or 0) > last
               or ((it.get('time') or 0) == last and _key(it) not in keys)]
        if not new:
            with self._lock:
                self._state[u]['last_time'] = max(last, st.get('seen') or 0)
            return
        lines = self._render_items(new)
        d = group_dir(name, self.root)
        by_month = collections.OrderedDict()
        for _ts, ln in lines:
            by_month.setdefault(ln[1:8], []).append(ln)
        for month, lst in by_month.items():
            path = os.path.join(d, '聊天记录', month + '.md')
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'a', encoding='utf-8', newline='\n') as f:
                f.write(''.join(x + '\n' for x in lst))
        if lines:
            with open(os.path.join(d, QUEUE), 'a', encoding='utf-8', newline='\n') as f:
                f.write(''.join(ln + '\n' for _ts, ln in lines))
        newest = max(it.get('time') or 0 for it in new)
        with self._lock:
            cur = self._state[u]
            cur['last_time'] = newest
            cur['keys'] = [_key(it) for it in items if (it.get('time') or 0) == newest]
            if lines:
                cur['pending'] = (cur.get('pending') or 0) + len(lines)
                cur['last_new'] = self.clock()
            tail = self._tail_of(name)
            tail.extend(lines)
        self._save()

    # ------------------------------------------------------------ 整理
    def summarize_step(self, u):
        """把待整理的最前面一段交给模型，更新档案。"""
        with self._lock:
            st = dict(self._state.get(u) or {})
        name = st.get('name') or u
        d = group_dir(name, self.root)
        qpath = os.path.join(d, QUEUE)
        try:
            with open(qpath, 'r', encoding='utf-8') as f:
                queue = [ln.rstrip('\n') for ln in f if ln.strip()]
        except OSError:
            queue = []
        if not queue:
            with self._lock:
                self._state[u].update(pending=0, force=False)
            self._save()
            return
        limit = max(1000, int(settings.get_float('GROUP_MEMORY_CHUNK_CHARS')))
        part = chunks(queue, limit)[0]
        shadow = bool(st.get('shadow'))
        target = os.path.join(d, PROFILE_NEW if shadow else PROFILE)
        profile = self._profile_at(target)
        today = dt.datetime.fromtimestamp(self.clock()).strftime('%Y-%m-%d')
        user = (f'群名：{name}\n今天：{today}\n\n【现在的档案】\n{profile or "（还没有，这是第一次整理）"}\n\n'
                f'【新的聊天记录（{part[0][1:17]} ～ {part[-1][1:17]}）】\n' + '\n'.join(part) +
                '\n\n请输出更新后的完整档案。')
        t0 = time.time()
        try:
            out = self._clean(tidy(strip_think(self.summarize(load_prompt(), user))))
            if len(out) < 20:
                raise ValueError('模型返回的内容太短：%r' % out[:50])
        except Exception as e:
            log.warning('[助理] 客户群「%s」整理档案失败，5 分钟后再试：%s', name, e)
            with self._lock:
                self._state[u].update(retry_at=self.clock() + 300, error=str(e)[:200])
            self._save()
            return
        stamp = dt.datetime.fromtimestamp(self.clock()).strftime('%Y-%m-%d %H:%M')
        out = re.sub(r'\n*最后更新[:：].*$', '', out.rstrip()) + f'\n\n最后更新：{stamp}（整理到 {part[-1][1:17]}）\n'
        _write_text(target, out)
        rest = queue[len(part):]
        # 整理期间可能又追加了新行：只去掉这次整理掉的前几行
        try:
            with open(qpath, 'r', encoding='utf-8') as f:
                now_queue = [ln.rstrip('\n') for ln in f if ln.strip()]
            if now_queue[:len(part)] == part:
                rest = now_queue[len(part):]
        except OSError:
            pass
        _write_text(qpath, ''.join(ln + '\n' for ln in rest))
        if shadow and not rest:             # 重新整理做完了：新档案换上
            os.replace(target, os.path.join(d, PROFILE))
            log.info('[助理] 客户群「%s」重新整理完成，新档案已换上', name)
        with self._lock:
            cur = self._state[u]
            cur.update(pending=len(rest), updated=self.clock(), error='', done_to=part[-1][1:17])
            cur.pop('retry_at', None)
            if not rest:
                cur['force'] = False
                cur['shadow'] = False
        self._save()
        log.info('[助理] 客户群「%s」档案已更新（%d 条，%.0f 秒，还剩 %d 条）', name, len(part),
                 time.time() - t0, len(rest))

    # ------------------------------------------------------------ 给别人用
    def _clean(self, text):
        try:
            staff = self.staff() or ()
        except Exception:
            staff = ()
        try:
            return clean(text, self.clock(), staff)
        except Exception as e:  # 收拾失败就用原样，不能因为这个丢档案
            log.warning('[助理] 收拾客户群档案出错（用原样）：%s', e)
            return text

    def _profile_at(self, path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return self._clean(f.read().strip())
        except OSError:
            return ''

    def profile(self, name):
        """档案（读的时候也收拾一遍：过了期的「进行中的事」不再给前台/值班同事/专家看）。
        重新整理期间这里仍是旧档案。"""
        return self._profile_at(os.path.join(group_dir(name, self.root), PROFILE))

    def open_items(self, name):
        return open_items(self.profile(name))

    def _tail_of(self, name):
        tail = self._tail.get(name)
        if tail is None:
            tail = collections.deque(maxlen=60)
            folder = os.path.join(group_dir(name, self.root), '聊天记录')
            try:
                files = sorted(f for f in os.listdir(folder) if f.endswith('.md'))[-2:]
            except OSError:
                files = []
            for fn in files:
                try:
                    with open(os.path.join(folder, fn), 'r', encoding='utf-8') as f:
                        for ln in f:
                            ln = ln.rstrip('\n')
                            if ln:
                                tail.append((_line_ts(ln), ln))
                except OSError:
                    pass
            self._tail[name] = tail
        return tail

    def recent_lines(self, name, before=None, n=20):
        """这个群最近的聊天（记录里的行），只要 before 之前的（不含客户刚发的这一批）。"""
        with self._lock:
            tail = list(self._tail_of(name))
        if before:
            tail = [x for x in tail if x[0] < before - 1]
        return [ln for _ts, ln in tail[-max(0, int(n)):]]

    def folder(self, name):
        return group_dir(name, self.root)

    # ------------------------------------------------------------ 同事口气的例子
    def _staff_lines(self, name, limit=200):
        """这个群记录里真人同事回的话（最近两个月）：员工名单里的人，加上这个号真人发的（不是自动回复、
        也不像以前机器人的客服腔）。只要文字、2～40 字。"""
        folder = os.path.join(group_dir(name, self.root), '聊天记录')
        try:
            files = sorted(f for f in os.listdir(folder) if f.endswith('.md'))[-2:]
        except OSError:
            return []
        out = []
        for fn in files:
            try:
                with open(os.path.join(folder, fn), 'r', encoding='utf-8') as f:
                    rows = f.read().splitlines()
            except OSError:
                continue
            for ln in rows:
                m = re.match(r'^\[[^\]]+\] ([^：]{1,60})：(.*)$', ln)
                if not m:
                    continue
                who, said = m.group(1), _AT_HEAD.sub('', m.group(2)).strip()
                if who == '我方':
                    if norm_text(said) in self._bot_set or _BOTTY.search(said):
                        continue
                elif not who.endswith('（员工）'):
                    continue
                if 2 <= len(said) <= 40 and not said.startswith('[') and '[图片' not in said:
                    out.append(said)
        return out[-limit:]

    def style_examples(self, name, n=12):
        """给客户群代答当口气参考的例句：先用这个群的，不够 6 句再从别的客户群补。缓存 10 分钟。"""
        now = time.time()
        hit = self._examples.get(name)
        if hit and now - hit[0] < 600:
            return hit[1]
        seen, picked = set(), []

        def take(lines):
            for s in reversed(lines):
                if s not in seen:
                    seen.add(s)
                    picked.append(s)
                if len(picked) >= n:
                    return

        take(self._staff_lines(name))
        if len(picked) < 6:
            with self._lock:
                others = [st.get('name') for st in self._state.values() if st.get('name') and st.get('name') != name]
            for other in others:
                take(self._staff_lines(other, limit=40))
                if len(picked) >= n:
                    break
        picked = picked[:n][::-1]
        self._examples[name] = (now, picked)
        return picked


def status(root):
    """配置页用：每个群的进度和档案。"""
    state = _read_json(os.path.join(root, STATE), {})
    out = []
    for u, st in (state.items() if isinstance(state, dict) else []):
        name = st.get('name') or u
        d = group_dir(name, root)
        try:
            with open(os.path.join(d, PROFILE), 'r', encoding='utf-8') as f:
                prof = f.read()
        except OSError:
            prof = ''
        bf = st.get('bf') or {}
        out.append({'name': name, 'backfilled': bool(st.get('backfilled')), 'pending': st.get('pending') or 0,
                    'updated': st.get('updated') or 0, 'error': st.get('error') or '', 'profile': prof,
                    'seen': st.get('seen') or 0, 'read': bf.get('count') or 0,
                    'read_to': (dt.datetime.fromtimestamp(bf['oldest']).strftime('%Y-%m-%d')
                                if bf.get('oldest') else ''),
                    'shadow': bool(st.get('shadow')), 'done_to': st.get('done_to') or ''})
    out.sort(key=lambda x: -x['seen'])
    return out


def save_profile(root, name, text):
    """配置页手改档案。只允许 state.json 里有的群。"""
    state = _read_json(os.path.join(root, STATE), {})
    names = {st.get('name') for st in state.values()} if isinstance(state, dict) else set()
    if name not in names:
        raise ValueError('没有这个群：%s' % name)
    _write_text(os.path.join(group_dir(name, root), PROFILE), (text or '').strip() + '\n')
