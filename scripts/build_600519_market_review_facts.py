#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""从已通过质量门槛的冻结数据生成事实摘要；不联网、不推断、不覆盖。
运行：python scripts/build_600519_market_review_facts.py
测试：python -m unittest discover -s tests -p test_build_600519_market_review_facts.py
文件日期取样本最新交易日；缺少事实写“未提供”，不能补造或补0。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pandas as pd

from calculate_600519_features import FEATURES, LABELS, digest, quality_gate
from check_adjustment_600519 import COLS, now, safe_error, validate_prices

ROOT = Path(__file__).resolve().parents[1]
FEATURE_FILE = ROOT / 'data/features/600519_daily_features.csv'
TA_FILE = ROOT / 'data/features/600519_daily_ta.csv'
FROZEN_FILE = ROOT / 'data/features/600519_qfq_source.json'
FEATURE_REPORT = ROOT / 'reports/features/600519_latest_features.md'
TA_REPORT = ROOT / 'reports/features/600519_latest_ta.md'
OUTPUT_DIR = ROOT / 'reports/market-review'
TA_FIELDS = ['sma20', 'sma60', 'macd_dif', 'macd_dea', 'macd_hist', 'rsi14', 'sma10']
TA_LABELS = ['SMA20', 'SMA60', 'DIF', 'DEA', 'MACD柱（不乘2）', 'RSI14', 'SMA10（对照）']


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def confirm_quality():
    # 复用已核实门槛：原CSV结构、哈希、三种成功行情、日期/成交量和未决事件。
    local, snapshot, protected = quality_gate()
    quality = ROOT / 'reports/data-quality'
    names = ['600519_daily_check.md', '600519_trading_days_check.md', '600519_adjustment_check.md']
    texts = [(quality / n).read_text(encoding='utf-8-sig') for n in names]
    daily = texts[0].split('## 检查结果', 1)[1].split('## 六列空值计数', 1)[0]
    checks = [line for line in daily.splitlines() if re.search(r'\| (通过|不通过) \|', line)]
    require(len(checks) == 10 and all(re.search(r'\| 通过 \| 0 \|$', x) for x in checks),
            '基础检查明细未全部通过，停止生成')
    days = local['date'].tolist()
    trading = texts[1]
    reference = trading.split('### 同期参考日期（可复核）', 1)[1].split('## 停牌情况', 1)[0]
    require(re.findall(r'\d{4}-\d{2}-\d{2}', reference) == days, '交易日参考日期与输入不一致')
    records = re.findall(r'^\| (\d{4}-\d{2}-\d{2}) \| (\S+) \| (\d+) \| (\d+) \|$',
                         trading, flags=re.M)
    require(len(records) == len(days) and sorted(x[0] for x in records) == days
            and all(x[1] == '成功' and x[3] == '0' for x in records), '停牌明细未完整通过')
    require('同期完整查询：是' in trading and '成功且日期兼容：' + str(len(days)) in trading,
            '交易日报告完整/兼容状态缺失')
    require('字段差异：0项' in texts[2] and '三种口径成交量不一致日期：未发现' in texts[2]
            and '### 待核实记录\n\n未发现。' in texts[2], '复权报告存在未决差异')
    return local, snapshot, protected


def verify_report_hashes(report, labeled_paths):
    for label, path in labeled_paths.items():
        pattern = re.escape(label) + r' SHA-256：[`]?([0-9a-f]{64})'
        matches = re.findall(pattern, report)
        require(len(matches) == 1 and matches[0] == digest(path), f'{path.name}哈希与报告不一致')


def load_tables(local, protected):
    features = pd.read_csv(FEATURE_FILE, encoding='utf-8-sig', dtype={'date': str})
    ta = pd.read_csv(TA_FILE, encoding='utf-8-sig', dtype={'date': str})
    frozen = json.loads(FROZEN_FILE.read_text(encoding='utf-8-sig'))
    require(frozen.get('symbol') == '600519' and frozen.get('adjust') == 'qfq'
            and frozen.get('response', {}).get('ok') is True, '冻结前复权未成功或标的错误')
    require(frozen.get('raw_sha256') == protected[ROOT / 'data/raw/600519_daily.csv'],
            '冻结前复权的原CSV版本不同')
    for path, hash_value in protected.items():
        if path.name != '600519_daily.csv':
            require(frozen.get('quality_sha256', {}).get(path.name) == hash_value,
                    '质量报告已变化，不能沿用旧数据门槛')
    response = frozen['response']
    require(response.get('normalized_volume_unit') == '手', '成交量单位无法确认')
    saved = pd.DataFrame(response['data'])[COLS]
    for frame in (features, ta):
        require(list(frame.columns[:6]) == COLS, '行情六列缺失或顺序变化')
        validate_prices(frame[COLS], *frozen['range'], integer_volume=False)
        require(frame['date'].tolist() == local['date'].tolist(), '表格日期与通过质量检查的CSV不同')
        require(frame['date'].tolist() == saved['date'].tolist(), '表格与冻结前复权日期不同')
        for key in COLS[1:]:
            values = pd.to_numeric(frame[key], errors='raise')
            require((values - pd.to_numeric(saved[key])).abs().le(1e-10).all(), '前复权输入不一致：' + key)
    for key in features.columns[6:]:
        if key in ta:
            a, b = pd.to_numeric(features[key], errors='raise'), pd.to_numeric(ta[key], errors='raise')
            require(((a - b).abs().le(1e-10) | (a.isna() & b.isna())).all(), '特征/指标表同名列不同：' + key)
    for frame, fields in ((features, FEATURES), (ta, TA_FIELDS)):
        for key in fields:
            if key in frame:
                values = pd.to_numeric(frame[key], errors='raise')
                require(values.dropna().map(lambda v: float('-inf') < v < float('inf')).all(),
                        '非有限数值：' + key)
    feature_text = FEATURE_REPORT.read_text(encoding='utf-8-sig')
    ta_text = TA_REPORT.read_text(encoding='utf-8-sig')
    verify_report_hashes(feature_text, {'特征CSV': FEATURE_FILE, '前复权快照': FROZEN_FILE})
    verify_report_hashes(ta_text, {'输入特征表': FEATURE_FILE, '前复权快照': FROZEN_FILE, '指标表': TA_FILE})
    require('MACD参数12/26/9' in ta_text and '柱=DIF−DEA，不乘2' in ta_text,
            'MACD参数与柱值元数据无法确认')
    last = ta.iloc[-1]
    if all(k in last and pd.notna(last[k]) for k in ('macd_dif', 'macd_dea', 'macd_hist')):
        require(abs(last['macd_dif'] - last['macd_dea'] - last['macd_hist']) < 1e-10,
                '最新MACD柱值不等于DIF−DEA')
    paths = [FEATURE_FILE, TA_FILE, FROZEN_FILE, FEATURE_REPORT, TA_REPORT, Path(__file__)]
    protected.update({path: digest(path) for path in paths})
    return features, ta, frozen


def clean(value):
    if value is None or pd.isna(value) or str(value).strip() == '':
        return '未提供'
    return str(value).replace('|', '\\|').replace('\n', ' ').replace('\r', ' ')


def number(value, percent=False):
    if value is None or pd.isna(value):
        return '未提供'
    text = f'{float(value):.12g}'
    return text + (f'（{float(value) * 100:.6f}%）' if percent else '')


def source_ref(path, field, row=None):
    suffix = f'；数据记录{row}（不含表头）' if row else ''
    return f'`{path.relative_to(ROOT).as_posix()}`；{field}{suffix}'


def build_facts(features, ta, frozen, quality_snapshot, protected):
    last, indicator = features.iloc[-1], ta.iloc[-1]
    day, count = last['date'], len(features)
    response = frozen['response']
    lines = [f'# {day} 600519 盘后复盘事实摘要', '',
        f'- 事实日期：**{day}**；来自特征表与指标表共同的样本末日，不代表运行日实时行情。',
        f'- 样本：{features.iloc[0]["date"]}至{day}，{count}条交易日记录；前复权。',
        f'- 前复权获取时间：{clean(response.get("retrieved_at"))}。',
        f'- 来源：{clean(response.get("provider"))}；AkShare版本{clean(response.get("version"))}；'
        f'接口{clean(response.get("api"))}。',
        f'- 本摘要生成时间：{now()}；只读取本地文件，不联网更新。',
        '- 元数据定位：`data/features/600519_qfq_source.json`的symbol/adjust/range/response；'
        '日期与行数定位：两个输入CSV的date列。', '', '## 数据质量门槛', '',
        '| 项目 | 本轮文件核对 | 来源 |', '| --- | --- | --- |',
        '| 基础质量 | 通过：10项明细均通过、异常数0 | `reports/data-quality/600519_daily_check.md`；检查结果 |',
        f'| 交易日与停牌 | 通过：{count}个参考日期与CSV一致，{count}条成功明细、匹配数0 | '
        '`reports/data-quality/600519_trading_days_check.md`；参考日期与停牌明细 |',
        '| 复权与分红 | 通过：四项取数完成，字段差异0、三种成交量一致、无待核实记录 | '
        '`reports/data-quality/600519_adjustment_check.md`及源快照 |',
        '- 上述结论限当前报告、快照与原CSV的版本及接口返回口径；未重新联网认证，'
        '不是交易所完整历史停牌或全公司行动认证。', '', '## 最新行情', '',
        '| 项目 | 数值 | 单位 | 源文件定位 |', '| --- | --- | --- | --- |']
    for key, label in zip(COLS[1:], ['开盘', '最高', '最低', '收盘', '成交量']):
        lines.append(f'| {label} | {number(last.get(key))} | {"手" if key == "volume" else "元"} | '
                     f'{source_ref(FEATURE_FILE, key + "；date=" + day, count)} |')
    lines += ['', '## 最新行情特征', '',
        '| 项目 | 原始比例或数值 | 单位/口径 | 源文件定位 |', '| --- | --- | --- | --- |']
    for key, label in zip(FEATURES, LABELS):
        unit = '倍；前20日均量不含当天' if key == 'volume_relative_20d' else '小数比例'
        if key == 'volatility_20d':
            unit += '；样本标准差，不年化'
        if key in ('drawdown', 'max_drawdown'):
            unit += '；跌幅为非负数'
        lines.append(f'| {label} | {number(last.get(key), key != "volume_relative_20d")} | {unit} | '
                     f'{source_ref(FEATURE_FILE, key + "；date=" + day, count)} |')
    lines += ['- 原比例保留；括号百分数仅为显示换算，未覆盖源值。定义依据：'
              '`scripts/calculate_600519_features.py`的calculate_features及最新特征报告。', '',
              '## 最新技术指标', '', '| 指标 | 数值 | 单位/参数 | 源文件定位 |', '| --- | --- | --- | --- |']
    for key, label in zip(TA_FIELDS, TA_LABELS):
        unit = '0—100尺度' if key == 'rsi14' else '元'
        if key.startswith('macd_'):
            unit += '；12/26/9' + ('；DIF−DEA，不乘2' if key == 'macd_hist' else '')
        lines.append(f'| {label} | {number(indicator.get(key))} | {unit} | '
                     f'{source_ref(TA_FILE, key + "；date=" + day, count)} |')
    lines += ['- 参数及单位依据：`reports/features/600519_latest_ta.md`；全部指标在完整样本计算，'
              '未截取120日重新初始化。', '', '## 同期已实施分红（源站记录）', '',
              '| 除权除息日 | 报告期 | 方案进度 | 方案原文 | 来源 |', '| --- | --- | --- | --- | --- |']
    start = features.iloc[0]['date']
    events = quality_snapshot['responses']['events']['data']
    for i, event in enumerate(events, 1):
        ex, state = str(event.get('除权除息日') or ''), str(event.get('方案进度') or '')
        if start <= ex <= day and '实施' in state and not any(x in state for x in ('未实施', '取消', '不实施')):
            lines.append(f'| {clean(ex)} | {clean(event.get("报告期"))} | {clean(state)} | '
                f'{clean(event.get("现金分红-现金分红比例描述"))} | '
                f'`reports/data-quality/600519_adjustment_sources.json`；responses.events.data第{i}条 |')
    if lines[-1].startswith('| ---'):
        lines.append('| 未提供 | 未提供 | 未提供 | 未提供 | 当前摘要未取得符合范围的已实施记录 |')
    lines += ['', '## 当前源文件未提供的信息', '', '| 项目 | 事实 |', '| --- | --- |']
    lines += [f'| {label} | 未提供 |' for label in
              ('成交额、换手率', '总市值、估值数据', '市场指数与行业表现', '新闻、公告及涨跌原因',
               '资金流向与市场情绪', '后续交易日安排与行情')]
    lines += ['', '## 使用边界', '', '- 仅汇总输入事实，不推导强弱、趋势、支撑压力、'
              '买卖信号或收益预期；未知信息不写成“未发现”或0。',
              '- 未提供表示当前输入没有可用事实，不表示现实中不存在。',
              '- 最新交易日只指冻结样本末日；本次未更新行情、未回测、不连接券商。', '',
              '## 源文件版本（SHA-256）', '', '| 项目相对路径 | SHA-256 |', '| --- | --- |']
    lines += [f'| `{p.relative_to(ROOT).as_posix()}` | `{h}` |' for p, h in protected.items()]
    return '\n'.join(lines) + '\n'


def main():
    local, snapshot, protected = confirm_quality()
    print('[通过] 三份质量报告及原CSV、复权快照版本核对。', flush=True)
    features, ta, frozen = load_tables(local, protected)
    output = OUTPUT_DIR / f'{features.iloc[-1]["date"]}-600519-facts.md'
    if output.exists():
        print('[停止] 事实摘要已存在，不覆盖。')
        return 2
    text = build_facts(features, ta, frozen, snapshot, protected)
    require(all(digest(p) == h for p, h in protected.items()), '输入运行期间发生变化，停止保存')
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('x', encoding='utf-8', newline='') as handle:
        handle.write(text)
    print(f'[完成] {output.relative_to(ROOT).as_posix()}；{len(features)}条；源文件未修改。')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:
        print('[失败] ' + safe_error(type(exc).__name__ + ': ' + str(exc)))
        sys.exit(1)
