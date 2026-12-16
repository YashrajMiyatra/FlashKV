import unittest
from flashkv.server import FlashKVServer


class TestStreams(unittest.TestCase):
    def setUp(self):
        self.server = FlashKVServer(enable_aof=False)
        self.store = self.server.store

    def test_xadd_auto_and_explicit_ids(self):
        id1 = self.store.xadd("events", "1000-0", {"user": "alice", "action": "login"})
        self.assertEqual(id1, "1000-0")

        id2 = self.store.xadd("events", "*", {"user": "bob", "action": "signup"})
        self.assertIn("-", id2)
        self.assertEqual(self.store.xlen("events"), 2)

        # Reject non-monotonic ID
        with self.assertRaises(ValueError):
            self.store.xadd("events", "500-0", {"k": "v"})

        # Reject 0-0
        with self.assertRaises(ValueError):
            self.store.xadd("events2", "0-0", {"k": "v"})

    def test_xrange_xrevrange_maxlen_and_xdel(self):
        self.store.xadd("log", "100-0", {"msg": "a"}, maxlen=2)
        self.store.xadd("log", "200-0", {"msg": "b"}, maxlen=2)
        self.store.xadd("log", "300-0", {"msg": "c"}, maxlen=2)

        self.assertEqual(self.store.xlen("log"), 2)
        fwd = self.store.xrange("log", "-", "+")
        self.assertEqual([eid for eid, _ in fwd], ["200-0", "300-0"])

        rev = self.store.xrevrange("log", "300-0", "200-0", count=1)
        self.assertEqual([eid for eid, _ in rev], ["300-0"])

        deleted = self.store.xdel("log", "200-0", "missing")
        self.assertEqual(deleted, 1)
        self.assertEqual(self.store.xlen("log"), 1)

    def test_server_resp_stream_commands(self):
        res1 = self.server.execute_command(["XADD", "s1", "10-1", "temp", "22.5"])
        self.assertEqual(res1, b"$4\r\n10-1\r\n")

        res2 = self.server.execute_command(["XLEN", "s1"])
        self.assertEqual(res2, b":1\r\n")

        res3 = self.server.execute_command(["XRANGE", "s1", "-", "+"])
        self.assertIn(b"10-1", res3)
        self.assertIn(b"22.5", res3)

        res4 = self.server.execute_command(["XDEL", "s1", "10-1"])
        self.assertEqual(res4, b":1\r\n")


if __name__ == "__main__":
    unittest.main()
