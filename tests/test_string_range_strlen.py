import unittest

from flashkv.server import FlashKVServer


class TestStringRangeStrlen(unittest.TestCase):
    def setUp(self):
        self.server = FlashKVServer(enable_aof=False)

    def test_strlen_getrange_setrange(self):
        self.assertEqual(self.server.execute_command(["STRLEN", "missing"]), b":0\r\n")
        self.assertEqual(self.server.execute_command(["GETRANGE", "missing", "0", "-1"]), b"$0\r\n\r\n")

        self.server.execute_command(["SET", "msg", "Hello World"])
        self.assertEqual(self.server.execute_command(["STRLEN", "msg"]), b":11\r\n")
        self.assertEqual(self.server.execute_command(["GETRANGE", "msg", "0", "4"]), b"$5\r\nHello\r\n")
        self.assertEqual(self.server.execute_command(["GETRANGE", "msg", "-5", "-1"]), b"$5\r\nWorld\r\n")

        self.assertEqual(self.server.execute_command(["SETRANGE", "msg", "6", "Redis"]), b":11\r\n")
        self.assertEqual(self.server.execute_command(["GET", "msg"]), b"$11\r\nHello Redis\r\n")

        # Zero-byte padding when offset exceeds current length
        self.assertEqual(self.server.execute_command(["SETRANGE", "sparse", "4", "hi"]), b":6\r\n")
        self.assertEqual(self.server.execute_command(["STRLEN", "sparse"]), b":6\r\n")

    def test_errors_and_wrongtype(self):
        self.server.execute_command(["RPUSH", "lst", "a"])
        self.assertIn(b"WRONGTYPE", self.server.execute_command(["STRLEN", "lst"]))
        self.assertIn(b"WRONGTYPE", self.server.execute_command(["GETRANGE", "lst", "0", "1"]))
        self.assertIn(b"WRONGTYPE", self.server.execute_command(["SETRANGE", "lst", "0", "x"]))
        self.assertIn(b"-ERR", self.server.execute_command(["SETRANGE", "k", "-1", "x"]))
        self.assertIn(b"-ERR", self.server.execute_command(["STRLEN"]))


if __name__ == "__main__":
    unittest.main()
