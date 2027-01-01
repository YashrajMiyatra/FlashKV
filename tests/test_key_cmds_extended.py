import unittest

from flashkv.server import FlashKVServer


class TestKeyCmdsExtended(unittest.TestCase):
    def setUp(self):
        self.server = FlashKVServer(enable_aof=False)

    def test_touch_and_unlink(self):
        self.server.execute_command(["SET", "k1", "v1"])
        self.server.execute_command(["SET", "k2", "v2"])

        self.assertEqual(self.server.execute_command(["TOUCH", "k1", "k2", "missing"]), b":2\r\n")
        self.assertEqual(self.server.execute_command(["UNLINK", "k1", "missing"]), b":1\r\n")
        self.assertEqual(self.server.execute_command(["GET", "k1"]), b"$-1\r\n")
        self.assertIn(b"-ERR", self.server.execute_command(["TOUCH"]))
        self.assertIn(b"-ERR", self.server.execute_command(["UNLINK"]))

    def test_renamenx(self):
        self.server.execute_command(["SET", "src", "hello"])
        self.assertEqual(self.server.execute_command(["RENAMENX", "src", "dst"]), b":1\r\n")
        self.assertEqual(self.server.execute_command(["GET", "dst"]), b"$5\r\nhello\r\n")
        self.assertEqual(self.server.execute_command(["GET", "src"]), b"$-1\r\n")

        self.server.execute_command(["SET", "other", "world"])
        self.assertEqual(self.server.execute_command(["RENAMENX", "dst", "other"]), b":0\r\n")
        self.assertEqual(self.server.execute_command(["RENAMENX", "dst", "dst"]), b":0\r\n")
        self.assertIn(b"-ERR no such key", self.server.execute_command(["RENAMENX", "nokey", "x"]))


if __name__ == "__main__":
    unittest.main()
