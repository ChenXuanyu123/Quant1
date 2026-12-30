# 贵州茅台（600519）最新技术指标

- 样本最新交易日：**2026-12-25**（同期样本末日，不是运行日实时行情）。
- 全样本：2025-12-29至2026-12-25，241条；前复权收盘1531.49元。
- 前复权取数时点：2026-12-30T10:27:19+08:00；本次只读取特征表，不联网。
- 计算时间：2026-12-30T11:00:42+08:00；TA-Lib Python 0.8.4，C库0.8.4 (Dec  5 2026 00:15:03)。
- TA-Lib默认兼容模式0，EMA/RSI unstable period=0；全部指标使用完整样本后截取120交易日。
- SMA含当天收盘；MACD参数12/26/9，DIF和DEA均为TA-Lib MACD输出，柱=DIF−DEA，不乘2。
- MACD内置EMA种子遵循TA-Lib实现，不用另算的EMA差覆盖DIF；RSI14采用TA-Lib Wilder平滑。
- 价格、SMA、DIF、DEA、柱值单位元；成交量单位手；RSI为0—100尺度，非0—1比例。
- 保留输入全部行情和特征，再追加指标；预热不足留空、不补0，不删除开头记录。

## 最新结果

| 指标 | 字段 | 数值 |
| --- | --- | --- |
| SMA20 | sma20 | 1496.2805 |
| SMA60 | sma60 | 1401.16383333 |
| MACD DIF | macd_dif | 28.3859729782 |
| MACD DEA | macd_dea | 29.047557067 |
| MACD柱（不乘2） | macd_hist | -0.661584088835 |
| RSI14 | rsi14 | 63.7558923013 |
| SMA10（对照） | sma10 | 1512.987 |

## 预热与有效起点

| 字段 | 空值数 | 首个有效日期 |
| --- | --- | --- |
| sma20 | 19 | 2026-01-27 |
| sma60 | 59 | 2026-04-01 |
| macd_dif | 33 | 2026-02-24 |
| macd_dea | 33 | 2026-02-24 |
| macd_hist | 33 | 2026-02-24 |
| rsi14 | 14 | 2026-01-20 |
| sma10 | 9 | 2026-01-13 |

## 对照图

- 600519_ta.png：K线 + SMA20/SMA60、成交量、MACD、RSI14。
- 600519_ta_ma10.png：只将短均线改为SMA10；SMA60、K线、价轴范围、成交量、MACD和RSI保持一致。
- 两图布局、尺寸、字体、颜色和日期窗口一致；短均线标注随之变化。
- MACD正柱红、负柱绿；K线红涨绿跌按收盘与开盘比较。RSI30/70仅作辅助线，不是交易指令。
- 以下为程序级图表核验，不等同人工像素验收：

- 600519_ta.png：{"short_sma": "sma20", "start": "2026-07-03", "end": "2026-12-25", "rows": 120, "pixels": [1800, 1440], "font": "Microsoft YaHei", "text_inside_canvas": true, "short_line_matches": true, "sma60_line_matches": true, "dif_line_matches": true, "dea_line_matches": true, "rsi_line_matches": true}
- 600519_ta_ma10.png：{"short_sma": "sma10", "start": "2026-07-03", "end": "2026-12-25", "rows": 120, "pixels": [1800, 1440], "font": "Microsoft YaHei", "text_inside_canvas": true, "short_line_matches": true, "sma60_line_matches": true, "dif_line_matches": true, "dea_line_matches": true, "rsi_line_matches": true}

## 验证结果

- 5项离线测试通过：SMA完整窗口、MACD原返回值及不乘2、RSI上涨/下跌/平盘、输入不变与无未来信息、短样本预热。
- 本机TA-Lib 0.8.4完全平盘RSI为50；测试采用实际库约定，不把其他版本的零分母约定套入。
- 独立标准库Decimal实现先只读输入复算，再读取指标表比较；不导入pandas、TA-Lib或业务计算函数。
- 全部241行×7指标共1687个数值及空位通过；最大绝对误差约4.17e-12，最新报告七值一致。
- 原16列行情和特征逐行一致；输入特征表、前复权快照和原始CSV哈希未变。
- 两图PNG可解码，均为1800×1440；像素差异范围为(391,113)—(1553,629)，仅在上方标题/主图区；y=800至1440的下方区域像素完全相同。
- 中文字体无缺字警告，标题、日期说明与底注在画布内，绘制曲线与数据一致。字体粗细自动回退至本机可用字重，不影响指标。
- 图片读取服务报RESOURCE_UPLOAD_UNKNOWN_ERROR，未完成肉眼像素验收；程序级检查不能替代人工视觉认证。

## 复现与边界

- 运行：python scripts/plot_600519_ta.py；已有任一输出停止，不自动覆盖。
- 测试：python -m unittest discover -s tests -p test_plot_600519_ta.py。
- 脚本复用相邻模块的行情校验和A股配色，需保留现有项目依赖；不安装新包、不改原始文件。
- 指标不是买卖信号；本次不回测、不生成真实订单，不证明策略有效。

## 哈希

- 输入特征表 SHA-256：6234134bff1c7dcbfd1203a28c51fe0b1813065c6f401195f46179ee85781117。
- 前复权快照 SHA-256：2f5d60f2721f270021328b84cfe36251a344a76ef22542c1a0d65479a0dac4d5。
- 指标表 SHA-256：0d5d2cd59ffc566a8ff3bbc85d633bfe99efb752910dc99a897b30ce9519dcc1。
- 脚本 SHA-256：26ec4e7fafa30fb2831f225be0e33983a7a432f91728b90a6ccd9a0c039f41c0。
- 600519_ta.png SHA-256：6fb636d88c90f22f76cb606b5bbf6ba97daa668006903f2bf6bed59ebe4e3063。
- 600519_ta_ma10.png SHA-256：1f125a5fd0e93e2167a2e9d6e63b08829d402bd7c9d4e9873bd9ecc225b7543c。
