# -*- coding: utf-8 -*-
"""陪聊检索式记忆（合并进来的 Virtual Life 记忆库）：开关、后台写、检索、换向量模型。"""
import os
import sys
import time
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from assistant import settings  # noqa: E402
from vl_memory import MemoryStore  # noqa: E402
import vl_memory_bridge as B  # noqa: E402


@pytest.fixture(autouse=True)
def _cfg(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'config', types.ModuleType('config'))
    settings.configure(overrides={'ASSISTANT_WORK_DIR': str(tmp_path / 'ws'), 'VL_MEMORY_ENABLE': True,
                                  'VL_EMBED_BASE_URL': '', 'VL_EMBED_MODEL': ''})
    B._STORES.clear()
    yield
    settings.configure()
    B._STORES.clear()


def test_store_keyword_search_without_embedding(tmp_path):
    s = MemoryStore(tmp_path / 'a.db')
    s.add('chat', '用户说：我下周三去悉尼出差', key=1, importance=4)
    s.add('chat', '用户说：今天中午吃了拉面', key=1, importance=4)
    s.add('chat', '用户说：我女儿叫朵朵，今年五岁', key=2, importance=6)
    hits = s.retrieve('悉尼', top_k=2)
    assert hits and '悉尼' in hits[0][0]['text']
    hits = s.retrieve('朵朵', top_k=1)
    assert '朵朵' in hits[0][0]['text']


def test_store_embedding_and_dimension_change(tmp_path):
    vec = {'猫': [1.0, 0.0], '狗': [0.0, 1.0]}

    def embed(texts):
        return [vec['猫'] if ('猫' in t or '喵' in t) else vec['狗'] for t in texts]
    s = MemoryStore(tmp_path / 'b.db', embed=embed)
    s.add('chat', '家里养了一只橘猫', key=1)
    s.add('chat', '楼下有条大黄狗', key=1)
    assert '橘猫' in s.retrieve('喵星人', top_k=1)[0][0]['text']      # 按意思搜到
    s.embed = lambda texts: [[0.5, 0.5, 0.5] for _ in texts]          # 换了模型：维度不同也不出错
    assert s.retrieve('黄狗', top_k=1)[0][0]['text'] == '楼下有条大黄狗'


def test_old_ordinary_memory_blurs(tmp_path):
    s = MemoryStore(tmp_path / 'c.db')
    old = __import__('datetime').datetime.now() - __import__('datetime').timedelta(days=12)
    s.add('chat', '那天我们去了海边，看到了很多海鸥，还吃了烤生蚝。', when=old, key=0)
    s.add('chat', '那天去海边是第一次看到大海。', when=old, key=3)
    hits = {n['text'][:2]: n for n, _ in s.retrieve('海边', top_k=5)}
    assert any(n['retention'] >= 0.3 for n in hits.values())          # key3 有保留下限


def test_bridge_switch_and_background_write():
    settings.configure(overrides={**settings._overrides, 'VL_MEMORY_ENABLE': False})
    B.remember('张三', '用户说：我喜欢喝美式')
    assert B.render_memories_block('张三', '美式') == ''
    settings.configure(overrides={**settings._overrides, 'VL_MEMORY_ENABLE': True})
    B.remember('张三', '用户说：我喜欢喝美式')
    B._QUEUE.join()
    block = B.render_memories_block('张三', '喝什么咖啡 美式')
    assert '## 记忆片段' in block and '美式' in block
    assert os.path.exists(os.path.join(settings.work_dir('vl_memory'), '张三.db'))


def test_manual_write_even_when_off():
    settings.configure(overrides={**settings._overrides, 'VL_MEMORY_ENABLE': False})
    B.remember('李四', '他对花生过敏', kind='thought', importance=8, key=3, force=True)
    assert B.recall_scored('李四', '花生')[0]['text'] == '他对花生过敏'


def test_embed_failure_falls_back(monkeypatch):
    settings.configure(overrides={**settings._overrides, 'VL_EMBED_BASE_URL': 'http://127.0.0.1:9/v1',
                                  'VL_EMBED_MODEL': 'bge-m3'})
    B._EMBED_FAIL_UNTIL[0] = 0
    t = time.time()
    B.remember('王五', '用户说：明天要考驾照')
    B._QUEUE.join()
    assert time.time() - t < 20 and B._EMBED_FAIL_UNTIL[0] > time.time()
    assert '驾照' in B.render_memories_block('王五', '驾照')
