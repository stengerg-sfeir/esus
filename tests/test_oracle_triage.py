"""Oracle triage separates case assumptions from generated behavior."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kernel.oracle import triage  # noqa: E402


class RepeatTransitionTests(unittest.TestCase):
    def test_an_unstated_already_state_guard_is_under_specified(self):
        kind = triage.classify(
            "failed",
            "raised ParcelStatusTransitionError: Parcel with tracking code "
            "TRK123 is already received; expected None",
            "Provide commands to receive a parcel, move it to transit, mark "
            "it delivered, and list parcels by status.")
        self.assertEqual(kind, "under_specified")

    def test_a_missing_literal_parent_key_is_under_specified(self):
        kind = triage.classify(
            "failed",
            "raised KeyError: \"ExperimentAllocation.batch_id='BATCH-789' "
            "references missing ReagentBatch.id\"; expected None",
            "ExperimentAllocation: id, batch_id, researcher_email, "
            "vials_allocated, status")
        self.assertEqual(kind, "under_specified")

    def test_a_prompt_that_states_already_is_an_error_keeps_the_finding(self):
        kind = triage.classify(
            "failed",
            "raised AlreadyReturnedLoanError: already returned; expected None",
            "Returning an already returned loan raises AlreadyReturnedLoanError.")
        self.assertEqual(kind, "behavior: wrong error")


if __name__ == "__main__":
    unittest.main()
