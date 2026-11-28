#!/usr/bin/env python3
"""Authenticated SOCKS5 CONNECT relay to one fixed upstream SOCKS5 proxy."""

from __future__ import annotations

import hmac
import ipaddress
import os
import select
import socket
import socketserver
import sys
import threading


def required(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise ValueError(f"{name} must be set")
    return value


def optional_pair(user_name: str, pass_name: str) -> tuple[str, str] | None:
    username = os.environ.get(user_name, "")
    password = os.environ.get(pass_name, "")
    if bool(username) != bool(password):
        raise ValueError(f"{user_name} and {pass_name} must both be set or both be empty")
    if not username:
        return None
    if len(username.encode()) > 255 or len(password.encode()) > 255:
        raise ValueError(f"{user_name} and {pass_name} must each be at most 255 UTF-8 bytes")
    return username, password


def read_exact(sock: socket.socket, size: int) -> bytes:
    parts = bytearray()
    while len(parts) < size:
        chunk = sock.recv(size - len(parts))
        if not chunk:
            raise ConnectionError("peer closed the connection")
        parts.extend(chunk)
    return bytes(parts)


def read_address(sock: socket.socket, atyp: int) -> bytes:
    if atyp == 1:  # IPv4
        return read_exact(sock, 4)
    if atyp == 4:  # IPv6
        return read_exact(sock, 16)
    if atyp == 3:  # domain name
        length = read_exact(sock, 1)
        return length + read_exact(sock, length[0])
    raise ValueError("unsupported SOCKS address type")


def read_reply(sock: socket.socket) -> bytes:
    head = read_exact(sock, 4)
    if head[0] != 5:
        raise ConnectionError("upstream returned an invalid SOCKS version")
    address = read_address(sock, head[3])
    port = read_exact(sock, 2)
    return head + address + port


def send_failure(client: socket.socket, code: int = 1) -> None:
    # SOCKS5 reply with an IPv4 unspecified bind address.
    try:
        client.sendall(b"\x05" + bytes((code,)) + b"\x00\x01\x00\x00\x00\x00\x00\x00")
    except OSError:
        pass


def authenticate_upstream(
    upstream: socket.socket, credentials: tuple[str, str] | None
) -> None:
    methods = b"\x00\x02" if credentials else b"\x00"
    upstream.sendall(b"\x05" + bytes((len(methods),)) + methods)
    version, method = read_exact(upstream, 2)
    if version != 5 or method == 255:
        raise ConnectionError("upstream rejected SOCKS authentication methods")

    if method == 0:
        return
    if method != 2 or credentials is None:
        raise ConnectionError("upstream requires an unsupported authentication method")

    username, password = credentials
    user_bytes = username.encode()
    pass_bytes = password.encode()
    upstream.sendall(
        b"\x01"
        + bytes((len(user_bytes),))
        + user_bytes
        + bytes((len(pass_bytes),))
        + pass_bytes
    )
    auth_version, status = read_exact(upstream, 2)
    if auth_version != 1 or status != 0:
        raise ConnectionError("upstream SOCKS authentication failed")


def tunnel(client: socket.socket, upstream: socket.socket) -> None:
    open_sockets = {client, upstream}
    while open_sockets:
        readable, _, _ = select.select(tuple(open_sockets), (), ())
        for source in readable:
            data = source.recv(65536)
            destination = upstream if source is client else client
            if not data:
                open_sockets.remove(source)
                try:
                    destination.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                continue
            destination.sendall(data)


class RelayHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        client: socket.socket = self.request
        upstream: socket.socket | None = None
        client.settimeout(15)
        try:
            version, count = read_exact(client, 2)
            methods = read_exact(client, count)
            if version != 5 or 2 not in methods:
                client.sendall(b"\x05\xff")
                return
            client.sendall(b"\x05\x02")

            auth_version, user_length = read_exact(client, 2)
            username = read_exact(client, user_length)
            pass_length = read_exact(client, 1)[0]
            password = read_exact(client, pass_length)
            expected_user = self.server.client_username.encode()  # type: ignore[attr-defined]
            expected_pass = self.server.client_password.encode()  # type: ignore[attr-defined]
            accepted = (
                auth_version == 1
                and hmac.compare_digest(username, expected_user)
                and hmac.compare_digest(password, expected_pass)
            )
            client.sendall(b"\x01\x00" if accepted else b"\x01\x01")
            if not accepted:
                return

            request_head = read_exact(client, 4)
            version, command, reserved, atyp = request_head
            if version != 5 or reserved != 0 or command != 1:
                send_failure(client, 7)  # command not supported
                return
            request_address = read_address(client, atyp)
            request_port = read_exact(client, 2)
            request = request_head + request_address + request_port

            try:
                upstream = socket.create_connection(
                    (self.server.upstream_host, self.server.upstream_port),  # type: ignore[attr-defined]
                    timeout=10,
                )
                authenticate_upstream(
                    upstream, self.server.upstream_credentials  # type: ignore[attr-defined]
                )
                upstream.sendall(request)
                reply = read_reply(upstream)
            except (OSError, ConnectionError, ValueError):
                send_failure(client, 5)  # connection refused / upstream unavailable
                return

            client.sendall(reply)
            if reply[1] != 0:
                return

            client.settimeout(None)
            upstream.settimeout(None)
            tunnel(client, upstream)
        except (OSError, ConnectionError, ValueError, IndexError):
            send_failure(client)
        finally:
            if upstream is not None:
                try:
                    upstream.close()
                except OSError:
                    pass


class ThreadedServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True
    max_connections = 48

    def __init__(self, *args: object, **kwargs: object) -> None:
        self._connection_slots = threading.BoundedSemaphore(self.max_connections)
        super().__init__(*args, **kwargs)

    def process_request(self, request: socket.socket, client_address: object) -> None:
        if not self._connection_slots.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._connection_slots.release()
            raise

    def process_request_thread(self, request: socket.socket, client_address: object) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connection_slots.release()


def main() -> None:
    upstream_host = required("UPSTREAM_HOST")
    try:
        ipaddress.ip_address(upstream_host)
    except ValueError as exc:
        raise ValueError("UPSTREAM_HOST must be a numeric IP address (no DNS lookup)") from exc

    upstream_port = int(os.environ.get("UPSTREAM_PORT", "1080"))
    listen_port = int(os.environ.get("LISTEN_PORT", "1080"))
    if not 1 <= upstream_port <= 65535 or not 1 <= listen_port <= 65535:
        raise ValueError("proxy ports must be between 1 and 65535")

    client_username = required("CLIENT_USERNAME")
    client_password = required("CLIENT_PASSWORD")
    if len(client_username.encode()) > 255 or len(client_password.encode()) > 255:
        raise ValueError("client credentials must each be at most 255 UTF-8 bytes")

    server = ThreadedServer(
        (os.environ.get("LISTEN_HOST", "0.0.0.0"), listen_port),
        RelayHandler,
    )
    server.upstream_host = upstream_host  # type: ignore[attr-defined]
    server.upstream_port = upstream_port  # type: ignore[attr-defined]
    server.upstream_credentials = optional_pair(  # type: ignore[attr-defined]
        "UPSTREAM_USERNAME", "UPSTREAM_PASSWORD"
    )
    server.client_username = client_username  # type: ignore[attr-defined]
    server.client_password = client_password  # type: ignore[attr-defined]

    print(f"SOCKS5 TCP relay listening on {server.server_address}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        print(f"configuration error: {error}", file=sys.stderr, flush=True)
        sys.exit(2)
