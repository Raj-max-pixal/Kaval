"""Every analysis threshold, in one place.

These match `definitions` in evidence_demo/answer_key.json; test_analysis.py fails
if they drift apart. Tools report the values they used under `parameters`.
"""

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Rules:
    night_start_hour: int = 2               # 02:00:00 is included
    night_end_hour: int = 4                 # 04:00:00 is not
    call_window_minutes: int = 15           # call start to transaction, either side
    rapid_window_minutes: int = 30
    rapid_min_credit: int = 10_000
    rapid_min_share: Decimal = Decimal("0.80")
    round_unit: int = 5_000

    # Not covered by the answer key: a day is a spike when its voice calls are at
    # least the daily average + 2 standard deviations, and at least 10.
    spike_deviations: int = 2
    spike_min_calls: int = 10

    # A rough order of trust shown to the officer, not a measured probability.
    confidence_caf_kyc: Decimal = Decimal("0.90")
    confidence_upi_match: Decimal = Decimal("0.70")
    confidence_io_confirmed: Decimal = Decimal("1.00")

    dns_port: int = 53
    max_cited_rows: int = 200               # listed per file; row_count is always exact
    max_items: int = 1_000                  # listed per result; counts are always exact
    max_graph_entities: int = 200           # strongest first; more cannot be read on a screen


RULES = Rules()

NOTICE = {
    "code": "INDICATOR_TO_VERIFY",
    "en": "Indicators to verify from the case records. Not a conclusion of guilt.",
    "ta": "வழக்குப் பதிவுகளிலிருந்து சரிபார்க்க வேண்டிய குறிப்புகள் மட்டுமே. குற்றத்தின் முடிவு அல்ல.",
}
