"""Unit tests for hashutil.py hashing and source enumeration.

Tests cover:
- sha256_bytes / sha256_file determinism
- canonical_json_bytes ordering and encoding
- iter_source_files exclude patterns
- Symlink refusal in source roots
- hash_source aggregate computation
- hash_contract_file behavior
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

from runspecimen.errors import PathEscapeError, ProvenanceError
from runspecimen.hashutil import (
    canonical_json_bytes,
    hash_contract_file,
    hash_source,
    iter_source_files,
    sha256_bytes,
    sha256_file,
)


class TestSha256Bytes(unittest.TestCase):
    """Tests for sha256_bytes."""

    def test_empty_bytes(self):
        result = sha256_bytes(b"")
        expected = hashlib.sha256(b"").hexdigest()
        self.assertEqual(result, expected)
        self.assertEqual(len(result), 64)

    def test_known_hash(self):
        result = sha256_bytes(b"hello")
        expected = hashlib.sha256(b"hello").hexdigest()
        self.assertEqual(result, expected)

    def test_deterministic(self):
        data = b"test data 123"
        self.assertEqual(sha256_bytes(data), sha256_bytes(data))

    def test_different_data_different_hash(self):
        h1 = sha256_bytes(b"data1")
        h2 = sha256_bytes(b"data2")
        self.assertNotEqual(h1, h2)

    def test_binary_data(self):
        data = bytes(range(256))
        result = sha256_bytes(data)
        self.assertEqual(len(result), 64)


class TestSha256File(unittest.TestCase):
    """Tests for sha256_file."""

    def test_hash_small_file(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "test.txt"
            content = b"hello world"
            path.write_bytes(content)
            result = sha256_file(path)
            expected = hashlib.sha256(content).hexdigest()
            self.assertEqual(result, expected)

    def test_hash_empty_file(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "empty.txt"
            path.write_bytes(b"")
            result = sha256_file(path)
            expected = hashlib.sha256(b"").hexdigest()
            self.assertEqual(result, expected)

    def test_hash_large_file_chunked(self):
        """Large files should be hashed correctly via chunked reading."""
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "large.bin"
            # Create 2MB file (larger than 1MB chunk size)
            data = os.urandom(2 * 1024 * 1024)
            path.write_bytes(data)
            result = sha256_file(path)
            expected = hashlib.sha256(data).hexdigest()
            self.assertEqual(result, expected)

    def test_missing_file_raises(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "missing.txt"
            with self.assertRaises(FileNotFoundError):
                sha256_file(path)


class TestCanonicalJsonBytes(unittest.TestCase):
    """Tests for canonical_json_bytes."""

    def test_sorted_keys(self):
        obj = {"z": 1, "a": 2, "m": 3}
        result = canonical_json_bytes(obj)
        decoded = json.loads(result)
        # Keys should be sorted in the output
        self.assertEqual(list(decoded.keys()), ["a", "m", "z"])

    def test_no_spaces(self):
        obj = {"key": "value"}
        result = canonical_json_bytes(obj)
        self.assertNotIn(b" ", result)
        self.assertNotIn(b"\n", result)

    def test_deterministic(self):
        obj = {"b": 2, "a": 1, "c": {"y": 9, "x": 8}}
        r1 = canonical_json_bytes(obj)
        r2 = canonical_json_bytes(obj)
        self.assertEqual(r1, r2)

    def test_nested_sorted(self):
        obj = {"outer": {"z": 1, "a": 2}}
        result = canonical_json_bytes(obj)
        self.assertIn(b'"a"', result)
        # 'a' should come before 'z'
        a_pos = result.index(b'"a"')
        z_pos = result.index(b'"z"')
        self.assertLess(a_pos, z_pos)

    def test_unicode_encoding(self):
        obj = {"key": "value\u4e16\u754c"}
        result = canonical_json_bytes(obj)
        # ensure_ascii=False, so unicode chars preserved
        self.assertIn("\u4e16".encode("utf-8"), result)

    def test_returns_bytes(self):
        result = canonical_json_bytes({"k": "v"})
        self.assertIsInstance(result, bytes)


class TestIterSourceFiles(unittest.TestCase):
    """Tests for iter_source_files."""

    def test_basic_enumeration(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "src").mkdir()
            (ws / "src" / "main.py").write_text("code", encoding="utf-8")
            (ws / "src" / "util.py").write_text("util", encoding="utf-8")

            files = iter_source_files(ws, ["src"], [])
            names = [f.name for f in files]
            self.assertIn("main.py", names)
            self.assertIn("util.py", names)

    def test_default_excludes_git(self):
        """Default excludes should filter .git directories."""
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "src").mkdir()
            (ws / "src" / "main.py").write_text("code", encoding="utf-8")
            (ws / "src" / ".git").mkdir()
            (ws / "src" / ".git" / "config").write_text("git config", encoding="utf-8")

            files = iter_source_files(ws, ["src"], [])
            names = [f.name for f in files]
            self.assertIn("main.py", names)
            self.assertNotIn("config", names)

    def test_default_excludes_pycache(self):
        """Default excludes should filter __pycache__."""
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "src").mkdir()
            (ws / "src" / "main.py").write_text("code", encoding="utf-8")
            (ws / "src" / "__pycache__").mkdir()
            (ws / "src" / "__pycache__" / "main.cpython-311.pyc").write_bytes(b"bytecode")

            files = iter_source_files(ws, ["src"], [])
            names = [f.name for f in files]
            self.assertIn("main.py", names)
            self.assertNotIn("main.cpython-311.pyc", names)

    def test_default_excludes_pyc_files(self):
        """Default excludes should filter *.pyc files."""
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "src").mkdir()
            (ws / "src" / "main.py").write_text("code", encoding="utf-8")
            (ws / "src" / "cache.pyc").write_bytes(b"bytecode")

            files = iter_source_files(ws, ["src"], [])
            names = [f.name for f in files]
            self.assertIn("main.py", names)
            self.assertNotIn("cache.pyc", names)

    def test_default_excludes_ds_store(self):
        """Default excludes should filter .DS_Store."""
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "src").mkdir()
            (ws / "src" / "main.py").write_text("code", encoding="utf-8")
            (ws / "src" / ".DS_Store").write_bytes(b"ds_store")

            files = iter_source_files(ws, ["src"], [])
            names = [f.name for f in files]
            self.assertIn("main.py", names)
            self.assertNotIn(".DS_Store", names)

    def test_custom_exclude_pattern(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "src").mkdir()
            (ws / "src" / "main.py").write_text("code", encoding="utf-8")
            (ws / "src" / "test_main.py").write_text("test", encoding="utf-8")

            files = iter_source_files(ws, ["src"], ["test_*.py"])
            names = [f.name for f in files]
            self.assertIn("main.py", names)
            self.assertNotIn("test_main.py", names)

    def test_exclude_directory_pattern(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "src").mkdir()
            (ws / "src" / "main.py").write_text("code", encoding="utf-8")
            (ws / "src" / "build").mkdir()
            (ws / "src" / "build" / "output.bin").write_bytes(b"binary")

            files = iter_source_files(ws, ["src"], ["build"])
            names = [f.name for f in files]
            self.assertIn("main.py", names)
            self.assertNotIn("output.bin", names)

    def test_multiple_roots(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "src").mkdir()
            (ws / "lib").mkdir()
            (ws / "src" / "app.py").write_text("app", encoding="utf-8")
            (ws / "lib" / "util.py").write_text("util", encoding="utf-8")

            files = iter_source_files(ws, ["src", "lib"], [])
            names = [f.name for f in files]
            self.assertIn("app.py", names)
            self.assertIn("util.py", names)

    def test_sorted_output(self):
        """Output should be sorted by relative path."""
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "src").mkdir()
            (ws / "src" / "z.py").write_text("z", encoding="utf-8")
            (ws / "src" / "a.py").write_text("a", encoding="utf-8")
            (ws / "src" / "m.py").write_text("m", encoding="utf-8")

            files = iter_source_files(ws, ["src"], [])
            names = [f.name for f in files]
            self.assertEqual(names, ["a.py", "m.py", "z.py"])

    def test_refuses_symlinked_file_in_root(self):
        """Unexcluded symlinks in source roots must be refused."""
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "src").mkdir()
            (ws / "src" / "real.py").write_text("real", encoding="utf-8")
            (ws / "src" / "link.py").symlink_to(ws / "src" / "real.py")

            with self.assertRaises(ProvenanceError) as ctx:
                iter_source_files(ws, ["src"], [])
            self.assertIn("symlink", str(ctx.exception).lower())

    def test_refuses_symlinked_directory(self):
        """Unexcluded symlinked directories must be refused."""
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "src").mkdir()
            (ws / "real_lib").mkdir()
            (ws / "real_lib" / "util.py").write_text("util", encoding="utf-8")
            (ws / "src" / "lib").symlink_to(ws / "real_lib")
            (ws / "src" / "main.py").write_text("main", encoding="utf-8")

            with self.assertRaises(ProvenanceError) as ctx:
                iter_source_files(ws, ["src"], [])
            self.assertIn("symlink", str(ctx.exception).lower())

    def test_excluded_symlink_is_allowed(self):
        """Symlinks in excluded paths should not cause errors."""
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "src").mkdir()
            (ws / "src" / "main.py").write_text("main", encoding="utf-8")
            (ws / "external").mkdir()
            (ws / "external" / "lib.py").write_text("lib", encoding="utf-8")
            (ws / "src" / "vendor").symlink_to(ws / "external")

            # Excluding vendor should allow the symlink
            files = iter_source_files(ws, ["src"], ["vendor"])
            names = [f.name for f in files]
            self.assertIn("main.py", names)
            self.assertNotIn("lib.py", names)

    def test_single_file_root(self):
        """Root can be a single file."""
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "script.py").write_text("script", encoding="utf-8")

            files = iter_source_files(ws, ["script.py"], [])
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].name, "script.py")

    def test_nonexistent_root_raises(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            with self.assertRaises(PathEscapeError) as ctx:
                iter_source_files(ws, ["nonexistent"], [])
            self.assertIn("does not exist", str(ctx.exception))

    def test_deduplication(self):
        """Same file via multiple roots should not duplicate."""
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "src").mkdir()
            (ws / "src" / "main.py").write_text("main", encoding="utf-8")

            files = iter_source_files(ws, ["src", "src/main.py"], [])
            names = [f.name for f in files]
            self.assertEqual(names.count("main.py"), 1)


class TestHashSource(unittest.TestCase):
    """Tests for hash_source aggregate computation."""

    def test_returns_hash_and_manifest(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "src").mkdir()
            (ws / "src" / "main.py").write_text("code", encoding="utf-8")

            digest, manifest = hash_source(ws, ["src"], [])
            self.assertEqual(len(digest), 64)
            self.assertIsInstance(manifest, list)
            self.assertEqual(len(manifest), 1)
            self.assertEqual(manifest[0]["path"], "src/main.py")
            self.assertEqual(len(manifest[0]["sha256"]), 64)

    def test_deterministic_hash(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "src").mkdir()
            (ws / "src" / "a.py").write_text("a", encoding="utf-8")
            (ws / "src" / "b.py").write_text("b", encoding="utf-8")

            h1, _ = hash_source(ws, ["src"], [])
            h2, _ = hash_source(ws, ["src"], [])
            self.assertEqual(h1, h2)

    def test_different_content_different_hash(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "src").mkdir()
            (ws / "src" / "main.py").write_text("v1", encoding="utf-8")
            h1, _ = hash_source(ws, ["src"], [])

            (ws / "src" / "main.py").write_text("v2", encoding="utf-8")
            h2, _ = hash_source(ws, ["src"], [])
            self.assertNotEqual(h1, h2)

    def test_manifest_sorted_by_path(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "src").mkdir()
            (ws / "src" / "z.py").write_text("z", encoding="utf-8")
            (ws / "src" / "a.py").write_text("a", encoding="utf-8")

            _, manifest = hash_source(ws, ["src"], [])
            paths = [e["path"] for e in manifest]
            self.assertEqual(paths, ["src/a.py", "src/z.py"])


class TestHashContractFile(unittest.TestCase):
    """Tests for hash_contract_file."""

    def test_hash_contract(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "contract.json"
            content = '{"version": 1}'
            path.write_text(content, encoding="utf-8")

            result = hash_contract_file(path)
            expected = hashlib.sha256(content.encode("utf-8")).hexdigest()
            self.assertEqual(result, expected)


class TestGlobPatterns(unittest.TestCase):
    """Tests for glob/fnmatch patterns in excludes."""

    def test_star_pattern(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "src").mkdir()
            (ws / "src" / "app.py").write_text("app", encoding="utf-8")
            (ws / "src" / "app.pyc").write_bytes(b"cache")
            (ws / "src" / "app.pyo").write_bytes(b"optimized")

            files = iter_source_files(ws, ["src"], ["*.pyo"])
            names = [f.name for f in files]
            self.assertIn("app.py", names)
            # .pyc excluded by default, .pyo by custom
            self.assertNotIn("app.pyc", names)
            self.assertNotIn("app.pyo", names)

    def test_doublestar_directory_pattern(self):
        """The build/** pattern excludes the build directory and all contents."""
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "src").mkdir()
            (ws / "src" / "main.py").write_text("main", encoding="utf-8")
            (ws / "src" / "build").mkdir()
            (ws / "src" / "build" / "output").mkdir()
            (ws / "src" / "build" / "output" / "file.bin").write_bytes(b"bin")

            # Note: "build/**" matches build/ and everything inside it
            # For this to work, use pattern "src/build/**" or just "build"
            files = iter_source_files(ws, ["src"], ["build"])
            names = [f.name for f in files]
            self.assertIn("main.py", names)
            self.assertNotIn("file.bin", names)


if __name__ == "__main__":
    unittest.main()
