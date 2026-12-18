# coding: utf-8 -*-
"""Eltdx 数据导入对话框。

股票池、周期、复权、日志与关闭语义复用 Tushare 导入窗口；隐藏
Tushare 专用接口配置，下载线程换成 ``EltdxImportThread``。
"""
from __future__ import annotations

from datetime import datetime

from PyQt5.QtWidgets import QMessageBox

from .viewer import TushareImportDialog


class EltdxImportDialog(TushareImportDialog):
    SHOW_TUSHARE_CONFIG = False
    MINUTE_PERIOD_TOOLTIP = (
        "分钟行情请求量较大，且历史越久翻页下载越慢；需要时再勾选。"
    )
    WARMUP_HINT_TEXT = (
        "提示：开始日期要早于回测开始日期，给均线、MACD 等指标留出预热期"
        "（例如用 60 日均线，至少往前多下 3 个月）。"
        "Eltdx 支持日线、1分钟、5分钟；分钟数据历史越久，翻页下载越慢。"
        "前/后复权列由 Eltdx 复权因子生成。"
    )
    ADJUSTMENT_GROUP_TITLE = (
        "价格字段（原始价为基础必存；复权价由 Eltdx 复权因子生成）"
    )

    def __init__(self, manager, parent=None):
        super().__init__(manager, parent, source_name="Eltdx")

    def start_import(self):
        self._close_after_stop = False
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self._import_start_time = datetime.now()
        self.import_eta_label.setText("预计剩余：--")

        stock_list = self.get_stock_list()
        if not stock_list:
            QMessageBox.warning(
                self, "错误", "股票列表为空，请至少选择或输入一只股票。"
            )
            self.start_btn.setEnabled(True)
            self.stop_btn.setEnabled(False)
            return

        periods = self.get_periods_config()
        if not periods:
            QMessageBox.warning(self, "错误", "请至少勾选一个数据周期。")
            self.start_btn.setEnabled(True)
            self.stop_btn.setEnabled(False)
            return

        date_pairs = []
        if self.period_1d_check.isChecked():
            date_pairs.append(
                ("1d", self.period_1d_start.date(), self.period_1d_end.date())
            )
        if self.period_1m_check.isChecked():
            date_pairs.append(
                ("1m", self.period_1m_start.date(), self.period_1m_end.date())
            )
        if self.period_5m_check.isChecked():
            date_pairs.append(
                ("5m", self.period_5m_start.date(), self.period_5m_end.date())
            )
        invalid_periods = [
            name for name, start, end in date_pairs if start > end
        ]
        if invalid_periods:
            QMessageBox.warning(
                self,
                "错误",
                "以下周期的开始日期晚于结束日期："
                + ", ".join(invalid_periods),
            )
            self.start_btn.setEnabled(True)
            self.stop_btn.setEnabled(False)
            return

        if not any([
            self.adj_none_check.isChecked(),
            self.adj_front_check.isChecked(),
            self.adj_back_check.isChecked(),
        ]):
            QMessageBox.warning(
                self, "错误", "请至少勾选一种复权方式（不复权 / 前复权 / 后复权）。"
            )
            self.start_btn.setEnabled(True)
            self.stop_btn.setEnabled(False)
            return

        self.log_text.clear()
        self.progress_bar.setValue(0)
        self._append_log(
            f"使用 Eltdx 开始下载，股票 {len(stock_list)} 只，"
            f"周期 {[p['period'] for p in periods]}"
        )

        try:
            if hasattr(self.manager, "close_all_no_checkpoint"):
                self.manager.close_all_no_checkpoint()
            elif hasattr(self.manager, "close_all"):
                self.manager.close_all()
        except Exception as exc:
            self._append_log(f"[警告] 导入前释放数据库连接失败: {exc}")

        from .eltdx_import_worker import EltdxImportThread

        self.import_thread = EltdxImportThread(
            stock_list=stock_list,
            periods=periods,
            manager=self.manager,
            force_overwrite=self.force_overwrite_check.isChecked(),
            parent=self,
        )
        self.import_thread.progress.connect(self._on_progress)
        self.import_thread.status.connect(self.import_status_label.setText)
        self.import_thread.log.connect(self._append_log)
        self.import_thread.lock_conflict.connect(self._on_lock_conflict)
        self.import_thread.enable_lock_prompt()
        self.import_thread.finished.connect(self._on_finished)
        self.import_thread.start()
