"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Clock3, Loader2 } from "lucide-react";
import { ClientLogState, PoB2SyncAction, PoB2SyncStatus, requestPoB2Sync } from "@/lib/api";

const states: Record<string, string> = {
  off: "Sin vincular",
  waiting: "En espera",
  syncing: "Sincronizando",
  ready: "Vinculado",
  simulation: "Simulación",
  other_character: "Otro personaje",
  manual_build: "Build manual",
  error: "Error de sincronización",
  authorization: "Autorización pendiente",
  rate_limited: "Límite de consultas",
  unavailable: "GGG sin conexión",
  stale: "Foto anterior descartada",
};

// updated_at can be a recent check of a much older character snapshot.
function snapshotAge(timestamp: number | null): string {
  if (!timestamp || timestamp < 0 || !Number.isFinite(timestamp)) return "Sin fecha de captura";
  const minutes = Math.floor((Date.now() / 1000 - timestamp) / 60);
  if (minutes < 0) return "Fecha de captura incierta";
  if (!minutes) return "Foto de hace menos de 1 min";
  if (minutes < 60) return `Foto de hace ${minutes} min`;
  if (minutes < 1440) return `Foto de hace ${Math.floor(minutes / 60)} h ${minutes % 60} min`;
  const days = Math.floor(minutes / 1440);
  return `Foto de hace ${days} ${days === 1 ? "día" : "días"}`;
}

const button = "rounded border border-[#543427] bg-[#1a0e10] px-2 py-1 font-medium text-[#dfba78] hover:border-[#dfba78] disabled:opacity-50";

export default function OverlayPoB2Sync({
  sessionId, revision, disabled, clientLog, snapshotLevel, onShowSettings,
}: {
  sessionId: string;
  revision: number;
  disabled: boolean;
  clientLog: ClientLogState | null;
  snapshotLevel: number | null;
  onShowSettings?: () => void;
}) {
  const [status, setStatus] = useState<PoB2SyncStatus | null>(null);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const pending = useRef<{ controller: AbortController; writing: boolean } | null>(null);

  const refresh = useCallback(async (action?: PoB2SyncAction) => {
    if (!sessionId || pending.current?.writing) return;
    if (pending.current && !action) return;
    // A user action takes precedence over an older poll.
    pending.current?.controller.abort();
    const controller = new AbortController();
    pending.current = { controller, writing: Boolean(action) };
    if (action) setSaving(true);
    try {
      const next = await requestPoB2Sync(sessionId, controller.signal, action);
      if (controller.signal.aborted) return;
      setStatus(next);
      setError("");
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(err instanceof Error ? err.message : "No se pudo consultar la sincronización.");
      }
    } finally {
      if (pending.current?.controller === controller) {
        pending.current = null;
        if (action) setSaving(false);
      }
    }
  }, [sessionId]);

  useEffect(() => {
    if (!sessionId) return;
    const poll = window.setInterval(() => {
      if (!document.hidden) void refresh();
    }, 30000);
    return () => {
      window.clearInterval(poll);
      pending.current?.controller.abort();
      pending.current = null;
    };
  }, [refresh, sessionId]);

  // Mounted only in Quick AI or Build & HUD. Also refresh after a build_updated event.
  useEffect(() => { void refresh(); }, [refresh, revision]);

  if (!sessionId) return null;
  const stateLabel = error ? "Sin conexión" : states[status?.state ?? ""] ?? "Estado desconocido";
  const age = snapshotAge(status?.snapshot_at ?? null);
  const source = status?.source === "api" ? "API de GGG" : status?.source === "pob_auto" ? "PoB2 automático" : "PoB2";
  const date = status?.snapshot_at ? new Date(status.snapshot_at * 1000).toLocaleString("es-ES") : "";
  const candidate = status?.candidate;
  const character = status?.enabled ? status : candidate;
  const logLevel = clientLog?.found && clientLog.character_name === status?.name
    ? clientLog.character_level : null;
  const mismatch = status?.enabled && status.snapshot_at && status.state !== "manual_build" &&
    logLevel && snapshotLevel && logLevel !== snapshotLevel
    ? `Foto Nv. ${snapshotLevel} · Registro Nv. ${logLevel}` : "";

  if (onShowSettings) {
    if (!status?.enabled) return null;
    return (
      <button
        type="button"
        onClick={onShowSettings}
        title={[mismatch, error || status.message, source, date, "Ver en Build & HUD"].filter(Boolean).join(" · ")}
        className="flex min-w-0 items-center gap-1.5 border-b border-[#241416] px-3 py-1 text-[10.5px] text-[#cbb6a5] hover:bg-[#190e10]"
      >
        <Clock3 aria-hidden="true" className="h-3 w-3 shrink-0 text-[#dfba78]" />
        <span className="min-w-0 flex-1 truncate text-left">
          {mismatch ? <span className="text-amber-300">{mismatch}</span> : `${status.name || source} · ${stateLabel}`}
        </span>
        <span className="shrink-0">{age}</span>
      </button>
    );
  }

  return (
    <section className="space-y-1.5 rounded-lg border border-[#382123] bg-[#110809] p-3 text-[11px] leading-relaxed">
      <div className="flex items-center justify-between gap-2">
        <h3 className="font-serif text-xs font-semibold text-[#dfba78]">Sincronizar personaje</h3>
        {saving && <Loader2 className="h-3 w-3 shrink-0 animate-spin" aria-label="Guardando" />}
        {status?.enabled && (
          <button type="button" className={button} disabled={disabled || saving}
            onClick={() => refresh({ action: "unlink" })}>Desvincular</button>
        )}
      </div>
      {character && (
        <div className="flex items-center justify-between gap-2">
          <span className="min-w-0 break-words text-[#efe6da]">
            {character.name}{character.league && ` · ${character.league}`}
          </span>
          {!status?.enabled && candidate && (
            <button type="button" className={button} disabled={disabled || saving}
              onClick={() => refresh({ action: "link", identity: candidate.identity })}>Vincular</button>
          )}
        </div>
      )}
      {status?.enabled && (
        <p title={date} className="flex flex-wrap items-center gap-x-1.5 text-[#cbb6a5]">
          <Clock3 aria-hidden="true" className="h-3 w-3" /> {age} · {source}
        </p>
      )}
      {mismatch && <p className="text-amber-300">{mismatch}. El equipo puede haber cambiado.</p>}
      {error ? (
        <p role="alert" className="break-words text-rose-300">{error}</p>
      ) : (
        <p role="status" className="break-words text-[#e4d6c9]">
          {status ? status.message || stateLabel : "Consultando el estado del personaje…"}
        </p>
      )}
      {status && !status.api_configured && status.state !== "ready" && (
        <p className="text-[#baa6a0]">
          En el fork de PoB2 activa Auto-refresh (2 min) o usa la importación habitual.
          El asistente detecta las fotos nuevas sin que guardes el XML.
        </p>
      )}
      {status?.api_configured && (
        <p className="text-[#baa6a0]">This product isn&apos;t affiliated with or endorsed by Grinding Gear Games in any way.</p>
      )}
      {status?.api_configured && status.enabled && !status.authorized && (
        <div className="flex flex-wrap items-center gap-2">
          <span className="min-w-[155px] flex-1 text-[#baa6a0]">Requiere una aplicación propia registrada en GGG.</span>
          <button type="button" className={button} disabled={disabled || saving}
            onClick={() => refresh({ action: "authorize" })}>Autorizar en GGG</button>
        </div>
      )}
    </section>
  );
}
