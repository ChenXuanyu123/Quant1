#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""通过 AKShare 获取贵州茅台最近一年已完成的未复权日线。

复权，就是按照分红、送股等权益事件调整历史价格，让前后价格更方便比较。
这里先使用不复权行情，保留数据源记录的原始价格，不做调整。
怎样识别和处理这些价格跳变，后面再专门讨论。

在项目目录、已激活 quant 且已配置代理的终端运行：
    python scripts/fetch_600519_daily.py
    python scripts/fetch_600519_daily.py --self-test  # 离线测试

默认日期以 Asia/Shanghai 为准：结束日期为运行日前一天，开始日期为
结束日期向前推一个自然年再加一天（起止均包含）。只保留已结束日期，
不请求当天日线。固定股票600519，adjust=""（不复权）。
只调用一次 stock_zh_a_hist，不自动重试、不换源、不取全市场、不回测。
沿用启动进程的 HTTP_PROXY/HTTPS_PROXY；代理凭据不写入文件。
输出：项目根目录 data/raw/600519_daily.csv，UTF-8，无索引；
列顺序严格为 date,open,high,low,close,volume。
volume 原样保留 AKShare 的成交量数值，不换算；价格不复权不补值。
成功只代表源站返回并通过字段/范围检查，未核验交易日历完整性。
默认不覆盖已有文件，需明确传 --overwrite 才允许更新。
失败不生成空CSV，不覆盖已有数据。退出0=数据成功保存，1=取数失败，2=参数错误。
已核对环境：Python 3.11.18、AKShare 1.20.25；无需安装其他包。
"""
from __future__ import annotations

import argparse
import io
import multiprocessing as mp
import os
import re
import sys
import traceback
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

CST = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data" / "raw" / "600519_daily.csv"
FIELDS = {"日期": "date", "开盘": "open", "最高": "high",
          "最低": "low", "收盘": "close", "成交量": "volume"}


def previous_year(day: date) -> date:
    try:
        return day.replace(year=day.year - 1)
    except ValueError:
        return day.replace(year=day.year - 1, day=28)


def date_window(today: date) -> tuple[date, date]:
    end = today - timedelta(days=1)
    return previous_year(end) + timedelta(days=1), end


def safe_error(text: str) -> str:
    # 精确遮蔽当前进程代理及其中的凭据，不在日志输出认证URL。
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        proxy = os.environ.get(key)
        if proxy:
            text = text.replace(proxy, "[PROXY_REDACTED]")
    text = re.sub(r"(?i)(https?://)[^\s/@]+:[^\s/@]+@", r"\1[REDACTED]@", text)
    return text[:12000]


def prepare(df, start: date, end: date):
    import pandas as pd
    if not isinstance(df, pd.DataFrame) or df.empty:
        raise ValueError("接口返回空表，未取得有效数据")
    missing = [name for name in FIELDS if name not in df.columns]
    if missing:
        raise ValueError("缺少必要字段：" + ", ".join(missing))
    if "股票代码" in df and (df["股票代码"].astype(str).str.zfill(6) != "600519").any():
        raise ValueError("接口返回其他股票代码")
    result = df[list(FIELDS)].rename(columns=FIELDS).copy()
    days = pd.to_datetime(result["date"], errors="coerce")
    if days.isna().any():
        raise ValueError("存在无法解析的日期")
    if days.duplicated().any():
        raise ValueError("存在重复交易日期，停止保存，不擅自取首条")
    if ((days.dt.date < start) | (days.dt.date > end)).any():
        raise ValueError("源站返回日期超出请求窗口，停止保存")
    for column in ("open", "high", "low", "close", "volume"):
        result[column] = pd.to_numeric(result[column], errors="coerce")
        if result[column].isna().any():
            raise ValueError(f"{column} 存在缺失或无法解析的数值，不补0")
        if not result[column].map(lambda x: float('-inf') < float(x) < float('inf')).all():
            raise ValueError(f"{column} 存在非有限数值")
    if (result[["open", "high", "low", "close"]] <= 0).any().any():
        raise ValueError("存在非正价格")
    if (result["volume"] < 0).any():
        raise ValueError("存在负成交量")
    if ((result["high"] < result[["open", "low", "close"]].max(axis=1)) |
        (result["low"] > result[["open", "high", "close"]].min(axis=1))).any():
        raise ValueError("开高低收关系不合理")
    result["date"] = days.dt.strftime("%Y-%m-%d")
    return result.sort_values("date").reset_index(drop=True)


def worker(conn, start: date, end: date):
    try:
        import importlib.metadata
        import akshare as ak
        if callable(getattr(ak, "set_timeout", None)):
            ak.set_timeout((10, 30))
        df = ak.stock_zh_a_hist(symbol="600519", period="daily",
                               start_date=start.strftime("%Y%m%d"),
                               end_date=end.strftime("%Y%m%d"), adjust="")
        df = prepare(df, start, end)
        conn.send({"ok": True, "version": importlib.metadata.version("akshare"),
                   "csv": df.to_csv(index=False, lineterminator="\n"), "rows": len(df),
                   "start": df["date"].iloc[0], "end": df["date"].iloc[-1]})
    except Exception as exc:
        conn.send({"ok": False, "error": safe_error(type(exc).__name__ + ": " + str(exc)),
                   "traceback": safe_error(traceback.format_exc())})
    finally:
        conn.close()


def fetch(start, end, timeout):
    ctx = mp.get_context("spawn")
    recv, send = ctx.Pipe(duplex=False)
    process = ctx.Process(target=worker, args=(send, start, end))
    process.start()
    send.close()
    try:
        if not recv.poll(timeout):
            return {"ok": False, "error": f"超过{timeout}秒总时限，停止；不自动重试"}
        try:
            return recv.recv()
        except EOFError:
            return {"ok": False, "error": "取数子进程提前结束"}
    finally:
        process.join(1)
        if process.is_alive():
            process.terminate()
            process.join(5)
        recv.close()


class OfflineTests(unittest.TestCase):
    def test_window(self):
        self.assertEqual(date_window(date(2026, 12, 28)), (date(2025, 12, 28), date(2026, 12, 27)))
        self.assertEqual(previous_year(date(2024, 2, 29)), date(2023, 2, 28))

    def test_fields_and_sort(self):
        import pandas as pd
        # 人工测试值，不是真实行情，不保存。
        df = pd.DataFrame([{"日期": d, "开盘": 10, "最高": 12, "最低": 9,
                            "收盘": 11, "成交量": 100, "成交额": 1000, "股票代码": "600519"}
                           for d in ("2020-01-03", "2020-01-02")])
        result = prepare(df, date(2020, 1, 1), date(2020, 1, 5))
        self.assertEqual(list(result), list(FIELDS.values()))
        self.assertEqual(result["date"].iloc[0], "2020-01-02")
        text = result.to_csv(index=False)
        self.assertEqual(text.splitlines()[0], "date,open,high,low,close,volume")
        self.assertEqual(list(pd.read_csv(io.StringIO(text))), list(FIELDS.values()))
        df.loc[0, "日期"] = "2020-01-02"
        with self.assertRaises(ValueError):
            prepare(df, date(2020, 1, 1), date(2020, 1, 5))

    def test_no_empty_output(self):
        import pandas as pd
        with self.assertRaises(ValueError):
            prepare(pd.DataFrame(), date(2020, 1, 1), date(2020, 1, 5))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--timeout", type=int, default=60, help="总时限10~120秒")
    parser.add_argument("--overwrite", action="store_true", help="明确允许覆盖旧CSV")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(OfflineTests)
        return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1
    if not 10 <= args.timeout <= 120:
        parser.error("timeout必须为10~120秒")
    if OUTPUT.exists() and not args.overwrite:
        print("[停止] CSV已存在；如需更新，请明确传入 --overwrite。没有发起请求。")
        return 2
    start, end = date_window(datetime.now(CST).date())
    print(f"[请求] 贵州茅台600519，{start} ~ {end}，daily，adjust=''（不复权）", flush=True)
    print("[范围] 一只股票；排除运行当天；一次调用，无自动重试。", flush=True)
    response = fetch(start, end, args.timeout)
    if not response["ok"]:
        print("[失败] " + response["error"])
        if response.get("traceback"):
            print(response["traceback"])
        print("未生成空CSV；已有数据未改动。")
        return 1
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    # 已有文件仅在用户明确选择overwrite时更新。请求失败不会进入写入。
    with OUTPUT.open("w" if args.overwrite else "x", encoding="utf-8", newline="") as stream:
        stream.write(response["csv"])
    print(f"[成功] AKShare {response['version']}；{response['rows']}行；实际日期 {response['start']} ~ {response['end']}")
    print("列：date,open,high,low,close,volume；volume保留源接口原数值。")
    print("保存：", OUTPUT)
    print("未做交易日历完整性核验；不填补缺失日期。")
    return 0


if __name__ == "__main__":
    mp.freeze_support()
    sys.exit(main())
