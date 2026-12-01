# -*- coding: utf-8 -*-
"""一键更新：从 GitHub 下载这个分支的最新代码，覆盖到本机程序目录。

用法：双击程序目录里的「一键更新.bat」（或 python tools/update.py）。

会保留、绝不覆盖的东西：
  * config.py（你的配置）
  * workspace/ data/ Memory_Temp/ CoreMemory/ HistoryProfiles/ 等运行数据
  * prompts/ emojis/ 里你已有的文件（只补新增的）
每次覆盖前，把要被替换的旧文件备份到 backups/<时间>/，保留最近 5 份。
只用 Python 标准库；装了 psutil 时会检查机器人是否在运行。
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

REPO = 'bennyzhou88/wechatbot-new'
BRANCH = 'claude/intelligent-darwin-x6npz4'
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 用户数据：永不覆盖
PROTECT_FILES = {'config.py', 'chat_contexts.json', 'user_timers.json',
                 'recurring_reminders.json', '.bot_instance.lock', '.version.json',
                 'config.py.lock'}
PROTECT_DIRS = {'workspace', 'data', 'Memory_Temp', 'memory_temp', 'CoreMemory', 'core_memory',
                'HistoryProfiles', 'backups', 'forum_data', '__pycache__', '.git', 'libs'}
# 用户可能改过/自己加过：已有的不动，只补新的
ADD_ONLY_DIRS = {'prompts', 'emojis'}
KEEP_BACKUPS = 5
UA = {'User-Agent': 'wechatbot-updater'}


def say(msg=''):
    print(msg, flush=True)


def fetch(url, timeout=60):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def latest_commit():
    """最新提交的 sha / 说明 / 时间。拿不到返回 None（照样可以更新，只是没法判断是否最新）。"""
    try:
        data = json.loads(fetch(f'https://api.github.com/repos/{REPO}/commits/{BRANCH}', 20))
        return {'sha': data['sha'],
                'message': (data['commit']['message'] or '').splitlines()[0],
                'date': data['commit']['committer']['date']}
    except Exception as e:
        say(f'（查询最新版本信息失败：{e}，继续下载）')
        return None


def load_version():
    try:
        with open(os.path.join(ROOT, '.version.json'), 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def running_processes():
    """本目录下正在跑的 bot.py / config_editor.py 进程。没装 psutil 就跳过检查。"""
    try:
        import psutil
    except ImportError:
        return []
    found = []
    root = os.path.normcase(os.path.abspath(ROOT))
    targets = {os.path.normcase(os.path.join(root, n)) for n in ('bot.py', 'config_editor.py')}
    me = {os.getpid(), os.getppid()}
    for p in psutil.process_iter(['pid', 'name', 'cmdline', 'cwd']):
        try:
            if p.pid in me:
                continue
            # 只认 python 进程，且某个参数就是本目录下的 bot.py / config_editor.py
            if 'python' not in (p.info.get('name') or '').lower():
                continue
            cwd = p.info.get('cwd') or ''
            for arg in (p.info.get('cmdline') or [])[1:]:
                full = arg if os.path.isabs(arg) else os.path.join(cwd, arg)
                if os.path.normcase(os.path.abspath(full)) in targets:
                    found.append(p)
                    break
        except Exception:
            continue
    return found


def ensure_stopped(assume_yes=False):
    procs = running_processes()
    if not procs:
        return True
    say('检测到机器人或配置网页正在运行：')
    for p in procs:
        say(f'  - 进程 {p.pid}：{" ".join(p.info.get("cmdline") or [])[:100]}')
    ans = 'y' if assume_yes else input('更新前需要先关掉它们。现在自动关闭吗？(Y/N) ').strip().lower()
    if ans not in ('y', 'yes', '是'):
        say('已取消更新。请先关掉机器人和配置网页的窗口，再重新运行一键更新。')
        return False
    for p in procs:
        try:
            p.terminate()
        except Exception:
            pass
    time.sleep(2)
    for p in procs:
        try:
            if p.is_running():
                p.kill()
        except Exception:
            pass
    say('已关闭。')
    return True


def _digest(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 16), b''):
            h.update(chunk)
    return h.hexdigest()


def plan_changes(src_root, dst_root):
    """对比新旧文件，返回 [(相对路径, 'new'|'changed')]。"""
    changes = []
    for dirpath, dirnames, filenames in os.walk(src_root):
        rel_dir = os.path.relpath(dirpath, src_root)
        top = '' if rel_dir == '.' else rel_dir.split(os.sep)[0]
        if top in PROTECT_DIRS:
            dirnames[:] = []
            continue
        dirnames[:] = [d for d in dirnames if not (rel_dir == '.' and d in PROTECT_DIRS)]
        for name in filenames:
            rel = os.path.normpath(os.path.join(rel_dir, name))
            if rel in PROTECT_FILES:
                continue
            src = os.path.join(src_root, rel)
            dst = os.path.join(dst_root, rel)
            if not os.path.exists(dst):
                changes.append((rel, 'new'))
            elif top in ADD_ONLY_DIRS:
                continue
            elif _digest(src) != _digest(dst):
                changes.append((rel, 'changed'))
    return changes


def prune_backups(backup_base):
    try:
        dirs = sorted(d for d in os.listdir(backup_base) if os.path.isdir(os.path.join(backup_base, d)))
        for d in dirs[:-KEEP_BACKUPS]:
            shutil.rmtree(os.path.join(backup_base, d), ignore_errors=True)
    except FileNotFoundError:
        pass


def apply_changes(src_root, dst_root, changes):
    stamp = time.strftime('%Y%m%d-%H%M%S')
    backup_base = os.path.join(dst_root, 'backups')
    backup_dir = os.path.join(backup_base, stamp)
    backed = 0
    for rel, kind in changes:
        src = os.path.join(src_root, rel)
        dst = os.path.join(dst_root, rel)
        if kind == 'changed':
            b = os.path.join(backup_dir, rel)
            os.makedirs(os.path.dirname(b), exist_ok=True)
            shutil.copy2(dst, b)
            backed += 1
        os.makedirs(os.path.dirname(dst) or dst_root, exist_ok=True)
        shutil.copy2(src, dst)
    if backed:
        prune_backups(backup_base)
    return backup_dir if backed else None


def update(force=False, assume_yes=False, zip_url=None):
    say('=' * 50)
    say(' 微信机器人 · 一键更新')
    say(f' 程序目录：{ROOT}')
    say('=' * 50)

    info = latest_commit()
    local = load_version()
    if info:
        say(f'最新版本：{info["message"]}（{info["date"][:10]}）')
        if not force and local.get('sha') == info['sha']:
            say('你已经是最新版本，不需要更新。')
            return 0

    if not ensure_stopped(assume_yes):
        return 1

    url = zip_url or f'https://codeload.github.com/{REPO}/zip/refs/heads/{BRANCH}'
    say('正在下载最新代码……')
    try:
        blob = fetch(url, timeout=180)
    except Exception as e:
        say(f'下载失败：{e}')
        say('请检查网络（能不能打开 github.com），稍后再试。你的程序没有被改动。')
        return 1
    say(f'下载完成（{len(blob) / 1024 / 1024:.1f} MB），正在比对文件……')

    tmp = tempfile.mkdtemp(prefix='wechatbot-update-')
    try:
        zpath = os.path.join(tmp, 'src.zip')
        with open(zpath, 'wb') as f:
            f.write(blob)
        with zipfile.ZipFile(zpath) as z:
            z.extractall(os.path.join(tmp, 'x'))
        tops = os.listdir(os.path.join(tmp, 'x'))
        if len(tops) != 1:
            say('下载的压缩包结构不对，已取消。你的程序没有被改动。')
            return 1
        src_root = os.path.join(tmp, 'x', tops[0])
        if not os.path.exists(os.path.join(src_root, 'bot.py')):
            say('下载的内容里没有 bot.py，已取消。你的程序没有被改动。')
            return 1

        changes = plan_changes(src_root, ROOT)
        req_changed = any(rel == 'requirements.txt' for rel, _ in changes)
        if not changes:
            say('文件都已经是最新的。')
        else:
            backup_dir = apply_changes(src_root, ROOT, changes)
            say(f'已更新 {len(changes)} 个文件：')
            for rel, kind in changes[:25]:
                say(f'  {"新增" if kind == "new" else "更新"}  {rel}')
            if len(changes) > 25:
                say(f'  ……另有 {len(changes) - 25} 个')
            if backup_dir:
                say(f'被替换的旧文件已备份到：{backup_dir}')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    if changes and req_changed:
        say('依赖列表有变化，正在安装新依赖（可能要一两分钟）……')
        r = subprocess.run([sys.executable, '-m', 'pip', 'install', '-r',
                            os.path.join(ROOT, 'requirements.txt')])
        if r.returncode != 0:
            say('⚠️ 依赖安装没有成功，请把上面的报错截图发给开发者。')

    if info:
        with open(os.path.join(ROOT, '.version.json'), 'w', encoding='utf-8') as f:
            json.dump({**info, 'updated_at': time.strftime('%Y-%m-%d %H:%M:%S')}, f,
                      ensure_ascii=False, indent=1)
    say('')
    say('✅ 更新完成。你的 config.py 和聊天数据都没有动。')
    say('   现在可以双击 Run.exe 重新启动。')
    return 0


if __name__ == '__main__':
    args = set(sys.argv[1:])
    code = update(force='--force' in args, assume_yes='--yes' in args)
    sys.exit(code)
