# -*- coding: utf-8 -*-
"""领导任务智能体：大模型 + tool calling + 技能库。

一次任务的流程：
  领导的一批消息（已合并） → 拼上最近几轮对话 → 模型决定调用哪些工具
  → 执行工具、把结果喂回模型 → 循环直到模型给出最终答复 → 发给领导。

内置工具（所有技能共用）：回复领导、发文件给领导、读聊天记录、通知真人、
发给第三方（先登记、领导确认后才执行）。技能自己的工具在 skills/*/tools.py。
"""
import datetime as dt
import json
import logging
import os
import re
import threading

from . import settings
from .skills import load_skills

log = logging.getLogger('assistant.agent')

def _safe(name):
    return re.sub(r'[^\w一-鿿-]+', '_', name or '')[:40] or 'leader'


class ToolContext:
    """工具运行时能用到的东西。技能的 handler 第一个参数就是它。"""

    def __init__(self, agent, leader, turn):
        self.agent = agent
        self.messenger = agent.m
        self.leader = leader
        self.turn = turn
        self.replied = False

    def work_dir(self, *parts):
        return settings.work_dir(*parts)

    def allow_file(self, path):
        self.agent.allowed_files.add(os.path.abspath(path))

    def resolve_file(self, path):
        """只允许访问工作目录里的文件、或收到的附件，防止模型乱翻硬盘。"""
        p = os.path.abspath(str(path or ''))
        root = os.path.abspath(settings.work_dir())
        if not os.path.exists(p):
            raise FileNotFoundError(f'文件不存在：{path}')
        if p in self.agent.allowed_files or os.path.commonpath([p, root]) == root:
            return p
        raise PermissionError(f'不允许访问工作目录以外的文件：{path}')


class LeaderAgent:
    def __init__(self, messenger, llm_client, model, skills=None, clock=None):
        self.m = messenger
        self.client = llm_client
        self.model = model
        self.skills = load_skills() if skills is None else skills
        self.clock = clock or dt.datetime.now
        self.allowed_files = set()
        self.pending = {}        # id -> {leader, turn, contact, text, file_path}
        self._next_pending = 1
        self._turns = {}         # leader -> 第几批消息
        self._locks = {}
        self._tools = self._build_tools()

    # ------------------------------------------------------------ 工具表
    def _builtin_tools(self):
        return [
            ('reply_to_leader', '给领导回一条文字消息。', {
                'text': {'type': 'string'}}, ['text'], self._t_reply),
            ('send_file_to_leader', '把文件（生成的表格、日历文件等）发给领导。', {
                'file_path': {'type': 'string'}}, ['file_path'], self._t_send_file),
            ('read_chat_history', '读某个会话（人或群）最近的聊天记录。', {
                'contact': {'type': 'string', 'description': '微信备注/昵称/群名'},
                'limit': {'type': 'integer', 'default': 50}}, ['contact'], self._t_history),
            ('notify_owner', '给账号主人本人发提醒（可附文件），比如请他把 .ics 导入 WPS 日历、需要人工处理的事。', {
                'text': {'type': 'string'}, 'file_path': {'type': 'string'}}, ['text'], self._t_notify),
            ('send_to_contact', '给领导以外的人发文字和/或文件。会先登记为待确认，领导确认后才发。', {
                'contact': {'type': 'string'}, 'text': {'type': 'string'},
                'file_path': {'type': 'string'}}, ['contact'], self._t_send_other),
            ('confirm_and_send', '领导确认后，执行之前登记的待发送操作。', {
                'pending_id': {'type': 'integer'}}, ['pending_id'], self._t_confirm),
            ('load_skill', '读取某个技能的详细步骤。做对应任务前先读。', {
                'name': {'type': 'string'}}, ['name'], self._t_load_skill),
        ]

    def _build_tools(self):
        tools = {}
        for name, desc, props, req, fn in self._builtin_tools():
            tools[name] = ({'type': 'function', 'function': {
                'name': name, 'description': desc,
                'parameters': {'type': 'object', 'properties': props, 'required': req}}},
                lambda ctx, _fn=fn, **kw: _fn(ctx, **kw))
        for sk in self.skills:
            for t in sk.tools:
                if t['name'] in tools:
                    log.warning('工具名冲突：%s（技能 %s），已跳过', t['name'], sk.name)
                    continue
                tools[t['name']] = ({'type': 'function', 'function': {
                    'name': t['name'], 'description': f"[{sk.name}] {t['description']}",
                    'parameters': t['parameters']}}, t['handler'])
        return tools

    # ------------------------------------------------------------ 内置工具实现
    def _t_reply(self, ctx, text):
        self.m.send_text(ctx.leader, text)
        ctx.replied = True
        return '已发送'

    def _t_send_file(self, ctx, file_path):
        p = ctx.resolve_file(file_path)
        ok = self.m.send_file(ctx.leader, p)
        ctx.replied = True
        return '已发送' if ok is not False else '发送失败'

    def _t_history(self, ctx, contact, limit=50):
        text = self.m.history(contact, int(limit or 50))
        return text or f'读不到「{contact}」的聊天记录（名字不对，或本地没有记录）。'

    def _t_notify(self, ctx, text, file_path=None):
        target = settings.get('OWNER_NOTIFY_TARGET')
        if not target:
            return '没有配置 OWNER_NOTIFY_TARGET'
        fp = ctx.resolve_file(file_path) if file_path else None
        self.m.send_text(target, f'【{ctx.leader} 交代的任务】{text}')
        if fp:
            self.m.send_file(target, fp)
        return '已通知'

    def _do_send_other(self, contact, text, file_path):
        if text:
            self.m.send_text(contact, text)
        if file_path:
            self.m.send_file(contact, file_path)

    def _t_send_other(self, ctx, contact, text=None, file_path=None):
        if not text and not file_path:
            return 'text 和 file_path 至少要有一个'
        fp = ctx.resolve_file(file_path) if file_path else None
        if contact == ctx.leader:
            self._do_send_other(contact, text, fp)
            return '已发送'
        if not settings.get('AGENT_CONFIRM_BEFORE_SEND_OTHERS'):
            self._do_send_other(contact, text, fp)
            return '已发送'
        pid = self._next_pending
        self._next_pending += 1
        self.pending[pid] = {'leader': ctx.leader, 'turn': ctx.turn, 'contact': contact,
                             'text': text, 'file_path': fp}
        return (f'已登记待确认操作 #{pid}（发给 {contact}）。现在还没发。'
                f'请用 reply_to_leader 列出要发的内容并请领导确认；领导回复确认后再调用 confirm_and_send。')

    def _t_confirm(self, ctx, pending_id):
        p = self.pending.get(int(pending_id))
        if not p or p['leader'] != ctx.leader:
            return f'没有待确认操作 #{pending_id}'
        if p['turn'] >= ctx.turn:
            return '必须等领导下一条消息确认后才能发送，现在不能执行。'
        self._do_send_other(p['contact'], p['text'], p['file_path'])
        del self.pending[int(pending_id)]
        return f'已发给 {p["contact"]}'

    def _t_load_skill(self, ctx, name):
        for sk in self.skills:
            if sk.name == name:
                return sk.instructions
        return f'没有这个技能：{name}。可用：{[s.name for s in self.skills]}'

    # ------------------------------------------------------------ 对话记忆
    def _history_path(self, leader):
        return os.path.join(settings.work_dir('agent_sessions'), _safe(leader) + '.json')

    def _load_history(self, leader):
        try:
            with open(self._history_path(leader), 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return []

    def _save_history(self, leader, hist):
        keep = int(settings.get('AGENT_HISTORY_TURNS') or 10) * 2
        with open(self._history_path(leader), 'w', encoding='utf-8') as f:
            json.dump(hist[-keep:], f, ensure_ascii=False, indent=1)

    def _system_prompt(self, leader):
        now = self.clock()
        skills = '\n'.join(f'- {s.name}：{s.description}' for s in self.skills) or '（暂无）'
        pend = [f'#{k} 发给 {v["contact"]}' for k, v in self.pending.items() if v['leader'] == leader]
        return (
            f'你是账号主人的工作助理，正在微信上处理领导「{leader}」交代的任务。\n'
            f'现在是 {now:%Y-%m-%d %H:%M}（星期{"一二三四五六日"[now.weekday()]}）。\n\n'
            '工作方式：\n'
            '1. 先弄清领导要什么；信息不够、有歧义时，用 reply_to_leader 简短地问，不要猜。\n'
            '2. 做具体任务前，先 load_skill 读对应技能的步骤，按步骤做。\n'
            '3. 只根据聊天里真实出现的内容做事，不编造数据、时间、人名。\n'
            '4. 发给领导以外的任何人，都必须先经领导确认（send_to_contact 会自动登记待确认）。\n'
            '5. 做完用 reply_to_leader 简短汇报：做了什么、结果在哪、需要领导确认什么。\n'
            '6. 回复用中文，像同事在微信里说话，简洁，不要用 Markdown 标题和表格。\n'
            '7. 领导只是闲聊或说"好的""收到"之类，简单回应即可，不要调用工具。\n\n'
            f'可用技能：\n{skills}\n'
            + (f'\n当前待领导确认的操作：{"；".join(pend)}\n' if pend else '')
        )

    # ------------------------------------------------------------ 主循环
    def handle(self, leader, messages):
        lock = self._locks.setdefault(leader, threading.Lock())
        with lock:
            return self._handle(leader, messages)

    def _handle(self, leader, messages):
        turn = self._turns.get(leader, 0) + 1
        self._turns[leader] = turn
        ctx = ToolContext(self, leader, turn)
        user_text = '\n'.join(messages)
        hist = self._load_history(leader)
        convo = [{'role': 'system', 'content': self._system_prompt(leader)}] + hist + [
            {'role': 'user', 'content': user_text}]
        tool_defs = [d for d, _ in self._tools.values()]
        final = None
        max_steps = int(settings.get('AGENT_MAX_STEPS') or 12)
        for _ in range(max_steps):
            resp = self.client.chat.completions.create(
                model=self.model, messages=convo, tools=tool_defs, tool_choice='auto',
                temperature=0.2)
            msg = resp.choices[0].message
            calls = getattr(msg, 'tool_calls', None) or []
            if not calls:
                final = (msg.content or '').strip()
                if '</think>' in final:
                    final = final.split('</think>', 1)[1].strip()
                break
            convo.append({'role': 'assistant', 'content': msg.content or '', 'tool_calls': [
                {'id': c.id, 'type': 'function',
                 'function': {'name': c.function.name, 'arguments': c.function.arguments or '{}'}}
                for c in calls]})
            for c in calls:
                result = self._run_tool(ctx, c.function.name, c.function.arguments)
                log.info('工具 %s -> %s', c.function.name, str(result)[:200])
                convo.append({'role': 'tool', 'tool_call_id': c.id, 'content': str(result)[:8000]})
        else:
            final = '这个任务步骤太多，我先停在这里了，麻烦看一下要不要拆开交代。'
            log.warning('智能体达到最大步数 %d（领导 %s）', max_steps, leader)

        # 已经用 reply_to_leader 汇报过的，最终总结不再重复发
        if final and not ctx.replied:
            self.m.send_text(leader, final)
            ctx.replied = True
        hist += [{'role': 'user', 'content': user_text},
                 {'role': 'assistant', 'content': final or '（已通过工具回复）'}]
        self._save_history(leader, hist)
        return final

    def _run_tool(self, ctx, name, arguments):
        entry = self._tools.get(name)
        if not entry:
            return f'没有这个工具：{name}'
        try:
            args = json.loads(arguments or '{}')
            if not isinstance(args, dict):
                raise ValueError('参数必须是 JSON 对象')
        except Exception as e:
            return f'参数解析失败：{e}'
        try:
            return entry[1](ctx, **args)
        except TypeError as e:
            return f'参数不对：{e}'
        except Exception as e:
            log.exception('工具 %s 执行失败', name)
            return f'执行失败：{type(e).__name__}: {e}'
