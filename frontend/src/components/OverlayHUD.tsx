"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  Clipboard,
  Eye,
  EyeOff,
  ExternalLink,
  Gem,
  GripVertical,
  Heart,
  Loader2,
  Lock,
  MapPin,
  MessageSquare,
  Minus,
  PanelRightOpen,
  Power,
  RefreshCw,
  Send,
  Shield,
  Square,
  Swords,
  Undo2,
  Unlock,
  X,
} from "lucide-react";
import {
  API_BASE,
  AttachedBuildElement,
  ClientLogState,
  CodexSession,
  InventoryFocus,
  MobalyticsBuild,
  ModelMode,
  OverlayComparisonResult,
  OverlayPreferences,
  OverlayStateResponse,
  askAboutComparison,
  clearOverlayComparison,
  compareOverlayItem,
  comparisonElement,
  createSession,
  equipOverlayItem,
  getCodexSession,
  getOverlayEventsUrl,
  getOverlayState,
  linkCodexThread,
  openCodexSession,
  stopChatTurn,
  streamChat,
  syncLocalPoB2Build,
  undoOverlayLocalChanges,
  updateInventoryProfile,
  updateOverlayConfig,
} from "@/lib/api";
import { DrawerHotkey, hotkeyFromEvent } from "@/lib/hotkey";
import { SUPPORT_URL } from "@/lib/settings";
import ComparisonCard from "./ComparisonCard";
import { useKeptScroll } from "@/lib/useKeptScroll";
import MarkdownRenderer from "./MarkdownRenderer";
import OverlayChatControls, { ChatAction } from "./OverlayChatControls";
import OverlayInventoryProfile from "./OverlayInventoryProfile";
import OverlayLootFilter from "./OverlayLootFilter";
import OverlayPoB2Sync from "./OverlayPoB2Sync";
import OverlayVoice from "./OverlayVoice";

type OverlayMode = "mini" | "compare" | "drawer";
type DrawerTab = "compare" | "chat" | "loot" | "build";

interface OverlayChatMsg {
  id: string;
  role: "user" | "assistant";
  content: string;
  isStreaming?: boolean;
  error?: string;
}

interface PyWebViewBridge {
  inventory_marks?: (action: "enable" | "disable" | "clear" | "toggle" | "status") => Promise<boolean>;
  set_mode?: (mode: OverlayMode) => Promise<unknown>;
  set_session_id?: (id: string) => Promise<unknown>;
  open_full_workspace?: () => Promise<unknown>;
  set_opacity?: (opacity: number) => Promise<unknown>;
  set_click_through?: (enabled: boolean) => Promise<unknown>;
  set_auto_compare?: (enabled: boolean) => Promise<unknown>;
  set_auto_hide?: (enabled: boolean) => Promise<unknown>;
  compare_clipboard_now?: () => Promise<{ ok: boolean; reason?: string }>;
  reload_loot_filter?: () => Promise<{ ok: boolean; message: string }>;
  open_support_url?: () => Promise<unknown>;
  get_hotkey?: () => Promise<HotkeyResult>;
  set_hotkey?: (vk: number, mods: number, label: string) => Promise<HotkeyResult>;
  reset_hotkey?: () => Promise<HotkeyResult>;
  pause_hotkey?: (paused: boolean) => Promise<unknown>;
  hide_overlay?: () => Promise<unknown>;
  close_overlay?: () => Promise<unknown>;
}

interface HotkeyResult {
  ok: boolean;
  reason?: string;
  hotkey: DrawerHotkey;
}

declare global {
  interface Window {
    pywebview?: { api?: PyWebViewBridge };
    __poaOverlayCommand?: (cmd: string, payload?: Record<string, unknown>) => void;
  }
}

function getBridge(): PyWebViewBridge | null {
  if (typeof window === "undefined") return null;
  return window.pywebview?.api ?? null;
}

function fmtCompact(val: number | null | undefined): string {
  if (val === null || val === undefined || Number.isNaN(val)) return "—";
  if (Math.abs(val) >= 1_000_000) return `${(val / 1_000_000).toFixed(2)}M`;
  if (Math.abs(val) >= 10_000) return `${(val / 1_000).toFixed(1)}k`;
  return Math.round(val).toLocaleString();
}

export default function OverlayHUD() {
  const [isNative, setIsNative] = useState(false);
  const [drawerKey, setDrawerKey] = useState<string>('"');
  const [isCapturingKey, setIsCapturingKey] = useState(false);
  const [mode, setModeState] = useState<OverlayMode>("mini");
  const [drawerTab, setDrawerTab] = useState<DrawerTab>("compare");
  const [lootChanged, setLootChanged] = useState(false);

  useEffect(() => {
    if (mode === "drawer" && drawerTab === "loot" && lootChanged) setLootChanged(false);
  }, [mode, drawerTab, lootChanged]);

  const [state, setState] = useState<OverlayStateResponse | null>(null);
  const [selectedSessionId, setSelectedSessionId] = useState<string>("");
  const [clientLog, setClientLog] = useState<ClientLogState | null>(null);
  const [prefs, setPrefs] = useState<OverlayPreferences>({
    auto_compare_clipboard: true,
    auto_hide_outside_poe2: false,
    opacity: 0.94,
    click_through: false,
  });

  // Comparison state
  const [comparison, setComparison] = useState<OverlayComparisonResult | null>(null);
  const [comparisonRaw, setComparisonRaw] = useState<string>("");
  const [manualPaste, setManualPaste] = useState<string>("");
  const [compareError, setCompareError] = useState<string>("");
  const [isComparing, setIsComparing] = useState<boolean>(false);
  // The background translation of the shown item never reported back (see the pending effect below)
  const [pendingTimedOut, setPendingTimedOut] = useState<boolean>(false);
  // Counts fresh comparisons, so copying the same item again restarts the pending wait
  const [compareSeq, setCompareSeq] = useState<number>(0);

  // "Equipped": the compared item goes into the session build as a local change
  const [isEquipping, setIsEquipping] = useState<boolean>(false);
  const [equipError, setEquipError] = useState<string>("");
  const [isUndoingLocal, setIsUndoingLocal] = useState<boolean>(false);
  const [localChangesError, setLocalChangesError] = useState<string>("");
  const [showLocalChanges, setShowLocalChanges] = useState<boolean>(false);
  const [confirmRefreshPoB, setConfirmRefreshPoB] = useState<boolean>(false);
  const selectedSessionIdRef = useRef<string>("");
  const stateRequest = useRef(0);

  // Sync & settings state
  const [isRefreshingPoB, setIsRefreshingPoB] = useState(false);
  const [syncRevision, setSyncRevision] = useState(0);
  const [statusNotice, setStatusNotice] = useState<string>("");
  const [customLogPath, setCustomLogPath] = useState<string>("");
  const [marksEnabled, setMarksEnabled] = useState(false);
  const [marksBusy, setMarksBusy] = useState(false);
  const [profileBusy, setProfileBusy] = useState(false);
  const [profileNotice, setProfileNotice] = useState("");
  const [savingInventory, setSavingInventory] = useState(false);
  const [inventoryError, setInventoryError] = useState("");
  const inventoryWrite = useRef<{ changed: boolean } | null>(null);
  const lastRevision = useRef<string | null>(null);

  // Quick AI Chat state
  const [messages, setMessages] = useState<OverlayChatMsg[]>([]);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const chatInput = drafts[selectedSessionId] || "";
  const setChatInput = useCallback((value: string) => {
    setDrafts((prev) => ({ ...prev, [selectedSessionId]: value }));
  }, [selectedSessionId]);
  const [theorycraft, setTheorycraft] = useState(false);
  const [isStreaming, setIsStreaming] = useState<boolean>(false);
  const [queueLabel, setQueueLabel] = useState("");
  const [attachCompared, setAttachCompared] = useState<boolean>(true);
  const [isStartingChat, setIsStartingChat] = useState<boolean>(false);
  const [codex, setCodex] = useState<Omit<CodexSession, "messages"> | null>(null);
  const [historyError, setHistoryError] = useState("");
  const [chatError, setChatError] = useState("");
  const actionPending = useRef(false);
  const chatVisible = mode === "drawer" && drawerTab === "chat";
  const buildVisible = mode === "drawer" && drawerTab === "build";
  const buildChecked = useRef(false);
  const sessionLocked = !state || isStartingChat || isStreaming || isRefreshingPoB || isEquipping || isUndoingLocal || savingInventory;
  const chatLocked = sessionLocked || Boolean(codex?.busy);
  const abortRef = useRef<AbortController | null>(null);
  const turnIdRef = useRef<string | null>(null);
  const { attach: chatScrollRef, follow: followChat } = useKeptScroll(messages);
  const isDraggingOpacityRef = useRef<boolean>(false);
  const opacitySaveTimerRef = useRef<number | null>(null);

  const setMode = useCallback((next: OverlayMode) => {
    setModeState(next);
    const bridge = getBridge();
    if (bridge?.set_mode) {
      bridge.set_mode(next).catch(() => {});
    }
  }, []);

  const flashNotice = useCallback((msg: string) => {
    setStatusNotice(msg);
    window.setTimeout(() => {
      setStatusNotice((prev) => (prev === msg ? "" : prev));
    }, 3200);
  }, []);

  const loadState = useCallback(async (sessionId?: string | null, saved?: OverlayStateResponse) => {
    const request = ++stateRequest.current;
    try {
      const data = saved ?? await getOverlayState(sessionId);
      if (request !== stateRequest.current) return false;
      const id = data.active_session?.id || "";
      if (sessionId && id !== sessionId) {
        setChatError("La sesión elegida ya no está disponible.");
        return false;
      }
      const changed = selectedSessionIdRef.current !== id;
      if (changed) {
        selectedSessionIdRef.current = id;
        setSelectedSessionId(id);
        setLootChanged(false);
        setMessages([]);
        setQueueLabel("");
        setCodex(null);
        setHistoryError("");
        setChatError("");
        followChat();
        setShowLocalChanges(false);
        setConfirmRefreshPoB(false);
        setLocalChangesError("");
        setManualPaste("");
        setCompareError("");
        setEquipError("");
        setInventoryError("");
        setAttachCompared(true);
      }
      setState(data);
      const revision = data.inventory?.revision || "";
      if (lastRevision.current !== null && (changed || lastRevision.current !== revision)) {
        getBridge()?.inventory_marks?.("clear").catch(() => {
          if (selectedSessionIdRef.current === id && lastRevision.current === revision) {
            setInventoryError("No se pudieron borrar las marcas anteriores. Bórralas antes de comparar.");
          }
        });
      }
      lastRevision.current = revision;
      setClientLog(data.client_log);
      setCustomLogPath((prev) => prev || data.client_log.log_path || "");
      setPrefs(data.preferences);
      if (data.latest_comparison && (data.latest_comparison.session_id || "") === id) {
        setComparison(data.latest_comparison);
        setComparisonRaw(data.latest_comparison_raw || "");
      } else if (changed) {
        setComparison(null);
        setComparisonRaw("");
      }
      return true;
    } catch {
      if (request === stateRequest.current) setChatError("No se pudo cargar la sesión del asistente.");
      return false;
    }
  }, [followChat]);

  const saveInventory = async (focus: InventoryFocus, decisive: boolean) => {
    const id = selectedSessionId;
    const profile = state?.inventory;
    if (sessionLocked || actionPending.current || inventoryWrite.current || profileBusy ||
        !id || id !== selectedSessionIdRef.current || id !== state?.active_session?.id ||
        !profile?.customizable || !profile.revision || profile.revision !== lastRevision.current) return;
    const write = { changed: false };
    inventoryWrite.current = write;
    setSavingInventory(true);
    setInventoryError("");
    const request = stateRequest.current;
    try {
      const next = await updateInventoryProfile(id, { focus, decisive, revision: profile.revision });
      if (selectedSessionIdRef.current !== id) return;
      inventoryWrite.current = null;
      // Coalesce SSE notifications during the POST into a single fresh read.
      const current = !write.changed && request === stateRequest.current;
      const loaded = await loadState(id, current ? next : undefined);
      if (loaded && selectedSessionIdRef.current === id) {
        flashNotice(marksEnabled ? "Perfil guardado. Vuelve a copiar los objetos para marcarlos." : "Perfil guardado para este personaje.");
      }
    } catch (err) {
      if (selectedSessionIdRef.current !== id) return;
      inventoryWrite.current = null;
      setInventoryError(err instanceof Error && !(err instanceof TypeError) ? err.message : "No se pudo guardar el perfil de inventario.");
      // A stale revision must be reloaded before the player can retry.
      await loadState(id);
    } finally {
      inventoryWrite.current = null;
      setSavingInventory(false);
    }
  };

  const refreshProfile = useCallback(async (id: string) => {
    setProfileBusy(true);
    try {
      const res = await fetch(`${API_BASE}/api/overlay/refresh-profile?session_id=${encodeURIComponent(id)}`, { method: "POST" });
      const result = await res.json();
      if (selectedSessionIdRef.current !== id) return;
      if (!res.ok) {
        setProfileNotice(result.detail || "No se pudo actualizar el perfil.");
        return;
      }
      if (result.changed) await loadState(id);
      setProfileNotice(`${result.changed ? "Equipo actualizado" : "Último perfil disponible"} · nivel ${result.level}`);
    } catch {
      if (selectedSessionIdRef.current === id) setProfileNotice("Sin conexión. Se conserva la última copia.");
    } finally {
      setProfileBusy(false);
    }
  }, [loadState]);

  useEffect(() => {
    setProfileNotice("");
    if (!isNative || !selectedSessionId || !state?.inventory?.refresh) return;
    void refreshProfile(selectedSessionId);
  }, [isNative, selectedSessionId, state?.inventory?.refresh, refreshProfile]);

  // Ctrl+C comes from the native watcher rather than the browser.
  useEffect(() => {
    const sync = () => getBridge()?.set_session_id?.(selectedSessionId).catch(() => {
      setCompareError("No se pudo seleccionar la sesión para comparar objetos.");
    });
    sync();
    window.addEventListener("pywebviewready", sync);
    return () => window.removeEventListener("pywebviewready", sync);
  }, [selectedSessionId]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);
    const nativeFlag = params.get("native") === "1" || Boolean(window.pywebview?.api);
    setIsNative(nativeFlag);
    if (!nativeFlag) {
      // When previewed in a regular browser tab, open the full drawer immediately
      setModeState("drawer");
    }
    loadState();
  }, [loadState]);

  // The server returns the complete history. Replace streamed rows to avoid duplicates.
  const initialized = Boolean(state);
  useEffect(() => {
    if (!initialized || isStreaming || isStartingChat) return;
    const controller = new AbortController();
    let reading = false;
    const stale = () => controller.signal.aborted || selectedSessionIdRef.current !== selectedSessionId
      || actionPending.current || abortRef.current !== null;
    const refresh = async () => {
      if (reading || stale()) return;
      reading = true;
      try {
        const { messages: saved, draft, ...info } = await getCodexSession(selectedSessionId, controller.signal);
        if (stale()) return;
        if (!selectedSessionId && info.session_id) {
          await loadState(info.session_id);
          return;
        }
        setCodex(info);
        setHistoryError("");
        // An empty entry also counts as initialized: never refill a cleared draft on a poll.
        if (selectedSessionId) {
          setDrafts((prev) => selectedSessionId in prev ? prev : { ...prev, [selectedSessionId]: draft ?? "" });
        }
        setMessages((prev) => (
          prev.length === saved.length && prev.every((m, i) =>
            m.id === saved[i].id && m.role === saved[i].role && m.content === saved[i].content
          ) ? prev : saved
        ));
      } catch (err) {
        if (!stale()) setHistoryError(err instanceof Error ? err.message : "No se pudo sincronizar el chat.");
      } finally {
        reading = false;
      }
    };
    void refresh();
    const interval = chatVisible ? window.setInterval(refresh, 6000) : undefined;
    if (chatVisible) window.addEventListener("focus", refresh);
    return () => {
      controller.abort();
      window.clearInterval(interval);
      window.removeEventListener("focus", refresh);
    };
  }, [initialized, chatVisible, isStreaming, isStartingChat, selectedSessionId, loadState]);

  // An identical PoB snapshot can renew its timestamp without a build_updated event.
  useEffect(() => {
    if (!buildVisible) {
      buildChecked.current = false;
      return;
    }
    if (buildChecked.current || sessionLocked || profileBusy || actionPending.current || inventoryWrite.current) return;
    buildChecked.current = true;
    void loadState(selectedSessionIdRef.current || null);
  }, [buildVisible, sessionLocked, profileBusy, loadState]);

  // The native layer can turn itself off if its window could not open.
  useEffect(() => {
    if (!isNative || !buildVisible || marksBusy) return;
    let active = true;
    const refresh = () => getBridge()?.inventory_marks?.("status").then((enabled) => {
      if (active) setMarksEnabled(enabled);
    }).catch(() => {});
    refresh();
    window.addEventListener("pywebviewready", refresh);
    return () => {
      active = false;
      window.removeEventListener("pywebviewready", refresh);
    };
  }, [isNative, buildVisible, marksBusy]);

  // The drawer hotkey lives in the native overlay process; ask it once the pywebview bridge is ready.
  useEffect(() => {
    if (!isNative) return;
    const load = () => {
      getBridge()
        ?.get_hotkey?.()
        .then((res) => res?.hotkey?.label && setDrawerKey(res.hotkey.label))
        .catch(() => {});
    };
    load();
    window.addEventListener("pywebviewready", load);
    return () => window.removeEventListener("pywebviewready", load);
  }, [isNative]);

  const startKeyCapture = useCallback(() => {
    setIsCapturingKey(true);
    getBridge()?.pause_hotkey?.(true).catch(() => {});
  }, []);

  const stopKeyCapture = useCallback(() => {
    setIsCapturingKey(false);
    getBridge()?.pause_hotkey?.(false).catch(() => {});
  }, []);

  const applyHotkeyResult = useCallback(
    (res: HotkeyResult | undefined) => {
      if (!res) return;
      if (res.hotkey?.label) setDrawerKey(res.hotkey.label);
      flashNotice(res.ok ? `Drawer key set to ${res.hotkey.label}` : res.reason || "Could not set that key.");
    },
    [flashNotice]
  );

  const resetDrawerKey = useCallback(() => {
    getBridge()
      ?.reset_hotkey?.()
      .then(applyHotkeyResult)
      .catch(() => {});
  }, [applyHotkeyResult]);

  // Listening for a new drawer key: the next non-modifier key (with Ctrl/Alt/Shift) becomes the binding; Esc cancels.
  useEffect(() => {
    if (!isCapturingKey) return;
    const onKey = (e: KeyboardEvent) => {
      e.preventDefault();
      e.stopImmediatePropagation();
      if (e.key === "Escape") {
        stopKeyCapture();
        return;
      }
      const hotkey = hotkeyFromEvent(e);
      if (!hotkey) return;
      setIsCapturingKey(false);
      const bridge = getBridge();
      if (!bridge?.set_hotkey) {
        stopKeyCapture();
        return;
      }
      bridge
        .set_hotkey(hotkey.vk, hotkey.mods, hotkey.label)
        .then((res) => {
          applyHotkeyResult(res);
          if (!res?.ok) bridge.pause_hotkey?.(false).catch(() => {});
        })
        .catch(() => stopKeyCapture());
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [isCapturingKey, stopKeyCapture, applyHotkeyResult]);

  const applyOverlayCommand = useCallback(
    (cmd: string, payload?: Record<string, unknown>) => {
      if (cmd === "toggle_drawer") {
        const target = (payload?.mode as OverlayMode) || "drawer";
        setModeState(target);
      } else if (cmd === "open_compare") {
        setDrawerTab("compare");
        setModeState("drawer");
      } else if (cmd === "open_chat") {
        setDrawerTab("chat");
        setModeState("drawer");
      } else if (cmd === "toggle_click_through") {
        const locked = Boolean(payload?.click_through);
        setPrefs((p) => ({ ...p, click_through: locked }));
        if (locked) setModeState("mini");
      } else if (cmd === "collapse") {
        setModeState("mini");
      } else if (cmd === "set_drawer_key") {
        const key = payload as unknown as DrawerHotkey | undefined;
        if (key) {
          getBridge()
            ?.set_hotkey?.(key.vk, key.mods, key.label)
            .then(applyHotkeyResult)
            .catch(() => {});
        }
      } else if (cmd === "reset_drawer_key") {
        resetDrawerKey();
      } else if (cmd === "quit") {
        getBridge()?.close_overlay?.().catch(() => {});
      }
    },
    [applyHotkeyResult, resetDrawerKey]
  );

  // Settings can also be changed in the main app: only this window can apply them to itself
  const prefsRef = useRef(prefs);
  useEffect(() => {
    prefsRef.current = prefs;
  }, [prefs]);
  const applyPrefsToWindow = useCallback((next: OverlayPreferences) => {
    const bridge = getBridge();
    const current = prefsRef.current;
    if (!bridge) return;
    if (next.opacity !== current.opacity && !isDraggingOpacityRef.current) {
      bridge.set_opacity?.(next.opacity).catch(() => {});
    }
    if (next.auto_hide_outside_poe2 !== current.auto_hide_outside_poe2) {
      bridge.set_auto_hide?.(next.auto_hide_outside_poe2).catch(() => {});
    }
    if (next.auto_compare_clipboard !== current.auto_compare_clipboard) {
      bridge.set_auto_compare?.(next.auto_compare_clipboard).catch(() => {});
    }
    if (next.click_through !== current.click_through) {
      bridge.set_click_through?.(next.click_through).catch(() => {});
      if (next.click_through) setModeState("mini");
    }
  }, []);

  // Register direct 0ms JS command receiver for native pywebview hotkey calls
  useEffect(() => {
    window.__poaOverlayCommand = applyOverlayCommand;
    return () => {
      delete window.__poaOverlayCommand;
    };
  }, [applyOverlayCommand]);

  // Fetch the server's current comparison for the item on the card. Used when the event stream
  // (re)connects and while a translation is pending, so a missed "update" event cannot leave the
  // card on "translating" forever. Never opens a card or switches to another item.
  const resyncComparison = useCallback(async () => {
    try {
      const data = await getOverlayState(selectedSessionIdRef.current);
      const latest = data.latest_comparison;
      const raw = data.latest_comparison_raw || "";
      if (!latest || (latest.session_id || "") !== selectedSessionIdRef.current) return;
      setComparisonRaw((prevRaw) => {
        if (prevRaw && prevRaw === raw) setComparison(latest);
        return prevRaw;
      });
    } catch {
      // Backend unreachable: the next reconnect tries again
    }
  }, []);

  // While character DPS is pending: re-check every 15 s, and stop waiting once the server's own
  // limit has passed.
  const pendingTimeoutS = comparison?.character_pending
    ? comparison.character_pending_timeout_s ?? 195
    : 0;
  useEffect(() => {
    setPendingTimedOut(false);
    if (!pendingTimeoutS) return;
    const poll = window.setInterval(resyncComparison, 15000);
    const giveUp = window.setTimeout(() => {
      resyncComparison().finally(() => setPendingTimedOut(true));
    }, (pendingTimeoutS + 10) * 1000);
    return () => {
      window.clearInterval(poll);
      window.clearTimeout(giveUp);
    };
  }, [comparisonRaw, compareSeq, pendingTimeoutS, resyncComparison]);

  // Live SSE subscription for clipboard item compares, Client.txt zone/level updates, and global hotkeys
  useEffect(() => {
    const es = new EventSource(getOverlayEventsUrl());

    es.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "connected") {
          // First frame of every (re)connection: catch up on anything published while offline
          resyncComparison();
        } else if (msg.type === "client_log" && msg.payload) {
          setClientLog(msg.payload as ClientLogState);
        } else if (msg.type === "preferences" && msg.payload) {
          const incoming = msg.payload as OverlayPreferences;
          applyPrefsToWindow(incoming);
          setPrefs((prev) =>
            isDraggingOpacityRef.current
              ? { ...incoming, opacity: prev.opacity }
              : incoming
          );
        } else if (msg.type === "comparison_cleared") {
          setComparison(null);
          setComparisonRaw("");
          setManualPaste("");
          setCompareError("");
          setEquipError("");
        } else if (msg.type === "loot_filter_updated") {
          if (msg.payload?.session_id === selectedSessionIdRef.current) setLootChanged(true);
        } else if (msg.type === "inventory_profile_updated") {
          if (msg.payload?.session_id !== selectedSessionIdRef.current || actionPending.current) return;
          if (inventoryWrite.current) inventoryWrite.current.changed = true;
          else void loadState(selectedSessionIdRef.current);
        } else if (msg.type === "build_updated") {
          if (msg.payload?.session_id !== selectedSessionIdRef.current) return;
          setSyncRevision((n) => n + 1);
          if (actionPending.current) return;
          loadState(selectedSessionIdRef.current || null);
        } else if (msg.type === "item_compared" && msg.payload?.comparison && msg.payload?.update) {
          // Background result (e.g. PoB2 character DPS of a translated item): refresh the card only
          // while it still shows the same item, without reopening a popup the player closed.
          if ((msg.payload.comparison.session_id || "") !== selectedSessionIdRef.current) return;
          const raw = msg.payload.raw_text || "";
          setComparisonRaw((prevRaw) => {
            if (prevRaw === raw) setComparison(msg.payload.comparison as OverlayComparisonResult);
            return prevRaw;
          });
        } else if (msg.type === "item_compared" && msg.payload?.comparison) {
          if ((msg.payload.comparison.session_id || "") !== selectedSessionIdRef.current) return;
          setComparison(msg.payload.comparison as OverlayComparisonResult);
          setComparisonRaw(msg.payload.raw_text || "");
          setCompareSeq((n) => n + 1);
          setCompareError("");
          setEquipError("");
          setAttachCompared(true);
          setDrawerTab("compare");
          setModeState((prev) => (prev === "drawer" ? "drawer" : "compare"));
        } else if (msg.type === "overlay_command" && msg.payload?.command) {
          applyOverlayCommand(msg.payload.command as string, msg.payload.payload);
        }
      } catch {
        // Ignore malformed keepalive frames
      }
    };

    return () => {
      es.close();
    };
  }, [applyOverlayCommand, applyPrefsToWindow, loadState, resyncComparison]);

  // ESC collapses popup/drawer back to Mini HUD when running inside native WebView2
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && isNative && mode !== "mini" && !isCapturingKey) {
        setMode("mini");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [isNative, mode, setMode, isCapturingKey]);

  const handleManualCompare = useCallback(
    async (raw: string, slotOverride?: string | null) => {
      const cleaned = raw.trim();
      if (!cleaned) return;
      const sessionId = selectedSessionIdRef.current;
      setIsComparing(true);
      setCompareError("");
      setEquipError("");
      try {
        const res = await compareOverlayItem(cleaned, {
          sessionId: sessionId || null,
          slotOverride: slotOverride || null,
          source: "manual",
        });
        if (sessionId !== selectedSessionIdRef.current || (res.session_id || "") !== sessionId
          || (res.comparison.session_id || "") !== sessionId) return;
        setComparison(res.comparison);
        setComparisonRaw(cleaned);
        setCompareSeq((n) => n + 1);
        setManualPaste("");
        setAttachCompared(true);
      } catch (err) {
        if (sessionId !== selectedSessionIdRef.current) return;
        const message = err instanceof Error ? err.message : "Could not parse item.";
        setCompareError(message);
        // The selected session was deleted meanwhile: pick up the session list again
        if (/session does not exist/i.test(message)) void loadState(null);
      } finally {
        setIsComparing(false);
      }
    },
    [loadState]
  );

  const handleClearComparison = useCallback(async () => {
    setComparison(null);
    setComparisonRaw("");
    setManualPaste("");
    setCompareError("");
    setEquipError("");
    try {
      await clearOverlayComparison();
    } catch {
      // Local state already cleared
    }
  }, []);

  const handleClipboardButton = useCallback(async () => {
    const bridge = getBridge();
    if (bridge?.compare_clipboard_now) {
      const res = await bridge.compare_clipboard_now();
      if (!res?.ok) {
        setCompareError(res?.reason || "No PoE 2 Ctrl+C item found in clipboard.");
        setDrawerTab("compare");
        setMode("drawer");
      }
      return;
    }
    if (navigator.clipboard?.readText) {
      try {
        const text = await navigator.clipboard.readText();
        await handleManualCompare(text);
      } catch {
        setCompareError("Clipboard read blocked by browser — paste item text below.");
      }
    }
  }, [handleManualCompare, setMode]);

  const localChanges = useMemo(() => state?.build?.local_changes ?? [], [state?.build?.local_changes]);

  const runRefreshPoB = useCallback(async () => {
    setConfirmRefreshPoB(false);
    setIsRefreshingPoB(true);
    try {
      const res = await syncLocalPoB2Build(selectedSessionId || undefined);
      await loadState(res.session?.id || selectedSessionId);
      setSyncRevision((n) => n + 1);
      flashNotice(
        res.replaced_local_changes
          ? `PoB2 build synced! It replaced ${res.replaced_local_changes} local change${
              res.replaced_local_changes === 1 ? "" : "s"
            }.`
          : "PoB2 build synced!"
      );
    } catch (err) {
      flashNotice(err instanceof Error ? err.message : "PoB2 sync failed.");
    } finally {
      setIsRefreshingPoB(false);
    }
  }, [flashNotice, loadState, selectedSessionId]);

  // Refresh PoB2 replaces items equipped from the overlay: ask first when there are any
  const handleRefreshPoB = useCallback(() => {
    if (localChanges.length > 0) {
      setConfirmRefreshPoB(true);
      return;
    }
    runRefreshPoB();
  }, [localChanges.length, runRefreshPoB]);

  // The player equipped the compared item in game: put it into the build it was compared against
  const handleEquipped = useCallback(async () => {
    const slot = comparison?.matched_slot;
    const sessionId = comparison?.session_id;
    if (!comparison || !slot || !sessionId || !comparisonRaw || isEquipping) return;
    setIsEquipping(true);
    setEquipError("");
    try {
      const res = await equipOverlayItem(sessionId, comparisonRaw, slot);
      if (res.comparison) setComparison(res.comparison);
      await loadState(selectedSessionIdRef.current || sessionId);
    } catch (err) {
      setEquipError(err instanceof Error ? err.message : "Could not equip the item.");
    } finally {
      setIsEquipping(false);
    }
  }, [comparison, comparisonRaw, isEquipping, loadState]);

  const handleUndoLocalChanges = useCallback(async () => {
    const sessionId = state?.active_session?.id;
    if (!sessionId || isUndoingLocal) return;
    setIsUndoingLocal(true);
    setLocalChangesError("");
    try {
      const res = await undoOverlayLocalChanges(sessionId);
      await loadState(sessionId);
      setShowLocalChanges(false);
      flashNotice(res.message);
    } catch (err) {
      setLocalChangesError(err instanceof Error ? err.message : "Could not undo the local changes.");
    } finally {
      setIsUndoingLocal(false);
    }
  }, [flashNotice, isUndoingLocal, loadState, state?.active_session?.id]);

  const createOverlaySession = useCallback(async (title = "") => {
    const current = state?.active_session;
    const created = await createSession(
      title || "New Build Session", undefined, current?.env_key, current?.env_title
    );
    if (!created.id || !(await loadState(created.id))) {
      throw new Error("No se pudo abrir la nueva sesión.");
    }
    if (!current) {
      // The first draft was written before a session existed.
      setDrafts((prev) => prev[""] ? { ...prev, [created.id]: prev[""], "": "" } : prev);
    }
    return created.id;
  }, [loadState, state?.active_session]);

  const handleChatAction = async (action: ChatAction) => {
    if (sessionLocked || actionPending.current || abortRef.current) return;
    actionPending.current = true;
    setIsStartingChat(true);
    setChatError("");
    try {
      if (action.type === "select") {
        await loadState(action.id);
      } else if (action.type === "create") {
        await createOverlaySession(action.title);
      } else if (action.type === "link") {
        const linked = await linkCodexThread(action.threadId);
        if (!linked.session_id) throw new Error("Codex no devolvió una sesión.");
        await loadState(linked.session_id);
      } else {
        const id = selectedSessionId || await createOverlaySession();
        const result = await openCodexSession(id);
        if (!result.thread_id) flashNotice("Borrador abierto en Codex. Usa Vincular chat para traerlo al overlay.");
      }
    } catch (err) {
      setChatError(err instanceof Error ? err.message : "No se pudo abrir el chat.");
    } finally {
      actionPending.current = false;
      setIsStartingChat(false);
    }
  };

  const handleOpacityChange = useCallback((nextOpacity: number) => {
    const clamped = Math.max(0.35, Math.min(1, nextOpacity));
    isDraggingOpacityRef.current = true;
    // Update slider thumb immediately (zero lag!)
    setPrefs((prev) => ({ ...prev, opacity: clamped }));
    const bridge = getBridge();
    if (bridge?.set_opacity) {
      bridge.set_opacity(clamped).catch(() => {});
    }
    if (opacitySaveTimerRef.current) {
      window.clearTimeout(opacitySaveTimerRef.current);
    }
    opacitySaveTimerRef.current = window.setTimeout(() => {
      isDraggingOpacityRef.current = false;
      updateOverlayConfig({ opacity: clamped }).catch(() => {});
    }, 180);
  }, []);

  const updatePref = useCallback(
    async (patch: Partial<OverlayPreferences> & { client_txt_path?: string }) => {
      // Optimistic synchronous state update so checkboxes/toggles respond instantly
      setPrefs((prev) => ({
        ...prev,
        ...(patch.auto_compare_clipboard !== undefined
          ? { auto_compare_clipboard: patch.auto_compare_clipboard }
          : {}),
        ...(patch.auto_hide_outside_poe2 !== undefined
          ? { auto_hide_outside_poe2: patch.auto_hide_outside_poe2 }
          : {}),
        ...(patch.opacity !== undefined ? { opacity: patch.opacity } : {}),
        ...(patch.click_through !== undefined
          ? { click_through: patch.click_through }
          : {}),
      }));
      const bridge = getBridge();
      if (patch.opacity !== undefined && bridge?.set_opacity) {
        bridge.set_opacity(patch.opacity).catch(() => {});
      }
      if (patch.click_through !== undefined && bridge?.set_click_through) {
        bridge.set_click_through(patch.click_through).catch(() => {});
      }
      if (patch.auto_compare_clipboard !== undefined && bridge?.set_auto_compare) {
        bridge.set_auto_compare(patch.auto_compare_clipboard).catch(() => {});
      }
      if (patch.auto_hide_outside_poe2 !== undefined && bridge?.set_auto_hide) {
        bridge.set_auto_hide(patch.auto_hide_outside_poe2).catch(() => {});
      }
      try {
        const res = await updateOverlayConfig(patch);
        setPrefs(res.preferences);
        setClientLog(res.client_log);
        if (patch.client_txt_path !== undefined) {
          flashNotice(
            res.client_log.found ? "Client.txt connected!" : "Client.txt not found at that path."
          );
        }
      } catch (err) {
        // e.g. a log path that is not an existing Client.txt (HTTP 400 with the reason)
        flashNotice(
          patch.client_txt_path !== undefined && err instanceof Error
            ? err.message
            : "Could not save overlay preference."
        );
      }
    },
    [flashNotice]
  );

  const loadedBuildForChat: Record<string, unknown> | null = useMemo(() => {
    if (!state?.build) return null;
    const buildPayload: MobalyticsBuild = {
      url: state.build.url,
      title: state.build.title,
      author: "",
      tags: [],
      guide_notes: state.build.guide_notes || "",
      pob_stats: state.build.pob_stats,
      pob_config: state.build.pob_config,
      variants: [
        {
          id: "active",
          title: state.build.title,
          items: state.build.items,
          swap_items: state.build.swap_items,
          skills: state.build.skills,
          passives: {
            total_selected: state.build.keystones.length + state.build.notables.length,
            selected_ids: [],
            keystones: state.build.keystones,
            notables: state.build.notables,
          },
        },
      ],
    };
    return buildPayload as unknown as Record<string, unknown>;
  }, [state?.build]);

  const sendOverlayPrompt = useCallback(
    async (
      promptText: string,
      includeComparedItem = attachCompared,
      chatMode: ModelMode = theorycraft ? "deep" : "auto"
    ) => {
      const trimmed = promptText.trim();
      if (!trimmed || sessionLocked || actionPending.current || abortRef.current
        || selectedSessionId !== selectedSessionIdRef.current) return;

      const attachedElements: AttachedBuildElement[] = [];
      if (includeComparedItem && comparison && (comparison.session_id || "") === selectedSessionId) {
        attachedElements.push(comparisonElement(comparison));
      }

      setChatError("");
      setIsStreaming(true);
      const controller = new AbortController();
      abortRef.current = controller;
      let id = selectedSessionId;
      const turnId = crypto.randomUUID();
      const userId = `u-${turnId}`;
      const assistantId = `a-${turnId}`;
      let receivedToken = false;
      const restoreDraft = () => {
        setQueueLabel("");
        const removeQuestion = !receivedToken;
        setMessages((prev) => prev.filter((m) =>
          m.id !== assistantId && !(removeQuestion && m.id === userId)
        ));
        if (chatMode !== "fast") {
          setDrafts((prev) => prev[id] ? prev : { ...prev, [id]: promptText });
        }
      };
      try {
        // Even a first one-click item question needs a persistent session. Read the
        // current thread before sending: it may have changed since the last poll.
        if (!id) id = await createOverlaySession();
        const { messages: saved, ...info } = await getCodexSession(id, controller.signal);
        if (controller.signal.aborted || selectedSessionIdRef.current !== id) return;
        setCodex(info);
        setHistoryError("");
        if (info.busy) {
          setMessages(saved);
          setChatError("Espera a que Codex termine y vuelve a enviar tu pregunta.");
          return;
        }
        turnIdRef.current = turnId;
        const user = { id: userId, role: "user" as const, content: trimmed };
        followChat();
        setMessages([...saved, user, { id: assistantId, role: "assistant", content: "", isStreaming: true }]);
        if (chatMode !== "fast") {
          setDrafts((prev) => prev[id] === promptText ? { ...prev, [id]: "" } : prev);
        }
        await streamChat(
          [...saved.slice(-1999), user].map(({ role, content }) => ({ role, content })),
          chatMode,
          "wiki_only",
          (ev) => {
            if (controller.signal.aborted || selectedSessionIdRef.current !== id) return;
            if (ev.type === "session_updated" && ev.session.id === id) {
              setState((prev) => prev?.active_session?.id === id ? {
                ...prev,
                active_session: ev.session,
                sessions: prev.sessions.map((session) => session.id === id ? ev.session : session),
              } : prev);
            } else if (ev.type === "status" && ev.tool === "codex_queue" && !receivedToken) {
              setQueueLabel(ev.label);
            } else if (ev.type === "token") {
              if (!receivedToken) setQueueLabel("");
              receivedToken = true;
              setMessages((prev) =>
                prev.map((m) =>
                  m.id === assistantId ? { ...m, content: m.content + ev.text } : m
                )
              );
            } else if (ev.type === "error") {
              setChatError(ev.message);
              restoreDraft();
            } else if (ev.type === "done") {
              setQueueLabel("");
              setMessages((prev) =>
                prev.map((m) =>
                  m.id === assistantId ? { ...m, isStreaming: false } : m
                )
              );
            }
          },
          controller.signal,
          id,
          attachedElements.length > 0 ? attachedElements : undefined,
          loadedBuildForChat,
          undefined,
          turnId
        );
      } catch (err) {
        if ((err as Error)?.name !== "AbortError") {
          setChatError(err instanceof Error ? err.message : "No se pudo enviar la pregunta.");
          restoreDraft();
        }
      } finally {
        setQueueLabel("");
        setMessages((prev) => prev.filter((m) => !m.isStreaming));
        setIsStreaming(false);
        turnIdRef.current = null;
        abortRef.current = null;
      }
    },
    [
      attachCompared,
      comparison,
      createOverlaySession,
      followChat,
      sessionLocked,
      loadedBuildForChat,
      selectedSessionId,
      theorycraft,
    ]
  );

  const askAIAboutComparedItem = useCallback(() => {
    if (!comparison) return;
    setDrawerTab("chat");
    setMode("drawer");
    sendOverlayPrompt(askAboutComparison(comparison).prompt, true, "fast");
  }, [comparison, sendOverlayPrompt, setMode]);

  const snapshotLevel = state?.active_session?.id === selectedSessionId
    ? Number((state?.actual_character ?? state?.build)?.level) || null
    : null;
  const pobOff = state?.build?.pob_stats?.offence;
  const pobDef = state?.build?.pob_stats?.defence;
  const pobRes = state?.build?.pob_stats?.resistances;

  const renderResBadge = (label: string, val: number | null | undefined, color: string) => {
    if (val === null || val === undefined) return null;
    const low = label !== "Ch" && val < 75;
    return (
      <span
        className={`inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 font-mono text-[11px] font-semibold ${
          low
            ? "border border-rose-500/50 bg-rose-500/20 text-rose-200"
            : "border border-[#2e1b1d] bg-[#140b0c] " + color
        }`}
        title={`${label} Resistance: ${val}%`}
      >
        <span className="opacity-70">{label}</span>
        <span>{val}%</span>
      </span>
    );
  };

  // Items equipped from the overlay or the chat since the last PoB2 import, with the undo control
  const renderLocalChanges = () => {
    if (localChanges.length === 0) return null;
    const summary = localChanges
      .map((c) => `${c.slot_label}: ${c.item}${c.replaced ? ` (was ${c.replaced})` : ""}`)
      .join("\n");
    return (
      <div className="border-b border-[#4a3720] bg-[#17100a] px-3 py-1.5 text-[11px]" data-local-changes={localChanges.length}>
        <div className="flex items-center justify-between gap-2">
          <button
            type="button"
            onClick={() => setShowLocalChanges((v) => !v)}
            title={summary}
            className="shrink-0 rounded border border-amber-500/45 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10.5px] font-semibold text-amber-200 transition hover:border-amber-400"
          >
            Local changes ({localChanges.length})
          </button>
          <span className="min-w-0 flex-1 truncate text-[10.5px] text-[#a08a7f]">
            Equipped here, not saved in PoB2
          </span>
          <button
            type="button"
            disabled={isUndoingLocal}
            onClick={handleUndoLocalChanges}
            title="Discard all local changes and restore the build as imported from PoB2"
            className="inline-flex shrink-0 items-center gap-1 rounded border border-[#543427] bg-[#1a0e10] px-1.5 py-0.5 text-[10.5px] font-medium text-[#dfba78] transition hover:border-[#dfba78] disabled:opacity-50"
          >
            {isUndoingLocal ? <Loader2 className="h-3 w-3 animate-spin" /> : <Undo2 className="h-3 w-3" />}
            Undo all
          </button>
        </div>
        {showLocalChanges && (
          <ul className="mt-1.5 space-y-0.5 text-[10.5px] text-[#d6c9bf]">
            {localChanges.map((c, i) => (
              <li key={`${c.slot}-${c.at}-${i}`} className="leading-snug">
                <span className="text-[#c9a86a]">{c.slot_label}:</span> {c.item}
                {c.replaced ? <span className="text-[#8f7c77]"> (was {c.replaced})</span> : null}
              </li>
            ))}
          </ul>
        )}
        {localChangesError && <div className="mt-1 text-[10.5px] text-rose-300">{localChangesError}</div>}
      </div>
    );
  };

  // =========================================================================
  // RENDER MODE 1: ULTRA-COMPACT MINI FLOATING HUD PILL (340 x 38)
  // =========================================================================
  if (mode === "mini") {
    return (
      <div
        className={`flex h-screen w-screen items-center justify-between gap-1.5 overflow-hidden border px-2 select-none ${
          prefs.click_through
            ? "border-[#dfba78]/35 bg-[#0b0607]/85"
            : "border-[#543427] bg-[#0b0607]/95"
        }`}
      >
        {/* Draggable handle + Zone / DPS */}
        <div className="pywebview-drag-region flex min-w-0 flex-1 cursor-grab items-center gap-1.5 active:cursor-grabbing">
          <GripVertical className="h-3 w-3 shrink-0 text-[#8a7066]" />
          {clientLog?.zone ? (
            <span className="flex min-w-0 items-center gap-1 truncate text-[11px] font-medium text-[#f2e8dc]">
              <MapPin className="h-2.5 w-2.5 shrink-0 text-[#dfba78]" />
              <span className="truncate">{clientLog.zone}</span>
              {clientLog.area_level ? (
                <span className="shrink-0 font-mono text-[10px] text-[#dfba78]">
                  L{clientLog.area_level}
                </span>
              ) : null}
            </span>
          ) : (
            <span className="truncate font-serif text-[11px] font-semibold tracking-wide text-[#dfba78]">
              PoA HUD
            </span>
          )}
          {pobOff?.dps ? (
            <span className="shrink-0 font-mono text-[10.5px] font-semibold text-[#f3cf88]">
              · {fmtCompact(pobOff.dps)}
            </span>
          ) : null}
        </div>

        {/* Compact Controls */}
        <div className="flex shrink-0 items-center gap-1">
          {prefs.click_through ? (
            <span
              className="flex items-center gap-1 rounded border border-[#dfba78]/35 bg-[#1b110d] px-1.5 py-0.5 font-mono text-[10px] text-[#dfba78]"
              title={`Click-through locked (press ${drawerKey} to open drawer & unlock)`}
            >
              <Lock className="h-2.5 w-2.5" />
              {drawerKey}
            </span>
          ) : (
            <>
              <button
                type="button"
                onClick={handleClipboardButton}
                title="Compare clipboard item"
                className="flex items-center gap-1 rounded border border-[#3a2224] bg-[#160c0d] px-1.5 py-0.5 text-[10.5px] font-medium text-[#dfba78] transition hover:border-[#dfba78]/70 hover:bg-[#221214]"
              >
                <Swords className="h-2.5 w-2.5" />
              </button>
              <button
                type="button"
                onClick={() => setMode("drawer")}
                title={`Open Overlay Drawer (${drawerKey})`}
                className="flex items-center gap-1 rounded border border-[#a83234] bg-[#8e2527] px-1.5 py-0.5 text-[10.5px] font-semibold text-[#fff7ef] transition hover:bg-[#a92e30]"
              >
                <PanelRightOpen className="h-2.5 w-2.5" />
                <span className="font-mono text-[10px]">{drawerKey}</span>
              </button>
              <button
                type="button"
                onClick={() => updatePref({ click_through: true })}
                title={`Lock Click-Through (press ${drawerKey} to unlock)`}
                className="rounded p-0.5 text-[#998680] hover:text-[#dfba78]"
              >
                <Unlock className="h-3 w-3" />
              </button>
              {isNative && (
                <button
                  type="button"
                  onClick={() => getBridge()?.close_overlay?.()}
                  title="Salir del overlay y apagar las marcas"
                  className="rounded p-0.5 text-[#998680] hover:text-rose-300"
                >
                  <Power className="h-3 w-3" />
                </button>
              )}
            </>
          )}
        </div>
      </div>
    );
  }

  // =========================================================================
  // SHARED COMPARISON CARD COMPONENT (used in both Compare Popup & Drawer)
  // =========================================================================
  const renderComparisonCard = () => {
    if (!comparison) {
      return (
        <div className="rounded-lg border border-dashed border-[#3b2224] bg-[#100809]/80 p-4 text-center">
          <Swords className="mx-auto mb-2 h-6 w-6 text-[#dfba78]/70" />
          <p className="text-xs font-semibold text-[#efe6da]">
            Hover any item in PoE 2 and press <kbd className="rounded border border-[#4c2d23] bg-[#1a0f10] px-1.5 py-0.5 font-mono text-[11px] text-[#dfba78]">Ctrl+C</kbd>
          </p>
          <p className="mt-1 text-[11px] text-[#a69590]">
            Compara el DPS, las defensas y las resistencias con el equipo de tu build de PoB2.
          </p>
          <button
            type="button"
            onClick={handleClipboardButton}
            className="mt-3 inline-flex items-center gap-1.5 rounded-md border border-[#5c392a] bg-[#1b0f11] px-3 py-1.5 text-xs font-medium text-[#dfba78] hover:border-[#dfba78]"
          >
            <Clipboard className="h-3.5 w-3.5" />
            Read Clipboard Now
          </button>
        </div>
      );
    }

    return (
      <ComparisonCard
        comparison={comparison}
        pendingTimedOut={pendingTimedOut}
        isEquipping={isEquipping}
        equipError={equipError}
        onSelectSlot={(slot) => handleManualCompare(comparisonRaw, slot)}
        onClear={handleClearComparison}
        onEquip={handleEquipped}
        onAskAI={askAIAboutComparedItem}
        askAIDisabled={sessionLocked}
      />
    );
  };

  // =========================================================================
  // RENDER MODE 2: INSTANT ITEM COMPARE POPUP
  // =========================================================================
  if (mode === "compare") {
    return (
      <div className="flex h-screen w-screen flex-col overflow-hidden rounded-xl border border-[#5c392a] bg-[#0b0607]/95 text-[#efe6da] shadow-2xl backdrop-blur-md">
        <div className="flex items-center justify-between border-b border-[#2e1a1c] bg-[#12090a] px-3 py-2">
          <div className="pywebview-drag-region flex min-w-0 flex-1 cursor-grab items-center gap-1.5 active:cursor-grabbing">
            <GripVertical className="h-3.5 w-3.5 shrink-0 text-[#7d6862]" />
            <Swords className="h-3.5 w-3.5 shrink-0 text-[#dfba78]" />
            <span className="truncate font-serif text-xs font-semibold tracking-wide text-[#dfba78]">
              Live Item Compare
            </span>
          </div>
          <div className="flex items-center gap-1">
            <button
              type="button"
              onClick={() => {
                setDrawerTab("compare");
                setMode("drawer");
              }}
              title='Expand to full overlay drawer (")'
              className="rounded border border-[#3a2224] bg-[#180d0e] px-2 py-0.5 text-[10.5px] font-medium text-[#d6c9bf] hover:border-[#dfba78] hover:text-[#dfba78]"
            >
              Drawer
            </button>
            <button
              type="button"
              onClick={() => setMode("mini")}
              title="Minimize to Mini HUD (Esc)"
              className="rounded p-1 text-[#9a8680] hover:bg-[#1e1012] hover:text-[#efe6da]"
            >
              <Minus className="h-3.5 w-3.5" />
            </button>
            {isNative && (
              <button
                type="button"
                onClick={() => setMode("mini")}
                title="Cerrar comparación y conservar las marcas"
                className="rounded p-1 text-[#9a8680] hover:bg-rose-500/20 hover:text-rose-300"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            )}
          </div>
        </div>

        {renderLocalChanges()}
        <div className="flex-1 overflow-y-auto p-3">{renderComparisonCard()}</div>

        <div className="flex items-center justify-between border-t border-[#241416] bg-[#0e0708] px-3 py-1.5 font-mono text-[10px] text-[#7f6d68]">
          <span>Esc: Mini HUD · {drawerKey}: Drawer · Ctrl+C: Auto-Compare</span>
          <span>PoE 2</span>
        </div>
      </div>
    );
  }

  // =========================================================================
  // RENDER MODE 3: FULL OVERLAY DRAWER (Alt+A)
  // =========================================================================
  return (
    <div
      className={`flex flex-col overflow-hidden bg-[#0b0607]/95 text-[#efe6da] backdrop-blur-md ${
        isNative
          ? "h-screen w-screen rounded-xl border border-[#5c392a] shadow-2xl"
          : "mx-auto my-4 h-[min(760px,calc(100vh-32px))] w-[min(490px,calc(100vw-24px))] rounded-xl border border-[#5c392a] shadow-2xl"
      }`}
    >
      {/* Header */}
      <div className="flex items-center justify-between gap-2 border-b border-[#2e1a1c] bg-[#12090a] px-3 py-2">
        <div className="pywebview-drag-region flex min-w-0 flex-1 cursor-grab items-center gap-2 active:cursor-grabbing">
          <GripVertical className="h-3.5 w-3.5 shrink-0 text-[#7d6862]" />
          <span className="truncate font-serif text-xs font-semibold tracking-wide text-[#dfba78]">
            Path of Assistant Overlay
          </span>
          {clientLog?.zone && (
            <span className="flex min-w-0 items-center gap-1 truncate rounded border border-[#321e20] bg-[#190e10] px-1.5 py-0.5 text-[10.5px] text-[#d6c9bf]">
              <MapPin className="h-2.5 w-2.5 shrink-0 text-[#dfba78]" />
              <span className="truncate">{clientLog.zone}</span>
              {clientLog.area_level ? (
                <span className="font-mono text-[#dfba78]">L{clientLog.area_level}</span>
              ) : null}
            </span>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-1">
          <button
            type="button"
            onClick={() => setMode("mini")}
            title='Minimize to Mini HUD (Esc / ")'
            className="rounded p-1 text-[#9a8680] hover:bg-[#1e1012] hover:text-[#efe6da]"
          >
            <Minus className="h-3.5 w-3.5" />
          </button>
          {isNative && (
            <button
              type="button"
              onClick={() => setMode("mini")}
              title="Cerrar panel y conservar las marcas"
              className="rounded p-1 text-[#9a8680] hover:bg-rose-500/20 hover:text-rose-300"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>
      </div>

      {/* PoB2 snapshot stats */}
      <div className="flex flex-wrap items-center justify-between gap-1.5 border-b border-[#241416] bg-[#0f0809] px-3 py-1.5">
        <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
          {pobOff?.dps ? (
            <span className="font-semibold text-[#f3cf88]">
              DPS {fmtCompact(pobOff.dps)}
            </span>
          ) : (
            <span className="text-[#bca79b]">{state?.build ? "DPS sin calcular" : "Sin build de PoB2"}</span>
          )}
          {pobDef?.life ? (
            <span className="text-[#ef8a8a]">Life {fmtCompact(pobDef.life)}</span>
          ) : null}
          {pobDef?.energy_shield ? (
            <span className="text-[#8fc7f8]">ES {fmtCompact(pobDef.energy_shield)}</span>
          ) : null}
          {pobDef?.ehp ? (
            <span className="text-[#d6c9bf]">EHP {fmtCompact(pobDef.ehp)}</span>
          ) : null}
        </div>
        <div className="flex items-center gap-1">
          {renderResBadge("F", pobRes?.fire, "text-[#f28c6b]")}
          {renderResBadge("C", pobRes?.cold, "text-[#7cc7f7]")}
          {renderResBadge("L", pobRes?.lightning, "text-[#f5db73]")}
          {renderResBadge("Ch", pobRes?.chaos, "text-[#d8b4fe]")}
        </div>
      </div>

      {renderLocalChanges()}

      {/* Navigation Tabs */}
      <div className="grid shrink-0 grid-cols-4 border-b border-[#2a1719] bg-[#110809] text-[11px] font-medium min-[420px]:text-xs">
        {(
          [
            { id: "compare", label: "Comparar", icon: Swords },
            { id: "chat", label: "Quick AI", icon: MessageSquare },
            { id: "loot", label: "Botín", icon: Gem },
            { id: "build", label: "Build & HUD", icon: Shield },
          ] as const
        ).map((tab) => {
          const Icon = tab.icon;
          const active = drawerTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              aria-label={tab.label}
              aria-pressed={active}
              onClick={() => setDrawerTab(tab.id)}
              className={`flex min-w-0 items-center justify-center gap-1.5 border-b-2 py-2 transition ${
                active
                  ? "border-[#dfba78] bg-[#190e10] text-[#dfba78]"
                  : "border-transparent text-[#9d8a84] hover:text-[#efe6da]"
              }`}
            >
              <Icon aria-hidden="true" className="hidden h-3.5 w-3.5 shrink-0 min-[420px]:block" />
              <span className="truncate">{tab.label}</span>
              {tab.id === "loot" && lootChanged && !active && (
                <span title="Filtro actualizado en disco" className="h-1.5 w-1.5 shrink-0 rounded-full bg-[#f3cf88]">
                  <span className="sr-only">Filtro actualizado en disco</span>
                </span>
              )}
            </button>
          );
        })}
      </div>

      {statusNotice && (
        <div className="flex items-center gap-1.5 border-b border-emerald-500/30 bg-emerald-500/10 px-3 py-1.5 text-[11px] text-emerald-200">
          <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
          <span>{statusNotice}</span>
        </div>
      )}

      {/* TAB 1: ITEM COMPARE */}
      {drawerTab === "compare" && (
        <div className="flex-1 space-y-3 overflow-y-auto p-3">
          {renderComparisonCard()}

          {compareError && (
            <div className="rounded-md border border-rose-500/40 bg-rose-500/10 px-2.5 py-1.5 text-xs text-rose-200">
              {compareError}
            </div>
          )}

          <div className="rounded-lg border border-[#2c191b] bg-[#100809] p-2.5">
            <div className="mb-1.5 flex items-center justify-between">
              <span className="text-[11px] font-semibold text-[#c5b4ad]">
                Manual Ctrl+C Item Paste
              </span>
              <div className="flex items-center gap-2">
                {manualPaste && (
                  <button
                    type="button"
                    onClick={() => setManualPaste("")}
                    className="text-[11px] text-[#9b8984] hover:text-rose-200"
                  >
                    Clear
                  </button>
                )}
                <button
                  type="button"
                  onClick={handleClipboardButton}
                  className="inline-flex items-center gap-1 text-[11px] text-[#dfba78] hover:underline"
                >
                  <Clipboard className="h-3 w-3" />
                  Read Clipboard
                </button>
              </div>
            </div>
            <textarea
              value={manualPaste}
              onChange={(e) => setManualPaste(e.target.value)}
              onPaste={(e) => {
                const pasted = e.clipboardData.getData("text");
                if (pasted.includes("--------")) {
                  window.setTimeout(() => handleManualCompare(pasted), 20);
                }
              }}
              placeholder="Paste PoE 2 Ctrl+C item text here..."
              className="h-20 w-full resize-none rounded border border-[#351f21] bg-[#080405] p-2 font-mono text-[11px] text-[#e6dfd7] placeholder:text-[#6d5c57] focus:border-[#dfba78] focus:outline-none"
            />
            <button
              type="button"
              disabled={isComparing || !manualPaste.trim()}
              onClick={() => handleManualCompare(manualPaste)}
              className="mt-1.5 flex w-full items-center justify-center gap-1.5 rounded border border-[#4c2d23] bg-[#1a0e10] py-1.5 text-xs font-medium text-[#dfba78] transition hover:border-[#dfba78] disabled:opacity-50"
            >
              {isComparing ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Swords className="h-3.5 w-3.5" />
              )}
              Compare Against Equipped Gear
            </button>
          </div>
        </div>
      )}

      {/* TAB 2: QUICK AI CHAT */}
      {drawerTab === "chat" && (
        <div className="flex min-h-0 flex-1 flex-col">
          <OverlayChatControls
            key={selectedSessionId}
            sessions={state?.sessions || []}
            sessionId={selectedSessionId}
            codex={codex}
            disabled={sessionLocked}
            theorycraft={theorycraft}
            onTheorycraftChange={setTheorycraft}
            onAction={handleChatAction}
          />
          <OverlayPoB2Sync
            key={`sync-${selectedSessionId}`}
            sessionId={selectedSessionId}
            revision={syncRevision}
            disabled={sessionLocked}
            clientLog={clientLog}
            snapshotLevel={snapshotLevel}
            onShowSettings={() => setDrawerTab("build")}
          />
          {(historyError || chatError) && (
            <div role="alert" className="flex max-h-20 items-start gap-2 overflow-auto bg-rose-500/10 px-3 py-1.5 text-[11px] text-rose-200">
              <span className="min-w-0 flex-1 break-words">{historyError || chatError}</span>
              {!state ? (
                <button type="button" onClick={() => { setChatError(""); void loadState(); }}>Reintentar</button>
              ) : !historyError && (
                <button type="button" aria-label="Cerrar aviso" onClick={() => setChatError("")}>
                  <X className="h-3.5 w-3.5" />
                </button>
              )}
            </div>
          )}
          <div ref={chatScrollRef} className="flex-1 space-y-2.5 overflow-y-auto p-3">
            {!codex && !historyError && !chatError ? (
              <p className="text-xs text-[#b9a59e]" role="status">Cargando chat…</p>
            ) : messages.length === 0 ? (
              <div className="space-y-2.5 pt-2">
                <p className="text-xs text-[#a69590]">
                  {state?.build
                    ? "Pregunta por tu build o adjunta un objeto con Ctrl+C."
                    : "Pregunta por una idea o usa Refresh PoB2 en Build & HUD para añadir tu build."}
                </p>
                <div className="grid gap-1.5">
                  {[
                    "What is my highest-impact gear upgrade right now?",
                    "How should I cap my missing resistances without losing DPS?",
                    "Which support gem swap gives the biggest damage boost?",
                  ].map((q) => (
                    <button
                      key={q}
                      type="button"
                      disabled={chatLocked}
                      onClick={() => sendOverlayPrompt(q, false, "fast")}
                      className="rounded-md border border-[#331e20] bg-[#130a0b] px-2.5 py-2 text-left text-xs text-[#dfd3c8] transition hover:border-[#dfba78]/60 hover:bg-[#1a0e10]"
                    >
                      {q}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              messages.map((m) => (
                <div
                  key={m.id}
                  className={`rounded-lg border px-3 py-2 text-xs ${
                    m.role === "user"
                      ? "ml-6 border-[#5c362a] bg-[#1d0f11] text-[#f5ece2]"
                      : "mr-2 border-[#2a1719] bg-[#110809] text-[#e6dfd7]"
                  }`}
                >
                  {m.role === "assistant" ? (
                    m.error ? (
                      <span className="text-rose-300">{m.error}</span>
                    ) : m.content ? (
                      <div className="prose prose-invert max-w-none text-xs leading-relaxed">
                        <MarkdownRenderer content={m.content} />
                      </div>
                    ) : (
                      <span className="inline-flex items-center gap-1.5 text-[#a69590]">
                        <Loader2 className="h-3 w-3 animate-spin text-[#dfba78]" />
                        {m.isStreaming && queueLabel ? queueLabel : "Pensando…"}
                      </span>
                    )
                  ) : (
                    <span>{m.content}</span>
                  )}
                </div>
              ))
            )}
          </div>

          <div className="border-t border-[#2a1719] bg-[#100809] p-2.5">
            {comparison && (
              <label className="mb-1.5 flex cursor-pointer items-center gap-1.5 text-[11px] text-[#b9a59e]">
                <input
                  type="checkbox"
                  checked={attachCompared}
                  onChange={(e) => setAttachCompared(e.target.checked)}
                  className="accent-[#dfba78]"
                />
                <span className="truncate">
                  Attach compared item:{" "}
                  <strong className="text-[#dfba78]">
                    {comparison.candidate.name || comparison.candidate.base_type}
                  </strong>
                </span>
              </label>
            )}
            <OverlayVoice
              key={selectedSessionId}
              draft={chatInput}
              setDraft={setChatInput}
              send={sendOverlayPrompt}
              busy={chatLocked}
              latest={messages[messages.length - 1]}
            />
            <form
              onSubmit={(e) => {
                e.preventDefault();
                if (!chatLocked) void sendOverlayPrompt(chatInput);
              }}
              className="flex items-center gap-1.5"
            >
              <input
                type="text"
                value={chatInput}
                onChange={(e) => setChatInput(e.target.value)}
                placeholder="Pregunta por tu build, equipo o pasivas…"
                className="min-w-0 flex-1 rounded-md border border-[#3a2224] bg-[#080405] px-2.5 py-2 text-xs text-[#efe6da] placeholder:text-[#705e59] focus:border-[#dfba78] focus:outline-none"
              />
              {isStreaming ? (
                <button
                  type="button"
                  onClick={() => {
                    if (turnIdRef.current) void stopChatTurn(turnIdRef.current);
                    abortRef.current?.abort();
                  }}
                  className="rounded-md border border-rose-500/50 bg-rose-600/20 p-2 text-rose-200 hover:bg-rose-600/30"
                  title="Stop generation"
                >
                  <Square className="h-3.5 w-3.5" />
                </button>
              ) : (
                <button
                  type="submit"
                  disabled={chatLocked || !chatInput.trim()}
                  className="rounded-md border border-[#c94648] bg-[#9e2a2b] p-2 text-[#fff8f0] hover:bg-[#b83335] disabled:opacity-45"
                  title="Send"
                >
                  <Send className="h-3.5 w-3.5" />
                </button>
              )}
            </form>
          </div>
        </div>
      )}

      {drawerTab === "loot" && (
        <OverlayLootFilter
          key={selectedSessionId}
          sessionId={selectedSessionId}
          sessionTitle={state?.active_session?.title}
          changed={lootChanged}
          disabled={sessionLocked}
          onShowSettings={() => setDrawerTab("build")}
        />
      )}

      {/* TAB 4: BUILD, CLIENT.TXT LOG & OVERLAY HUD SETTINGS */}
      {drawerTab === "build" && (
        <div className="flex-1 space-y-3 overflow-y-auto p-3 text-xs">
          {/* Active Build Session + 1-click PoB2 Sync */}
          <div className="rounded-lg border border-[#382123] bg-[#110809] p-3">
            <div className="mb-2 flex items-center justify-between gap-2">
              <span className="font-serif text-xs font-semibold text-[#dfba78]">
                Sesión activa
              </span>
              <button
                type="button"
                disabled={sessionLocked}
                onClick={handleRefreshPoB}
                title="Cargar la última build guardada como XML en PoB2"
                className="inline-flex items-center gap-1 rounded border border-[#543427] bg-[#1a0e10] px-2 py-1 text-[11px] font-medium text-[#dfba78] hover:border-[#dfba78] disabled:opacity-50"
              >
                <RefreshCw className={`h-3 w-3 ${isRefreshingPoB ? "animate-spin" : ""}`} />
                Refresh PoB2
              </button>
            </div>

            {confirmRefreshPoB && (
              <div className="mb-2 rounded border border-amber-500/40 bg-amber-500/10 p-2 text-[11px] leading-snug text-amber-200">
                This loads the build last saved in PoB2. If it is this character, it replaces{" "}
                {localChanges.length} local change{localChanges.length === 1 ? "" : "s"}. Another character
                opens in its own chat.
                <div className="mt-1.5 flex gap-1.5">
                  <button
                    type="button"
                    onClick={runRefreshPoB}
                    disabled={sessionLocked}
                    className="rounded border border-amber-500/50 bg-amber-500/20 px-2 py-0.5 font-medium text-amber-100 hover:bg-amber-500/30"
                  >
                    Refresh
                  </button>
                  <button
                    type="button"
                    onClick={() => setConfirmRefreshPoB(false)}
                    className="rounded border border-[#3a2224] bg-[#140a0b] px-2 py-0.5 text-[#d6c9bf] hover:text-[#efe6da]"
                  >
                    Cancel
                  </button>
                </div>
              </div>
            )}

            {state?.sessions && state.sessions.length > 0 ? (
              <select
                value={selectedSessionId}
                aria-label="Sesión activa"
                disabled={sessionLocked}
                onChange={(e) => handleChatAction({ type: "select", id: e.target.value })}
                className="w-full rounded border border-[#362022] bg-[#090506] px-2 py-1.5 text-xs text-[#efe6da] focus:border-[#dfba78] focus:outline-none"
              >
                {state.sessions.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.title}{s.has_build && s.title !== s.env_title ? ` · ${s.env_title}` : ""}
                  </option>
                ))}
              </select>
            ) : (
              <p className="text-[11px] text-[#9b8984]">
                Crea una sesión en Quick AI para vincular un personaje o pulsa <strong>Refresh PoB2</strong> para cargar el último XML guardado.
              </p>
            )}

            <button
              type="button"
              onClick={() => {
                const bridge = getBridge();
                if (bridge?.open_full_workspace) void bridge.open_full_workspace();
                else window.open("/", "_blank", "noopener,noreferrer");
              }}
              className="mt-2 inline-flex items-center gap-1 text-[11px] text-[#dfba78] hover:underline"
            >
              <ExternalLink className="h-3 w-3" /> Abrir app completa
            </button>
            {state?.build?.keystones && state.build.keystones.length > 0 && (
              <div className="mt-2.5 flex flex-wrap gap-1">
                {state.build.keystones.map((k) => (
                  <span
                    key={k.name}
                    className="rounded border border-[#5c3d24] bg-[#1c130d] px-1.5 py-0.5 text-[10.5px] text-[#ecc681]"
                  >
                    {k.name}
                  </span>
                ))}
              </div>
            )}
          </div>

          <OverlayPoB2Sync
            key={`sync-${selectedSessionId}`}
            sessionId={selectedSessionId}
            revision={syncRevision}
            disabled={sessionLocked}
            clientLog={clientLog}
            snapshotLevel={snapshotLevel}
          />
          {isNative && (
            <section className="space-y-2.5 rounded-lg border border-[#503428] bg-[#110809] p-3 text-[11px] text-[#d6c9bf]">
              <label className="flex items-center justify-between font-serif text-xs font-semibold text-[#dfba78]">
                Marcas de mochila y alijo
                <input type="checkbox" className="accent-[#dfba78]" checked={marksEnabled} disabled={marksBusy}
                  aria-describedby="inventory-marks-hint"
                  onChange={(e) => {
                    const bridge = getBridge();
                    if (!bridge?.inventory_marks) return;
                    setMarksBusy(true);
                    bridge.inventory_marks(e.target.checked ? "enable" : "disable")
                      .then(setMarksEnabled).catch(() => flashNotice("No se pudo cambiar la capa."))
                      .finally(() => setMarksBusy(false));
                  }} />
              </label>
              <p id="inventory-marks-hint" className="rounded border border-amber-500/25 bg-amber-500/5 px-2 py-1.5 leading-snug text-amber-200">
                Mientras se muestran las marcas, el overlay lee periódicamente píxeles del juego para reconocer los paneles y las casillas vacías. Esto puede incumplir las normas de GGG.
              </p>
              {state?.inventory ? (
                <OverlayInventoryProfile
                  profile={state.inventory}
                  buildLevel={state.build?.level}
                  sync={state.character_sync}
                  disabled={sessionLocked}
                  saving={savingInventory}
                  error={inventoryError}
                  refreshing={profileBusy}
                  notice={profileNotice}
                  onRefresh={() => void refreshProfile(selectedSessionId)}
                  onChange={saveInventory}
                />
              ) : <p>Vincula tu personaje o carga una build de PoB2 para detectar el perfil de inventario.</p>}
              <p>{!marksEnabled
                ? "Las marcas están desactivadas."
                : prefs.auto_compare_clipboard
                ? "Ctrl+C marca una casilla de tu mochila o del alijo normal (1–4). Pasa el ratón sobre la marca para ver el motivo y el precio."
                : "Activa Auto-Compare para marcar objetos con Ctrl+C."}</p>
              <div className="grid grid-cols-2 gap-1.5">
                {[
                  ["…", "Calculando", "#71edff"], ["?", "Revisar", "#ffb5ce"],
                  ["C", "Craftear", "#ff883d"],
                  ["G", "Guardar", "#4de596"], ["P", "Comercio", "#ce96ff"],
                  ...(!state?.inventory?.decisive ? [["M", "Mantén el actual", "#b8c2ff"]] : []),
                  ["D", "Desencantar", "#ffce49"], ["R", "Reciclar", "#57bcff"], ["V", "Vender al PNJ", "#ff7068"],
                ].map(([code, label, color]) => (
                  <span key={code} className="flex items-center gap-1">
                    <b className="w-4 rounded-sm text-center text-black" style={{ backgroundColor: color }}>{code}</b>
                    {label}
                  </span>
                ))}
              </div>
              <p className="text-[#bca79b]">C indica una posible mejora con un modificador aleatorio. Vuelve a copiar tras cada intento. Ctrl+Mayús+M muestra u oculta, +Z borra una marca y +X limpia el panel bajo el cursor.</p>
              <div className="flex gap-2">
                <button type="button" className="rounded border border-[#604034] px-2 py-1 hover:text-white"
                  onClick={() => void getBridge()?.inventory_marks?.("toggle")}>Mostrar u ocultar</button>
                <button type="button" className="rounded border border-[#604034] px-2 py-1 hover:text-white"
                  onClick={() => void getBridge()?.inventory_marks?.("clear")}>Borrar todas las marcas</button>
              </div>
              <p className="text-[10.5px] text-[#bca79b]">Verde prioriza la mejora. Morado indica posible venta desde 5 ex, 5 caos o 0,1 div. Son precios pedidos. API de comercio no aprobada por GGG. Borra las marcas si mueves objetos.</p>
            </section>
          )}

          {/* Client.txt Live Tracker */}
          <div className="rounded-lg border border-[#382123] bg-[#110809] p-3">
            <div className="mb-1.5 flex items-center justify-between">
              <span className="flex items-center gap-1.5 font-serif text-xs font-semibold text-[#dfba78]">
                <MapPin className="h-3.5 w-3.5" />
                Live Client.txt Tracker
              </span>
              <span
                className={`rounded-full px-2 py-0.5 font-mono text-[10px] ${
                  clientLog?.found
                    ? "bg-emerald-500/15 text-emerald-300"
                    : "bg-zinc-700/30 text-zinc-400"
                }`}
              >
                {clientLog?.found ? "Connected" : "Not Found"}
              </span>
            </div>

            {clientLog?.zone ? (
              <div className="mb-2 space-y-1 text-[11.5px]">
                <div className="flex items-center justify-between">
                  <span className="text-[#9e8a84]">Current Zone</span>
                  <span className="font-medium text-[#efe6da]">
                    {clientLog.zone}
                    {clientLog.area_level ? ` (Area Lv ${clientLog.area_level})` : ""}
                  </span>
                </div>
                {clientLog.character_level && (
                  <div className="flex items-center justify-between">
                    <span className="text-[#9e8a84]">Character</span>
                    <span className="font-medium text-[#dfba78]">
                      {clientLog.character_name} · Lv {clientLog.character_level}
                    </span>
                  </div>
                )}
              </div>
            ) : (
              <p className="mb-2 text-[11px] text-[#9b8984]">
                Reads PoE 2&apos;s <code className="text-[#dfba78]">logs/Client.txt</code> in read-only mode to track your active zone &amp; level-ups.
              </p>
            )}

            <div className="flex gap-1.5">
              <input
                type="text"
                value={customLogPath}
                onChange={(e) => setCustomLogPath(e.target.value)}
                placeholder="C:\...\Path of Exile 2\logs\Client.txt"
                className="min-w-0 flex-1 rounded border border-[#321d1f] bg-[#080405] px-2 py-1 font-mono text-[10.5px] text-[#dcd1c7] placeholder:text-[#665651] focus:border-[#dfba78] focus:outline-none"
              />
              <button
                type="button"
                onClick={() => updatePref({ client_txt_path: customLogPath })}
                className="shrink-0 rounded border border-[#4c2d23] bg-[#1a0e10] px-2 py-1 text-[11px] font-medium text-[#dfba78] hover:border-[#dfba78]"
              >
                Set
              </button>
            </div>
          </div>

          {/* Overlay Behavior & Hotkeys */}
          <div className="space-y-2.5 rounded-lg border border-[#382123] bg-[#110809] p-3">
            <div className="font-serif text-xs font-semibold text-[#dfba78]">
              Overlay Controls
            </div>

            <label className="flex cursor-pointer items-center justify-between gap-2">
              <span className="text-[#d6c9bf]">Auto-Compare on PoE 2 Ctrl+C</span>
              <input
                type="checkbox"
                checked={prefs.auto_compare_clipboard}
                onChange={(e) => updatePref({ auto_compare_clipboard: e.target.checked })}
                className="accent-[#dfba78]"
              />
            </label>

            <label className="flex cursor-pointer items-center justify-between gap-2">
              <span className="text-[#d6c9bf]">Auto-Hide outside Path of Exile 2</span>
              <input
                type="checkbox"
                checked={prefs.auto_hide_outside_poe2}
                onChange={(e) => updatePref({ auto_hide_outside_poe2: e.target.checked })}
                className="accent-[#dfba78]"
              />
            </label>

            <div>
              <div className="mb-1 flex items-center justify-between text-[11px] text-[#b4a19b]">
                <span>Overlay Opacity</span>
                <span className="font-mono text-[#dfba78]">
                  {Math.round(prefs.opacity * 100)}%
                </span>
              </div>
              <input
                type="range"
                min={0.4}
                max={1}
                step={0.02}
                value={prefs.opacity}
                onChange={(e) => handleOpacityChange(parseFloat(e.target.value))}
                className="w-full cursor-pointer accent-[#dfba78]"
              />
            </div>

            {isNative && (
              <div className="flex items-center justify-between gap-2">
                <span className="text-[#d6c9bf]">Drawer key</span>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={isCapturingKey ? stopKeyCapture : startKeyCapture}
                    title="Click, then press the key you want (Ctrl/Alt/Shift combos work). Esc cancels."
                    className={`min-w-[84px] rounded border px-2 py-1 font-mono text-[11px] font-semibold transition ${
                      isCapturingKey
                        ? "animate-pulse border-[#dfba78] bg-[#2a1a12] text-[#fff7ef]"
                        : "border-[#4c2d23] bg-[#1a0e10] text-[#dfba78] hover:border-[#dfba78]"
                    }`}
                  >
                    {isCapturingKey ? "Press a key…" : drawerKey}
                  </button>
                  {drawerKey !== '"' && !isCapturingKey && (
                    <button
                      type="button"
                      onClick={resetDrawerKey}
                      title='Reset to the default " key'
                      className="rounded border border-[#382123] px-1.5 py-1 text-[10.5px] text-[#8f7a74] hover:border-[#dfba78] hover:text-[#dfba78]"
                    >
                      Reset
                    </button>
                  )}
                </div>
              </div>
            )}

            <div className="grid grid-cols-2 gap-1.5 pt-1 font-mono text-[10.5px] text-[#b29e98]">
              <div className="rounded border border-[#291719] bg-[#0b0607] px-2 py-1">
                <strong className="text-[#dfba78]">{drawerKey}</strong> Toggle Drawer
              </div>
              <div className="rounded border border-[#291719] bg-[#0b0607] px-2 py-1">
                <strong className="text-[#dfba78]">Ctrl+C</strong> Auto Compare
              </div>
              <div className="rounded border border-[#291719] bg-[#0b0607] px-2 py-1">
                <strong className="text-[#dfba78]">Esc</strong> Mini HUD
              </div>
              <div className="rounded border border-[#291719] bg-[#0b0607] px-2 py-1">
                <strong className="text-[#dfba78]">×</strong> Quit Overlay
              </div>
            </div>

            {isNative && (
              <div className="flex gap-1.5 pt-1">
                <button
                  type="button"
                  onClick={() => updatePref({ click_through: true })}
                  className="flex flex-1 items-center justify-center gap-1 rounded border border-[#4c2d23] bg-[#190e10] py-1.5 text-[11px] font-medium text-[#dfba78] hover:border-[#dfba78]"
                >
                  <Lock className="h-3 w-3" />
                  Lock Mini HUD
                </button>
                <button
                  type="button"
                  onClick={() => getBridge()?.close_overlay?.()}
                  className="flex items-center justify-center gap-1 rounded border border-rose-500/40 bg-rose-500/15 px-3 py-1.5 text-[11px] font-medium text-rose-200 hover:bg-rose-500/25"
                >
                  {prefs.auto_hide_outside_poe2 ? (
                    <EyeOff className="h-3 w-3" />
                  ) : (
                    <Eye className="h-3 w-3" />
                  )}
                  Salir del overlay
                </button>
              </div>
            )}
          </div>
        </div>
      )}

      {/* Footer */}
      <div className="flex items-center justify-between gap-2 border-t border-[#2e1a1c] bg-[#100809] px-3 py-2">
        <span className="truncate font-mono text-[10px] text-[#8a7671]">
          {drawerKey} Drawer · Ctrl+C Compare · Esc Mini
        </span>
        <button
          type="button"
          onClick={() => {
            const bridge = getBridge();
            if (bridge?.open_support_url) {
              void bridge.open_support_url();
            } else {
              window.open(SUPPORT_URL, "_blank", "noopener,noreferrer");
            }
          }}
          title="Support Path of Assistant (Buy me a coffee)"
          className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md border border-[#b58a42]/80 bg-gradient-to-b from-[#24170c] to-[#150d07] px-3 py-1 text-xs font-semibold text-[#f2d291] shadow-[0_0_12px_rgba(223,186,120,0.12)] transition hover:border-[#ebd094] hover:text-[#fff0c9]"
        >
          <Heart className="h-3.5 w-3.5 shrink-0 text-[#dfba78]" />
          <span>Support</span>
        </button>
      </div>
    </div>
  );
}
