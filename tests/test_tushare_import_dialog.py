# coding: utf-8 -*-
"""Tushare 导入窗口使用配置中的接口地址并保存 Token。"""
from __future__ import annotations

import base64
import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt5.QtWidgets import QApplication

import duckdb_storage.viewer as viewer_module
import tushare_config


@pytest.fixture()
def qt_app():
    return QApplication.instance() or QApplication([])


def test_regular_dialog_uses_configured_endpoint(qt_app, monkeypatch):
    settings = SimpleNamespace(
        token="",
        use_proxy=False,
        proxy_url="",
        api_url="https://custom.example.test",
    )
    monkeypatch.setattr(viewer_module, "load_tushare_settings", lambda: settings)

    dialog = viewer_module.TushareImportDialog(object())
    try:
        assert dialog.windowTitle() == "从Tushare导入数据"
        assert dialog._read_proxy() == (False, "", "https://custom.example.test")
    finally:
        dialog.close()


def test_token_entered_in_the_dialog_is_saved_as_base64(monkeypatch):
    saved = {}
    monkeypatch.setattr(
        tushare_config.global_settings,
        "set_value",
        lambda key, value: saved.setdefault(key, value),
    )

    tushare_config.save_tushare_token("  abc123  ")

    assert saved["tushare_token"] == base64.b64encode(b"abc123").decode("ascii")
