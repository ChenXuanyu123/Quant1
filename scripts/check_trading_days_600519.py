#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""用现有quant环境的AkShare核对CSV同期交易日和贵州茅台停复牌。

python scripts/check_trading_days_600519.py --self-test
python scripts/check_trading_days_600519.py
已有报告默认不覆盖；重跑需显式添加 --overwrite。
同期为本地CSV最早至最晚日期，含首尾；不检查CSV两端之外是否缺数据。
交易日历不足/失败时，用上证指数sh000001日线日期补充，不以工作日猜交易日。
停牌按参考交易日逐日调用stock_tfp_em，过滤600519，包括盘中停牌。
每个接口调用单独子进程限时；脚本不自动重试，停牌首次失败即停止后续日期。
最多260个停复牌日期、串行间隔1秒；超过上限则标记未完成，不抽样冒充全期。
依赖现有akshare/pandas，不安装或升级。继承终端代理，不保存凭据。
CSV只读、前后SHA-256比对。退出0=在返回源数据口径下未发现异常；
退出1=发现差异/停牌/核查不完整/执行错误；退出2=已有报告或参数错误。
"""
from __future__ import annotations

import argparse
import hashlib
import io
import multiprocessing as mp
import os
import re
import sys
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'data' / 'raw' / '600519_daily.csv'
REPORT = ROOT / 'reports' / 'data-quality' / '600519_trading_days_check.md'
COLUMNS = ['date', 'open', 'high', 'low', 'close', 'volume']
CALENDAR_DOC = 'https://akshare.akfamily.xyz/data/tool/tool.html'
INDEX_DOC = 'https://akshare.akfamily.xyz/data/index/index.html'
SUSPEND_DOC = 'https://akshare.akfamily.xyz/data/stock/stock_issue.html#stock-tfp-em'


def safe_error(text):
    for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
        proxy = os.environ.get(key)
        if proxy:
            text = text.replace(proxy, '[代理已脱敏]')
    text = re.sub(r'(?i)(https?://)[^\s/@]+:[^\s/@]+@', r'\1[凭据已脱敏]@', text)
    return text.replace('\n', ' ')[:1800]


def parse_days(frame, column):
    import pandas as pd
    if frame.empty or column not in frame:
        raise ValueError('日期表为空或缺少字段：' + column)
    parsed = pd.to_datetime(frame[column], errors='coerce')
    if parsed.isna().any() or parsed.duplicated().any():
        raise ValueError('日期表含无效或重复日期')
    days = sorted(value.date().isoformat() for value in parsed)
    if any(date.fromisoformat(value).weekday() >= 5 for value in days):
        raise ValueError('日期源含周末日期，不能直接认证为交易日参考')
    return days


def worker(conn, kind, start, end, query_date):
    try:
        import akshare as ak
        import pandas as pd
        if callable(getattr(ak, 'set_timeout', None)):
            ak.set_timeout((10, 25))
        if kind == 'calendar':
            frame = ak.tool_trade_date_hist_sina()
            result = {'days': parse_days(frame, 'trade_date'), 'api': 'tool_trade_date_hist_sina()'}
        elif kind == 'index':
            frame = ak.stock_zh_index_daily_em(symbol='sh000001', start_date=start.replace('-', ''), end_date=end.replace('-', ''))
            result = {'days': parse_days(frame, 'date'), 'api': 'stock_zh_index_daily_em(sh000001, start_date, end_date)'}
        else:
            frame = ak.stock_tfp_em(date=query_date.replace('-', ''))
            required = ['代码', '名称', '停牌时间', '停牌截止时间', '停牌期限', '停牌原因', '预计复牌时间']
            if any(name not in frame for name in required):
                raise ValueError('停复牌返回缺少必要字段；不能将空结果解释为没有停牌')
            matches = frame.loc[frame['代码'].astype(str).str.strip().str.zfill(6) == '600519', required]
            rows = [{name: (None if pd.isna(value) else str(value)) for name, value in row.items()} for row in matches.to_dict('records')]
            # 目标股票的日期缺失或与查询日不相容时，仍保留事件，但不能宣布当日核查完成。
            compatible = True
            for row in rows:
                first = pd.to_datetime(row['停牌时间'], errors='coerce')
                last = pd.to_datetime(row['停牌截止时间'], errors='coerce')
                q = date.fromisoformat(query_date)
                if pd.isna(first) or first.date() > q or (not pd.isna(last) and last.date() < q):
                    compatible = False
            result = {'api': 'stock_tfp_em(date)', 'query_date': query_date, 'total_rows': len(frame), 'matches': rows, 'compatible': compatible}
        result.update(ok=True, version=ak.__version__)
        conn.send(result)
    except Exception as exc:
        conn.send({'ok': False, 'error': safe_error(type(exc).__name__ + ': ' + str(exc))})
    finally:
        conn.close()


def fetch(kind, start, end, timeout, query_date=None):
    ctx = mp.get_context('spawn')
    recv, send = ctx.Pipe(duplex=False)
    process = ctx.Process(target=worker, args=(send, kind, start, end, query_date))
    process.start()
    send.close()
    try:
        if not recv.poll(timeout):
            return {'ok': False, 'error': f'接口调用超过{timeout}秒，停止，不自动重试'}
        try:
            return recv.recv()
        except EOFError:
            return {'ok': False, 'error': '取数子进程提前退出，未取得有效结果'}
    finally:
        process.join(1)
        if process.is_alive():
            process.terminate()
            process.join(5)
        recv.close()


def in_range(response, start, end):
    return set(day for day in response.get('days', []) if start <= day <= end) if response.get('ok') else set()


def covers(response, start, end, observed=None):
    days = response.get('days', [])
    return bool(response.get('ok') and days and min(days) <= start and max(days) >= end
                and (observed is None or observed <= set(days)))


def compare(reference, observed):
    return sorted(reference - observed), sorted(observed - reference)


def display_days(days):
    return '、'.join(days) if days else '未发现'


def report_text(start, end, count, observed, calendar, index, reference, ref_name, ref_ready, queries, planned, before, after, zero_days):
    missing, extra = compare(reference, observed) if ref_ready else ([], [])
    successful = [q for q in queries if q['response'].get('ok') and q['response'].get('compatible', True)]
    events = [dict(row, 查询日期=q['day']) for q in queries for row in q['response'].get('matches', [])]
    checked = {q['day'] for q in successful}
    all_done = ref_ready and set(planned) == reference and checked == reference
    clean = ref_ready and all_done and not missing and not extra and not events and before == after
    summary = '未发现' if clean else ('发现差异或停复牌记录，详见下文' if missing or extra or events else '核查未完成，不能写“未发现”')
    lines = ['# 贵州茅台（600519）同期交易日与停牌核对', '', f'- 综合结果：**{summary}**。',
             f'- 同期范围：**{start} 至 {end}**，来自CSV最小/最大日期，含首尾。',
             f'- 本地数据：{count}条、{len(observed)}个唯一日期。',
             f'- 运行时间：{datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")}。',
             '- 输入：`data/raw/600519_daily.csv`；脚本：`scripts/check_trading_days_600519.py`。',
             '- 只核对该范围，不声称CSV前后区间完整，不以自然日/工作日填充交易日。', '', '## 交易日来源与覆盖', '']
    for label, response in [('新浪交易日历', calendar), ('上证指数日期补充', index)]:
        if response is None:
            lines.append(f'- {label}：未调用（交易日历已满足覆盖条件）。')
        elif response.get('ok'):
            days = response['days']
            lines.append(f'- {label}：AkShare {response["version"]}，`{response["api"]}`；返回{len(days)}个日期，{min(days)}至{max(days)}，同期{len(in_range(response, start, end))}个。')
        else:
            lines.append(f'- {label}：**取数失败**；{response["error"]}。')
    lines.extend([f'- 使用参考：{ref_name}；同期参考日期数：{len(reference) if ref_ready else "不可确认"}。',
                  '- 日历初查条件：日期有效、不重复、无周末，覆盖CSV两端且包含CSV日期；不满足时请求上证指数。指数只要求覆盖两端，允许据此识别CSV中的非参考日期，不以CSV日期倒推指数应有日期。',
                  '- 上证指数日期属于市场开市参考，不是交易所官方日历；其自身的漏报无法由本次核对完全排除。', '', '## CSV与参考交易日差异', ''])
    if ref_ready:
        lines.extend([f'- 参考交易日有、CSV没有：{display_days(missing)}。', f'- CSV有、参考交易日没有：{display_days(extra)}。',
                      '- CSV缺日仅为待解释差异，不能直接等同于停牌；需要停复牌记录说明。', '', '### 同期参考日期（可复核）', '', '、'.join(sorted(reference))])
    else:
        lines.append('- **无法判断**：没有覆盖同期的有效交易日参考，不把未知缺日数写成0或“未发现”。')
    lines.extend(['', '## 停牌情况', '', '- 接口：`stock_tfp_em(date=YYYYMMDD)`；对同期参考交易日逐日查两市停复牌表，再仅保留600519。',
                  '- 返回表无600519时，表示该次查询返回未匹配；不等于交易所认证“历史从未停牌”。包含盘中停牌，不能仅凭每日有成交量排除盘中停牌。',
                  f'- 计划日期数：{len(planned)}；实际调用：{len(queries)}；成功且日期兼容：{len(successful)}；匹配事件快照：{len(events) if successful or events else "未知（无成功返回）"}。',
                  f'- 同期完整查询：{"是（仅限源站返回口径）" if all_done else "否"}。',
                  f'- 停复牌记录：{("未发现" if all_done else "未完成，不能判定未发现") if not events else "发现，见事件明细"}。',
                  '- 单次查询只代表对应查询日的源站返回。历史保留范围未由接口保证；即使全期成功，结论仍限于已返回数据，不是官方历史停牌认证。', '',
                  '| 查询日期 | 状态 | 全表条数 | 600519匹配数 |', '| --- | --- | --- | --- |'])
    for q in queries:
        r = q['response']
        state = ('成功' if r.get('compatible', True) else '目标事件日期不兼容，待核实') if r.get('ok') else '失败：' + r['error'].replace('|', '\\|')
        lines.append(f'| {q["day"]} | {state} | {r.get("total_rows", "未知")} | {len(r["matches"]) if "matches" in r else "未知"} |')
    if not queries:
        lines.append('| — | 未执行 | 未知 | 未知 |')
    unchecked = sorted(reference - checked) if ref_ready else planned
    lines.extend(['', '尚未成功核对的日期：' + ('、'.join(unchecked) if unchecked else '无') + '。'])
    if events:
        lines.extend(['', '### 600519事件快照明细', '', '| 查询日期 | 停牌时间 | 停牌截止时间 | 停牌期限 | 停牌原因 | 预计复牌时间 |', '| --- | --- | --- | --- | --- | --- |'])
        for row in events:
            lines.append('| ' + ' | '.join(str(row.get(k) or '未提供').replace('|', '\\|') for k in ['查询日期', '停牌时间', '停牌截止时间', '停牌期限', '停牌原因', '预计复牌时间']) + ' |')
        lines.append('\n同一停牌事件可能在多个查询日重复出现，快照条数不是独立事件数。')
    lines.extend(['', '## 原始数据与安全边界', '', f'- 零成交量日期：{display_days(zero_days)}（仅本地观察，不等同停牌核查）。',
                  f'- 检查前SHA-256：`{before}`。', f'- 检查后SHA-256：`{after}`。',
                  f'- 原CSV哈希：{"一致，未修改" if before == after else "不一致，不能认证原始CSV未变"}。',
                  '- 不回写原CSV，不保存代理账号密码，不连接真实券商、不自动下单；不升级包、不自动重试或绕过权限。', '', '## 接口说明来源', '',
                  f'- 新浪交易日历：{CALENDAR_DOC}', f'- 指数日线：{INDEX_DOC}', f'- 停复牌：{SUSPEND_DOC}', ''])
    return '\n'.join(lines), clean


class OfflineTests(unittest.TestCase):
    def test_range(self):
        r = {'ok': True, 'days': ['2020-01-02', '2020-01-03', '2020-01-06']}
        self.assertEqual(in_range(r, '2020-01-03', '2020-01-06'), {'2020-01-03', '2020-01-06'})
        self.assertTrue(covers(r, '2020-01-02', '2020-01-06', set(r['days'])))
        self.assertFalse(covers(r, '2020-01-02', '2020-01-07', set(r['days'])))

    def test_difference(self):
        self.assertEqual(compare({'2020-01-02', '2020-01-03'}, {'2020-01-03', '2020-01-06'}), (['2020-01-02'], ['2020-01-06']))
        self.assertEqual(display_days([]), '未发现')

    def test_failed_not_clean(self):
        r = {'ok': False, 'error': '人工测试网络失败'}
        text, clean = report_text('2020-01-02', '2020-01-02', 1, {'2020-01-02'}, r, r, set(), '不可用', False, [], ['2020-01-02'], 'x', 'x', [])
        self.assertFalse(clean)
        self.assertIn('核查未完成', text)

    def test_partial_suspension(self):
        r = {'ok': True, 'days': ['2020-01-02'], 'api': 'test', 'version': 'test'}
        text, clean = report_text('2020-01-02', '2020-01-02', 1, {'2020-01-02'}, r, None, {'2020-01-02'}, 'test', True, [], ['2020-01-02'], 'x', 'x', [])
        self.assertFalse(clean)
        self.assertIn('未完成，不能判定未发现', text)


def main():
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--self-test', action='store_true')
    parser.add_argument('--overwrite', action='store_true')
    parser.add_argument('--timeout', type=int, default=60, help='每个接口调用总时限10至120秒')
    args = parser.parse_args()
    if args.self_test:
        return 0 if unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(OfflineTests)).wasSuccessful() else 1
    if not 10 <= args.timeout <= 120:
        parser.error('timeout必须为10至120秒')
    if REPORT.exists() and not args.overwrite:
        print('[停止] 报告已存在，如需更新请显式添加 --overwrite；没有发起请求。')
        return 2
    try:
        import pandas as pd
        payload = SOURCE.read_bytes()
        before = hashlib.sha256(payload).hexdigest()
        frame = pd.read_csv(io.BytesIO(payload), encoding='utf-8-sig')
        if list(frame) != COLUMNS or frame.empty:
            raise ValueError('CSV为空或六列字段不一致')
        days = pd.to_datetime(frame['date'], format='%Y-%m-%d', errors='raise')
        if days.isna().any() or days.duplicated().any() or not days.is_monotonic_increasing:
            raise ValueError('CSV日期必须可解析、严格升序且不重复')
        observed = set(value.date().isoformat() for value in days)
        start, end = min(observed), max(observed)
        zero_days = frame.loc[pd.to_numeric(frame['volume'], errors='raise') == 0, 'date'].astype(str).tolist()
        print(f'[同期] {start}至{end}，{len(frame)}条；CSV只读。', flush=True)
        print('[取数] 新浪交易日历，一次接口调用。', flush=True)
        calendar = fetch('calendar', start, end, args.timeout)
        reference = in_range(calendar, start, end)
        ready = covers(calendar, start, end, observed)
        index, ref_name = None, '新浪交易日历' if ready else '不可用'
        if not ready:
            print('[补充] 交易日历不足或失败，调用上证指数sh000001日线。', flush=True)
            index = fetch('index', start, end, args.timeout)
            if covers(index, start, end):
                reference |= in_range(index, start, end)
                ready, ref_name = True, '新浪日历可用部分与上证指数日期的并集' if calendar.get('ok') else '上证指数日期（降级参考）'
        # 没有有效日历时，只做CSV末日的停牌接口诊断，不冒充全期核对。
        planned = sorted(reference, reverse=True) if ready else [end]
        queries = []
        if len(planned) <= 260:
            for day in planned:
                print(f'[停复牌] {day}，过滤600519。', flush=True)
                response = fetch('suspend', start, end, args.timeout, day)
                queries.append({'day': day, 'response': response})
                if not response.get('ok') or not response.get('compatible', True):
                    print('[停止后续停牌查询] 首次失败或日期不兼容；保留未完成状态。', flush=True)
                    break
                time.sleep(1)
        else:
            print('[停止停牌查询] 超过260个日期；报告标记未完成。', flush=True)
        after = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
        text, clean = report_text(start, end, len(frame), observed, calendar, index, reference, ref_name, ready, queries, planned, before, after, zero_days)
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        with REPORT.open('w' if args.overwrite else 'x', encoding='utf-8', newline='\n') as stream:
            stream.write(text)
        if hashlib.sha256(SOURCE.read_bytes()).hexdigest() != after:
            raise RuntimeError('报告保存后CSV发生变化，需重新核查')
        print('[结果] ' + ('未发现' if clean else '发现差异或核查未完成，查看报告'))
        print('[CSV哈希一致] ' + str(before == after))
        print('[报告] ' + REPORT.relative_to(ROOT).as_posix())
        return 0 if clean else 1
    except Exception as exc:
        print('[失败] ' + safe_error(type(exc).__name__ + ': ' + str(exc)))
        return 1


if __name__ == '__main__':
    mp.freeze_support()
    sys.exit(main())
