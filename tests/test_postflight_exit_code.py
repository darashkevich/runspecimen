"""Postflight exit_code must be an exact int equal to the contract (P3-5)."""

from __future__ import annotations

import sys
import unittest

from tests.helpers import SRC, RunSpecimenTestCase, approve, base_contract, write_contract

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.approve import load_approval
from runspecimen.contract import load_contract
from runspecimen.paths import run_state_dir
from runspecimen.postflight import evaluate_postflight
from runspecimen.preflight import preflight
from runspecimen.run import run_contract
from runspecimen.state import load_state


class TestPostflightExitCodeExactInt(RunSpecimenTestCase):
    def _completed_run(self):
        cpath = write_contract(self.ws, "contract.json", base_contract())
        approve(self.ws, cpath)
        preflight(contract_path=cpath, workspace=self.ws)
        run_contract(contract_path=cpath, workspace=self.ws)
        contract = load_contract(cpath)
        state_dir = run_state_dir(self.ws, contract.campaign_id, contract.run_id)
        state = load_state(state_dir)
        approval = load_approval(state_dir)
        return contract, state, approval

    def test_false_and_float_exit_code_do_not_match_expected_zero(self) -> None:
        contract, state, approval = self._completed_run()
        self.assertEqual(contract.postflight.exit_code, 0)
        self.assertIs(type(state.get("exit_code")), int)
        self.assertEqual(state.get("exit_code"), 0)

        ok = evaluate_postflight(
            contract=contract,
            workspace=self.ws,
            state=state,
            approval=approval,
        )
        self.assertEqual(ok.failures, [])

        for bad in (False, 0.0):
            with self.subTest(exit_code=bad):
                tampered = dict(state)
                tampered["exit_code"] = bad
                evaluation = evaluate_postflight(
                    contract=contract,
                    workspace=self.ws,
                    state=tampered,
                    approval=approval,
                )
                self.assertTrue(
                    any(item.startswith("exit_code:") for item in evaluation.failures),
                    evaluation.failures,
                )


if __name__ == "__main__":
    unittest.main()
