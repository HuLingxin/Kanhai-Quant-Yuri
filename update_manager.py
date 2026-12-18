# update_manager.py
"""Kanhai Quant（Yuri版）的更新检查。

更新只从本项目的 GitHub Releases 读取，发现新版本时只提示并给出链接：
- 不回头检查原版看海量化的更新通道，避免覆盖 Yuri 修改版；
- 从不强制更新；
- 不自动下载、不运行安装包、不结束任何进程。
"""
import logging
import threading

import requests
from PyQt5.QtCore import QObject, Qt, QUrl, pyqtSignal, pyqtSlot
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import QMessageBox

from kh_app_identity import ORIGINAL_PROJECT_URL, YURI_PROJECT_URL


GITHUB_REPO = "HuLingxin/Kanhai-Quant-Yuri"
LATEST_RELEASE_API = (
    f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
)
RELEASES_URL = f"{YURI_PROJECT_URL}/releases/latest"


class UpdateManager(QObject):
    update_available = pyqtSignal(dict)
    check_finished = pyqtSignal(bool, str)  # (成功/失败, 消息)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.parent = parent
        self.update_available.connect(self._dispatch_update_dialog, Qt.QueuedConnection)
        self.auto_check = True
        try:
            from version import get_channel, get_version, get_version_info
            self.current_version = get_version()
            self.update_channel = get_channel()
            self.version_info = get_version_info()
        except ImportError:
            logging.warning("无法导入version模块，使用默认版本信息")
            self.current_version = "0.0.0"
            self.update_channel = "stable"
            self.version_info = {
                "version": "0.0.0",
                "channel": "yuri",
                "app_name": "Kanhai Quant（Yuri版）",
            }

    def show_current_version(self):
        """显示当前版本信息"""
        info = (
            f"{self.version_info.get('app_name', 'Kanhai Quant（Yuri版）')}\n"
            f"版本: {self.current_version}\n"
            f"构建日期: {self.version_info.get('build_date', '')}\n"
            f"\n非原创修改版：基于看海量化回测平台（开源版）\n"
            f"原项目: {ORIGINAL_PROJECT_URL}\n"
            f"Yuri版仓库: {YURI_PROJECT_URL}"
        )
        if self.parent:
            QMessageBox.about(self.parent, "版本信息", info)
        return info

    @staticmethod
    def compare_versions(new_version, current_version):
        """new_version 比 current_version 新时返回 True（支持 V 前缀）。"""
        try:
            new_parts = [int(x) for x in str(new_version).lower().strip().lstrip('v').split('.')]
            current_parts = [int(x) for x in str(current_version).lower().strip().lstrip('v').split('.')]
        except (TypeError, ValueError):
            logging.warning(f"版本号无法比较: {new_version!r} / {current_version!r}")
            return False
        width = max(len(new_parts), len(current_parts))
        new_parts += [0] * (width - len(new_parts))
        current_parts += [0] * (width - len(current_parts))
        return new_parts > current_parts

    @staticmethod
    def _release_download_url(release: dict) -> str:
        """优先返回 Release 中的安装包/便携包，否则退回 Release 页面。"""
        for asset in release.get("assets") or ():
            name = str(asset.get("name") or "").lower()
            if name.endswith((".exe", ".zip")):
                url = str(asset.get("browser_download_url") or "").strip()
                if url:
                    return url
        return str(release.get("html_url") or RELEASES_URL)

    def check_for_updates(self, current_version):
        """在后台线程里查询本修改版的 GitHub Releases，避免阻塞界面。"""

        def _do_check():
            try:
                logging.info("开始检查软件更新（Kanhai Quant Yuri版）")
                response = requests.get(
                    LATEST_RELEASE_API,
                    headers={
                        "Accept": "application/vnd.github+json",
                        "User-Agent": "Kanhai-Quant-Yuri-Updater",
                    },
                    timeout=5,
                )
                if response.status_code == 404:
                    self.check_finished.emit(True, "当前已是最新版本")
                    return
                if response.status_code != 200:
                    self.check_finished.emit(False, f"服务器响应错误: {response.status_code}")
                    return
                data = response.json()
                tag = str(data.get("tag_name") or "").lstrip("vV")
                if not tag:
                    self.check_finished.emit(True, "当前已是最新版本")
                    return
                if self.compare_versions(tag, current_version):
                    version_info = {
                        "version": tag,
                        "tag_name": data.get("tag_name"),
                        "description": data.get("body") or "",
                        "download_url": self._release_download_url(data),
                        "html_url": data.get("html_url") or RELEASES_URL,
                    }
                    logging.info(f"发现新版本: {tag}")
                    self.update_available.emit(version_info)
                    self.check_finished.emit(True, f"发现新版本：{tag}")
                else:
                    self.check_finished.emit(True, "当前已是最新版本")
            except Exception as exc:  # noqa: BLE001 - 网络问题只记日志，不打扰用户
                logging.warning(f"检查更新时出错: {exc}")
                self.check_finished.emit(False, f"检查更新时出错: {exc}")

        threading.Thread(target=_do_check, daemon=True).start()

    @pyqtSlot(dict)
    def _dispatch_update_dialog(self, version_info):
        self._show_update_dialog(version_info)

    def _show_update_dialog(self, version_info):
        """提示有新版本（从不强制）；用户选择后在浏览器里打开下载页。"""
        try:
            download_url = version_info.get('download_url') or RELEASES_URL
            msg = QMessageBox(self.parent)
            msg.setIcon(QMessageBox.Information)
            msg.setWindowTitle("发现新版本")
            msg.setTextFormat(Qt.RichText)
            msg.setText(
                f"发现新版本 {version_info.get('version', '')}"
                f"<br>下载地址：<a href=\"{download_url}\">{download_url}</a>"
                f"<br>也可以在 GitHub Releases 页面查看本修改版的更新。"
            )
            msg.setInformativeText(f"更新说明：\n{version_info.get('description', '无更新说明')}")
            later_btn = msg.addButton("稍后", QMessageBox.NoRole)
            open_btn = msg.addButton("打开下载页", QMessageBox.ActionRole)
            msg.setDefaultButton(later_btn)
            msg.exec_()
            if msg.clickedButton() is open_btn:
                QDesktopServices.openUrl(QUrl(download_url))
        except Exception as exc:  # noqa: BLE001
            logging.error(f"显示更新对话框时出错: {exc}", exc_info=True)
