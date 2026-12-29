"""End one HTTP attempt at a fixed time, on the thread that runs it."""
import time
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPResponse, HTTPSConnection
from io import BufferedReader, RawIOBase


class DeadlineExceeded(OSError):
    """The attempt used up its time, whatever each socket operation took."""


class _Reader(RawIOBase):
    """Bound every single read, so a trickling response cannot renew the timeout."""

    def __init__(self, raw, sock, step):
        self._raw, self._sock, self._step = raw, sock, step

    def readable(self):
        return True

    def readinto(self, buffer):
        with self._step(self._sock):
            return self._raw.readinto(buffer)

    def close(self):
        self._raw.close()
        super().close()


class DeadlineConnection(HTTPConnection):
    """Give each blocking step the smaller of the socket timeout and the time left."""

    def __init__(self, port, *, timeout, deadline, tls=None):
        super().__init__("127.0.0.1", port, timeout=timeout)
        self._socket_timeout, self._tls = timeout, tls
        self._end = time.monotonic() + deadline
        if tls:
            self.default_port = HTTPSConnection.default_port

    @contextmanager
    def _step(self, sock=None):
        left = self._end - time.monotonic()
        if left <= 0:
            raise DeadlineExceeded
        self.timeout = min(left, self._socket_timeout)
        if sock is not None:
            sock.settimeout(self.timeout)
        try:
            yield
        except TimeoutError:
            if left <= self._socket_timeout:
                raise DeadlineExceeded from None
            raise
        if time.monotonic() > self._end:
            raise DeadlineExceeded

    def connect(self):
        with self._step():
            super().connect()
        if self._tls:
            with self._step(self.sock):
                self.sock = self._tls.wrap_socket(self.sock, server_hostname=self.host)

    def send(self, data):
        if self.sock is None:
            self.connect()
        with self._step(self.sock):
            super().send(data)

    def response_class(self, sock, *args, **kwargs):
        response = HTTPResponse(sock, *args, **kwargs)
        response.fp = BufferedReader(_Reader(response.fp.detach(), sock, self._step))
        return response
