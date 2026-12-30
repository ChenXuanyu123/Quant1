"""只用合成数据的离线测试；不联网，不覆盖研究文件。"""
import sys
import unittest
from pathlib import Path
from statistics import stdev

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from calculate_600519_features import FEATURES, calculate_features


def sample(closes, highs=None, lows=None, volumes=None):
    return pd.DataFrame({
        'date': pd.bdate_range('2020-01-01', periods=len(closes)).strftime('%Y-%m-%d'),
        'open': closes, 'high': highs if highs is not None else closes,
        'low': lows if lows is not None else closes, 'close': closes,
        'volume': volumes if volumes is not None else [100] * len(closes),
    })


class FeatureTests(unittest.TestCase):
    def test_returns_and_sample_start(self):
        result = calculate_features(sample([100, 120, 90]))
        self.assertTrue(pd.isna(result.loc[0, 'return_1d']))
        self.assertEqual(result.loc[0, 'cumulative_return'], 0)
        self.assertAlmostEqual(result.loc[1, 'return_1d'], 0.2)
        self.assertAlmostEqual(result.loc[2, 'return_1d'], -0.25)
        self.assertAlmostEqual(result.loc[2, 'cumulative_return'], -0.1)

    def test_drawdowns_positive_and_running_maximum(self):
        result = calculate_features(sample([100, 120, 90, 110, 130]))
        self.assertAlmostEqual(result.loc[2, 'drawdown'], 0.25)
        self.assertAlmostEqual(result.loc[3, 'drawdown'], 1 - 110 / 120)
        self.assertEqual(result.loc[4, 'drawdown'], 0)
        self.assertAlmostEqual(result.loc[4, 'max_drawdown'], 0.25)
        self.assertTrue((result['drawdown'] >= 0).all())
        self.assertTrue(result['max_drawdown'].is_monotonic_increasing)

    def test_shift_20_and_60_boundaries(self):
        prices = list(range(100, 165))
        result = calculate_features(sample(prices))
        self.assertEqual(result['return_20d'].isna().sum(), 20)
        self.assertEqual(result['return_60d'].isna().sum(), 60)
        self.assertAlmostEqual(result.loc[20, 'return_20d'], 120 / 100 - 1)
        self.assertAlmostEqual(result.loc[60, 'return_60d'], 160 / 100 - 1)

    def test_sample_standard_deviation_not_annualized(self):
        prices = list(range(100, 122))
        result = calculate_features(sample(prices))
        expected = stdev(prices[i] / prices[i - 1] - 1 for i in range(2, 22))
        self.assertAlmostEqual(result.iloc[-1]['volatility_20d'], expected)
        self.assertEqual(result['volatility_20d'].isna().sum(), 20)

    def test_range_window_includes_today(self):
        closes = [10] * 21
        result = calculate_features(sample(closes, [30] + [12] * 19 + [14],
                                           [1] + [8] * 19 + [7]))
        self.assertAlmostEqual(result.iloc[-1]['amplitude_20d'], 1)
        self.assertAlmostEqual(result.iloc[-1]['range_position_20d'], 3 / 7)
        self.assertEqual(result['amplitude_20d'].isna().sum(), 19)

    def test_volume_reference_excludes_today(self):
        result = calculate_features(sample([10] * 21, volumes=[100] * 20 + [1000]))
        self.assertEqual(result.iloc[-1]['volume_relative_20d'], 10)
        self.assertEqual(result['volume_relative_20d'].isna().sum(), 20)

    def test_flat_range_and_zero_mean_are_missing(self):
        result = calculate_features(sample([10] * 21, volumes=[0] * 20 + [100]))
        self.assertTrue(pd.isna(result.iloc[-1]['range_position_20d']))
        self.assertTrue(pd.isna(result.iloc[-1]['volume_relative_20d']))
        self.assertEqual(result.iloc[-1]['amplitude_20d'], 0)
        self.assertEqual(result.iloc[-1]['volatility_20d'], 0)

    def test_no_future_information_or_input_mutation(self):
        prices = sample(list(range(100, 170)))
        original = prices.copy(deep=True)
        complete = calculate_features(prices)
        prefix = calculate_features(prices.iloc[:40])
        pd.testing.assert_frame_equal(complete.iloc[:40], prefix)
        pd.testing.assert_frame_equal(prices, original)
        self.assertEqual(list(complete.columns)[6:], FEATURES)


if __name__ == '__main__':
    unittest.main()
