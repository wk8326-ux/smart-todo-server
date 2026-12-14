"""Regression tests for the public server trust boundary."""
import http.client
import json
from pathlib import Path
import sys
import socket
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from storage import WorkdeskStorage
from web_bridge import LocalWebBridge, authorize_lan_tool_call, MAX_JSON_BYTES


@pytest.fixture
def server(tmp_path):
    storage = WorkdeskStorage(tmp_path / "data")
    storage.ensure_admin_account("admin", "a-long-test-password")
    task = storage.create_task(title="security-test")
    html = tmp_path / "app.html"
    html.write_text("<html><head></head><body>test</body></html>")
    with patch.dict("os.environ", {"WORKDESK_SERVER_MODE": "1", "WORKDESK_PUBLIC_ORIGIN": "https://test.example"}):
        bridge = LocalWebBridge(html, {"app_get_state": lambda: {"ok": True}}, storage=storage, data_dir=tmp_path / "data", preferred_port=0)
        bridge.start(bind_host="127.0.0.1")
        try:
            yield bridge, storage, task, tmp_path
        finally:
            bridge.stop()


def request(bridge, path, body=None, cookie="", headers=None, method="POST"):
    conn = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=5)
    h = {"Content-Type": "application/json", **(headers or {})}
    if cookie:
        h["Cookie"] = cookie
    conn.request(method, path, json.dumps(body or {}).encode(), h)
    response = conn.getresponse()
    result = (response.status, dict(response.getheaders()), response.read())
    conn.close()
    return result


def login(bridge):
    status, headers, _ = request(bridge, "/api/auth/login", {"username": "admin", "password": "a-long-test-password"})
    assert status == 200
    assert "Secure" in headers["Set-Cookie"]
    assert "HttpOnly" in headers["Set-Cookie"]
    return headers["Set-Cookie"].split(";")[0]


def test_loopback_proxy_is_not_automatically_admin(server):
    bridge, *_ = server
    assert request(bridge, "/api/tool", {"name": "app_get_state"})[0] == 401
    status, _, body = request(bridge, "/api/auth/me", method="GET")
    assert status == 200
    assert not json.loads(body)["authenticated"]


def test_business_http_requires_real_review_before_removal(server):
    bridge,storage,task,_=server
    pid=task['id']
    gid=storage.logistics.upsert_master_guest(pid,{'name':'测试人员','dept':'测试部'})['guest_id']
    cookie=login(bridge)
    assert request(bridge,'/api/master/guest/remove',{'project_id':pid,'guest_id':gid})[0]==401
    status,_,body=request(bridge,'/api/master/guest/remove',{'project_id':pid,'guest_id':gid,'notification_mode':'silent'},cookie)
    assert status==200
    result=json.loads(body)
    assert result['needs_review'] and result['plan']['status']=='pending'
    with storage.logistics._connect(pid) as c:
        assert c.execute('SELECT status FROM guests WHERE guest_id=?',(gid,)).fetchone()[0]=='active'
    payload={'project_id':pid,'plan_id':result['plan']['id']}
    status,_,body=request(bridge,'/api/business/execute',{**payload,'approved':True},cookie)
    assert status==200 and json.loads(body)['needs_review']
    status,_,body=request(bridge,'/api/business/review',payload,cookie)
    assert status==200 and json.loads(body)['plan']['status']=='applied'
    with storage.logistics._connect(pid) as c:
        assert c.execute('SELECT status FROM guests WHERE guest_id=?',(gid,)).fetchone()[0]=='archived'


def test_system_admin_without_business_grants_cannot_read_project(server):
    bridge,storage,task,_=server
    cfg=storage.get_lan_access_config(include_hashes=True)
    cfg['accounts'][0]['system_only']=True
    cfg['accounts'][0]['allowed_projects']=[]
    cfg['accounts'][0]['permissions']={}
    storage.save_lan_access_config(accounts=cfg['accounts'])
    cookie=login(bridge)
    for path in [f"/api/project/dashboard?project_id={task['id']}",f"/api/module/sheet?project_id={task['id']}&module=master"]:
        assert request(bridge,path,cookie=cookie,method='GET')[0]==403


def test_login_csrf_and_fetch_metadata_blocked(server):
    bridge, *_ = server
    assert request(bridge, "/api/auth/login", headers={"Origin": "https://evil.example"})[0] == 403
    assert request(bridge, "/api/auth/login", headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert request(bridge, "/api/auth/login", headers={"Origin": "https://test.example"})[0] == 401


def test_upload_cannot_escape_or_create_unknown_project(server):
    bridge, storage, task, tmp_path = server
    cookie = login(bridge)
    for tid in ("..%2F..%2Foutside", "%2Ftmp%2Foutside", "missing"):
        assert request(bridge, f"/api/upload/master?task_id={tid}&filename=a.csv", cookie=cookie)[0] == 400
    assert not (tmp_path / "outside").exists()
    status, _, body = request(bridge, f"/api/upload/master?task_id={task['id']}&filename=..%2Ftest.csv", cookie=cookie)
    assert status == 200
    uploaded = Path(json.loads(body)["path"])
    assert uploaded.is_relative_to(storage.data_dir / "uploads" / task["id"])


def test_login_limit_and_forged_forwarded_ip(server):
    bridge, *_ = server
    for _ in range(10):
        assert request(bridge, "/api/auth/login", headers={"X-Forwarded-For": "attacker, 192.0.2.1"})[0] == 401
    assert request(bridge, "/api/auth/login", headers={"X-Forwarded-For": "changed, 192.0.2.1"})[0] == 429


def test_logout_and_password_change_invalidate_cookies(server):
    bridge, storage, *_ = server
    cookie = login(bridge)
    assert request(bridge, "/api/tool", {"name": "app_get_state"}, cookie)[0] == 200
    assert request(bridge, "/api/auth/logout", cookie=cookie)[0] == 200
    assert request(bridge, "/api/tool", {"name": "app_get_state"}, cookie)[0] == 401
    cookie = login(bridge)
    storage.ensure_admin_account("admin", "another-long-password")
    assert request(bridge, "/api/tool", {"name": "app_get_state"}, cookie)[0] == 401


@pytest.mark.parametrize("change", ["delete", "disable", "demote"])
def test_cannot_remove_last_enabled_admin(tmp_path, change):
    storage = WorkdeskStorage(tmp_path / "data")
    config = storage.ensure_admin_account("admin", "a-long-test-password")
    accounts = config["accounts"]
    if change == "delete":
        accounts = []
    elif change == "disable":
        accounts[0]["enabled"] = False
    else:
        accounts[0]["role"] = "member"
    with pytest.raises(ValueError, match="至少一个启用的管理员"):
        storage.save_lan_access_config(accounts=accounts)
    assert storage.verify_lan_account("admin", "a-long-test-password")["role"] == "admin"


def test_can_replace_admin_when_another_enabled_admin_remains(tmp_path):
    storage = WorkdeskStorage(tmp_path / "data")
    config = storage.ensure_admin_account("admin", "a-long-test-password")
    config["accounts"].append({"username": "replacement", "password": "another-long-password", "role": "admin"})
    config = storage.save_lan_access_config(accounts=config["accounts"])
    storage.save_lan_access_config(accounts=[a for a in config["accounts"] if a["username"] != "admin"])
    assert storage.verify_lan_account("replacement", "another-long-password")["role"] == "admin"


def test_oversized_json_rejected_without_reading_body(server):
    bridge, *_ = server
    conn = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=5)
    conn.putrequest("POST", "/api/auth/login")
    conn.putheader("Content-Length", str(MAX_JSON_BYTES + 1))
    conn.endheaders()
    response = conn.getresponse()
    assert response.status == 400
    response.read()
    conn.close()


def test_export_scopes_and_sync_read_only():
    account = {"allowed_projects": ["p1"], "permissions": {"trips": "read", "rooms": "none", "transfers": "none"}}
    assert authorize_lan_tool_call("app_export_logistics_excel", {"task_id": "p1", "kind": "all"}, account)
    assert authorize_lan_tool_call("app_sync_master_live", {"task_id": "p1"}, account)
    account["allowed_hotels"] = ["hotel1"]
    account["permissions"]["rooms"] = "read"
    assert authorize_lan_tool_call("app_export_logistics_excel", {"task_id": "p1", "kind": "rooms"}, account)


def test_server_never_silently_changes_proxy_port(tmp_path):
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        with patch.dict("os.environ", {"WORKDESK_SERVER_MODE": "1"}):
            bridge = LocalWebBridge(tmp_path / "app.html", {}, preferred_port=occupied.getsockname()[1])
            with pytest.raises(OSError):
                bridge.start(bind_host="127.0.0.1")
