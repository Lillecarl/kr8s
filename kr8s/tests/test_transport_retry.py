# SPDX-FileCopyrightText: Copyright (c) 2023-2026, Kr8s Developers (See LICENSE for list)
# SPDX-License-Identifier: BSD 3-Clause License
"""A GET or HEAD whose connection fails is sent again; any other request is not."""

import json

import anyio
import anyio.abc
import httpx
import pytest

import kr8s.asyncio
from kr8s._api import TRANSPORT_RETRIES

VERSION = {"major": "1", "minor": "33", "gitVersion": "v1.33.0", "platform": "linux/amd64"}


class FlakyServer:
    """Closes each of the first *drops* connections whose request uses one of *methods*, then answers."""

    def __init__(self, drops: int, methods: frozenset[str]) -> None:
        self.drops = drops
        self.methods = methods
        self.requests: list[str] = []

    async def handle(self, stream: anyio.abc.SocketStream) -> None:
        async with stream:
            head = b""
            while b"\r\n\r\n" not in head:
                head += await stream.receive()
            method, path, _ = head.split(b"\r\n", 1)[0].decode().split(" ", 2)
            self.requests.append(f"{method} {path}")
            if method in self.methods and self.drops > 0:
                self.drops -= 1
                return
            body = json.dumps(VERSION).encode()
            await stream.send(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
                + f"Content-Length: {len(body)}\r\n\r\n".encode()
                + body
            )


@pytest.fixture
async def serve(tmp_path):
    async with anyio.create_task_group() as tg:

        async def start(server: FlakyServer) -> str:
            listener = await anyio.create_tcp_listener(local_host="127.0.0.1")
            port = listener.extra(anyio.abc.SocketAttribute.local_port)
            tg.start_soon(listener.serve, server.handle)
            kubeconfig = tmp_path / f"kubeconfig-{port}"
            kubeconfig.write_text(
                "apiVersion: v1\nkind: Config\ncurrent-context: c\n"
                f"clusters: [{{name: c, cluster: {{server: 'http://127.0.0.1:{port}'}}}}]\n"
                "users: [{name: u, user: {token: t}}]\n"
                "contexts: [{name: c, context: {cluster: c, user: u}}]\n"
            )
            return str(kubeconfig)

        yield start
        tg.cancel_scope.cancel()


async def test_a_get_survives_dropped_connections(serve):
    server = FlakyServer(drops=TRANSPORT_RETRIES, methods=frozenset({"GET"}))
    with anyio.fail_after(30):
        api = await kr8s.asyncio.api(kubeconfig=await serve(server))
    assert api is not None
    assert server.requests.count("GET /version/") == TRANSPORT_RETRIES + 1


async def test_a_get_gives_up_after_the_retries(serve):
    server = FlakyServer(drops=TRANSPORT_RETRIES + 1, methods=frozenset({"GET"}))
    with anyio.fail_after(30), pytest.raises(httpx.TransportError):
        await kr8s.asyncio.api(kubeconfig=await serve(server))
    assert server.requests.count("GET /version/") == TRANSPORT_RETRIES + 1


async def test_a_post_is_sent_once(serve):
    server = FlakyServer(drops=1, methods=frozenset({"POST"}))
    with anyio.fail_after(30):
        api = await kr8s.asyncio.api(kubeconfig=await serve(server))
    with anyio.fail_after(30), pytest.raises(httpx.TransportError):
        async with api.call_api("POST", url="namespaces", json={}):
            pass
    assert server.requests.count("POST /api/v1/namespaces") == 1
