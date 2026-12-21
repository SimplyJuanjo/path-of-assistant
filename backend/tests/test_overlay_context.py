import asyncio
import json
import sys
from unittest.mock import Mock

import pytest

import mcp_server
from app.item_compare import compare_item_against_build
from app.tools import overlay_context as context
from scripts import poe2_tool
from tests.test_overlay import SAMPLE_BOW_NEW, _mock_loaded_build


@pytest.fixture
def api(monkeypatch):
    client = Mock()
    monkeypatch.setattr(context.http.client, "HTTPConnection", client)
    monkeypatch.setattr(context, "default_api_base", lambda: "http://localhost:8768/")
    response = client.return_value.getresponse.return_value
    response.status = 200
    return client, response


def _reply(response, **overrides):
    state = {
        "active_session": {"id": "s1", "character_memory": {"notes": "private"}},
        "sessions": [{"id": "s2", "messages": ["private"]}],
        "client_log": {"found": True, "zone": "Village", "character_class": "Ranger",
                       "character_level": 67, "log_path": "private", "character_name": "private"},
        "latest_comparison_raw": "private",
        "overlay_running": True,
        **overrides,
    }
    response.read.return_value = json.dumps(state).encode()


def test_context_exposes_only_build_game_and_matched_card_fields(api):
    client, response = api
    build = _mock_loaded_build()
    card = compare_item_against_build(SAMPLE_BOW_NEW, loaded_build=build)
    card.update(session_id="s1", raw_text="private")
    card["deltas"]["character"] = {
        "dps_before": 300, "dps_after": 375, "unsupported": ["a mod"],
        "resistances": {"cold": {"before": 30, "after": 40, "token": "private"}},
    }
    build["pob_stats"]["raw"] = {"x": "private"}
    variant = build["variants"][0]
    variant["items"][0]["icon_url"] = "private"
    variant["skills"] = [{"name": "Spark", "supports": [{"name": "Arcane Tempo", "icon_url": "private"}]}]
    summary = {**build, **variant, "guide_notes": "private", "url": "private"}
    _reply(response, build=summary, latest_comparison=card, latest_comparison_at=123.4)

    snapshot = context.overlay_context("s1")
    client.assert_called_once_with("127.0.0.1", 8768, timeout=4)
    client.return_value.request.assert_called_once_with("GET", "/api/overlay/state?session_id=s1")
    client.return_value.close.assert_called_once()
    assert "private" not in json.dumps(snapshot)
    assert snapshot["build"]["pob_stats"]["defence"]["life"] == 2450
    assert snapshot["build"]["skills"][0]["supports"] == ["Arcane Tempo"]
    assert snapshot["build"]["items"][0]["name"] == "Gale Volley"
    assert snapshot["latest_comparison_at"] == 123.4
    comparison = snapshot["latest_comparison"]
    assert comparison["candidate"]["name"] == "Storm Song"
    assert comparison["character"]["dps_after"] == 375
    assert comparison["character"]["resistances"]["cold"]["after"] == 40
    assert comparison["weapon_dps"]["candidate_total"] == card["deltas"]["dps"]["candidate_total"]


@pytest.mark.parametrize("other_id", [None, "s2"])
def test_no_cross_session_data_even_if_server_falls_back_to_newest_build(api, other_id):
    _, response = api
    _reply(response, active_session={"id": other_id}, build={"class_name": "private"})
    assert context.overlay_context("s1")["error"] == "session_not_found"
    _reply(response, latest_comparison={"session_id": other_id}, latest_comparison_at=111)
    out = context.overlay_context("s1")
    assert out["ok"] and out["build"] is None
    assert out["client_log"]["character_level"] == 67
    assert out["latest_comparison"] is out["latest_comparison_at"] is None


@pytest.mark.parametrize("base", [
    "https://127.0.0.1:8765", "http://127.0.0.1:0", "http://127.0.0.1:65536",
    "http://localhost:bad", "http://localhost:8765@elsewhere", "http://example.org:8765",
    "http://127.0.0.1:8765/extra", "http://user:pass@localhost:8765",
])
def test_only_loopback_origin_with_valid_port(api, monkeypatch, base):
    client, _ = api
    monkeypatch.setattr(context, "default_api_base", lambda: base)
    assert context.overlay_context("s1")["error"] == "bad_api_address"
    client.assert_not_called()


def test_invalid_session_redirect_bad_json_and_timeout_never_leak_details(api):
    client, response = api
    for sid in ("", "s1&session_id=s2", "s1\r\n/other", "s" * 101):
        assert context.overlay_context(sid)["error"] == "invalid_session"
    client.assert_not_called()
    response.status = 302
    assert context.overlay_context("s1")["error"] == "server_error"
    client.return_value.request.assert_called_once()
    response.status = 200
    response.read.return_value = b"private"
    assert context.overlay_context("s1")["error"] == "unexpected_response"
    response.read.return_value = b" " * (context._MAX_BYTES + 1)
    assert context.overlay_context("s1")["error"] == "response_too_large"
    response.read.side_effect = TimeoutError("private")
    out = context.overlay_context("s1")
    assert out["error"] == "backend_unreachable"
    assert "private" not in json.dumps(out)


def test_mcp_and_cli_return_same_read_only_snapshot_without_pob(api, monkeypatch, capsys):
    _, response = api
    card = compare_item_against_build(SAMPLE_BOW_NEW)
    card.update(session_id="s1", character_unavailable={"code": "no_build", "detail": "private"})
    _reply(response, latest_comparison=card)
    tools = asyncio.run(mcp_server.mcp.list_tools())
    tool = next(t for t in tools if t.name == "poe2_overlay_context")
    annotations = tool.annotations.model_dump(by_alias=True)
    assert annotations["readOnlyHint"] and not annotations["destructiveHint"]
    result = asyncio.run(mcp_server.poe2_overlay_context("s1"))
    assert result["ok"] and result["latest_comparison"]["character_unavailable"] == {"code": "no_build"}
    assert "private" not in json.dumps(result)
    monkeypatch.setattr(sys, "argv", ["poe2_tool.py", "overlay-context", "--session", "s1"])
    poe2_tool.main()
    assert json.loads(capsys.readouterr().out) == result
