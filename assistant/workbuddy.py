# -*- coding: utf-8 -*-
"""调用 WorkBuddy（腾讯 codebuddy 命令行，非交互模式 `codebuddy -p`）做重型任务。

设计要点：
  * 每个任务一个独立目录 workspace/workbuddy/<任务号>/，输入文件复制进去，
    codebuddy 就在这个目录里干活，产出的文件也放在这里；做完把新文件交给智能体发回去。
  * 全局一次只跑一个任务（排队），避免多个任务同时操作电脑。
  * 默认不开「跳过所有确认」：只放行 WORKBUDDY_ALLOWED_TOOLS 里列的工具。
    需要它执行命令/操作浏览器时，由账号主人自己在配置里放开（风险自负）。
  * 超时会把 codebuddy 及其子进程一起结束。

需要先装好并登录：npm install -g @tencent-ai/codebuddy-code，然后运行一次 codebuddy 登录。
"""
import datetime as dt
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading

from . import settings

log = logging.getLogger('assistant.workbuddy')

_LOCK = threading.Lock()
_waiting = 0
_waiting_lock = threading.Lock()
_seq = 0


class WorkBuddyError(Exception):
    pass


def find_exe():
    exe = settings.get('WORKBUDDY_COMMAND') or ''
    if exe and os.path.exists(exe):
        return exe
    for name in ([exe] if exe else []) + ['codebuddy.cmd', 'codebuddy']:
        p = shutil.which(name)
        if p:
            return p
    return None


MCP_NAME = re.compile(r'[A-Za-z0-9_.\-]{1,60}')


def mcp_allow_rules(names):
    """['google-drive'] -> ['DeferExecuteTool(mcp__google-drive__*)']；名字不合规的丢掉。"""
    out = []
    for n in names or []:
        n = str(n or '').strip()
        if MCP_NAME.fullmatch(n):
            r = 'DeferExecuteTool(mcp__%s__*)' % n
            if r not in out:
                out.append(r)
    return out


def _write_if_changed(path, text):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        old = open(path, encoding='utf-8').read() if os.path.exists(path) else None
        if old != text:
            with open(path, 'w', encoding='utf-8') as f:
                f.write(text)
        return path
    except Exception as e:
        log.warning('[助理] 写 WorkBuddy 插件配置失败：%s', e)
        return None


def web_launch_args(names, home=None, out_dir=None):
    """配置页「查看对话网页」（codebuddy --serve）也要同样放行、带上插件：
    用户在网页里接着跟专家说话时，专家用插件同样会被拒绝（2026-12-04 实机）。
    那条命令要经过 cmd，JSON 写进文件再传路径。"""
    args = []
    rules = mcp_allow_rules(names)
    if rules and out_dir:
        p = _write_if_changed(os.path.join(out_dir, 'settings.json'),
                              json.dumps({'permissions': {'allow': rules}}, indent=1))
        if p:
            args += ['--settings', p]
    mcp = mcp_config_file(names, home=home, out_dir=out_dir)
    if mcp:
        args += ['--mcp-config', mcp]
    return args


def mcp_config_file(names, home=None, out_dir=None):
    """放行的插件里、在 WorkBuddy 桌面版配置（~/.workbuddy/mcp.json）里开着的，写成一份
    --mcp-config 文件，返回路径；没有返回 None。

    codebuddy -p 不读 WorkBuddy 桌面版的插件配置（开发机实测：WorkBuddy 里配好的 google-drive，
    命令行里根本没有），所以要显式传进去。文件放在 workspace/workbuddy_mcp/，不在专家的工作目录里。"""
    names = [n for n in (names or []) if MCP_NAME.fullmatch(str(n or ''))]
    if not names:
        return None
    home = home or str(settings.get('WORKBUDDY_HOME') or '').strip() or \
        os.path.join(os.path.expanduser('~'), '.workbuddy')
    try:
        with open(os.path.join(home, 'mcp.json'), encoding='utf-8') as f:
            servers = (json.load(f) or {}).get('mcpServers') or {}
    except Exception:
        return None
    picked = {n: servers[n] for n in names
              if isinstance(servers.get(n), dict) and servers[n].get('disabled') is not True}
    if not picked:
        return None
    text = json.dumps({'mcpServers': picked}, ensure_ascii=False, indent=1)
    return _write_if_changed(os.path.join(out_dir or settings.work_dir('workbuddy_mcp'), 'mcp.json'), text)


def build_args(exe, expert=None, session_id=None, resume=False):
    """expert：workbuddy_experts.list_experts() 里的一项，给了就让 WorkBuddy 的这个专家来做。
    session_id：接着同一段对话做（第一次 --session-id 新建，之后 --resume 续上；要在同一个目录里跑）。"""
    args = [exe, '-p']
    if expert:
        args += ['--plugin-dir', expert['path'], '--agent', expert['agent']]
    if session_id:
        args += ['--resume' if resume else '--session-id', session_id]
    if settings.get('WORKBUDDY_SKIP_PERMISSIONS'):
        args.append('--dangerously-skip-permissions')
    else:
        tools = settings.get_list('WORKBUDDY_ALLOWED_TOOLS')
        args += ['--permission-mode', 'acceptEdits']
        if tools:
            args += ['--allowedTools', ','.join(tools)]
        rules = mcp_allow_rules(settings.get_list('WORKBUDDY_MCP_ALLOW'))
        if rules:
            # MCP 工具都经 DeferExecuteTool 调用；--allowedTools 对它无效（实测），要写进 settings 的
            # permissions.allow，按插件名限定，没列的插件仍然拒绝
            args += ['--settings', json.dumps({'permissions': {'allow': rules}})]
    mcp_file = mcp_config_file(settings.get_list('WORKBUDDY_MCP_ALLOW'))
    if mcp_file:
        args += ['--mcp-config', mcp_file]
    model, effort = model_effort(expert)
    if model:
        args += ['--model', model]
    if effort:
        args += ['--effort', effort]
    return args


EFFORTS = ('minimal', 'low', 'medium', 'high', 'xhigh', 'max')


def model_effort(expert=None, cfg=None):
    """这个专家用的 (模型, 思考深度)：专家单独设了用专家的，否则用通用设置；都空 = WorkBuddy 默认。
    cfg：配置页传 config 字典进来（它不走 settings）；不传读 settings。"""
    get = cfg.get if cfg is not None else settings.get
    agent = (expert or {}).get('agent') if isinstance(expert, dict) else (expert or '')
    out = []
    for per_key, all_key in (('WORKBUDDY_EXPERT_MODELS', 'WORKBUDDY_MODEL'),
                             ('WORKBUDDY_EXPERT_EFFORTS', 'WORKBUDDY_EFFORT')):
        per = get(per_key) or {}
        v = per.get(agent) if agent and isinstance(per, dict) else None
        v = str(v or get(all_key) or '').strip()
        out.append(v)
    model, effort = out
    if effort and effort not in EFFORTS:
        effort = ''
    return model, effort


def _kill_tree(proc):
    try:
        import psutil
        parent = psutil.Process(proc.pid)
        for ch in parent.children(recursive=True):
            ch.kill()
        parent.kill()
        return
    except Exception:
        pass
    if sys.platform == 'win32':
        subprocess.call(['taskkill', '/PID', str(proc.pid), '/T', '/F'],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        proc.kill()


def default_runner(args, prompt, cwd, timeout):
    """真正启动 codebuddy。返回 (退出码, stdout, stderr)；超时抛 TimeoutError。"""
    env = dict(os.environ, CODEBUDDY_SKIP_GIT_BASH_CHECK='1')
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    proc = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags)
    try:
        out, err = proc.communicate(prompt.encode('utf-8'), timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        proc.communicate()
        raise TimeoutError
    return proc.returncode, out.decode('utf-8', 'replace'), err.decode('utf-8', 'replace')


# 单元测试会替换成假的
runner = default_runner


def new_task_dir():
    global _seq
    _seq += 1
    name = f'{dt.datetime.now():%Y%m%d_%H%M%S}_{_seq}'
    return settings.work_dir('workbuddy', name)


def _snapshot(d):
    snap = {}
    for root, _dirs, files in os.walk(d):
        for f in files:
            p = os.path.join(root, f)
            try:
                snap[p] = os.path.getmtime(p)
            except OSError:
                pass
    return snap


def busy():
    """有任务在跑或在排队。"""
    with _waiting_lock:
        return _waiting > 0 or _LOCK.locked()


def _session_missing(text):
    return 'no conversation found' in (text or '').lower()


def resolve_expert(expert=None):
    """expert 传名字/英文名 → 专家；不传用配置页选的默认专家；都没有返回 None（普通 CodeBuddy）。"""
    from . import workbuddy_experts as X
    key = expert if expert else settings.get('WORKBUDDY_DEFAULT_EXPERT')
    if not key:
        return None
    e = X.find_expert(key)
    if e is None:
        names = '、'.join(X.label(x) for x in X.enabled_experts()) or '（配置页还没勾选任何专家）'
        raise WorkBuddyError(f'找不到专家「{key}」。可用的专家：{names}')
    return e


def run_task(prompt, task_dir, input_files=(), on_queued=None, expert=None,
             session_id=None, resume=False):
    """在 task_dir 里让 WorkBuddy 执行 prompt。

    expert：交给哪个 WorkBuddy 专家（名字或英文名）；不传用配置页选的默认专家。
    返回 {'text': 它的文字答复, 'files': [新生成或改动过的文件绝对路径], 'expert': 专家显示名或 ''}。
    出错抛 WorkBuddyError（消息是给人看的中文）。
    """
    if not settings.get('WORKBUDDY_ENABLE'):
        raise WorkBuddyError('WorkBuddy 没有启用（配置 WORKBUDDY_ENABLE = True 后才能用）。')
    exp = resolve_expert(expert)
    exe = find_exe() if runner is default_runner else 'codebuddy'
    if not exe:
        raise WorkBuddyError('找不到 codebuddy 命令。请先安装：npm install -g @tencent-ai/codebuddy-code，'
                             '再运行一次 codebuddy 登录。')
    os.makedirs(task_dir, exist_ok=True)
    for src in input_files:
        dst = os.path.join(task_dir, os.path.basename(src))
        if os.path.abspath(src) != os.path.abspath(dst):
            shutil.copy2(src, dst)

    full_prompt = (
        f'{prompt.strip()}\n\n'
        '【工作约定】\n'
        f'- 你的工作目录是：{task_dir}\n'
        '- 需要的输入文件都已经放在这个目录里。只在这个目录里读写文件，不要访问其他目录。\n'
        '- 生成的成品文件（表格、PPT、图片等）都保存到这个目录里，文件名要能看出内容。\n'
        '- 完成后用中文简短说明：做了什么、生成了哪些文件、有哪些不确定或需要人确认的地方。\n'
    )
    before = _snapshot(task_dir)
    timeout = float(settings.get('WORKBUDDY_TIMEOUT_SECONDS') or 900)

    global _waiting
    with _waiting_lock:
        ahead = _waiting + (1 if _LOCK.locked() else 0)
        _waiting += 1
    if ahead and on_queued:
        try:
            on_queued(ahead)
        except Exception:
            log.exception('排队通知失败')
    with _LOCK:
        with _waiting_lock:
            _waiting -= 1
        log.info('[助理] WorkBuddy 开始任务：%s（专家：%s）', task_dir, exp['name'] if exp else '默认')
        try:
            code, out, err = runner(build_args(exe, exp, session_id, resume), full_prompt, task_dir, timeout)
            # 注意：续不上时 codebuddy 退出码是 0，只在输出里写「No conversation found…」
            if resume and session_id and _session_missing(f'{out}\n{err}'[:400]):
                # 续不上（WorkBuddy 清理过旧对话）：开一段新对话重做
                log.info('[助理] WorkBuddy 对话 %s 续不上，改用新对话', session_id)
                code, out, err = runner(build_args(exe, exp, session_id, False), full_prompt, task_dir, timeout)
        except TimeoutError:
            raise WorkBuddyError(f'WorkBuddy 超过 {int(timeout)} 秒还没做完，已经停止。'
                                 f'可以把任务拆小一点再试。') from None
        except OSError as e:
            raise WorkBuddyError(f'启动 codebuddy 失败：{e}') from None

    text = (out or '').strip()
    if code != 0:
        hint = (err or text)[-600:]
        if 'Authentication required' in hint or '/login' in hint:
            raise WorkBuddyError('WorkBuddy 没有登录。请在电脑上运行一次 codebuddy，用 /login 登录后再试。')
        raise WorkBuddyError(f'WorkBuddy 执行失败（退出码 {code}）：{hint}')

    after = _snapshot(task_dir)
    files = sorted(p for p, m in after.items() if before.get(p) != m)
    log.info('[助理] WorkBuddy 完成：%d 个新文件', len(files))
    return {'text': text or '（WorkBuddy 没有文字输出）', 'files': files,
            'expert': exp['name'] if exp else ''}
