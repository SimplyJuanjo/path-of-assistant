"""Exercise the local router and project turn lifecycle without a server or a Codex process."""

import asyncio
import sqlite3
from contextlib import closing, nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

# app.sessions initializes its default database on import. Do not migrate a player's DB.
with closing(sqlite3.connect(":memory:")) as db, patch("sqlite3.connect", return_value=db):
    from app.sessions import SessionStore

from app import codex_chats as chats

pytestmark = pytest.mark.anyio
ORIGIN = "http://127.0.0.1:8765"
TID = str(uuid4())


@pytest.fixture
def anyio_backend():
    return "asyncio"


class _RPC:
    def __init__(self):
        self.thread = {"id": TID, "cwd": str(chats.ROOT), "source": "vscode", "name": "Solo\n  DIY"}
        self.threads = [self.thread]
        self.turns = []
        self.config = {}
        self.calls = []
        self.events = asyncio.Queue()
        self.started = asyncio.Event()
        self.fail = None

    def notifications(self):
        return nullcontext(self.events)

    def emit(self, method, **params):
        self.events.put_nowait({"method": method, "params": {"threadId": TID, "turnId": "t1", **params}})

    def params(self, method):
        return [params for name, params in self.calls if name == method]

    async def call(self, method, params, **kwargs):
        self.calls.append((method, params))
        if method == self.fail:
            raise chats.CodexRPCError("rpc failure")
        if method == "config/read":
            return {"config": self.config}
        if method == "project/list":
            if not params["cursor"]:
                return {"data": [], "nextCursor": "next"}
            return {"data": [{"id": "project", "roots": [{"path": str(chats.ROOT)}]}]}
        if method == "thread/list":
            return {"data": self.threads}
        if method in ("thread/read", "thread/start", "thread/resume"):
            return {"thread": self.thread}
        if method == "thread/turns/list":
            return {"data": self.turns}
        if method == "turn/start":
            self.started.set()
            return {"turn": {"id": "t1"}}
        assert method in ("thread/name/set", "thread/unsubscribe", "turn/interrupt")
        return {}


@pytest.fixture
def rpc(tmp_path, monkeypatch):
    fake = _RPC()
    monkeypatch.setattr(chats, "session_store", SessionStore(tmp_path / "test.db"))
    monkeypatch.setattr(chats, "rpc", fake)
    monkeypatch.setattr(chats, "_connect", AsyncMock())
    settings = SimpleNamespace(cli_provider="codex", codex_project_chats=True)
    monkeypatch.setattr(chats, "get_settings", lambda: settings)
    yield fake
    assert not chats._active


def _client(peer="127.0.0.1"):
    app = FastAPI()
    app.include_router(chats.router)
    transport = httpx.ASGITransport(app=app, client=(peer, 12345))
    return httpx.AsyncClient(transport=transport, base_url=ORIGIN + "/api/codex/")


@pytest.mark.parametrize("peer,headers", [
    ("192.0.2.1", {}),
    ("127.0.0.1", {"host": "other.example"}),
    ("127.0.0.1", {"origin": "http://127.0.0.1:9999"}),
    ("127.0.0.1", {"origin": "null"}),
])
async def test_local_guard_precedes_codex_calls(rpc, peer, headers):
    async with _client(peer) as client:
        assert (await client.get("threads", headers=headers)).status_code == 403
        assert (await client.post("link", headers=headers, json={"thread_id": TID})).status_code == 403
    chats._connect.assert_not_awaited()


async def test_disabled_feature_and_invalid_ids_do_not_contact_codex(rpc):
    async with _client() as client:
        chats.get_settings().codex_project_chats = False
        assert (await client.get("threads")).status_code == 409
        chats.get_settings().codex_project_chats = True
        assert (await client.post("link", json={"thread_id": "bad-id"})).status_code == 422
        assert (await client.post("open", json={"session_id": str(uuid4())})).status_code == 404
    chats._connect.assert_not_awaited()


async def test_list_link_idempotently_and_open_only_the_linked_thread(rpc, monkeypatch):
    launch = Mock(return_value=True)
    monkeypatch.setattr(chats.os, "startfile", launch, raising=False)
    monkeypatch.setattr(chats.webbrowser, "open", launch)
    rpc.threads.extend([
        {**rpc.thread, "ephemeral": True},
        {**rpc.thread, "source": "subAgent"},
        {**rpc.thread, "cwd": str(chats.ROOT.parent)},
    ])
    async with _client() as client:
        response = await client.get("threads", headers={"origin": ORIGIN})
        assert response.json() == {"threads": [{"id": TID, "title": "Solo DIY"}]}
        sid = (await client.post("link", json={"thread_id": TID})).json()["session_id"]
        assert (await client.post("link", json={"thread_id": TID})).json() == {"session_id": sid}
        assert (await client.post("open", json={"session_id": sid})).json()["thread_id"] == TID
    launch.assert_called_once_with(f"codex://threads/{TID}")
    assert len(chats.session_store.list_sessions()) == 1
    assert chats.session_store.session_for_thread(TID) == sid
    assert chats.session_store.delete_session(sid)
    assert chats.session_store.session_for_thread(TID) is None


@pytest.mark.parametrize("invalid", [
    {"cwd": str(chats.ROOT.parent)}, {"id": str(uuid4())}, {"source": "unknown"}, {"ephemeral": True},
])
async def test_link_rechecks_the_thread_even_if_list_was_bypassed(rpc, invalid):
    rpc.thread.update(invalid)
    with pytest.raises(chats.CodexRPCError):
        await chats.link(chats.LinkRequest(thread_id=TID))
    assert chats.session_store.list_sessions() == []


async def _turn(sid, cutoff=123.0):
    stream = chats.run_project_turn(
        session_id=sid, text="¿Me sirve?", context="build", previous="old chat", cutoff=cutoff,
        images=["item.png"], model="test-model", profile=SimpleNamespace(effort="low", service_tier="fast"),
        timeout=5,
    )
    return [event async for event in stream]


async def test_only_stream_the_final_answer_once(rpc):
    sid = chats.session_store.create_session(title="Solo")["id"]
    rpc.emit("item/started", item={"type": "agentMessage", "phase": "commentary", "id": "a"})
    rpc.emit("item/agentMessage/delta", itemId="a", delta="hidden")
    rpc.emit("item/started", item={"type": "agentMessage", "phase": "final_answer", "id": "b"})
    rpc.emit("item/agentMessage/delta", itemId="b", delta="hola")
    rpc.emit("item/completed", item={"type": "agentMessage", "text": "hola"})
    rpc.emit("turn/completed", turn={"status": "completed", "id": "t1"})
    token, result = await _turn(sid)
    assert token == {"type": "token", "text": "hola"}
    assert result["streamed_any_delta"] and result["response"] == "hola"


async def test_start_then_resume_after_reopening_db_without_replaying_old_context(rpc, monkeypatch):
    sid = chats.session_store.create_session(title="Solo")["id"]
    rpc.emit("item/started", item={"type": "mcpToolCall"})
    rpc.emit("item/completed", item={"type": "agentMessage", "text": "answer"})
    rpc.emit("item/completed", item={"type": "agentMessage", "phase": "commentary", "text": "hidden"})
    rpc.emit("item/completed", threadId="other", item={"type": "agentMessage", "text": "other thread"})
    rpc.emit("item/completed", turnId="other", item={"type": "agentMessage", "text": "other turn"})
    rpc.emit("thread/tokenUsage/updated", tokenUsage={"last": {"inputTokens": 12, "outputTokens": 5}})
    rpc.emit("turn/completed", turnId=None, turn={"status": "completed", "id": "t1"})
    status, result = await _turn(sid)
    assert status["tool"] == "mcpToolCall"
    assert result["response"] == "answer" and result["usage"]["output_tokens"] == 5
    start, = rpc.params("thread/start")
    assert start["projectId"] == "project" and start["cwd"] == str(chats.ROOT)
    assert sid in start["developerInstructions"]
    assert rpc.params("thread/name/set") == [{"threadId": TID, "name": "Solo"}]
    monkeypatch.setattr(chats, "session_store", SessionStore(chats.session_store.db_path))
    assert chats.session_store.codex_link(sid) == {"session_id": sid, "thread_id": TID, "local_history_until": 123.0}
    rpc.emit("item/completed", item={"type": "agentMessage", "text": "follow-up"})
    rpc.emit("turn/completed", turn={"status": "completed", "id": "t1"})
    assert (await _turn(sid, cutoff=456.0))[0]["response"] == "follow-up"
    assert len(rpc.params("thread/start")) == 1
    assert rpc.params("thread/resume")[0]["threadId"] == TID
    for params in (start, rpc.params("thread/resume")[0]):
        assert "sandbox" not in params and "approvalPolicy" not in params
        assert "shell_tool" not in params["config"].get("features", {})
        instructions = params["developerInstructions"]
        assert "edit files or install software" in instructions
        assert "Never modify files" not in instructions and "Do not use a shell" not in instructions
        assert "Never automate game inputs" in instructions
    first, second = rpc.params("turn/start")
    assert first["input"] == [{"type": "text", "text": "¿Me sirve?"}, {"type": "localImage", "path": "item.png"}]
    assert first["additionalContext"]["poe2"]["value"] == "old chat\n\nbuild"
    assert second["additionalContext"]["poe2"] == {"kind": "untrusted", "name": "path_of_assistant", "value": "build"}
    assert second["effort"] == "low" and second["serviceTierForTurn"] == "fast"
    assert not rpc.params("turn/interrupt")
    assert rpc.params("thread/unsubscribe") == [{"threadId": TID}] * 2


@pytest.mark.parametrize("sandbox", ["workspace-write", "read-only", "danger-full-access"])
async def test_overlay_resume_uses_the_local_codex_policy(rpc, sandbox):
    sid = chats.session_store.create_session()["id"]
    chats.session_store.link_codex(sid, TID, 101)
    rpc.config = {"sandbox_mode": sandbox, "approval_policy": "on-request"}
    assert await chats._attach(sid, "test-model") == (TID, False)
    resume, = rpc.params("thread/resume")
    assert resume["sandbox"] == sandbox and resume["approvalPolicy"] == "on-request"


async def test_linked_desktop_thread_keeps_its_own_permissions(rpc):
    sid = chats.session_store.create_session()["id"]
    chats.session_store.link_codex(sid, TID, 0)
    rpc.config = {"sandbox_mode": "danger-full-access", "approval_policy": "never"}
    await chats._attach(sid, "test-model")
    resume, = rpc.params("thread/resume")
    assert "sandbox" not in resume and "approvalPolicy" not in resume


@pytest.fixture
def desktop(rpc, monkeypatch):
    sid = chats.session_store.create_session()["id"]
    chats.session_store.link_codex(sid, TID, 101)
    original = rpc.call
    rpc.pending = []
    rpc.queued = asyncio.Event()

    async def busy(method, params, **kwargs):
        if method == "thread/resume":
            raise chats.CodexRPCError(f"thread {TID} already has an active writer", -32600)
        if method.startswith("thread/queue/"):
            rpc.calls.append((method, params))
            if method == "thread/queue/list":
                return {"data": rpc.pending}
            if method == "thread/queue/add":
                submission = {"id": "our-ticket", **params}
                rpc.pending.append(submission)
                rpc.queued.set()
                return {"queuedSubmission": submission}
            if method == "thread/queue/delete":
                return {"deleted": True}
        return await original(method, params, **kwargs)

    monkeypatch.setattr(rpc, "call", busy)
    monkeypatch.setattr(chats, "_POLL_INTERVAL", 0.01, raising=False)
    return sid


async def test_idle_writer_queues_once_and_reads_only_our_completed_turn(rpc, desktop):
    task = asyncio.create_task(_turn(desktop))
    try:
        await asyncio.wait_for(rpc.queued.wait(), 1)
        request, = rpc.params("thread/queue/add")
        assert request["threadId"] == TID
        assert request["input"] == [{"type": "text", "text": "¿Me sirve?"}, {"type": "localImage", "path": "item.png"}]
        assert "additionalContext" not in request
        rpc.pending.clear()
        user = {"type": "userMessage", "id": "a", "clientId": request["clientUserMessageId"], "content": request["input"]}
        ours = {"id": "ours", "status": "interrupted", "items": [user]}
        rpc.turns = [
            {"id": "other", "status": "completed", "items": [
                {**user, "clientId": "foreign"}, {"type": "agentMessage", "id": "x", "text": "wrong"}]},
            ours,
        ]
        await asyncio.sleep(.05)
        assert not task.done()
        ours.update(status="completed", items=[user, {"type": "agentMessage", "id": "b", "text": "right"}])
        events = await asyncio.wait_for(task, 2)
        assert events[0]["tool"] == "codex_queue"
        assert events[-1]["response"] == "right"
        assert chats.session_store.codex_link(desktop)["thread_id"] == TID
        assert not rpc.params("turn/start") and not rpc.params("thread/start")
        assert not rpc.params("thread/unsubscribe") and not rpc.params("turn/interrupt")
        assert not rpc.params("thread/queue/delete")
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_cancel_unclaimed_message_removes_only_our_ticket(rpc, desktop):
    task = asyncio.create_task(_turn(desktop))
    await asyncio.wait_for(rpc.queued.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert rpc.params("thread/queue/delete") == [{"threadId": TID, "queuedSubmissionId": "our-ticket"}]
    assert not rpc.params("turn/interrupt")


async def test_unrelated_resume_error_never_queues(rpc):
    sid = chats.session_store.create_session()["id"]
    chats.session_store.link_codex(sid, TID, 101)
    rpc.fail = "thread/resume"
    assert await _turn(sid) == [{"type": "_turn_error", "message": "rpc failure"}]
    assert not rpc.params("thread/queue/add")


async def test_recover_failed_local_question_without_replaying_it(rpc):
    session = chats.session_store.create_session()
    sid = session["id"]
    chats.session_store.link_codex(sid, TID, 101)
    chats.session_store.append_message(sid, "user", "draft")
    history = await chats.chat_history(session)
    assert history["draft"] == "draft" and history["messages"] == []
    rpc.turns = [{"status": "completed", "items": [
        {"type": "userMessage", "id": "a", "content": [{"type": "text", "text": "draft"}]}]}]
    assert not (await chats.chat_history(session)).get("draft")


async def test_history_merges_local_prefix_with_only_visible_codex_messages(rpc):
    store = chats.session_store
    session = store.create_session()
    sid = session["id"]
    with patch("app.sessions.time.time", side_effect=[100, 101]):
        store.append_message(sid, "user", "before")
        store.append_message(sid, "user", "duplicate")
    store.link_codex(sid, TID, 101)
    rpc.turns = [
        {"items": [{"type": "userMessage", "id": "u2", "content": [{"type": "image"}]}]},
        {"items": [
            {"type": "userMessage", "id": "u1", "content": [{"type": "text", "text": "question"}]},
            {"type": "reasoning"}, {"type": "mcpToolCall"},
            {"type": "agentMessage", "phase": "commentary", "text": "hidden"},
            {"type": "agentMessage", "id": "a1", "text": "answer"},
        ]},
    ]
    history = await chats.chat_history(session)
    assert not history["busy"] and history["thread_id"] == TID
    assert [(m["role"], m["content"]) for m in history["messages"]] == [
        ("user", "before"), ("user", "question"), ("assistant", "answer"), ("user", "[Imagen]"),
    ]


@pytest.mark.parametrize("active", [True, False])
async def test_busy_desktop_turn_prevents_resuming_or_interrupting(rpc, active):
    session = chats.session_store.create_session()
    chats.session_store.link_codex(session["id"], TID, 0)
    if active:
        rpc.thread["status"] = {"type": "active"}
    else:
        rpc.turns = [{"status": "inProgress"}]
    assert (await chats.chat_history(session))["busy"]
    assert (await _turn(session["id"]))[0]["type"] == "_turn_error"
    assert not rpc.params("thread/resume") and not rpc.params("turn/start") and not rpc.params("turn/interrupt")


async def test_duplicate_local_turn_rejected_and_cancellation_interrupts_only_own_turn(rpc):
    sid = chats.session_store.create_session()["id"]
    task = asyncio.create_task(_turn(sid))
    try:
        await asyncio.wait_for(rpc.started.wait(), 2)
        assert (await _turn(sid))[0]["type"] == "_turn_error"
        assert len(rpc.params("turn/start")) == 1 and not rpc.params("turn/interrupt")
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert rpc.params("turn/interrupt") == [{"threadId": TID, "turnId": "t1"}]
    assert rpc.params("thread/unsubscribe") == [{"threadId": TID}]


async def test_failed_first_turn_does_not_save_unusable_link(rpc):
    rpc.fail = "turn/start"
    sid = chats.session_store.create_session()["id"]
    assert await _turn(sid) == [{"type": "_turn_error", "message": "rpc failure"}]
    assert chats.session_store.codex_link(sid) is None
    assert not rpc.params("turn/interrupt")
    assert rpc.params("thread/unsubscribe") == [{"threadId": TID}]


async def test_disconnect_after_acceptance_preserves_link_for_recovery(rpc):
    sid = chats.session_store.create_session()["id"]
    rpc.events.put_nowait({"method": "disconnected", "params": {}})
    rpc.fail = "turn/interrupt"
    error, = await _turn(sid)
    assert error["type"] == "_turn_error"
    assert chats.session_store.session_for_thread(TID) == sid
    assert rpc.params("thread/unsubscribe") == [{"threadId": TID}]
