# SPDX-FileCopyrightText: Copyright (c) 2023-2026, Kr8s Developers (See LICENSE for list)
# SPDX-License-Identifier: BSD 3-Clause License
"""A 403 is an answer, not expired credentials: it closes nothing and is not retried.

An admission webhook's denial is a 403. Read as expired credentials, it
recreated the client, which closed every request other tasks had in flight
on it (`ReadError(ClosedResourceError())`), and the denial itself was lost
behind those errors (nixidae/nixidae#1579).
"""

import json

import anyio
import anyio.abc
import pytest

import kr8s
import kr8s.asyncio

VERSION = {"major": "1", "minor": "33", "gitVersion": "v1.33.0", "platform": "linux/amd64"}
DENIED = {
    "kind": "Status",
    "apiVersion": "v1",
    "status": "Failure",
    "message": 'admission webhook "webhook.example.com" denied the request',
    "reason": "Forbidden",
    "code": 403,
}


class Server:
    """Holds `slow` until released, refuses `refused` with a 403, answers the rest."""

    def __init__(self) -> None:
        self.requests: list[str] = []
        self.slow_arrived = anyio.Event()
        self.release = anyio.Event()

    async def handle(self, stream: anyio.abc.SocketStream) -> None:
        async with stream:
            head = b""
            while b"\r\n\r\n" not in head:
                head += await stream.receive()
            method, path, _ = head.split(b"\r\n", 1)[0].decode().split(" ", 2)
            self.requests.append(f"{method} {path}")
            status, body = "200 OK", VERSION
            if path.endswith("/slow"):
                self.slow_arrived.set()
                await self.release.wait()
            elif path.endswith("/refused"):
                status, body = "403 Forbidden", DENIED
            payload = json.dumps(body).encode()
            await stream.send(
                f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\nConnection: close\r\n".encode()
                + f"Content-Length: {len(payload)}\r\n\r\n".encode()
                + payload
            )


async def test_a_403_raises_once_and_leaves_other_requests_alone(tmp_path):
    server = Server()
    async with anyio.create_task_group() as tg:
        listener = await anyio.create_tcp_listener(local_host="127.0.0.1")
        port = listener.extra(anyio.abc.SocketAttribute.local_port)
        tg.start_soon(listener.serve, server.handle)
        kubeconfig = tmp_path / "kubeconfig"
        kubeconfig.write_text(
            "apiVersion: v1\nkind: Config\ncurrent-context: c\n"
            f"clusters: [{{name: c, cluster: {{server: 'http://127.0.0.1:{port}'}}}}]\n"
            "users: [{name: u, user: {token: t}}]\n"
            "contexts: [{name: c, context: {cluster: c, user: u}}]\n"
        )
        with anyio.fail_after(30):
            api = await kr8s.asyncio.api(kubeconfig=str(kubeconfig))
            slow: list[int] = []

            async def patch_slow() -> None:
                async with api.call_api("PATCH", url="configmaps/slow", namespace="default", content="{}") as r:
                    slow.append(r.status_code)

            async with anyio.create_task_group() as requests:
                requests.start_soon(patch_slow)
                await server.slow_arrived.wait()
                with pytest.raises(kr8s.ServerError, match="denied the request"):
                    async with api.call_api("PATCH", url="configmaps/refused", namespace="default", content="{}"):
                        pass
                server.release.set()

        assert slow == [200]
        assert server.requests.count("PATCH /api/v1/namespaces/default/configmaps/refused") == 1
        tg.cancel_scope.cancel()
