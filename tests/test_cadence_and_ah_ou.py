import os
import unittest
from unittest.mock import patch
import jc_polymarket_monitor as m


class AutoRunCooldownTests(unittest.TestCase):
    @patch.dict(os.environ, {"BF45_TRIGGER": "push"}, clear=True)
    def test_push_within_default_45m_is_skipped(self):
        skip, reason = m._auto_run_cooldown_skip({"_last_auto_run_ts": 10000.0}, now_ts=10000.0 + 20 * 60)
        self.assertTrue(skip)
        self.assertIn("20.0 分钟", reason)
        self.assertIn("45 分钟", reason)

    @patch.dict(os.environ, {"BF45_TRIGGER": "push"}, clear=True)
    def test_push_after_default_45m_is_allowed(self):
        skip, _ = m._auto_run_cooldown_skip({"_last_auto_run_ts": 10000.0}, now_ts=10000.0 + 46 * 60)
        self.assertFalse(skip)

    @patch.dict(os.environ, {"BF45_TRIGGER": "workflow_dispatch"}, clear=True)
    def test_manual_dispatch_never_skipped(self):
        skip, _ = m._auto_run_cooldown_skip({"_last_auto_run_ts": 10000.0}, now_ts=10000.0 + 60)
        self.assertFalse(skip)

    @patch.dict(os.environ, {"BF45_TRIGGER": "push", "AUTO_RUN_MIN_INTERVAL_MIN": "0"}, clear=True)
    def test_zero_disables_cooldown(self):
        skip, _ = m._auto_run_cooldown_skip({"_last_auto_run_ts": 10000.0}, now_ts=10000.0 + 60)
        self.assertFalse(skip)

    @patch.dict(os.environ, {"BF45_TRIGGER": "push", "AUTO_RUN_MIN_INTERVAL_MIN": "60"}, clear=True)
    def test_custom_interval_respected(self):
        skip, reason = m._auto_run_cooldown_skip({"_last_auto_run_ts": 10000.0}, now_ts=10000.0 + 50 * 60)
        self.assertTrue(skip)
        self.assertIn("60 分钟", reason)


class AhOuCrossSignalTests(unittest.TestCase):
    def test_deep_ah_low_ou_quadrant_and_divergence(self):
        jc = {"asian": "-1.25", "asian_lean": "主升盘"}
        quant = {"goals": {"expected_total": 2.15, "lambda_home": 1.55, "lambda_away": 0.60,
                           "btts_prob": 0.34, "over_under": {"total_line": 2.25}}}
        sig = m.build_ah_ou_cross_signal(jc, quant)
        self.assertEqual(sig["quadrant"], "强队深让×低总进球")
        self.assertEqual(sig["ah_line"], -1.25)
        self.assertEqual(sig["expected_total"], 2.15)
        self.assertTrue(any("深让低总进球背离" in d for d in sig.get("divergence", [])))

    def test_shallow_ah_high_ou_quadrant(self):
        jc = {"asian": "-0.25"}
        quant = {"goals": {"expected_total": 3.05, "lambda_home": 1.65, "lambda_away": 1.40,
                           "btts_prob": 0.64, "over_under": {"total_line": 2.75}}}
        sig = m.build_ah_ou_cross_signal(jc, quant)
        self.assertEqual(sig["quadrant"], "平手浅让×高总进球")
        self.assertTrue(any("开放对攻" in d for d in sig.get("divergence", [])))

    def test_deep_ah_high_ou_quadrant(self):
        jc = {"asian": "主让1.5"}
        quant = {"goals": {"expected_total": 3.20, "over_under": {"total_line": 3.0}}}
        sig = m.build_ah_ou_cross_signal(jc, quant)
        self.assertEqual(sig["quadrant"], "强队深让×高总进球")
        self.assertEqual(sig["ah_line"], -1.5)

    def test_level_ah_low_ou_quadrant(self):
        jc = {"asian": "平手"}
        quant = {"goals": {"expected_total": 2.10, "over_under": {"total_line": 2.25}}}
        sig = m.build_ah_ou_cross_signal(jc, quant)
        self.assertEqual(sig["quadrant"], "平手浅让×低总进球")
        self.assertEqual(sig["ah_line"], 0.0)

    def test_empty_returns_none(self):
        self.assertIsNone(m.build_ah_ou_cross_signal({}))

    def test_trade_rule_includes_causal_boundary(self):
        self.assertIn("价格重定价", m.TRADE_RULE)
        self.assertIn("ah_ou_cross", m.TRADE_RULE)
