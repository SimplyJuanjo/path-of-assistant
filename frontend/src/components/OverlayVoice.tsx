"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2, Mic, Square, Volume2, X } from "lucide-react";
import { dictate, readAloud, voiceStatus } from "@/lib/overlayVoice";

interface VoiceProps {
  draft: string;
  setDraft: (value: string) => void;
  send: (text: string) => void;
  busy: boolean;
  latest?: {
    id: string;
    role: "user" | "assistant";
    content: string;
    error?: string;
    isStreaming?: boolean;
  };
}

type Phase = "idle" | "permission" | "recording" | "processing" | "speaking";

const button =
  "inline-flex h-7 shrink-0 items-center justify-center gap-1 rounded border px-2 font-medium transition disabled:opacity-45";
const gold = "border-[#543427] bg-[#1a0e10] text-[#dfba78] hover:border-[#dfba78]";

function voiceError(error: unknown, reading: boolean) {
  if (error instanceof DOMException) {
    if (error.name === "NotAllowedError") {
      return reading ? "Pulsa el altavoz para escuchar." : "Permite el micrófono en Windows y en el panel.";
    }
    if (!reading) return "No se pudo abrir el micrófono. Comprueba el dispositivo y sus permisos.";
  }
  if (error instanceof Error && !(error instanceof TypeError)) return error.message;
  return "No se pudo conectar con la voz local.";
}

export default function OverlayVoice(props: VoiceProps) {
  const { latest, busy } = props;
  const [capabilities, setCapabilities] = useState<{ stt: boolean; tts: boolean }>();
  const [phase, setPhase] = useState<Phase>("idle");
  const [seconds, setSeconds] = useState(0);
  const [autoSend, setAutoSend] = useState(false);
  const [autoRead, setAutoRead] = useState(false);
  const [error, setError] = useState("");
  const job = useRef<AbortController | null>(null);
  const finish = useRef<(() => void) | null>(null);
  const pendingReply = useRef<string | null>(null);
  const current = useRef(props);
  useEffect(() => {
    current.current = props;
  }, [props]);

  const cancel = useCallback(() => {
    job.current?.abort();
    job.current = null;
    finish.current = null;
    setPhase("idle");
  }, []);

  useEffect(() => {
    const request = new AbortController();
    voiceStatus(request.signal)
      .then(setCapabilities)
      .catch(() => {
        if (!request.signal.aborted) setCapabilities({ stt: false, tts: false });
      });
    const hide = () => {
      if (document.hidden) cancel();
    };
    document.addEventListener("visibilitychange", hide);
    window.addEventListener("pagehide", cancel);
    return () => {
      request.abort();
      job.current?.abort();
      document.removeEventListener("visibilitychange", hide);
      window.removeEventListener("pagehide", cancel);
    };
  }, [cancel]);

  useEffect(() => {
    if (phase !== "recording") return;
    const timer = window.setInterval(() => setSeconds((n) => n + 1), 1000);
    return () => window.clearInterval(timer);
  }, [phase]);

  const speak = useCallback(async (text: string) => {
    if (job.current || document.hidden) return;
    const task = new AbortController();
    job.current = task;
    setError("");
    setPhase("speaking");
    try {
      await readAloud(text, task.signal);
    } catch (err) {
      if (!task.signal.aborted) setError(voiceError(err, true));
    } finally {
      if (job.current === task) cancel();
    }
  }, [cancel]);

  useEffect(() => {
    // Only read a reply we saw streaming here. Syncs may replace its ID or load old messages.
    if (latest?.role === "assistant" && latest.isStreaming) {
      pendingReply.current = latest.id;
      return;
    }
    if (autoRead && latest && pendingReply.current === latest.id && latest.content && !latest.error) {
      void speak(latest.content);
    }
    pendingReply.current = null;
  }, [latest, autoRead, speak]);

  const start = async () => {
    if (busy) return;
    if (phase === "speaking") cancel();
    if (job.current) return;
    const task = new AbortController();
    job.current = task;
    setSeconds(0);
    setError("");
    setPhase("permission");
    try {
      const text = await dictate(
        task.signal,
        (stop) => {
          finish.current = stop;
          setPhase("recording");
        },
        () => setPhase("processing")
      );
      if (task.signal.aborted) return;
      const { draft, send, setDraft, busy: locked } = current.current;
      // A draft edited during recognition belongs to the player. Never auto-send it.
      setDraft([draft.trimEnd(), text].filter(Boolean).join(" "));
      if (autoSend && !locked && !props.draft.trim() && !draft.trim()) send(text);
    } catch (err) {
      if (!task.signal.aborted) setError(voiceError(err, false));
    } finally {
      if (job.current === task) cancel();
    }
  };

  if (!capabilities || (!capabilities.stt && !capabilities.tts)) return null;
  const recording = phase === "recording";
  const speaking = phase === "speaking";
  const listening = phase !== "idle" && !speaking;
  const reply = latest?.role === "assistant" && !latest.isStreaming && !latest.error ? latest.content : "";

  return (
    <div className="mb-2 text-[11px] text-[#cfbfb5]" role="group" aria-label="Voz local en español">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        {capabilities.stt && (
          <>
            <button
              type="button"
              onClick={recording ? () => finish.current?.() : start}
              disabled={!recording && (busy || listening)}
              className={`${button} ${recording ? "border-rose-400 bg-rose-950 text-rose-100" : gold}`}
              title={recording ? "Terminar el dictado" : "Dictar en español en este equipo durante 29 segundos como máximo"}
            >
              {recording ? (
                <>
                  <Square aria-hidden="true" className="h-3 w-3 animate-pulse fill-current" />
                  Parar <span className="font-mono">0:{String(seconds).padStart(2, "0")}</span>
                </>
              ) : listening ? (
                <>
                  <Loader2 aria-hidden="true" className="h-3 w-3 animate-spin" />
                  {phase === "permission" ? "Abriendo micro…" : "Transcribiendo…"}
                </>
              ) : (
                <>
                  <Mic aria-hidden="true" className="h-3.5 w-3.5" /> Dictar
                </>
              )}
            </button>
            {listening ? (
              <button type="button" className={`${button} ${gold}`} onClick={cancel}>
                <X aria-hidden="true" className="h-3 w-3" /> Cancelar
              </button>
            ) : (
              <label className="inline-flex cursor-pointer items-center gap-1" title="Enviar el texto a la IA al parar solo si el borrador está vacío">
                <input type="checkbox" checked={autoSend} onChange={(e) => setAutoSend(e.target.checked)} className="accent-[#dfba78]" />
                Autoenviar
              </label>
            )}
          </>
        )}
        {capabilities.tts && !listening && (
          <>
            <label className="inline-flex cursor-pointer items-center gap-1" title="Escuchar las nuevas respuestas del overlay en español, hasta 1200 caracteres">
              <input type="checkbox" checked={autoRead} onChange={(e) => setAutoRead(e.target.checked)} className="accent-[#dfba78]" />
              Leer respuestas
            </label>
            <button
              type="button"
              className={`${button} ${gold} ml-auto`}
              disabled={!speaking && !reply}
              onClick={speaking ? cancel : () => void speak(reply)}
              title={speaking ? "Parar lectura" : "Escuchar la última respuesta"}
              aria-label={speaking ? "Parar lectura" : "Escuchar la última respuesta"}
            >
              {speaking ? <Square aria-hidden="true" className="h-3 w-3 fill-current" /> : <Volume2 aria-hidden="true" className="h-3.5 w-3.5" />}
            </button>
          </>
        )}
      </div>
      {error && <div role="alert" className="mt-1 text-rose-300">{error}</div>}
    </div>
  );
}
