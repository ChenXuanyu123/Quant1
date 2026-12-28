#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""用 mplfinance 绘制贵州茅台最近20/60/120个数据交易日的K线和成交量。

在项目根目录、现有 quant 环境运行：
    python scripts/plot_600519_daily.py
    python scripts/plot_600519_daily.py --overwrite  # 明确允许更新已有图

输入：data/raw/600519_daily.csv
输出：reports/charts/600519_daily_20.png、600519_daily_60.png、600519_daily_120.png
三图均为1800x1080像素，红涨绿跌、白底、价格/成交量双面板，无额外指标。
按CSV最后N行截取，不按自然日截取，不补造缺失交易日，不改原始CSV。
价格为输入文件未复权价格；volume保留东方财富接口原单位“手”，不换算。
“最近”是本地CSV最新记录之前的N条交易日记录，不保证是实时最新行情。
仅离线绘图，不联网、不连接券商、不下单、不保存凭证。
依赖：现有 pandas、matplotlib、mplfinance（已核对0.12.10b0）。不自动安装包。
退出码：0=三张图生成；1=依赖/数据/绘图错误；2=已有输出且未允许覆盖。
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "data" / "raw" / "600519_daily.csv"
CHARTS = ROOT / "reports" / "charts"
WINDOWS = (20, 60, 120)
COLUMNS = ("date", "open", "high", "low", "close", "volume")
WIDTH, HEIGHT, DPI = 1800, 1080, 150
UP, DOWN = "#C94B47", "#26856D"
INK, MUTED, GRID = "#26323B", "#66717A", "#E6EAED"


def load_data():
    import pandas as pd
    frame = pd.read_csv(SOURCE, encoding="utf-8-sig")
    if list(frame.columns) != list(COLUMNS):
        raise ValueError("输入列名和顺序必须为 date,open,high,low,close,volume")
    if len(frame) < max(WINDOWS):
        raise ValueError("不足120条记录，不输出缩短窗口冒充120交易日")
    dates = pd.to_datetime(frame["date"], format="%Y-%m-%d", errors="raise")
    if dates.isna().any() or not dates.is_monotonic_increasing or dates.duplicated().any():
        raise ValueError("日期必须可解析、严格升序且不重复")
    for name in COLUMNS[1:]:
        frame[name] = pd.to_numeric(frame[name], errors="raise")
        if frame[name].isna().any() or not frame[name].map(lambda x: float('-inf') < float(x) < float('inf')).all():
            raise ValueError(name + " 存在空值或非有限数值")
    if (frame[["open", "high", "low", "close"]] <= 0).any().any():
        raise ValueError("价格必须为正数")
    if (frame["volume"] < 0).any():
        raise ValueError("成交量不能为负数")
    if ((frame["high"] < frame[["open", "low", "close"]].max(axis=1)) |
        (frame["low"] > frame[["open", "high", "close"]].min(axis=1))).any():
        raise ValueError("开高低收关系异常")
    frame.index = pd.DatetimeIndex(dates, name="Date")
    return frame.drop(columns="date").rename(columns={
        "open": "Open", "high": "High", "low": "Low", "close": "Close", "volume": "Volume"})


def draw_all(frame, paths):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.font_manager as fm
    from matplotlib.ticker import FuncFormatter, MaxNLocator
    import mplfinance as mpf

    installed = {font.name for font in fm.fontManager.ttflist}
    font = next((name for name in ("Microsoft YaHei", "Noto Sans CJK SC", "SimHei", "Arial Unicode MS")
                 if name in installed), None)
    if font is None:
        raise RuntimeError("没有可用中文字体；请配置中文字体后再绘图")
    colors = mpf.make_marketcolors(up=UP, down=DOWN, edge="inherit", wick="inherit", volume="inherit")
    style = mpf.make_mpf_style(
        base_mpf_style="classic", marketcolors=colors, facecolor="white", figcolor="white",
        edgecolor="#C9D0D5", gridcolor=GRID, gridstyle="--", gridaxis="horizontal", y_on_right=False,
        rc={"font.family": font, "font.size": 10, "axes.unicode_minus": False,
            "text.color": INK, "axes.labelcolor": MUTED, "xtick.color": MUTED,
            "ytick.color": MUTED, "axes.linewidth": 0.65})
    for count, path in zip(WINDOWS, paths):
        part = frame.tail(count)
        fig, axes = mpf.plot(
            part, type="candle", volume=True, style=style, returnfig=True,
            figsize=(WIDTH / DPI, HEIGHT / DPI), panel_ratios=(3, 1),
            ylabel="价格（元）", ylabel_lower="成交量（手）", datetime_format="%m-%d",
            xrotation=0, show_nontrading=False, tight_layout=False, volume_exponent=0,
            update_width_config={"candle_linewidth": 0.8, "volume_linewidth": 0.45})
        try:
            # mplfinance的外观与面板位置统一；保存时不裁切，确保像素尺寸相同。
            fig.set_size_inches(WIDTH / DPI, HEIGHT / DPI, forward=True)
            price_axis, volume_axis = axes[0], axes[2]
            for axis in axes:
                axis.tick_params(labelsize=9, length=0, pad=7)
                axis.spines["top"].set_visible(False)
                axis.spines["right"].set_visible(False)
            price_axis.yaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value:,.0f}"))
            price_axis.yaxis.set_major_locator(MaxNLocator(nbins=6))
            volume_axis.yaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value:,.0f}"))
            volume_axis.yaxis.set_major_locator(MaxNLocator(nbins=3, integer=True))
            volume_axis.set_ylim(bottom=0)
            price_axis.set_ylabel("价格（元）", labelpad=12, fontsize=10)
            volume_axis.set_ylabel("成交量（手）", labelpad=12, fontsize=10)
            fig.text(0.17, 0.94, f"贵州茅台  600519  ·  最近{count}个交易日", fontsize=18,
                     color=INK, fontfamily=font, fontweight="medium")
            fig.text(0.17, 0.90, f"{part.index[0]:%Y-%m-%d} — {part.index[-1]:%Y-%m-%d}  |  日线 · 不复权",
                     fontsize=10, color=MUTED, fontfamily=font)
            fig.text(0.74, 0.905, "红：收盘≥开盘", fontsize=9, color=UP, fontfamily=font)
            fig.text(0.74, 0.875, "绿：收盘＜开盘", fontsize=9, color=DOWN, fontfamily=font)
            fig.text(0.17, 0.035, "数据：本地 CSV  ·  成交量保留原单位（手）  ·  仅供学习，不含交易建议",
                     fontsize=9, color=MUTED, fontfamily=font)
            fig.savefig(path, dpi=DPI, facecolor="white", bbox_inches=None)
        finally:
            plt.close(fig)
        print(f"[已生成] {path.name} | {count}条 | {part.index[0]:%Y-%m-%d} ~ {part.index[-1]:%Y-%m-%d} | {WIDTH}x{HEIGHT}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()
    paths = [CHARTS / f"600519_daily_{count}.png" for count in WINDOWS]
    exists = [path.name for path in paths if path.exists()]
    if exists and not args.overwrite:
        print("[停止] 已有图表：" + ", ".join(exists) + "。如需更新，明确传入 --overwrite。")
        return 2
    try:
        before = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
        frame = load_data()
        CHARTS.mkdir(parents=True, exist_ok=True)
        draw_all(frame, paths)
        if hashlib.sha256(SOURCE.read_bytes()).hexdigest() != before:
            raise RuntimeError("绘图期间原始CSV发生变化，请检查数据一致性")
        print("[完成] 三张图统一样式与尺寸；原始CSV未修改；未联网。")
        return 0
    except Exception as exc:
        print(f"[失败] {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
