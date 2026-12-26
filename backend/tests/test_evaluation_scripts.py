"""Checks reproducibility and expected M7 comparison boundaries."""

from scripts.evaluate_m7_cases import evaluate


def test_m7_evaluation_script_runs_all_five_cases() -> None:
    results = evaluate()

    assert len(results) == 5
    assert results[0]["before_original_rules"]["payable_amount"] == "21000.00"
    assert results[0]["after_effective_date_rules"]["payable_amount"] == "32000.00"
    assert results[1]["after_effective_date_rules"]["payable_amount"] == "27200.00"
    assert results[3]["after_effective_date_rules"]["applied_copay_percent"] == "30"
    assert (
        results[4]["before_original_rules"]["payable_amount"]
        == results[4]["after_effective_date_rules"]["payable_amount"]
    )
