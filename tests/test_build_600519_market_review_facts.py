"""事实摘要离线测试：门槛失败停止、缺失不补值、来源与日期。"""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import build_600519_market_review_facts as review


def inputs():
    features = pd.DataFrame([{'date': '2020-01-02', 'open': 10., 'high': 11.,
        'low': 9., 'close': 10.5, 'volume': 100., 'return_1d': .01}])
    ta = features.copy()
    ta['sma20'] = float('nan')
    frozen = {'response': {'data': features.to_dict('records'), 'provider': '测试来源',
        'api': '测试接口', 'version': '测试版本', 'retrieved_at': '2020-01-03T10:00:00+08:00'}}
    quality = {'responses': {'events': {'data': []}}}
    return features, ta, frozen, quality


class FactsTests(unittest.TestCase):
    def test_missing_and_zero_are_different(self):
        self.assertEqual(review.number(None), '未提供')
        self.assertEqual(review.number(float('nan')), '未提供')
        self.assertEqual(review.number(0), '0')
        self.assertEqual(review.clean(''), '未提供')
        self.assertEqual(review.clean(None), '未提供')

    def test_percentage_is_only_display_conversion(self):
        self.assertEqual(review.number(.01, True), '0.01（1.000000%）')
        self.assertEqual(review.number(None, True), '未提供')

    def test_facts_use_data_date_and_explicit_missing_sources(self):
        text = review.build_facts(*inputs(), {})
        self.assertTrue(text.startswith('# 2020-01-02 600519'))
        self.assertIn('| SMA20 | 未提供 |', text)
        self.assertIn('| DIF | 未提供 |', text)
        self.assertIn('| 新闻、公告及涨跌原因 | 未提供 |', text)
        self.assertIn('data/features/600519_daily_features.csv', text)
        self.assertIn('数据记录1（不含表头）', text)
        self.assertIn('不代表运行日实时行情', text)

    def test_failed_quality_does_not_read_tables_or_write(self):
        with patch.object(review, 'confirm_quality', side_effect=ValueError('未通过')):
            with patch.object(review, 'load_tables') as load:
                with self.assertRaisesRegex(ValueError, '未通过'):
                    review.main()
                load.assert_not_called()

    def test_hash_mismatch_blocks(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'input.txt'
            p.write_text('实际内容', encoding='utf-8')
            with self.assertRaises(ValueError):
                review.verify_report_hashes('特征CSV SHA-256：' + '0' * 64, {'特征CSV': p})
            review.verify_report_hashes('特征CSV SHA-256：' + review.digest(p), {'特征CSV': p})

    def test_existing_output_not_overwritten(self):
        features, ta, frozen, quality = inputs()
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / '2020-01-02-600519-facts.md'
            target.write_text('保留原文', encoding='utf-8')
            with patch.object(review, 'OUTPUT_DIR', Path(d)):
                with patch.object(review, 'confirm_quality', return_value=(None, quality, {})):
                    with patch.object(review, 'load_tables', return_value=(features, ta, frozen)):
                        with contextlib.redirect_stdout(io.StringIO()):
                            self.assertEqual(review.main(), 2)
            self.assertEqual(target.read_text(encoding='utf-8'), '保留原文')

    def test_escape_source_text(self):
        self.assertEqual(review.clean('a|b\nc'), 'a\\|b c')


if __name__ == '__main__':
    unittest.main()
