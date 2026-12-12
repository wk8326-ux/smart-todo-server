"""Regression tests for P0 hardening: error sanitization, CSS minification, and server-mode UI copy."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from web_bridge import invoke_registered_tool  # noqa: E402


def test_invoke_registered_tool_passes_business_value_error():
    def _bad_input():
        raise ValueError("至少保留一个启用的管理员账号")

    res = invoke_registered_tool({"demo": _bad_input}, "demo", {})
    assert res["isError"] is True
    assert res["content"][0]["text"] == "至少保留一个启用的管理员账号"


def test_invoke_registered_tool_sanitizes_unexpected_exception():
    def _crash():
        raise RuntimeError("secret internal path /srv/private/key.pem")

    res = invoke_registered_tool({"boom": _crash}, "boom", {})
    assert res["isError"] is True
    msg = res["content"][0]["text"]
    assert "服务内部错误" in msg
    assert "/srv/private/key.pem" not in msg


def test_dist_app_html_copy_cleaned_and_css_minified():
    html = (ROOT / "dist" / "app.html").read_text(encoding="utf-8")
    for leaked in (
        "模型：gemini-4-hydrogen-high",
        "Hydrogen High",
        "派发 AGY 清洗失败",
        "当前没有需要 AGY 清洗的未识别项",
        "请输入登录口令",
    ):
        assert leaked not in html, f"Found leaked legacy copy: {leaked}"
    # Verify CSS was minified (multi-line CSS section banners should be stripped)
    assert "/* === v2.2 Sidebar Spine" not in html


if __name__ == "__main__":
    test_invoke_registered_tool_passes_business_value_error()
    test_invoke_registered_tool_sanitizes_unexpected_exception()
    test_dist_app_html_copy_cleaned_and_css_minified()
    print("[OK] P0 standalone verification passed (3/3)")
