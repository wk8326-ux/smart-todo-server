"""Offline regressions for disconnects, resource ownership, atomic budgets and error boundaries."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
from pathlib import Path
import subprocess
import sys
import threading
from unittest.mock import patch

import httpx
import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'server'))
import agent_runtime as runtime
from agent_budget import BudgetedModel, DailyBudgetExceeded
from store.chat_store import ChatStore
from storage import WorkdeskStorage


def make_deps(tmp_path, limit=200000):
    cs = ChatStore(tmp_path / 'chat.db')
    deps = runtime.WorkdeskAgentDeps(storage=None, chat_store=cs, account_id='a', username='alice',
                                    is_admin=False, account={'daily_token_limit': limit})
    return deps, cs


def consume(deps, model, **kwargs):
    return list(runtime.stream_workdesk_agent(deps=deps, thread={}, prior_history=[],
                                              user_prompt='hello', model_override=model, **kwargs))


def test_atomic_budget_across_store_instances_and_day_reset(tmp_path):
    stores = [ChatStore(tmp_path / 'shared.db') for _ in range(8)]
    def reserve(store):
        return store.reserve_token_budget(account_id='a', limit=1000, input_estimate=400, output_limit=600)
    midnight = 20000 * 86400 - 8 * 3600
    with patch('store.chat_store.time.time', return_value=midnight + 86399):
        with ThreadPoolExecutor(max_workers=8) as pool:
            reservations = list(pool.map(reserve, stores))
        assert sum(bool(lid) for lid, _ in reservations) == 1
        # Another account has an independent allowance.
        assert stores[0].reserve_token_budget(account_id='b', limit=1000, input_estimate=400, output_limit=600)[0]
    # Move past the next Shanghai midnight.
    with patch('store.chat_store.time.time', return_value=midnight + 86400):
        assert reserve(stores[0])[0]


def test_budget_settlement_counts_actual_and_retains_unknown(tmp_path):
    _, cs = make_deps(tmp_path)
    usage = dict(input_tokens=100, output_tokens=50, cached_tokens=30, total_tokens=150, tool_calls=1)
    lid, cap = cs.reserve_token_budget(account_id='a', limit=1000, input_estimate=300, output_limit=900)
    assert cap == 700
    cs.settle_token_budget(lid, usage=usage, status='ok', complete=True)
    assert cs.get_token_usage_summary()['totals']['today_tokens'] == 150
    lid2, _ = cs.reserve_token_budget(account_id='a', limit=1000, input_estimate=300, output_limit=900)
    cs.settle_token_budget(lid2, usage=usage, status='interrupted', complete=False)
    assert cs.get_token_usage_summary()['totals']['today_tokens'] == 1000
    assert not cs.reserve_token_budget(account_id='a', limit=1000, input_estimate=1, output_limit=1)[0]


def test_budget_blocks_before_model_and_error_text_is_safe(tmp_path):
    deps, cs = make_deps(tmp_path, limit=1)
    calls = []
    async def stream(messages, info):
        calls.append(1)
        yield 'hello'
    events = consume(deps, FunctionModel(stream_function=stream))
    assert events[-1]['code'] == 'daily_budget'
    assert not calls
    assert cs.get_token_usage_summary()['totals']['today_tokens'] == 0


@pytest.mark.parametrize('failure,code', [
    (httpx.ReadTimeout('secret proxy http://internal:1234 sk-secret'), 'upstream_timeout'),
    (RuntimeError('secret proxy http://internal:1234 sk-secret'), 'upstream_error'),
])
def test_failures_close_http_client_and_keep_reservation(tmp_path, failure, code):
    deps, cs = make_deps(tmp_path)
    clients = []
    real_client = httpx.AsyncClient
    def client_factory(*args, **kwargs):
        client = real_client(*args, **kwargs)
        clients.append(client)
        return client
    async def stream(messages, info):
        raise failure
        yield ''
    with patch.object(runtime.httpx, 'AsyncClient', side_effect=client_factory):
        events = consume(deps, FunctionModel(stream_function=stream))
    assert events[-1]['code'] == code
    assert 'secret' not in json.dumps(events)
    assert all(c.is_closed for c in clients)
    row = cs.get_token_usage_summary()['recent'][0]
    assert row['status'] == 'estimated_interrupted'
    assert row['total_tokens'] > 0


def test_close_cancels_silent_request_and_no_later_work(tmp_path):
    deps, cs = make_deps(tmp_path)
    started, stopped = threading.Event(), threading.Event()
    later_work = []
    async def stream(messages, info):
        started.set()
        try:
            await asyncio.sleep(30)
            later_work.append('must not happen')
            yield 'late'
        finally:
            stopped.set()
    clients = []
    real_client = httpx.AsyncClient
    def factory(*args, **kwargs):
        client = real_client(*args, **kwargs)
        clients.append(client)
        return client
    with patch.object(runtime.httpx, 'AsyncClient', side_effect=factory), patch.object(runtime, 'SSE_HEARTBEAT_SECONDS', .1):
        events = runtime.stream_workdesk_agent(deps=deps, thread={}, prior_history=[], user_prompt='hello',
                                               model_override=FunctionModel(stream_function=stream))
        assert next(events)['type'] == 'heartbeat'
        assert started.wait(2)
        events.close()
    assert stopped.wait(2)
    assert not later_work
    assert clients and all(c.is_closed for c in clients)
    assert cs.get_token_usage_summary()['recent'][0]['status'] == 'estimated_interrupted'
    deps.ai_access = 'propose'
    with pytest.raises(RuntimeError, match='cancelled'):
        runtime._submit_agent_plan(deps, 'p', 'master_upsert', {}, 'silent')


def test_success_and_compaction_share_owned_client_and_budget(tmp_path):
    deps, cs = make_deps(tmp_path)
    deps.thread_id = cs.create_thread(owner_account_id='a', owner_username='alice')['thread_id']
    clients = []
    real_client = httpx.AsyncClient
    def factory(*args, **kwargs):
        client = real_client(*args, **kwargs)
        clients.append(client)
        return client
    def fn(messages, info):
        return ModelResponse(parts=[TextPart('summary')], usage=RequestUsage(input_tokens=100, output_tokens=10))
    async def stream(messages, info):
        yield 'answer'
    with patch.object(runtime.httpx, 'AsyncClient', side_effect=factory), patch.object(runtime, 'COMPACT_TRIGGER_MSGS', 10), patch.object(runtime, 'COMPACT_KEEP_RECENT', 4):
        events = list(runtime.stream_workdesk_agent(
            deps=deps, thread={}, prior_history=[{'role': 'user', 'content': 'history'}] * 12,
            user_prompt='hello', model_override=FunctionModel(fn, stream_function=stream)))
    assert events[-1]['type'] == 'done'
    assert len(clients) == 1 and clients[0].is_closed
    rows = cs.get_token_usage_summary()['recent']
    assert {r['call_kind'] for r in rows} == {'compact', 'chat'}
    assert all(r['total_tokens'] > 0 for r in rows)


def test_compaction_cost_can_block_main_model_request(tmp_path):
    deps, cs = make_deps(tmp_path)
    deps.thread_id = cs.create_thread(owner_account_id='a')['thread_id']
    chat_calls = []
    def fn(messages, info):
        return ModelResponse(parts=[TextPart('summary')], usage=RequestUsage(input_tokens=200000, output_tokens=1))
    async def stream(messages, info):
        chat_calls.append(1)
        yield 'must not happen'
    with patch.object(runtime, 'COMPACT_TRIGGER_MSGS', 10), patch.object(runtime, 'COMPACT_KEEP_RECENT', 4):
        events = list(runtime.stream_workdesk_agent(
            deps=deps, thread={}, prior_history=[{'role':'user','content':'old'}] * 12,
            user_prompt='hello', model_override=FunctionModel(fn, stream_function=stream)))
    assert events[-1]['code'] == 'daily_budget'
    assert not chat_calls
    assert cs.get_token_usage_summary()['totals']['today_tokens'] == 200001


def test_real_http_disconnect_cancels_worker(tmp_path):
    from web_bridge import LocalWebBridge
    st = WorkdeskStorage(tmp_path / 'data')
    st.ensure_admin_account('admin', 'test-pass-1234')
    html = tmp_path / 'app.html'
    html.write_text('<html></html>')
    started, stopped = threading.Event(), threading.Event()
    async def stream(messages, info):
        started.set()
        try:
            await asyncio.sleep(30)
            yield 'late'
        finally:
            stopped.set()
    with patch.dict('os.environ', {'WORKDESK_SERVER_MODE':'1','WORKDESK_PUBLIC_ORIGIN':'https://test.example'}), patch.object(runtime, 'SSE_HEARTBEAT_SECONDS', 0.1):
        bridge = LocalWebBridge(html, {}, storage=st, data_dir=tmp_path / 'data', preferred_port=0)
        bridge._agent_model_override = FunctionModel(stream_function=stream)
        bridge.start(bind_host='127.0.0.1')
        conn = http.client.HTTPConnection('127.0.0.1', bridge.port, timeout=10)
        try:
            conn.request('POST', '/api/auth/login', json.dumps({'username':'admin','password':'test-pass-1234'}),
                         {'Content-Type':'application/json'})
            response = conn.getresponse()
            cookie = response.getheader('Set-Cookie').split(';')[0]
            response.read()
            conn.close()
            conn = http.client.HTTPConnection('127.0.0.1', bridge.port, timeout=10)
            conn.request('POST', '/api/chat/send_stream', json.dumps({'content':'hello'}),
                         {'Content-Type':'application/json','Cookie':cookie})
            response = conn.getresponse()
            assert response.status == 200
            assert started.wait(3)
            # Closing the read-side file and socket represents a closed tab.
            # SSE disconnect is intentionally decoupled from worker cancellation so
            # users can refresh/reconnect; explicit /api/chat/stop must cancel it.
            response.close()
            conn.close()
            assert not stopped.wait(0.6)
            conn2 = http.client.HTTPConnection('127.0.0.1', bridge.port, timeout=10)
            try:
                conn2.request('GET', '/api/chat/threads', headers={'Cookie': cookie})
                r_thr = conn2.getresponse()
                threads = json.loads(r_thr.read().decode('utf-8')).get('threads') or []
                assert threads
                tid = threads[0]['thread_id']
                conn2.request(
                    'POST',
                    '/api/chat/stop',
                    json.dumps({'thread_id': tid}),
                    {'Content-Type': 'application/json', 'Cookie': cookie},
                )
                r_stop = conn2.getresponse()
                assert r_stop.status == 200
                r_stop.read()
            finally:
                conn2.close()
            assert stopped.wait(6)
        finally:
            conn.close()
            bridge.stop()


def test_missing_sdk_leaves_business_importable():
    script = '''
import sys, importlib.abc
sys.path.insert(0, 'server')
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'pydantic_ai' or fullname.startswith('pydantic_ai.'):
            raise ModuleNotFoundError('optional SDK absent')
sys.meta_path.insert(0, Block())
import web_bridge, agent_runtime
assert not agent_runtime.AI_RUNTIME_AVAILABLE
deps = agent_runtime.WorkdeskAgentDeps(None, None, 'a', 'a', False, {})
events = list(agent_runtime.stream_workdesk_agent(deps=deps, thread={}, prior_history=[], user_prompt='hello'))
assert events[0]['code'] == 'runtime_unavailable'
'''
    subprocess.run([sys.executable, '-c', script], cwd=ROOT, check=True, capture_output=True, timeout=30)


def test_account_hard_limit_preserved_and_distinct_from_warning(tmp_path):
    st = WorkdeskStorage(tmp_path / 'data')
    cfg = st.save_lan_access_config(accounts=[{'id':'a','username':'alice','password':'test-pass-1234',
                                             'daily_token_limit':12345,'daily_token_warn':100}])
    assert cfg['accounts'][0]['daily_token_limit'] == 12345
    cfg = st.save_lan_access_config(accounts=[{'id':'a','username':'alice'}])
    assert cfg['accounts'][0]['daily_token_limit'] == 12345
    assert cfg['accounts'][0]['daily_token_warn'] == 100
