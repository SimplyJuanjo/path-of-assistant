"""Transport tests use in-memory pipes and never start Codex or create chats."""

import asyncio
import json
import subprocess

import pytest

from app.codex_rpc import CodexRPC, CodexRPCError


class _Server:
    def __init__(self, limit):
        self.stdin = self
        self.stdout = asyncio.StreamReader(limit=limit)
        self.sent = asyncio.Queue()
        self.returncode = None
        self.exited = asyncio.Event()

    def emit(self, message):
        self.stdout.feed_data(json.dumps(message).encode() + b"\n")

    def write(self, data):
        message = json.loads(data)
        if message.get("method") == "initialize":
            self.initialize = message
            self.emit({"id": message["id"], "result": {"userAgent": "fixture"}})
        else:
            self.sent.put_nowait(message)

    async def drain(self):
        await asyncio.sleep(0)

    async def receive(self):
        return await asyncio.wait_for(self.sent.get(), 2)

    def close(self):
        if not self.exited.is_set():
            self.stdout.feed_eof()
            self.returncode = 0
            self.exited.set()

    async def wait(self):
        await self.exited.wait()
        return self.returncode


@pytest.fixture
def servers(monkeypatch, tmp_path):
    instances = []

    async def create(*cmd, **kwargs):
        assert cmd == ("codex", "app-server", "--listen", "stdio://")
        assert kwargs["cwd"] == str(tmp_path)
        assert kwargs["stderr"] == asyncio.subprocess.DEVNULL
        assert kwargs["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
        server = _Server(kwargs["limit"])
        instances.append(server)
        return server

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    yield instances
    assert all(server.exited.is_set() for server in instances)


def test_handshake_concurrent_calls_and_notifications(servers, tmp_path):
    async def run():
        rpc = CodexRPC()
        await asyncio.gather(*(rpc.start("codex", tmp_path) for _ in range(3)))
        server, = servers
        assert server.initialize["params"]["capabilities"]["experimentalApi"]
        assert await server.receive() == {"method": "initialized", "params": {}}
        with rpc.notifications() as left, rpc.notifications() as right:
            first = asyncio.create_task(rpc.call("first", {}))
            second = asyncio.create_task(rpc.call("second", {}))
            requests = [await server.receive(), await server.receive()]
            event = {"method": "turn/started", "params": {"threadId": "thread"}}
            server.emit(event)
            for req in reversed(requests):
                server.emit({"id": req["id"], "result": {"method": req["method"], "text": "a" * 100_000}})
            assert (await first)["method"] == "first"
            assert (await second)["method"] == "second"
            assert left.get_nowait() == right.get_nowait() == event
        await rpc.close()
        await rpc.close()
        assert left.empty() and right.empty()

    asyncio.run(run())


def test_server_requests_cannot_approve_or_consume_a_client_reply(servers, tmp_path):
    async def run():
        rpc = CodexRPC()
        await rpc.start("codex", tmp_path)
        server, = servers
        await server.receive()  # initialized
        task = asyncio.create_task(rpc.call("thread/list", {}))
        req = await server.receive()
        for method, expected in [
            ("item/commandExecution/requestApproval", {"decision": "decline"}),
            ("item/fileChange/requestApproval", {"decision": "decline"}),
            ("item/permissions/requestApproval", {"permissions": {}, "scope": "turn"}),
            ("mcpServer/elicitation/request", {"action": "decline", "content": None}),
        ]:
            server.emit({"method": method, "id": req["id"], "params": {}})
            assert await server.receive() == {"id": req["id"], "result": expected}
        server.emit({"method": "item/tool/call", "id": "tool-id", "params": {}})
        reply = await server.receive()
        assert reply["id"] == "tool-id" and reply["error"]["code"] == -32601
        server.emit({"id": req["id"], "result": {"data": []}})
        assert await task == {"data": []}
        await rpc.close()

    asyncio.run(run())


def test_timeout_cancellation_late_response_and_rpc_error(servers, tmp_path):
    async def run():
        rpc = CodexRPC()
        await rpc.start("codex", tmp_path)
        server, = servers
        await server.receive()
        with pytest.raises(CodexRPCError, match="timed out"):
            await rpc.call("slow", {}, timeout=0.01)
        timed_out = await server.receive()
        task = asyncio.create_task(rpc.call("cancel", {}))
        cancelled = await server.receive()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        for request in (timed_out, cancelled):
            server.emit({"id": request["id"], "result": {}})
        task = asyncio.create_task(rpc.call("missing", {}))
        request = await server.receive()
        server.emit({"id": request["id"], "error": {"code": -32601, "message": "Unknown method"}})
        with pytest.raises(CodexRPCError, match="Unknown method") as exc:
            await task
        assert exc.value.code == -32601
        assert not rpc._pending
        await rpc.close()

    asyncio.run(run())


def test_disconnect_wakes_waiters_and_allows_restart(servers, tmp_path):
    async def run():
        rpc = CodexRPC()
        with pytest.raises(CodexRPCError, match="not connected"):
            await rpc.call("thread/list", {})
        await rpc.start("codex", tmp_path)
        server, = servers
        await server.receive()
        with rpc.notifications() as events:
            tasks = [asyncio.create_task(rpc.call("thread/list", {})) for _ in range(2)]
            for _ in tasks:
                await server.receive()
            server.close()
            for task in tasks:
                with pytest.raises(CodexRPCError, match="disconnected"):
                    await asyncio.wait_for(task, 2)
            assert events.get_nowait() == {"method": "disconnected", "params": {}}
            assert events.empty()
        await rpc.start("codex", tmp_path)
        assert len(servers) == 2
        await rpc.close()

    asyncio.run(run())


def test_bad_handshake_closes_process(servers, tmp_path, monkeypatch):
    def reject(self, data):
        self.emit({"id": json.loads(data)["id"], "error": {"code": -32602, "message": "Bad client"}})

    monkeypatch.setattr(_Server, "write", reject)

    async def run():
        rpc = CodexRPC()
        with pytest.raises(CodexRPCError, match="Bad client"):
            await rpc.start("codex", tmp_path)
        assert servers[0].exited.is_set()
        assert not rpc._pending

    asyncio.run(run())


def test_cancelled_close_reaps_a_server_that_ignores_eof(servers, tmp_path):
    async def run():
        rpc = CodexRPC()
        await rpc.start("codex", tmp_path)
        server, = servers
        closing = asyncio.Event()
        server.kill = server.close
        server.close = closing.set
        shutdown = asyncio.create_task(rpc.close())
        await asyncio.wait_for(closing.wait(), 2)
        shutdown.cancel()
        with pytest.raises(asyncio.CancelledError):
            await shutdown
        assert server.exited.is_set()

    asyncio.run(run())
