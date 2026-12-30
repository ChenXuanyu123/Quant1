"""TA-Lib技术指标的离线测试，不联网、不写行情文件。"""
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd
import talib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from plot_600519_ta import INDICATORS, calculate_ta


def sample(close):
    return pd.DataFrame({'date': pd.bdate_range('2020-01-01', periods=len(close)).strftime('%Y-%m-%d'),
        'open': close, 'high': close, 'low': close, 'close': close,
        'volume': np.repeat(100, len(close))})


class TechnicalTests(unittest.TestCase):
    def test_sma_full_windows(self):
        result = calculate_ta(sample(np.arange(1., 122.)))
        for n in (10, 20, 60):
            key = f'sma{n}'
            self.assertEqual(result[key].isna().sum(), n - 1)
            self.assertAlmostEqual(result[key].iloc[-1], np.mean(np.arange(122 - n, 122)))

    def test_macd_return_matches_library_and_not_doubled(self):
        x = np.arange(1., 122.) + np.sin(np.arange(121)) * 2
        result = calculate_ta(sample(x))
        expected = talib.MACD(x, fastperiod=12, slowperiod=26, signalperiod=9)
        for key, value in zip(('macd_dif', 'macd_dea', 'macd_hist'), expected):
            np.testing.assert_allclose(result[key], value, equal_nan=True)
            self.assertEqual(result[key].isna().sum(), 33)
        np.testing.assert_allclose(result['macd_hist'].dropna(),
                                   (result['macd_dif'] - result['macd_dea']).dropna())

    def test_rsi_up_down_and_flat(self):
        up = calculate_ta(sample(np.arange(1., 122.)))
        down = calculate_ta(sample(np.arange(122., 1., -1)))
        flat = calculate_ta(sample(np.repeat(10., 121)))
        self.assertEqual(up['rsi14'].isna().sum(), 14)
        self.assertEqual(up['rsi14'].iloc[-1], 100)
        self.assertEqual(down['rsi14'].iloc[-1], 0)
        # 本机TA-Lib 0.8.4对完全平盘返回中性值50，采用实际库约定。
        self.assertEqual(flat['rsi14'].iloc[-1], 50)

    def test_input_unchanged_and_no_future_values(self):
        prices = sample(np.arange(1., 151.) + np.sin(np.arange(150)))
        original = prices.copy(deep=True)
        full = calculate_ta(prices)
        prefix = calculate_ta(prices.iloc[:100])
        pd.testing.assert_frame_equal(prices, original)
        pd.testing.assert_frame_equal(full.iloc[:100], prefix)
        self.assertEqual(list(full.columns[6:]), INDICATORS)

    def test_short_series_preserved(self):
        result = calculate_ta(sample(np.arange(1., 10.)))
        self.assertEqual(len(result), 9)
        self.assertTrue(result[INDICATORS].isna().all().all())


if __name__ == '__main__':
    unittest.main()
