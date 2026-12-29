import unittest
from flashkv.server import FlashKVServer


class TestHashServerCommands(unittest.TestCase):
    def setUp(self):
        self.server = FlashKVServer(enable_aof=False)

    def test_hexists_hlen_hkeys_hvals(self):
        self.server.execute_command(["HSET", "user:1", "name", "alice", "role", "admin"])

        self.assertEqual(self.server.execute_command(["HEXISTS", "user:1", "name"]), b":1\r\n")
        self.assertEqual(self.server.execute_command(["HEXISTS", "user:1", "missing"]), b":0\r\n")
        self.assertEqual(self.server.execute_command(["HLEN", "user:1"]), b":2\r\n")
        self.assertEqual(self.server.execute_command(["HLEN", "nokey"]), b":0\r\n")

        keys_resp = self.server.execute_command(["HKEYS", "user:1"])
        self.assertIn(b"name", keys_resp)
        self.assertIn(b"role", keys_resp)

        vals_resp = self.server.execute_command(["HVALS", "user:1"])
        self.assertIn(b"alice", vals_resp)
        self.assertIn(b"admin", vals_resp)


if __name__ == "__main__":
    unittest.main()
