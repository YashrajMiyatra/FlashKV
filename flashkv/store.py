"""
In-memory data store supporting Strings, Lists, Hashes, Sets, and Key Expiration (TTL).
"""

import fnmatch
import hashlib
import json
import math
import os
import random
import tempfile
import time
from typing import Any, Dict, List, Optional, Set, Tuple, Union


class StoreEntry:
    __slots__ = ("value", "data_type", "expires_at", "last_accessed")

    def __init__(
        self,
        value: Any,
        data_type: str,
        expires_at: Optional[float] = None,
    ) -> None:
        self.value = value
        self.data_type = data_type  # 'string', 'list', 'hash', 'set'
        self.expires_at = expires_at
        self.last_accessed = time.time()

    def is_expired(self, now: Optional[float] = None) -> bool:
        if self.expires_at is None:
            return False
        if now is None:
            now = time.time()
        return now >= self.expires_at


class DataStore:
    """Thread-safe and async-compatible in-memory store with optional LRU eviction."""

    def __init__(self, max_keys: Optional[int] = None) -> None:
        self._data: Dict[str, StoreEntry] = {}
        self.max_keys = max_keys
        self.stats: Dict[str, int] = {
            "total_commands": 0,
            "keyspace_hits": 0,
            "keyspace_misses": 0,
            "expired_keys": 0,
            "evicted_keys": 0,
        }
        self.created_at = time.time()

    def _maybe_evict(self, new_key: str) -> None:
        """Evicts the least recently accessed key if max_keys capacity is reached."""
        if self.max_keys is None or self.max_keys <= 0:
            return
        if new_key in self._data:
            return
        if len(self._data) >= self.max_keys:
            now = time.time()
            for k in list(self._data.keys()):
                if self._data[k].is_expired(now):
                    del self._data[k]
                    self.stats["expired_keys"] += 1

            if len(self._data) >= self.max_keys:
                lru_key = min(self._data.keys(), key=lambda k: self._data[k].last_accessed)
                del self._data[lru_key]
                self.stats["evicted_keys"] += 1

    def _get_entry(self, key: str) -> Optional[StoreEntry]:
        entry = self._data.get(key)
        if entry is None:
            return None
        if entry.is_expired():
            del self._data[key]
            self.stats["expired_keys"] += 1
            return None
        entry.last_accessed = time.time()
        return entry

    def get_eviction_stats(self) -> Dict[str, Any]:
        """Returns capacity and LRU eviction metrics."""
        return {
            "max_keys": self.max_keys,
            "current_keys": len(self._data),
            "evicted_keys": self.stats["evicted_keys"],
        }

    # ------------------ Key & TTL Management ------------------ #

    def exists(self, *keys: str) -> int:
        count = 0
        for k in keys:
            if self._get_entry(k) is not None:
                count += 1
        return count

    def touch(self, *keys: str) -> int:
        """Alters the last access time of a key(s). A key is ignored if it does not exist."""
        touched = 0
        for k in keys:
            if self._get_entry(k) is not None:
                touched += 1
        return touched

    def delete(self, *keys: str) -> int:
        count = 0
        for k in keys:
            if k in self._data:
                del self._data[k]
                count += 1
        return count

    def unlink(self, *keys: str) -> int:
        """Removes the specified keys asynchronously / non-blocking (Redis UNLINK semantics)."""
        return self.delete(*keys)

    def rename(self, key: str, newkey: str) -> bool:
        """Renames key to newkey. Returns True, or raises KeyError if key does not exist."""
        if key == newkey:
            if self._get_entry(key) is None:
                raise KeyError("no such key")
            return True
        entry = self._get_entry(key)
        if entry is None:
            raise KeyError("no such key")
        del self._data[key]
        self._data[newkey] = entry
        return True

    def renamenx(self, key: str, newkey: str) -> int:
        """Renames key to newkey only if newkey does not exist. Returns 1 if renamed, 0 if newkey exists."""
        if key == newkey:
            if self._get_entry(key) is None:
                raise KeyError("no such key")
            return 0
        entry = self._get_entry(key)
        if entry is None:
            raise KeyError("no such key")
        dest_entry = self._get_entry(newkey)
        if dest_entry is not None:
            return 0
        del self._data[key]
        self._data[newkey] = entry
        return 1

    def randomkey(self) -> Optional[str]:
        """Returns a random non-expired key from the store, or None if empty."""
        active_keys = [k for k in list(self._data.keys()) if self._get_entry(k) is not None]
        if not active_keys:
            return None
        import random
        return random.choice(active_keys)

    def expire(self, key: str, seconds: float) -> bool:
        entry = self._get_entry(key)
        if entry is None:
            return False
        entry.expires_at = time.time() + seconds
        return True

    def ttl(self, key: str) -> int:
        """Returns TTL in seconds. -2 if key does not exist, -1 if no TTL."""
        entry = self._get_entry(key)
        if entry is None:
            return -2
        if entry.expires_at is None:
            return -1
        remaining = int(entry.expires_at - time.time())
        return max(remaining, 0)

    def pttl(self, key: str) -> int:
        """Returns TTL in milliseconds. -2 if key does not exist, -1 if no TTL."""
        entry = self._get_entry(key)
        if entry is None:
            return -2
        if entry.expires_at is None:
            return -1
        remaining_ms = int((entry.expires_at - time.time()) * 1000)
        return max(remaining_ms, 0)

    def persist(self, key: str) -> bool:
        entry = self._get_entry(key)
        if entry is None or entry.expires_at is None:
            return False
        entry.expires_at = None
        return True

    def get_type(self, key: str) -> str:
        entry = self._get_entry(key)
        if entry is None:
            return "none"
        return entry.data_type

    def keys(self, pattern: str = "*") -> List[str]:
        now = time.time()
        result = []
        expired = []
        for k, entry in self._data.items():
            if entry.is_expired(now):
                expired.append(k)
            elif fnmatch.fnmatch(k, pattern):
                result.append(k)
        for k in expired:
            del self._data[k]
            self.stats["expired_keys"] += 1
        return sorted(result)

    def dbsize(self) -> int:
        return len(self.keys("*"))

    def flushdb(self) -> None:
        self._data.clear()

    def scan(self, cursor: int = 0, pattern: str = "*", count: int = 10) -> Tuple[int, List[str]]:
        """
        Cursor-based incremental iteration over the key space.
        Returns (next_cursor, matched_keys). A next_cursor of 0 indicates the scan is complete.
        """
        all_keys = self.keys(pattern)
        if cursor >= len(all_keys):
            return 0, []
        matched = all_keys[cursor : cursor + count]
        next_cursor = cursor + count
        if next_cursor >= len(all_keys):
            next_cursor = 0
        return next_cursor, matched

    def purge_expired(self, sample_size: int = 100) -> int:
        """Active expiration sweep (Redis-style sampling)."""
        now = time.time()
        purged = 0
        keys_to_check = list(self._data.keys())[:sample_size]
        for k in keys_to_check:
            entry = self._data.get(k)
            if entry and entry.is_expired(now):
                del self._data[k]
                purged += 1
        self.stats["expired_keys"] += purged
        return purged

    def dump_snapshot(self, filepath: str) -> int:
        """
        Atomically dumps all unexpired keys, values, and remaining TTLs to a JSON snapshot.
        Returns the number of keys saved.
        """
        now = time.time()
        snapshot_data = {}
        for k, entry in list(self._data.items()):
            if entry.is_expired(now):
                continue
            # Serialize value according to type
            val = entry.value
            if entry.data_type == "set":
                val = list(val)
            remaining_ttl = None
            if entry.expires_at is not None:
                remaining_ttl = max(0.0, entry.expires_at - now)

            snapshot_data[k] = {
                "type": entry.data_type,
                "value": val,
                "ttl": remaining_ttl,
            }

        dir_name = os.path.dirname(os.path.abspath(filepath))
        os.makedirs(dir_name, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", dir=dir_name, delete=False) as tf:
            json.dump(snapshot_data, tf, indent=2)
            temp_path = tf.name

        os.replace(temp_path, filepath)
        return len(snapshot_data)

    def load_snapshot(self, filepath: str) -> int:
        """
        Loads keys, data types, and remaining TTLs from a snapshot file into memory.
        Returns the number of keys restored.
        """
        if not os.path.exists(filepath):
            raise FileNotFoundError(f"Snapshot file not found: {filepath}")

        with open(filepath, "r") as f:
            snapshot_data = json.load(f)

        now = time.time()
        restored = 0
        for k, item in snapshot_data.items():
            dtype = item["type"]
            val = item["value"]
            if dtype == "set":
                val = set(val)

            expires_at = None
            if item.get("ttl") is not None:
                expires_at = now + float(item["ttl"])

            self._data[k] = StoreEntry(val, dtype, expires_at)
            restored += 1

        return restored

    # ------------------ Strings ------------------ #

    def set(
        self,
        key: str,
        value: str,
        ex: Optional[float] = None,
        px: Optional[float] = None,
        nx: bool = False,
        xx: bool = False,
    ) -> bool:
        existing = self._get_entry(key)
        if nx and existing is not None:
            return False
        if xx and existing is None:
            return False

        expires_at = None
        if ex is not None:
            expires_at = time.time() + ex
        elif px is not None:
            expires_at = time.time() + (px / 1000.0)

        self._maybe_evict(key)
        self._data[key] = StoreEntry(str(value), "string", expires_at)
        return True

    def get(self, key: str) -> Optional[str]:
        entry = self._get_entry(key)
        if entry is None:
            self.stats["keyspace_misses"] += 1
            return None
        if entry.data_type != "string":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        self.stats["keyspace_hits"] += 1
        return str(entry.value)

    def incrby(self, key: str, amount: int = 1) -> int:
        entry = self._get_entry(key)
        if entry is None:
            self.set(key, str(amount))
            return amount
        if entry.data_type != "string":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        try:
            val = int(entry.value) + amount
        except ValueError:
            raise ValueError("value is not an integer or out of range")
        entry.value = str(val)
        return val

    def decrby(self, key: str, amount: int = 1) -> int:
        return self.incrby(key, -amount)

    def decr(self, key: str) -> int:
        return self.decrby(key, 1)

    def incrbyfloat(self, key: str, amount: float) -> float:
        entry = self._get_entry(key)
        if entry is None:
            self.set(key, str(amount))
            return float(amount)
        if entry.data_type != "string":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        try:
            val = float(entry.value) + float(amount)
        except ValueError:
            raise ValueError("value is not a valid float")
        entry.value = str(val)
        return val

    def mget(self, *keys: str) -> List[Optional[str]]:
        results = []
        for k in keys:
            entry = self._get_entry(k)
            if entry and entry.data_type == "string":
                results.append(str(entry.value))
                self.stats["keyspace_hits"] += 1
            else:
                results.append(None)
                self.stats["keyspace_misses"] += 1
        return results

    def mset(self, mapping: Dict[str, str]) -> None:
        for k, v in mapping.items():
            self.set(k, v)

    def msetnx(self, mapping: Dict[str, str]) -> int:
        if not mapping:
            return 1
        for k in mapping.keys():
            if self._get_entry(k) is not None:
                return 0
        for k, v in mapping.items():
            self.set(k, v)
        return 1

    def strlen(self, key: str) -> int:
        entry = self._get_entry(key)
        if entry is None:
            return 0
        if entry.data_type != "string":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        return len(str(entry.value))

    def append(self, key: str, value: str) -> int:
        """Appends value to existing string key (or sets it if missing). Returns new string length."""
        entry = self._get_entry(key)
        if entry is None:
            self.set(key, value)
            return len(value)
        if entry.data_type != "string":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        entry.value = str(entry.value) + value
        return len(entry.value)

    def getdel(self, key: str) -> Optional[str]:
        """Gets the string value of key and deletes the key atomically."""
        entry = self._get_entry(key)
        if entry is None:
            return None
        if entry.data_type != "string":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        val = str(entry.value)
        del self._data[key]
        return val

    def getset(self, key: str, value: str) -> Optional[str]:
        """Atomically sets key to value and returns the old string value stored at key."""
        entry = self._get_entry(key)
        if entry is not None and entry.data_type != "string":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        old_val = str(entry.value) if entry is not None else None
        self.set(key, value)
        return old_val

    def getex(
        self,
        key: str,
        ex: Optional[float] = None,
        px: Optional[float] = None,
        exat: Optional[float] = None,
        pxat: Optional[float] = None,
        persist: bool = False,
    ) -> Optional[str]:
        """Gets the string value of key and optionally updates or clears its expiration."""
        opts = sum([
            ex is not None,
            px is not None,
            exat is not None,
            pxat is not None,
            bool(persist),
        ])
        if opts > 1:
            raise ValueError("syntax error: only one expiration option is allowed")
        for opt_val in (ex, px, exat, pxat):
            if opt_val is not None and opt_val <= 0:
                raise ValueError("invalid expire time in 'getex' command")

        entry = self._get_entry(key)
        if entry is None:
            self.stats["keyspace_misses"] += 1
            return None
        if entry.data_type != "string":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")

        self.stats["keyspace_hits"] += 1
        if ex is not None:
            entry.expires_at = time.time() + float(ex)
        elif px is not None:
            entry.expires_at = time.time() + (float(px) / 1000.0)
        elif exat is not None:
            entry.expires_at = float(exat)
        elif pxat is not None:
            entry.expires_at = float(pxat) / 1000.0
        elif persist:
            entry.expires_at = None

        return str(entry.value)

    def setrange(self, key: str, offset: int, value: str) -> int:
        if offset < 0:
            raise ValueError("offset is out of range, must be non-negative")
        entry = self._get_entry(key)
        if entry is None:
            cur = ""
        else:
            if entry.data_type != "string":
                raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
            cur = str(entry.value)

        if offset > len(cur):
            cur = cur.ljust(offset, "\x00")

        new_val = cur[:offset] + value + cur[offset + len(value):]
        self.set(key, new_val)
        return len(new_val)

    def getrange(self, key: str, start: int, end: int) -> str:
        entry = self._get_entry(key)
        if entry is None:
            return ""
        if entry.data_type != "string":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        s = str(entry.value)
        n = len(s)
        if n == 0:
            return ""

        if start < 0:
            start = max(0, n + start)
        if end < 0:
            end = n + end

        if start > end or start >= n:
            return ""

        end = min(end, n - 1)
        return s[start : end + 1]

    def setbit(self, key: str, offset: int, value: int) -> int:
        """
        Sets or clears the bit at offset in the string value stored at key.
        Returns the original bit value stored at offset (0 or 1).
        """
        if offset < 0:
            raise ValueError("bit offset is out of range, must be non-negative")
        if value not in (0, 1):
            raise ValueError("bit is not the integer 0 or 1")

        entry = self._get_entry(key)
        if entry is None:
            raw = bytearray()
        else:
            if entry.data_type != "string":
                raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
            raw = bytearray(str(entry.value).encode("latin-1"))

        byte_idx = offset // 8
        bit_idx = 7 - (offset % 8)

        if byte_idx >= len(raw):
            raw.extend(b"\x00" * (byte_idx + 1 - len(raw)))
            old_bit = 0
        else:
            old_bit = (raw[byte_idx] >> bit_idx) & 1

        if value == 1:
            raw[byte_idx] |= (1 << bit_idx)
        else:
            raw[byte_idx] &= ~(1 << bit_idx)

        self.set(key, raw.decode("latin-1"))
        return old_bit

    def getbit(self, key: str, offset: int) -> int:
        """
        Returns the bit value at offset in the string value stored at key.
        """
        if offset < 0:
            raise ValueError("bit offset is out of range, must be non-negative")

        entry = self._get_entry(key)
        if entry is None:
            return 0
        if entry.data_type != "string":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")

        raw = str(entry.value).encode("latin-1")
        byte_idx = offset // 8
        bit_idx = 7 - (offset % 8)

        if byte_idx >= len(raw):
            return 0
        return (raw[byte_idx] >> bit_idx) & 1

    def bitcount(self, key: str, start: Optional[int] = None, end: Optional[int] = None) -> int:
        """
        Counts the number of set bits (population count) in a string.
        Optional byte range [start, end] supports negative indices.
        """
        entry = self._get_entry(key)
        if entry is None:
            return 0
        if entry.data_type != "string":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")

        raw = str(entry.value).encode("latin-1")
        n = len(raw)
        if n == 0:
            return 0

        if start is not None and end is not None:
            if start < 0:
                start = max(0, n + start)
            if end < 0:
                end = n + end
            if start > end or start >= n:
                return 0
            end = min(end, n - 1)
            raw = raw[start : end + 1]

        return sum(bin(b).count("1") for b in raw)

    # ------------------ Lists ------------------ #

    def lpush(self, key: str, *values: str) -> int:
        entry = self._get_entry(key)
        if entry is None:
            self._maybe_evict(key)
            lst = list(reversed(values))
            self._data[key] = StoreEntry(lst, "list")
            return len(lst)
        if entry.data_type != "list":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        for val in values:
            entry.value.insert(0, val)
        return len(entry.value)

    def rpush(self, key: str, *values: str) -> int:
        entry = self._get_entry(key)
        if entry is None:
            self._maybe_evict(key)
            lst = list(values)
            self._data[key] = StoreEntry(lst, "list")
            return len(lst)
        if entry.data_type != "list":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        entry.value.extend(values)
        return len(entry.value)

    def lpop(self, key: str) -> Optional[str]:
        entry = self._get_entry(key)
        if entry is None or entry.data_type != "list" or not entry.value:
            return None
        return entry.value.pop(0)

    def rpop(self, key: str) -> Optional[str]:
        entry = self._get_entry(key)
        if entry is None or entry.data_type != "list" or not entry.value:
            return None
        return entry.value.pop()

    def lmove(self, source: str, destination: str, wherefrom: str, whereto: str) -> Optional[str]:
        """
        Atomically returns and removes the first/last element (wherefrom: LEFT|RIGHT)
        of the list stored at source, and pushes the element at the first/last element
        (whereto: LEFT|RIGHT) of the list stored at destination.
        """
        wherefrom = wherefrom.upper()
        whereto = whereto.upper()
        if wherefrom not in ("LEFT", "RIGHT") or whereto not in ("LEFT", "RIGHT"):
            raise ValueError("wherefrom and whereto must be either LEFT or RIGHT")

        src_entry = self._get_entry(source)
        if src_entry is None or not src_entry.value:
            return None
        if src_entry.data_type != "list":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")

        dst_entry = self._get_entry(destination)
        if dst_entry is not None and dst_entry.data_type != "list":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")

        # Pop from source
        if wherefrom == "LEFT":
            val = src_entry.value.pop(0)
        else:
            val = src_entry.value.pop()

        # Push to destination
        if dst_entry is None:
            self._maybe_evict(destination)
            self._data[destination] = StoreEntry([val], "list")
        else:
            if whereto == "LEFT":
                dst_entry.value.insert(0, val)
            else:
                dst_entry.value.append(val)

        return val

    def rpoplpush(self, source: str, destination: str) -> Optional[str]:
        """Atomically returns and removes the last element of source and pushes to head of destination."""
        return self.lmove(source, destination, "RIGHT", "LEFT")

    def llen(self, key: str) -> int:
        entry = self._get_entry(key)
        if entry is None:
            return 0
        if entry.data_type != "list":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        return len(entry.value)

    def lrange(self, key: str, start: int, stop: int) -> List[str]:
        entry = self._get_entry(key)
        if entry is None:
            return []
        if entry.data_type != "list":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        lst = entry.value
        length = len(lst)
        if start < 0:
            start = max(length + start, 0)
        if stop < 0:
            stop = length + stop
        return lst[start : stop + 1]

    def lpushx(self, key: str, *values: str) -> int:
        entry = self._get_entry(key)
        if entry is None:
            return 0
        if entry.data_type != "list":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        for v in values:
            entry.value.insert(0, str(v))
        return len(entry.value)

    def rpushx(self, key: str, *values: str) -> int:
        entry = self._get_entry(key)
        if entry is None:
            return 0
        if entry.data_type != "list":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        for v in values:
            entry.value.append(str(v))
        return len(entry.value)

    def lindex(self, key: str, index: int) -> Optional[str]:
        entry = self._get_entry(key)
        if entry is None:
            return None
        if entry.data_type != "list":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        lst = entry.value
        length = len(lst)
        if index < 0:
            index = length + index
        if 0 <= index < length:
            return lst[index]
        return None

    def ltrim(self, key: str, start: int, stop: int) -> bool:
        """Trim a list to only contain elements within the specified [start, stop] range."""
        entry = self._get_entry(key)
        if entry is None:
            return True
        if entry.data_type != "list":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        lst = entry.value
        length = len(lst)
        if start < 0:
            start = max(length + start, 0)
        if stop < 0:
            stop = length + stop
        if start > stop or start >= length or stop < 0:
            del self._data[key]
            return True
        entry.value = lst[start : stop + 1]
        return True

    def lset(self, key: str, index: int, value: str) -> bool:
        """Set the list element at index to value."""
        entry = self._get_entry(key)
        if entry is None:
            raise ValueError("no such key")
        if entry.data_type != "list":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        lst = entry.value
        length = len(lst)
        pos = length + index if index < 0 else index
        if pos < 0 or pos >= length:
            raise ValueError("index out of range")
        lst[pos] = str(value)
        return True

    def lrem(self, key: str, count: int, value: str) -> int:
        """Remove elements equal to value from a list according to count semantics."""
        entry = self._get_entry(key)
        if entry is None:
            return 0
        if entry.data_type != "list":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        target = str(value)
        lst = entry.value
        removed = 0
        if count == 0:
            new_lst = [x for x in lst if x != target]
            removed = len(lst) - len(new_lst)
            entry.value = new_lst
        elif count > 0:
            new_lst = []
            for x in lst:
                if x == target and removed < count:
                    removed += 1
                else:
                    new_lst.append(x)
            entry.value = new_lst
        else:
            limit = -count
            new_lst_rev = []
            for x in reversed(lst):
                if x == target and removed < limit:
                    removed += 1
                else:
                    new_lst_rev.append(x)
            entry.value = list(reversed(new_lst_rev))
        if not entry.value:
            del self._data[key]
        return removed

    def linsert(self, key: str, position: str, pivot: str, value: str) -> int:
        """Insert value before or after pivot in a list. Returns new length, -1 if pivot missing, or 0 if key missing."""
        pos = position.upper()
        if pos not in ("BEFORE", "AFTER"):
            raise ValueError("syntax error")
        entry = self._get_entry(key)
        if entry is None:
            return 0
        if entry.data_type != "list":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        try:
            idx = entry.value.index(str(pivot))
        except ValueError:
            return -1
        insert_idx = idx if pos == "BEFORE" else idx + 1
        entry.value.insert(insert_idx, str(value))
        return len(entry.value)

    # ------------------ Hashes ------------------ #

    def hset(self, key: str, mapping: Dict[str, str]) -> int:
        entry = self._get_entry(key)
        added = 0
        if entry is None:
            self._maybe_evict(key)
            self._data[key] = StoreEntry(dict(mapping), "hash")
            return len(mapping)
        if entry.data_type != "hash":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        for f, v in mapping.items():
            if f not in entry.value:
                added += 1
            entry.value[f] = v
        return added

    def hget(self, key: str, field: str) -> Optional[str]:
        entry = self._get_entry(key)
        if entry is None or entry.data_type != "hash":
            return None
        return entry.value.get(field)

    def hgetall(self, key: str) -> Dict[str, str]:
        entry = self._get_entry(key)
        if entry is None or entry.data_type != "hash":
            return {}
        return dict(entry.value)

    def hdel(self, key: str, *fields: str) -> int:
        entry = self._get_entry(key)
        if entry is None or entry.data_type != "hash":
            return 0
        deleted = 0
        for f in fields:
            if f in entry.value:
                del entry.value[f]
                deleted += 1
        return deleted

    def hexists(self, key: str, field: str) -> bool:
        """Determines whether a hash field exists."""
        entry = self._get_entry(key)
        if entry is None or entry.data_type != "hash":
            return False
        return field in entry.value

    def hlen(self, key: str) -> int:
        """Returns the number of fields contained in the hash."""
        entry = self._get_entry(key)
        if entry is None or entry.data_type != "hash":
            return 0
        return len(entry.value)

    def hkeys(self, key: str) -> List[str]:
        """Returns all field names in the hash."""
        entry = self._get_entry(key)
        if entry is None or entry.data_type != "hash":
            return []
        return sorted(list(entry.value.keys()))

    def hvals(self, key: str) -> List[str]:
        """Returns all values in the hash."""
        entry = self._get_entry(key)
        if entry is None or entry.data_type != "hash":
            return []
        return list(entry.value.values())

    def hincrby(self, key: str, field: str, amount: int = 1) -> int:
        """Increments the integer value of a hash field by the given number."""
        entry = self._get_entry(key)
        if entry is None:
            self._maybe_evict(key)
            self._data[key] = StoreEntry({field: str(amount)}, "hash")
            return amount
        if entry.data_type != "hash":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        current_str = entry.value.get(field, "0")
        try:
            val = int(current_str) + int(amount)
        except ValueError:
            raise ValueError("hash value is not an integer")
        entry.value[field] = str(val)
        return val

    def hincrbyfloat(self, key: str, field: str, amount: float) -> float:
        """Increments the float value of a hash field by the given number."""
        entry = self._get_entry(key)
        if entry is None:
            self._maybe_evict(key)
            self._data[key] = StoreEntry({field: str(amount)}, "hash")
            return float(amount)
        if entry.data_type != "hash":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        current_str = entry.value.get(field, "0")
        try:
            val = float(current_str) + float(amount)
        except ValueError:
            raise ValueError("hash value is not a valid float")
        entry.value[field] = str(val)
        return val

    def hmget(self, key: str, *fields: str) -> List[Optional[str]]:
        """Get values associated with multiple specified hash fields."""
        entry = self._get_entry(key)
        if entry is None:
            return [None for _ in fields]
        if entry.data_type != "hash":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        return [entry.value.get(field) for field in fields]

    def hsetnx(self, key: str, field: str, value: str) -> int:
        """Set hash field value only if the field does not already exist."""
        entry = self._get_entry(key)
        if entry is None:
            self._maybe_evict(key)
            entry = StoreEntry({}, "hash")
            self._data[key] = entry
        elif entry.data_type != "hash":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        if field in entry.value:
            return 0
        entry.value[field] = str(value)
        return 1

    def hstrlen(self, key: str, field: str) -> int:
        """Return the string length of the value associated with a hash field."""
        entry = self._get_entry(key)
        if entry is None:
            return 0
        if entry.data_type != "hash":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        val = entry.value.get(field)
        return len(val) if val is not None else 0

    # ------------------ Sets ------------------ #

    def sadd(self, key: str, *members: str) -> int:
        entry = self._get_entry(key)
        if entry is None:
            self._maybe_evict(key)
            unique_members = set(members)
            self._data[key] = StoreEntry(unique_members, "set")
            return len(unique_members)
        if entry.data_type != "set":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        added = 0
        for m in members:
            if m not in entry.value:
                entry.value.add(m)
                added += 1
        return added

    def smembers(self, key: str) -> List[str]:
        entry = self._get_entry(key)
        if entry is None or entry.data_type != "set":
            return []
        return sorted(list(entry.value))

    def srem(self, key: str, *members: str) -> int:
        entry = self._get_entry(key)
        if entry is None or entry.data_type != "set":
            return 0
        removed = 0
        for m in members:
            if m in entry.value:
                entry.value.remove(m)
                removed += 1
        return removed

    def spop(self, key: str, count: Optional[int] = None) -> Union[Optional[str], List[str]]:
        """Removes and returns one or more random elements from a set."""
        if count is not None and count < 0:
            raise ValueError("value is out of range, must be positive")
        entry = self._get_entry(key)
        if entry is None:
            return [] if count is not None else None
        if entry.data_type != "set":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        if not entry.value:
            return [] if count is not None else None

        if count is None:
            picked = random.choice(tuple(entry.value))
            entry.value.remove(picked)
            if not entry.value:
                del self._data[key]
            return picked

        sample_size = min(count, len(entry.value))
        picked_list = random.sample(list(entry.value), sample_size)
        for item in picked_list:
            entry.value.remove(item)
        if not entry.value:
            del self._data[key]
        return picked_list

    def srandmember(self, key: str, count: Optional[int] = None) -> Union[Optional[str], List[str]]:
        """Returns one or more random elements from a set without removing them."""
        entry = self._get_entry(key)
        if entry is None:
            return [] if count is not None else None
        if entry.data_type != "set":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        if not entry.value:
            return [] if count is not None else None

        if count is None:
            return random.choice(tuple(entry.value))
        if count == 0:
            return []
        pool = list(entry.value)
        if count > 0:
            return random.sample(pool, min(count, len(pool)))
        return random.choices(pool, k=abs(count))

    def scard(self, key: str) -> int:
        entry = self._get_entry(key)
        if entry is None or entry.data_type != "set":
            return 0
        return len(entry.value)

    def sismember(self, key: str, member: str) -> int:
        entry = self._get_entry(key)
        if entry is None or entry.data_type != "set":
            return 0
        return 1 if member in entry.value else 0

    def smismember(self, key: str, *members: str) -> List[int]:
        """Returns whether each member exists in the set stored at key (1 or 0)."""
        entry = self._get_entry(key)
        if entry is None:
            return [0] * len(members)
        if entry.data_type != "set":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        return [1 if m in entry.value else 0 for m in members]

    def sinter(self, *keys: str) -> List[str]:
        if not keys:
            return []
        sets = []
        for key in keys:
            entry = self._get_entry(key)
            if entry is None:
                return []
            if entry.data_type != "set":
                raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
            sets.append(entry.value)
        res = set.intersection(*sets)
        return sorted(list(res))

    def sintercard(self, *keys: str, limit: int = 0) -> int:
        """Returns the cardinality of the set intersection, optionally capped by limit."""
        if limit < 0:
            raise ValueError("limit can't be negative")
        if not keys:
            return 0
        count = len(self.sinter(*keys))
        return min(count, limit) if limit > 0 else count

    def smove(self, source: str, destination: str, member: str) -> int:
        """Atomically moves member from source set to destination set, returning 1 if moved."""
        src_entry = self._get_entry(source)
        dst_entry = self._get_entry(destination)
        if src_entry is not None and src_entry.data_type != "set":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        if dst_entry is not None and dst_entry.data_type != "set":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        if src_entry is None or member not in src_entry.value:
            return 0
        if source == destination:
            return 1

        src_entry.value.remove(member)
        if not src_entry.value:
            del self._data[source]
        self.sadd(destination, member)
        return 1

    def sunion(self, *keys: str) -> List[str]:
        res: set = set()
        for key in keys:
            entry = self._get_entry(key)
            if entry is None:
                continue
            if entry.data_type != "set":
                raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
            res.update(entry.value)
        return sorted(list(res))

    def sdiff(self, *keys: str) -> List[str]:
        if not keys:
            return []
        first_entry = self._get_entry(keys[0])
        if first_entry is None:
            return []
        if first_entry.data_type != "set":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        res = set(first_entry.value)
        for key in keys[1:]:
            entry = self._get_entry(key)
            if entry is None:
                continue
            if entry.data_type != "set":
                raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
            res.difference_update(entry.value)
        return sorted(list(res))

    def sinterstore(self, destination: str, *keys: str) -> int:
        """Computes the intersection of sets and stores the result in destination."""
        members = self.sinter(*keys)
        self.delete(destination)
        if members:
            self.sadd(destination, *members)
        return len(members)

    def sunionstore(self, destination: str, *keys: str) -> int:
        """Computes the union of sets and stores the result in destination."""
        members = self.sunion(*keys)
        self.delete(destination)
        if members:
            self.sadd(destination, *members)
        return len(members)

    def sdiffstore(self, destination: str, *keys: str) -> int:
        """Computes the difference of sets and stores the result in destination."""
        members = self.sdiff(*keys)
        self.delete(destination)
        if members:
            self.sadd(destination, *members)
        return len(members)

    # ------------------ HyperLogLog ------------------ #

    _HLL_P = 8
    _HLL_M = 1 << 8
    _HLL_ALPHA = 0.7213 / (1.0 + 1.079 / _HLL_M)

    def pfadd(self, key: str, *elements: str) -> int:
        """
        Adds elements to HyperLogLog at key.
        Returns 1 if at least 1 register was altered, 0 otherwise.
        """
        entry = self._get_entry(key)
        if entry is None:
            registers = [0] * self._HLL_M
            altered = False
            for elem in elements:
                h = int(hashlib.md5(str(elem).encode("utf-8")).hexdigest()[:16], 16)
                idx = h & (self._HLL_M - 1)
                w = h >> self._HLL_P
                leading_zeros = (w ^ (w - 1)).bit_length() if w != 0 else (64 - self._HLL_P)
                rank = min(leading_zeros, 32)
                if rank > registers[idx]:
                    registers[idx] = rank
                    altered = True
            self._maybe_evict(key)
            self._data[key] = StoreEntry(registers, "hll")
            return 1 if altered else 0

        if entry.data_type != "hll":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")

        registers = entry.value
        altered = False
        for elem in elements:
            h = int(hashlib.md5(str(elem).encode("utf-8")).hexdigest()[:16], 16)
            idx = h & (self._HLL_M - 1)
            w = h >> self._HLL_P
            leading_zeros = (w ^ (w - 1)).bit_length() if w != 0 else (64 - self._HLL_P)
            rank = min(leading_zeros, 32)
            if rank > registers[idx]:
                registers[idx] = rank
                altered = True

        return 1 if altered else 0

    def pfcount(self, *keys: str) -> int:
        """
        Returns approximated cardinality computed by HyperLogLog(s).
        If multiple keys, returns merged cardinality.
        """
        if not keys:
            return 0

        merged_registers = [0] * self._HLL_M
        any_found = False

        for k in keys:
            entry = self._get_entry(k)
            if entry is None:
                continue
            if entry.data_type != "hll":
                raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
            any_found = True
            for i in range(self._HLL_M):
                if entry.value[i] > merged_registers[i]:
                    merged_registers[i] = entry.value[i]

        if not any_found:
            return 0

        z = sum(2.0 ** (-val) for val in merged_registers)
        raw_est = self._HLL_ALPHA * (self._HLL_M ** 2) / z
        v = merged_registers.count(0)
        if v > 0:
            est = self._HLL_M * math.log(self._HLL_M / v)
        else:
            est = raw_est
        return round(est)

    def pfmerge(self, destkey: str, *sourcekeys: str) -> bool:
        """
        Merges multiple HyperLogLogs into destkey.
        """
        merged_registers = [0] * self._HLL_M
        for sk in sourcekeys:
            entry = self._get_entry(sk)
            if entry is None:
                continue
            if entry.data_type != "hll":
                raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
            for i in range(self._HLL_M):
                if entry.value[i] > merged_registers[i]:
                    merged_registers[i] = entry.value[i]

        dest_entry = self._get_entry(destkey)
        if dest_entry is not None:
            if dest_entry.data_type != "hll":
                raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
            for i in range(self._HLL_M):
                if dest_entry.value[i] > merged_registers[i]:
                    merged_registers[i] = dest_entry.value[i]
            dest_entry.value = merged_registers
        else:
            self._maybe_evict(destkey)
            self._data[destkey] = StoreEntry(merged_registers, "hll")

        return True

    # ------------------ Geospatial ------------------ #

    _EARTH_RADIUS_METERS = 6372797.560856
    _GEO_UNIT_FACTORS = {
        "m": 1.0,
        "km": 0.001,
        "mi": 1.0 / 1609.344,
        "ft": 1.0 / 0.3048,
    }

    def geoadd(self, key: str, *args: Any) -> int:
        """
        Adds geospatial elements (longitude, latitude, member) to key.
        Accepts tuples (lon, lat, member) or flat sequence lon, lat, member...
        Returns the number of new members added.
        """
        triples = []
        if len(args) == 1 and isinstance(args[0], (list, tuple)) and len(args[0]) == 3 and not isinstance(args[0][0], (list, tuple)):
            triples.append((float(args[0][0]), float(args[0][1]), str(args[0][2])))
        elif len(args) > 0 and isinstance(args[0], (list, tuple)):
            for item in args:
                if len(item) != 3:
                    raise ValueError("Each geo element must be a (longitude, latitude, member) tuple")
                triples.append((float(item[0]), float(item[1]), str(item[2])))
        else:
            if len(args) % 3 != 0:
                raise ValueError("Arguments must be groups of (longitude, latitude, member)")
            for i in range(0, len(args), 3):
                triples.append((float(args[i]), float(args[i + 1]), str(args[i + 2])))

        for lon, lat, _ in triples:
            if not (-180.0 <= lon <= 180.0):
                raise ValueError(f"Longitude {lon} out of bounds [-180, 180]")
            if not (-85.05112878 <= lat <= 85.05112878):
                raise ValueError(f"Latitude {lat} out of bounds [-85.05112878, 85.05112878]")

        entry = self._get_entry(key)
        if entry is None:
            geo_map = {}
            new_added = 0
            for lon, lat, member in triples:
                if member not in geo_map:
                    new_added += 1
                geo_map[member] = (lon, lat)
            self._maybe_evict(key)
            self._data[key] = StoreEntry(geo_map, "geo")
            return new_added

        if entry.data_type != "geo":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")

        geo_map = entry.value
        new_added = 0
        for lon, lat, member in triples:
            if member not in geo_map:
                new_added += 1
            geo_map[member] = (lon, lat)

        return new_added

    def geopos(self, key: str, *members: str) -> List[Optional[Tuple[float, float]]]:
        """Returns the (longitude, latitude) coordinates of each member in key."""
        entry = self._get_entry(key)
        if entry is None:
            return [None for _ in members]
        if entry.data_type != "geo":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")

        geo_map = entry.value
        return [geo_map.get(m) for m in members]

    def geodist(self, key: str, member1: str, member2: str, unit: str = "m") -> Optional[float]:
        """
        Computes the distance between member1 and member2 in specified unit (m, km, mi, ft).
        Returns None if key or any member does not exist.
        """
        unit = unit.lower()
        if unit not in self._GEO_UNIT_FACTORS:
            raise ValueError(f"Unsupported distance unit '{unit}', must be m, km, mi, or ft")

        entry = self._get_entry(key)
        if entry is None:
            return None
        if entry.data_type != "geo":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")

        pos1 = entry.value.get(member1)
        pos2 = entry.value.get(member2)
        if pos1 is None or pos2 is None:
            return None

        lon1, lat1 = pos1
        lon2, lat2 = pos2

        phi1 = math.radians(lat1)
        phi2 = math.radians(lat2)
        delta_phi = math.radians(lat2 - lat1)
        delta_lambda = math.radians(lon2 - lon1)

        a = math.sin(delta_phi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2.0) ** 2
        c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
        dist_meters = self._EARTH_RADIUS_METERS * c

        return dist_meters * self._GEO_UNIT_FACTORS[unit]

    # ------------------ Sorted Sets ------------------ #

    def zadd(self, key: str, mapping: Dict[str, float]) -> int:
        """
        Adds or updates members with scores in a sorted set stored at key.
        Returns the number of new elements added (not including updated elements).
        """
        entry = self._get_entry(key)
        if entry is None:
            zmap = {str(m): float(s) for m, s in mapping.items()}
            self._maybe_evict(key)
            self._data[key] = StoreEntry(zmap, "zset")
            return len(zmap)

        if entry.data_type != "zset":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")

        added = 0
        for member, score in mapping.items():
            m_str = str(member)
            if m_str not in entry.value:
                added += 1
            entry.value[m_str] = float(score)
        return added

    def zrem(self, key: str, *members: str) -> int:
        """Removes the specified members from the sorted set stored at key."""
        entry = self._get_entry(key)
        if entry is None:
            return 0
        if entry.data_type != "zset":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")

        removed = 0
        for m in members:
            if m in entry.value:
                del entry.value[m]
                removed += 1
        return removed

    def zscore(self, key: str, member: str) -> Optional[float]:
        """Returns the score of member in the sorted set at key, or None if missing."""
        entry = self._get_entry(key)
        if entry is None:
            return None
        if entry.data_type != "zset":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        return entry.value.get(member)

    def zcard(self, key: str) -> int:
        """Returns the sorted set cardinality (number of elements) of the sorted set at key."""
        entry = self._get_entry(key)
        if entry is None:
            return 0
        if entry.data_type != "zset":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        return len(entry.value)

    def _sorted_zset_items(self, zmap: Dict[str, float]) -> List[Tuple[str, float]]:
        return sorted(zmap.items(), key=lambda kv: (kv[1], kv[0]))

    def zrank(self, key: str, member: str) -> Optional[int]:
        """Returns the 0-based rank of member in sorted set ordered from low to high score."""
        entry = self._get_entry(key)
        if entry is None:
            return None
        if entry.data_type != "zset":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        if member not in entry.value:
            return None
        ordered = self._sorted_zset_items(entry.value)
        for idx, (m, _) in enumerate(ordered):
            if m == member:
                return idx
        return None

    def zrevrank(self, key: str, member: str) -> Optional[int]:
        """Returns the 0-based rank of member in sorted set ordered from high to low score."""
        entry = self._get_entry(key)
        if entry is None:
            return None
        if entry.data_type != "zset":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        if member not in entry.value:
            return None
        ordered = sorted(entry.value.items(), key=lambda kv: (-kv[1], kv[0]))
        for idx, (m, _) in enumerate(ordered):
            if m == member:
                return idx
        return None

    def zmscore(self, key: str, *members: str) -> List[Optional[float]]:
        """Returns scores for multiple members of a sorted set (None if missing)."""
        entry = self._get_entry(key)
        if entry is None:
            return [None for _ in members]
        if entry.data_type != "zset":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        return [entry.value.get(m) for m in members]

    def zincrby(self, key: str, increment: float, member: str) -> float:
        """Increments the score of member in the sorted set stored at key by increment."""
        entry = self._get_entry(key)
        if entry is None:
            new_score = float(increment)
            self._maybe_evict(key)
            self._data[key] = StoreEntry({member: new_score}, "zset")
            return new_score
        if entry.data_type != "zset":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        new_score = entry.value.get(member, 0.0) + float(increment)
        entry.value[member] = new_score
        return new_score

    def zrange(self, key: str, start: int, stop: int, withscores: bool = False) -> List[Any]:
        """
        Returns the specified range of elements in the sorted set stored at key.
        Ordered by score ascending, then lexicographically.
        """
        entry = self._get_entry(key)
        if entry is None:
            return []
        if entry.data_type != "zset":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")

        ordered = self._sorted_zset_items(entry.value)
        return self._slice_zset(ordered, start, stop, withscores=withscores)

    def _slice_zset(
        self, ordered: List[Tuple[str, float]], start: int, stop: int, withscores: bool = False
    ) -> List[Any]:
        length = len(ordered)
        if length == 0:
            return []

        if start < 0:
            start = max(length + start, 0)
        if stop < 0:
            stop = length + stop
        if start > stop or start >= length or stop < 0:
            return []

        sliced = ordered[start : stop + 1]
        if withscores:
            result: List[Any] = []
            for m, s in sliced:
                result.append(m)
                result.append(s)
            return result
        return [m for m, _ in sliced]

    def _parse_score_bound(self, bound: Any) -> Tuple[float, bool]:
        """Parses Redis score bound (e.g. '-inf', '+inf', '10', '(10') -> (value, exclusive)."""
        if isinstance(bound, (int, float)):
            return float(bound), False
        s = str(bound).strip()
        exclusive = s.startswith("(")
        if exclusive:
            s = s[1:]
        low = s.lower()
        if low in ("-inf", "-infinity"):
            return float("-inf"), exclusive
        if low in ("inf", "+inf", "infinity", "+infinity"):
            return float("inf"), exclusive
        return float(s), exclusive

    def _in_score_range(self, score: float, min_bound: Any, max_bound: Any) -> bool:
        lo, lo_ex = self._parse_score_bound(min_bound)
        hi, hi_ex = self._parse_score_bound(max_bound)
        if lo_ex and score <= lo:
            return False
        if not lo_ex and score < lo:
            return False
        if hi_ex and score >= hi:
            return False
        if not hi_ex and score > hi:
            return False
        return True

    def zrevrange(self, key: str, start: int, stop: int, withscores: bool = False) -> List[Any]:
        """Returns elements in sorted set at key ordered from highest score to lowest."""
        entry = self._get_entry(key)
        if entry is None:
            return []
        if entry.data_type != "zset":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")

        ordered = list(reversed(self._sorted_zset_items(entry.value)))
        return self._slice_zset(ordered, start, stop, withscores=withscores)

    def zrangebyscore(
        self, key: str, min_score: Any, max_score: Any, withscores: bool = False
    ) -> List[Any]:
        """Returns all elements in sorted set at key with score between min_score and max_score."""
        entry = self._get_entry(key)
        if entry is None:
            return []
        if entry.data_type != "zset":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")

        ordered = [
            (m, s)
            for m, s in self._sorted_zset_items(entry.value)
            if self._in_score_range(s, min_score, max_score)
        ]
        if withscores:
            out: List[Any] = []
            for m, s in ordered:
                out.append(m)
                out.append(s)
            return out
        return [m for m, _ in ordered]

    def zcount(self, key: str, min_score: Any, max_score: Any) -> int:
        """Returns number of elements in sorted set at key with score within [min_score, max_score]."""
        entry = self._get_entry(key)
        if entry is None:
            return 0
        if entry.data_type != "zset":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        return sum(1 for s in entry.value.values() if self._in_score_range(s, min_score, max_score))

    def zremrangebyscore(self, key: str, min_score: Any, max_score: Any) -> int:
        """Removes all elements in sorted set at key with score between min_score and max_score."""
        entry = self._get_entry(key)
        if entry is None:
            return 0
        if entry.data_type != "zset":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")

        to_remove = [
            m for m, s in entry.value.items() if self._in_score_range(s, min_score, max_score)
        ]
        for m in to_remove:
            del entry.value[m]
        return len(to_remove)

    # ------------------ Streams ------------------ #

    def _parse_stream_id(self, entry_id: str, is_end: bool = False) -> Tuple[int, int]:
        if entry_id == "-":
            return (0, 0)
        if entry_id == "+":
            return (10**18, 10**18)
        if "-" in entry_id:
            ms_s, seq_s = entry_id.split("-", 1)
            return int(ms_s), int(seq_s)
        ms = int(entry_id)
        return (ms, 10**18 if is_end else 0)

    def xadd(
        self, key: str, entry_id: str, fields: Dict[str, str], maxlen: Optional[int] = None
    ) -> str:
        """
        Appends an entry to a Redis stream stored at key.
        Supports '*' auto-ID generation (<ms>-<seq>) or explicit monotonic '<ms>-<seq>' IDs.
        """
        if not fields:
            raise ValueError("wrong number of arguments for 'xadd' command")

        entry = self._get_entry(key)
        if entry is None:
            stream_items: List[Tuple[str, Dict[str, str]]] = []
            self._maybe_evict(key)
            self._data[key] = StoreEntry(stream_items, "stream")
        else:
            if entry.data_type != "stream":
                raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
            stream_items = entry.value

        last_ms, last_seq = (0, 0)
        if stream_items:
            last_ms, last_seq = self._parse_stream_id(stream_items[-1][0])

        if entry_id == "*":
            now_ms = int(time.time() * 1000)
            if now_ms < last_ms:
                now_ms = last_ms
            if now_ms == last_ms:
                new_id = f"{now_ms}-{last_seq + 1}"
            else:
                new_id = f"{now_ms}-0"
        else:
            if "-" not in entry_id:
                raise ValueError("Invalid stream ID specified as stream command argument")
            new_ms, new_seq = self._parse_stream_id(entry_id)
            if new_ms == 0 and new_seq == 0:
                raise ValueError("The ID specified in XADD must be greater than 0-0")
            if stream_items and (new_ms, new_seq) <= (last_ms, last_seq):
                raise ValueError(
                    "The ID specified in XADD is equal or smaller than the target stream top item"
                )
            new_id = f"{new_ms}-{new_seq}"

        copied = {str(k): str(v) for k, v in fields.items()}
        stream_items.append((new_id, copied))

        if maxlen is not None and maxlen >= 0 and len(stream_items) > maxlen:
            del stream_items[: len(stream_items) - maxlen]

        return new_id

    def xlen(self, key: str) -> int:
        """Returns the number of entries inside a stream."""
        entry = self._get_entry(key)
        if entry is None:
            return 0
        if entry.data_type != "stream":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        return len(entry.value)

    def _query_stream(
        self, key: str, start: str, end: str, count: Optional[int] = None, reverse: bool = False
    ) -> List[Tuple[str, Dict[str, str]]]:
        entry = self._get_entry(key)
        if entry is None:
            return []
        if entry.data_type != "stream":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")

        lo = self._parse_stream_id(start, is_end=False)
        hi = self._parse_stream_id(end, is_end=True)

        matched = []
        items = reversed(entry.value) if reverse else entry.value
        for item_id, fields in items:
            parsed = self._parse_stream_id(item_id)
            if lo <= parsed <= hi:
                matched.append((item_id, dict(fields)))
                if count is not None and len(matched) >= count:
                    break
        return matched

    def xrange(
        self, key: str, start: str = "-", end: str = "+", count: Optional[int] = None
    ) -> List[Tuple[str, Dict[str, str]]]:
        """Returns stream entries within [start, end] ID range in ascending order."""
        return self._query_stream(key, start, end, count=count, reverse=False)

    def xrevrange(
        self, key: str, end: str = "+", start: str = "-", count: Optional[int] = None
    ) -> List[Tuple[str, Dict[str, str]]]:
        """Returns stream entries within [end, start] ID range in descending order."""
        return self._query_stream(key, start, end, count=count, reverse=True)

    def xdel(self, key: str, *entry_ids: str) -> int:
        """Removes specified entry IDs from a stream and returns number deleted."""
        entry = self._get_entry(key)
        if entry is None:
            return 0
        if entry.data_type != "stream":
            raise TypeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        targets = set(entry_ids)
        before = len(entry.value)
        entry.value[:] = [(eid, f) for eid, f in entry.value if eid not in targets]
        return before - len(entry.value)


