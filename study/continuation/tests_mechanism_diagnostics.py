"""Independent synthetic checks for the explicitly post-result diagnostics."""
import unittest
import numpy as np
import pandas as pd
from continuation.mechanisms import STRONG_TERMS, sufficient_statistics, fit_date_hac
from continuation.mechanism_diagnostics import expand_date_statistics, common_date_sorts, fit_or_record


class DiagnosticTests(unittest.TestCase):
    def test_expanded_gram_matches_row_level_interaction_wls(self):
        rng = np.random.default_rng(324)
        grams, cross, counts, direct_a, direct_b, r5, vol = [], [], [], [], [], [], []
        for t in range(35):
            n = 100 + t
            x = rng.normal(size=(n, len(STRONG_TERMS)))
            x[:, 0] = 1
            r5.append(rng.normal(scale=.03))
            vol.append(rng.uniform(.003, .04))
            x[:, 2] = rng.uniform(-.3, .3)
            x[:, 3] = x[:, 1] * x[:, 2]
            x[:, 9], x[:, 10] = r5[-1], vol[-1]
            extended = np.column_stack([x, x[:, 1] * r5[-1], x[:, 1] * vol[-1]])
            y = extended @ np.linspace(-.03, .03, 13) + rng.normal(scale=.1, size=n)
            a, b, count = sufficient_statistics(x, y)
            da, db, _ = sufficient_statistics(extended, y)
            grams.append(a); cross.append(b); counts.append(count); direct_a.append(da); direct_b.append(db)
        expanded, expanded_cross, transform = expand_date_statistics(grams, cross, r5, vol)
        np.testing.assert_allclose(expanded, direct_a, atol=1e-13)
        np.testing.assert_allclose(expanded_cross, direct_b, atol=1e-13)
        self.assertEqual(transform.shape, (35, 11, 13))
        fitted = fit_date_hac(expanded, expanded_cross, counts)
        direct = fit_date_hac(direct_a, direct_b, counts)
        np.testing.assert_allclose(fitted["beta"], direct["beta"], rtol=1e-10, atol=1e-12)
        np.testing.assert_allclose(fitted["covariance"], direct["covariance"], rtol=1e-10, atol=1e-12)

    def test_common_dates_do_not_mix_sample_changes_with_method_changes(self):
        rows = []
        for method, dates, values in [("matched", [1, 2], [.01, .03]), ("naive", [1, 2, 3], [.02, .04, 9.])]:
            for day, value in zip(dates, values):
                rows.append({"period": "reused_2022_2024", "feature": "C", "method": method,
                             "date": pd.Timestamp(f"2023-01-{day:02d}"), "spread": value,
                             "R5_difference": .1, "observed_R5_difference": .1, "paired_strata": 10})
        result = common_date_sorts(pd.DataFrame(rows))
        result = result[result.period.eq("reused_2022_2024") & result.feature.eq("C")].set_index("method")
        self.assertEqual(result.loc["naive", "original_valid_dates"], 3)
        self.assertTrue(result.n_dates.eq(2).all())
        self.assertAlmostEqual(result.loc["matched", "mean"], .02)
        self.assertAlmostEqual(result.loc["naive", "mean"], .03)

    def test_singular_diagnostic_is_recorded(self):
        x = np.ones((50, 2))
        a, b, n = sufficient_statistics(x, np.arange(50))
        fitted = fit_or_record([a] * 25, [b] * 25, [n] * 25)
        self.assertEqual(fitted["model_status"], "rank_deficient")
        self.assertEqual(fitted["rank"], 1)
        self.assertTrue(np.isnan(fitted["beta"]).all())
        self.assertTrue(np.isnan(fitted["p"]).all())


if __name__ == "__main__":
    unittest.main()
