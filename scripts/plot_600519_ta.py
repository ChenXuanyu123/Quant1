#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""TA-Lib指标与120交易日对照图；只读冻结前复权特征表，不联网。
运行：python scripts/plot_600519_ta.py
测试：python -m unittest discover -s tests -p test_plot_600519_ta.py
已有任一目标文件即停止，不覆盖；MACD柱为TA-Lib原值DIF-DEA，不乘2。
"""
from __future__ import annotations

import hashlib
import json
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import talib

from check_adjustment_600519 import COLS, now, validate_prices
from plot_600519_daily import UP, DOWN, INK, MUTED, GRID

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'data/features/600519_daily_features.csv'
FROZEN = ROOT / 'data/features/600519_qfq_source.json'
TA_CSV = ROOT / 'data/features/600519_daily_ta.csv'
REPORT = ROOT / 'reports/features/600519_latest_ta.md'
CHARTS = [ROOT / 'reports/charts' / name for name in ('600519_ta.png', '600519_ta_ma10.png')]
INDICATORS = ['sma20', 'sma60', 'macd_dif', 'macd_dea', 'macd_hist', 'rsi14', 'sma10']
WIDTH, HEIGHT, DPI = 1800, 1440, 150


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_features():
    frame = pd.read_csv(SOURCE, encoding='utf-8-sig', dtype={'date': str})
    if list(frame.columns[:6]) != COLS or any(k in frame for k in INDICATORS):
        raise ValueError('六列行情顺序异常或已有同名指标，不重复追加')
    if len(frame) < 120:
        raise ValueError('不足120交易日，不能缩短窗口冒充')
    frozen = json.loads(FROZEN.read_text(encoding='utf-8-sig'))
    prices = validate_prices(frame[COLS], *frozen['range'], integer_volume=False)
    saved = pd.DataFrame(frozen['response']['data'])[COLS]
    if frozen['adjust'] != 'qfq' or not frozen['response']['ok']:
        raise ValueError('输入不是成功前复权快照')
    if prices['date'].tolist() != saved['date'].tolist() or not np.allclose(
            prices[COLS[1:]], saved[COLS[1:]], rtol=0, atol=1e-10):
        raise ValueError('特征表六列行情与冻结前复权不一致')
    previous = ROOT / 'reports/features/600519_latest_features.md'
    if sha(SOURCE) not in previous.read_text(encoding='utf-8-sig'):
        raise ValueError('特征表哈希与既有特征报告不一致')
    frame[COLS] = prices
    return frame, frozen


def calculate_ta(frame):
    result = frame.copy()
    values = np.ascontiguousarray(result['close'].to_numpy(dtype=np.float64))
    # 明确使用TA-Lib默认兼容模式和零unstable period，不受外部会话设置影响。
    talib.set_compatibility(0)
    for name in ('EMA', 'RSI'):
        talib.set_unstable_period(name, 0)
    result['sma20'] = talib.SMA(values, timeperiod=20)
    result['sma60'] = talib.SMA(values, timeperiod=60)
    dif, dea, hist = talib.MACD(values, fastperiod=12, slowperiod=26, signalperiod=9)
    result['macd_dif'], result['macd_dea'], result['macd_hist'] = dif, dea, hist
    result['rsi14'] = talib.RSI(values, timeperiod=14)
    result['sma10'] = talib.SMA(values, timeperiod=10)
    return result


def draw_chart(frame, short, path, price_limits):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import matplotlib.font_manager as fm
    import mplfinance as mpf
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    font_names = {f.name for f in fm.fontManager.ttflist}
    font = next((n for n in ('Microsoft YaHei', 'Noto Sans CJK SC', 'SimHei')
                 if n in font_names), None)
    if font is None:
        raise RuntimeError('缺少中文字体，不生成乱码图')
    part = frame.tail(120).copy()
    part.index = pd.DatetimeIndex(pd.to_datetime(part['date']), name='Date')
    ohlcv = part[COLS[1:]].rename(columns=dict(zip(COLS[1:], ['Open', 'High', 'Low', 'Close', 'Volume'])))
    colors = mpf.make_marketcolors(up=UP, down=DOWN, edge='inherit', wick='inherit', volume='inherit')
    style = mpf.make_mpf_style(base_mpf_style='classic', marketcolors=colors,
        facecolor='white', figcolor='white', gridcolor=GRID, gridstyle='--',
        gridaxis='horizontal', y_on_right=False,
        rc={'font.family': font, 'font.size': 10, 'axes.unicode_minus': False,
            'text.color': INK, 'axes.labelcolor': MUTED, 'xtick.color': MUTED,
            'ytick.color': MUTED, 'axes.linewidth': 0.65})
    blue, orange = '#35689A', '#B37A2E'
    hist_colors = [UP if v >= 0 else DOWN for v in part['macd_hist']]
    add = [mpf.make_addplot(part[short], panel=0, color=blue, width=1.1, secondary_y=False),
           mpf.make_addplot(part['sma60'], panel=0, color=orange, width=1.1, secondary_y=False),
           mpf.make_addplot(part['macd_hist'], panel=2, type='bar', color=hist_colors, secondary_y=False),
           mpf.make_addplot(part['macd_dif'], panel=2, color=blue, width=1, secondary_y=False),
           mpf.make_addplot(part['macd_dea'], panel=2, color=orange, width=1, secondary_y=False),
           mpf.make_addplot(part['rsi14'], panel=3, color=blue, width=1.1, secondary_y=False)]
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter('always')
        fig, axes = mpf.plot(ohlcv, type='candle', volume=True, addplot=add,
            style=style, returnfig=True, figsize=(WIDTH / DPI, HEIGHT / DPI),
            panel_ratios=(4, 1, 1.5, 1.5), datetime_format='%Y-%m-%d', xrotation=0,
            show_nontrading=False, tight_layout=False, volume_exponent=0,
            ylabel='价格（元）', ylabel_lower='成交量（手）',
            update_width_config={'candle_linewidth': 0.7, 'volume_linewidth': 0.4})
        try:
            fig.set_size_inches(WIDTH / DPI, HEIGHT / DPI)
            for axis in axes:
                axis.tick_params(labelsize=8, length=0, pad=5)
                axis.spines['top'].set_visible(False)
                axis.spines['right'].set_visible(False)
            price, volume, macd, rsi = axes[0], axes[2], axes[4], axes[6]
            price.set_ylim(*price_limits)
            price.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f'{v:,.0f}'))
            volume.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f'{v:,.0f}'))
            volume.yaxis.set_major_locator(MaxNLocator(nbins=3))
            volume.set_ylim(bottom=0)
            macd.set_ylabel('MACD（元）', fontsize=10)
            macd.axhline(0, color=MUTED, linewidth=0.55)
            rsi.set_ylabel('RSI14', fontsize=10)
            rsi.set_ylim(0, 100)
            rsi.set_yticks([0, 30, 50, 70, 100])
            for y in (30, 70):
                rsi.axhline(y, color=GRID, linestyle='--', linewidth=0.7)
            price.legend(price.lines[:2], [short.upper(), 'SMA60'], loc='upper left', frameon=False, fontsize=9)
            macd.legend(macd.lines[:2], ['DIF', 'DEA'], loc='upper left', frameon=False, fontsize=8)
            title = fig.text(0.17, 0.95, '贵州茅台  600519  ·  技术指标', fontsize=18, color=INK)
            subtitle = fig.text(0.17, 0.91,
                f'{part.iloc[0]["date"]} — {part.iloc[-1]["date"]}  |  前复权 · 120个交易日 · {short.upper()} / SMA60',
                fontsize=10, color=MUTED)
            footer = fig.text(0.17, 0.03,
                '红涨绿跌 · MACD(12,26,9)柱=DIF−DEA（不乘2） · RSI(14) · 全样本计算后截取 · 仅供学习',
                fontsize=9, color=MUTED)
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
            boxes_inside = all(0 <= a.get_window_extent(renderer).x0 and
                a.get_window_extent(renderer).x1 <= fig.bbox.width and
                0 <= a.get_window_extent(renderer).y0 and a.get_window_extent(renderer).y1 <= fig.bbox.height
                for a in (title, subtitle, footer))
            if not boxes_inside:
                raise RuntimeError('标题或说明超出画布')
            fig.savefig(path, dpi=DPI, facecolor='white', bbox_inches=None)
            if any('Glyph' in str(w.message) and 'missing' in str(w.message) for w in captured):
                raise RuntimeError('中文字体缺字，不能宣称图表通过')
            evidence = {'short_sma': short, 'start': part.iloc[0]['date'], 'end': part.iloc[-1]['date'],
                'rows': len(part), 'pixels': [WIDTH, HEIGHT], 'font': font,
                'text_inside_canvas': boxes_inside,
                'short_line_matches': bool(np.allclose(price.lines[0].get_ydata(), part[short])),
                'sma60_line_matches': bool(np.allclose(price.lines[1].get_ydata(), part['sma60'])),
                'dif_line_matches': bool(np.allclose(macd.lines[0].get_ydata(), part['macd_dif'])),
                'dea_line_matches': bool(np.allclose(macd.lines[1].get_ydata(), part['macd_dea'])),
                'rsi_line_matches': bool(np.allclose(rsi.lines[0].get_ydata(), part['rsi14']))}
        finally:
            plt.close(fig)
    return evidence


def latest_report(frame, frozen, source_hash, chart_evidence):
    row = frame.iloc[-1]
    text = ['# 贵州茅台（600519）最新技术指标', '',
        f'- 样本最新交易日：**{row["date"]}**（同期样本末日，不是运行日实时行情）。',
        f'- 全样本：{frame.iloc[0]["date"]}至{row["date"]}，{len(frame)}条；前复权收盘{row["close"]:.2f}元。',
        f'- 前复权取数时点：{frozen["response"]["retrieved_at"]}；本次只读取特征表，不联网。',
        f'- 计算时间：{now()}；TA-Lib Python {talib.__version__}，C库{talib.__ta_version__.decode()}。',
        '- TA-Lib默认兼容模式0，EMA/RSI unstable period=0；全部指标使用完整样本后截取120交易日。',
        '- SMA含当天收盘；MACD参数12/26/9，DIF和DEA均为TA-Lib MACD输出，柱=DIF−DEA，不乘2。',
        '- MACD内置EMA种子遵循TA-Lib实现，不用另算的EMA差覆盖DIF；RSI14采用TA-Lib Wilder平滑。',
        '- 价格、SMA、DIF、DEA、柱值单位元；成交量单位手；RSI为0—100尺度，非0—1比例。',
        '- 保留输入全部行情和特征，再追加指标；预热不足留空、不补0，不删除开头记录。', '',
        '## 最新结果', '', '| 指标 | 字段 | 数值 |', '| --- | --- | --- |']
    labels = ['SMA20', 'SMA60', 'MACD DIF', 'MACD DEA', 'MACD柱（不乘2）', 'RSI14', 'SMA10（对照）']
    text += [f'| {label} | {key} | {row[key]:.12g} |' for key, label in zip(INDICATORS, labels)]
    text += ['', '## 预热与有效起点', '', '| 字段 | 空值数 | 首个有效日期 |', '| --- | --- | --- |']
    text += [f'| {key} | {frame[key].isna().sum()} | {frame.loc[frame[key].first_valid_index(), "date"]} |'
             for key in INDICATORS]
    text += ['', '## 对照图', '',
        '- 600519_ta.png：K线 + SMA20/SMA60、成交量、MACD、RSI14。',
        '- 600519_ta_ma10.png：只将短均线改为SMA10；SMA60、K线、价轴范围、成交量、MACD和RSI保持一致。',
        '- 两图布局、尺寸、字体、颜色和日期窗口一致；短均线标注随之变化。',
        '- MACD正柱红、负柱绿；K线红涨绿跌按收盘与开盘比较。RSI30/70仅作辅助线，不是交易指令。',
        '- 以下为程序级图表核验，不等同人工像素验收：', '']
    text += [f'- {CHARTS[i].name}：{json.dumps(e, ensure_ascii=False)}' for i, e in enumerate(chart_evidence)]
    text += ['', '## 复现与边界', '',
        '- 运行：python scripts/plot_600519_ta.py；已有任一输出停止，不自动覆盖。',
        '- 测试：python -m unittest discover -s tests -p test_plot_600519_ta.py。',
        '- 脚本复用相邻模块的行情校验和A股配色，需保留现有项目依赖；不安装新包、不改原始文件。',
        '- 指标不是买卖信号；本次不回测、不生成真实订单，不证明策略有效。', '', '## 哈希', '',
        f'- 输入特征表 SHA-256：{source_hash}。',
        f'- 前复权快照 SHA-256：{sha(FROZEN)}。',
        f'- 指标表 SHA-256：{sha(TA_CSV)}。',
        f'- 脚本 SHA-256：{sha(Path(__file__))}。']
    text += [f'- {p.name} SHA-256：{sha(p)}。' for p in CHARTS]
    return '\n'.join(text) + '\n'


def main():
    targets = [TA_CSV, REPORT] + CHARTS
    if any(p.exists() for p in targets):
        print('[停止] 目标已存在；未覆盖、未运行。')
        return 2
    before = {p: sha(p) for p in (SOURCE, FROZEN, ROOT / 'data/raw/600519_daily.csv')}
    frame, frozen = load_features()
    result = calculate_ta(frame)
    if result.tail(120)[INDICATORS].isna().any().any():
        raise ValueError('最近120条含指标缺失，不绘制假完整窗口')
    part = result.tail(120)
    low = part[['low', 'sma10', 'sma20', 'sma60']].min().min()
    high = part[['high', 'sma10', 'sma20', 'sma60']].max().max()
    margin = (high - low) * 0.06
    limits = (low - margin, high + margin)
    evidence = [draw_chart(result, short, path, limits)
                for short, path in zip(('sma20', 'sma10'), CHARTS)]
    if any(sha(p) != h for p, h in before.items()):
        raise ValueError('输入文件发生变化')
    with TA_CSV.open('x', encoding='utf-8', newline='') as handle:
        result.to_csv(handle, index=False, na_rep='', lineterminator='\n')
    with REPORT.open('x', encoding='utf-8', newline='') as handle:
        handle.write(latest_report(result, frozen, before[SOURCE], evidence))
    print(json.dumps({'rows': len(result), 'latest': result.iloc[-1][['date'] + INDICATORS].to_dict(),
        'charts': evidence, 'inputs_unchanged': True}, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:
        print(f'[失败] {type(exc).__name__}: {exc}')
        sys.exit(1)
