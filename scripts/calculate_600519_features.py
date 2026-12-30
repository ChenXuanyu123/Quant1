#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""腾讯前复权日线的学习用特征；原始CSV和质量报告只读。

运行：python scripts/calculate_600519_features.py
测试：python -m unittest discover -s tests -p test_calculate_600519_features.py
已有输出默认停止；失败不重试、不换源、不关闭TLS校验。
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pandas as pd

from check_adjustment_600519 import (
    COLS, compare_local, events_in_range, fetch, now, safe_error, validate_prices,
)

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / 'data/raw/600519_daily.csv'
QUALITY = ROOT / 'reports/data-quality'
OUTPUT = ROOT / 'data/features/600519_daily_features.csv'
SNAPSHOT = ROOT / 'data/features/600519_qfq_source.json'
REPORT = ROOT / 'reports/features/600519_latest_features.md'
FEATURES = [
    'return_1d', 'cumulative_return', 'return_20d', 'return_60d',
    'drawdown', 'max_drawdown', 'volatility_20d', 'amplitude_20d',
    'range_position_20d', 'volume_relative_20d',
]
LABELS = ['单日收益', '累计收益', '20日涨跌幅', '60日涨跌幅',
          '当前回撤', '最大回撤', '20日波动率（不年化）', '20日振幅',
          '20日区间位置', '相对前20日均量']


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def quality_gate():
    """重复执行输入门槛；不能只凭报告标题判断通过。"""
    local = pd.read_csv(RAW, encoding='utf-8-sig', dtype={'date': str})
    start, end = local.iloc[0]['date'], local.iloc[-1]['date']
    local = validate_prices(local, start, end)
    paths = [QUALITY / name for name in (
        '600519_daily_check.md', '600519_trading_days_check.md',
        '600519_adjustment_check.md', '600519_adjustment_sources.json')]
    texts = [path.read_text(encoding='utf-8-sig') for path in paths[:3]]
    snapshot = json.loads(paths[3].read_text(encoding='utf-8-sig'))
    sha = digest(RAW)
    if (not all(sha in text for text in texts) or snapshot['csv_sha256'] != sha
            or digest(paths[3]) not in texts[2]):
        raise ValueError('质量报告、复权快照与原CSV哈希不一致')
    if '**通过**' not in texts[0] or '综合结果：**未发现**' not in texts[1]:
        raise ValueError('基础质量或交易日报告未通过')
    if '执行状态：**完成**' not in texts[2]:
        raise ValueError('复权报告未完成')
    responses = snapshot['responses']
    if not all(responses[k].get('ok') for k in ('events', 'raw', 'qfq', 'hfq')):
        raise ValueError('分红或三种行情取数未完成')
    dates = local['date'].tolist()
    markets = {}
    for key in ('raw', 'qfq', 'hfq'):
        frame = pd.DataFrame(responses[key]['data'])[COLS]
        frame = validate_prices(frame, *snapshot['request_range'], integer_volume=False)
        frame = frame.loc[frame['date'].between(start, end)].reset_index(drop=True)
        if frame['date'].tolist() != dates:
            raise ValueError(key + '日期与CSV不一致')
        markets[key] = frame
    if any(compare_local(local.to_dict('records'), markets['raw'].to_dict('records'))):
        raise ValueError('旧快照不复权与本地CSV不一致')
    if any(not markets[k]['volume'].equals(markets['raw']['volume']) for k in ('qfq', 'hfq')):
        raise ValueError('旧快照三种行情成交量不一致')
    _, unresolved, _ = events_in_range(responses['events']['data'], start, end)
    if unresolved:
        raise ValueError('存在待核实公司行动')
    protected = {path: digest(path) for path in [RAW] + paths}
    return local, snapshot, protected


def calculate_features(prices):
    """滚动价量窗口含当天；前20日均量和收益对比基准不含当天。"""
    result = prices.copy()
    close = result['close']
    high20 = result['high'].rolling(20, min_periods=20).max()
    low20 = result['low'].rolling(20, min_periods=20).min()
    peak = close.cummax()
    result['return_1d'] = close / close.shift(1) - 1
    result['cumulative_return'] = close / close.iloc[0] - 1
    result['return_20d'] = close / close.shift(20) - 1
    result['return_60d'] = close / close.shift(60) - 1
    result['drawdown'] = 1 - close / peak
    result['max_drawdown'] = result['drawdown'].cummax()
    result['volatility_20d'] = result['return_1d'].rolling(20, min_periods=20).std(ddof=1)
    result['amplitude_20d'] = (high20 - low20) / low20
    width = high20 - low20
    result['range_position_20d'] = (close - low20) / width.where(width != 0)
    previous_mean = result['volume'].shift(1).rolling(20, min_periods=20).mean()
    result['volume_relative_20d'] = result['volume'] / previous_mean.where(previous_mean != 0)
    return result


def fmt(value):
    return '空（窗口不足或分母为0）' if pd.isna(value) else f'{float(value):.12g}'


def latest_report(frame, metadata, hashes):
    last = frame.iloc[-1]
    window = frame.tail(20)
    prior = frame.iloc[-21:-1]
    peak_index = frame['close'].idxmax()
    max_dd_index = frame['drawdown'].idxmax()
    lines = [
        '# 贵州茅台（600519）最新一期行情特征', '',
        f'- 样本最后已完成交易日：**{last["date"]}**；这是原CSV同期末日，不声称覆盖运行当日。',
        f'- 样本：{frame.iloc[0]["date"]}至{last["date"]}，{len(frame)}条，原顺序未修改。',
        f'- 前复权来源：AkShare {metadata["version"]}，腾讯{metadata["api"]}。',
        f'- 实际取数时间：{metadata["retrieved_at"]}；生成时间：{now()}。',
        '- 本次重新取同期前复权，非直接冒用旧快照；新旧前复权在0.011元容差内一致，成交量一致。',
        '- 三份质量报告本轮独立核查通过；范围限当前文件和源站返回，不是实盘或官方全公司行动认证。',
        '- OHLC单位元，volume单位手（腾讯接口源股除以100，源值另存快照）。',
        '- 特征CSV保存小数比例，例如0.01表示1%；相对成交量为倍数。回撤为正数，峰值时为0。',
        '- 窗口不足不补0、不删除；20日波动率采用样本标准差ddof=1，不年化。',
        '- 20日最高/最低及波动率窗口含当天；相对均量的前20日基准不含当天。', '',
        '## 最新一日计算结果', '', '| 特征 | CSV字段 | 数值 |', '| --- | --- | --- |',
    ]
    lines += [f'| {label} | {key} | {fmt(last[key])} |' for label, key in zip(LABELS, FEATURES)]
    lines += ['', '## 计算输入', '', '| 输入 | 日期或窗口 | 数值 |', '| --- | --- | --- |']
    inputs = [
        ('当日收盘', last['date'], last['close']),
        ('前一交易日收盘', frame.iloc[-2]['date'], frame.iloc[-2]['close']),
        ('样本首日收盘', frame.iloc[0]['date'], frame.iloc[0]['close']),
        ('20个交易日前收盘', frame.iloc[-21]['date'], frame.iloc[-21]['close']),
        ('60个交易日前收盘', frame.iloc[-61]['date'], frame.iloc[-61]['close']),
        ('截至当日最高收盘', frame.loc[peak_index, 'date'], frame.loc[peak_index, 'close']),
        ('历史最大当前回撤', frame.loc[max_dd_index, 'date'], frame.loc[max_dd_index, 'drawdown']),
        ('20日最高价最大值', f'{window.iloc[0]["date"]}至{last["date"]}', window['high'].max()),
        ('20日最低价最小值', f'{window.iloc[0]["date"]}至{last["date"]}', window['low'].min()),
        ('当日成交量（手）', last['date'], last['volume']),
        ('前20日均量（手）', f'{prior.iloc[0]["date"]}至{prior.iloc[-1]["date"]}', prior['volume'].mean()),
    ]
    lines += [f'| {label} | {day} | {fmt(value)} |' for label, day, value in inputs]
    lines += ['', '下面21条含波动率计算的20条收益及其首个前收；最新一天不计入前20日均量。', '',
              '| 日期 | 收盘 | 最高 | 最低 | 成交量（手） | 单日收益 | 前20日均量基准 |',
              '| --- | --- | --- | --- | --- | --- | --- |']
    for _, row in frame.tail(21).iterrows():
        lines.append(f'| {row["date"]} | {fmt(row["close"])} | {fmt(row["high"])} | '
                     f'{fmt(row["low"])} | {fmt(row["volume"])} | {fmt(row["return_1d"])} | '
                     f'{"不含当天" if row["date"] == last["date"] else "计入"} |')
    lines += ['', '## 缺失值与复现', '', '| 字段 | 空值数 |', '| --- | --- |']
    lines += [f'| {key} | {int(frame[key].isna().sum())} |' for key in FEATURES]
    lines += ['', '- 运行：python scripts/calculate_600519_features.py；已有输出停止，不自动覆盖。',
              '- 测试：python -m unittest discover -s tests -p test_calculate_600519_features.py。',
              '- 同一冻结快照用于复现；未来分红可能改变新取前复权，不声称历史当时可知。',
              '- 本次只计算特征，不生成买卖信号，不回测、不连接券商。', '', '## 文件哈希', '']
    lines += [f'- {key} SHA-256：{value}。' for key, value in hashes.items()]
    return '\n'.join(lines) + '\n'


def main():
    targets = [OUTPUT, SNAPSHOT, REPORT]
    if any(path.exists() for path in targets):
        print('[停止] 输出已存在，未覆盖、未联网；请先明确重新生成范围。')
        return 2
    local, old, protected = quality_gate()
    start, end = local.iloc[0]['date'], local.iloc[-1]['date']
    print(f'[已核查] 三份质量报告；同期{start}至{end}，{len(local)}条。', flush=True)
    response = fetch('qfq', start, end, timeout=120)
    if not response['ok']:
        print('[取数失败] ' + response['error'])
        return 1
    prices = pd.DataFrame(response['data'])[COLS]
    prices = validate_prices(prices, start, end, integer_volume=False)
    if prices['date'].tolist() != local['date'].tolist():
        raise ValueError('新前复权日期不完整或与CSV不同，停止计算')
    previous = pd.DataFrame(old['responses']['qfq']['data'])[COLS]
    previous = previous.loc[previous['date'].between(start, end)]
    if any(compare_local(previous.to_dict('records'), prices.to_dict('records'))):
        raise ValueError('新旧前复权存在待处理差异，停止计算')
    if len(prices) < 61:
        raise ValueError('样本不足61条，不能生成全部最新特征')
    frame = calculate_features(prices)
    required = [key for key in FEATURES if key not in ('range_position_20d', 'volume_relative_20d')]
    if frame.iloc[-1][required].isna().any():
        raise ValueError('最新一日窗口不足，未写伪完整结果')
    csv_text = frame.to_csv(index=False, na_rep='', lineterminator='\n')
    frozen = {'symbol': '600519', 'adjust': 'qfq', 'range': [start, end],
              'response': response, 'raw_sha256': protected[RAW],
              'quality_sha256': {p.name: h for p, h in protected.items() if p != RAW},
              'script_sha256': digest(Path(__file__)),
              'pandas_version': pd.__version__, 'calculation': 'sample_start_no_extra_warmup'}
    source_text = json.dumps(frozen, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    hashes = {'原始CSV': protected[RAW], '特征CSV': hashlib.sha256(csv_text.encode()).hexdigest(),
              '前复权快照': hashlib.sha256(source_text.encode()).hexdigest(),
              '计算脚本': frozen['script_sha256']}
    report_text = latest_report(frame, response, hashes)
    if any(digest(path) != sha for path, sha in protected.items()):
        raise ValueError('输入在运行期间变化，停止保存')
    for path in targets:
        path.parent.mkdir(parents=True, exist_ok=True)
    for path, text in [(SNAPSHOT, source_text), (OUTPUT, csv_text), (REPORT, report_text)]:
        with path.open('x', encoding='utf-8', newline='') as handle:
            handle.write(text)
    print(f'[完成] {len(frame)}条前复权日线、10项特征；最新日期{end}。')
    print(json.dumps({k: float(frame.iloc[-1][k]) for k in FEATURES}, ensure_ascii=False))
    print('[保护] 原CSV、三份质量报告和旧复权快照未修改。')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:
        print('[失败] ' + safe_error(type(exc).__name__ + ': ' + str(exc)))
        sys.exit(1)
