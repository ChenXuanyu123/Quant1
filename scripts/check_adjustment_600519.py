#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""用AkShare核对600519同期分红配送与三种复权行情，原CSV只读。

python scripts/check_adjustment_600519.py --self-test
python scripts/check_adjustment_600519.py
已有报告/源快照默认不覆盖；明确重跑可添加 --overwrite。
范围以CSV最小/最大日期为准，额外请求开始日前30个自然日仅用于事件前价。
分红配送按除权除息日筛选，不按报告期筛选，不把预案等同已实施事件。
四次串行接口调用，每次独立子进程限时120秒，无应用层自动重试。
沿用启动进程代理，不保存凭据，不安装包、不修改原CSV。
源站实际响应保存为报告旁的JSON快照，供后续独立核验。
退出0=取数/对齐核查完成且无阻塞；1=取数失败/差异/证据不足；2=报告已存在。
已实施分红本身不是坏数据，但不复权跨除息收益不等于总回报。
"""
from __future__ import annotations
import argparse
import hashlib
import io
import json
import multiprocessing as mp
import os
import re
import sys
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'data/raw/600519_daily.csv'
REPORT = ROOT / 'reports/data-quality/600519_adjustment_check.md'
SNAPSHOT = ROOT / 'reports/data-quality/600519_adjustment_sources.json'
COLS = ['date', 'open', 'high', 'low', 'close', 'volume']
MAP = {'日期':'date', '开盘':'open', '最高':'high', '最低':'low', '收盘':'close', '成交量':'volume'}
MODES = [('raw', '不复权', ''), ('qfq', '前复权', 'qfq'), ('hfq', '后复权', 'hfq')]
EVENT_COLS = ['报告期', '预案公告日', '股权登记日', '除权除息日', '方案进度', '现金分红-现金分红比例', '现金分红-现金分红比例描述', '送转股份-送转总比例', '送转股份-送股比例', '送转股份-转股比例', '最新公告日期']
DOC_EVENT = 'https://akshare.akfamily.xyz/data/stock/stock_issue.html'
DOC_PRICE = 'https://akshare.akfamily.xyz/data/stock/stock_quote.html'
PRICE_TOL = 0.011  # 允许源站两位小数显示造成的至多一分钱差异


def now():
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec='seconds')


def safe_error(text):
    for name in ('HTTP_PROXY','HTTPS_PROXY','http_proxy','https_proxy'):
        value = os.environ.get(name)
        if value:
            text = text.replace(value, '[代理已脱敏]')
    return re.sub(r'(?i)(https?://)[^\s/@]+:[^\s/@]+@', r'\1[凭据已脱敏]@', text).replace('\n',' ')[:1600]


def validate_prices(frame, start, end, chinese=False):
    import pandas as pd
    if frame.empty:
        raise ValueError('行情为空，不能作为有效取数')
    if chinese:
        if any(c not in frame for c in MAP):
            raise ValueError('行情缺少六列字段')
        if '股票代码' in frame and not frame['股票代码'].astype(str).str.zfill(6).eq('600519').all():
            raise ValueError('行情包含其他股票')
        frame = frame[list(MAP)].rename(columns=MAP).copy()
    elif list(frame) != COLS:
        raise ValueError('本地CSV六列或列顺序不一致')
    else:
        frame = frame.copy()
    days = pd.to_datetime(frame['date'], errors='coerce')
    if days.isna().any() or days.duplicated().any() or not days.is_monotonic_increasing:
        raise ValueError('行情日期无效、重复或不是严格升序；不静默排序')
    if ((days.dt.date < date.fromisoformat(start)) | (days.dt.date > date.fromisoformat(end))).any():
        raise ValueError('行情日期超出请求范围')
    for col in COLS[1:]:
        frame[col] = pd.to_numeric(frame[col], errors='raise')
        if frame[col].isna().any() or not frame[col].map(lambda v: float('-inf') < v < float('inf')).all():
            raise ValueError(col + '有缺失或非有限数值')
    if (frame[COLS[1:5]] <= 0).any().any():
        raise ValueError('价格非正，需明确处理后再使用')
    if ((frame['volume'] < 0) | (frame['volume'] % 1 != 0)).any():
        raise ValueError('成交量不是非负整数')
    if not ((frame['low'] <= frame['open']) & (frame['open'] <= frame['high']) & (frame['low'] <= frame['close']) & (frame['close'] <= frame['high'])).all():
        raise ValueError('OHLC关系异常')
    frame['date'] = days.dt.strftime('%Y-%m-%d')
    return frame


def events_in_range(records, start, end):
    """实施状态与除权日决定事件；缺除权日的已实施记录不能静默排除。"""
    events, unresolved, proposals = [], [], []
    for row in records:
        state = str(row.get('方案进度') or '')
        ex = row.get('除权除息日')
        implemented = '实施' in state and not any(s in state for s in ('未实施','不实施','取消'))
        if ex:
            try:
                ex = date.fromisoformat(str(ex)).isoformat()
            except ValueError:
                unresolved.append(row)
                continue
            if start <= ex <= end:
                (events if implemented else unresolved).append(row)
        elif implemented:
            unresolved.append(row)
        elif any(start <= str(row.get(c) or '') <= end for c in ('预案公告日','最新公告日期')):
            proposals.append(row)
    return sorted(events, key=lambda r: (r['除权除息日'], str(r.get('报告期')))), unresolved, proposals


def worker(conn, kind, request_start, end):
    try:
        import akshare as ak
        import pandas as pd
        if callable(getattr(ak, 'set_timeout', None)):
            ak.set_timeout((10,30))
        if kind == 'events':
            frame = ak.stock_fhps_detail_em(symbol='600519')
            if frame.empty or any(c not in frame for c in EVENT_COLS):
                raise ValueError('分红配送表为空或缺必要字段，不把未知当作没有事件')
            for col in ('报告期','预案公告日','股权登记日','除权除息日','最新公告日期'):
                parsed = pd.to_datetime(frame[col], errors='coerce')
                if (frame[col].notna() & parsed.isna()).any():
                    raise ValueError('分红配送日期无法解析：' + col)
                frame[col] = parsed.dt.strftime('%Y-%m-%d')
            data = json.loads(frame[EVENT_COLS].to_json(orient='records', force_ascii=False))
            api = 'stock_fhps_detail_em(symbol=600519)'
        else:
            adjust = dict((k,a) for k,_,a in MODES)[kind]
            frame = ak.stock_zh_a_hist(symbol='600519', period='daily', start_date=request_start.replace('-',''), end_date=end.replace('-',''), adjust=adjust)
            frame = validate_prices(frame, request_start, end, chinese=True)
            data = json.loads(frame.to_json(orient='records', force_ascii=False))
            api = f'stock_zh_a_hist(symbol=600519, period=daily, start_date={request_start}, end_date={end}, adjust={adjust!r})'
        conn.send({'ok':True, 'data':data, 'api':api, 'version':ak.__version__, 'retrieved_at':now()})
    except Exception as exc:
        conn.send({'ok':False, 'error':safe_error(type(exc).__name__ + ': ' + str(exc)), 'retrieved_at':now()})
    finally:
        conn.close()


def fetch(kind, request_start, end, timeout):
    ctx = mp.get_context('spawn')
    recv, send = ctx.Pipe(duplex=False)
    process = ctx.Process(target=worker, args=(send,kind,request_start,end))
    process.start()
    send.close()
    try:
        if not recv.poll(timeout):
            return {'ok':False, 'error':f'总时限{timeout}秒已到，停止本接口，不自动重试', 'retrieved_at':now()}
        try:
            return recv.recv()
        except EOFError:
            return {'ok':False, 'error':'子进程提前退出，无有效返回', 'retrieved_at':now()}
    finally:
        process.join(1)
        if process.is_alive():
            process.terminate()
            process.join(5)
        recv.close()


def compare_local(local, raw):
    """独立逐日逐字段比对；不把不同日期合并到相邻日。"""
    lmap, rmap = {r['date']:r for r in local}, {r['date']:r for r in raw}
    missing, extra = sorted(set(lmap)-set(rmap)), sorted(set(rmap)-set(lmap))
    diffs = []
    for day in sorted(set(lmap)&set(rmap)):
        for col in COLS[1:]:
            a,b = lmap[day][col],rmap[day][col]
            tol = 0 if col == 'volume' else PRICE_TOL
            if abs(a-b) > tol:
                diffs.append({'date':day,'field':col,'local':a,'online':b,'delta':b-a})
    return missing,extra,diffs


def event_window(records, event_day):
    before = [r for r in records if r['date'] < event_day]
    after = [r for r in records if r['date'] >= event_day]
    return (before[-1] if before else None, after[0] if after else None)


def cell(value):
    return '未提供' if value is None else str(value).replace('|','\\|').replace('\n',' ')


def price_cells(row):
    return ['不可用']*5 if row is None else [row['date']] + [f'{row[c]:.2f}' for c in COLS[1:5]]


def build_report(local, responses, start, end, request_start, before_hash, after_hash, snapshot_hash):
    problems, events, unresolved, proposals = [],[],[],[]
    event_r = responses['events']
    if event_r['ok']:
        events,unresolved,proposals = events_in_range(event_r['data'],start,end)
        if unresolved:
            problems.append(f'{len(unresolved)}条分红记录的实施状态/除权日不完整，不能完成同期事件判断')
    else:
        problems.append('分红配送取数失败')
    maps = {}
    for key,label,_ in MODES:
        r = responses[key]
        if not r['ok']:
            problems.append(label + '行情取数失败')
            continue
        records = [row for row in r['data'] if start <= row['date'] <= end]
        maps[key] = {row['date']:row for row in records}
        if set(maps[key]) != {row['date'] for row in local}:
            problems.append(label + '同期日期与CSV不完全一致')
    missing,extra,diffs = ([],[],[])
    if 'raw' in maps:
        missing,extra,diffs = compare_local(local,list(maps['raw'].values()))
        if diffs:
            problems.append(f'本地CSV与在线不复权行情有{len(diffs)}项字段差异')
    if all(k in maps for k,_,_ in MODES):
        common = set.intersection(*(set(maps[k]) for k,_,_ in MODES))
        vdiff = [d for d in sorted(common) if not (maps['raw'][d]['volume'] == maps['qfq'][d]['volume'] == maps['hfq'][d]['volume'])]
        if vdiff:
            problems.append(f'三种口径成交量在{len(vdiff)}个日期不一致')
    else:
        common,vdiff = set(),[]
    if before_hash != after_hash:
        problems.append('原CSV检查前后哈希不一致')
    for event in events:
        day = event['除权除息日']
        for key,label,_ in MODES:
            if responses[key]['ok']:
                a,b = event_window(responses[key]['data'],day)
                if a is None or b is None or b['date'] != day:
                    problems.append(f'{day}事件在{label}行情中缺少前一交易日或除权日价格')
    completed = not problems
    event_status = ('未发现' if not events else f'发现{len(events)}条已实施事件') if event_r['ok'] and not unresolved else '核查未完成，不能判定未发现'
    lines = ['# 贵州茅台（600519）同期复权与分红配送检查','',
             f'- 执行状态：**{"完成" if completed else "核查未完成/存在待处理差异"}**。',
             f'- 同期已实施事件：**{event_status}**。',f'- 同期：**{start} 至 {end}**；本地CSV {len(local)}条。',
             f'- 运行时间：{now()}。','- 原始CSV只读；本次不生成/覆盖复权CSV，不计算策略收益。',
             f'- 行情请求额外从{request_start}开始，仅供同期首个事件的前价定位；同期比较仍严格使用CSV区间。','',
             '## 取数与核查范围','', '| 数据 | 接口状态 | 返回条数 | 取数时间 |','| --- | --- | --- | --- |']
    api_notes = []
    for key,label in [('events','分红配送详情')]+[(k,l) for k,l,_ in MODES]:
        r = responses[key]
        lines.append(f'| {label} | {"成功" if r["ok"] else "失败："+cell(r["error"])} | {len(r["data"]) if r["ok"] else "未知"} | {r["retrieved_at"]} |')
        if r['ok']:
            api_notes.append(f'- {label}：AkShare {r["version"]}；`{r["api"]}`。')
    lines.extend([''] + api_notes)
    lines.extend(['','- 分红按除权除息日是否落在同期筛选，并要求方案进度为已实施；不按报告期筛选。',
                  '- 预案、待实施、取消方案不当成已经影响历史价格的事件；已实施但缺日期等记录保留为待核实。',
                  '- 原始比例照源站字段保留，不把缺失补0；每股现金金额不由字段名称猜测，优先保留源站方案描述。',
                  '- 本检查覆盖分红配送接口返回记录，不保证覆盖配股、拆并股等所有公司行动，也不是交易所公告认证。','',
                  '## 实际分红配送记录',''])
    if events:
        lines.extend(['| 报告期 | 除权除息日 | 登记日 | 方案进度 | 现金分红比例（源值） | 方案描述（原文） | 送股比例（源值） | 转股比例（源值） |', '| --- | --- | --- | --- | --- | --- | --- | --- |'])
        for r in events:
            lines.append('| '+' | '.join(cell(r.get(c)) for c in ['报告期','除权除息日','股权登记日','方案进度','现金分红-现金分红比例','现金分红-现金分红比例描述','送转股份-送股比例','送转股份-转股比例'])+' |')
    else:
        lines.append(event_status+'。')
    for title,rows in [('待核实记录',unresolved),('同期公告但未确认已实施的方案',proposals)]:
        lines.extend(['',f'### {title}',''])
        if not rows:
            lines.append('未发现。' if event_r['ok'] else '未知（取数失败）。')
        else:
            lines.extend(['| 报告期 | 除权除息日 | 方案进度 | 方案描述 | 最新公告日期 |','| --- | --- | --- | --- | --- |'])
            for r in rows:
                lines.append('| '+' | '.join(cell(r.get(c)) for c in ['报告期','除权除息日','方案进度','现金分红-现金分红比例描述','最新公告日期'])+' |')
    lines.extend(['','## 事件前后实际价格','',
                  '“前”是除权日前最后一个返回交易日；“后”必须为除权日当日，若仅有更晚日期会标待核实。价格单位：元。不是理论除权价，也不要求除权日开盘恰等于前收减现金分红。'])
    for i,event in enumerate(events,1):
        day = event['除权除息日']
        lines.extend(['',f'### 事件{i}：{day}','', '| 口径 | 位置 | 日期 | open | high | low | close |','| --- | --- | --- | --- | --- | --- | --- |'])
        change_notes = []
        for key,label,_ in MODES:
            a,b = event_window(responses[key]['data'],day) if responses[key]['ok'] else (None,None)
            for tag,row in [('前',a),('后',b)]:
                lines.append('| '+' | '.join([label,tag]+price_cells(row))+' |')
            if a and b:
                change_notes.append(f'- {label}：后开/前收变动 {(b["open"]/a["close"]-1)*100:.4f}%；后收/前收变动 {(b["close"]/a["close"]-1)*100:.4f}%。仅为该口径价格变化，不是含税费的持仓总回报。')
        a,b = event_window(local,day)
        for tag,row in [('前',a),('后',b)]:
            lines.append('| '+' | '.join(['本地CSV',tag]+price_cells(row))+' |')
        lines.extend([''] + change_notes)
    if not events:
        lines.append('\n没有已确认的同期事件可列前后价。' if event_r['ok'] and not unresolved else '\n同期事件未知，不能用任意日期伪造事件前后价。')
    lines.extend(['','## 同期日期、价格与成交量一致性','', '| 口径 | 同期条数 | CSV有、该口径无 | 该口径有、CSV无 |','| --- | --- | --- | --- |'])
    local_days = {r['date'] for r in local}
    for key,label,_ in MODES:
        if key not in maps:
            lines.append(f'| {label} | 未知 | 未知 | 未知 |')
        else:
            m,e = sorted(local_days-set(maps[key])),sorted(set(maps[key])-local_days)
            lines.append(f'| {label} | {len(maps[key])} | {"、".join(m) if m else "未发现"} | {"、".join(e) if e else "未发现"} |')
    lines.append(f'\n本地与在线不复权比较：价格绝对容差{PRICE_TOL}元（至多一分钱），成交量容差0；不按日期相邻替代、不四舍五入原数据。')
    lines.append(f'- 字段差异：{len(diffs) if "raw" in maps else "未知"}项。')
    if diffs:
        lines.extend(['','| 日期 | 字段 | 本地值 | 在线不复权值 | 在线减本地 |','| --- | --- | --- | --- | --- |'])
        for r in diffs:
            lines.append('| '+' | '.join(cell(r[c]) for c in ['date','field','local','online','delta'])+' |')
    if all(k in maps for k,_,_ in MODES):
        lines.append('- 三种口径成交量不一致日期：'+('、'.join(vdiff) if vdiff else '未发现')+'。')
    else:
        lines.append('- 三种口径成交量一致性：核查未完成（缺成功行情口径）。')
    if 'raw' in maps:
        for key,label,_ in MODES[1:]:
            if key not in maps:
                lines.append(f'- {label}与不复权比较：未知（取数失败）。')
                continue
            pair_days = set(maps[key]) & set(maps['raw'])
            changed = sum(any(abs(maps[key][d][c]-maps['raw'][d][c])>PRICE_TOL for c in COLS[1:5]) for d in pair_days)
            volumes = sum(maps[key][d]['volume'] != maps['raw'][d]['volume'] for d in pair_days)
            lines.append(f'- {label}与不复权OHLC存在差异：{changed}/{len(pair_days)}个共同日期；成交量差异{volumes}个日期。价格不同本身不是异常。')
    lines.extend(['','### 区间首末价格（同一日期）','', '| 日期 | 不复权收盘 | 前复权收盘 | 后复权收盘 | 本地收盘 |','| --- | --- | --- | --- | --- |'])
    lm = {r['date']:r for r in local}
    for d in sorted({start,end}):
        values = [f'{maps[k][d]["close"]:.2f}' if k in maps and d in maps[k] else '不可用' for k,_,_ in MODES]
        lines.append('| '+' | '.join([d]+values+[f'{lm[d]["close"]:.2f}'])+' |')
    lines.extend(['','## 结论与后续计算约束',''])
    if problems:
        lines.extend('- '+p+'。' for p in dict.fromkeys(problems))
        lines.append('- 尚不能确认没有影响后续计算的问题；不把失败、未知或差异写成“未发现”。')
    else:
        lines.append('- 四项取数及日期/字段核查完成，本地不复权行情与在线返回在上述容差内一致，原CSV未变。')
    if events:
        lines.append('- 同期存在已实施分红配送；原始价格跨除权日可能含机械变化，不能直接当作纯市场涨跌或总回报。')
    lines.extend(['- 学习跨日均线、MACD等时，应先明确采用同一份冻结复权价格序列；保留不复权CSV用于原始记录，不混合三种价格。',
                  '- 前复权历史价格可能随后续分红变化；本次按取数时点冻结，不声称历史当时可知。',
                  '- 复权行情仍不直接代替成交价或完整收益核算；回测需另处理分红现金、送转持股、税费和成交规则。',
                  '- 当前仅核查来源一致性和事件邻近价格，不独立重建东财复权算法、不保证全公司行动已覆盖。','',
                  '## 证据与原始数据保护','',f'- 检查前CSV SHA-256：`{before_hash}`。',f'- 检查后CSV SHA-256：`{after_hash}`。',
                  f'- 原CSV：{"一致，未修改" if before_hash == after_hash else "发生变化"}。',
                  '- 原始响应快照：`reports/data-quality/600519_adjustment_sources.json`；包含本次分红字段、成功取得的行情及失败状态，不含代理配置。',
                  f'- 快照SHA-256：`{snapshot_hash}`。','- 脚本只继承进程代理，不保存认证信息、不连接真实券商、不自动下单。','',
                  '## 接口文档','',f'- 分红配送：{DOC_EVENT}',f'- 历史行情：{DOC_PRICE}',''])
    return '\n'.join(lines),completed,events,problems


class OfflineTests(unittest.TestCase):
    def test_event_by_ex_date_not_report_period(self):
        r = {'报告期':'2025-12-31','除权除息日':'2026-06-01','方案进度':'实施分配'}
        self.assertEqual(len(events_in_range([r],'2026-01-01','2026-12-31')[0]),1)
    def test_proposal_not_implemented(self):
        r = {'预案公告日':'2026-06-01','方案进度':'董事会预案'}
        self.assertEqual(len(events_in_range([r],'2026-01-01','2026-12-31')[2]),1)
    def test_missing_ex_date_not_clean(self):
        self.assertEqual(len(events_in_range([{'方案进度':'实施分配'}],'2026-01-01','2026-12-31')[1]),1)
    def test_window_no_future_backfill(self):
        a,b = event_window([{'date':'2020-01-02'},{'date':'2020-01-06'}],'2020-01-03')
        self.assertEqual(a['date'],'2020-01-02')
        self.assertEqual(b['date'],'2020-01-06')
    def test_compare_tolerance(self):
        a = {'date':'2020-01-02','open':10,'high':12,'low':9,'close':11,'volume':100}
        self.assertFalse(compare_local([a],[dict(a,close=11.01)])[2])
        self.assertEqual(len(compare_local([a],[dict(a,close=11.02,volume=101)])[2]),2)
    def test_empty_prices_fail(self):
        import pandas as pd
        with self.assertRaises(ValueError):
            validate_prices(pd.DataFrame(columns=COLS),'2020-01-01','2020-01-03')
    def test_failure_not_no_events(self):
        r = {'ok':False,'error':'人工离线测试','retrieved_at':'test'}
        local = [{'date':'2020-01-02','open':10,'high':12,'low':9,'close':11,'volume':100}]
        text,done,_,_ = build_report(local,dict.fromkeys(['events','raw','qfq','hfq'],r),'2020-01-02','2020-01-02','2019-12-03','x','x','y')
        self.assertFalse(done)
        self.assertIn('核查未完成，不能判定未发现',text)


def main():
    if hasattr(sys.stdout,'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--self-test',action='store_true')
    parser.add_argument('--overwrite',action='store_true')
    parser.add_argument('--timeout',type=int,default=120,help='单接口总时限，10至180秒')
    args = parser.parse_args()
    if args.self_test:
        return 0 if unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(OfflineTests)).wasSuccessful() else 1
    if not 10 <= args.timeout <= 180:
        parser.error('timeout须为10至180秒')
    if (REPORT.exists() or SNAPSHOT.exists()) and not args.overwrite:
        print('[停止] 报告或快照已存在；明确重跑请添加--overwrite，未发起请求。')
        return 2
    try:
        import pandas as pd
        payload = SOURCE.read_bytes()
        before = hashlib.sha256(payload).hexdigest()
        frame = pd.read_csv(io.BytesIO(payload),encoding='utf-8-sig')
        parsed = pd.to_datetime(frame['date'],errors='raise')
        start,end = parsed.min().date().isoformat(),parsed.max().date().isoformat()
        frame = validate_prices(frame,start,end)
        local = json.loads(frame.to_json(orient='records'))
        request_start = (date.fromisoformat(start)-timedelta(days=30)).isoformat()
        print(f'[范围] {start}至{end}，{len(local)}条CSV；共4次接口调用，不逐日请求。',flush=True)
        responses = {}
        for i,(key,label) in enumerate([('events','分红配送详情')]+[(k,l) for k,l,_ in MODES],1):
            print(f'[进度 {i}/4] {label}',flush=True)
            t = time.monotonic()
            responses[key] = fetch(key,request_start,end,args.timeout)
            print(f'[返回] {label}：{"成功" if responses[key]["ok"] else "失败"}，{time.monotonic()-t:.1f}秒',flush=True)
            if not responses[key]['ok']:
                print('[原因] '+responses[key]['error'],flush=True)
        after = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
        snapshot = {'schema_version':1,'symbol':'600519','range':[start,end],'request_range':[request_start,end],
                    'run_at':now(),'csv_sha256':before,'csv_local_records':local,'responses':responses,
                    'price_absolute_tolerance':PRICE_TOL,'volume_tolerance':0,'source_docs':[DOC_EVENT,DOC_PRICE]}
        snap_bytes = (json.dumps(snapshot,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode('utf-8')
        snap_hash = hashlib.sha256(snap_bytes).hexdigest()
        text,done,events,problems = build_report(local,responses,start,end,request_start,before,after,snap_hash)
        SNAPSHOT.parent.mkdir(parents=True,exist_ok=True)
        with SNAPSHOT.open('wb' if args.overwrite else 'xb') as f:
            f.write(snap_bytes)
        with REPORT.open('w' if args.overwrite else 'x',encoding='utf-8',newline='\n') as f:
            f.write(text)
        if hashlib.sha256(SOURCE.read_bytes()).hexdigest() != before:
            raise RuntimeError('报告保存后原CSV发生变化，需重核')
        print('[执行状态] '+('完成' if done else '核查未完成/存在待处理差异'))
        print('[事件] '+(str(len(events))+'条' if responses['events']['ok'] else '未知'))
        for problem in dict.fromkeys(problems):
            print('[待处理] '+problem)
        print('[CSV] 哈希一致，未修改')
        print('[报告] '+REPORT.relative_to(ROOT).as_posix())
        return 0 if done else 1
    except Exception as exc:
        print('[失败] '+safe_error(type(exc).__name__+': '+str(exc)))
        return 1


if __name__ == '__main__':
    mp.freeze_support()
    sys.exit(main())
