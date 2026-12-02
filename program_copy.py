# -*- coding: utf-8 -*-
"""第二套程序（管另一个微信号）的创建和更新。

用法见 tools/make_copy.py。规则：
  * 程序代码（根目录的 .py 等、assistant / drivers / tools / templates / tests）：每次都覆盖成最新；
  * 可以自定义的素材（prompts / emojis / Demo_Image / data）：只补缺的，不覆盖；
  * 每个号自己的数据（workspace、记忆、论坛、日志）：不复制，各用各的；
  * config.py：第一次复制一份，端口 +1、WECHAT_ACCOUNT 清空（逼着在配置页选号）；以后不动。
副本里记一个 .copy_source.txt（主程序在哪），副本启动时如果主程序版本更新，会提醒更新。
"""
import os
import re
import shutil

CODE_DIRS = ('assistant', 'drivers', 'tools', 'templates', 'tests')
SEED_DIRS = ('prompts', 'emojis', 'Demo_Image', 'data')
PRIVATE_DIRS = ('workspace', 'CoreMemory', 'Memory_Temp', 'forum_data', 'wechatauto_logs')
SKIP_NAMES = {'config.py', 'AGENTS.md', '.stignore', '.gitignore', '.copy_source.txt'}
SKIP_DIRS = {'.git', '.stfolder', '__pycache__', '.pytest_cache'}
SOURCE_NOTE = '.copy_source.txt'


def _skip_file(name):
    return (name in SKIP_NAMES or name.endswith('.lock') or name.endswith('.tmp')
            or name.startswith('~syncthing~') or '.sync-conflict-' in name)


def _copy(src, dst, overwrite, report):
    if os.path.exists(dst) and not overwrite:
        return
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        report['copied'] += 1
    except PermissionError:
        report['busy'].append(dst)


def _walk(src_dir, dst_dir, overwrite, report):
    for root, dirs, files in os.walk(src_dir):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        rel = os.path.relpath(root, src_dir)
        for f in files:
            if _skip_file(f):
                continue
            _copy(os.path.join(root, f), os.path.join(dst_dir, rel, f), overwrite, report)


def set_config_value(text, key, value_literal):
    """把 config.py 文本里 key 那一行改成 key = value_literal（没有就追加）。"""
    pat = re.compile(r'^%s\s*=.*$' % re.escape(key), re.M)
    line = '%s = %s' % (key, value_literal)
    if pat.search(text):
        return pat.sub(lambda m: line, text, count=1)
    return text.rstrip('\n') + '\n' + line + '\n'


def read_port(config_text, default=5000):
    m = re.search(r'^PORT\s*=\s*[\'"]?(\d+)', config_text or '', re.M)
    return int(m.group(1)) if m else default


def read_version(folder):
    try:
        with open(os.path.join(folder, 'version.py'), encoding='utf-8') as f:
            m = re.search(r"VERSION\s*=\s*['\"]([^'\"]+)", f.read())
        return m.group(1) if m else ''
    except OSError:
        return ''


def make_or_update(src, dst, port=None):
    """创建或更新副本。返回报告 dict。"""
    src, dst = os.path.abspath(src), os.path.abspath(dst)
    if os.path.normcase(src) == os.path.normcase(dst):
        raise ValueError('副本文件夹不能和主程序是同一个')
    creating = not os.path.exists(os.path.join(dst, 'config.py'))
    report = {'creating': creating, 'copied': 0, 'busy': [], 'dst': dst, 'port': None}
    os.makedirs(dst, exist_ok=True)
    for name in os.listdir(src):
        p = os.path.join(src, name)
        if os.path.isfile(p) and not _skip_file(name):
            _copy(p, os.path.join(dst, name), True, report)
    for d in CODE_DIRS:
        if os.path.isdir(os.path.join(src, d)):
            _walk(os.path.join(src, d), os.path.join(dst, d), True, report)
    for d in SEED_DIRS:
        if os.path.isdir(os.path.join(src, d)):
            _walk(os.path.join(src, d), os.path.join(dst, d), False, report)
    for d in PRIVATE_DIRS:
        os.makedirs(os.path.join(dst, d), exist_ok=True)
    if creating:
        with open(os.path.join(src, 'config.py'), encoding='utf-8') as f:
            text = f.read()
        port = int(port or read_port(text) + 1)
        text = set_config_value(text, 'PORT', str(port))
        text = set_config_value(text, 'WECHAT_ACCOUNT', "''")
        with open(os.path.join(dst, 'config.py'), 'w', encoding='utf-8') as f:
            f.write(text)
        report['port'] = port
    else:
        with open(os.path.join(dst, 'config.py'), encoding='utf-8') as f:
            report['port'] = read_port(f.read())
    with open(os.path.join(dst, SOURCE_NOTE), 'w', encoding='utf-8') as f:
        f.write(src)
    return report


def outdated_notice(folder):
    """副本启动时调用：主程序版本比自己新就返回提醒文字，否则空字符串。"""
    try:
        with open(os.path.join(folder, SOURCE_NOTE), encoding='utf-8') as f:
            src = f.read().strip()
    except OSError:
        return ''
    mine, theirs = read_version(folder), read_version(src)
    if theirs and mine and theirs != mine:
        return ('这是第二套程序（v%s），主程序 %s 已经是 v%s。请先关掉本套，在命令行运行：\n'
                '  python "%s" "%s"\n更新后再启动。'
                % (mine, src, theirs, os.path.join(src, 'tools', 'make_copy.py'), folder))
    return ''
