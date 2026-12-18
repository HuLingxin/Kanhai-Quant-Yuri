# coding: utf-8 -*-
"""Eltdx（通达信 MAC 通道）数据源适配。

只负责取数、时间/单位/复权口径转换；落库和增量缺口由
``TushareImportThread`` 的既有流程与 ``DuckDBManager`` 完成。
"""
from __future__ import annotations

import datetime as dt
import math
import time
from typing import Optional

import numpy as np
import pandas as pd

from security_type_utils import split_security_code

from .units import normalize_kline_units


_ELTDX_PERIODS = {"1d": "day", "1m": "1m", "5m": "5m"}
_PAGE_SIZE = 800
_MAX_PAGES = {"1d": 2000, "1m": 500, "5m": 1000}
_CN_TZ = dt.timezone(dt.timedelta(hours=8))
_DEFAULT_HOSTS = (
    "180.153.18.170:7709",
    "180.153.18.172:80",
    "117.34.114.20:7709",
    "119.147.212.81:7709",
    "218.75.126.9:7709",
    "60.191.117.167:7709",
    "124.160.88.183:7709",
    "14.215.128.18:7709",
    "47.106.128.85:7709",
    "112.74.48.98:7709",
)
_FACTOR_COLUMNS = [
    "trade_date", "date", "qfq_scale", "qfq_offset",
    "hfq_scale", "hfq_offset",
]


def normalize_eltdx_code(stock_code: str) -> str:
    """``600000.SH`` / ``830001.BJ`` → ``sh600000`` / ``bj830001``。"""
    code, market = split_security_code(stock_code)
    if not code:
        return ""
    if market:
        return f"{market.lower()}{code}"
    if code.startswith(("6", "9")):
        return f"sh{code}"
    if code.startswith(("4", "8")):
        return f"bj{code}"
    return f"sz{code}"


def is_index_code(stock_code: str) -> bool:
    """与 Tushare 侧的指数分类保持一致，仅用于避免给指数请求复权因子。"""
    code, market = split_security_code(stock_code)
    return (
        (market == "SH" and code.startswith("000"))
        or (market == "SZ" and code.startswith("399"))
        or (market == "BJ" and code.startswith("899"))
    )


def _to_naive_cn(value):
    if getattr(value, "tzinfo", None) is not None:
        return value.astimezone(_CN_TZ).replace(tzinfo=None)
    return value


def _safe_number(value) -> float:
    if value is None:
        return math.nan
    try:
        return float(value)
    except (TypeError, ValueError):
        return math.nan


def _parse_bound(value, *, end: bool = False) -> tuple[dt.datetime, bool]:
    """解析下载计划里的日期/时间边界，返回 ``(datetime, 是否含时间)``。"""
    if isinstance(value, dt.datetime):
        return value, True
    if isinstance(value, dt.date):
        return dt.datetime.combine(value, dt.time.max if end else dt.time.min), False
    text = str(value or "").strip()
    if not text:
        raise ValueError("Eltdx 下载区间不能为空")
    if len(text) == 8 and text.isdigit():
        parsed = dt.datetime.strptime(text, "%Y%m%d")
        if end:
            parsed = parsed.replace(hour=23, minute=59, second=59)
        return parsed, False
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y%m%d %H:%M:%S",
        "%Y%m%d %H:%M",
        "%Y-%m-%d",
    ):
        try:
            parsed = dt.datetime.strptime(text, fmt)
        except ValueError:
            continue
        if fmt == "%Y-%m-%d":
            if end:
                parsed = parsed.replace(hour=23, minute=59, second=59)
            return parsed, False
        return parsed, True
    raise ValueError(f"无法识别 Eltdx 区间日期: {value!r}")


def apply_eltdx_adjustment(
    df_raw: pd.DataFrame,
    factors: Optional[pd.DataFrame],
    mode: str,
) -> pd.DataFrame:
    """按 Eltdx 复权因子生成前/后复权 OHLC 列（分钟按交易日期同口径）。"""
    if df_raw is None or df_raw.empty:
        return df_raw
    if mode not in ("qfq", "hfq"):
        raise ValueError(f"不支持的 Eltdx 复权方式: {mode}")
    suffix = "front" if mode == "qfq" else "back"
    result = df_raw.copy()
    raw_columns = [column for column in ("open", "high", "low", "close")
                   if column in result.columns]
    if not raw_columns:
        return result
    if factors is None or factors.empty:
        for column in raw_columns:
            result[f"{column}_{suffix}"] = result[column]
        return result

    factor_frame = factors.copy()
    factor_frame["date"] = pd.to_datetime(
        factor_frame["date"], errors="coerce"
    ).dt.normalize()
    factor_frame = (
        factor_frame.dropna(subset=["date"])
        .sort_values("date")
        .drop_duplicates(subset=["date"], keep="last")
        .reset_index(drop=True)
    )
    if factor_frame.empty:
        for column in raw_columns:
            result[f"{column}_{suffix}"] = result[column]
        return result

    factor_dates = factor_frame["date"].to_numpy(dtype="datetime64[ns]")
    bar_dates = pd.to_datetime(result["time"], errors="coerce").dt.normalize()
    bar_values = bar_dates.to_numpy(dtype="datetime64[ns]")
    if mode == "qfq":
        positions = np.searchsorted(factor_dates, bar_values, side="right")
        valid = positions < len(factor_dates)
        scales = np.ones(len(result), dtype=float)
        offsets = np.zeros(len(result), dtype=float)
        if valid.any():
            scales[valid] = pd.to_numeric(
                factor_frame["qfq_scale"], errors="coerce"
            ).to_numpy()[positions[valid]]
            offsets[valid] = pd.to_numeric(
                factor_frame["qfq_offset"], errors="coerce"
            ).to_numpy()[positions[valid]]
    else:
        positions = np.searchsorted(factor_dates, bar_values, side="right") - 1
        valid = positions >= 0
        scales = np.ones(len(result), dtype=float)
        offsets = np.zeros(len(result), dtype=float)
        if valid.any():
            scales[valid] = pd.to_numeric(
                factor_frame["hfq_scale"], errors="coerce"
            ).to_numpy()[positions[valid]]
            offsets[valid] = pd.to_numeric(
                factor_frame["hfq_offset"], errors="coerce"
            ).to_numpy()[positions[valid]]

    for column in raw_columns:
        raw_values = pd.to_numeric(result[column], errors="coerce").to_numpy(
            dtype=float
        )
        result[f"{column}_{suffix}"] = np.round(
            raw_values * scales + offsets, 3
        )
    return result


class EltdxImporter:
    """Eltdx 取数器；实例独占一条/一组 MAC 连接。"""

    def __init__(self, hosts=None, timeout: float = 6.0):
        self._hosts = tuple(hosts) if hosts else _DEFAULT_HOSTS
        self._timeout = float(timeout or 6.0)
        self._client = None
        self.request_count = 0
        self.request_times = []

    # ── 连接与请求计数 ──

    def _record_request(self) -> None:
        self.request_count += 1
        now = time.time()
        self.request_times.append(now)
        self.request_times = [
            value for value in self.request_times if now - value <= 60
        ]

    def close(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def _ensure_client(self):
        if self._client is not None:
            return self._client
        try:
            from eltdx import TdxClient
        except ImportError as exc:
            raise RuntimeError(
                "当前环境未安装 eltdx，无法使用 Eltdx 数据源"
            ) from exc
        try:
            self._client = TdxClient.from_hosts(
                list(self._hosts),
                timeout=self._timeout,
                probe_hosts=True,
            )
        except Exception as exc:
            self._client = None
            raise RuntimeError(f"Eltdx 连接失败: {exc}") from exc
        return self._client

    def _reset_client(self) -> None:
        self.close()

    def _bars_page(self, code: str, period: str, start: int, count: int):
        last_error = None
        for _attempt in range(2):
            try:
                client = self._ensure_client()
                series = client.bars.get(
                    code, period=period, start=start, count=count, adjust=None,
                )
                self._record_request()
                return series
            except Exception as exc:
                last_error = exc
                self._reset_client()
        raise RuntimeError(
            f"Eltdx 获取 {code} {period} K线失败: {last_error}"
        ) from last_error

    def _factors(self, code: str):
        last_error = None
        for _attempt in range(2):
            try:
                client = self._ensure_client()
                response = client.corporate.adjustment_factors(code)
                self._record_request()
                return response
            except Exception as exc:
                last_error = exc
                self._reset_client()
        raise RuntimeError(
            f"Eltdx 获取 {code} 复权因子失败: {last_error}"
        ) from last_error

    # ── 公开接口 ──

    def test_connection(self) -> tuple[bool, str]:
        try:
            series = self._bars_page("sh600000", "day", 0, 1)
            bars = tuple(getattr(series, "bars", ()) or ())
            if not bars:
                return False, "Eltdx 连接失败: 600000 日线返回空"
            host = getattr(self._client, "host", None) or "自动选择"
            return True, f"Eltdx 连接成功（{host}）"
        except Exception as exc:
            return False, f"Eltdx 连接失败: {exc}"

    def get_latest_trade_date(self, ts_code: str = "000001.SZ") -> str:
        try:
            series = self._bars_page("sh000001", "day", 0, 1)
            bars = tuple(getattr(series, "bars", ()) or ())
            if bars:
                return _to_naive_cn(bars[-1].time).strftime("%Y%m%d")
        except Exception:
            pass
        return dt.date.today().strftime("%Y%m%d")

    def _bars_to_frame(self, bars, period: str) -> pd.DataFrame:
        rows = []
        for bar in bars:
            rows.append((
                _to_naive_cn(bar.time),
                _safe_number(getattr(bar, "open", None)),
                _safe_number(getattr(bar, "high", None)),
                _safe_number(getattr(bar, "low", None)),
                _safe_number(getattr(bar, "close", None)),
                _safe_number(getattr(bar, "volume_lots", None)),
                _safe_number(getattr(bar, "amount", None)),
                (
                    _safe_number(getattr(bar, "last_close_price_milli", None))
                    / 1000.0
                ),
            ))
        if not rows:
            return pd.DataFrame()
        frame = pd.DataFrame(rows, columns=[
            "time", "open", "high", "low", "close", "volume", "amount",
            "_last_close",
        ])
        frame["time"] = pd.to_datetime(frame["time"])
        return frame

    def _fetch_pages(self, code: str, period: str, start_dt: dt.datetime) -> pd.DataFrame:
        eltdx_period = _ELTDX_PERIODS[period]
        max_pages = _MAX_PAGES[period]
        frames = []
        offset = 0
        first_page = True
        for _page_number in range(max_pages):
            series = self._bars_page(
                code, eltdx_period, offset, _PAGE_SIZE,
            )
            bars = tuple(getattr(series, "bars", ()) or ())
            if not bars:
                break
            frame = self._bars_to_frame(bars, period)
            if frame.empty:
                break
            frames.append(frame)
            if first_page:
                first_page = False
                if start_dt.date() > frame["time"].max().date():
                    return pd.DataFrame()
            oldest_date = frame["time"].min().date()
            threshold = (
                start_dt.date() - dt.timedelta(days=1)
                if period == "1d" else start_dt.date()
            )
            if oldest_date <= threshold or len(bars) < _PAGE_SIZE:
                break
            offset += len(bars)
        else:
            raise RuntimeError(
                f"Eltdx {code} {period} 历史超过 {max_pages} 页仍"
                f"未覆盖 {start_dt.date():%Y%m%d}，请缩小日期范围"
            )
        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, ignore_index=True)

    def _prepare_frame(
        self,
        frame: pd.DataFrame,
        period: str,
        start_dt: dt.datetime,
        end_dt: dt.datetime,
    ) -> pd.DataFrame:
        if frame is None or frame.empty:
            return pd.DataFrame()
        frame = frame.sort_values("time")
        frame = frame.drop_duplicates(subset=["time"], keep="last")
        frame = frame.reset_index(drop=True)
        frame["_date"] = frame["time"].dt.normalize()
        if period == "1d":
            frame = (
                frame.drop_duplicates(subset=["_date"], keep="last")
                .sort_values("_date")
                .reset_index(drop=True)
            )
            frame["preClose"] = frame["close"].shift(1)
            frame["preClose"] = frame["preClose"].fillna(frame["_last_close"])
            start_date = pd.Timestamp(start_dt.date())
            end_date = pd.Timestamp(end_dt.date())
            frame = frame[
                (frame["_date"] >= start_date) & (frame["_date"] <= end_date)
            ]
            frame["time"] = frame["_date"] + pd.Timedelta(hours=9, minutes=30)
        else:
            start_ts = pd.Timestamp(start_dt)
            end_ts = pd.Timestamp(end_dt)
            frame = frame[
                (frame["time"] >= start_ts) & (frame["time"] <= end_ts)
            ]
        columns = ["time", "open", "high", "low", "close", "volume", "amount"]
        if period == "1d" and "preClose" in frame.columns:
            columns.append("preClose")
        frame = frame[[column for column in columns if column in frame.columns]]
        frame = frame.sort_values("time").reset_index(drop=True)
        return normalize_kline_units(frame, source_volume_unit="lots")

    def _previous_close_before(
        self,
        frame: pd.DataFrame,
        period: str,
        start_dt: dt.datetime,
    ) -> float:
        """取请求区间之前最后一根 K 线的收盘价，供停牌日零成交量行使用。"""
        if frame is None or frame.empty or "time" not in frame.columns:
            return math.nan
        ordered = frame.sort_values("time")
        times = pd.to_datetime(ordered["time"], errors="coerce")
        if period == "1d":
            cutoff = pd.Timestamp(start_dt.date())
            mask = times.dt.normalize() < cutoff
        else:
            cutoff = pd.Timestamp(start_dt)
            mask = times < cutoff
        before = ordered[mask]
        if not before.empty:
            return _safe_number(before.iloc[-1].get("close"))
        in_range = ordered[~mask]
        if not in_range.empty:
            return _safe_number(in_range.iloc[0].get("_last_close"))
        return math.nan

    def download_raw(
        self,
        stock_code: str,
        period: str,
        start_date,
        end_date,
    ) -> pd.DataFrame:
        period = str(period or "").strip().lower()
        if period not in _ELTDX_PERIODS:
            raise ValueError(f"Eltdx 不支持的周期: {period}")
        code = normalize_eltdx_code(stock_code)
        if not code:
            raise ValueError(f"无法识别证券代码: {stock_code}")
        start_dt, _start_has_time = _parse_bound(start_date, end=False)
        end_dt, _end_has_time = _parse_bound(end_date, end=True)
        if start_dt > end_dt:
            raise ValueError(
                f"Eltdx 起始日期晚于结束日期: {start_date} > {end_date}"
            )
        frame = self._fetch_pages(code, period, start_dt)
        previous_close = self._previous_close_before(frame, period, start_dt)
        if frame is None or frame.empty:
            prepared = pd.DataFrame()
        else:
            prepared = self._prepare_frame(frame, period, start_dt, end_dt)
        prepared.attrs["eltdx_previous_close"] = previous_close
        prepared.attrs["eltdx_source_rows"] = int(
            0 if frame is None else len(frame)
        )
        return prepared

    def download_index_daily(self, ts_code: str, start_date, end_date) -> pd.DataFrame:
        return self.download_raw(ts_code, "1d", start_date, end_date)

    def download_adj_factor(self, stock_code: str) -> pd.DataFrame:
        if is_index_code(stock_code):
            return pd.DataFrame(columns=_FACTOR_COLUMNS)
        code = normalize_eltdx_code(stock_code)
        if not code:
            return pd.DataFrame(columns=_FACTOR_COLUMNS)
        response = self._factors(code)
        items = tuple(getattr(response, "items", ()) or ())
        rows = []
        for item in items:
            factor_date = getattr(item, "date", None)
            if factor_date is None:
                continue
            rows.append({
                "trade_date": factor_date.strftime("%Y%m%d"),
                "date": factor_date,
                "qfq_scale": _safe_number(getattr(item, "qfq_scale", None)),
                "qfq_offset": _safe_number(getattr(item, "qfq_offset", None)),
                "hfq_scale": _safe_number(getattr(item, "hfq_scale", None)),
                "hfq_offset": _safe_number(getattr(item, "hfq_offset", None)),
            })
        if not rows:
            return pd.DataFrame(columns=_FACTOR_COLUMNS)
        return (
            pd.DataFrame(rows, columns=_FACTOR_COLUMNS)
            .sort_values("date")
            .drop_duplicates(subset=["date"], keep="last")
            .reset_index(drop=True)
        )
