"""The Spring acceptance gate must never reuse a developer's running instance."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from rdplatform import spring_database as mysql
from rdplatform.domain import PlatformError


class DatabasePrerequisites(unittest.TestCase):
    def test_no_execution_of_tools_relative_to_the_current_working_directory(self):
        with TemporaryDirectory(dir=".") as root:
            base = Path(os.path.relpath(root))
            (base / "bin").mkdir()
            for exe in ("mysql", "mysqld"):
                path = base / "bin" / exe
                path.touch(mode=0o700)
            with patch.object(mysql, "_BASE", base):
                self.assertFalse(mysql.available())

    def test_unavailable_binaries_do_not_use_defaults_or_fallback(self):
        with patch.object(mysql, "_BASE", Path("/missing/local/mysql")):
            self.assertFalse(mysql.available())
            with self.assertRaises(PlatformError):
                with mysql.instance():
                    self.fail("missing binaries cannot create a database")


@unittest.skipUnless(mysql.available(), "requires local MySQL server and CLI")
class TemporaryMySQL(unittest.TestCase):
    def test_independent_schema_real_rollback_and_exception_cleanup(self):
        with self.assertRaisesRegex(RuntimeError, "interrupt"):
            with mysql.instance() as db:
                self.assertTrue(db.version.startswith("8."))
                with ThreadPoolExecutor(max_workers=2) as pool:
                    a, b = pool.map(lambda _: db.create(), range(2))
                self.assertNotEqual(a.database, b.database)
                self.assertNotEqual(a.password, b.password)
                self.assertNotIn(a.password, repr(a))
                self.assertEqual(a.port, b.port)
                rows = a.query("SELECT DATABASE(),@@port,@@bind_address,@@local_infile,@@secure_file_priv")
                self.assertEqual(rows, [[a.database, str(a.port), "127.0.0.1", "0", "NULL"]])
                a.query("CREATE TABLE ledger (k INT PRIMARY KEY, amount INT) ENGINE=InnoDB")
                a.query("START TRANSACTION; INSERT INTO ledger VALUES (1,121); ROLLBACK")
                self.assertEqual(a.query("SELECT COUNT(*) FROM ledger"), [["0"]])
                a.query("INSERT INTO ledger VALUES (1, 1200)")
                for sql in (f"SELECT * FROM {a.database}.ledger", f"UPDATE {a.database}.ledger SET amount=0",
                            "SELECT * FROM mysql.user", "CREATE DATABASE unauthorized"):
                    with self.assertRaises(PlatformError):
                        b.query(sql)
                self.assertEqual(a.query("SELECT amount FROM ledger"), [["1200"]])
                tmp = Path(a.query("SELECT @@datadir")[0][0]).parent
                self.assertEqual(tmp.stat().st_mode & 0o777, 0o700)
                pid = int(Path(a.query("SELECT @@pid_file")[0][0]).read_text())
                raise RuntimeError("interrupt")
        self.assertFalse(tmp.exists())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        with self.assertRaises(PlatformError):
            a.query("SELECT 1")
        with self.assertRaises(PlatformError):
            db.create()
