# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 shadid
"""
A small, dependency-free D-Bus implementation (Python standard library only).

It covers what a KRunner plugin needs: connecting to the session bus, calling
methods, exporting methods, emitting signals and running an event loop with
timers. Using it means the plugin works on any distro that has Python 3,
without dbus-python or PyGObject.
"""
import heapq
import itertools
import os
import selectors
import socket
import struct
import time
from urllib.parse import unquote

METHOD_CALL, METHOD_RETURN, ERROR, SIGNAL = 1, 2, 3, 4
NO_REPLY_EXPECTED = 0x1

BUS_NAME = "org.freedesktop.DBus"
BUS_PATH = "/org/freedesktop/DBus"

_ALIGN = {"y": 1, "b": 4, "n": 2, "q": 2, "i": 4, "u": 4, "x": 8, "t": 8, "d": 8,
          "s": 4, "o": 4, "g": 1, "a": 4, "(": 8, "{": 8, "v": 1, "h": 4}
_FIXED = {"y": "B", "n": "h", "q": "H", "i": "i", "u": "I", "x": "q", "t": "Q", "d": "d", "h": "I"}

# header field codes and their types
_FIELDS = {1: ("path", "o"), 2: ("interface", "s"), 3: ("member", "s"), 4: ("error_name", "s"),
           5: ("reply_serial", "u"), 6: ("destination", "s"), 7: ("sender", "s"), 8: ("signature", "g")}


class DBusError(Exception):
    def __init__(self, name, message=""):
        super().__init__("%s: %s" % (name, message) if message else name)
        self.name = name
        self.message = message


class Variant:
    __slots__ = ("signature", "value")

    def __init__(self, signature, value):
        self.signature = signature
        self.value = value

    def __repr__(self):
        return "Variant(%r, %r)" % (self.signature, self.value)


# ---------------------------------------------------------------- signatures
def _type_end(sig, i):
    """Index just past the single complete type starting at sig[i]."""
    c = sig[i]
    if c == "a":
        return _type_end(sig, i + 1)
    if c in "({":
        close = ")" if c == "(" else "}"
        j = i + 1
        while sig[j] != close:
            j = _type_end(sig, j)
        return j + 1
    return i + 1


def split_signature(sig):
    out, i = [], 0
    while i < len(sig):
        j = _type_end(sig, i)
        out.append(sig[i:j])
        i = j
    return out


# ---------------------------------------------------------------- marshalling
class _Writer:
    def __init__(self):
        self.buf = bytearray()

    def align(self, n):
        self.buf += b"\0" * ((-len(self.buf)) % n)

    def write(self, t, v):
        c = t[0]
        if c in _FIXED:
            self.align(_ALIGN[c])
            self.buf += struct.pack("<" + _FIXED[c], v)
        elif c == "b":
            self.align(4)
            self.buf += struct.pack("<I", 1 if v else 0)
        elif c in "so":
            data = v.encode("utf-8")
            self.align(4)
            self.buf += struct.pack("<I", len(data)) + data + b"\0"
        elif c == "g":
            data = v.encode("ascii")
            self.buf += struct.pack("<B", len(data)) + data + b"\0"
        elif c == "v":
            if not isinstance(v, Variant):
                raise TypeError("expected Variant for 'v', got %r" % (v,))
            self.write("g", v.signature)
            self.write(v.signature, v.value)
        elif c == "a":
            elem = t[1:]
            self.align(4)
            len_pos = len(self.buf)
            self.buf += b"\0\0\0\0"
            self.align(_ALIGN[elem[0]])
            start = len(self.buf)
            if elem[0] == "{":
                kt, vt = split_signature(elem[1:-1])
                items = v.items() if isinstance(v, dict) else v
                for k, val in items:
                    self.align(8)
                    self.write(kt, k)
                    self.write(vt, val)
            elif elem == "y" and isinstance(v, (bytes, bytearray)):
                self.buf += v
            else:
                for x in v:
                    self.write(elem, x)
            struct.pack_into("<I", self.buf, len_pos, len(self.buf) - start)
        elif c == "(":
            self.align(8)
            for st, x in zip(split_signature(t[1:-1]), v):
                self.write(st, x)
        else:
            raise TypeError("unsupported D-Bus type %r" % t)


class _Reader:
    def __init__(self, data, endian):
        self.d = data
        self.p = 0
        self.e = "<" if endian == ord("l") else ">"

    def align(self, n):
        self.p += (-self.p) % n

    def _unpack(self, fmt, size):
        v = struct.unpack_from(self.e + fmt, self.d, self.p)[0]
        self.p += size
        return v

    def read(self, t):
        c = t[0]
        if c in _FIXED:
            self.align(_ALIGN[c])
            return self._unpack(_FIXED[c], struct.calcsize(_FIXED[c]))
        if c == "b":
            self.align(4)
            return bool(self._unpack("I", 4))
        if c in "so":
            self.align(4)
            n = self._unpack("I", 4)
            s = bytes(self.d[self.p:self.p + n]).decode("utf-8", "replace")
            self.p += n + 1
            return s
        if c == "g":
            n = self.d[self.p]
            s = bytes(self.d[self.p + 1:self.p + 1 + n]).decode("ascii")
            self.p += n + 2
            return s
        if c == "v":
            sig = self.read("g")
            return Variant(sig, self.read(sig))
        if c == "a":
            elem = t[1:]
            self.align(4)
            n = self._unpack("I", 4)
            self.align(_ALIGN[elem[0]])
            end = self.p + n
            if elem == "y":
                v = bytes(self.d[self.p:end])
                self.p = end
                return v
            if elem[0] == "{":
                kt, vt = split_signature(elem[1:-1])
                out = {}
                while self.p < end:
                    self.align(8)
                    k = self.read(kt)
                    out[k] = self.read(vt)
                return out
            out = []
            while self.p < end:
                out.append(self.read(elem))
            return out
        if c == "(":
            self.align(8)
            return tuple(self.read(st) for st in split_signature(t[1:-1]))
        raise TypeError("unsupported D-Bus type %r" % t)


class Message:
    def __init__(self, type, path=None, interface=None, member=None, signature="", body=(),
                 destination=None, error_name=None, reply_serial=None, flags=0):
        self.type = type
        self.flags = flags
        self.serial = 0
        self.path = path
        self.interface = interface
        self.member = member
        self.error_name = error_name
        self.reply_serial = reply_serial
        self.destination = destination
        self.sender = None
        self.signature = signature
        self.body = list(body)

    def encode(self, serial):
        body = _Writer()
        for t, v in zip(split_signature(self.signature), self.body):
            body.write(t, v)
        fields = []
        for code, (attr, t) in _FIELDS.items():
            val = getattr(self, attr)
            if attr == "signature" and not val:
                continue
            if val is not None:
                fields.append((code, Variant(t, val)))
        hdr = _Writer()
        hdr.buf += struct.pack("<cBBBII", b"l", self.type, self.flags, 1, len(body.buf), serial)
        hdr.write("a(yv)", fields)
        hdr.align(8)
        return bytes(hdr.buf + body.buf)

    @classmethod
    def decode(cls, data):
        r = _Reader(data, data[0])
        r.p = 1
        mtype, flags = data[1], data[2]
        r.p = 4
        body_len = r._unpack("I", 4)
        serial = r._unpack("I", 4)
        fields = r.read("a(yv)")
        r.align(8)
        body_start = r.p
        m = cls(mtype, flags=flags)
        m.serial = serial
        for code, var in fields:
            if code in _FIELDS:
                setattr(m, _FIELDS[code][0], var.value)
        m.signature = m.signature or ""
        br = _Reader(data[body_start:body_start + body_len], data[0])
        m.body = [br.read(t) for t in split_signature(m.signature)]
        return m


def _message_length(buf):
    """Total length of the first message in buf, or None if the header isn't complete."""
    if len(buf) < 16:
        return None
    e = "<" if buf[0] == ord("l") else ">"
    body_len, = struct.unpack_from(e + "I", buf, 4)
    fields_len, = struct.unpack_from(e + "I", buf, 12)
    header = 16 + fields_len
    header += (-header) % 8
    return header + body_len


# ---------------------------------------------------------------- connection
def session_bus_address():
    for var in ("DBUS_SESSION_BUS_ADDRESS", "DBUS_STARTER_ADDRESS"):
        if os.environ.get(var):
            return os.environ[var]
    runtime = os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % os.getuid()
    return "unix:path=" + os.path.join(runtime, "bus")


def _connect_socket(address):
    errors = []
    for addr in address.split(";"):
        if not addr.startswith("unix:"):
            continue
        opts = {}
        for kv in addr[5:].split(","):
            if "=" in kv:
                k, v = kv.split("=", 1)
                opts[k] = unquote(v)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            if "path" in opts:
                sock.connect(opts["path"])
            elif "abstract" in opts:
                sock.connect("\0" + opts["abstract"])
            else:
                sock.close()
                continue
            return sock
        except OSError as e:
            sock.close()
            errors.append("%s (%s)" % (addr, e))
    raise ConnectionError("cannot connect to the D-Bus session bus: " + ("; ".join(errors) or address))


class Connection:
    """A session-bus connection that can call methods and serve them."""

    def __init__(self, address=None):
        self.sock = _connect_socket(address or session_bus_address())
        self._auth()
        self._buf = bytearray()
        self._serials = itertools.count(1)
        self._queue = []          # messages received while waiting for a reply
        self._objects = {}        # path -> {interface: {member: (in_sig, out_sig, func)}}
        self._timers = []         # heap of (due, id, callback)
        self._timer_ids = itertools.count(1)
        self._cancelled = set()
        self._running = False
        self.unique_name = self.call(BUS_NAME, BUS_PATH, BUS_NAME, "Hello")[0]

    # -- low level
    def _auth(self):
        uid = str(os.getuid()).encode().hex().encode()
        self.sock.sendall(b"\0AUTH EXTERNAL " + uid + b"\r\n")
        line = b""
        while not line.endswith(b"\r\n"):
            chunk = self.sock.recv(1)
            if not chunk:
                raise ConnectionError("D-Bus authentication: connection closed")
            line += chunk
        if not line.startswith(b"OK"):
            raise ConnectionError("D-Bus authentication rejected: %r" % line.strip())
        self.sock.sendall(b"BEGIN\r\n")

    def send(self, msg):
        serial = next(self._serials)
        msg.serial = serial
        self.sock.sendall(msg.encode(serial))
        return serial

    def _read(self, timeout):
        """Read whatever is available (waiting up to timeout seconds); return complete messages."""
        self.sock.settimeout(timeout)
        try:
            data = self.sock.recv(65536)
        except (socket.timeout, BlockingIOError):
            return []
        finally:
            self.sock.settimeout(None)
        if not data:
            raise ConnectionError("D-Bus connection closed")
        self._buf += data
        out = []
        while True:
            n = _message_length(self._buf)
            if n is None or len(self._buf) < n:
                break
            out.append(Message.decode(bytes(self._buf[:n])))
            del self._buf[:n]
        return out

    # -- client side
    def call(self, destination, path, interface, member, signature="", body=(), timeout=5.0):
        serial = self.send(Message(METHOD_CALL, path, interface, member, signature, body, destination))
        deadline = time.monotonic() + timeout
        while True:
            for i, m in enumerate(self._queue):
                if m.reply_serial == serial and m.type in (METHOD_RETURN, ERROR):
                    del self._queue[i]
                    return self._result(m)
            left = deadline - time.monotonic()
            if left <= 0:
                raise DBusError("org.freedesktop.DBus.Error.Timeout", "%s.%s timed out" % (interface, member))
            for m in self._read(left):
                if m.reply_serial == serial and m.type in (METHOD_RETURN, ERROR):
                    return self._result(m)
                self._queue.append(m)

    @staticmethod
    def _result(m):
        if m.type == ERROR:
            raise DBusError(m.error_name or "org.freedesktop.DBus.Error.Failed",
                            m.body[0] if m.body and isinstance(m.body[0], str) else "")
        return m.body

    def call_no_reply(self, destination, path, interface, member, signature="", body=()):
        self.send(Message(METHOD_CALL, path, interface, member, signature, body, destination,
                          flags=NO_REPLY_EXPECTED))

    def emit(self, path, interface, member, signature="", body=()):
        self.send(Message(SIGNAL, path, interface, member, signature, body))

    def request_name(self, name, flags=0x4):
        """Returns 1 if we own the name now (0x4 = don't queue if it's taken)."""
        return self.call(BUS_NAME, BUS_PATH, BUS_NAME, "RequestName", "su", (name, flags))[0]

    def name_has_owner(self, name):
        return self.call(BUS_NAME, BUS_PATH, BUS_NAME, "NameHasOwner", "s", (name,))[0]

    def name_pid(self, name):
        return self.call(BUS_NAME, BUS_PATH, BUS_NAME, "GetConnectionUnixProcessID", "s", (name,))[0]

    def reload_config(self):
        self.call(BUS_NAME, BUS_PATH, BUS_NAME, "ReloadConfig")

    # -- service side
    def export(self, path, interface, member, in_sig, out_sig, func):
        self._objects.setdefault(path, {}).setdefault(interface, {})[member] = (in_sig, out_sig, func)

    def add_timer(self, seconds, callback):
        tid = next(self._timer_ids)
        heapq.heappush(self._timers, (time.monotonic() + seconds, tid, callback))
        return tid

    def cancel_timer(self, tid):
        self._cancelled.add(tid)

    def stop(self):
        self._running = False

    def _introspect(self, path):
        parts = ['<!DOCTYPE node PUBLIC "-//freedesktop//DTD D-BUS Object Introspection 1.0//EN" '
                 '"http://www.freedesktop.org/standards/dbus/1.0/introspect.dtd">', "<node>"]
        for iface, members in self._objects.get(path, {}).items():
            parts.append('  <interface name="%s">' % iface)
            for name, (in_sig, out_sig, _f) in members.items():
                parts.append('    <method name="%s">' % name)
                for t in split_signature(in_sig):
                    parts.append('      <arg type="%s" direction="in"/>' % t)
                for t in split_signature(out_sig):
                    parts.append('      <arg type="%s" direction="out"/>' % t)
                parts.append("    </method>")
            parts.append("  </interface>")
        children = sorted({p[len(path):].strip("/").split("/")[0] for p in self._objects
                           if p.startswith(path.rstrip("/") + "/") and p != path})
        parts += ['  <node name="%s"/>' % c for c in children if c]
        parts.append("</node>")
        return "\n".join(parts)

    def _reply(self, call, signature="", body=()):
        if call.flags & NO_REPLY_EXPECTED:
            return
        self.send(Message(METHOD_RETURN, signature=signature, body=body, destination=call.sender,
                          reply_serial=call.serial))

    def _error(self, call, name, text):
        if call.flags & NO_REPLY_EXPECTED:
            return
        self.send(Message(ERROR, signature="s", body=(text,), destination=call.sender,
                          error_name=name, reply_serial=call.serial))

    def _dispatch(self, m):
        if m.type != METHOD_CALL:
            return
        if m.interface == "org.freedesktop.DBus.Peer":
            if m.member == "Ping":
                return self._reply(m)
        if m.interface in (None, "org.freedesktop.DBus.Introspectable") and m.member == "Introspect":
            return self._reply(m, "s", (self._introspect(m.path),))
        ifaces = self._objects.get(m.path)
        if ifaces is None:
            return self._error(m, "org.freedesktop.DBus.Error.UnknownObject", "No object at " + str(m.path))
        entry = None
        if m.interface:
            entry = ifaces.get(m.interface, {}).get(m.member)
        else:
            for members in ifaces.values():
                if m.member in members:
                    entry = members[m.member]
                    break
        if entry is None:
            return self._error(m, "org.freedesktop.DBus.Error.UnknownMethod",
                               "No method %s.%s" % (m.interface, m.member))
        in_sig, out_sig, func = entry
        if m.signature != in_sig:
            return self._error(m, "org.freedesktop.DBus.Error.InvalidArgs",
                               "Expected signature %r, got %r" % (in_sig, m.signature))
        try:
            result = func(*m.body)
        except Exception as e:  # report the failure to the caller instead of dying
            return self._error(m, "org.freedesktop.DBus.Error.Failed", "%s: %s" % (type(e).__name__, e))
        outs = split_signature(out_sig)
        if not outs:
            body = ()
        elif len(outs) == 1:
            body = (result,)
        else:
            body = tuple(result)
        self._reply(m, out_sig, body)

    def run(self):
        """Serve exported methods and run timers until stop() or the bus goes away."""
        self._running = True
        sel = selectors.DefaultSelector()
        sel.register(self.sock, selectors.EVENT_READ)
        try:
            while self._running:
                pending, self._queue = self._queue, []
                for m in pending:
                    self._dispatch(m)
                now = time.monotonic()
                while self._timers and self._timers[0][0] <= now:
                    _due, tid, cb = heapq.heappop(self._timers)
                    if tid in self._cancelled:
                        self._cancelled.discard(tid)
                        continue
                    cb()
                if not self._running:
                    break
                timeout = None
                if self._timers:
                    timeout = max(0.0, self._timers[0][0] - time.monotonic())
                if self._queue:
                    timeout = 0
                if sel.select(timeout):
                    for m in self._read(0):
                        self._dispatch(m)
        except ConnectionError:
            pass
        finally:
            sel.close()
