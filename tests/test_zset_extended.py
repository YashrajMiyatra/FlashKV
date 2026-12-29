import unittest
from flashkv.server import FlashKVServer


class TestZSetExtendedCommands(unittest.TestCase):
    def setUp(self):
        self.server = FlashKVServer(enable_aof=False)

    def test_zrevrank_and_zmscore(self):
        self.server.execute_command(["ZADD", "lb", "10", "alice", "30", "bob", "20", "carol"])

        self.assertEqual(self.server.execute_command(["ZREVRANK", "lb", "bob"]), b":0\r\n")
        self.assertEqual(self.server.execute_command(["ZREVRANK", "lb", "alice"]), b":2\r\n")
        self.assertEqual(self.server.execute_command(["ZREVRANK", "lb", "nobody"]), b"$-1\r\n")

        resp = self.server.execute_command(["ZMSCORE", "lb", "bob", "nobody", "alice"])
        self.assertEqual(resp, b"*3\r\n$4\r\n30.0\r\n$-1\r\n$4\r\n10.0\r\n")

        self.server.execute_command(["SET", "s", "1"])
        err = self.server.execute_command(["ZMSCORE", "s", "a"])
        self.assertTrue(err.startswith(b"-ERR WRONGTYPE"))


if __name__ == "__main__":
    unittest.main()
