"use client";

import { type MouseEvent, useCallback, useEffect, useRef, useState } from "react";
import { ChevronRight, Copy, Gem, Loader2, Pause, RefreshCw, Save, Undo2 } from "lucide-react";
import { LootFilterAction, LootFilterProfile, LootFilterState, requestLootFilter } from "@/lib/api";

const slots = { amulet: "amuleto", ring: "anillo", boots: "botas", bow: "arco", quiver: "carcaj" };
const command = "/reloaditemfilter";
const button = "inline-flex items-center justify-center gap-1.5 rounded border border-[#543427] bg-[#1a0e10] px-2.5 py-1.5 font-medium text-[#dfba78] hover:border-[#dfba78] disabled:opacity-50";
const panel = "space-y-2 rounded-lg border border-[#382123] bg-[#110809] p-3";

function stamp(seconds: number) {
  return new Date(seconds * 1000).toLocaleString("es-ES", {
    day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit",
  });
}

function profileText(profile: LootFilterProfile) {
  const { level_band: band, missing, bow } = profile;
  const levels = band >= 90 ? "90+" : `${band || 1}–${band + 9}`;
  const gaps = missing.map((slot) => slots[slot]).join(", ");
  return [`Nv. ${levels}`, bow && "Arco", gaps && `Falta equipar ${gaps}`].filter(Boolean).join(" · ");
}

export default function OverlayLootFilter({
  sessionId, sessionTitle, changed, disabled, onShowSettings,
}: {
  sessionId: string;
  sessionTitle?: string;
  changed: boolean;
  disabled: boolean;
  onShowSettings: () => void;
}) {
  const [status, setStatus] = useState<LootFilterState | null>(null);
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState<{ ok: boolean; message: string } | null>(null);
  const [busy, setBusy] = useState<LootFilterAction | "reload" | null>(null);
  const request = useRef<AbortController | null>(null);
  const working = useRef(false);

  const refresh = useCallback(async (action?: LootFilterAction) => {
    if (!sessionId || working.current || (!action && (request.current || document.hidden))) return;
    if (action) {
      working.current = true;
      setBusy(action);
      setFeedback(null);
      request.current?.abort(); // Discard a poll started before the write.
    }
    const controller = new AbortController();
    request.current = controller;
    try {
      const next = await requestLootFilter(sessionId, controller.signal, action);
      if (controller.signal.aborted) return;
      setStatus(next);
      setError("");
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(err instanceof Error && !(err instanceof TypeError) ? err.message : "No se pudo conectar con el filtro local.");
      }
    } finally {
      if (request.current === controller) {
        request.current = null;
        if (action) {
          working.current = false;
          setBusy(null);
        }
      }
    }
  }, [sessionId]);

  // The HUD mounts this tab only while open, keyed by the selected session.
  useEffect(() => {
    if (!sessionId) return;
    const poll = () => void refresh();
    poll();
    const timer = window.setInterval(poll, 10000);
    document.addEventListener("visibilitychange", poll);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", poll);
      request.current?.abort();
      request.current = null;
    };
  }, [refresh, sessionId]);

  useEffect(() => {
    if (changed) {
      setFeedback(null);
      void refresh();
    }
  }, [changed, refresh]);

  const locked = disabled || Boolean(busy) || Boolean(error);
  const canReload = status?.installed && !status.conflict && !locked;
  const hasBridge = typeof window !== "undefined" && Boolean(window.pywebview?.api?.reload_loot_filter);

  async function reload(event: MouseEvent<HTMLButtonElement>) {
    // The native bridge requires a fresh physical click on this exact button.
    if (!event.isTrusted || event.button !== 0 || event.detail !== 1) return;
    if (!canReload || working.current || !window.pywebview?.api?.reload_loot_filter) return;
    working.current = true;
    try {
      const result = window.pywebview.api.reload_loot_filter();
      setBusy("reload");
      setFeedback(await result);
    } catch {
      setFeedback({ ok: false, message: "No se pudo enviar el comando. Puedes copiarlo al chat del juego." });
    } finally {
      working.current = false;
      setBusy(null);
    }
  }

  async function copyCommand() {
    try {
      await navigator.clipboard.writeText(command);
      setFeedback({ ok: true, message: "Comando copiado. Pégalo en el chat de PoE2 y pulsa Intro." });
    } catch {
      setFeedback({ ok: false, message: "Selecciona el comando y cópialo con Ctrl+C." });
    }
  }

  const current = status?.installed && status.profile ? profileText(status.profile) : "";
  const preview = status?.preview ? profileText(status.preview) : "";
  const writing = Boolean(busy && busy !== "reload");

  return (
    <div className="min-h-0 flex-1 space-y-2.5 overflow-y-auto p-3 text-[11px] leading-relaxed text-[#d6c9bf]">
      <section className={panel} aria-label="Filtro de botín">
        <div className="flex items-center justify-between gap-2">
          <h3 className="flex min-w-0 items-center gap-1.5 font-serif text-xs font-semibold text-[#dfba78]">
            <Gem aria-hidden="true" className="h-4 w-4 shrink-0" />
            <span className="truncate">{status?.filename || "PoA-Huntress.filter"}</span>
          </h3>
          <button type="button" onClick={onShowSettings} title="Cambiar sesión en Build & HUD"
            className="inline-flex max-w-[46%] items-center gap-1 hover:text-[#dfba78]">
            <span className="truncate">{sessionTitle || "Elegir sesión"}</span>
            <ChevronRight className="h-3 w-3 shrink-0" />
          </button>
        </div>
        {!sessionId ? (
          <p>Elige una sesión en Build & HUD o crea una en Quick AI para preparar tu filtro.</p>
        ) : !status && !error && (
          <p role="status" className="flex items-center gap-2"><Loader2 className="h-3 w-3 animate-spin" /> Consultando el filtro…</p>
        )}
        {error && (
          <div role="alert" className="flex items-center justify-between gap-2 text-rose-300">
            <span className="break-words">{error}</span>
            <button type="button" className={button} onClick={() => refresh()}>Reintentar</button>
          </div>
        )}
        {status && (
          <>
            <div className="space-y-1 rounded border border-[#301c1e] bg-[#090506] px-2.5 py-2">
              <div className="flex flex-wrap items-baseline justify-between gap-x-2">
                <strong className="break-all text-xs text-[#efe6da]">
                  {status.name || "Sin personaje vinculado"}{status.level && ` · Nv. ${status.level}`}
                </strong>
                {status.snapshot_at && <span className="text-[#baa6a0]">Captura {stamp(status.snapshot_at)}</span>}
              </div>
              <div className="flex flex-wrap justify-between gap-x-2">
                <span className={status.conflict ? "text-amber-300" : status.installed ? "text-emerald-300" : "text-[#baa6a0]"}>
                  {status.conflict ? "Revisar archivo" : status.installed ? "En disco" : "Sin instalar en esta sesión"}
                  {status.installed && (status.enabled ? " · Cambios automáticos" : " · Cambios pausados")}
                </span>
                {status.installed && status.updated_at && <span className="text-[#baa6a0]">{stamp(status.updated_at)}</span>}
              </div>
              {current && <p>{current}</p>}
              {preview && preview !== current && (
                <p><span className="text-[#dfba78]">Vista previa</span> · {preview}</p>
              )}
            </div>
            <p role="status" className={status.conflict || status.pending ? "text-amber-200" : "text-[#d6c9bf]"}>
              {status.message}
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <button type="button" className={button} disabled={locked || (!status.enabled && !status.can_enable)}
                title="Solo una sesión puede actualizar el filtro en disco"
                onClick={() => refresh(status.enabled ? "disable" : "enable")}>
                {writing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : status.enabled ? <Pause className="h-3.5 w-3.5" /> : <Save className="h-3.5 w-3.5" />}
                {status.enabled ? "Pausar cambios" : status.installed ? "Reanudar cambios" : "Instalar y activar cambios"}
              </button>
              {status.can_restore && (
                <button type="button" className={button} disabled={locked}
                  title="Pausa los cambios automáticos y recupera el archivo anterior" onClick={() => refresh("restore")}>
                  <Undo2 className="h-3.5 w-3.5" /> Restaurar y pausar
                </button>
              )}
              {!status.name && !status.enabled && (
                <button type="button" className="text-[#dfba78] hover:underline" onClick={onShowSettings}>Vincular personaje</button>
              )}
            </div>
          </>
        )}
      </section>

      <section className={panel} aria-label="Recarga manual">
        <p>La primera vez, elige <strong className="text-[#dfba78]">PoA-Huntress</strong> en Opciones → Juego → Filtro de objetos.</p>
        {hasBridge && <p>Para recargar, entra en partida con ese filtro seleccionado y cierra el chat del juego.</p>}
        <div className="flex flex-wrap items-center gap-2">
          {hasBridge && (
            <button id="poa-reload-loot-filter" type="button" disabled={!canReload} onClick={reload}
              title="Cierra el chat del juego antes de recargar"
              className="inline-flex items-center gap-1.5 rounded border border-[#805533] bg-[#322014] px-3 py-1.5 font-semibold text-[#f3cf88] hover:border-[#dfba78] disabled:opacity-50">
              <RefreshCw className={`h-3.5 w-3.5 ${busy === "reload" ? "animate-spin" : ""}`} /> Recargar en PoE2
            </button>
          )}
          <span className="text-[#baa6a0]">{hasBridge ? "o en el chat" : "Para recargar en el chat de PoE2"}</span>
          <div className="inline-flex items-center gap-1 rounded border border-[#382123] bg-[#090506] pl-2">
            <code className="select-all text-[#efe6da]">{command}</code>
            <button type="button" aria-label="Copiar /reloaditemfilter" title="Copiar comando" disabled={Boolean(busy)}
              className="p-1.5 text-[#dfba78] hover:text-[#efe6da]" onClick={copyCommand}>
              <Copy className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
        {feedback && <p role="status" className={feedback.ok ? "text-emerald-200" : "text-rose-300"}>{feedback.message}</p>}
      </section>

      <section aria-label="Bordes del botín" className="space-y-2 px-1">
        <div className="grid grid-cols-2 gap-1.5 font-medium leading-snug">
          {[
            ["border-[#3eea6a] text-green-200", "Verde", "Arcos y carcajes"],
            ["border-[#4a9aea] text-blue-200", "Azul", "Botas, anillos y amuletos"],
            ["border-[#c57fff] text-violet-200", "Violeta", "Gemas de habilidad y soporte"],
            ["border-[#ffc945] text-amber-200", "Oro", "Moneda y crafteo"],
          ].map(([color, name, label]) => (
            <span key={label} className={`flex items-center justify-center rounded-sm border bg-black/50 px-1 py-1 text-center ${color}`}>
              <span className="sr-only">{name} · </span>{label}
            </span>
          ))}
        </div>
        <p className="text-[#baa6a0]">Los raros siempre se ven. Los únicos y los avisos especiales de NeverSink tienen prioridad.</p>
      </section>
    </div>
  );
}
