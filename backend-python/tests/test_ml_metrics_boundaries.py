"""Missing predictions, ties and calibration bucket boundaries in research reports."""

import numpy as np
import pytest

from app.ml.metrics import brier, reliability, roc_auc, top_fraction_precision


@pytest.mark.parametrize("metric", [roc_auc, brier, top_fraction_precision])
def test_all_missing_predictions_are_unknown_instead_of_zero(metric):
    assert np.isnan(metric(np.array([0, 1]), np.array([np.nan, np.inf])))


@pytest.mark.parametrize("metric", [roc_auc, brier, top_fraction_precision])
def test_nonfinite_labels_and_scores_are_removed_as_pairs(metric):
    actual = metric(np.array([0, np.nan, 1, 0]), np.array([0.1, 0.99, 0.9, np.inf]))
    expected = metric(np.array([0, 1]), np.array([0.1, 0.9]))
    assert actual == pytest.approx(expected)


def test_top_fraction_ties_keep_original_order():
    assert top_fraction_precision(np.array([1, 0, 0, 1]), np.ones(4), 0.5) == 0.5


def test_tiny_top_fraction_still_evaluates_the_best_prediction():
    assert top_fraction_precision(np.array([0, 1]), np.array([0.1, 0.9]), 0.001) == 1


def test_calibration_bucket_edges_count_every_prediction_once():
    rows = reliability(np.array([0, 1, 0, 1, 1]), np.array([0, 0.25, 0.5, 0.75, 1]), bins=4)
    assert rows == [
        (0.0, 0.25, 1, 0.0, 0.0),
        (0.25, 0.5, 1, 0.25, 1.0),
        (0.5, 0.75, 1, 0.5, 0.0),
        (0.75, 1.0, 2, 0.875, 1.0),
    ]


def test_calibration_with_no_valid_rows_has_no_buckets():
    assert reliability(np.array([1, np.nan]), np.array([np.nan, 0.5])) == []
