"""Analytical tests for timing, execution, and the fixed comparison family."""

import unittest

import numpy as np
import pandas as pd

from continuation.grid import (CONFIGURATIONS, PERIODS, apply_primary_holm,
                               decompose_cost_changes, formation_rows, time_components)
from src.backtest import equal_weight, simulate, spread_return
from src.factors import quantiles


class GridTests(unittest.TestCase):
    def test_time_centroid_distinguishes_early_late_and_uniform_loss(self):
        returns = pd.DataFrame({"early": [-.05, 0, 0, 0, 0], "late": [0, 0, 0, 0, -.05],
                                "uniform": [-.01] * 5})
        values = time_components(returns, 5)
        np.testing.assert_allclose(values["C_loss"].iloc[-1], [1, 1, .2], atol=1e-12, rtol=0)
        np.testing.assert_allclose(values["RECENT_loss"].iloc[-1], [0, 1, .5], atol=1e-12, rtol=0)
        np.testing.assert_allclose(values["PATH_TIME"].iloc[-1], [0, 1, .1], atol=1e-12, rtol=0)

    def test_symmetric_gain_sign_and_mixed_path(self):
        returns = pd.DataFrame({"loss": [-.02, .005, -.01, 0, -.025]})
        loss, gain = time_components(returns, 5), time_components(-returns, 5)
        # Loss centroid = (.01*.5 + .025) / .055; concentration=.025/.055.
        expected = (.025 / .055) * (.030 / .055)
        self.assertAlmostEqual(loss["PATH_TIME"].iloc[-1, 0], expected, delta=1e-12)
        self.assertAlmostEqual(gain["PATH_TIME"].iloc[-1, 0], -expected, delta=1e-12)

    def test_flat_and_missing_windows(self):
        returns = pd.DataFrame({"flat": [0.] * 5, "missing": [-.01, -.02, np.nan, -.03, -.02]})
        result = time_components(returns, 5)
        self.assertEqual(result["PATH_TIME"].iloc[-1, 0], 0)
        self.assertTrue(np.isnan(result["RECENT_loss"].iloc[-1, 0]))
        self.assertTrue(np.isnan(result["PATH_TIME"].iloc[-1, 1]))
        self.assertTrue(result["PATH_TIME"].iloc[:4].isna().all().all())

    def test_no_future_signal_or_window_leakage(self):
        rng = np.random.default_rng(91)
        values = pd.DataFrame(rng.normal(0, .02, (60, 4)))
        changed = values.copy()
        changed.iloc[30:] = 100
        for window in (5, 10, 20):
            a, b = time_components(values, window), time_components(changed, window)
            for key in a:
                pd.testing.assert_frame_equal(a[key].iloc[:30], b[key].iloc[:30])

    def test_formation_phase_and_empty_tied_groups(self):
        dates = pd.bdate_range("2015-03-30", periods=30)
        self.assertEqual(formation_rows(dates, 5), [2, 7, 12, 17, 22, 27])
        self.assertEqual(formation_rows(dates, 10), [2, 12, 22])
        ranks = quantiles(pd.DataFrame([[1., 1., 1., 1., 1., np.nan]]))
        self.assertEqual(ranks.iloc[0, :5].nunique(), 1)
        self.assertEqual(equal_weight(ranks.eq(1)).to_numpy().sum(), 0)

    def test_manual_cash_fee_stale_and_blocked_execution(self):
        days = pd.bdate_range("2020-01-01", periods=5)
        opens = pd.DataFrame({"a": [10., 10., 8., 8., 8.]}, index=days)
        closes = pd.DataFrame({"a": [10., 10., np.nan, 8., 8.]}, index=days)
        weights = pd.DataFrame({"a": [1., 0., 0., 0., 0.]}, index=days)
        # Buy at t1; sell at t2 is blocked by a 20% gap and price stays stale.
        result = simulate(opens, closes, weights, [0, 1, 3], days[1], days[-1], cost_bps=10)
        self.assertAlmostEqual(result.nav.iloc[0], 1 / 1.001, delta=1e-12)
        self.assertAlmostEqual(result.fees.iloc[0], .001 / 1.001, delta=1e-12)
        self.assertEqual(result.blocked_sell.iloc[1], 1)
        self.assertAlmostEqual(result.stale_weight.iloc[1], 1., delta=1e-12)
        self.assertAlmostEqual(result.nav.iloc[-1], .8 * .999 / 1.001, delta=1e-12)
        self.assertAlmostEqual(result.cash_weight.iloc[-1], 1., delta=1e-12)

    def test_two_legs_both_pay_costs(self):
        long_net, short_net, short_fee = .019, .008, .002
        result = spread_return(long_net, short_net, short_fee)
        self.assertAlmostEqual(result, .007, delta=1e-12)
        self.assertAlmostEqual(result, (.019 + .001) - (.008 + .002) - .001 - .002, delta=1e-12)

    def test_complete_holm_family_includes_negative_alphas(self):
        self.assertEqual(len(CONFIGURATIONS), 21)
        values = []
        for period in PERIODS:
            for i in range(21):
                values.append({"period": period, "group": "LS", "cost_bps": 10,
                               "model": "Carhart4", "p": .001 * (i + 1), "alpha_annual": -1 if i == 0 else 1})
        result = apply_primary_holm(pd.DataFrame(values))
        self.assertEqual(result.primary_family.sum(), 84)
        self.assertAlmostEqual(result.p_holm_21.iloc[0], .021, delta=1e-12)
        self.assertTrue((result.p_holm_21 >= result.p).all())
        with self.assertRaises(ValueError):
            apply_primary_holm(pd.DataFrame(values[1:]))

    def test_cost_changes_use_actual_costed_holdings(self):
        stats, diagnostics = [], []
        for period in PERIODS:
            for factor in ("PATH", "REV", "PATH_TIME", "EW"):
                groups = ["EW"] if factor == "EW" else ["Q1", "Q2", "Q3", "Q4", "Q5", "LS"]
                for group in groups:
                    for holding, gross, fee in [(5, .12, .15), (10, .10, .08), (20, .07, .03)]:
                        for cost in (0, 10):
                            name = f"{factor}-{group}-{holding}-{cost}"
                            net = gross - fee if cost else gross + .003 * holding
                            stats.append({"portfolio": name, "period": period, "factor": factor, "window": 5,
                                          "rebalance": holding, "group": group, "cost_bps": cost, "annual_mean": net})
                            diagnostics.append({"portfolio": name, "period": period, "gross_actual_annual_mean": gross if cost else net,
                                                "fee_annual": fee if cost else 0})
        result = decompose_cost_changes(pd.DataFrame(stats), pd.DataFrame(diagnostics))
        first = result.iloc[0]
        self.assertAlmostEqual(first.net_change_annual, .05, delta=1e-12)
        self.assertAlmostEqual(first.gross_actual_change_annual, -.02, delta=1e-12)
        self.assertAlmostEqual(first.fee_saving_annual, .07, delta=1e-12)
        self.assertAlmostEqual(first.gross_path_difference_annual, -.015, delta=1e-12)
        self.assertLess(result.residual.abs().max(), 1e-12)


if __name__ == "__main__":
    unittest.main()
