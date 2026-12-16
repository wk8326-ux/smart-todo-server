"""Browser uploads, table replacement, import and download security regressions."""
import http.client
import io
import json
from pathlib import Path
from urllib.parse import urlencode
import zipfile

import pytest

from test_server_security import server, login, request
from cloud_files import MAX_FILE_BYTES, resolve_download
from domains.table_audit import read_sheet_table


def raw_request(bridge, route, data=b'', cookie='', method='POST'):
    conn = http.client.HTTPConnection('127.0.0.1', bridge.port, timeout=10)
    conn.request(method, route, data, {'Content-Type': 'application/octet-stream', 'Cookie': cookie})
    response = conn.getresponse()
    result = response.status, dict(response.getheaders()), response.read()
    conn.close()
    return result


def upload(bridge, cookie, tid, name='名单.csv', data=None, purpose='table', **params):
    query = urlencode({'task_id': tid, 'filename': name, **params})
    if data is None:
        data = '姓名,部门,手机\n张测试,测试部,13800138000\n'.encode('utf-8-sig')
    status, _, body = raw_request(bridge, '/api/upload/' + purpose + '?' + query, data, cookie)
    return status, json.loads(body)


def test_replace_primary_preserves_reference_and_other_masters(server):
    bridge, storage, task, _ = server
    cookie = login(bridge)
    tid = task['id']
    _, first = upload(bridge, cookie, tid)
    _, ref = upload(bridge, cookie, tid, name='参考.csv', role='reference')
    _, second = upload(bridge, cookie, tid, name='其他主表.csv')
    status, result = upload(bridge, cookie, tid, name='新版.csv', purpose='master')
    assert status == 200
    updated = storage.get_task(tid)
    assert len(updated['linked_tables']) == 3
    assert updated['master_file'] == result['path']
    assert updated['linked_tables'][0]['id'] == first['table']['id']
    assert updated['linked_tables'][1]['path'] == ref['path']
    assert updated['linked_tables'][2]['path'] == second['path']
    assert Path(first['path']).is_file()  # Retained previous version, never overwritten.


def test_replace_selected_reference_and_download_original_filename(server):
    bridge, storage, task, _ = server
    cookie = login(bridge)
    _, ref = upload(bridge, cookie, task['id'], role='reference')
    status, result = upload(bridge, cookie, task['id'], role='reference', replace_id=ref['table']['id'])
    assert status == 200
    assert len(storage.get_task(task['id'])['linked_tables']) == 1
    route = '/api/download/file?' + urlencode({'path': result['path']})
    status, headers, body = raw_request(bridge, route, cookie=cookie, method='GET')
    assert status == 200 and 'filename*=UTF-8' in headers['Content-Disposition']
    assert '张测试' in body.decode('utf-8-sig')


@pytest.mark.parametrize('encoding', ['utf-8-sig', 'gb18030'])
def test_csv_is_actually_readable_and_syncs_guests(server, encoding):
    bridge, storage, task, _ = server
    cookie = login(bridge)
    status, result = upload(bridge, cookie, task['id'], purpose='master',
                            data='姓名,部门,手机\n张测试,测试部,13800138000\n'.encode(encoding))
    assert status == 200
    headers, rows = read_sheet_table(result['path'])
    assert '姓名' in headers and rows[0]['姓名'] == '张测试'
    info = storage.check_and_sync_master(task['id'], force=True)
    assert info['changed'] and info['master_count'] == 1
    board = storage.get_logistics_board(task['id'])
    assert any(g['name'] == '张测试' for g in board['guests'])


def test_binary_stage_over_json_limit_commits_and_downloads(server):
    bridge, storage, task, _ = server
    cookie = login(bridge)
    payload = b'x' * (3 * 1024 * 1024)
    status, result = upload(bridge, cookie, task['id'], name='large.txt', data=payload, purpose='stage')
    assert status == 200
    updated = storage.append_to_task(task['id'], staged_files=[result['staged_file']])
    path = updated['timeline'][-1]['path']
    assert Path(path).read_bytes() == payload
    assert Path(path).is_relative_to(storage.data_dir / 'projects' / task['id'])
    status, _, body = raw_request(bridge, '/api/download/file?' + urlencode({'path': path}), cookie=cookie, method='GET')
    assert status == 200 and body == payload


def test_reject_bad_file_before_changing_binding(server):
    bridge, storage, task, _ = server
    cookie = login(bridge)
    _, valid = upload(bridge, cookie, task['id'])
    for name, data in [('broken.xlsx', b'not a zip'), ('empty.csv', b''), ('script.exe', b'bad')]:
        status, _ = upload(bridge, cookie, task['id'], name=name, data=data, purpose='master')
        assert status in (400, 413)
    assert storage.get_task(task['id'])['master_file'] == valid['path']
    package = io.BytesIO()
    with zipfile.ZipFile(package, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', b'0' * (65 * 1024 * 1024))
    assert upload(bridge, cookie, task['id'], name='bomb.xlsx', data=package.getvalue())[0] == 400


def test_cannot_download_credentials_or_unregistered_files(server):
    bridge, storage, task, _ = server
    cookie = login(bridge)
    settings = storage.data_dir / 'settings.json'
    storage.update_task_meta(task['id'], linked_tables=[{'path': str(settings), 'role': 'reference'}])
    assert raw_request(bridge, '/api/download/file?' + urlencode({'path': str(settings)}), cookie=cookie, method='GET')[0] == 400
    hidden = storage.data_dir / 'uploads' / 'unregistered.txt'
    hidden.parent.mkdir(exist_ok=True)
    hidden.write_text('private')
    with pytest.raises(PermissionError):
        resolve_download(storage, str(hidden))


def test_guest_upload_and_generic_download_denied(server):
    bridge, storage, task, _ = server
    assert upload(bridge, '', task['id'])[0] == 401
    account = {'id': 'guest', 'role': 'collaborator', 'allowed_projects': [task['id']],
               'allowed_hotels': ['hotel1'], 'permissions': {'trips': 'edit', 'rooms': 'edit', 'overview': 'read', 'transfers': 'read'}}
    from unittest.mock import patch
    with patch.object(storage, 'get_lan_account_by_id', return_value=account):
        cookie = 'zywoo_lan_session=' + bridge._sign_session('guest')
        for purpose in ('master', 'table', 'template'):
            assert upload(bridge, cookie, task['id'], purpose=purpose)[0] == 403
        # Collaborator without AI access is also denied chat staging uploads
        no_ai_acc = {**account, 'ai_access': 'none'}
        with patch.object(storage, 'get_lan_account_by_id', return_value=no_ai_acc):
            assert upload(bridge, cookie, task['id'], purpose='stage')[0] == 403
        assert raw_request(bridge, '/api/download/file?path=x', cookie=cookie, method='GET')[0] == 403


def test_server_task_paths_are_managed_even_with_old_local_directory(server):
    _, storage, _, _ = server
    task = storage.create_task(title='cloud', workspace_dir='D:/old-computer/missing', force_dedicated=True)
    assert Path(task['workspace_dir']).is_relative_to(storage.data_dir / 'projects')
    updated = storage.update_task_meta(task['id'], workspace_dir='C:/another/place')
    assert updated['workspace_dir'] == task['workspace_dir']
    personal = storage.create_task(title='personal', item_type='todo')
    assert storage.classify_task_mode(personal) == 'personal'
    quick = storage.create_task(title='quick', force_quick=True)
    assert storage.classify_task_mode(quick) == 'quick'


def test_multi_export_download_contains_every_file(server):
    bridge, storage, task, tmp = server
    first, second = tmp / 'one.xlsx', tmp / 'two.xlsx'
    first.write_bytes(b'one')
    second.write_bytes(b'two')
    from unittest.mock import patch
    with patch.object(storage, 'export_logistics_excel', return_value={'exported_paths': [str(first), str(second)]}):
        status, headers, body = raw_request(bridge, '/api/download/export?' + urlencode({'task_id': task['id'], 'kind': 'all'}), cookie=login(bridge), method='GET')
    assert status == 200 and headers['Content-Type'] == 'application/zip'
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        assert set(archive.namelist()) == {'one.xlsx', 'two.xlsx'}
        assert archive.read('two.xlsx') == b'two'


def test_project_archive_is_scoped_to_one_project(server):
    bridge, storage, task, _ = server
    cookie = login(bridge)
    upload(bridge, cookie, task['id'])
    other = storage.create_task(title='other', force_dedicated=True)
    Path(other['workspace_dir'], 'private.txt').write_text('private')
    status, _, body = raw_request(bridge, '/api/download/project?' + urlencode({'task_id': task['id']}), cookie=cookie, method='GET')
    assert status == 200
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        assert any(name.endswith('.csv') for name in archive.namelist())
        assert not any('private' in name or 'settings.json' in name for name in archive.namelist())
