"""Engine certificate verify: bound trailing promote trail (exact rule).

Plain receipts with no promote trail must verify exactly as before.
After ``certificate_issued``, only:
  - zero events, or
  - exactly ``promote_started``, or
  - exactly ``promote_started`` then ``promote_completed``
are permitted, each bound to run_id / approval / proposal / contract /
before+after digests; ``promote_completed`` must reference its started event,
and ``after_digest`` must equal the certified output digest.
"""

from __future__ import annotations

from typing import Optional, Tuple, get_type_hints

import json
import sys
import typing
import unittest
from pathlib import Path

from tests.helpers import SRC, RunSpecimenTestCase, approve, base_contract, write_contract

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.approve import latest_approval_event  # noqa: E402
from runspecimen.certificate import (  # noqa: E402
    PROMOTE_COMPLETED_EVENT,
    PROMOTE_LEGACY_EVENT,
    PROMOTE_STARTED_EVENT,
    PROMOTED_OUTPUT_RELPATH,
    certificate_path,
    certified_promoted_output_digest,
    load_certificate,
    verify_run_receipt,
)
from runspecimen.contract import load_contract  # noqa: E402
from runspecimen.errors import CertificateError  # noqa: E402
from runspecimen.events import EventLog  # noqa: E402
from runspecimen.paths import run_state_dir  # noqa: E402
from runspecimen.postflight import postflight  # noqa: E402
from runspecimen.preflight import preflight  # noqa: E402
from runspecimen.run import run_contract  # noqa: E402


def _promote_body(
    *,
    campaign_id: str,
    run_id: str,
    approval_event_hash: str,
    contract_hash: str,
    proposal_id: str = "prop-budget-subs-limit",
    proposal_revision: int = 1,
    proposal_seal_sha256: Optional[str] = None,
    before_digest: Optional[str] = None,
    after_digest: Optional[str] = None,
) -> dict:
    return {
        "campaign_id": campaign_id,
        "run_id": run_id,
        "approval_event_hash": approval_event_hash,
        "proposal_id": proposal_id,
        "proposal_revision": proposal_revision,
        "contract_hash": contract_hash.lower(),
        "proposal_seal_sha256": (proposal_seal_sha256 or ("c" * 64)).lower(),
        "before_digest": (before_digest or ("b" * 64)).lower(),
        "after_digest": (after_digest or ("a" * 64)).lower(),
    }


class TestCertificatePromoteTrail(RunSpecimenTestCase):
    def _happy_path(self) -> Path:
        cpath = write_contract(self.ws, "contract.json", base_contract())
        approve(self.ws, cpath)
        preflight(contract_path=cpath, workspace=self.ws)
        run_contract(contract_path=cpath, workspace=self.ws)
        postflight(contract_path=cpath, workspace=self.ws)
        return cpath

    def _certified_digest(self) -> str:
        cert = load_certificate(run_state_dir(self.ws, "camp", "run-a"))
        assert cert is not None
        return cert["output_digests"]["outputs/out.json"]

    def _append_bound_promote(
        self,
        *,
        started_only: bool = False,
        mutate_body: Optional[dict] = None,
        extra_event: Optional[Tuple[str, dict]] = None,
        reorder: bool = False,
        duplicate_started: bool = False,
        legacy: bool = False,
    ) -> None:
        state_dir = run_state_dir(self.ws, "camp", "run-a")
        log = EventLog.for_state_dir(state_dir)
        approval = latest_approval_event(state_dir)
        assert approval is not None
        contract = load_contract(self.ws / "contract.json")
        body = _promote_body(
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
            approval_event_hash=str(approval.event_hash),
            contract_hash=contract.contract_hash,
            after_digest=self._certified_digest(),
        )
        if mutate_body:
            body = {**body, **mutate_body}
        if legacy:
            log.append(PROMOTE_LEGACY_EVENT, dict(body))
            return
        if reorder:
            # Illegal: completed before started.
            log.append(PROMOTE_COMPLETED_EVENT, dict(body))
            log.append(PROMOTE_STARTED_EVENT, dict(body))
            return
        started = log.append(PROMOTE_STARTED_EVENT, dict(body))
        if duplicate_started:
            log.append(PROMOTE_STARTED_EVENT, dict(body))
            return
        if started_only:
            return
        log.append(PROMOTE_COMPLETED_EVENT, dict(body))
        if extra_event is not None:
            etype, ebody = extra_event
            log.append(etype, ebody)
        # Silence unused warning for started when not needed.
        _ = started

    def test_plain_receipt_still_verifies_final_certificate_issued(self) -> None:
        cpath = self._happy_path()
        contract = load_contract(cpath)
        result = verify_run_receipt(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            contract=contract,
            require_live_provenance=True,
        )
        self.assertTrue(result["ok"])
        types = [
            r.type
            for r in EventLog.for_state_dir(
                run_state_dir(self.ws, "camp", "run-a")
            ).read_all()
        ]
        self.assertEqual(types[-1], "certificate_issued")

    def test_promote_started_only_verifies(self) -> None:
        cpath = self._happy_path()
        self._append_bound_promote(started_only=True)
        contract = load_contract(cpath)
        result = verify_run_receipt(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            contract=contract,
            require_live_provenance=True,
        )
        self.assertTrue(result["ok"])

    def test_promote_started_then_completed_verifies(self) -> None:
        cpath = self._happy_path()
        self._append_bound_promote()
        contract = load_contract(cpath)
        result = verify_run_receipt(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            contract=contract,
            require_live_provenance=True,
        )
        self.assertTrue(result["ok"])

    def test_refuse_reordered_trail(self) -> None:
        self._happy_path()
        self._append_bound_promote(reorder=True)
        with self.assertRaises(CertificateError) as ctx:
            verify_run_receipt(workspace=self.ws, campaign_id="camp", run_id="run-a")
        self.assertRegex(str(ctx.exception).lower(), r"promote|trail|begin")

    def test_refuse_duplicate_started(self) -> None:
        self._happy_path()
        self._append_bound_promote(duplicate_started=True)
        with self.assertRaises(CertificateError) as ctx:
            verify_run_receipt(workspace=self.ws, campaign_id="camp", run_id="run-a")
        self.assertRegex(
            str(ctx.exception).lower(),
            r"extra|duplicate|refuse|promote_completed|promote_started",
        )

    def test_refuse_legacy_promote_event(self) -> None:
        self._happy_path()
        self._append_bound_promote(legacy=True)
        with self.assertRaises(CertificateError) as ctx:
            verify_run_receipt(workspace=self.ws, campaign_id="camp", run_id="run-a")
        self.assertIn(PROMOTE_LEGACY_EVENT, str(ctx.exception))

    def test_refuse_foreign_run_id_binding(self) -> None:
        self._happy_path()
        self._append_bound_promote(mutate_body={"run_id": "other-run"})
        with self.assertRaises(CertificateError) as ctx:
            verify_run_receipt(workspace=self.ws, campaign_id="camp", run_id="run-a")
        self.assertIn("run_id", str(ctx.exception).lower())

    def test_refuse_foreign_approval_hash(self) -> None:
        self._happy_path()
        self._append_bound_promote(mutate_body={"approval_event_hash": "0" * 64})
        with self.assertRaises(CertificateError) as ctx:
            verify_run_receipt(workspace=self.ws, campaign_id="camp", run_id="run-a")
        self.assertIn("approval_event_hash", str(ctx.exception).lower())

    def test_refuse_extra_event_after_completed(self) -> None:
        self._happy_path()
        self._append_bound_promote(
            extra_event=("noise", {"x": 1}),
        )
        with self.assertRaises(CertificateError) as ctx:
            verify_run_receipt(workspace=self.ws, campaign_id="camp", run_id="run-a")
        self.assertRegex(str(ctx.exception).lower(), r"extra|duplicate|refuse")

    def test_refuse_mismatched_completed_bindings(self) -> None:
        state_cpath = self._happy_path()
        state_dir = run_state_dir(self.ws, "camp", "run-a")
        log = EventLog.for_state_dir(state_dir)
        approval = latest_approval_event(state_dir)
        assert approval is not None
        contract = load_contract(state_cpath)
        body = _promote_body(
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
            approval_event_hash=str(approval.event_hash),
            contract_hash=contract.contract_hash,
            after_digest=self._certified_digest(),
        )
        log.append(PROMOTE_STARTED_EVENT, dict(body))
        # Tamper a field with no certificate counterpart, so only the
        # started/completed pair comparison can refuse.
        tampered = {**body, "before_digest": "f" * 64}
        log.append(PROMOTE_COMPLETED_EVENT, tampered)
        with self.assertRaises(CertificateError) as ctx:
            verify_run_receipt(workspace=self.ws, campaign_id="camp", run_id="run-a")
        self.assertIn("bindings must match promote_started", str(ctx.exception))

    def _assert_uncertified_digest_refused(self, *, modes: Tuple[bool, ...]) -> None:
        contract = load_contract(self.ws / "contract.json")
        for require_trailing_promote in modes:
            with self.subTest(require_trailing_promote=require_trailing_promote):
                with self.assertRaises(CertificateError) as ctx:
                    verify_run_receipt(
                        workspace=self.ws,
                        campaign_id="camp",
                        run_id="run-a",
                        contract=contract,
                        require_live_provenance=True,
                        require_trailing_promote=require_trailing_promote,
                    )
                self.assertIn(
                    "after_digest does not match the certified output digest",
                    str(ctx.exception),
                )

    def test_refuse_promoted_digest_that_was_not_certified(self) -> None:
        # Run22 P2-1: both events agree with each other but not the certificate.
        self._happy_path()
        self.assertNotEqual(self._certified_digest(), "9" * 64)
        self._append_bound_promote(mutate_body={"after_digest": "9" * 64})
        self._assert_uncertified_digest_refused(modes=(False, True))

    def test_refuse_started_only_digest_that_was_not_certified(self) -> None:
        self._happy_path()
        self._append_bound_promote(
            started_only=True, mutate_body={"after_digest": "9" * 64}
        )
        self._assert_uncertified_digest_refused(modes=(False,))

    def test_certified_promoted_output_digest_never_guesses(self) -> None:
        pinned, other = "1" * 64, "2" * 64
        self.assertEqual(
            certified_promoted_output_digest(
                {"output_digests": {"a.json": other, PROMOTED_OUTPUT_RELPATH: pinned}}
            ),
            pinned,
        )
        self.assertEqual(
            certified_promoted_output_digest({"output_digests": {"a.json": other}}),
            other,
        )
        for cert in (
            None,
            {},
            {"output_digests": None},
            {"output_digests": {}},
            {"output_digests": {"a.json": pinned, "b.json": other}},
            {"output_digests": {PROMOTED_OUTPUT_RELPATH: "abc"}},
            {"output_digests": {PROMOTED_OUTPUT_RELPATH: None, "a.json": other}},
        ):
            with self.subTest(cert=cert), self.assertRaises(CertificateError):
                certified_promoted_output_digest(cert)

    def test_refuse_non_hex_certificate_id(self) -> None:
        # Run22 P3-5: the engine itself never returns a non-hex id.
        self._happy_path()
        state_dir = run_state_dir(self.ws, "camp", "run-a")
        cert = load_certificate(state_dir)
        assert cert is not None
        cert["certificate_id"] = "g" * 64
        certificate_path(state_dir).write_text(json.dumps(cert), encoding="utf-8")
        with self.assertRaises(CertificateError) as ctx:
            verify_run_receipt(workspace=self.ws, campaign_id="camp", run_id="run-a")
        self.assertIn("certificate_id mismatch", str(ctx.exception))

    def test_require_trailing_promote_refuses_plain_receipt(self) -> None:
        cpath = self._happy_path()
        contract = load_contract(cpath)
        # Default mode still accepts plain receipts.
        plain = verify_run_receipt(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            contract=contract,
            require_live_provenance=True,
        )
        self.assertTrue(plain["ok"])
        with self.assertRaises(CertificateError) as ctx:
            verify_run_receipt(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                contract=contract,
                require_live_provenance=True,
                require_trailing_promote=True,
            )
        self.assertRegex(
            str(ctx.exception).lower(),
            r"exact bound trailing promote|promote_started|promote_completed",
        )

    def test_require_trailing_promote_refuses_started_only(self) -> None:
        cpath = self._happy_path()
        self._append_bound_promote(started_only=True)
        contract = load_contract(cpath)
        with self.assertRaises(CertificateError) as ctx:
            verify_run_receipt(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                contract=contract,
                require_trailing_promote=True,
            )
        self.assertRegex(str(ctx.exception).lower(), r"exact bound trailing promote|only")

    def test_require_trailing_promote_accepts_started_then_completed(self) -> None:
        cpath = self._happy_path()
        self._append_bound_promote()
        contract = load_contract(cpath)
        result = verify_run_receipt(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            contract=contract,
            require_live_provenance=True,
            require_trailing_promote=True,
        )
        self.assertTrue(result["ok"])

    def test_require_trailing_promote_refuses_promote_before_certificate(self) -> None:
        # Reviewer probe shape: promote_* appended before postflight leaves an
        # empty trailing trail; require mode must refuse (plain verify still ok).
        cpath = write_contract(self.ws, "contract.json", base_contract())
        approve(self.ws, cpath)
        preflight(contract_path=cpath, workspace=self.ws)
        run_contract(contract_path=cpath, workspace=self.ws)
        state_dir = run_state_dir(self.ws, "camp", "run-a")
        log = EventLog.for_state_dir(state_dir)
        approval = latest_approval_event(state_dir)
        assert approval is not None
        contract = load_contract(cpath)
        body = _promote_body(
            campaign_id=contract.campaign_id,
            run_id=contract.run_id,
            approval_event_hash=str(approval.event_hash),
            contract_hash=contract.contract_hash,
        )
        log.append(PROMOTE_STARTED_EVENT, dict(body))
        log.append(PROMOTE_COMPLETED_EVENT, dict(body))
        postflight(contract_path=cpath, workspace=self.ws)
        plain = verify_run_receipt(
            workspace=self.ws,
            campaign_id="camp",
            run_id="run-a",
            contract=contract,
            require_live_provenance=True,
        )
        self.assertTrue(plain["ok"])
        with self.assertRaises(CertificateError) as ctx:
            verify_run_receipt(
                workspace=self.ws,
                campaign_id="camp",
                run_id="run-a",
                contract=contract,
                require_live_provenance=True,
                require_trailing_promote=True,
            )
        self.assertRegex(
            str(ctx.exception).lower(),
            r"only after certificate_issued|exact bound trailing promote|trailing",
        )


class TestCertificatePromoteTrailPy39TypeHints(unittest.TestCase):
    """PEP 604 unions break ``get_type_hints`` on 3.9; promote trail must use Optional."""

    def test_promote_trail_helpers_get_type_hints(self) -> None:
        import runspecimen.certificate as cert_mod

        hints = typing.get_type_hints(cert_mod.verify_run_receipt)
        self.assertIn("contract", hints)
        # Module-level helpers used by promote trail tests.
        body_hints = get_type_hints(_promote_body)
        self.assertIn("proposal_seal_sha256", body_hints)
        append_hints = get_type_hints(
            TestCertificatePromoteTrail._append_bound_promote
        )
        self.assertIn("mutate_body", append_hints)
        self.assertIn("extra_event", append_hints)


if __name__ == "__main__":
    unittest.main()

from tests.platform_markers import posix_only_module

posix_only_module("process supervision / lifecycle")
