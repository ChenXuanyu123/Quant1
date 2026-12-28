#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""离线检查600519日线；只读CSV，不联网、不清洗或回写原数据。

在项目根目录、现有quant环境运行：
    python scripts/check_600519_daily.py --self-test
    python scripts/check_600519_daily.py
重新生成已有报告时需显式添加 --overwrite。
输入：data/raw/600519_daily.csv
报告：reports/data-quality/600519_daily_check.md
仅使用Python标准库；退出码0=基础检查通过，1=检查不通过/执行错误，2=报告已存在。
volume按本项目既有获取口径为“手”，CSV自身不携带单位元数据。
不核验官方交易日历、停牌、跨源真实性、复权或公司行动。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import re
import sys
import unittest
from collections import Counter
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'data' / 'raw' / '600519_daily.csv'
REPORT = ROOT / 'reports' / 'data-quality' / '600519_daily_check.md'
COLUMNS = ('date', 'open', 'high', 'low', 'close', 'volume')
MISSING = {'', 'na', 'n/a', 'nan', 'null', 'none'}
RULES = (
    ('fields', '字段', '表头及顺序严格为date,open,high,low,close,volume，无额外索引列'),
    ('rows', '记录结构', '数据非空；每条CSV记录恰有六列，空白记录也计为异常'),
    ('missing', '空值', '六列均无空字符串、纯空格或常见缺失标记'),
    ('dates', '日期格式', '严格YYYY-MM-DD格式且为有效日期'),
    ('duplicates', '日期重复', '日期不重复'),
    ('order', '日期顺序', '原始记录日期严格升序，不在检查中排序'),
    ('numbers', '数值', 'open、high、low、close、volume可解析且有限'),
    ('prices', '价格', '开、高、低、收均大于0'),
    ('ohlc', 'OHLC关系', 'low≤open≤high，low≤close≤high，low≤high'),
    ('volume', '成交量', '成交量为有限、非负整数；零成交量单独提示'),
)


def analyze(text: str) -> dict:
    """直接检查原始CSV文本；不导入获取/绘图脚本的校验函数。"""
    reader = csv.reader(io.StringIO(text, newline=''), strict=True)
    header = next(reader, [])
    errors = {key: [] for key, _, _ in RULES}
    if header != list(COLUMNS):
        errors['fields'].append(f'实际表头：{header!r}')
    records, valid_dates, previous = [], [], None
    missing_counts = Counter({name: 0 for name in COLUMNS})
    numeric_values = {name: [] for name in COLUMNS[1:]}
    zero_volume_rows, weekend_rows = [], []
    schema_ok = header == list(COLUMNS)
    for record_no, row in enumerate(reader, start=1):
        line_no = reader.line_num
        item = {'record': record_no, 'line': line_no, 'raw': row, 'date': None}
        records.append(item)
        label = f'数据记录{record_no}（CSV结束行{line_no}）'
        if len(row) != len(COLUMNS):
            errors['rows'].append(f'{label}：列数{len(row)}，预期6')
        # 表头不一致时按名称定位，不猜测列含义；重复表头无法唯一定位。
        values = {}
        for name in COLUMNS:
            indices = [i for i, value in enumerate(header) if value == name]
            value = row[indices[0]] if len(indices) == 1 and indices[0] < len(row) else None
            values[name] = value
            if value is None or value.strip().lower() in MISSING:
                missing_counts[name] += 1
                errors['missing'].append(f'{label}：{name}缺失')
        item['values'] = values
        raw_date = values['date']
        parsed = None
        if raw_date is not None and raw_date.strip().lower() not in MISSING:
            try:
                if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', raw_date):
                    raise ValueError('不符合YYYY-MM-DD')
                parsed = date.fromisoformat(raw_date)
            except ValueError:
                errors['dates'].append(f'{label}：日期无效 {raw_date!r}')
        else:
            errors['dates'].append(f'{label}：日期缺失')
        item['date'] = parsed
        if parsed is not None:
            valid_dates.append((parsed, item))
            if previous is not None and parsed <= previous:
                errors['order'].append(f'{label}：{parsed}不晚于上一条可解析日期{previous}')
            previous = parsed
            if parsed.weekday() >= 5:
                weekend_rows.append(label + '：' + str(parsed))
        nums = {}
        for name in COLUMNS[1:]:
            value = values[name]
            try:
                if value is None or value.strip().lower() in MISSING:
                    raise InvalidOperation
                number = Decimal(value)
                if not number.is_finite():
                    raise InvalidOperation
            except (InvalidOperation, ValueError):
                errors['numbers'].append(f'{label}：{name}不是有效有限数值 {value!r}')
                continue
            nums[name] = number
            numeric_values[name].append(number)
        for name in ('open', 'high', 'low', 'close'):
            if name in nums and nums[name] <= 0:
                errors['prices'].append(f'{label}：{name}={nums[name]}，应大于0')
        if all(name in nums for name in ('open', 'high', 'low', 'close')):
            o, h, l, c = (nums[name] for name in ('open', 'high', 'low', 'close'))
            if not (l <= o <= h and l <= c <= h and l <= h):
                errors['ohlc'].append(f'{label}：open={o}, high={h}, low={l}, close={c}')
        else:
            errors['ohlc'].append(f'{label}：OHLC存在无效/缺失数值，无法校验')
        if 'volume' not in nums:
            errors['volume'].append(f'{label}：成交量缺失或非有限数值')
        else:
            volume = nums['volume']
            if volume < 0 or volume != volume.to_integral_value():
                errors['volume'].append(f'{label}：volume={volume}，应为非负整数')
            if volume == 0:
                zero_volume_rows.append(label + '：' + str(raw_date))
    if not records:
        errors['rows'].append('没有数据记录')
    counts = Counter(day for day, _ in valid_dates)
    for day, count in sorted(counts.items()):
        if count > 1:
            errors['duplicates'].append(f'{day}：出现{count}次（多余{count - 1}条）')
    # 无效日期不能跳过后宣称顺序/重复检查完全通过。
    if len(valid_dates) != len(records):
        for key in ('order', 'duplicates'):
            errors[key].append('存在无法解析的日期，不能完成全部记录的此项检查')
    if not schema_ok:
        for key in ('missing', 'dates', 'numbers', 'prices', 'ohlc', 'volume'):
            errors[key].append('表头与约定不一致，不能认证原始六列口径')
    latest = max(valid_dates, key=lambda pair: pair[0])[1] if valid_dates else None
    return {
        'header': header, 'records': records, 'errors': errors,
        'passed': not any(errors.values()), 'missing_counts': missing_counts,
        'valid_dates': valid_dates, 'latest': latest, 'numeric_values': numeric_values,
        'zero_volume_rows': zero_volume_rows, 'weekend_rows': weekend_rows,
        'duplicate_excess': sum(count - 1 for count in counts.values()),
    }


def safe_cell(value) -> str:
    return str(value if value is not None else '缺失').replace('|', '\\|').replace('\n', ' ').replace('\r', ' ')


def render_report(result: dict, before: str, after: str) -> str:
    unchanged = before == after
    passed = result['passed'] and unchanged
    valid_days = [day for day, _ in result['valid_dates']]
    span = f'{min(valid_days)} 至 {max(valid_days)}' if valid_days else '无法确定'
    lines = [
        '# 贵州茅台（600519）日线基础质量检查', '',
        f'- 结论：**{"通过" if passed else "不通过"}**（仅限下述基础检查）。',
        '- 输入：`data/raw/600519_daily.csv`。',
        '- 脚本：`scripts/check_600519_daily.py`，Python标准库独立实现。',
        f'- 执行时间：{datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")}。',
        f'- 数据记录：**{len(result["records"])} 条**，不含表头，异常/空白记录不被静默删除。',
        f'- 可解析日期范围：**{span}**。',
        '- 读取UTF-8（兼容BOM）；保留原始顺序；数值用Decimal从原文本解析。', '',
        '## 检查结果', '', '| 检查项 | 规则 | 状态 | 异常数 |', '| --- | --- | --- | --- |',
    ]
    for key, name, rule in RULES:
        failures = result['errors'][key]
        lines.append(f'| {name} | {rule} | {"通过" if not failures else "不通过"} | {len(failures)} |')
    lines.extend(['', '异常数是各规则的问题条目数，可能包含无法完成检查的说明；同一记录可命中多项，不可相加当作异常行数。', '',
                  '## 六列空值计数', '', '| 字段 | 空值数 |', '| --- | --- |'])
    lines.extend(f'| {name} | {result["missing_counts"][name]} |' for name in COLUMNS)
    lines.extend(['', f'- 重复日期的多余记录数：{result["duplicate_excess"]}。',
                  f'- 零成交量记录数：{len(result["zero_volume_rows"])}。零值不自动判定为坏数据；需结合停牌/交易状态解释。',
                  f'- 周六/周日记录数：{len(result["weekend_rows"])}。仅作提示，不替代官方交易日历。', '',
                  '## 成交量摘要', '', '- 单位按本项目既有获取口径为**手**，本检查不换算；CSV本身不包含单位元数据，本次未联网认证单位。'])
    volumes = result['numeric_values']['volume']
    if volumes:
        lines.extend([f'- 有效有限数值：{len(volumes)}条。', f'- 最小值：{min(volumes)}；最大值：{max(volumes)}。'])
    else:
        lines.append('- 无可用成交量数值。')
    lines.extend(['', '## 一条实际行情', '', '以下为输入CSV中日期最新的可解析原始记录，不是模拟数据。'])
    latest = result['latest']
    if latest:
        lines.extend(['', '| date | open（元） | high（元） | low（元） | close（元） | volume（手） |',
                      '| --- | --- | --- | --- | --- | --- |',
                      '| ' + ' | '.join(safe_cell(latest['values'][name]) for name in COLUMNS) + ' |',
                      f'', f'定位：数据记录{latest["record"]}，CSV结束行{latest["line"]}。原文本按原值展示，不因总体检查通过与否改写。'])
    else:
        lines.append('\n无法取得日期可解析的行情记录。')
    lines.extend(['', '## 原始CSV保护', '', f'- 检查前SHA-256：`{before}`。',
                  f'- 检查后SHA-256：`{after}`。',
                  f'- 比对：**{"一致，原始CSV保持不变" if unchanged else "不一致，不能声称原始CSV保持不变"}**。',
                  '- 脚本不以写入模式打开CSV，不排序、补值、删除或修复原数据；报告保存后还会再次比对哈希。', '',
                  '## 异常及提示明细', ''])
    details = False
    for key, name, _ in RULES:
        if result['errors'][key]:
            details = True
            lines.extend([f'### {name}', ''])
            lines.extend('- ' + safe_cell(message) for message in result['errors'][key])
            lines.append('')
    for name, rows in [('零成交量提示', result['zero_volume_rows']), ('周末日期提示', result['weekend_rows'])]:
        if rows:
            details = True
            lines.extend([f'### {name}', ''])
            lines.extend('- ' + safe_cell(message) for message in rows)
            lines.append('')
    if not details:
        lines.append('无基础检查异常，也无零成交量或周末日期提示。')
    lines.extend(['', '## 检查边界', '',
                  '- 通过只证明本地文件可读、结构和数值满足上述规则，不证明行情真实或交易日记录完整。',
                  '- 未核验官方交易日历、停牌、涨跌停、跨源价格一致性、复权参数及分红等公司行动。',
                  '- 价格按项目既有不复权口径描述；不能仅从CSV的六列证明其生成来源或复权状态。',
                  '- 本次不联网、不连接真实券商、不自动下单、不读取或保存真实凭证。', ''])
    return '\n'.join(lines)


class CheckerTests(unittest.TestCase):
    HEADER = ','.join(COLUMNS) + '\n'
    ROW = '2026-12-25,1518.75,1537.7,1518.0,1531.49,20681\n'

    def test_valid(self):
        self.assertTrue(analyze(self.HEADER + self.ROW)['passed'])

    def test_wrong_fields(self):
        self.assertTrue(analyze('date,open,high,low,close,vol\n' + self.ROW)['errors']['fields'])

    def test_invalid_dates_and_order(self):
        self.assertTrue(analyze(self.HEADER + self.ROW.replace('2026-12-25', '2026-02-30'))['errors']['dates'])
        duplicate = analyze(self.HEADER + self.ROW * 2)
        self.assertEqual(duplicate['duplicate_excess'], 1)
        self.assertTrue(duplicate['errors']['order'])
        descending = analyze(self.HEADER + self.ROW + self.ROW.replace('2026-12-25', '2026-12-24'))
        self.assertTrue(descending['errors']['order'])

    def test_missing_and_nonfinite(self):
        self.assertTrue(analyze(self.HEADER + self.ROW.replace('1518.75', ''))['errors']['missing'])
        self.assertTrue(analyze(self.HEADER + self.ROW.replace('1518.75', 'Infinity'))['errors']['numbers'])

    def test_bad_ohlc(self):
        self.assertTrue(analyze(self.HEADER + self.ROW.replace('1537.7', '1500'))['errors']['ohlc'])
        self.assertTrue(analyze(self.HEADER + self.ROW.replace('1518.75', '-1'))['errors']['prices'])

    def test_volume(self):
        for value in ('-1', '1.5', 'NaN', 'Infinity'):
            self.assertTrue(analyze(self.HEADER + self.ROW.replace('20681', value))['errors']['volume'])
        zero = analyze(self.HEADER + self.ROW.replace('20681', '0'))
        self.assertTrue(zero['passed'])
        self.assertEqual(len(zero['zero_volume_rows']), 1)

    def test_empty_and_malformed(self):
        self.assertTrue(analyze(self.HEADER)['errors']['rows'])
        self.assertTrue(analyze(self.HEADER + '\n')['errors']['rows'])
        self.assertTrue(analyze(self.HEADER + self.ROW.replace(',20681', ''))['errors']['rows'])


def main() -> int:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--self-test', action='store_true', help='仅运行内存测试，不读写项目CSV或报告')
    parser.add_argument('--overwrite', action='store_true', help='明确允许重写已有检查报告；绝不重写CSV')
    args = parser.parse_args()
    if args.self_test:
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(CheckerTests)
        return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1
    if REPORT.exists() and not args.overwrite:
        print('[停止] 检查报告已存在；如需重跑，明确添加 --overwrite。CSV不会被覆盖。')
        return 2
    try:
        payload = SOURCE.read_bytes()
        before = hashlib.sha256(payload).hexdigest()
        result = analyze(payload.decode('utf-8-sig'))
        after = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
        report = render_report(result, before, after)
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        with REPORT.open('w' if args.overwrite else 'x', encoding='utf-8', newline='\n') as stream:
            stream.write(report)
        final_hash = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
        if final_hash != after:
            raise RuntimeError('报告保存后CSV发生变化，本次结果不能认证最终文件未变；请重新核查')
        passed = result['passed'] and before == after
        print('[检查结果] ' + ('通过' if passed else '不通过'))
        print(f'[记录数] {len(result["records"])}')
        for key, name, _ in RULES:
            print(f'[{name}] {"通过" if not result["errors"][key] else "不通过"} | 异常数={len(result["errors"][key])}')
        if result['latest']:
            print('[实际行情] ' + ', '.join(f'{name}={result["latest"]["values"][name]}' for name in COLUMNS))
        print(f'[原CSV哈希一致] {before == after == final_hash} | {final_hash}')
        print(f'[报告] {REPORT.relative_to(ROOT).as_posix()}')
        return 0 if passed else 1
    except (OSError, UnicodeError, csv.Error, RuntimeError) as exc:
        print(f'[执行失败] {type(exc).__name__}: {exc}')
        return 1


if __name__ == '__main__':
    sys.exit(main())
