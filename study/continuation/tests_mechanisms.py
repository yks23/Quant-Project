"""Synthetic checks for matching, missing-label isolation and date-score HAC."""
import itertools
import unittest
import numpy as np
import pandas as pd
from scipy import stats
import statsmodels.api as sm
from continuation.mechanisms import (CONTROLS, STRONG_TERMS, breadth_design,
    fit_date_hac, formed_groups, hac_mean, holm_fixed_family, is_original_ashare,
    loss_features, period_for_label, quantile_groups, sort_events,
    standardized_formed, sufficient_statistics)


class GeometryAndMatchingTests(unittest.TestCase):
    def matching_frame(self):
        return pd.DataFrame({"R5": -np.repeat(np.arange(10, 0, -1), 30) / 100,
                             "C": np.tile(np.arange(30), 10) / 30})

    def test_loss_order_and_zero_loss(self):
        r = np.zeros((5, 3))
        r[0, 0] = r[-1, 1] = -.05
        out = loss_features(r)
        np.testing.assert_allclose(out["C"][:2], [1, 1])
        np.testing.assert_allclose(out["RECENT"][:2], [0, 1])
        np.testing.assert_allclose(out["CW"][:2], [0, 1])
        self.assertTrue(all(np.isnan(v[2]) for v in out.values()))

    def test_concentration_all_permutations(self):
        recencies = []
        for r in itertools.permutations([-.04, -.02, -.01, .01, .005]):
            out = loss_features(np.array(r)[:, None])
            self.assertAlmostEqual(out["C"][0], 4 / 7)
            recencies.append(out["RECENT"][0])
        self.assertGreater(max(recencies) - min(recencies), .5)

    def test_ranking_is_within_return_strata(self):
        frame = self.matching_frame()
        frame["C"] += np.repeat(np.arange(10), 30) * 100
        groups, count = formed_groups(frame, "C", "matched")
        self.assertEqual(count, 10)
        self.assertTrue(groups.groupby(["stratum", "quintile"]).size().eq(6).all())
        np.testing.assert_allclose(groups.groupby("quintile").R5.mean(), -.055)
        naive, _ = formed_groups(frame, "C", "naive")
        difference = naive.loc[naive.quintile.eq(5), "R5"].mean() - naive.loc[naive.quintile.eq(1), "R5"].mean()
        self.assertGreater(difference, .05)

    def test_ties_not_split_by_security_order(self):
        frame = self.matching_frame()
        frame["C"] = .5
        self.assertEqual(quantile_groups(frame.C, 5).nunique(), 1)
        formed, n = formed_groups(frame, "C", "matched")
        self.assertTrue(formed.empty)
        self.assertEqual(n, 0)
        shuffled = frame.sample(frac=1, random_state=12)
        pd.testing.assert_series_equal(quantile_groups(frame.C, 5), quantile_groups(shuffled.C, 5).sort_index())

    def test_threshold_depends_only_on_formation(self):
        frame = self.matching_frame()
        formed, n = formed_groups(frame, "C", "matched")
        y = pd.Series(.01, index=frame.index)
        y.loc[formed.stratum.eq(1)] = np.nan
        rows, spread = sort_events(frame, y, "C", "matched")
        self.assertEqual(n, 10)
        self.assertEqual(spread["formed_strata"], 10)
        self.assertEqual(spread["paired_strata"], 9)
        self.assertEqual(rows[0]["formed_n"], 60)
        self.assertEqual(rows[0]["observed_n"], 54)
        self.assertEqual(rows[0]["missing_n"], 6)

    def test_spread_pairs_same_observed_strata(self):
        frame = self.matching_frame()
        formed, _ = formed_groups(frame, "C", "matched")
        y = formed.stratum.astype(float) + formed.quintile.astype(float) / 10
        y.loc[formed.stratum.eq(1) & formed.quintile.eq(1)] = np.nan
        y.loc[formed.stratum.eq(1) & formed.quintile.eq(5)] = 1000.
        rows, spread = sort_events(frame, y, "C", "matched")
        self.assertEqual(spread["paired_strata"], 9)
        self.assertAlmostEqual(spread["spread"], .4)
        self.assertAlmostEqual(spread["R5_difference"], 0)
        self.assertGreater(abs(rows[4]["mean_return"] - rows[0]["mean_return"] - .4), 1)

    def test_partial_missing_retains_cell_mean(self):
        frame = self.matching_frame()
        formed, _ = formed_groups(frame, "C", "matched")
        y = formed.quintile.astype(float) / 100
        y.iloc[0] = np.nan
        rows, spread, cells = sort_events(frame, y, "C", "matched", return_cells=True)
        self.assertEqual(spread["paired_strata"], 10)
        self.assertAlmostEqual(spread["spread"], .04)
        self.assertEqual(cells.formed_n.sum(), len(frame))
        self.assertEqual(cells.observed_n.sum(), len(frame) - 1)
        self.assertEqual(rows[0]["observed_n"], 59)

    def test_empty_and_cross_period_labels(self):
        frame = pd.DataFrame({"R5": pd.Series(dtype=float), "C": pd.Series(dtype=float)})
        rows, spread = sort_events(frame, pd.Series(dtype=float), "C", "matched")
        self.assertEqual(len(rows), 5)
        self.assertTrue(np.isnan(spread["spread"]))
        self.assertIsNone(period_for_label(pd.Timestamp("2020-12-30"), pd.Timestamp("2021-01-08")))
        self.assertEqual(period_for_label(pd.Timestamp("2022-01-05"), pd.Timestamp("2022-01-14")), "reused_2022_2024")
        self.assertIsNone(period_for_label(pd.Timestamp("2025-01-02"), pd.Timestamp("2025-01-13")))

    def test_original_security_prefixes(self):
        self.assertTrue(is_original_ashare("600000.SH"))
        self.assertTrue(is_original_ashare("301001.SZ"))
        for code in ("302132.SZ", "200001.SZ", "900001.SH", "430001.BJ"):
            self.assertFalse(is_original_ashare(code))


class DateHacTests(unittest.TestCase):
    def test_matches_independent_wls_and_explicit_date_score_sandwich(self):
        rng = np.random.default_rng(728)
        blocks, ys, grams, crosses, counts = [], [], [], [], []
        shocks = rng.normal(size=44)
        shocks[1:] += .6 * shocks[:-1]
        for t in range(44):
            n = 20 + t * 3
            x = np.column_stack([np.ones(n), rng.normal(size=n), np.full(n, rng.normal())])
            y = x @ np.array([.3, -.4, .2]) + shocks[t] + rng.normal(size=n)
            a, b, count = sufficient_statistics(x, y)
            blocks.append(x); ys.append(y); grams.append(a); crosses.append(b); counts.append(count)
        fit = fit_date_hac(grams, crosses, counts)
        weights = np.concatenate([np.full(n, 1 / n) for n in counts])
        xfull, yfull = np.vstack(blocks), np.concatenate(ys)
        independent = sm.WLS(yfull, xfull, weights=weights).fit()
        np.testing.assert_allclose(fit["beta"], independent.params, atol=1e-12)
        scores = np.array([x.T @ (y - x @ independent.params) / len(y) for x, y in zip(blocks, ys)])
        meat = np.zeros((3, 3))
        for left in range(len(blocks)):
            for right in range(len(blocks)):
                lag = abs(left - right)
                if lag <= 2:
                    meat += (1 - lag / 3) * np.outer(scores[left], scores[right])
        inv = np.linalg.inv(xfull.T @ (weights[:, None] * xfull))
        covariance = inv @ meat @ inv * 44 / 43
        np.testing.assert_allclose(fit["covariance"], covariance, atol=1e-12)
        np.testing.assert_allclose(fit["p"], 2 * stats.t.sf(abs(independent.params / np.sqrt(np.diag(covariance))), 43))
        self.assertEqual(fit["n_dates"], 44)
        self.assertEqual(fit["n_obs"], sum(counts))
        np.testing.assert_allclose(fit_date_hac(grams, crosses, np.array(counts) * 10)["se"], fit["se"])
        self.assertGreater(max(abs(sm.OLS(yfull, xfull).fit().params - fit["beta"])), .005)

    def test_breadth_identifies_across_dates(self):
        rng = np.random.default_rng(182)
        grams, crosses, counts = [], [], []
        true = np.array([.01, .02, .03, -.04])
        for t in range(30):
            rev = rng.normal(size=150)
            breadth = .2 + .6 * t / 29
            x = np.column_stack([np.ones(len(rev)), rev, np.full(len(rev), breadth - .5), rev * (breadth - .5)])
            self.assertLess(np.linalg.matrix_rank(x), 4)
            y = x @ true + rng.normal(scale=.001, size=len(rev))
            a, b, n = sufficient_statistics(x, y)
            grams.append(a); crosses.append(b); counts.append(n)
        fit = fit_date_hac(grams, crosses, counts)
        self.assertEqual(fit["rank"], 4)
        np.testing.assert_allclose(fit["beta"], true, atol=.0003)

    def test_pooled_rank_failure(self):
        a, b, n = sufficient_statistics(np.tile([1., 1.], (10, 1)), np.arange(10, dtype=float))
        with self.assertRaisesRegex(ValueError, "rank deficient"):
            fit_date_hac([a] * 30, [b] * 30, [n] * 30)

    def test_standardization_precedes_label_missingness(self):
        rng = np.random.default_rng(481)
        frame = pd.DataFrame(rng.normal(size=(200, len(CONTROLS) + 1)), columns=["R5", *CONTROLS])
        frame.loc[0, "R5"] = 100
        first = breadth_design(frame, .7, -.03, .01)
        observed = first.iloc[1:]
        pd.testing.assert_frame_equal(observed, breadth_design(frame, .7, -.03, .01).iloc[1:])
        self.assertGreater(abs(observed.zREV.mean()), .005)
        self.assertEqual(tuple(first.columns), STRONG_TERMS)
        np.testing.assert_allclose(first.zREV_x_B, first.zREV * .2)
        np.testing.assert_allclose(first.B_centered, .2)
        np.testing.assert_allclose(standardized_formed(frame).std(), 1.)

    def test_no_p_below_twenty_dates(self):
        fit = hac_mean(pd.Series(np.arange(19)))
        self.assertEqual(fit["n_dates"], 19)
        self.assertTrue(np.isnan(fit["p"]))
        self.assertTrue(np.isnan(fit["t"]))
        self.assertTrue(np.isfinite(fit["se"]))

    def test_fixed_holm_family(self):
        np.testing.assert_allclose(holm_fixed_family(pd.Series([.01, .04, .2])), [.03, .08, .2])
        np.testing.assert_allclose(holm_fixed_family(pd.Series([.01, np.nan, .2])), [.03, np.nan, .4], equal_nan=True)


if __name__ == "__main__":
    unittest.main()
