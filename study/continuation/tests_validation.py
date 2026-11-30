"""Regression guards for fail-closed evidence validation."""
import tempfile
from pathlib import Path
import unittest

import numpy as np
import pandas as pd
from scipy import stats

from continuation.verify import close, mean_hac, table


class ValidationTests(unittest.TestCase):
    def test_empty_evidence_cannot_pass_finite_or_all_checks(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"empty.csv"
            pd.DataFrame(columns=["date","value"]).to_csv(path,index=False)
            with self.assertRaisesRegex(ValueError,"Empty evidence"):
                table(path,["date","value"],["date"])

    def test_duplicate_evidence_keys_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"duplicates.csv"
            pd.DataFrame({"date":["2022-01-04","2022-01-04"],"value":[.01,.02]}).to_csv(path,index=False)
            with self.assertRaisesRegex(ValueError,"Duplicate evidence"):
                table(path,["date","value"],["date"])

    def test_missing_expected_evidence_column_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"missing.csv"
            pd.DataFrame({"date":["2022-01-04"]}).to_csv(path,index=False)
            with self.assertRaisesRegex(ValueError,"Missing columns"):
                table(path,["date","value"],["date"])

    def test_finite_but_corrupted_return_or_missing_value_is_rejected(self):
        with self.assertRaisesRegex(ValueError,"Numerical mismatch"):
            close(np.array([.01,.03]),np.array([.01,.02]),"corrupted finite return")
        with self.assertRaisesRegex(ValueError,"Numerical mismatch"):
            close(np.array([.01,np.nan]),np.array([.01,.02]),"one-sided missing value")

    def test_date_hac_zero_lags_agrees_with_sample_mean_t_test(self):
        values=np.array([.002,.005,-.004,.008,-.001]*8)
        result=mean_hac(values,0,t_reference=True)
        expected_se=values.std(ddof=1)/np.sqrt(len(values))
        self.assertAlmostEqual(result["se"],expected_se,places=14)
        self.assertAlmostEqual(result["t"],values.mean()/expected_se,places=14)
        self.assertAlmostEqual(result["p"],stats.ttest_1samp(values,0).pvalue,places=14)

    def test_sparse_date_sample_has_no_significance(self):
        result=mean_hac(np.arange(10)/1000,2,t_reference=True)
        self.assertTrue(np.isnan(result["p"]))
        self.assertTrue(np.isnan(result["t"]))
        self.assertEqual(result["n_dates"],10)


if __name__=="__main__":
    unittest.main()
