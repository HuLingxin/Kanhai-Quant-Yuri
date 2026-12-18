# coding: utf-8 -*-
"""非原创声明、原项目地址和 Yuri 版本标识必须留在显眼位置。"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_readme_has_prominent_non_original_notice():
    text = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
    head = text[:2500]
    assert "非原创声明" in head
    assert "https://github.com/khscience/OSkhQuant" in head
    assert "https://github.com/HuLingxin/Kanhai-Quant-Yuri" in head
    assert "Yuri版" in head


def test_identity_and_version_are_yuri_edition():
    import kh_app_identity
    from version import get_version

    assert kh_app_identity.APP_NAME == "Kanhai Quant（Yuri版）"
    assert kh_app_identity.ORIGINAL_PROJECT_URL == "https://github.com/khscience/OSkhQuant"
    assert kh_app_identity.YURI_PROJECT_URL == "https://github.com/HuLingxin/Kanhai-Quant-Yuri"
    assert get_version() == "2.3.0"


def test_in_app_disclaimer_and_status_bar_keep_attribution():
    source = open(os.path.join(ROOT, "GUIkhQuant.py"), encoding="utf-8").read()
    assert "非原创声明" in source
    assert "非原创修改版" in source
    assert "ORIGINAL_PROJECT_URL" in source
