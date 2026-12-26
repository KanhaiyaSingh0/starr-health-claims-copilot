"""Effective-date selection for the M7 rules change."""

from datetime import date

from backend.app.modules.adjudication.models import RuleVersion

M7_EFFECTIVE_DATE = date(2027, 1, 1)


def select_rule_version(admission_date: date) -> RuleVersion:
    """Select the rules version from the admission date, never the processing date."""
    if admission_date < M7_EFFECTIVE_DATE:
        return RuleVersion.LEGACY
    return RuleVersion.M7_2027
