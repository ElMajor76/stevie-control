"""Interdit toute connexion Internet réelle pendant les tests Windows.

Chaque fichier test_win_*.py importe `setUpModule` et `tearDownModule` d'ici. Une tentative lève une
erreur sur-le-champ et fait aussi échouer le module, même si le code testé a rattrapé cette erreur.
"""

from __future__ import annotations

import socket
import unittest
import urllib.request
from unittest import mock

LOCAL = ("127.0.0.1", "::1", "localhost")  # asyncio s'en sert pour réveiller sa boucle sous Windows


class NetworkGuard:
    def __init__(self) -> None:
        self.attempts: list[str] = []
        self._patchers: list = []

    def _check(self, host: object) -> None:
        name = host.decode("ascii", "replace") if isinstance(host, bytes) else host
        if name and name not in LOCAL:
            self.attempts.append(str(name))
            raise AssertionError(f"connexion Internet réelle pendant un test : {name}")

    def _guarded(self, real, position: int):
        def call(*args, **kwargs):
            target = args[position]
            if isinstance(target, tuple):
                target = target[0]
            self._check(target)
            return real(*args, **kwargs)

        return call

    def start(self) -> None:
        self.attempts.clear()
        self._patchers = [
            mock.patch.object(socket, "getaddrinfo", self._guarded(socket.getaddrinfo, 0)),
            mock.patch.object(socket.socket, "connect", self._guarded(socket.socket.connect, 1)),
            mock.patch.object(socket.socket, "connect_ex", self._guarded(socket.socket.connect_ex, 1)),
        ]
        for patcher in self._patchers:
            patcher.start()

    def stop(self) -> None:
        for patcher in reversed(self._patchers):
            patcher.stop()
        if self.attempts:
            raise AssertionError(f"connexions Internet tentées pendant les tests : {', '.join(self.attempts)}")


GUARD = NetworkGuard()
setUpModule = GUARD.start
tearDownModule = GUARD.stop


class GuardTests(unittest.TestCase):
    def test_real_connections_are_refused(self) -> None:
        guard = NetworkGuard()
        guard.start()
        with self.assertRaisesRegex(AssertionError, "example.invalid"):
            urllib.request.urlopen("https://example.invalid/", timeout=1)
        with socket.socket() as sock, self.assertRaisesRegex(AssertionError, "192.0.2.1"):
            sock.connect(("192.0.2.1", 443))
        with self.assertRaisesRegex(AssertionError, "example.invalid, 192.0.2.1"):
            guard.stop()
        GUARD.attempts.clear()  # la garde du module a pu les compter aussi

    def test_this_machine_stays_reachable(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as server:
            socket.create_connection(server.getsockname(), timeout=2).close()


if __name__ == "__main__":
    unittest.main()
