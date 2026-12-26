"""Policy §3 waiting period checks."""

import calendar
from dataclasses import dataclass
from datetime import date, timedelta

from backend.app.modules.adjudication.policy_rules import SPECIFIC_WAITING_DIAGNOSES

INITIAL_WAITING_DAYS = 30


@dataclass(frozen=True)
class WaitingPeriodResult:
    excluded: bool
    rule: str | None
    clause_reference: str | None
    explanation: str | None


def add_months(start: date, months: int) -> date:
    month_index = start.month - 1 + months
    year = start.year + month_index // 12
    month = month_index % 12 + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def check_waiting_periods(
    *,
    policy_start_date: date,
    specific_coverage_start_date: date | None = None,
    admission_date: date,
    illness_onset_date: date | None,
    is_accident: bool,
    diagnosis: str,
) -> WaitingPeriodResult:
    if not is_accident:
        if illness_onset_date is None:
            raise ValueError("Illness onset date is required for a non-accident claim")
        initial_wait_end = policy_start_date + timedelta(days=INITIAL_WAITING_DAYS)
        if illness_onset_date < initial_wait_end:
            return WaitingPeriodResult(
                excluded=True,
                rule="initial_30_day_waiting_period",
                clause_reference="§3.1",
                explanation=(
                    "Illness onset falls within the first 30 days from policy start; "
                    "accident exception does not apply."
                ),
            )

    normalized_diagnosis = diagnosis.casefold()
    matched_condition = next(
        (
            condition
            for condition in SPECIFIC_WAITING_DIAGNOSES
            if condition in normalized_diagnosis
        ),
        None,
    )
    if matched_condition is not None:
        completion_date = add_months(
            specific_coverage_start_date or policy_start_date, 24
        )
        if admission_date < completion_date:
            return WaitingPeriodResult(
                excluded=True,
                rule="specific_24_month_waiting_period",
                clause_reference="§3.2",
                explanation=(
                    f"Treatment for {matched_condition} began before 24 months of "
                    "continuous coverage had elapsed."
                ),
            )

    return WaitingPeriodResult(
        excluded=False,
        rule=None,
        clause_reference=None,
        explanation=None,
    )
