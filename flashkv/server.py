"""
FlashKV Async TCP Server.
Handles client connections, command routing, RESP responses, and metrics.
"""

import asyncio
import json
import os
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .aof import AOFManager
from .protocol import (
    RESPReader,
    encode_array,
    encode_bulk_string,
    encode_error,
    encode_int,
    encode_simple_string,
    encode_value,
)
from .store import DataStore
from .vector import VectorManager
from .pubsub import PubSubBroker

MUTATING_COMMANDS = {
    "SET", "DEL", "EXPIRE", "PEXPIRE", "PERSIST", "INCR", "DECR", "INCRBY", "DECRBY",
    "MSET", "FLUSHDB", "LPUSH", "RPUSH", "LPOP", "RPOP", "HSET", "HDEL", "SADD", "SREM",
    "VADD", "VDEL"
}


class FlashKVServer:
    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 6379,
        aof_path: str = "flashkv.aof",
        enable_aof: bool = True,
    ) -> None:
        self.host = host
        self.port = port
        self.store = DataStore()
        self.vectors = VectorManager()
        self.pubsub = PubSubBroker()
        self.aof = AOFManager(filepath=aof_path, enabled=enable_aof)

        self.start_time = time.time()
        self.connected_clients: Set[asyncio.StreamWriter] = set()
        self.total_connections = 0
        self.commands_processed = 0
        self._running = False
        self._server: Optional[asyncio.AbstractServer] = None
        self._cleanup_task: Optional[asyncio.Task] = None

    def dump_state_for_aof(self) -> List[List[str]]:
        """Dumps entire current database state into a list of replayable commands."""
        commands: List[List[str]] = []
        now = time.time()

        for key, entry in self.store._data.items():
            if entry.is_expired(now):
                continue
            if entry.data_type == "string":
                cmd = ["SET", key, str(entry.value)]
                if entry.expires_at:
                    ttl_sec = max(int(entry.expires_at - now), 1)
                    cmd.extend(["EX", str(ttl_sec)])
                commands.append(cmd)
            elif entry.data_type == "list":
                for val in entry.value:
                    commands.append(["RPUSH", key, str(val)])
            elif entry.data_type == "hash":
                for f, v in entry.value.items():
                    commands.append(["HSET", key, str(f), str(v)])
            elif entry.data_type == "set":
                for m in entry.value:
                    commands.append(["SADD", key, str(m)])

        # Dump vectors
        for idx in self.vectors.indexes.values():
            for vid, vec in idx.vectors.items():
                vec_str = ",".join(str(x) for x in vec)
                cmd = ["VADD", idx.name, vid, vec_str]
                meta = idx.metadata.get(vid)
                if meta:
                    cmd.append(json.dumps(meta))
                commands.append(cmd)

        return commands

    def replay_startup(self) -> None:
        """Replay AOF log on startup."""
        if self.aof.enabled:
            replayed = self.aof.replay(self.execute_command)
            if replayed > 0:
                print(f"[*] Replayed {replayed} commands from AOF log.")

    def execute_command(self, parts: List[str]) -> bytes:
        """Executes a single parsed command array and returns the encoded RESP response."""
        if not parts:
            return encode_error("empty command")

        cmd = parts[0].upper()
        args = parts[1:]
        self.commands_processed += 1
        self.store.stats["total_commands"] += 1

        try:
            # ---------------- Basic / Server ---------------- #
            if cmd == "PING":
                if args:
                    return encode_bulk_string(" ".join(args))
                return encode_simple_string("PONG")

            elif cmd == "ECHO":
                if not args:
                    return encode_error("wrong number of arguments for 'echo' command")
                return encode_bulk_string(" ".join(args))

            elif cmd == "COMMAND":
                # redis-cli runs COMMAND on connect
                return encode_array([])

            elif cmd == "INFO":
                uptime = int(time.time() - self.start_time)
                info_lines = [
                    "# Server",
                    "flashkv_version:1.0.0",
                    f"uptime_in_seconds:{uptime}",
                    f"connected_clients:{len(self.connected_clients)}",
                    f"total_connections_received:{self.total_connections}",
                    f"total_commands_processed:{self.commands_processed}",
                    "# Keyspace",
                    f"db0:keys={self.store.dbsize()},expires={len([e for e in self.store._data.values() if e.expires_at])}",
                    f"keyspace_hits:{self.store.stats['keyspace_hits']}",
                    f"keyspace_misses:{self.store.stats['keyspace_misses']}",
                    f"expired_keys:{self.store.stats['expired_keys']}",
                    "# Vectors",
                    f"vector_indexes:{len(self.vectors.indexes)}",
                    f"total_vectors:{self.vectors.count()}",
                    "# Persistence",
                    f"aof_enabled:{1 if self.aof.enabled else 0}",
                ]
                return encode_bulk_string("\r\n".join(info_lines) + "\r\n")

            # ---------------- Key / TTL ---------------- #
            elif cmd == "GET":
                if len(args) != 1:
                    return encode_error("wrong number of arguments for 'get' command")
                val = self.store.get(args[0])
                return encode_bulk_string(val)

            elif cmd == "SET":
                if len(args) < 2:
                    return encode_error("wrong number of arguments for 'set' command")
                key, val = args[0], args[1]
                ex, px, nx, xx = None, None, False, False
                i = 2
                while i < len(args):
                    opt = args[i].upper()
                    if opt == "EX" and i + 1 < len(args):
                        ex = float(args[i + 1])
                        i += 2
                    elif opt == "PX" and i + 1 < len(args):
                        px = float(args[i + 1])
                        i += 2
                    elif opt == "NX":
                        nx = True
                        i += 1
                    elif opt == "XX":
                        xx = True
                        i += 1
                    else:
                        i += 1
                ok = self.store.set(key, val, ex=ex, px=px, nx=nx, xx=xx)
                if not ok:
                    return encode_bulk_string(None)
                if self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_simple_string("OK")

            elif cmd == "APPEND":
                if len(args) != 2:
                    return encode_error("wrong number of arguments for 'append' command")
                new_len = self.store.append(args[0], args[1])
                if self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(new_len)

            elif cmd == "GETDEL":
                if len(args) != 1:
                    return encode_error("wrong number of arguments for 'getdel' command")
                val = self.store.getdel(args[0])
                if val is not None and self.aof.enabled:
                    self.aof.append_command(["DEL", args[0]])
                return encode_bulk_string(val)

            elif cmd == "GETSET":
                if len(args) != 2:
                    return encode_error("wrong number of arguments for 'getset' command")
                old_val = self.store.getset(args[0], args[1])
                if self.aof.enabled:
                    self.aof.append_command(["SET", args[0], args[1]])
                return encode_bulk_string(old_val)

            elif cmd == "GETEX":
                if not args:
                    return encode_error("wrong number of arguments for 'getex' command")
                key = args[0]
                ex = px = exat = pxat = None
                persist = False
                i = 1
                while i < len(args):
                    opt = args[i].upper()
                    if opt in ("EX", "PX", "EXAT", "PXAT"):
                        if i + 1 >= len(args):
                            return encode_error("syntax error")
                        val_num = float(args[i + 1])
                        if opt == "EX":
                            ex = val_num
                        elif opt == "PX":
                            px = val_num
                        elif opt == "EXAT":
                            exat = val_num
                        else:
                            pxat = val_num
                        i += 2
                    elif opt == "PERSIST":
                        persist = True
                        i += 1
                    else:
                        return encode_error("syntax error")

                val = self.store.getex(key, ex=ex, px=px, exat=exat, pxat=pxat, persist=persist)
                if val is not None and self.aof.enabled:
                    if persist:
                        self.aof.append_command(["PERSIST", key])
                    elif ex is not None:
                        self.aof.append_command(["EXPIRE", key, str(ex)])
                    elif px is not None:
                        self.aof.append_command(["PEXPIRE", key, str(px)])
                    elif exat is not None:
                        rel_ms = max(1, int((exat - time.time()) * 1000))
                        self.aof.append_command(["PEXPIRE", key, str(rel_ms)])
                    elif pxat is not None:
                        rel_ms = max(1, int(pxat - time.time() * 1000))
                        self.aof.append_command(["PEXPIRE", key, str(rel_ms)])
                return encode_bulk_string(val)

            elif cmd == "STRLEN":
                if len(args) != 1:
                    return encode_error("wrong number of arguments for 'strlen' command")
                try:
                    return encode_int(self.store.strlen(args[0]))
                except TypeError as e:
                    return encode_error(str(e))

            elif cmd == "GETRANGE":
                if len(args) != 3:
                    return encode_error("wrong number of arguments for 'getrange' command")
                try:
                    res = self.store.getrange(args[0], int(args[1]), int(args[2]))
                except (ValueError, TypeError) as e:
                    return encode_error(str(e))
                return encode_bulk_string(res)

            elif cmd == "SETRANGE":
                if len(args) != 3:
                    return encode_error("wrong number of arguments for 'setrange' command")
                try:
                    length = self.store.setrange(args[0], int(args[1]), args[2])
                except (ValueError, TypeError) as e:
                    return encode_error(str(e))
                if self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(length)

            elif cmd == "DEL":
                if not args:
                    return encode_error("wrong number of arguments for 'del' command")
                count = self.store.delete(*args)
                if count > 0 and self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(count)

            elif cmd == "EXISTS":
                if not args:
                    return encode_error("wrong number of arguments for 'exists' command")
                return encode_int(self.store.exists(*args))

            elif cmd == "EXPIRE":
                if len(args) != 2:
                    return encode_error("wrong number of arguments for 'expire' command")
                ok = self.store.expire(args[0], float(args[1]))
                if ok and self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(1 if ok else 0)

            elif cmd == "PEXPIRE":
                if len(args) != 2:
                    return encode_error("wrong number of arguments for 'pexpire' command")
                ok = self.store.expire(args[0], float(args[1]) / 1000.0)
                if ok and self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(1 if ok else 0)

            elif cmd == "TTL":
                if len(args) != 1:
                    return encode_error("wrong number of arguments for 'ttl' command")
                return encode_int(self.store.ttl(args[0]))

            elif cmd == "PTTL":
                if len(args) != 1:
                    return encode_error("wrong number of arguments for 'pttl' command")
                return encode_int(self.store.pttl(args[0]))

            elif cmd == "PERSIST":
                if len(args) != 1:
                    return encode_error("wrong number of arguments for 'persist' command")
                ok = self.store.persist(args[0])
                if ok and self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(1 if ok else 0)

            elif cmd == "TYPE":
                if len(args) != 1:
                    return encode_error("wrong number of arguments for 'type' command")
                return encode_simple_string(self.store.get_type(args[0]))

            elif cmd == "KEYS":
                pattern = args[0] if args else "*"
                matched = self.store.keys(pattern)
                return encode_array(matched)

            elif cmd == "DBSIZE":
                return encode_int(self.store.dbsize())

            elif cmd == "FLUSHDB":
                self.store.flushdb()
                if self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_simple_string("OK")

            elif cmd == "UNLINK":
                if not args:
                    return encode_error("wrong number of arguments for 'unlink' command")
                count = self.store.unlink(*args)
                if count > 0 and self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(count)

            elif cmd == "TOUCH":
                if not args:
                    return encode_error("wrong number of arguments for 'touch' command")
                return encode_int(self.store.touch(*args))

            elif cmd == "RENAMENX":
                if len(args) != 2:
                    return encode_error("wrong number of arguments for 'renamenx' command")
                try:
                    res = self.store.renamenx(args[0], args[1])
                except KeyError as e:
                    return encode_error(str(e).strip("'"))
                if res == 1 and self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(res)

            elif cmd in ("INCR", "DECR"):
                if len(args) != 1:
                    return encode_error(f"wrong number of arguments for '{cmd.lower()}' command")
                delta = 1 if cmd == "INCR" else -1
                val = self.store.incrby(args[0], delta)
                if self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(val)

            elif cmd in ("INCRBY", "DECRBY"):
                if len(args) != 2:
                    return encode_error(f"wrong number of arguments for '{cmd.lower()}' command")
                delta = int(args[1]) * (1 if cmd == "INCRBY" else -1)
                val = self.store.incrby(args[0], delta)
                if self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(val)

            elif cmd == "MGET":
                if not args:
                    return encode_error("wrong number of arguments for 'mget' command")
                return encode_array(self.store.mget(*args))

            elif cmd == "MSET":
                if len(args) < 2 or len(args) % 2 != 0:
                    return encode_error("wrong number of arguments for 'mset' command")
                mapping = {args[i]: args[i + 1] for i in range(0, len(args), 2)}
                self.store.mset(mapping)
                if self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_simple_string("OK")

            # ---------------- Lists ---------------- #
            elif cmd == "LPUSH":
                if len(args) < 2:
                    return encode_error("wrong number of arguments for 'lpush' command")
                length = self.store.lpush(args[0], *args[1:])
                if self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(length)

            elif cmd == "RPUSH":
                if len(args) < 2:
                    return encode_error("wrong number of arguments for 'rpush' command")
                length = self.store.rpush(args[0], *args[1:])
                if self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(length)

            elif cmd == "LPOP":
                if len(args) != 1:
                    return encode_error("wrong number of arguments for 'lpop' command")
                item = self.store.lpop(args[0])
                if item is not None and self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_bulk_string(item)

            elif cmd == "RPOP":
                if len(args) != 1:
                    return encode_error("wrong number of arguments for 'rpop' command")
                item = self.store.rpop(args[0])
                if item is not None and self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_bulk_string(item)

            elif cmd == "LLEN":
                if len(args) != 1:
                    return encode_error("wrong number of arguments for 'llen' command")
                return encode_int(self.store.llen(args[0]))

            elif cmd == "LRANGE":
                if len(args) != 3:
                    return encode_error("wrong number of arguments for 'lrange' command")
                items = self.store.lrange(args[0], int(args[1]), int(args[2]))
                return encode_array(items)

            elif cmd == "RPOPLPUSH":
                if len(args) != 2:
                    return encode_error("wrong number of arguments for 'rpoplpush' command")
                item = self.store.rpoplpush(args[0], args[1])
                if item is not None and self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_bulk_string(item)

            elif cmd == "LMOVE":
                if len(args) != 4:
                    return encode_error("wrong number of arguments for 'lmove' command")
                try:
                    item = self.store.lmove(args[0], args[1], args[2], args[3])
                except (ValueError, TypeError) as e:
                    return encode_error(str(e))
                if item is not None and self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_bulk_string(item)

            elif cmd == "LTRIM":
                if len(args) != 3:
                    return encode_error("wrong number of arguments for 'ltrim' command")
                try:
                    self.store.ltrim(args[0], int(args[1]), int(args[2]))
                except (ValueError, TypeError) as e:
                    return encode_error(str(e))
                if self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_simple_string("OK")

            elif cmd == "LSET":
                if len(args) != 3:
                    return encode_error("wrong number of arguments for 'lset' command")
                try:
                    self.store.lset(args[0], int(args[1]), args[2])
                except (ValueError, TypeError) as e:
                    return encode_error(str(e))
                if self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_simple_string("OK")

            elif cmd == "LREM":
                if len(args) != 3:
                    return encode_error("wrong number of arguments for 'lrem' command")
                try:
                    removed = self.store.lrem(args[0], int(args[1]), args[2])
                except (ValueError, TypeError) as e:
                    return encode_error(str(e))
                if removed > 0 and self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(removed)

            elif cmd == "LINDEX":
                if len(args) != 2:
                    return encode_error("wrong number of arguments for 'lindex' command")
                try:
                    item = self.store.lindex(args[0], int(args[1]))
                except (ValueError, TypeError) as e:
                    return encode_error(str(e))
                return encode_bulk_string(item)

            elif cmd == "LINSERT":
                if len(args) != 4:
                    return encode_error("wrong number of arguments for 'linsert' command")
                try:
                    res = self.store.linsert(args[0], args[1], args[2], args[3])
                except (ValueError, TypeError) as e:
                    return encode_error(str(e))
                if res > 0 and self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(res)

            # ---------------- Hashes ---------------- #
            elif cmd == "HSET":
                if len(args) < 3:
                    return encode_error("wrong number of arguments for 'hset' command")
                key = args[0]
                pairs = args[1:]
                if len(pairs) % 2 != 0:
                    return encode_error("wrong number of arguments for 'hset' command")
                mapping = {pairs[i]: pairs[i + 1] for i in range(0, len(pairs), 2)}
                count = self.store.hset(key, mapping)
                if self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(count)

            elif cmd == "HGET":
                if len(args) != 2:
                    return encode_error("wrong number of arguments for 'hget' command")
                return encode_bulk_string(self.store.hget(args[0], args[1]))

            elif cmd == "HGETALL":
                if len(args) != 1:
                    return encode_error("wrong number of arguments for 'hgetall' command")
                return encode_value(self.store.hgetall(args[0]))

            elif cmd == "HDEL":
                if len(args) < 2:
                    return encode_error("wrong number of arguments for 'hdel' command")
                count = self.store.hdel(args[0], *args[1:])
                if count > 0 and self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(count)

            elif cmd == "HMGET":
                if len(args) < 2:
                    return encode_error("wrong number of arguments for 'hmget' command")
                vals = self.store.hmget(args[0], *args[1:])
                return encode_array(vals)

            elif cmd == "HSETNX":
                if len(args) != 3:
                    return encode_error("wrong number of arguments for 'hsetnx' command")
                res = self.store.hsetnx(args[0], args[1], args[2])
                if res == 1 and self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(res)

            elif cmd == "HSTRLEN":
                if len(args) != 2:
                    return encode_error("wrong number of arguments for 'hstrlen' command")
                return encode_int(self.store.hstrlen(args[0], args[1]))

            elif cmd == "HEXISTS":
                if len(args) != 2:
                    return encode_error("wrong number of arguments for 'hexists' command")
                return encode_int(1 if self.store.hexists(args[0], args[1]) else 0)

            elif cmd == "HLEN":
                if len(args) != 1:
                    return encode_error("wrong number of arguments for 'hlen' command")
                return encode_int(self.store.hlen(args[0]))

            elif cmd == "HKEYS":
                if len(args) != 1:
                    return encode_error("wrong number of arguments for 'hkeys' command")
                return encode_array(self.store.hkeys(args[0]))

            elif cmd == "HVALS":
                if len(args) != 1:
                    return encode_error("wrong number of arguments for 'hvals' command")
                return encode_array(self.store.hvals(args[0]))

            # ---------------- Sets ---------------- #
            elif cmd == "SADD":
                if len(args) < 2:
                    return encode_error("wrong number of arguments for 'sadd' command")
                count = self.store.sadd(args[0], *args[1:])
                if self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(count)

            elif cmd == "SMEMBERS":
                if len(args) != 1:
                    return encode_error("wrong number of arguments for 'smembers' command")
                return encode_array(self.store.smembers(args[0]))

            elif cmd == "SREM":
                if len(args) < 2:
                    return encode_error("wrong number of arguments for 'srem' command")
                count = self.store.srem(args[0], *args[1:])
                if count > 0 and self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(count)

            elif cmd == "SPOP":
                if len(args) not in (1, 2):
                    return encode_error("wrong number of arguments for 'spop' command")
                count = int(args[1]) if len(args) == 2 else None
                res = self.store.spop(args[0], count=count)
                if isinstance(res, list):
                    if res and self.aof.enabled:
                        self.aof.append_command(["SREM", args[0], *res])
                    return encode_array(res)
                if res is not None and self.aof.enabled:
                    self.aof.append_command(["SREM", args[0], res])
                return encode_bulk_string(res)

            elif cmd == "SRANDMEMBER":
                if len(args) not in (1, 2):
                    return encode_error("wrong number of arguments for 'srandmember' command")
                count = int(args[1]) if len(args) == 2 else None
                res = self.store.srandmember(args[0], count=count)
                if isinstance(res, list):
                    return encode_array(res)
                return encode_bulk_string(res)

            elif cmd == "SCARD":
                if len(args) != 1:
                    return encode_error("wrong number of arguments for 'scard' command")
                return encode_int(self.store.scard(args[0]))

            elif cmd == "SISMEMBER":
                if len(args) != 2:
                    return encode_error("wrong number of arguments for 'sismember' command")
                return encode_int(self.store.sismember(args[0], args[1]))

            elif cmd == "SMISMEMBER":
                if len(args) < 2:
                    return encode_error("wrong number of arguments for 'smismember' command")
                return encode_array(self.store.smismember(args[0], *args[1:]))

            elif cmd == "SMOVE":
                if len(args) != 3:
                    return encode_error("wrong number of arguments for 'smove' command")
                moved = self.store.smove(args[0], args[1], args[2])
                if moved == 1 and args[0] != args[1] and self.aof.enabled:
                    self.aof.append_command(["SREM", args[0], args[2]])
                    self.aof.append_command(["SADD", args[1], args[2]])
                return encode_int(moved)

            elif cmd == "SINTER":
                if len(args) < 1:
                    return encode_error("wrong number of arguments for 'sinter' command")
                return encode_array(self.store.sinter(*args))

            elif cmd == "SINTERCARD":
                if len(args) < 2:
                    return encode_error("wrong number of arguments for 'sintercard' command")
                numkeys = int(args[0])
                if numkeys < 1:
                    return encode_error("numkeys should be greater than 0")
                if len(args) < 1 + numkeys:
                    return encode_error("Number of keys can't be greater than number of args")
                keys = args[1:1 + numkeys]
                limit = 0
                extra = args[1 + numkeys:]
                if extra:
                    if len(extra) == 2 and extra[0].upper() == "LIMIT":
                        limit = int(extra[1])
                    else:
                        return encode_error("syntax error")
                return encode_int(self.store.sintercard(*keys, limit=limit))

            elif cmd == "SUNION":
                if len(args) < 1:
                    return encode_error("wrong number of arguments for 'sunion' command")
                return encode_array(self.store.sunion(*args))

            elif cmd == "SDIFF":
                if len(args) < 1:
                    return encode_error("wrong number of arguments for 'sdiff' command")
                return encode_array(self.store.sdiff(*args))

            # ---------------- Vector Engine ---------------- #
            elif cmd == "VADD":
                # VADD <index> <id> <dim1,dim2,...> [metadata_json]
                if len(args) < 3:
                    return encode_error("Usage: VADD <index> <id> <v1,v2,v3,...> [metadata_json]")
                index_name, vid, vec_raw = args[0], args[1], args[2]
                try:
                    vector = [float(x.strip()) for x in vec_raw.split(",")]
                except ValueError:
                    return encode_error("invalid vector components; expected comma-separated floats")

                meta = None
                if len(args) >= 4:
                    try:
                        meta = json.loads(" ".join(args[3:]))
                    except json.JSONDecodeError:
                        return encode_error("invalid JSON metadata")

                idx = self.vectors.get_or_create(index_name, dimension=len(vector))
                idx.add(vid, vector, meta)
                if self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_simple_string("OK")

            elif cmd == "VSEARCH":
                # VSEARCH <index> <query_v1,query_v2,...> [top_k=10] [metric=cosine|euclidean]
                if len(args) < 2:
                    return encode_error("Usage: VSEARCH <index> <q1,q2,...> [k=10] [metric=cosine|euclidean]")
                index_name, vec_raw = args[0], args[1]
                top_k = int(args[2]) if len(args) >= 3 else 10
                metric = args[3] if len(args) >= 4 else "cosine"

                idx = self.vectors.get(index_name)
                if idx is None:
                    return encode_array([])

                try:
                    query = [float(x.strip()) for x in vec_raw.split(",")]
                except ValueError:
                    return encode_error("invalid query vector; expected comma-separated floats")

                matches = idx.search(query, top_k=top_k, metric=metric)
                # Format as array of nested arrays: [[id, score, meta_json], ...]
                resp_list = []
                for m in matches:
                    resp_list.append([m["id"], str(m["score"]), json.dumps(m["metadata"])])
                return encode_array(resp_list)

            elif cmd == "VDEL":
                if len(args) != 2:
                    return encode_error("Usage: VDEL <index> <id>")
                idx = self.vectors.get(args[0])
                if not idx:
                    return encode_int(0)
                ok = idx.delete(args[1])
                if ok and self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(1 if ok else 0)

            elif cmd == "VINFO":
                if len(args) != 1:
                    return encode_error("Usage: VINFO <index>")
                idx = self.vectors.get(args[0])
                if not idx:
                    return encode_bulk_string(None)
                return encode_bulk_string(json.dumps(idx.info()))

            elif cmd == "VLIST":
                return encode_bulk_string(json.dumps(self.vectors.list_indexes()))

            # ---------------- Sorted Sets ---------------- #
            elif cmd == "ZADD":
                if len(args) < 3 or (len(args) - 1) % 2 != 0:
                    return encode_error("wrong number of arguments for 'zadd' command")
                key = args[0]
                mapping: Dict[str, float] = {}
                for i in range(1, len(args), 2):
                    mapping[args[i + 1]] = float(args[i])
                added = self.store.zadd(key, mapping)
                if self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(added)

            elif cmd == "ZREM":
                if len(args) < 2:
                    return encode_error("wrong number of arguments for 'zrem' command")
                removed = self.store.zrem(args[0], *args[1:])
                if removed > 0 and self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(removed)

            elif cmd == "ZSCORE":
                if len(args) != 2:
                    return encode_error("wrong number of arguments for 'zscore' command")
                score = self.store.zscore(args[0], args[1])
                return encode_bulk_string(str(score) if score is not None else None)

            elif cmd == "ZCARD":
                if len(args) != 1:
                    return encode_error("wrong number of arguments for 'zcard' command")
                return encode_int(self.store.zcard(args[0]))

            elif cmd == "ZRANK":
                if len(args) != 2:
                    return encode_error("wrong number of arguments for 'zrank' command")
                rank = self.store.zrank(args[0], args[1])
                if rank is None:
                    return encode_bulk_string(None)
                return encode_int(rank)

            elif cmd == "ZREVRANK":
                if len(args) != 2:
                    return encode_error("wrong number of arguments for 'zrevrank' command")
                rank = self.store.zrevrank(args[0], args[1])
                if rank is None:
                    return encode_bulk_string(None)
                return encode_int(rank)

            elif cmd == "ZMSCORE":
                if len(args) < 2:
                    return encode_error("wrong number of arguments for 'zmscore' command")
                scores = self.store.zmscore(args[0], *args[1:])
                return encode_array([str(s) if s is not None else None for s in scores])

            elif cmd == "ZINCRBY":
                if len(args) != 3:
                    return encode_error("wrong number of arguments for 'zincrby' command")
                new_score = self.store.zincrby(args[0], float(args[1]), args[2])
                if self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_bulk_string(str(new_score))

            elif cmd == "ZRANGE":
                if len(args) not in (3, 4):
                    return encode_error("wrong number of arguments for 'zrange' command")
                withscores = len(args) == 4 and args[3].upper() == "WITHSCORES"
                items = self.store.zrange(args[0], int(args[1]), int(args[2]), withscores=withscores)
                return encode_array([str(x) for x in items])

            elif cmd == "ZREVRANGE":
                if len(args) not in (3, 4):
                    return encode_error("wrong number of arguments for 'zrevrange' command")
                withscores = len(args) == 4 and args[3].upper() == "WITHSCORES"
                items = self.store.zrevrange(args[0], int(args[1]), int(args[2]), withscores=withscores)
                return encode_array([str(x) for x in items])

            elif cmd == "ZRANGEBYSCORE":
                if len(args) not in (3, 4):
                    return encode_error("wrong number of arguments for 'zrangebyscore' command")
                withscores = len(args) == 4 and args[3].upper() == "WITHSCORES"
                items = self.store.zrangebyscore(args[0], args[1], args[2], withscores=withscores)
                return encode_array([str(x) for x in items])

            elif cmd == "ZCOUNT":
                if len(args) != 3:
                    return encode_error("wrong number of arguments for 'zcount' command")
                return encode_int(self.store.zcount(args[0], args[1], args[2]))

            elif cmd == "ZREMRANGEBYSCORE":
                if len(args) != 3:
                    return encode_error("wrong number of arguments for 'zremrangebyscore' command")
                removed = self.store.zremrangebyscore(args[0], args[1], args[2])
                if removed > 0 and self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(removed)

            # ---------------- Pub/Sub ---------------- #
            elif cmd == "PUBLISH":
                if len(args) != 2:
                    return encode_error("wrong number of arguments for 'publish' command")
                delivered = self.pubsub.publish(args[0], args[1])
                return encode_int(delivered)

            elif cmd == "PUBSUB":
                if not args:
                    return encode_error("wrong number of arguments for 'pubsub' command")
                subcmd = args[0].upper()
                if subcmd == "CHANNELS":
                    pattern = args[1] if len(args) > 1 else "*"
                    return encode_array(self.pubsub.channels(pattern))
                elif subcmd == "NUMSUB":
                    flat: List[Any] = []
                    for ch, cnt in self.pubsub.numsub(*args[1:]):
                        flat.append(ch)
                        flat.append(str(cnt))
                    return encode_array(flat)
                elif subcmd == "NUMPAT":
                    return encode_int(self.pubsub.numpat())
                else:
                    return encode_error(f"unknown subcommand '{subcmd}' for 'pubsub'")

            # ---------------- Streams ---------------- #
            elif cmd == "XADD":
                if len(args) < 4:
                    return encode_error("wrong number of arguments for 'xadd' command")
                key = args[0]
                idx = 1
                maxlen: Optional[int] = None
                if args[idx].upper() == "MAXLEN" and idx + 1 < len(args):
                    maxlen = int(args[idx + 1])
                    idx += 2
                entry_id = args[idx]
                kv_args = args[idx + 1 :]
                if not kv_args or len(kv_args) % 2 != 0:
                    return encode_error("wrong number of arguments for 'xadd' command")
                fields = {kv_args[i]: kv_args[i + 1] for i in range(0, len(kv_args), 2)}
                assigned_id = self.store.xadd(key, entry_id, fields, maxlen=maxlen)
                if self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_bulk_string(assigned_id)

            elif cmd == "XLEN":
                if len(args) != 1:
                    return encode_error("wrong number of arguments for 'xlen' command")
                return encode_int(self.store.xlen(args[0]))

            elif cmd == "XRANGE":
                if len(args) < 3:
                    return encode_error("wrong number of arguments for 'xrange' command")
                count = int(args[4]) if len(args) >= 5 and args[3].upper() == "COUNT" else None
                entries = self.store.xrange(args[0], args[1], args[2], count=count)
                return encode_value(
                    [[eid, [k_or_v for pair in f.items() for k_or_v in pair]] for eid, f in entries]
                )

            elif cmd == "XREVRANGE":
                if len(args) < 3:
                    return encode_error("wrong number of arguments for 'xrevrange' command")
                count = int(args[4]) if len(args) >= 5 and args[3].upper() == "COUNT" else None
                entries = self.store.xrevrange(args[0], args[1], args[2], count=count)
                return encode_value(
                    [[eid, [k_or_v for pair in f.items() for k_or_v in pair]] for eid, f in entries]
                )

            elif cmd == "XDEL":
                if len(args) < 2:
                    return encode_error("wrong number of arguments for 'xdel' command")
                deleted = self.store.xdel(args[0], *args[1:])
                if deleted > 0 and self.aof.enabled:
                    self.aof.append_command(parts)
                return encode_int(deleted)

            # ---------------- AOF Management ---------------- #
            elif cmd == "BGREWRITEAOF":
                success = self.aof.rewrite(self.dump_state_for_aof)
                if success:
                    return encode_simple_string("Background append only file rewriting started")
                return encode_error("AOF persistence is disabled")

            else:
                return encode_error(f"unknown command `{cmd}`")

        except (ValueError, TypeError) as e:
            return encode_error(str(e))
        except Exception as e:
            return encode_error(f"internal server error: {str(e)}")

    async def handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self.connected_clients.add(writer)
        self.total_connections += 1
        resp_reader = RESPReader()

        try:
            while self._running:
                data = await reader.read(4096)
                if not data:
                    break

                resp_reader.feed(data)
                while True:
                    ok, command = resp_reader.read_one()
                    if not ok:
                        break

                    if isinstance(command, list):
                        cmd_parts = [str(x) for x in command]
                    elif isinstance(command, str):
                        cmd_parts = [command]
                    else:
                        continue

                    response = self.execute_command(cmd_parts)
                    writer.write(response)
                    await writer.drain()

        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            self.connected_clients.discard(writer)
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def _active_expire_loop(self) -> None:
        """Periodic background task to prune expired keys."""
        while self._running:
            try:
                await asyncio.sleep(1.0)
                self.store.purge_expired()
            except asyncio.CancelledError:
                break
            except Exception:
                pass

    async def start(self) -> None:
        self._running = True
        self.replay_startup()
        self._server = await asyncio.start_server(
            self.handle_client, self.host, self.port
        )
        self._cleanup_task = asyncio.create_task(self._active_expire_loop())
        addr = self._server.sockets[0].getsockname()
        print(f"[+] FlashKV Redis Engine listening on {addr[0]}:{addr[1]}")

    async def stop(self) -> None:
        self._running = False
        if self._cleanup_task:
            self._cleanup_task.cancel()
        for writer in list(self.connected_clients):
            try:
                writer.close()
            except Exception:
                pass
        if self._server:
            self._server.close()
            await self._server.wait_closed()
        self.aof.close()
        print("[*] FlashKV Engine stopped.")
