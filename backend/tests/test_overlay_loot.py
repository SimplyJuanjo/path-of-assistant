"""No game, desktop windows, real Win32 input, network or clipboard access."""

import inspect
import os
import shutil
import subprocess
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import overlay_app
from overlay_loot import FilterReload, reload_in_game


GAME, HUD, OTHER = 11, 12, 13
URL = "http://127.0.0.1:8765/overlay?native=1"


def _info(hwnd):
    return {
        GAME: ("Path of Exile 2", "PathOfExileSteam.exe", 77),
        HUD: ("Path of Assistant Overlay", "pythonw.exe", os.getpid()),
    }[hwnd]


def _windows():
    api = Mock()
    api.FindWindowW.return_value = GAME
    api.IsWindowVisible.return_value = True
    api.IsIconic.return_value = False
    api.GetForegroundWindow.return_value = GAME
    api.GetAsyncKeyState.return_value = 0
    api.SendMessageTimeoutW.return_value = 1

    def owner(hwnd, pointer):
        assert hwnd == GAME
        pointer._obj.value = 77
        return 2

    api.GetWindowThreadProcessId.side_effect = owner
    return api


def test_bridge_targets_only_the_game_and_one_literal_command(monkeypatch):
    api = _windows()
    api.GetForegroundWindow.side_effect = [HUD] + [GAME] * 30
    ctrl = SimpleNamespace(_stop_event=threading.Event(), _ensure_hwnd=lambda: HUD)
    bridge = overlay_app.OverlayBridge(ctrl)
    monkeypatch.setattr(overlay_app, "IS_WINDOWS", True)
    monkeypatch.setattr(overlay_app, "_user32", api, raising=False)
    monkeypatch.setattr(overlay_app, "_window_info", _info)
    monkeypatch.setattr(bridge._filter_reload, "invoke", lambda send: send())
    assert not inspect.signature(bridge.reload_loot_filter).parameters
    assert bridge.reload_loot_filter()["ok"]
    api.FindWindowW.assert_called_once_with("POEWindowClass", "Path of Exile 2")
    api.SetForegroundWindow.assert_called_once_with(GAME)
    packets = [call.args[:3] for call in api.SendMessageTimeoutW.call_args_list]
    enter = [(GAME, 0x100, 13), (GAME, 0x101, 13)]
    assert packets == enter + [(GAME, 0x102, ord(c)) for c in "/reloaditemfilter"] + enter


@pytest.mark.parametrize("reason", [
    "wrong_exe", "title_only", "wrong_game", "other_app", "other_overlay",
    "missing", "hidden", "minimized", "ctrl", "activation_failed", "pid_changed",
])
def test_refuse_unsafe_target_or_state(reason):
    api = _windows()
    info = _info
    if reason == "wrong_exe":
        info = lambda hwnd: ("Path of Exile 2", "pathofexile-helper.exe", 77)
    elif reason == "title_only":
        info = lambda hwnd: ("Path of Exile 2", "", 77)
    elif reason == "wrong_game":
        info = lambda hwnd: ("Path of Exile", "PathOfExile.exe", 77)
    elif reason == "other_app":
        api.GetForegroundWindow.return_value = OTHER
    elif reason == "other_overlay":
        api.GetForegroundWindow.return_value = HUD
        info = lambda hwnd: _info(GAME) if hwnd == GAME else ("overlay", "other.exe", os.getpid() + 1)
    elif reason == "missing":
        api.FindWindowW.return_value = 0
    elif reason == "hidden":
        api.IsWindowVisible.return_value = False
    elif reason == "minimized":
        api.IsIconic.return_value = True
    elif reason == "ctrl":
        api.GetAsyncKeyState.side_effect = lambda vk: 0x8000 if vk == 0x11 else 0
    elif reason == "activation_failed":
        api.GetForegroundWindow.return_value = HUD
        api.SetForegroundWindow.return_value = False
    elif reason == "pid_changed":
        api.GetWindowThreadProcessId.side_effect = lambda hwnd, ptr: 2  # stale owner, PID now zero
    assert not reload_in_game(api, HUD, info)["ok"]
    api.SendMessageTimeoutW.assert_not_called()


def test_focus_loss_or_timeout_aborts_without_retry():
    api = _windows()
    api.GetForegroundWindow.side_effect = [GAME, GAME, GAME, OTHER]
    assert not reload_in_game(api, HUD, _info)["ok"]
    assert api.SendMessageTimeoutW.call_count == 2
    api = _windows()
    api.SendMessageTimeoutW.return_value = 0
    assert not reload_in_game(api, HUD, _info)["ok"]
    api.SendMessageTimeoutW.assert_called_once()


class Event:
    def __iadd__(self, func):
        self.fire = func
        return self


def _webview():
    window = SimpleNamespace(
        events=SimpleNamespace(before_show=Event(), loaded=Event()),
        native=SimpleNamespace(browser=SimpleNamespace(webview=SimpleNamespace(NavigationStarting=Event()))),
        get_current_url=Mock(return_value=URL), evaluate_js=Mock(return_value=True),
    )
    guard = FilterReload()
    guard.attach(window, 8765)
    window.events.before_show.fire()
    window.events.loaded.fire()
    return guard, window


def test_only_exact_native_page_can_use_bridge_and_repeated_clicks_are_rejected():
    guard, window = _webview()
    send = Mock(return_value={"ok": True, "message": "Enviado"})
    assert not guard.invoke(send)["ok"]  # no gesture token
    for uri in ("https://example.org/", URL + "&x", URL.replace("8765", "8766"), "file:///overlay"):
        event = SimpleNamespace(Uri=uri, Cancel=False)
        window.native.browser.webview.NavigationStarting.fire(None, event)
        assert event.Cancel
        window.get_current_url.return_value = uri
        window.evaluate_js.return_value = guard._token
        assert not guard.invoke(send)["ok"]
    send.assert_not_called()
    window.get_current_url.return_value = URL
    assert guard.invoke(send)["ok"]
    assert not guard.invoke(send)["ok"]
    send.assert_called_once()


def test_cancelled_webview_navigation_does_not_inject_a_second_listener():
    guard, window = _webview()
    initial = guard._token
    nav = window.native.browser.webview.NavigationStarting
    nav.fire(None, SimpleNamespace(Uri="http://127.0.0.1:8765/other", Cancel=False))
    window.events.loaded.fire()
    window.evaluate_js.assert_called_once()
    assert guard._token == initial
    nav.fire(None, SimpleNamespace(Uri=URL, Cancel=False))
    assert not guard._token
    window.events.loaded.fire()
    assert guard._token and guard._token != initial


@pytest.mark.skipif(not shutil.which("node"), reason="Node needed for the mocked WebView click handler")
def test_click_script_consumes_only_a_fresh_trusted_reload_button_click():
    _, window = _webview()
    script = window.evaluate_js.call_args.args[0]
    harness = """
        const assert = require("node:assert/strict");
        const vm = require("node:vm");
        let now=10, click;
        const button={id:"poa-reload-loot-filter",disabled:false};
        const context={
            location:{href:"http://127.0.0.1:8765/overlay?native=1"},
            performance:{now:()=>now}, navigator:{userActivation:{isActive:true}},
            document:{getElementById:()=>button},
            addEventListener:(name,fn,capture)=>{assert.equal(name,"click");assert(capture);click=fn}
        };
        context.window=context.top=context;
        assert.equal(vm.runInNewContext(require("fs").readFileSync(0,"utf8"),context),true);
        const event={target:{closest:selector=>selector==="button#poa-reload-loot-filter"?button:null},
                     isTrusted:true, button:0, detail:1};
        const take=context.__poaTakeFilterClick;
        for(const invalid of [{isTrusted:false},{button:2},{detail:2},{target:{closest:()=>null}}]){
            click({...event,...invalid});assert.equal(take(),"");
        }
        click(event);now+=1200;assert.equal(take(),"");
        click(event);assert.ok(take());assert.equal(take(),"");
        click(event);context.location.href="http://127.0.0.1:8766/";assert.equal(take(),"");
    """
    subprocess.run(
        ["node", "-e", harness], input=script, text=True, check=True, timeout=10,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
