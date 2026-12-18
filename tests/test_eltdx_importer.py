# coding: utf-8 -*-
"""Eltdx 取数、分页、单位/时间与复权口径测试。"""
from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pandas as pd
import pytest

import duckdb_storage.eltdx_importer as eltdx_module
from duckdb_storage.eltdx_importer import (
    EltdxImporter,
    apply_eltdx_adjustment,
    normalize_eltdx_code,
)


class _FakeBar:
    def __init__(self, time, close, volume_lots=100.0, amount=1000.0,
                 last_close_price_milli=None):
        self.time = time
        self.open = close
        self.high = close + 0.1
        self.low = close - 0.1
        self.close = close
        self.volume_lots = volume_lots
        self.amount = amount
        self.last_close_price_milli = last_close_price_milli


class _FakeBars:
    def __init__(self, series):
        self._series = series

    def get(self, code, *, period="day", start=0, count=800, adjust=None):
        bars = self._series.get((code, period), ())
        end = len(bars) - start
        if end <= 0:
            return SimpleNamespace(bars=())
        first = max(0, end - count)
        return SimpleNamespace(bars=tuple(bars[first:end]))


class _FakeCorporate:
    def __init__(self, factors):
        self._factors = factors

    def adjustment_factors(self, code):
        return SimpleNamespace(items=tuple(self._factors.get(code, ())))


class _FakeClient:
    def __init__(self, series, factors=None):
        self.bars = _FakeBars(series)
        self.corporate = _FakeCorporate(factors or {})
        self.closed = False
        self.host = "fake-host"

    def close(self):
        self.closed = True


def _daily_series(start="20240102", count=10):
    base = dt.datetime.strptime(start, "%Y%m%d")
    bars = []
    for offset in range(count):
        day = base + dt.timedelta(days=offset)
        bars.append(_FakeBar(
            day.replace(hour=15),
            close=10.0 + offset,
            volume_lots=100.0 + offset,
            amount=1000.0 + offset,
            last_close_price_milli=(10000 + (offset - 1) * 1000)
            if offset else None,
        ))
    return bars


def _minute_series(day="20260701"):
    base = dt.datetime.strptime(day, "%Y%m%d")
    times = ["09:35", "09:40", "09:45", "15:00"]
    return [
        _FakeBar(base.replace(hour=int(t[:2]), minute=int(t[3:])), close=10.0 + i)
        for i, t in enumerate(times)
    ]


@pytest.mark.parametrize(("raw", "expected"), [
    ("600000.SH", "sh600000"),
    ("000001.SZ", "sz000001"),
    ("830001.BJ", "bj830001"),
    ("600000", "sh600000"),
    ("000001", "sz000001"),
    ("830001", "bj830001"),
    ("", ""),
])
def test_normalize_eltdx_code(raw, expected):
    assert normalize_eltdx_code(raw) == expected


def test_daily_download_pages_back_filters_and_keeps_units(monkeypatch):
    bars = _daily_series()
    client = _FakeClient({("sh600000", "day"): bars})
    monkeypatch.setattr(eltdx_module, "_PAGE_SIZE", 3)
    monkeypatch.setattr(eltdx_module, "_MAX_PAGES", {"1d": 20, "1m": 20, "5m": 20})
    importer = EltdxImporter()
    importer._client = client

    frame = importer.download_raw("600000.SH", "1d", "20240104", "20240109")

    assert len(frame) == 6
    assert frame["time"].dt.strftime("%H:%M:%S").unique().tolist() == ["09:30:00"]
    assert frame["time"].dt.strftime("%Y%m%d").tolist() == [
        "20240104", "20240105", "20240106", "20240107", "20240108", "20240109",
    ]
    # preClose 来自完整分页历史中前一根 bar，而不是请求区间首根被置空
    assert frame.iloc[0]["preClose"] == pytest.approx(11.0)
    assert frame.iloc[0]["volume"] == pytest.approx(102.0)
    assert frame.iloc[0]["amount"] == pytest.approx(1002.0)
    assert frame.attrs["volume_unit"] == "lots"
    assert frame.attrs["amount_unit"] == "CNY"
    assert frame.attrs["eltdx_previous_close"] == pytest.approx(11.0)
    assert importer.request_count == 3


def test_minute_download_keeps_bar_end_times(monkeypatch):
    base = dt.datetime(2026, 7, 1, 15, 0)
    bars = [
        _FakeBar(base - dt.timedelta(hours=5, minutes=25), 10.0),
        _FakeBar(base - dt.timedelta(minutes=5), 10.1),
        _FakeBar(base, 10.2),
    ]
    client = _FakeClient({("sh600000", "5m"): bars})
    monkeypatch.setattr(eltdx_module, "_PAGE_SIZE", 10)
    importer = EltdxImporter()
    importer._client = client

    frame = importer.download_raw(
        "600000.SH", "5m", "20260701 09:00:00", "20260701 15:00:00",
    )

    assert frame["time"].dt.strftime("%H:%M").tolist() == ["09:35", "14:55", "15:00"]
    assert "preClose" not in frame.columns


def test_future_range_does_not_page_through_history(monkeypatch):
    bars = _daily_series()
    client = _FakeClient({("sh600000", "day"): bars})
    monkeypatch.setattr(eltdx_module, "_PAGE_SIZE", 3)
    importer = EltdxImporter()
    importer._client = client

    frame = importer.download_raw("600000.SH", "1d", "20300101", "20300110")

    assert frame.empty
    assert importer.request_count == 1


def test_previous_close_survives_an_empty_suspension_range():
    bars = [
        _FakeBar(dt.datetime(2024, 1, 2, 15), 10.0),
        _FakeBar(dt.datetime(2024, 1, 10, 15), 10.5),
    ]
    client = _FakeClient({("sh600626", "day"): bars})
    importer = EltdxImporter()
    importer._client = client

    frame = importer.download_raw(
        "600626.SH", "1d", "20240103", "20240109",
    )

    assert frame.empty
    assert frame.attrs["eltdx_previous_close"] == pytest.approx(10.0)
    assert frame.attrs["eltdx_source_rows"] == 2


def test_download_adj_factor_normalizes_factor_rows():
    bars = _daily_series(count=1)
    factors = {
        "sh600000": (
            SimpleNamespace(
                date=dt.date(2024, 1, 5),
                qfq_scale=0.5, qfq_offset=1.0,
                hfq_scale=2.0, hfq_offset=0.5,
            ),
        ),
    }
    client = _FakeClient({("sh600000", "day"): bars}, factors)
    importer = EltdxImporter()
    importer._client = client

    frame = importer.download_adj_factor("600000.SH")

    assert frame["trade_date"].tolist() == ["20240105"]
    assert frame["qfq_scale"].tolist() == [0.5]
    assert frame["hfq_offset"].tolist() == [0.5]
    assert importer.download_adj_factor("000300.SH").empty


def test_apply_eltdx_adjustment_uses_next_event_for_qfq_and_prev_for_hfq():
    raw = pd.DataFrame({
        "time": pd.to_datetime([
            "2024-01-04", "2024-01-05", "2024-01-10", "2024-01-11",
        ]),
        "open": [10.0, 10.0, 10.0, 10.0],
        "high": [10.0, 10.0, 10.0, 10.0],
        "low": [10.0, 10.0, 10.0, 10.0],
        "close": [10.0, 10.0, 10.0, 10.0],
    })
    factors = pd.DataFrame([
        {"date": dt.date(2024, 1, 5), "qfq_scale": 0.5, "qfq_offset": 1.0,
         "hfq_scale": 2.0, "hfq_offset": 0.5},
        {"date": dt.date(2024, 1, 10), "qfq_scale": 0.8, "qfq_offset": 0.2,
         "hfq_scale": 1.5, "hfq_offset": 0.1},
    ])

    front = apply_eltdx_adjustment(raw, factors, "qfq")
    back = apply_eltdx_adjustment(raw, factors, "hfq")

    assert front["close_front"].tolist() == pytest.approx([6.0, 8.2, 10.0, 10.0])
    assert back["close_back"].tolist() == pytest.approx([10.0, 20.5, 15.1, 15.1])


def test_apply_eltdx_adjustment_without_factors_is_identity():
    raw = pd.DataFrame({
        "time": pd.to_datetime(["2024-01-04"]),
        "open": [10.0], "high": [10.0], "low": [10.0], "close": [10.0],
    })
    frame = apply_eltdx_adjustment(raw, pd.DataFrame(), "qfq")
    assert frame["close_front"].tolist() == [10.0]
