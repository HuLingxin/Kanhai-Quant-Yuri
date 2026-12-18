# coding: utf-8 -*-
"""Eltdx 数据管理入口与导入线程接线测试。"""
from __future__ import annotations

import os
import datetime as dt

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
import pandas as pd
from PyQt5.QtWidgets import QApplication, QToolBar

import duckdb_storage.eltdx_import_worker as eltdx_worker
import duckdb_storage.viewer as viewer_module
from duckdb_storage.eltdx_import_dialog import EltdxImportDialog
from duckdb_storage.eltdx_import_worker import EltdxImportThread
from duckdb_storage.eltdx_importer import EltdxImporter
from duckdb_storage.manager import DuckDBManager
from duckdb_storage.units import normalize_kline_units


class _FakeManager:
    def __init__(self):
        self.data_root = ""
        self.closed = False

    def close_all_no_checkpoint(self):
        self.closed = True


@pytest.fixture()
def qt_app():
    return QApplication.instance() or QApplication([])


def test_dialog_uses_eltdx_source_without_tushare_config(qt_app):
    dialog = EltdxImportDialog(_FakeManager())
    try:
        assert dialog.windowTitle() == "从Eltdx导入数据"
        assert dialog.SHOW_TUSHARE_CONFIG is False
        assert "Eltdx" in dialog.WARMUP_HINT_TEXT
    finally:
        dialog.close()


def test_dialog_start_builds_eltdx_thread(qt_app, monkeypatch):
    manager = _FakeManager()
    dialog = EltdxImportDialog(manager)
    started = []
    monkeypatch.setattr(
        eltdx_worker.EltdxImportThread,
        "start",
        lambda self: started.append(self),
    )
    try:
        dialog.manual_radio.setChecked(True)
        dialog.manual_edit.setPlainText("600000.SH")
        dialog.start_import()

        assert manager.closed is True
        assert len(started) == 1
        thread = started[0]
        assert isinstance(thread, EltdxImportThread)
        assert thread.stock_list == ["600000.SH"]
        assert thread.periods[0]["period"] == "1d"
    finally:
        dialog.close()


def test_toolbar_has_eltdx_entry(qt_app, monkeypatch):
    viewer = viewer_module.DuckDBViewer(data_root=None)
    try:
        toolbar = viewer.findChild(QToolBar, "DataManagerToolbar")
        action = next(
            item for item in toolbar.actions()
            if item.text() == "Eltdx导入"
        )
        calls = []
        monkeypatch.setattr(
            viewer, "show_eltdx_import_dialog",
            lambda: calls.append(True),
        )
        action.trigger()
        assert calls == [True]
    finally:
        viewer.close()


def test_eltdx_thread_delegates_raw_fetch(qt_app):
    worker = EltdxImportThread([], [], _FakeManager())
    received = []

    class _Importer:
        def download_raw(self, *args):
            received.append(args)
            return pd.DataFrame()

    try:
        result = worker._download_raw_frame(
            _Importer(), "600000.SH", "1d", "20260101", "20260105",
        )
        assert result.empty
        assert received == [
            ("600000.SH", "1d", "20260101", "20260105"),
        ]
        assert isinstance(worker._create_importer(), EltdxImporter)
        assert worker.SOURCE_NAME == "Eltdx"
    finally:
        worker.deleteLater()


def test_listing_dates_trim_expected_pre_listing_days(qt_app):
    worker = EltdxImportThread([], [], _FakeManager())

    class _CoverageStub:
        read_only = True

        def get_existing_date_completeness(self, *args, **kwargs):
            return {}

    try:
        plan = worker._get_incremental_plan(
            _CoverageStub(),
            "301707.SZ",
            "1d",
            "20150101",
            "20261217",
            now=dt.datetime(2026, 12, 18, 16, 0),
        )
        assert plan.expected_dates[0] == "20260807"
        assert "20150105" not in plan.expected_dates
        assert "20260806" not in plan.expected_dates
    finally:
        worker.deleteLater()


def test_fill_daily_suspensions_adds_zero_volume_rows(qt_app):
    worker = EltdxImportThread([], [], _FakeManager())
    frame = pd.DataFrame({
        "time": pd.to_datetime(["2015-09-09 09:30"]),
        "open": [12.19], "high": [12.19], "low": [12.19], "close": [12.19],
        "volume": [100.0], "amount": [1000.0], "preClose": [12.18],
    })
    frame.attrs["eltdx_previous_close"] = 12.19
    try:
        filled = worker._fill_daily_suspensions(
            frame, "600626.SH", "20150909", "20150911",
        )
        assert filled["time"].dt.strftime("%Y%m%d").tolist() == [
            "20150909", "20150910", "20150911",
        ]
        row = filled[
            filled["time"].dt.strftime("%Y%m%d") == "20150910"
        ].iloc[0]
        assert row["close"] == pytest.approx(12.19)
        assert row["volume"] == 0
        assert row["amount"] == 0
        assert row["preClose"] == pytest.approx(12.19)
        assert row["suspendFlag"] == 1
    finally:
        worker.deleteLater()


def test_fill_daily_suspensions_respects_listing_date(qt_app):
    worker = EltdxImportThread([], [], _FakeManager())
    empty = pd.DataFrame()
    empty.attrs["eltdx_previous_close"] = 10.0
    try:
        filled = worker._fill_daily_suspensions(
            empty, "301707.SZ", "20260701", "20260810",
        )
        assert filled["time"].dt.strftime("%Y%m%d").tolist() == [
            "20260807", "20260810",
        ]
        assert filled["volume"].tolist() == [0.0, 0.0]
    finally:
        worker.deleteLater()


def test_fill_daily_suspensions_does_not_invent_data_without_history(qt_app):
    worker = EltdxImportThread([], [], _FakeManager())
    empty = pd.DataFrame()
    try:
        filled = worker._fill_daily_suspensions(
            empty, "002717.SZ", "20150101", "20261217",
        )
        assert filled.empty
        assert filled.attrs["eltdx_filled_days"] == 0
    finally:
        worker.deleteLater()


def test_eltdx_thread_refreshes_front_and_back_columns(qt_app, tmp_path):
    manager = DuckDBManager(data_root=str(tmp_path))
    frame = pd.DataFrame({
        "time": pd.to_datetime([
            "2024-01-04 09:30", "2024-01-05 09:30",
            "2024-01-10 09:30", "2024-01-11 09:30",
        ]),
        "open": [10.0, 10.0, 10.0, 10.0],
        "high": [10.1, 10.1, 10.1, 10.1],
        "low": [9.9, 9.9, 9.9, 9.9],
        "close": [10.0, 10.0, 10.0, 10.0],
        "volume": [100.0, 100.0, 100.0, 100.0],
        "amount": [1000.0, 1000.0, 1000.0, 1000.0],
    })
    factors = pd.DataFrame([
        {
            "trade_date": "20240105", "date": dt.date(2024, 1, 5),
            "qfq_scale": 0.5, "qfq_offset": 1.0,
            "hfq_scale": 2.0, "hfq_offset": 0.5,
        },
        {
            "trade_date": "20240110", "date": dt.date(2024, 1, 10),
            "qfq_scale": 0.8, "qfq_offset": 0.2,
            "hfq_scale": 1.5, "hfq_offset": 0.1,
        },
    ])
    worker = EltdxImportThread([], [], manager)

    class _FactorImporter:
        request_count = 0
        request_times = []

        def download_adj_factor(self, stock_code):
            return factors

    try:
        manager.save_kline_data(
            df=frame,
            stock_code="600000.SH",
            period="1d",
            dividend_type="none",
            skip_metadata=True,
        )
        updated = worker._refresh_adjustment_columns(
            _FactorImporter(),
            manager,
            "600000.SH",
            "1d",
            "20240104",
            "20240111",
            do_front=True,
            do_back=True,
            factor_cache={},
        )
        assert updated == 4
        stored = manager.get_kline_data("600000.SH", "1d")
        assert stored["close_front"].tolist() == pytest.approx(
            [6.0, 8.2, 10.0, 10.0]
        )
        assert stored["close_back"].tolist() == pytest.approx(
            [10.0, 20.5, 15.1, 15.1]
        )
    finally:
        worker.deleteLater()
        manager.close_all_no_checkpoint()


def _daily_frame(start8: str, end8: str):
    dates = pd.date_range(
        pd.Timestamp(start8), pd.Timestamp(end8), freq="D"
    )
    count = len(dates)
    frame = pd.DataFrame({
        "time": dates + pd.Timedelta(hours=9, minutes=30),
        "open": [10.0] * count,
        "high": [10.1] * count,
        "low": [9.9] * count,
        "close": [10.0 + index * 0.1 for index in range(count)],
        "volume": [100.0] * count,
        "amount": [1000.0] * count,
    })
    return normalize_kline_units(frame, source_volume_unit="lots")


def test_eltdx_worker_incremental_fill_only_fetches_missing_days(
    qt_app, tmp_path, monkeypatch
):
    manager = DuckDBManager(data_root=str(tmp_path))
    calls = []

    class _Importer:
        request_count = 0
        request_times = []

        def test_connection(self):
            return True, "ok"

        def get_latest_trade_date(self):
            return "20261217"

        def download_raw(self, stock_code, period, start_date, end_date):
            calls.append((stock_code, period, str(start_date), str(end_date)))
            return _daily_frame(str(start_date)[:8], str(end_date)[:8])

        def download_index_daily(self, *args, **kwargs):
            raise AssertionError("benchmark disabled in this test")

    importer = _Importer()
    monkeypatch.setattr(
        EltdxImportThread, "_ensure_benchmark_data", lambda self, *args: 0
    )
    monkeypatch.setattr(
        EltdxImportThread, "_create_importer", lambda self: importer
    )

    def run_range(start, end):
        worker = EltdxImportThread(
            stock_list=["600000.SH"],
            periods=[{
                "period": "1d",
                "start_date": start,
                "end_date": end,
                "adj_none": True,
                "adj_front": False,
                "adj_back": False,
            }],
            manager=manager,
            force_overwrite=False,
        )
        worker.run()
        return worker.last_results

    try:
        first = run_range("20261215", "20261216")
        assert first["total_records"] == 2
        assert len(calls) == 1

        second = run_range("20261215", "20261217")
        assert second["total_records"] == 1
        assert calls[-1][2] == "20261217"
        stored = manager.get_kline_data("600000.SH", "1d")
        assert stored["time"].dt.strftime("%Y%m%d").tolist() == [
            "20261215", "20261216", "20261217",
        ]
    finally:
        manager.close_all_no_checkpoint()


def test_eltdx_worker_fills_missing_suspension_day(
    qt_app, tmp_path, monkeypatch
):
    manager = DuckDBManager(data_root=str(tmp_path))

    class _Importer:
        request_count = 0
        request_times = []

        def test_connection(self):
            return True, "ok"

        def get_latest_trade_date(self):
            return "20261217"

        def download_raw(self, stock_code, period, start_date, end_date):
            frame = _daily_frame("20150909", "20150911")
            frame = frame[
                frame["time"].dt.strftime("%Y%m%d") != "20150910"
            ].reset_index(drop=True)
            frame.attrs["eltdx_previous_close"] = 10.0
            return frame

        def download_index_daily(self, *args, **kwargs):
            raise AssertionError("benchmark disabled in this test")

    importer = _Importer()
    monkeypatch.setattr(
        EltdxImportThread, "_ensure_benchmark_data", lambda self, *args: 0
    )
    monkeypatch.setattr(
        EltdxImportThread, "_create_importer", lambda self: importer
    )
    worker = EltdxImportThread(
        stock_list=["600626.SH"],
        periods=[{
            "period": "1d",
            "start_date": "20150909",
            "end_date": "20150911",
            "adj_none": True,
            "adj_front": False,
            "adj_back": False,
        }],
        manager=manager,
        force_overwrite=False,
    )
    try:
        worker.run()
        assert worker.last_results["unresolved"] == []
        stored = manager.get_kline_data("600626.SH", "1d")
        assert stored["time"].dt.strftime("%Y%m%d").tolist() == [
            "20150909", "20150910", "20150911",
        ]
        suspended = stored[
            stored["time"].dt.strftime("%Y%m%d") == "20150910"
        ].iloc[0]
        assert suspended["volume"] == 0
        assert suspended["close"] == pytest.approx(10.0)
        assert suspended["suspendFlag"] == 1
    finally:
        worker.deleteLater()
        manager.close_all_no_checkpoint()
