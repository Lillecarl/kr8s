# SPDX-FileCopyrightText: Copyright (c) 2023-2026, Kr8s Developers (See LICENSE for list)
# SPDX-License-Identifier: BSD 3-Clause License
"""``kr8s.asyncio.api(timeout=...)`` against an API server that accepts and never answers."""

import anyio
import anyio.abc
import pytest

import kr8s.asyncio
from kr8s._exceptions import APITimeoutError


@pytest.fixture
async def silent_kubeconfig(tmp_path):
    async def hold(stream: anyio.abc.SocketStream) -> None:
        async with stream:
            await anyio.sleep_forever()

    listener = await anyio.create_tcp_listener(local_host="127.0.0.1")
    port = listener.extra(anyio.abc.SocketAttribute.local_port)
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text(
        "apiVersion: v1\nkind: Config\ncurrent-context: c\n"
        f"clusters: [{{name: c, cluster: {{server: 'http://127.0.0.1:{port}'}}}}]\n"
        "users: [{name: u, user: {token: t}}]\n"
        "contexts: [{name: c, context: {cluster: c, user: u}}]\n"
    )
    async with anyio.create_task_group() as tg:
        tg.start_soon(listener.serve, hold)
        yield str(kubeconfig)
        tg.cancel_scope.cancel()


async def test_no_timeout_waits_for_ever(silent_kubeconfig):
    with anyio.move_on_after(1) as scope:
        await kr8s.asyncio.api(kubeconfig=silent_kubeconfig)
    assert scope.cancelled_caught


async def test_a_timeout_covers_the_first_await(silent_kubeconfig):
    # The factory's own `/version` request is the first one to time out.
    with anyio.fail_after(5), pytest.raises(APITimeoutError):
        await kr8s.asyncio.api(kubeconfig=silent_kubeconfig, timeout=0.5)


async def test_a_timeout_is_kept_on_the_client(silent_kubeconfig):
    with anyio.fail_after(5), pytest.raises(APITimeoutError):
        await kr8s.asyncio.api(kubeconfig=silent_kubeconfig, timeout=0.5)
    # A second factory call with the same arguments returns the cached client.
    with anyio.fail_after(5), pytest.raises(APITimeoutError):
        await kr8s.asyncio.api(kubeconfig=silent_kubeconfig, timeout=0.5)
