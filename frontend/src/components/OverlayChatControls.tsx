"use client";

import { useEffect, useState } from "react";
import { ExternalLink, Link2, MessageSquarePlus } from "lucide-react";
import { CodexSession, CodexThread, SessionSummary, getCodexThreads } from "@/lib/api";
import TheorycraftToggle from "./TheorycraftToggle";

export type ChatAction =
  | { type: "select"; id: string }
  | { type: "create"; title: string }
  | { type: "link"; threadId: string }
  | { type: "open" };

const button = "inline-flex shrink-0 items-center gap-1 rounded border border-[#543427] bg-[#1a0e10] px-2 py-1 font-medium text-[#dfba78] hover:border-[#dfba78] disabled:opacity-50";
const field = "min-w-0 flex-1 truncate rounded border border-[#362022] bg-[#090506] px-2 py-1 text-[#efe6da] focus:border-[#dfba78] focus:outline-none";

function ThreadPicker({ onLink }: { onLink: (id: string) => void }) {
  const [threads, setThreads] = useState<CodexThread[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    getCodexThreads(controller.signal)
      .then(({ threads }) => setThreads(threads))
      .catch((err) => {
        if (!controller.signal.aborted) setError(err.message || "No se pudieron cargar los chats.");
      });
    return () => controller.abort();
  }, []);

  if (error) return <p role="alert" className="text-rose-300">{error}</p>;
  if (!threads) return <p role="status">Cargando chats de Codex…</p>;
  if (!threads.length) return <p>No hay chats de Codex en este proyecto.</p>;
  return (
    <div>
      <p className="mb-1 text-[#b9a59e]">Cada chat del proyecto se abre en una sesión independiente.</p>
      <div className="max-h-32 overflow-y-auto">
        {threads.map((thread) => (
          <button
            type="button"
            key={thread.id}
            className="block w-full truncate rounded px-2 py-1.5 text-left hover:bg-[#30191b] hover:text-[#dfba78]"
            title={thread.title}
            onClick={() => onLink(thread.id)}
          >
            {thread.title || "Chat sin título"}
          </button>
        ))}
      </div>
    </div>
  );
}

export default function OverlayChatControls({
  sessions, sessionId, codex, disabled, theorycraft, onTheorycraftChange, onAction,
}: {
  sessions: SessionSummary[];
  sessionId: string;
  codex: Omit<CodexSession, "messages"> | null;
  disabled: boolean;
  theorycraft: boolean;
  onTheorycraftChange: (enabled: boolean) => void;
  onAction: (action: ChatAction) => void;
}) {
  const [menu, setMenu] = useState<"create" | "link" | null>(null);
  const [title, setTitle] = useState("");
  function run(action: ChatAction) {
    setMenu(null);
    onAction(action);
  }
  return (
    <fieldset disabled={disabled} className="min-w-0 space-y-1.5 border-b border-[#241416] px-3 py-2 text-[11px]">
      <div className="flex items-center gap-1.5">
        <select
          aria-label="Sesión de Quick AI"
          value={sessionId}
          onChange={(e) => run({ type: "select", id: e.target.value })}
          className={field}
        >
          {!sessionId && <option value="">Nuevo chat</option>}
          {sessions.map((s) => (
            <option key={s.id} value={s.id}>
              {s.title}{s.has_build && s.title !== s.env_title ? ` · ${s.env_title}` : ""}
            </option>
          ))}
        </select>
        <button type="button" className={button} aria-expanded={menu === "create"}
          onClick={() => setMenu(menu === "create" ? null : "create")}>
          <MessageSquarePlus className="h-3 w-3" /> Nuevo chat
        </button>
      </div>
      <div className="flex flex-wrap items-center gap-1.5">
        {codex?.enabled ? (
          <>
            <button type="button" className={button} onClick={() => run({ type: "open" })}
              title={codex.thread_id ? "Continuar este chat en Codex" : "Abrir un nuevo chat en Codex"}>
              <ExternalLink className="h-3 w-3" /> Abrir en Codex
            </button>
            <button type="button" className={button} aria-expanded={menu === "link"}
              onClick={() => setMenu(menu === "link" ? null : "link")}>
              <Link2 className="h-3 w-3" /> Vincular chat
            </button>
          </>
        ) : (
          <span className="text-[#b9a59e]">{codex ? "Integración con Codex desactivada" : "Chat local"}</span>
        )}
        <div className="ml-auto">
          <TheorycraftToggle enabled={theorycraft} onChange={onTheorycraftChange} />
        </div>
      </div>
      {menu === "create" && (
        <form className="flex items-center gap-1.5" onSubmit={(e) => {
          e.preventDefault();
          run({ type: "create", title: title.trim() });
        }}>
          <input autoFocus aria-label="Nombre del nuevo chat" className={field} maxLength={100}
            value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Nombre opcional · misma build" />
          <button type="submit" className={button}>Crear</button>
        </form>
      )}
      {menu === "link" && codex?.enabled && <ThreadPicker onLink={(threadId) => run({ type: "link", threadId })} />}
      {codex?.busy && <p role="status" className="text-[#dfba78]">Codex está respondiendo…</p>}
    </fieldset>
  );
}
