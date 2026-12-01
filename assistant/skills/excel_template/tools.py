# -*- coding: utf-8 -*-
"""Excel 模板库与填表工具。

模板库：<工作目录>/templates/ 下存模板副本，index.json 记名字、表头、最近使用时间。
生成的表格放在 <工作目录>/output/。
"""
import copy
import datetime as dt
import json
import os
import re
import shutil

from openpyxl import Workbook, load_workbook

_HEADER_SCAN_ROWS = 15
_NORM = re.compile(r'[\s:：*（）()\[\]【】]')


def _norm(s):
    return _NORM.sub('', str(s or '')).lower()


def _safe_name(name):
    name = re.sub(r'[\\/:*?"<>|\r\n]+', '_', str(name or '').strip())
    return name[:60] or 'untitled'


# ---------------------------------------------------------------- 模板库
def _index_path(ctx):
    return os.path.join(ctx.work_dir('templates'), 'index.json')


def _load_index(ctx):
    try:
        with open(_index_path(ctx), 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def _save_index(ctx, idx):
    with open(_index_path(ctx), 'w', encoding='utf-8') as f:
        json.dump(idx, f, ensure_ascii=False, indent=1)


def _find_header(ws):
    """前 15 行里非空文字单元格最多的一行当表头。返回 (行号, {列号: 表头})。"""
    best_row, best = None, {}
    max_row = min(ws.max_row or 1, _HEADER_SCAN_ROWS)
    for r in range(1, max_row + 1):
        cells = {}
        for c in range(1, (ws.max_column or 1) + 1):
            v = ws.cell(row=r, column=c).value
            if isinstance(v, str) and v.strip():
                cells[c] = v.strip()
        if len(cells) > len(best):
            best_row, best = r, cells
    return best_row, best


def _pick_sheet(wb, sheet):
    if sheet and sheet in wb.sheetnames:
        return wb[sheet]
    return wb.active


def inspect_excel(ctx, file_path, max_rows=8, sheet=None):
    path = ctx.resolve_file(file_path)
    wb = load_workbook(path, data_only=True)
    ws = _pick_sheet(wb, sheet)
    hr, headers = _find_header(ws)
    preview = []
    if hr:
        for r in range(hr + 1, min(ws.max_row, hr + int(max_rows)) + 1):
            row = [ws.cell(row=r, column=c).value for c in sorted(headers)]
            if any(v not in (None, '') for v in row):
                preview.append(row)
    return json.dumps({
        'sheets': wb.sheetnames, 'sheet': ws.title, 'header_row': hr,
        'headers': [headers[c] for c in sorted(headers)],
        'data_rows_preview': preview, 'max_row': ws.max_row,
    }, ensure_ascii=False, default=str)


def save_template(ctx, file_path, name, note=''):
    src = ctx.resolve_file(file_path)
    name = _safe_name(name)
    ext = os.path.splitext(src)[1].lower() or '.xlsx'
    if ext not in ('.xlsx', '.xlsm'):
        return f'只支持 .xlsx/.xlsm 模板，收到的是 {ext}。老版 .xls 请让领导另存为 .xlsx。'
    dst = os.path.join(ctx.work_dir('templates'), name + ext)
    shutil.copyfile(src, dst)
    wb = load_workbook(dst)
    hr, headers = _find_header(wb.active)
    idx = _load_index(ctx)
    now = dt.datetime.now().strftime('%Y-%m-%d %H:%M')
    idx[name] = {'path': dst, 'headers': [headers[c] for c in sorted(headers)],
                 'header_row': hr, 'note': note, 'saved_at': now, 'last_used': now,
                 'from': ctx.leader}
    _save_index(ctx, idx)
    return f'已存为模板「{name}」，表头：{idx[name]["headers"]}'


def list_templates(ctx):
    idx = _load_index(ctx)
    if not idx:
        return '模板库是空的。'
    items = sorted(idx.items(), key=lambda kv: kv[1].get('last_used', ''), reverse=True)
    return json.dumps([{'name': k, 'headers': v.get('headers'), 'note': v.get('note', ''),
                        'last_used': v.get('last_used'), 'from': v.get('from', '')}
                       for k, v in items], ensure_ascii=False)


# ---------------------------------------------------------------- 填表
def _copy_style(src, dst):
    if src.has_style:
        dst.font = copy.copy(src.font)
        dst.border = copy.copy(src.border)
        dst.fill = copy.copy(src.fill)
        dst.number_format = src.number_format
        dst.alignment = copy.copy(src.alignment)


def fill_excel(ctx, output_name, rows, template=None, columns=None, sheet=None):
    if not isinstance(rows, list) or not rows:
        return '没有要写入的行（rows 为空）。'
    idx = _load_index(ctx)
    if template:
        if template in idx:
            src = idx[template]['path']
            idx[template]['last_used'] = dt.datetime.now().strftime('%Y-%m-%d %H:%M')
            _save_index(ctx, idx)
        else:
            src = ctx.resolve_file(template)
        wb = load_workbook(src)
        ws = _pick_sheet(wb, sheet)
        hr, headers = _find_header(ws)
        if not headers:
            return '模板里找不到表头（前 15 行没有文字），请确认模板。'
    else:
        cols = [str(c) for c in (columns or [])]
        if not cols:
            seen = []
            for r in rows:
                for k in (r or {}):
                    if k not in seen:
                        seen.append(k)
            cols = seen
        wb = Workbook()
        ws = wb.active
        ws.title = 'Sheet1'
        for i, c in enumerate(cols, 1):
            ws.cell(row=1, column=i, value=c)
        hr, headers = 1, {i: c for i, c in enumerate(cols, 1)}

    col_of = {_norm(h): c for c, h in headers.items()}
    unmatched = set()
    # 从表头下面第一行"整行空"的位置开始写（模板里可能有示例行/已有数据）
    start = hr + 1
    while any(ws.cell(row=start, column=c).value not in (None, '') for c in headers):
        start += 1
    # 表头下面那一行（示例行/已设好格式的空行）当格式样板
    style_row = hr + 1 if hr + 1 <= (ws.max_row or 0) else None

    for i, row in enumerate(rows):
        r = start + i
        for key, val in (row or {}).items():
            c = col_of.get(_norm(key))
            if c is None:
                unmatched.add(str(key))
                continue
            cell = ws.cell(row=r, column=c, value=val)
            if style_row and r != style_row:
                _copy_style(ws.cell(row=style_row, column=c), cell)

    out_dir = ctx.work_dir('output')
    out = os.path.join(out_dir, _safe_name(output_name) + '.xlsx')
    n = 1
    while os.path.exists(out):
        out = os.path.join(out_dir, f'{_safe_name(output_name)}_{n}.xlsx')
        n += 1
    wb.save(out)
    ctx.allow_file(out)
    msg = f'已生成 {out}，写入 {len(rows)} 行（第 {start} 行起）。表头：{[headers[c] for c in sorted(headers)]}'
    if unmatched:
        msg += f'\n⚠️ 这些字段在表头里找不到，没写进去：{sorted(unmatched)}。请把键名改成表头原文后重新生成。'
    return msg


TOOLS = [
    {
        'name': 'inspect_excel',
        'description': '查看一个 Excel 文件的工作表、表头和前几行数据。',
        'parameters': {'type': 'object', 'properties': {
            'file_path': {'type': 'string', 'description': '文件路径（收到的文件或工作目录里的文件）'},
            'sheet': {'type': 'string'},
            'max_rows': {'type': 'integer', 'default': 8}},
            'required': ['file_path']},
        'handler': inspect_excel,
    },
    {
        'name': 'save_template',
        'description': '把领导发来的 Excel 存进模板库，以后可以按名字复用。',
        'parameters': {'type': 'object', 'properties': {
            'file_path': {'type': 'string'},
            'name': {'type': 'string', 'description': '好认的模板名，例如"华东订单汇总"'},
            'note': {'type': 'string', 'description': '备注：用途、领导的特别要求'}},
            'required': ['file_path', 'name']},
        'handler': save_template,
    },
    {
        'name': 'list_templates',
        'description': '列出模板库里的模板（最近用过的排前面）。',
        'parameters': {'type': 'object', 'properties': {}},
        'handler': list_templates,
    },
    {
        'name': 'fill_excel',
        'description': '按模板（或指定列）生成 Excel。rows 每项是一行，键是表头原文。',
        'parameters': {'type': 'object', 'properties': {
            'output_name': {'type': 'string', 'description': '输出文件名（不含扩展名）'},
            'rows': {'type': 'array', 'items': {'type': 'object'}},
            'template': {'type': 'string', 'description': '模板库里的名字，或 Excel 文件路径；不填就新建'},
            'columns': {'type': 'array', 'items': {'type': 'string'},
                        'description': '没有模板时的列名顺序'},
            'sheet': {'type': 'string'}},
            'required': ['output_name', 'rows']},
        'handler': fill_excel,
    },
]
