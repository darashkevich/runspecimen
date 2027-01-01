"""Unit tests for atomic file operations in atomic.py.

Tests cover:
- atomic_write_bytes/text/json with fsync durability
- Symlink refusal (path traversal protection)
- read_text_nofollow / read_json_nofollow behavior
- Cleanup of temp files on failure
- Directory creation on demand
"""

from __future__ import annotations

import json
import os
import socket
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from runspecimen.atomic import (
    atomic_write_bytes,
    atomic_write_bytes_via_dir_fd,
    atomic_write_json,
    atomic_write_text,
    read_json,
    read_json_nofollow,
    read_text_nofollow,
)
from runspecimen.errors import PathEscapeError


class TestAtomicWriteBytes(unittest.TestCase):
    """Tests for atomic_write_bytes."""

    def test_write_creates_file(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "test.bin"
            data = b"hello world"
            atomic_write_bytes(path, data)
            self.assertTrue(path.exists())
            self.assertEqual(path.read_bytes(), data)

    def test_write_overwrites_existing(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "test.bin"
            path.write_bytes(b"old data")
            atomic_write_bytes(path, b"new data")
            self.assertEqual(path.read_bytes(), b"new data")

    def test_write_creates_parent_directories(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "sub" / "dir" / "test.bin"
            atomic_write_bytes(path, b"deep")
            self.assertTrue(path.exists())
            self.assertEqual(path.read_bytes(), b"deep")

    def test_write_refuses_symlink_target(self):
        """Writing through a symlink must be rejected."""
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            real_file = td_path / "real.bin"
            real_file.write_bytes(b"real")
            link = td_path / "link.bin"
            link.symlink_to(real_file)

            with self.assertRaises(PathEscapeError) as ctx:
                atomic_write_bytes(link, b"attack")
            self.assertIn("symlink", str(ctx.exception).lower())
            self.assertEqual(real_file.read_bytes(), b"real")

    def test_write_refuses_symlinked_parent_directory(self):
        """Writing through a symlinked parent directory must be rejected."""
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            real_dir = td_path / "real_dir"
            real_dir.mkdir()
            link_dir = td_path / "link_dir"
            link_dir.symlink_to(real_dir)

            target = link_dir / "file.bin"
            with self.assertRaises(PathEscapeError) as ctx:
                atomic_write_bytes(target, b"attack")
            self.assertIn("symlink", str(ctx.exception).lower())

    def test_write_cleans_up_temp_on_failure(self):
        """Temp files must be removed if write fails."""
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            # Make directory read-only to force write failure
            ro_dir = td_path / "readonly"
            ro_dir.mkdir()
            target = ro_dir / "test.bin"

            # First write to create the file
            atomic_write_bytes(target, b"initial")

            # Make parent read-only
            ro_dir.chmod(0o444)
            try:
                # Try to write - should fail
                try:
                    atomic_write_bytes(target, b"fail")
                except (PermissionError, OSError):
                    pass

                # Verify no leftover temp files
                ro_dir.chmod(0o755)
                files = list(ro_dir.iterdir())
                self.assertEqual(len(files), 1)
                self.assertEqual(files[0].name, "test.bin")
            finally:
                ro_dir.chmod(0o755)

    def test_write_binary_data(self):
        """Must handle arbitrary binary data including null bytes."""
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "binary.bin"
            data = bytes(range(256))
            atomic_write_bytes(path, data)
            self.assertEqual(path.read_bytes(), data)

    def test_write_empty_file(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "empty.bin"
            atomic_write_bytes(path, b"")
            self.assertTrue(path.exists())
            self.assertEqual(path.read_bytes(), b"")

    def test_concurrent_writes_do_not_corrupt(self):
        """Concurrent atomic writes must not corrupt the final file."""
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "concurrent.bin"
            results = []

            def writer(content: bytes):
                try:
                    atomic_write_bytes(path, content)
                    results.append(("ok", content))
                except Exception as e:
                    results.append(("error", str(e)))

            threads = [
                threading.Thread(target=writer, args=(f"writer-{i}".encode(),))
                for i in range(5)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            # File must exist and contain one complete write
            self.assertTrue(path.exists())
            content = path.read_bytes()
            self.assertTrue(content.startswith(b"writer-"))


class TestAtomicWriteText(unittest.TestCase):
    """Tests for atomic_write_text."""

    def test_write_text_utf8(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "test.txt"
            atomic_write_text(path, "hello world")
            self.assertEqual(path.read_text(encoding="utf-8"), "hello world")

    def test_write_text_unicode(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "unicode.txt"
            text = "Hello\u2026\u4e16\u754c"
            atomic_write_text(path, text)
            self.assertEqual(path.read_text(encoding="utf-8"), text)

    def test_write_text_custom_encoding(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "latin1.txt"
            text = "caf\u00e9"
            atomic_write_text(path, text, encoding="latin-1")
            self.assertEqual(path.read_bytes(), b"caf\xe9")


class TestAtomicWriteJson(unittest.TestCase):
    """Tests for atomic_write_json."""

    def test_write_json_object(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "data.json"
            obj = {"key": "value", "number": 42}
            atomic_write_json(path, obj)

            with path.open("r", encoding="utf-8") as f:
                loaded = json.load(f)
            self.assertEqual(loaded, obj)

    def test_write_json_sorted_keys(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "sorted.json"
            obj = {"z": 1, "a": 2, "m": 3}
            atomic_write_json(path, obj, sort_keys=True)

            content = path.read_text(encoding="utf-8")
            self.assertIn('"a":', content)
            z_pos = content.index('"z":')
            a_pos = content.index('"a":')
            self.assertLess(a_pos, z_pos)

    def test_write_json_unsorted_keys(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "unsorted.json"
            obj = {"z": 1, "a": 2}
            atomic_write_json(path, obj, sort_keys=False)
            self.assertTrue(path.exists())

    def test_write_json_newline_terminated(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "newline.json"
            atomic_write_json(path, {"k": "v"})
            content = path.read_text(encoding="utf-8")
            self.assertTrue(content.endswith("\n"))


class TestReadTextNofollow(unittest.TestCase):
    """Tests for read_text_nofollow."""

    def test_read_regular_file(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "file.txt"
            path.write_text("content", encoding="utf-8")
            result = read_text_nofollow(path)
            self.assertEqual(result, "content")

    def test_read_refuses_symlink(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            real = td_path / "real.txt"
            real.write_text("secret", encoding="utf-8")
            link = td_path / "link.txt"
            link.symlink_to(real)

            with self.assertRaises(PathEscapeError) as ctx:
                read_text_nofollow(link)
            self.assertIn("symlink", str(ctx.exception).lower())

    def test_read_missing_file_raises(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "missing.txt"
            with self.assertRaises(FileNotFoundError):
                read_text_nofollow(path)

    def test_read_custom_encoding(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "latin1.txt"
            path.write_bytes(b"caf\xe9")
            result = read_text_nofollow(path, encoding="latin-1")
            self.assertEqual(result, "caf\u00e9")

    def test_read_unicode_content(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "unicode.txt"
            text = "Hello\u2026\u4e16\u754c\n"
            path.write_text(text, encoding="utf-8")
            result = read_text_nofollow(path)
            self.assertEqual(result, text)


class TestReadJsonNofollow(unittest.TestCase):
    """Tests for read_json_nofollow."""

    def test_read_json_object(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "data.json"
            obj = {"key": "value", "nested": {"a": 1}}
            path.write_text(json.dumps(obj), encoding="utf-8")
            result = read_json_nofollow(path)
            self.assertEqual(result, obj)

    def test_read_json_refuses_symlink(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            real = td_path / "real.json"
            real.write_text('{"secret": true}', encoding="utf-8")
            link = td_path / "link.json"
            link.symlink_to(real)

            with self.assertRaises(PathEscapeError) as ctx:
                read_json_nofollow(link)
            self.assertIn("symlink", str(ctx.exception).lower())

    def test_read_json_invalid_raises(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "invalid.json"
            path.write_text("not json", encoding="utf-8")
            with self.assertRaises(json.JSONDecodeError):
                read_json_nofollow(path)


class TestReadJson(unittest.TestCase):
    """Tests for read_json (follows symlinks)."""

    def test_read_json_object(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "data.json"
            obj = {"key": "value"}
            path.write_text(json.dumps(obj), encoding="utf-8")
            result = read_json(path)
            self.assertEqual(result, obj)

    def test_read_json_follows_symlink(self):
        """read_json (not nofollow) should follow symlinks."""
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            real = td_path / "real.json"
            obj = {"data": "value"}
            real.write_text(json.dumps(obj), encoding="utf-8")
            link = td_path / "link.json"
            link.symlink_to(real)
            result = read_json(link)
            self.assertEqual(result, obj)


class TestAtomicWriteSymlinkEdgeCases(unittest.TestCase):
    """Edge cases for symlink handling in atomic writes."""

    def test_dangling_symlink_rejected(self):
        """Dangling symlinks must also be rejected."""
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            link = td_path / "dangling"
            link.symlink_to(td_path / "nonexistent")

            with self.assertRaises(PathEscapeError) as ctx:
                atomic_write_bytes(link, b"data")
            self.assertIn("symlink", str(ctx.exception).lower())

    def test_symlink_in_deep_path(self):
        """Symlinks in intermediate path components must be rejected."""
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            real_dir = td_path / "real"
            real_dir.mkdir()
            link_dir = td_path / "link"
            link_dir.symlink_to(real_dir)

            target = link_dir / "sub" / "file.bin"
            with self.assertRaises(PathEscapeError) as ctx:
                atomic_write_bytes(target, b"data")
            self.assertIn("symlink", str(ctx.exception).lower())


def _posix_dir_fd_open_supported() -> bool:
    """True when opening a directory with O_RDONLY yields a usable dir fd.

    Windows raises PermissionError on ``os.open(dir, O_RDONLY)``; POSIX keeps
    the dir-fd atomic write path. Do not weaken the POSIX assertions.
    """
    if os.name == "nt":
        return False
    if not hasattr(os, "O_RDONLY"):
        return False
    try:
        fd = os.open(".", os.O_RDONLY)
    except OSError:
        return False
    os.close(fd)
    return True


@unittest.skipUnless(
    _posix_dir_fd_open_supported(),
    "POSIX directory fd open required for atomic_write_bytes_via_dir_fd tests",
)
class TestAtomicWriteBytesViaDirFd(unittest.TestCase):
    """P3: temp mode 0o600 under umask 0; tmp_prefix leaf validation."""

    @unittest.skipIf(
        sys.platform == "win32",
        "dir_fd open + POSIX file modes are not available on Windows",
    )
    def test_temp_created_mode_0600_under_umask_0(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            old_umask = os.umask(0)
            try:
                # Match production open: O_RDONLY|O_DIRECTORY (bare O_RDONLY
                # fails on Windows; this test is already win32-skipped).
                flags = os.O_RDONLY
                if hasattr(os, "O_DIRECTORY"):
                    flags |= os.O_DIRECTORY
                dir_fd = os.open(str(td_path), flags)
                try:
                    atomic_write_bytes_via_dir_fd(dir_fd, "leaf.bin", b"secret")
                finally:
                    os.close(dir_fd)
                mode = stat.S_IMODE((td_path / "leaf.bin").stat().st_mode)
                self.assertEqual(mode, 0o600)
            finally:
                os.umask(old_umask)

    def test_tmp_prefix_refuses_slash_and_dotdot(self) -> None:
        # Prefix validation runs before any dir_fd I/O, so a placeholder fd
        # is enough (avoids Windows PermissionError on directory os.open).
        with self.assertRaises(PathEscapeError):
            atomic_write_bytes_via_dir_fd(
                0, "leaf.bin", b"x", tmp_prefix="../escape."
            )
        with self.assertRaises(PathEscapeError):
            atomic_write_bytes_via_dir_fd(
                0, "leaf.bin", b"x", tmp_prefix="sub/dir."
            )

    def test_p3_close_raising_does_not_double_close(self) -> None:
        # On 38740ee: if os.close raised after the write finally released the
        # fd only after close returned, outer cleanup could close again.
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            dir_fd = os.open(str(td_path), os.O_RDONLY)
            close_calls: list[int] = []
            real_close = os.close

            def tracking_close(fd: int) -> None:  # noqa: ANN001
                close_calls.append(fd)
                if len(close_calls) == 1:
                    # Close succeeds at the OS, then raises — old code retried.
                    real_close(fd)
                    raise OSError("simulated close failure")
                real_close(fd)

            try:
                with mock.patch("runspecimen.atomic.os.close", tracking_close):
                    with self.assertRaises(OSError) as ctx:
                        atomic_write_bytes_via_dir_fd(
                            dir_fd, "leaf.bin", b"payload"
                        )
                self.assertIn("simulated close failure", str(ctx.exception))
                # Exactly one close attempt for the temp fd — never double-close.
                self.assertEqual(len(close_calls), 1)
            finally:
                os.close(dir_fd)

    def test_refuses_fifo_leaf_unchanged(self) -> None:
        """P2-2: non-regular FIFO leaf must raise PathEscapeError and stay FIFO."""
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            leaf = td_path / "leaf.fifo"
            try:
                os.mkfifo(leaf)
            except (OSError, AttributeError) as exc:
                self.skipTest(f"mkfifo not supported: {exc}")
            before = os.lstat(leaf)
            self.assertTrue(stat.S_ISFIFO(before.st_mode))
            dir_fd = os.open(str(td_path), os.O_RDONLY)
            try:
                with self.assertRaises(PathEscapeError) as ctx:
                    atomic_write_bytes_via_dir_fd(dir_fd, "leaf.fifo", b"hijack")
                self.assertRegex(
                    str(ctx.exception).lower(), r"non-regular|refusing"
                )
            finally:
                os.close(dir_fd)
            after = os.lstat(leaf)
            self.assertTrue(stat.S_ISFIFO(after.st_mode))
            self.assertEqual(before.st_ino, after.st_ino)
            self.assertFalse(stat.S_ISREG(after.st_mode))

    def test_refuses_directory_leaf_unchanged(self) -> None:
        """P2-2: directory leaf must raise PathEscapeError and stay a directory."""
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            leaf = td_path / "leaf.dir"
            leaf.mkdir()
            marker = leaf / "keep-me.txt"
            marker.write_text("intact", encoding="utf-8")
            before = os.lstat(leaf)
            self.assertTrue(stat.S_ISDIR(before.st_mode))
            dir_fd = os.open(str(td_path), os.O_RDONLY)
            try:
                with self.assertRaises(PathEscapeError) as ctx:
                    atomic_write_bytes_via_dir_fd(dir_fd, "leaf.dir", b"hijack")
                self.assertRegex(
                    str(ctx.exception).lower(), r"non-regular|refusing"
                )
            finally:
                os.close(dir_fd)
            after = os.lstat(leaf)
            self.assertTrue(stat.S_ISDIR(after.st_mode))
            self.assertEqual(before.st_ino, after.st_ino)
            self.assertEqual(marker.read_text(encoding="utf-8"), "intact")

    def test_refuses_unix_socket_leaf_unchanged(self) -> None:
        """P2-2: Unix-socket leaf must raise PathEscapeError and stay a socket."""
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            leaf_name = "leaf.sock"
            leaf = td_path / leaf_name
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                try:
                    sock.bind(str(leaf))
                except OSError as exc:
                    self.skipTest(f"AF_UNIX bind not supported: {exc}")
                before = os.lstat(leaf)
                if not stat.S_ISSOCK(before.st_mode):
                    self.skipTest("bound path is not a Unix socket on this OS")
                dir_fd = os.open(str(td_path), os.O_RDONLY)
                try:
                    with self.assertRaises(PathEscapeError) as ctx:
                        atomic_write_bytes_via_dir_fd(
                            dir_fd, leaf_name, b"hijack"
                        )
                    self.assertRegex(
                        str(ctx.exception).lower(), r"non-regular|refusing"
                    )
                finally:
                    os.close(dir_fd)
                after = os.lstat(leaf)
                self.assertTrue(stat.S_ISSOCK(after.st_mode))
                self.assertEqual(before.st_ino, after.st_ino)
                self.assertFalse(stat.S_ISREG(after.st_mode))
            finally:
                sock.close()


if __name__ == "__main__":
    unittest.main()
