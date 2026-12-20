import base64
import hashlib
import socket
import struct
import threading

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

OP_TEXT = 0x1
OP_BIN = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA


class Closed(Exception):
    pass


def accept_key(key):
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


class WSConn:
    def __init__(self, sock, prefill=b"", timeout=120):
        self.sock = sock
        self.lock = threading.Lock()
        self.open = True
        self.timeout = timeout
        self.buf = bytearray(prefill)

    def _read(self, n):
        while len(self.buf) < n:
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                self._keepalive()
                continue
            except OSError:
                self.open = False
                raise Closed()
            if not chunk:
                self.open = False
                raise Closed()
            self.buf += chunk
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def _keepalive(self):
        try:
            self.send_frame(OP_PING, b"aiva")
        except OSError:
            self.open = False
            raise Closed()

    def recv(self):
        head = self._read(2)
        fin = head[0] & 0x80
        op = head[0] & 0x0F
        masked = head[1] & 0x80
        ln = head[1] & 0x7F
        if ln == 126:
            ln = struct.unpack(">H", self._read(2))[0]
        elif ln == 127:
            ln = struct.unpack(">Q", self._read(8))[0]
        mask = self._read(4) if masked else b""
        payload = self._read(ln) if ln else b""
        if masked and payload:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        if op == OP_CLOSE:
            try:
                self.send_frame(OP_CLOSE, payload[:2])
            except OSError:
                pass
            self.open = False
            raise Closed()
        if op == OP_PING:
            self.send_frame(OP_PONG, payload)
            return self.recv()
        if op == OP_PONG:
            return self.recv()
        if op in (OP_TEXT, OP_BIN):
            if fin:
                return ("text" if op == OP_TEXT else "bytes", payload)
            parts = [payload]
            while True:
                kind, more = self._fragment()
                parts.append(more)
                if kind is None:
                    return ("text" if op == OP_TEXT else "bytes", b"".join(parts))
        return self.recv()

    def _fragment(self):
        head = self._read(2)
        op = head[0] & 0x0F
        masked = head[1] & 0x80
        ln = head[1] & 0x7F
        if ln == 126:
            ln = struct.unpack(">H", self._read(2))[0]
        elif ln == 127:
            ln = struct.unpack(">Q", self._read(8))[0]
        mask = self._read(4) if masked else b""
        payload = self._read(ln) if ln else b""
        if masked and payload:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        if op == OP_TEXT:
            return (OP_TEXT, payload)
        if op == OP_BIN:
            return (OP_BIN, payload)
        if op == 0x0:
            return (None, payload)
        if op == OP_PING:
            self.send_frame(OP_PONG, payload)
            return self._fragment()
        if op == OP_PONG:
            return self._fragment()
        return self._fragment()

    def send_frame(self, op, payload=b""):
        if isinstance(payload, str):
            payload = payload.encode()
        if not self.open:
            raise Closed()
        n = len(payload)
        if n < 126:
            head = struct.pack(">BB", 0x80 | op, n)
        elif n < 65536:
            head = struct.pack(">BBH", 0x80 | op, 126, n)
        else:
            head = struct.pack(">BBQ", 0x80 | op, 127, n)
        with self.lock:
            self.sock.sendall(head + payload)

    def send_text(self, text):
        self.send_frame(OP_TEXT, text.encode())

    def send_bytes(self, data):
        self.send_frame(OP_BIN, data)

    def close(self):
        if not self.open:
            return
        try:
            self.send_frame(OP_CLOSE, struct.pack(">H", 1000))
        except (OSError, Closed):
            pass
        self.open = False
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
