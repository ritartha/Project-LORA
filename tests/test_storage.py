import csv, io, sqlite3, sys, tempfile, time, unittest
from datetime import datetime, timezone
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gps.gps_interface import NO_FIX, GpsFix
from storage.chat_storage import ChatStorage, MIGRATIONS
from storage.database import DatabaseError, open_database
from storage.filesystem import FileSystem, LocalFileSystem
from storage.location_logger import COLUMNS, LocationLogger


class Tmp(unittest.TestCase):
    def setUp(self): self._t = tempfile.TemporaryDirectory(); self.dir = Path(self._t.name); self.logs = []
    def tearDown(self): self._t.cleanup()
    def log(self, m, l="INFO"): self.logs.append((l, m))


class DatabaseTests(Tmp):
    def test_creates_schema_and_is_idempotent(self):
        p = self.dir / "chat.db"; conn, q = open_database(p, MIGRATIONS, self.log); self.assertIsNone(q)
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 2); conn.close()
        conn, q = open_database(p, MIGRATIONS, self.log); self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 2)
        self.assertEqual({r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")} - {"sqlite_sequence"}, {"messages", "replay", "peers"}); conn.close()

    def test_upgrades_older_schema_without_losing_data(self):
        p = self.dir / "chat.db"; v1, v2 = {1: "CREATE TABLE t (a)"}, {1: "CREATE TABLE t (a)", 2: "ALTER TABLE t ADD COLUMN b DEFAULT 7"}
        c, _ = open_database(p, v1); c.execute("INSERT INTO t (a) VALUES (1)"); c.close()
        c, _ = open_database(p, v2, self.log); self.assertEqual(c.execute("SELECT a, b FROM t").fetchall(), [(1, 7)]); self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 2); c.close()

    def test_failed_upgrade_rolls_back(self):
        p = self.dir / "chat.db"; c, _ = open_database(p, {1: "CREATE TABLE t (a)"}); c.close()
        with self.assertRaises(DatabaseError): open_database(p, {1: "CREATE TABLE t (a)", 2: "ALTER TABLE t ADD COLUMN b; THIS IS NOT SQL"})
        c, _ = open_database(p, {1: "CREATE TABLE t (a)"}); self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 1); c.close()

    def test_damaged_file_is_quarantined_not_deleted(self):
        p = self.dir / "chat.db"; p.write_bytes(b"this is definitely not a sqlite database" * 100)
        conn, q = open_database(p, MIGRATIONS, self.log)
        self.assertIsNotNone(q); self.assertTrue(q.exists()); self.assertEqual(q.read_bytes()[:12], b"this is defi"); self.assertTrue(any(l == "ERROR" for l, _ in self.logs))
        conn.execute("SELECT * FROM messages"); conn.close()

    def test_newer_schema_is_refused_untouched(self):
        p = self.dir / "chat.db"; c, _ = open_database(p, MIGRATIONS); c.execute("PRAGMA user_version=9"); c.close(); before = p.read_bytes()
        with self.assertRaises(DatabaseError): open_database(p, MIGRATIONS)
        self.assertEqual(p.read_bytes(), before)


class ChatStorageTests(Tmp):
    def store(self, **kw): return ChatStorage(self.dir / "chat.db", self.log, **kw)

    def test_roundtrip_ordering_and_fields(self):
        s = self.store(); s.add("out", 5, 2, "Alpha", "hello", 100.0, "sending", frame=b"\x01\x02"); s.add("in", 9, 2, "Bravo", "hi", 101.0, "received", rssi=-80.5, snr=6.0, read=False)
        s.add("out", 6, 2, "Alpha", "later", 99.0, "delivered"); s.close(); s = self.store()
        rows = s.load_recent(); self.assertEqual([r["text"] for r in rows], ["later", "hello", "hi"])
        self.assertEqual((rows[2]["rssi"], rows[2]["snr"], rows[2]["read"], rows[2]["direction"]), (-80.5, 6.0, 0, "in")); self.assertEqual(s.unread_count(), 1)
        s.mark_all_read(); self.assertEqual(s.unread_count(), 0); self.assertEqual([r["text"] for r in s.load_recent(2)], ["hello", "hi"]); s.close()

    def test_status_updates_keep_frames_until_delivered(self):
        s = self.store(); s.add("out", 5, 2, "A", "x", 1.0, "sending", frame=b"PKT")
        s.set_status(5, "sending", 2); self.assertEqual(s.in_flight(), [(5, b"PKT", 2)])
        s.set_status(5, "failed", 3); self.assertEqual(s.in_flight(), []); self.assertEqual(s.failed_with_frames(), [(5, b"PKT")])
        s.set_status(5, "delivered", 3); self.assertEqual((s.failed_with_frames(), s.in_flight()), ([], [])); self.assertIsNone(s.conn.execute("SELECT frame FROM messages").fetchone()[0]); s.close()

    def test_outgoing_ids_are_unique_incoming_may_repeat(self):
        s = self.store(); self.assertIsNotNone(s.add("out", 5, 2, "A", "x", 1.0, "sending")); self.assertIsNone(s.add("out", 5, 2, "A", "dup", 2.0, "sending"))
        self.assertTrue(any(l == "ERROR" for l, _ in self.logs))
        self.assertIsNotNone(s.add("in", 5, 2, "B", "peer restarted its counter", 3.0, "received")); self.assertEqual(s.count(), 2); s.close()

    def test_prune_keeps_newest_and_undelivered(self):
        s = self.store(max_messages=5)
        for i in range(10): s.add("in", i, 2, "B", f"m{i}", float(i), "received")
        s.add("out", 99, 2, "A", "unsent", 0.5, "sending", frame=b"x"); s.prune()
        texts = [r["text"] for r in s.load_recent(50)]; self.assertEqual(len(texts), 6); self.assertIn("unsent", texts); self.assertEqual(texts[-1], "m9"); s.close()

    def test_replay_state_is_kept_per_key_and_survives_reopen(self):
        s = self.store(); s.save_replay("aaaa1111", 2, 40, (1 << 63) | 5); s.save_replay("aaaa1111", 2, 41, (1 << 63) | 11); s.save_replay("bbbb2222", 2, 3, 1)
        s.close(); s = self.store()
        self.assertEqual(s.load_replay("aaaa1111"), {2: (41, (1 << 63) | 11)}); self.assertEqual(s.load_replay("bbbb2222"), {2: (3, 1)}); self.assertEqual(s.load_replay("zzzz"), {}); s.close()

    def test_upgrade_from_v1_drops_the_old_duplicate_cache_and_keeps_messages(self):
        from storage.chat_storage import MIGRATIONS as ALL
        p = self.dir / "old.db"; c, _ = open_database(p, {1: ALL[1]}); c.execute("INSERT INTO seen VALUES (2, 7, 1.0)")
        c.execute("INSERT INTO messages (direction,msg_id,peer,sender,text,ts,status) VALUES ('out',1,2,'A','kept',1.0,'delivered')"); c.close()
        s = ChatStorage(p, self.log); self.assertEqual([r["text"] for r in s.load_recent()], ["kept"]); self.assertEqual(s.load_replay("k"), {})
        self.assertNotIn("seen", {r[0] for r in s.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}); s.close()

    def test_renumber_failed_message(self):
        s = self.store(); s.add("out", 5, 2, "A", "x", 1.0, "failed", retries=3, frame=b"old"); s.add("out", 9, 2, "A", "y", 2.0, "sending", frame=b"y")
        self.assertTrue(s.renumber_out(5, 20, b"new")); self.assertEqual(sorted(m for m, _, _ in s.in_flight()), [9, 20]); self.assertFalse(s.renumber_out(5, 21, b"z"))
        self.assertFalse(s.renumber_out(20, 9, b"clash")); s.close()

    def test_peer_roundtrip_and_clear(self):
        s = self.store(); self.assertIsNone(s.load_peer(2)); s.save_peer(2, "Bravo", 20.5, 85.9, 1766000000, 7, 123.0, -90.0, 5.5)
        s.save_peer(2, "Bravo", 20.6, 85.9, 1766000060, 8, 130.0, -91.0, 5.0)
        self.assertEqual(s.load_peer(2), {"name": "Bravo", "lat": 20.6, "lon": 85.9, "pos_utc": 1766000060, "sats": 8, "last_seen": 130.0, "rssi": -91.0, "snr": 5.0})
        s.add("in", 1, 2, "B", "x", 1.0, "received"); s.clear_messages(); self.assertEqual(s.count(), 0); self.assertIsNotNone(s.load_peer(2)); s.close()

    def test_quarantine_is_reported_by_storage(self):
        (self.dir / "chat.db").write_bytes(b"garbage" * 500); s = self.store(); self.assertIsNotNone(s.quarantined); self.assertEqual(s.load_recent(), []); s.close()


class FlakyFs(LocalFileSystem):
    def __init__(self, root): super().__init__(root); self.fail = False; self.appends = 0
    def append_text(self, rel, text):
        if self.fail: raise OSError("SD card removed")
        self.appends += 1; super().append_text(rel, text)


def fix(lat=20.3, lon=85.8, utc=None, valid=True):
    if not valid: return NO_FIX
    return GpsFix(True, lat, lon, 45.25, 31.7, 90.0, 8, 1.1, utc or datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone.utc))


class LoggerTests(Tmp):
    def logger(self, fs=None, **kw):
        self.fs = fs or LocalFileSystem(self.dir); return LocationLogger(self.fs, "NODE_01", log=self.log, **kw)
    def rows(self, day="2026-12-20"): return list(csv.reader(io.StringIO((self.dir / "logs" / f"{day}.csv").read_text())))

    def test_columns_header_and_own_row_format(self):
        lg = self.logger(); lg.tick(1.0, fix()); lg.flush(); r = self.rows()
        self.assertEqual(tuple(r[0]), COLUMNS); self.assertEqual(r[1], ["2026-12-20T10:00:00Z", "NODE_01", "gps", "20.3000000", "85.8000000", "45.2", "31.7", "8", "1.1", "", "", ""])
        self.assertNotIn("\r", (self.dir / "logs" / "2026-12-20.csv").read_text())

    def test_own_position_every_10_seconds_only_with_a_valid_fix(self):
        lg = self.logger()
        for _ in range(35): lg.tick(1.0, fix())
        lg.flush(); self.assertEqual(len(self.rows()) - 1, 4)          # t=1 (first), 11, 21, 31
        lg2 = self.logger(); 
        for _ in range(60): lg2.tick(1.0, fix(valid=False))
        lg2.flush(); self.assertEqual(lg2.rows_buffered + lg2.rows_written, 0)   # an invalid fix produces no rows at all
        lg2.tick(1.0, fix()); self.assertEqual(lg2.rows_buffered, 1)    # as soon as a fix exists it is logged

    def test_peer_rows_have_blank_unavailable_fields_and_signal_values(self):
        lg = self.logger(); lg.log_peer("NODE_02", 1766224800, 20.5, 85.9, 7, -92.25, 7.5, 4242); lg.flush(); row = self.rows("2025-12-20")[1]
        self.assertEqual(row, ["2025-12-20T10:00:00Z", "NODE_02", "lora", "20.5000000", "85.9000000", "", "", "7", "", "-92.2", "7.5", "4242"])

    def test_flush_is_batched_and_closing_flushes(self):
        fs = FlakyFs(self.dir); lg = self.logger(fs, flush_interval_s=30)
        for _ in range(25): lg.tick(1.0, fix())
        self.assertEqual((fs.appends, lg.rows_buffered), (0, 3)); lg.tick(6.0, fix()); self.assertEqual(fs.appends, 1); self.assertEqual(lg.rows_buffered, 0)
        lg.tick(1.0, fix()); lg.close(); self.assertEqual(lg.rows_buffered, 0)

    def test_existing_file_is_appended_without_a_second_header(self):
        lg = self.logger(); lg.tick(1.0, fix()); lg.close(); lg = self.logger(); lg.tick(1.0, fix(utc=datetime(2026, 12, 20, 11, 0, tzinfo=timezone.utc))); lg.close()
        r = self.rows(); self.assertEqual(len(r), 3); self.assertEqual(sum(1 for x in r if x[0] == "utc_time"), 1)

    def test_files_roll_over_at_utc_midnight(self):
        lg = self.logger()
        lg.tick(10.0, fix(utc=datetime(2026, 12, 20, 23, 59, 55, tzinfo=timezone.utc))); lg.tick(10.0, fix(utc=datetime(2026, 12, 21, 0, 0, 5, tzinfo=timezone.utc))); lg.close()
        self.assertEqual(sorted(p.name for p in (self.dir / "logs").glob("*.csv")), ["2026-12-20.csv", "2026-12-21.csv"]); self.assertEqual(lg.files(), ["2026-12-20.csv", "2026-12-21.csv"])
        self.assertTrue(lg.usage_bytes() > 100)

    def test_write_failure_keeps_rows_retries_and_logs_once(self):
        fs = FlakyFs(self.dir); lg = self.logger(fs); fs.fail = True
        for _ in range(3): lg.tick(11.0, fix()); lg.flush()
        self.assertEqual(lg.rows_buffered, 3); self.assertEqual(sum(1 for l, _ in self.logs if l == "ERROR"), 1); self.assertIn("SD card", lg.last_error)
        fs.fail = False; self.assertTrue(lg.flush()); self.assertEqual((lg.rows_buffered, lg.rows_written, lg.last_error), (0, 3, "")); self.assertEqual(len(self.rows()) - 1, 3)
        self.assertTrue(any("recovered" in m for _, m in self.logs))

    def test_buffer_is_bounded_when_storage_stays_broken(self):
        fs = FlakyFs(self.dir); lg = self.logger(fs, max_buffer=5); fs.fail = True
        for _ in range(12): lg.tick(11.0, fix())
        self.assertEqual((lg.rows_buffered, lg.dropped), (5, 7))

    def test_disabled_setting_logs_nothing(self):
        on = [False]; lg = self.logger(enabled=lambda: on[0])
        lg.tick(11.0, fix()); lg.log_peer("NODE_02", 1766224800, 1.0, 2.0, 5, -90, 5, 1); self.assertEqual(lg.rows_buffered, 0)
        on[0] = True; lg.tick(11.0, fix()); self.assertEqual(lg.rows_buffered, 1)

    def test_filesystem_refuses_path_escape(self):
        fs = LocalFileSystem(self.dir)
        with self.assertRaises(ValueError): fs.path("../outside.txt")


if __name__ == "__main__":
    unittest.main()
