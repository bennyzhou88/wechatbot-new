# -*- coding: utf-8 -*-
"""模型服务商库：读 Cherry Studio、合并、选用。用假的 Cherry 数据库，不碰真的。"""
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import model_providers as MP  # noqa: E402


def _fake_cherry(path):
    con = sqlite3.connect(path)
    con.execute('create table user_provider (provider_id, preset_provider_id, name, endpoint_configs, '
                'api_keys, is_enabled, order_key)')
    con.execute('create table user_model (provider_id, model_id, name, capabilities, input_modalities, '
                'is_enabled, order_key)')
    key = lambda k: json.dumps([{'id': 'x', 'key': k, 'isEnabled': True}])  # noqa: E731
    con.executemany('insert into user_provider values (?,?,?,?,?,?,?)', [
        ('zhipu', 'zhipu', 'ZhiPu', '{}', key('zk-123456789012'), 1, 'a'),
        ('g1', None, 'Google', json.dumps({'google-generate-content': {'baseUrl': 'https://generativelanguage.googleapis.com'}}),
         key('gk-123456789012'), 1, 'b'),
        ('custom', None, 'Mine', json.dumps({'openai-chat-completions': {'baseUrl': 'https://api.example.com'}}),
         key('ck-123456789012'), 1, 'c'),
        ('cherryai', 'cherryai', 'CherryAI', '{}', '[]', 1, 'd'),            # 没 Key：不导入
        ('weird', None, 'Weird', '{}', key('wk-123456789012'), 1, 'e'),     # 认不出地址
    ])
    con.executemany('insert into user_model values (?,?,?,?,?,?,?)', [
        ('zhipu', 'glm-4.7', None, None, None, 1, 'a'),
        ('zhipu', 'glm-4.5v', None, '["vision"]', None, 1, 'b'),
        ('g1', 'gemini-2.5-flash', None, None, '["text","image"]', 1, 'a'),
        ('zhipu', 'old', None, None, None, 0, 'c'),
    ])
    con.commit()
    con.close()


def test_read_cherry(tmp_path):
    db = str(tmp_path / 'c.sqlite')
    _fake_cherry(db)
    got, note = MP.read_cherry(db)
    by = {p['id']: p for p in got}
    assert set(by) == {'cherry-zhipu', 'cherry-g1', 'cherry-custom'}
    assert by['cherry-zhipu']['base_url'] == 'https://open.bigmodel.cn/api/paas/v4'
    assert by['cherry-zhipu']['name'] == '智谱开放平台' and by['cherry-zhipu']['api_key'] == 'zk-123456789012'
    assert [(m['id'], m['vision']) for m in by['cherry-zhipu']['models']] == [('glm-4.7', False), ('glm-4.5v', True)]
    assert by['cherry-g1']['base_url'].endswith('/v1beta/openai') and by['cherry-g1']['models'][0]['vision']
    assert by['cherry-custom']['base_url'] == 'https://api.example.com/v1'
    assert 'Weird' in note
    assert MP.read_cherry(str(tmp_path / 'none.sqlite'))[0] == []


def test_merge_keeps_manual_and_models():
    lib = [{'id': 'm-amd', 'name': 'AMD Radeon', 'base_url': 'https://developer.amd.com.cn/radeon/api/v1/',
            'api_key': 'a', 'models': ['x-1']},
           {'id': 'cherry-zhipu', 'name': '智谱', 'base_url': 'https://old', 'api_key': 'old',
            'models': [{'id': 'glm-4.6', 'vision': False}]}]
    new = [{'id': 'cherry-zhipu', 'name': '智谱开放平台', 'base_url': 'https://open.bigmodel.cn/api/paas/v4',
            'api_key': 'new', 'models': [{'id': 'glm-4.7', 'vision': False}], 'source': 'cherry'}]
    out, added, updated = MP.merge(lib, new)
    assert (added, updated) == (0, 1)
    z = [p for p in out if p['id'] == 'cherry-zhipu'][0]
    assert z['api_key'] == 'new' and [m['id'] for m in z['models']] == ['glm-4.6', 'glm-4.7']
    assert out[0]['base_url'] == 'https://developer.amd.com.cn/radeon/api/v1'   # 结尾 / 去掉
    assert out[0]['models'] == [{'id': 'x-1', 'vision': False}]


def test_public_masks_key_and_slots():
    lib = [{'id': 'p', 'name': 'P', 'base_url': 'https://a/v1', 'api_key': 'sk-abcdefghijklmn', 'models': []}]
    pub = MP.public(lib)[0]
    assert 'abcdefghij' not in pub['api_key'] and pub['has_key']
    cfg = {'DEEPSEEK_BASE_URL': 'https://a/v1/', 'DEEPSEEK_API_KEY': 'sk-abcdefghijklmn', 'MODEL': 'm1',
           'MOONSHOT_BASE_URL': 'https://b/v1/chat/completions'}
    st = MP.slot_state(cfg, lib)
    assert st['chat']['provider'] == 'p' and st['chat']['model'] == 'm1'
    assert st['vision']['provider'] == '' and st['vision']['base_url'] == 'https://b/v1'
    assert MP.slot_values('vision', MP.clean(lib)[0], 'glm-4.5v') == {
        'MOONSHOT_BASE_URL': 'https://a/v1', 'MOONSHOT_API_KEY': 'sk-abcdefghijklmn', 'MOONSHOT_MODEL': 'glm-4.5v'}


def test_refresh_keeps_vision_flags():
    p = {'models': [{'id': 'a', 'vision': True}]}
    MP.refresh(p, ['b-vl', 'a', 'c'])
    assert p['models'] == [{'id': 'a', 'vision': True}, {'id': 'b-vl', 'vision': True}, {'id': 'c', 'vision': False}]
