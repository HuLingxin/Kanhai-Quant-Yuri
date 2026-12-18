# coding: utf-8 -*-
"""Eltdx 导入工作线程：复用 Tushare 导入线程的增量规划/落库/锁重试骨架。"""
from __future__ import annotations

import math
from typing import Any, Dict

import pandas as pd

from .eltdx_importer import EltdxImporter, apply_eltdx_adjustment, is_index_code
from .incremental import (
    RAW_PRICE_COLUMNS,
    normalize_date8,
    validate_adjustment_coverage,
)
from .manager import DuckDBManager
from .tushare_import_worker import TushareImportThread


class EltdxImportThread(TushareImportThread):
    """Eltdx 数据下载线程。"""

    SOURCE_NAME = "Eltdx"

    def __init__(
        self,
        stock_list,
        periods,
        manager: DuckDBManager,
        force_overwrite: bool = False,
        parent=None,
    ):
        super().__init__(
            token="",
            use_proxy=False,
            proxy_url="",
            stock_list=stock_list,
            periods=periods,
            manager=manager,
            api_url="",
            force_overwrite=force_overwrite,
            parent=parent,
        )

    def _create_importer(self):
        return EltdxImporter()

    def _connection_prompt(self) -> str:
        return "正在验证 Eltdx 连接..."

    def _connection_failed_message(self, message: str) -> str:
        return f"Eltdx 连接验证失败: {message}"

    def _download_raw_frame(
        self,
        importer,
        stock_code: str,
        period: str,
        start_date,
        end_date,
    ):
        frame = importer.download_raw(
            stock_code, period, start_date, end_date,
        )
        if str(period).lower() == "1d" and not is_index_code(stock_code):
            frame = self._fill_daily_suspensions(
                frame, stock_code, start_date, end_date,
            )
            added = int(frame.attrs.get("eltdx_filled_days", 0) or 0)
            if added:
                self.log.emit(
                    f"[Eltdx] {stock_code} 1d 补齐 {added} 个停牌/无成交交易日"
                    "（零成交量），使日线覆盖完整；停牌标记已写入"
                )
        return frame

    @staticmethod
    def _positive_finite(value) -> bool:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return False
        return math.isfinite(number) and number > 0

    def _fill_daily_suspensions(
        self,
        frame: pd.DataFrame,
        stock_code: str,
        start_date,
        end_date,
    ) -> pd.DataFrame:
        """Eltdx 日线不返回停牌/未上市日；按 khQuant 完整日口径补齐停牌行。

        - 上市前/退市后的日期由 listing_dates.csv 裁剪，不参与补行；
        - 区间内缺少的交易日补一行零成交量 OHLC=上一收盘价；
        - 若没有任何历史收盘价（如代码根本无数据），保持原样，让真实
          失败继续被记录，避免把“拿不到数据”伪装成停牌。
        """
        if frame is None:
            frame = pd.DataFrame()
        else:
            frame = frame.copy()
        frame.attrs = dict(getattr(frame, "attrs", {}) or {})
        expected, _ignored = self._expected_trade_dates_for_stock(
            stock_code,
            normalize_date8(start_date),
            normalize_date8(end_date),
        )
        if not expected:
            frame.attrs["eltdx_filled_days"] = 0
            return frame

        actual_dates = set()
        actual_closes = {}
        if not frame.empty and {"time", "close"}.issubset(frame.columns):
            times = pd.to_datetime(frame["time"], errors="coerce")
            closes = pd.to_numeric(frame["close"], errors="coerce")
            for date_value, close_value in zip(times, closes):
                if pd.isna(date_value):
                    continue
                date8 = date_value.strftime("%Y%m%d")
                actual_dates.add(date8)
                if self._positive_finite(close_value):
                    actual_closes[date8] = float(close_value)

        last_close = frame.attrs.get("eltdx_previous_close")
        if (
            not self._positive_finite(last_close)
            and not frame.empty
            and "preClose" in frame.columns
        ):
            first_row = frame.sort_values("time").iloc[0]
            first_pre_close = first_row.get("preClose")
            if self._positive_finite(first_pre_close):
                last_close = first_pre_close

        synthetic = []
        for date8 in expected:
            if date8 in actual_dates:
                if date8 in actual_closes:
                    last_close = actual_closes[date8]
                continue
            if not self._positive_finite(last_close):
                continue
            synthetic.append({
                "time": pd.Timestamp(date8) + pd.Timedelta(hours=9, minutes=30),
                "open": float(last_close),
                "high": float(last_close),
                "low": float(last_close),
                "close": float(last_close),
                "volume": 0.0,
                "amount": 0.0,
                "preClose": float(last_close),
                "suspendFlag": 1,
            })

        frame.attrs["eltdx_filled_days"] = len(synthetic)
        if not synthetic:
            return frame
        filled = pd.DataFrame(synthetic)
        result = pd.concat([frame, filled], ignore_index=True, sort=False)
        result = result.sort_values("time").reset_index(drop=True)
        if "suspendFlag" in result.columns:
            result["suspendFlag"] = (
                pd.to_numeric(result["suspendFlag"], errors="coerce")
                .fillna(0)
                .astype("int64")
            )
        attrs = dict(frame.attrs)
        attrs.setdefault("volume_unit", "lots")
        attrs.setdefault("amount_unit", "CNY")
        attrs.setdefault("khquant_unit_contract", 1)
        result.attrs = attrs
        return result

    def _refresh_adjustment_columns(
        self,
        importer,
        mgr: DuckDBManager,
        stock_code: str,
        period: str,
        start_date,
        end_date,
        *,
        do_front: bool,
        do_back: bool,
        factor_cache: Dict[str, Any] | None = None,
    ) -> int:
        """用 Eltdx 复权因子重算本地完整 raw 历史的前/后复权列。"""
        if not (do_front or do_back):
            return 0

        df_raw = self._run_lockable(
            lambda: mgr.get_kline_data(
                stock_code,
                period,
                fields=list(RAW_PRICE_COLUMNS),
            ),
            mgr, stock_code, period, "读取本地 raw 行情",
        )
        try:
            mgr.close_stock_connection(stock_code, skip_checkpoint=True)
        except Exception:
            pass

        if df_raw is None or df_raw.empty:
            raise RuntimeError(
                f"{stock_code} {period} 本地 raw 行情为空，无法计算复权"
            )

        if factor_cache is not None and stock_code in factor_cache:
            factors = factor_cache[stock_code]
        else:
            factors = importer.download_adj_factor(stock_code)
            if factor_cache is not None:
                factor_cache[stock_code] = factors

        result = df_raw[["time"]].copy()
        selected_columns = []
        suffixes = []
        for mode, suffix, enabled, label in (
            ("qfq", "front", do_front, "前复权"),
            ("hfq", "back", do_back, "后复权"),
        ):
            if not enabled:
                continue
            adjusted = apply_eltdx_adjustment(df_raw, factors, mode)
            for field in RAW_PRICE_COLUMNS:
                column = f"{field}_{suffix}"
                if column not in adjusted.columns or adjusted[column].isna().all():
                    raise RuntimeError(
                        f"{stock_code} {label}列 {column} 无有效数据"
                    )
                result[column] = adjusted[column].values
                selected_columns.append(column)
            suffixes.append(suffix)

        if not selected_columns:
            return 0
        expected_updates = validate_adjustment_coverage(
            df_raw,
            result,
            suffixes,
            period=period,
        )
        updated = int(self._run_lockable(
            lambda: mgr.update_kline_columns(
                result,
                stock_code,
                period,
                columns=selected_columns,
            ),
            mgr, stock_code, period, "刷新复权列",
        ) or 0)
        if updated != expected_updates:
            raise RuntimeError(
                f"{stock_code} {period} 复权刷新仅匹配 "
                f"{updated}/{expected_updates} 行，"
                "已保留 raw 并标记为待核验"
            )
        return updated
