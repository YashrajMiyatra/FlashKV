import unittest
from flashkv.server import FlashKVServer


class TestStringAtomicCommands(unittest.TestCase):
    def setUp(self):
        self.server = FlashKVServer(enable_aof=False)
        self.store = self.server.store

    def test_append_getdel_getset(self):
        self.assertEqual(self.store.append("greeting", "Hello"), 5)
        self.assertEqual(self.store.append("greeting", " World"), 11)
        self.assertEqual(self.store.get("greeting"), "Hello World")

        old = self.store.getset("greeting", "Updated")
        self.assertEqual(old, "Hello World")
        self.assertEqual(self.store.get("greeting"), "Updated")

        popped = self.store.getdel("greeting")
        self.assertEqual(popped, "Updated")
        self.assertIsNone(self.store.get("greeting"))
        self.assertIsNone(self.store.getdel("greeting"))

    def test_wrongtype_guards(self):
        self.store.rpush("mylist", "x")
        with self.assertRaises(TypeError):
            self.store.append("mylist", "y")
        with self.assertRaises(TypeError):
            self.store.getdel("mylist")
        with self.assertRaises(TypeError):
            self.store.getset("mylist", "z")

    def test_server_resp_commands(self):
        self.assertEqual(self.server.execute_command(["APPEND", "k", "abc"]), b":3\r\n")
        self.assertEqual(self.server.execute_command(["GETSET", "k", "xyz"]), b"$3\r\nabc\r\n")
        self.assertEqual(self.server.execute_command(["GETDEL", "k"]), b"$3\r\nxyz\r\n")
        self.assertEqual(self.server.execute_command(["GET", "k"]), b"$-1\r\n")


if __name__ == "__main__":
    unittest.main()
