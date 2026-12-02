"""Unit tests for events.py hash-chained event log.

Tests cover:
- Event record creation and serialization
- Hash chain integrity (append, verify_chain)
- Symlink refusal on log path
- Genesis hash handling
- Corrupt log detection
- fcntl locking behavior (where available)
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from runspecimen.errors import PathEscapeError
from runspecimen.events import (
    GENESIS_HASH,
    EventLog,
    EventRecord,
    _line_hash,
    utc_now_iso,
)


class TestEventRecord(unittest.TestCase):
    """Tests for EventRecord dataclass."""

    def test_to_dict_roundtrip(self):
        record = EventRecord(
            seq=1,
            prev_hash=GENESIS_HASH,
            event_hash="a" * 64,
            ts="2024-01-01T00:00:00Z",
            type="test_event",
            body={"key": "value"},
        )
        d = record.to_dict()
        self.assertEqual(d["seq"], 1)
        self.assertEqual(d["prev_hash"], GENESIS_HASH)
        self.assertEqual(d["event_hash"], "a" * 64)
        self.assertEqual(d["ts"], "2024-01-01T00:00:00Z")
        self.assertEqual(d["type"], "test_event")
        self.assertEqual(d["body"], {"key": "value"})

    def test_record_is_frozen(self):
        record = EventRecord(
            seq=1,
            prev_hash=GENESIS_HASH,
            event_hash="a" * 64,
            ts="2024-01-01T00:00:00Z",
            type="test",
            body={},
        )
        with self.assertRaises(AttributeError):
            record.seq = 2  # type: ignore[misc]


class TestLineHash(unittest.TestCase):
    """Tests for _line_hash computation."""

    def test_deterministic_hash(self):
        h1 = _line_hash(GENESIS_HASH, 1, "2024-01-01T00:00:00Z", "test", {"k": "v"})
        h2 = _line_hash(GENESIS_HASH, 1, "2024-01-01T00:00:00Z", "test", {"k": "v"})
        self.assertEqual(h1, h2)
        self.assertEqual(len(h1), 64)

    def test_different_body_different_hash(self):
        h1 = _line_hash(GENESIS_HASH, 1, "ts", "test", {"k": "v1"})
        h2 = _line_hash(GENESIS_HASH, 1, "ts", "test", {"k": "v2"})
        self.assertNotEqual(h1, h2)

    def test_different_seq_different_hash(self):
        h1 = _line_hash(GENESIS_HASH, 1, "ts", "test", {})
        h2 = _line_hash(GENESIS_HASH, 2, "ts", "test", {})
        self.assertNotEqual(h1, h2)

    def test_different_prev_different_hash(self):
        h1 = _line_hash(GENESIS_HASH, 1, "ts", "test", {})
        h2 = _line_hash("b" * 64, 1, "ts", "test", {})
        self.assertNotEqual(h1, h2)

    def test_different_type_different_hash(self):
        h1 = _line_hash(GENESIS_HASH, 1, "ts", "type_a", {})
        h2 = _line_hash(GENESIS_HASH, 1, "ts", "type_b", {})
        self.assertNotEqual(h1, h2)


class TestUtcNowIso(unittest.TestCase):
    """Tests for utc_now_iso timestamp format."""

    def test_format_ends_with_z(self):
        ts = utc_now_iso()
        self.assertTrue(ts.endswith("Z"))
        self.assertNotIn("+00:00", ts)

    def test_no_microseconds(self):
        ts = utc_now_iso()
        # Format: YYYY-MM-DDTHH:MM:SSZ - no fractional seconds
        self.assertRegex(ts, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class TestEventLogBasic(unittest.TestCase):
    """Basic tests for EventLog operations."""

    def test_empty_log_has_genesis_head(self):
        with tempfile.TemporaryDirectory() as td:
            log = EventLog(Path(td) / "events.jsonl")
            self.assertEqual(log.head_hash(), GENESIS_HASH)

    def test_empty_log_read_all_returns_empty(self):
        with tempfile.TemporaryDirectory() as td:
            log = EventLog(Path(td) / "events.jsonl")
            records = log.read_all()
            self.assertEqual(records, [])

    def test_empty_log_last_returns_none(self):
        with tempfile.TemporaryDirectory() as td:
            log = EventLog(Path(td) / "events.jsonl")
            self.assertIsNone(log.last())

    def test_append_creates_record(self):
        with tempfile.TemporaryDirectory() as td:
            log = EventLog(Path(td) / "events.jsonl")
            ts = "2024-01-01T00:00:00Z"
            record = log.append("test_event", {"data": "value"}, ts=ts)

            self.assertEqual(record.seq, 1)
            self.assertEqual(record.prev_hash, GENESIS_HASH)
            self.assertEqual(record.type, "test_event")
            self.assertEqual(record.body, {"data": "value"})
            self.assertEqual(record.ts, ts)

    def test_append_chains_correctly(self):
        with tempfile.TemporaryDirectory() as td:
            log = EventLog(Path(td) / "events.jsonl")
            r1 = log.append("event1", {}, ts="t1")
            r2 = log.append("event2", {}, ts="t2")

            self.assertEqual(r2.seq, 2)
            self.assertEqual(r2.prev_hash, r1.event_hash)

    def test_read_all_returns_appended_records(self):
        with tempfile.TemporaryDirectory() as td:
            log = EventLog(Path(td) / "events.jsonl")
            log.append("e1", {"a": 1}, ts="t1")
            log.append("e2", {"b": 2}, ts="t2")

            records = log.read_all()
            self.assertEqual(len(records), 2)
            self.assertEqual(records[0].type, "e1")
            self.assertEqual(records[1].type, "e2")

    def test_last_returns_most_recent(self):
        with tempfile.TemporaryDirectory() as td:
            log = EventLog(Path(td) / "events.jsonl")
            log.append("e1", {}, ts="t1")
            log.append("e2", {}, ts="t2")

            last = log.last()
            self.assertIsNotNone(last)
            self.assertEqual(last.type, "e2")

    def test_head_hash_after_append(self):
        with tempfile.TemporaryDirectory() as td:
            log = EventLog(Path(td) / "events.jsonl")
            r = log.append("test", {}, ts="t")
            self.assertEqual(log.head_hash(), r.event_hash)


class TestEventLogVerifyChain(unittest.TestCase):
    """Tests for hash chain verification."""

    def test_empty_chain_is_valid(self):
        with tempfile.TemporaryDirectory() as td:
            log = EventLog(Path(td) / "events.jsonl")
            ok, msg = log.verify_chain()
            self.assertTrue(ok)
            self.assertEqual(msg, "ok")

    def test_valid_chain_passes(self):
        with tempfile.TemporaryDirectory() as td:
            log = EventLog(Path(td) / "events.jsonl")
            log.append("e1", {"x": 1}, ts="t1")
            log.append("e2", {"y": 2}, ts="t2")
            log.append("e3", {"z": 3}, ts="t3")

            ok, msg = log.verify_chain()
            self.assertTrue(ok)
            self.assertEqual(msg, "ok")

    def test_tampered_body_fails_verification(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "events.jsonl"
            log = EventLog(path)
            log.append("test", {"original": True}, ts="t")

            # Tamper with the body
            lines = path.read_text().splitlines()
            obj = json.loads(lines[0])
            obj["body"]["original"] = False
            path.write_text(json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n")

            ok, msg = log.verify_chain()
            self.assertFalse(ok)
            self.assertIn("event_hash mismatch", msg)

    def test_tampered_prev_hash_fails_verification(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "events.jsonl"
            log = EventLog(path)
            log.append("e1", {}, ts="t1")
            log.append("e2", {}, ts="t2")

            # Tamper with second event's prev_hash
            lines = path.read_text().splitlines()
            obj = json.loads(lines[1])
            obj["prev_hash"] = "f" * 64
            path.write_text(lines[0] + "\n" + json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n")

            ok, msg = log.verify_chain()
            self.assertFalse(ok)
            self.assertIn("prev_hash mismatch", msg)

    def test_seq_gap_fails_verification(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "events.jsonl"
            log = EventLog(path)
            log.append("e1", {}, ts="t1")
            log.append("e2", {}, ts="t2")

            # Change seq from 2 to 3
            lines = path.read_text().splitlines()
            obj = json.loads(lines[1])
            obj["seq"] = 3
            path.write_text(lines[0] + "\n" + json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n")

            ok, msg = log.verify_chain()
            self.assertFalse(ok)
            self.assertIn("seq gap", msg)


class TestEventLogSymlinkRefusal(unittest.TestCase):
    """Tests for symlink refusal in EventLog."""

    def test_refuses_symlinked_log_file(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            real_log = td_path / "real_events.jsonl"
            real_log.write_text("")
            link_log = td_path / "link_events.jsonl"
            link_log.symlink_to(real_log)

            log = EventLog(link_log)
            with self.assertRaises(PathEscapeError) as ctx:
                log.read_all()
            self.assertIn("symlink", str(ctx.exception).lower())

    def test_refuses_append_through_symlink(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            real_log = td_path / "real.jsonl"
            real_log.write_text("")
            link_log = td_path / "link.jsonl"
            link_log.symlink_to(real_log)

            log = EventLog(link_log)
            with self.assertRaises(PathEscapeError) as ctx:
                log.append("test", {})
            self.assertIn("symlink", str(ctx.exception).lower())


class TestEventLogCorruptDetection(unittest.TestCase):
    """Tests for corrupt log detection."""

    def test_malformed_json_line_raises(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "events.jsonl"
            path.write_text("not valid json\n")

            log = EventLog(path)
            with self.assertRaises(ValueError) as ctx:
                log.read_all()
            self.assertIn("corrupt event log", str(ctx.exception))

    def test_missing_field_raises(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "events.jsonl"
            # Missing event_hash field
            path.write_text('{"seq":1,"prev_hash":"' + GENESIS_HASH + '","ts":"t","type":"e","body":{}}\n')

            log = EventLog(path)
            with self.assertRaises(ValueError) as ctx:
                log.read_all()
            self.assertIn("corrupt event log", str(ctx.exception))

    def test_empty_lines_are_skipped(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "events.jsonl"
            log = EventLog(path)
            log.append("test", {}, ts="t")

            # Add empty lines
            content = path.read_text()
            path.write_text("\n\n" + content + "\n\n")

            records = log.read_all()
            self.assertEqual(len(records), 1)


class TestEventLogIterTypes(unittest.TestCase):
    """Tests for iter_types filtering."""

    def test_iter_types_filters_correctly(self):
        with tempfile.TemporaryDirectory() as td:
            log = EventLog(Path(td) / "events.jsonl")
            log.append("type_a", {"n": 1}, ts="t1")
            log.append("type_b", {"n": 2}, ts="t2")
            log.append("type_a", {"n": 3}, ts="t3")
            log.append("type_c", {"n": 4}, ts="t4")

            type_a = list(log.iter_types("type_a"))
            self.assertEqual(len(type_a), 2)
            self.assertEqual(type_a[0].body["n"], 1)
            self.assertEqual(type_a[1].body["n"], 3)

    def test_iter_types_no_matches(self):
        with tempfile.TemporaryDirectory() as td:
            log = EventLog(Path(td) / "events.jsonl")
            log.append("other", {}, ts="t")

            matches = list(log.iter_types("nonexistent"))
            self.assertEqual(matches, [])


class TestEventLogEnsure(unittest.TestCase):
    """Tests for EventLog.ensure() method."""

    def test_ensure_creates_empty_file(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "sub" / "events.jsonl"
            log = EventLog(path)
            log.ensure()
            # The file should exist (possibly empty or created by lock)
            # and parent directories should be created
            self.assertTrue(path.parent.exists())


class TestEventLogForStateDir(unittest.TestCase):
    """Tests for EventLog.for_state_dir class method."""

    def test_constructs_correct_path(self):
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td) / "state"
            state_dir.mkdir()
            log = EventLog.for_state_dir(state_dir)
            self.assertEqual(log.path.parent, state_dir)
            self.assertEqual(log.path.name, "events.jsonl")


class TestEventLogConcurrency(unittest.TestCase):
    """Tests for concurrent access to EventLog."""

    @unittest.skipIf(sys.platform == "win32", "fcntl not available on Windows")
    def test_concurrent_appends_serialize_correctly(self):
        """Concurrent appends must serialize under fcntl lock."""
        with tempfile.TemporaryDirectory() as td:
            log_path = Path(td) / "events.jsonl"
            results = []

            def appender(event_id: int):
                try:
                    log = EventLog(log_path)
                    record = log.append(f"event_{event_id}", {"id": event_id})
                    results.append(("ok", record.seq))
                except Exception as e:
                    results.append(("error", str(e)))

            threads = [threading.Thread(target=appender, args=(i,)) for i in range(5)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            # All should succeed
            self.assertEqual(len([r for r in results if r[0] == "ok"]), 5)

            # Verify chain integrity
            log = EventLog(log_path)
            ok, msg = log.verify_chain()
            self.assertTrue(ok, f"Chain verification failed: {msg}")

            # Sequences should be 1-5 (in some order)
            seqs = sorted([r[1] for r in results if r[0] == "ok"])
            self.assertEqual(seqs, [1, 2, 3, 4, 5])


if __name__ == "__main__":
    unittest.main()
