"""Private, multiplexed stdio connection to a local Codex app-server."""

from __future__ import annotations

import asyncio
import json
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path


class CodexRPCError(RuntimeError):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class CodexRPC:
    """One reader routes replies by request ID and broadcasts notifications."""

    def __init__(self) -> None:
        self._lifecycle = asyncio.Lock()
        self._proc: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task | None = None
        self._next_id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._listeners: set[asyncio.Queue[dict]] = set()

    async def start(self, bin_path: str, cwd: Path) -> None:
        async with self._lifecycle:
            if self._proc and self._proc.returncode is None and self._reader and not self._reader.done():
                return
            await self._close()
            try:
                proc = await asyncio.create_subprocess_exec(
                    bin_path, "app-server", "--listen", "stdio://",
                    cwd=str(cwd),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    limit=32 * 1024 * 1024,  # history responses may include inline images
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except OSError as exc:
                raise CodexRPCError("Could not start Codex app-server.") from exc
            self._proc = proc
            self._reader = asyncio.create_task(self._read(proc))
            try:
                await self._request(proc, "initialize", {
                    "clientInfo": {"name": "path_of_assistant", "title": "Path of Assistant", "version": "1.0"},
                    "capabilities": {"experimentalApi": True},
                }, 30.0)
                await self._send(proc, {"method": "initialized", "params": {}})
            except BaseException:
                await self._close()
                raise

    async def call(self, method: str, params: dict, timeout: float = 30.0) -> dict:
        # Wait for the handshake, but never serialize the replies of concurrent calls.
        async with self._lifecycle:
            proc = self._proc
            if not proc or proc.returncode is not None or not self._reader or self._reader.done():
                raise CodexRPCError("Codex app-server is not connected.")
        return await self._request(proc, method, params, timeout)

    @contextmanager
    def notifications(self) -> Iterator[asyncio.Queue[dict]]:
        queue: asyncio.Queue[dict] = asyncio.Queue()
        self._listeners.add(queue)
        try:
            yield queue
        finally:
            self._listeners.discard(queue)

    def _broadcast(self, event: dict) -> None:
        for queue in self._listeners:
            queue.put_nowait(event)

    @staticmethod
    async def _send(proc: asyncio.subprocess.Process, message: dict) -> None:
        assert proc.stdin is not None
        try:
            # Write a complete frame before yielding so concurrent writes cannot interleave.
            proc.stdin.write(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n")
            await proc.stdin.drain()
        except (OSError, RuntimeError) as exc:
            raise CodexRPCError("Lost connection to Codex app-server.") from exc

    async def _request(
        self, proc: asyncio.subprocess.Process, method: str, params: dict, timeout: float
    ) -> dict:
        self._next_id += 1
        request_id = self._next_id
        reply = self._pending[request_id] = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(timeout):
                await self._send(proc, {"id": request_id, "method": method, "params": params})
                response = await reply
        except TimeoutError as exc:
            raise CodexRPCError(f"Codex {method} timed out.") from exc
        finally:
            self._pending.pop(request_id, None)
        if response is None:
            raise CodexRPCError("Codex app-server disconnected.")
        error = response.get("error")
        if isinstance(error, dict):
            raise CodexRPCError(error.get("message") or f"Codex {method} failed.", error.get("code"))
        result = response.get("result")
        if "result" not in response or (result is not None and not isinstance(result, dict)):
            raise CodexRPCError(f"Invalid reply to Codex {method}.")
        return result or {}

    @staticmethod
    def _decline(request: dict) -> dict:
        # The overlay has no approval dialog. Never grant permissions on the player's behalf.
        answers = {
            "item/commandExecution/requestApproval": {"decision": "decline"},
            "item/fileChange/requestApproval": {"decision": "decline"},
            "item/permissions/requestApproval": {"permissions": {}, "scope": "turn"},
            "mcpServer/elicitation/request": {"action": "decline", "content": None},
        }
        result = answers.get(request["method"])
        if result is None:
            return {"id": request["id"], "error": {"code": -32601, "message": "Unsupported client request"}}
        return {"id": request["id"], "result": result}

    async def _read(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        try:
            while line := await proc.stdout.readline():
                if not line.strip():
                    continue
                message = json.loads(line)
                if not isinstance(message, dict):
                    break
                if "method" in message:
                    if "id" in message:
                        await self._send(proc, self._decline(message))
                    else:
                        self._broadcast(message)
                else:
                    reply = self._pending.get(message.get("id"))
                    if reply and not reply.done():
                        reply.set_result(message)
        except (OSError, ValueError, TypeError, CodexRPCError):
            # Invalid frames and broken pipes both invalidate this connection.
            pass
        finally:
            for reply in self._pending.values():
                if not reply.done():
                    reply.set_result(None)
            self._broadcast({"method": "disconnected", "params": {}})
            if proc.stdin:
                proc.stdin.close()

    async def close(self) -> None:
        async with self._lifecycle:
            await self._close()

    async def _close(self) -> None:
        proc, reader = self._proc, self._reader
        if proc is None:
            return
        if proc.stdin:
            proc.stdin.close()  # EOF is the normal app-server shutdown signal.
        try:
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except (TimeoutError, asyncio.CancelledError) as exc:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    proc.kill()
            await proc.wait()
            if isinstance(exc, asyncio.CancelledError):
                raise
        finally:
            if reader is not None:
                reader.cancel()
                with suppress(asyncio.CancelledError):
                    await reader
            self._proc = self._reader = None
