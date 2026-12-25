"""OW-M1-03 immutable snapshot ingestion (no model calls)."""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import unittest
import unicodedata
from pathlib import Path
from typing import Optional
from unittest import mock

from tests.helpers import ROOT, SRC

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from runspecimen.coverage_status import (  # noqa: E402
    DOCKER_PROOFS_OUTSTANDING_DETAIL,
    MODE_PROTECTED,
    STATUS_UNSUPPORTED,
    evaluate_coverage_status,
)
from runspecimen.onlywhen_schemas import (  # noqa: E402
    OnlyWhenSchemaError,
    parse_proposal,
    validate_onlywhen_relpath,
)
import runspecimen.onlywhen_snapshots as onlywhen_snapshots  # noqa: E402
from runspecimen.onlywhen_snapshots import (  # noqa: E402
    DEFAULT_PER_FILE_BYTE_LIMIT,
    MANIFEST_FILENAME,
    OnlyWhenSnapshotError,
    SnapshotFileSelection,
    assert_proposal_target_path_safe,
    ingest_selected_snapshots,
    list_granted_origins,
    read_workspace_relpath_bytes,
    session_snapshot_root,
)

FIXTURES = ROOT / "docs" / "onlywhen" / "fixtures"
NOVEMBER = FIXTURES / "statements" / "november-charges.csv"
MONTHLY = FIXTURES / "statements" / "monthly-totals.csv"


class OnlyWhenSnapshotIngestTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.ws = Path(self._tmpdir.name)
        statements = self.ws / "fixtures" / "statements"
        statements.mkdir(parents=True)
        self.nov = statements / "november-charges.csv"
        self.monthly = statements / "monthly-totals.csv"
        self.nov.write_bytes(NOVEMBER.read_bytes())
        self.monthly.write_bytes(MONTHLY.read_bytes())
        self.nov_before = self.nov.read_bytes()
        self.monthly_before = self.monthly.read_bytes()

    def test_ingest_copies_hashes_and_leaves_source_unchanged(self) -> None:
        result = ingest_selected_snapshots(
            self.ws,
            "sess-nov-2026-demo",
            [
                SnapshotFileSelection(
                    "stmt-november-charges",
                    "fixtures/statements/november-charges.csv",
                ),
            ],
        )
        self.assertEqual(result.session_id, "sess-nov-2026-demo")
        self.assertEqual(len(result.entries), 1)
        entry = result.entries[0]
        expected_hash = hashlib.sha256(self.nov_before).hexdigest()
        self.assertEqual(entry.snapshot_sha256, expected_hash)
        self.assertEqual(entry.byte_size, len(self.nov_before))
        store_path = self.ws / entry.store_relpath
        self.assertTrue(store_path.is_file())
        self.assertFalse(store_path.is_symlink())
        self.assertEqual(store_path.read_bytes(), self.nov_before)
        # Source unchanged after import.
        self.assertEqual(self.nov.read_bytes(), self.nov_before)
        self.assertEqual(os.lstat(self.nov).st_nlink, 1)
        # Copy is a distinct inode.
        self.assertNotEqual(
            os.lstat(self.nov).st_ino,
            os.lstat(store_path).st_ino,
        )
        self.assertEqual(result.grants[0].snapshot_sha256, expected_hash)
        manifest = session_snapshot_root(self.ws, "sess-nov-2026-demo") / MANIFEST_FILENAME
        self.assertTrue(manifest.is_file())

    def test_grant_lists_only_selected_paths(self) -> None:
        result = ingest_selected_snapshots(
            self.ws,
            "sess-select-one",
            [
                {
                    "resource_id": "stmt-november-charges",
                    "source_relpath": "fixtures/statements/november-charges.csv",
                },
            ],
        )
        origins = list_granted_origins(result)
        self.assertEqual(origins, ("fixtures/statements/november-charges.csv",))
        self.assertNotIn("fixtures/statements/monthly-totals.csv", origins)
        # Sibling file still present and untouched, but not granted.
        self.assertEqual(self.monthly.read_bytes(), self.monthly_before)
        self.assertEqual(self.nov.read_bytes(), self.nov_before)

    def test_multiple_selections_grant_only_those_origins(self) -> None:
        result = ingest_selected_snapshots(
            self.ws,
            "sess-both",
            [
                SnapshotFileSelection(
                    "stmt-november-charges",
                    "fixtures/statements/november-charges.csv",
                ),
                SnapshotFileSelection(
                    "stmt-monthly-totals",
                    "fixtures/statements/monthly-totals.csv",
                ),
            ],
        )
        self.assertEqual(
            set(list_granted_origins(result)),
            {
                "fixtures/statements/november-charges.csv",
                "fixtures/statements/monthly-totals.csv",
            },
        )
        self.assertEqual(len(result.grants), 2)

    def test_symlink_source_fails_closed(self) -> None:
        link = self.ws / "fixtures" / "statements" / "nov-link.csv"
        link.symlink_to(self.nov.name)
        with self.assertRaises(OnlyWhenSnapshotError) as ctx:
            ingest_selected_snapshots(
                self.ws,
                "sess-symlink",
                [
                    SnapshotFileSelection(
                        "stmt-nov-link",
                        "fixtures/statements/nov-link.csv",
                    ),
                ],
            )
        self.assertIn("symlink", str(ctx.exception).lower())
        self.assertEqual(self.nov.read_bytes(), self.nov_before)

    def test_symlink_escape_outside_workspace_fails_closed(self) -> None:
        outside = Path(self._tmpdir.name + "-outside")
        outside.mkdir()
        secret = outside / "secret.csv"
        secret.write_text("secret,1\n", encoding="utf-8")

        def _cleanup_outside() -> None:
            secret.unlink(missing_ok=True)
            try:
                outside.rmdir()
            except OSError:
                pass

        self.addCleanup(_cleanup_outside)
        link = self.ws / "fixtures" / "statements" / "escape.csv"
        link.symlink_to(secret)
        with self.assertRaises(OnlyWhenSnapshotError):
            ingest_selected_snapshots(
                self.ws,
                "sess-escape-link",
                [
                    SnapshotFileSelection(
                        "stmt-escape",
                        "fixtures/statements/escape.csv",
                    ),
                ],
            )
        self.assertEqual(secret.read_text(encoding="utf-8"), "secret,1\n")

    def test_path_traversal_selection_fails_closed(self) -> None:
        for bad in (
            "../november-charges.csv",
            "fixtures/../fixtures/statements/november-charges.csv",
            "/etc/passwd",
            "fixtures//statements/november-charges.csv",
            "fixtures/./statements/november-charges.csv",
            "fixtures\\statements\\november-charges.csv",
            " november-charges.csv",
        ):
            with self.subTest(path=bad):
                with self.assertRaises(OnlyWhenSnapshotError):
                    ingest_selected_snapshots(
                        self.ws,
                        "sess-traversal",
                        [
                            SnapshotFileSelection("stmt-bad", bad),
                        ],
                    )

    def test_hardlink_source_fails_closed(self) -> None:
        alias = self.ws / "fixtures" / "statements" / "nov-hardlink.csv"
        try:
            os.link(self.nov, alias)
        except OSError as exc:
            self.skipTest(f"hardlink not supported: {exc}")
        self.assertGreater(os.lstat(self.nov).st_nlink, 1)
        with self.assertRaises(OnlyWhenSnapshotError) as ctx:
            ingest_selected_snapshots(
                self.ws,
                "sess-hardlink",
                [
                    SnapshotFileSelection(
                        "stmt-nov-hardlink",
                        "fixtures/statements/nov-hardlink.csv",
                    ),
                ],
            )
        self.assertIn("hardlink", str(ctx.exception).lower())

    def test_fifo_fails_closed(self) -> None:
        fifo = self.ws / "fixtures" / "statements" / "nov.fifo"
        try:
            os.mkfifo(fifo)
        except OSError as exc:
            self.skipTest(f"mkfifo not supported: {exc}")
        with self.assertRaises(OnlyWhenSnapshotError) as ctx:
            ingest_selected_snapshots(
                self.ws,
                "sess-fifo",
                [SnapshotFileSelection("stmt-fifo", "fixtures/statements/nov.fifo")],
            )
        self.assertIn("fifo", str(ctx.exception).lower())

    def test_directory_fails_closed(self) -> None:
        with self.assertRaises(OnlyWhenSnapshotError) as ctx:
            ingest_selected_snapshots(
                self.ws,
                "sess-dir",
                [
                    SnapshotFileSelection(
                        "stmt-dir",
                        "fixtures/statements",
                    ),
                ],
            )
        self.assertIn("directory", str(ctx.exception).lower())

    def test_per_file_byte_limit_fails_closed(self) -> None:
        with self.assertRaises(OnlyWhenSnapshotError) as ctx:
            ingest_selected_snapshots(
                self.ws,
                "sess-tiny-limit",
                [
                    SnapshotFileSelection(
                        "stmt-november-charges",
                        "fixtures/statements/november-charges.csv",
                    ),
                ],
                byte_limit_per_file=8,
                total_byte_limit=8,
            )
        self.assertIn("byte_limit", str(ctx.exception).lower())
        self.assertEqual(self.nov.read_bytes(), self.nov_before)

    def test_total_byte_limit_fails_closed(self) -> None:
        size = len(self.nov_before)
        with self.assertRaises(OnlyWhenSnapshotError) as ctx:
            ingest_selected_snapshots(
                self.ws,
                "sess-total-limit",
                [
                    SnapshotFileSelection(
                        "stmt-november-charges",
                        "fixtures/statements/november-charges.csv",
                    ),
                    SnapshotFileSelection(
                        "stmt-monthly-totals",
                        "fixtures/statements/monthly-totals.csv",
                    ),
                ],
                byte_limit_per_file=size + 100,
                total_byte_limit=size + 1,
            )
        self.assertIn("total_byte_limit", str(ctx.exception).lower())

    def test_duplicate_resource_or_origin_fails_closed(self) -> None:
        with self.assertRaises(OnlyWhenSnapshotError):
            ingest_selected_snapshots(
                self.ws,
                "sess-dup",
                [
                    SnapshotFileSelection(
                        "stmt-november-charges",
                        "fixtures/statements/november-charges.csv",
                    ),
                    SnapshotFileSelection(
                        "stmt-november-charges",
                        "fixtures/statements/monthly-totals.csv",
                    ),
                ],
            )
        with self.assertRaises(OnlyWhenSnapshotError):
            ingest_selected_snapshots(
                self.ws,
                "sess-dup-origin",
                [
                    SnapshotFileSelection(
                        "stmt-a",
                        "fixtures/statements/november-charges.csv",
                    ),
                    SnapshotFileSelection(
                        "stmt-b",
                        "fixtures/statements/november-charges.csv",
                    ),
                ],
            )

    def test_empty_selections_fail_closed(self) -> None:
        with self.assertRaises(OnlyWhenSnapshotError):
            ingest_selected_snapshots(self.ws, "sess-empty", [])

    def test_proposal_target_path_string_rules(self) -> None:
        self.assertEqual(validate_onlywhen_relpath("budget.json"), "budget.json")
        for bad in (
            "../budget.json",
            "/tmp/budget.json",
            "foo/../budget.json",
            "foo/./budget.json",
            "C:/budget.json",
            "foo\\budget.json",
            " budget.json",
            "budget.json ",
            "",
        ):
            with self.subTest(path=bad):
                with self.assertRaises(OnlyWhenSchemaError):
                    validate_onlywhen_relpath(bad, label="target.path")

    def test_parse_proposal_rejects_traversal_target_path(self) -> None:
        raw = {
            "schema_kind": "onlywhen.proposal",
            "schema_version": 1,
            "proposal_id": "prop-budget-subs-limit",
            "revision": 1,
            "session_id": "sess-nov-2026-demo",
            "agent": {"identity": "onlywhen.sample-agent", "version": "0.1.0-sample"},
            "operation": "budget_limit_patch",
            "target": {
                "path": "../secrets/budget.json",
                "sha256": "b" * 64,
            },
            "canonical_arguments": {"limit_eur_after": "40.00"},
            "preconditions": ["session_mode_allows_propose"],
            "input_hashes": {},
            "evidence_hashes": {},
            "expected_effects": ["update_subscriptions_limit"],
            "expires_at_unix": 1764886400,
            "idempotency_key": "idem-budget-subs-limit-r1",
            "contract_version": 1,
        }
        with self.assertRaises(OnlyWhenSchemaError) as ctx:
            parse_proposal(raw)
        self.assertIn("target.path", str(ctx.exception))

    def test_assert_proposal_target_path_safe_symlink_fails(self) -> None:
        target = self.ws / "budget.json"
        target.write_text('{"limit": 35}\n', encoding="utf-8")
        link = self.ws / "budget-link.json"
        link.symlink_to("budget.json")
        with self.assertRaises(OnlyWhenSnapshotError):
            assert_proposal_target_path_safe(self.ws, "budget-link.json")
        # Existing regular file is accepted.
        resolved = assert_proposal_target_path_safe(self.ws, "budget.json")
        self.assertTrue(resolved.is_file())
        self.assertFalse(resolved.is_symlink())

    def test_assert_proposal_target_path_safe_hardlink_fails(self) -> None:
        target = self.ws / "budget.json"
        target.write_text('{"limit": 35}\n', encoding="utf-8")
        alias = self.ws / "budget-alias.json"
        try:
            os.link(target, alias)
        except OSError as exc:
            self.skipTest(f"hardlink not supported: {exc}")
        with self.assertRaises(OnlyWhenSnapshotError) as ctx:
            assert_proposal_target_path_safe(self.ws, "budget-alias.json")
        self.assertIn("hardlink", str(ctx.exception).lower())

    def test_default_limits_are_positive(self) -> None:
        self.assertGreaterEqual(DEFAULT_PER_FILE_BYTE_LIMIT, 1)

    def test_read_workspace_relpath_bytes_avoids_leaf_resolve_filenotfound(self) -> None:
        """P2: no ensure_within leaf resolve; FileNotFoundError → module error."""
        # Happy path still reads bytes.
        data = read_workspace_relpath_bytes(
            self.ws, "fixtures/statements/november-charges.csv"
        )
        self.assertEqual(data, self.nov_before)

        # Even if ensure_within would raise FileNotFoundError on a racey resolve,
        # read_workspace_relpath_bytes must not call it (non-resolving join).
        def boom(*_a, **_k):
            raise FileNotFoundError("simulated resolve race")

        with mock.patch(
            "runspecimen.onlywhen_snapshots.ensure_within", side_effect=boom
        ):
            data2 = read_workspace_relpath_bytes(
                self.ws, "fixtures/statements/november-charges.csv"
            )
        self.assertEqual(data2, self.nov_before)

        # A FileNotFoundError from the dirfd open path converts to module error.
        with mock.patch.object(
            onlywhen_snapshots,
            "_open_source_fd",
            side_effect=FileNotFoundError("leaf vanished"),
        ):
            with self.assertRaises(OnlyWhenSnapshotError) as ctx:
                read_workspace_relpath_bytes(
                    self.ws, "fixtures/statements/november-charges.csv"
                )
        self.assertNotIsInstance(ctx.exception, FileNotFoundError)
        self.assertIn("fail closed", str(ctx.exception).lower())

        # Missing leaf without mocks also refuses as OnlyWhenSnapshotError.
        with self.assertRaises(OnlyWhenSnapshotError):
            read_workspace_relpath_bytes(
                self.ws, "fixtures/statements/missing-leaf.csv"
            )

    def test_ingest_does_not_weaken_protected_mode_refusal(self) -> None:
        status = evaluate_coverage_status(
            data_scope=STATUS_UNSUPPORTED,
            runtime_isolation=STATUS_UNSUPPORTED,
            tool_routing=STATUS_UNSUPPORTED,
            egress_policy=STATUS_UNSUPPORTED,
            approval_channel=STATUS_UNSUPPORTED,
            details={"runtime_isolation": DOCKER_PROOFS_OUTSTANDING_DETAIL},
        )
        self.assertFalse(status.protected_session_badge)
        self.assertNotEqual(status.mode, MODE_PROTECTED)
        ingest_selected_snapshots(
            self.ws,
            "sess-coverage",
            [
                SnapshotFileSelection(
                    "stmt-november-charges",
                    "fixtures/statements/november-charges.csv",
                ),
            ],
        )
        status_after = evaluate_coverage_status(
            data_scope=STATUS_UNSUPPORTED,
            runtime_isolation=STATUS_UNSUPPORTED,
            tool_routing=STATUS_UNSUPPORTED,
            egress_policy=STATUS_UNSUPPORTED,
            approval_channel=STATUS_UNSUPPORTED,
            details={"runtime_isolation": DOCKER_PROOFS_OUTSTANDING_DETAIL},
        )
        self.assertFalse(status_after.protected_session_badge)

    def test_static_intermediate_dir_symlink_fails_closed(self) -> None:
        """A symlink as a non-leaf path component must refuse (dirfd walk)."""
        real_dir = self.ws / "fixtures" / "statements"
        link_dir = self.ws / "fixtures" / "via-link"
        link_dir.symlink_to(real_dir.name)
        with self.assertRaises(OnlyWhenSnapshotError) as ctx:
            ingest_selected_snapshots(
                self.ws,
                "sess-mid-symlink",
                [
                    SnapshotFileSelection(
                        "stmt-via-link",
                        "fixtures/via-link/november-charges.csv",
                    ),
                ],
            )
        msg = str(ctx.exception).lower()
        self.assertTrue(
            "symlink" in msg or "toctou" in msg,
            msg=str(ctx.exception),
        )
        store = session_snapshot_root(self.ws, "sess-mid-symlink")
        if store.exists():
            copies = list(store.rglob("*.csv"))
            self.assertEqual(copies, [])

    def test_nfc_casefold_selection_collision_refused(self) -> None:
        # Casefold collision on distinct paths (Linux is case-sensitive).
        upper = self.ws / "fixtures" / "statements" / "Nov.csv"
        lower = self.ws / "fixtures" / "statements" / "nov.csv"
        upper.write_text("a,1\n", encoding="utf-8")
        lower.write_text("b,2\n", encoding="utf-8")
        with self.assertRaises(OnlyWhenSnapshotError) as ctx:
            ingest_selected_snapshots(
                self.ws,
                "sess-casefold",
                [
                    SnapshotFileSelection("stmt-a", "fixtures/statements/Nov.csv"),
                    SnapshotFileSelection("stmt-b", "fixtures/statements/nov.csv"),
                ],
            )
        self.assertIn("nfc+casefold", str(ctx.exception).lower())

        # Unicode NFC vs NFD collision on the same logical name.
        nfd_name = "cafe" + "\u0301" + ".csv"  # e + combining acute
        nfc_name = unicodedata.normalize("NFC", nfd_name)
        self.assertNotEqual(nfd_name, nfc_name)
        nfd_path = self.ws / "fixtures" / "statements" / nfd_name
        nfc_path = self.ws / "fixtures" / "statements" / nfc_name
        nfd_path.write_text("nfd,1\n", encoding="utf-8")
        if not nfc_path.exists():
            nfc_path.write_text("nfc,1\n", encoding="utf-8")
        with self.assertRaises(OnlyWhenSnapshotError) as ctx2:
            ingest_selected_snapshots(
                self.ws,
                "sess-nfc",
                [
                    SnapshotFileSelection(
                        "stmt-nfd",
                        f"fixtures/statements/{nfd_name}",
                    ),
                    SnapshotFileSelection(
                        "stmt-nfc",
                        f"fixtures/statements/{nfc_name}",
                    ),
                ],
            )
        self.assertIn("nfc+casefold", str(ctx2.exception).lower())

    def test_multi_select_failure_rolls_back_earlier_copies(self) -> None:
        """P3: all-or-nothing — prior copies from this call are removed."""
        evil = self.ws / "fixtures" / "statements" / "evil.csv"
        evil.symlink_to(self.nov.name)
        with self.assertRaises(OnlyWhenSnapshotError):
            ingest_selected_snapshots(
                self.ws,
                "sess-rollback",
                [
                    SnapshotFileSelection(
                        "stmt-november-charges",
                        "fixtures/statements/november-charges.csv",
                    ),
                    SnapshotFileSelection(
                        "stmt-evil",
                        "fixtures/statements/evil.csv",
                    ),
                ],
            )
        store = session_snapshot_root(self.ws, "sess-rollback")
        copies = list(store.rglob("*.csv")) if store.exists() else []
        self.assertEqual(copies, [], msg=f"leftover copies: {copies}")
        self.assertEqual(self.nov.read_bytes(), self.nov_before)

    def test_parent_dir_symlink_swap_on_read_fails_closed(self) -> None:
        """TOCTOU: swap source parent to symlink after dirfd held → refuse."""
        outside = Path(self._tmpdir.name + "-foreign-src")
        outside.mkdir()
        foreign = outside / "november-charges.csv"
        foreign.write_bytes(b"FOREIGN-SOURCE-CONTENT\n")

        def _cleanup() -> None:
            foreign.unlink(missing_ok=True)
            try:
                outside.rmdir()
            except OSError:
                pass

        self.addCleanup(_cleanup)

        def swap(kind: str, parent_path: Path, leaf_name: str) -> None:
            if kind != "source":
                return
            if parent_path.name != "statements":
                return
            real = parent_path.with_name(parent_path.name + ".real")
            if parent_path.exists() and not parent_path.is_symlink():
                parent_path.rename(real)
            if parent_path.exists() or parent_path.is_symlink():
                parent_path.unlink()
            parent_path.symlink_to(outside)

        with mock.patch.object(
            onlywhen_snapshots, "_after_parent_dir_opened", side_effect=swap
        ):
            with self.assertRaises(OnlyWhenSnapshotError) as ctx:
                ingest_selected_snapshots(
                    self.ws,
                    "sess-toctou-read",
                    [
                        SnapshotFileSelection(
                            "stmt-november-charges",
                            "fixtures/statements/november-charges.csv",
                        ),
                    ],
                )
        msg = str(ctx.exception).lower()
        self.assertTrue(
            "toctou" in msg or "symlink" in msg,
            msg=str(ctx.exception),
        )
        store = session_snapshot_root(self.ws, "sess-toctou-read")
        if store.exists():
            for path in store.rglob("*"):
                if path.is_file():
                    self.assertNotIn(b"FOREIGN-SOURCE-CONTENT", path.read_bytes())
        # Foreign tree must not gain store writes either.
        self.assertEqual(list(outside.iterdir()), [foreign])

    def test_parent_dir_symlink_swap_on_write_fails_closed(self) -> None:
        """TOCTOU: swap dest parent to symlink after dirfd held → refuse."""
        outside = Path(self._tmpdir.name + "-foreign-dest")
        outside.mkdir()
        marker = outside / "preexisting.txt"
        marker.write_text("keep\n", encoding="utf-8")

        def _cleanup() -> None:
            for child in list(outside.iterdir()):
                child.unlink(missing_ok=True)
            try:
                outside.rmdir()
            except OSError:
                pass

        self.addCleanup(_cleanup)
        before_outside = {p.name for p in outside.iterdir()}

        def swap(kind: str, parent_path: Path, leaf_name: str) -> None:
            if kind != "dest":
                return
            # Dest parent is .../snapshots/<resource_id>
            if parent_path.name != "stmt-november-charges":
                return
            real = parent_path.with_name(parent_path.name + ".real")
            if parent_path.exists() and not parent_path.is_symlink():
                parent_path.rename(real)
            if parent_path.exists() or parent_path.is_symlink():
                if parent_path.is_symlink() or parent_path.is_file():
                    parent_path.unlink()
                else:
                    # Should not happen; fail closed in test setup.
                    parent_path.rename(real)
            parent_path.symlink_to(outside)

        with mock.patch.object(
            onlywhen_snapshots, "_after_parent_dir_opened", side_effect=swap
        ):
            with self.assertRaises(OnlyWhenSnapshotError) as ctx:
                ingest_selected_snapshots(
                    self.ws,
                    "sess-toctou-write",
                    [
                        SnapshotFileSelection(
                            "stmt-november-charges",
                            "fixtures/statements/november-charges.csv",
                        ),
                    ],
                )
        msg = str(ctx.exception).lower()
        self.assertTrue(
            "toctou" in msg or "symlink" in msg,
            msg=str(ctx.exception),
        )
        after_outside = {p.name for p in outside.iterdir()}
        self.assertEqual(
            after_outside,
            before_outside,
            msg=f"wrote outside store: {after_outside - before_outside}",
        )
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep\n")
        # No successful grant/manifest for the aborted ingest.
        store = session_snapshot_root(self.ws, "sess-toctou-write")
        if store.exists():
            self.assertFalse((store / MANIFEST_FILENAME).exists())

    def test_target_path_parent_symlink_swap_fails_closed(self) -> None:
        target_dir = self.ws / "budgets"
        target_dir.mkdir()
        (target_dir / "budget.json").write_text('{"limit": 35}\n', encoding="utf-8")
        outside = Path(self._tmpdir.name + "-foreign-target")
        outside.mkdir()
        (outside / "budget.json").write_text('{"limit": 999}\n', encoding="utf-8")

        def _cleanup() -> None:
            for child in list(outside.iterdir()):
                child.unlink(missing_ok=True)
            try:
                outside.rmdir()
            except OSError:
                pass

        self.addCleanup(_cleanup)

        def swap(kind: str, parent_path: Path, leaf_name: str) -> None:
            if kind != "target":
                return
            if parent_path.name != "budgets":
                return
            real = parent_path.with_name(parent_path.name + ".real")
            if parent_path.exists() and not parent_path.is_symlink():
                parent_path.rename(real)
            if parent_path.exists() or parent_path.is_symlink():
                parent_path.unlink()
            parent_path.symlink_to(outside)

        with mock.patch.object(
            onlywhen_snapshots, "_after_parent_dir_opened", side_effect=swap
        ):
            with self.assertRaises(OnlyWhenSnapshotError) as ctx:
                assert_proposal_target_path_safe(self.ws, "budgets/budget.json")
        self.assertIn("toctou", str(ctx.exception).lower())

    def _make_outside_victim(self, *, leaf_name: str, nested_resource: Optional[str] = None) -> Path:
        outside = Path(self._tmpdir.name + f"-victim-{leaf_name.replace('.', '_')}")
        outside.mkdir(exist_ok=True)
        if nested_resource is None:
            victim = outside / leaf_name
        else:
            nest = outside / nested_resource
            nest.mkdir(parents=True, exist_ok=True)
            victim = nest / leaf_name
        victim.write_bytes(b"VICTIM-DO-NOT-DELETE\n")

        def _cleanup() -> None:
            if nested_resource is not None:
                nest = outside / nested_resource
                (nest / leaf_name).unlink(missing_ok=True)
                try:
                    nest.rmdir()
                except OSError:
                    pass
            (outside / leaf_name).unlink(missing_ok=True)
            try:
                outside.rmdir()
            except OSError:
                pass

        self.addCleanup(_cleanup)
        return outside

    def test_rollback_after_resource_dir_symlink_swap(self) -> None:
        """P1: resource_id swapped to outside symlink; rollback must not delete victim."""
        leaf = "november-charges.csv"
        outside = self._make_outside_victim(leaf_name=leaf)
        victim = outside / leaf
        victim_before = victim.read_bytes()
        real_copy_holder: list[Path] = []

        def after_copy(copy: onlywhen_snapshots.CreatedStoreCopy) -> None:
            parent = copy.dest_path.parent
            real = parent.with_name(parent.name + ".real")
            if parent.exists() and not parent.is_symlink():
                parent.rename(real)
                real_copy_holder.append(real / copy.leaf_name)
            if parent.exists() or parent.is_symlink():
                if parent.is_symlink():
                    parent.unlink()
            parent.symlink_to(outside)

        evil = self.ws / "fixtures" / "statements" / "evil.csv"
        evil.symlink_to(self.nov.name)

        with mock.patch.object(
            onlywhen_snapshots, "_after_copy_created", side_effect=after_copy
        ):
            with self.assertRaises(OnlyWhenSnapshotError):
                ingest_selected_snapshots(
                    self.ws,
                    "sess-rollback-resource",
                    [
                        SnapshotFileSelection(
                            "stmt-november-charges",
                            "fixtures/statements/november-charges.csv",
                        ),
                        SnapshotFileSelection(
                            "stmt-evil",
                            "fixtures/statements/evil.csv",
                        ),
                    ],
                )

        self.assertEqual(victim.read_bytes(), victim_before)
        # Real orphan removed via held dir fd (path may be under *.real).
        for path in real_copy_holder:
            self.assertFalse(
                path.exists(),
                msg=f"real store copy should be removed: {path}",
            )

    def test_rollback_after_snapshots_root_symlink_swap(self) -> None:
        """P1: snapshots root swapped to outside mirror; victim untouched."""
        leaf = "november-charges.csv"
        resource = "stmt-november-charges"
        outside = self._make_outside_victim(
            leaf_name=leaf, nested_resource=resource
        )
        victim = outside / resource / leaf
        victim_before = victim.read_bytes()
        real_copy_holder: list[Path] = []

        def after_copy(copy: onlywhen_snapshots.CreatedStoreCopy) -> None:
            snapshots = session_snapshot_root(self.ws, "sess-rollback-snapshots")
            real = snapshots.with_name(snapshots.name + ".real")
            if snapshots.exists() and not snapshots.is_symlink():
                snapshots.rename(real)
                real_copy_holder.append(
                    real / resource / leaf
                )
            if snapshots.exists() or snapshots.is_symlink():
                if snapshots.is_symlink():
                    snapshots.unlink()
            snapshots.symlink_to(outside)

        evil = self.ws / "fixtures" / "statements" / "evil2.csv"
        evil.symlink_to(self.nov.name)

        with mock.patch.object(
            onlywhen_snapshots, "_after_copy_created", side_effect=after_copy
        ):
            with self.assertRaises(OnlyWhenSnapshotError):
                ingest_selected_snapshots(
                    self.ws,
                    "sess-rollback-snapshots",
                    [
                        SnapshotFileSelection(
                            resource,
                            "fixtures/statements/november-charges.csv",
                        ),
                        SnapshotFileSelection(
                            "stmt-evil2",
                            "fixtures/statements/evil2.csv",
                        ),
                    ],
                )

        self.assertEqual(victim.read_bytes(), victim_before)
        for path in real_copy_holder:
            self.assertFalse(
                path.exists(),
                msg=f"real store copy should be removed: {path}",
            )

    def test_rollback_when_manifest_control_plane_refuses(self) -> None:
        """P1: after copy, snapshots→symlink makes manifest write refuse; safe rollback."""
        leaf = "november-charges.csv"
        resource = "stmt-november-charges"
        outside = self._make_outside_victim(
            leaf_name=leaf, nested_resource=resource
        )
        victim = outside / resource / leaf
        victim_before = victim.read_bytes()
        real_copy_holder: list[Path] = []

        def after_copy(copy: onlywhen_snapshots.CreatedStoreCopy) -> None:
            snapshots = session_snapshot_root(self.ws, "sess-rollback-manifest")
            real = snapshots.with_name(snapshots.name + ".real")
            if snapshots.exists() and not snapshots.is_symlink():
                snapshots.rename(real)
                real_copy_holder.append(real / resource / leaf)
            if snapshots.exists() or snapshots.is_symlink():
                if snapshots.is_symlink():
                    snapshots.unlink()
            snapshots.symlink_to(outside)

        with mock.patch.object(
            onlywhen_snapshots, "_after_copy_created", side_effect=after_copy
        ):
            with self.assertRaises((OnlyWhenSnapshotError, Exception)):
                ingest_selected_snapshots(
                    self.ws,
                    "sess-rollback-manifest",
                    [
                        SnapshotFileSelection(
                            resource,
                            "fixtures/statements/november-charges.csv",
                        ),
                    ],
                )

        self.assertEqual(victim.read_bytes(), victim_before)
        for path in real_copy_holder:
            self.assertFalse(
                path.exists(),
                msg=f"real store copy should be removed: {path}",
            )


if __name__ == "__main__":
    unittest.main()


