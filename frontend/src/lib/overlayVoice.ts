import { API_BASE } from "./api";

const MIME = "audio/webm;codecs=opus";
// Leave space for the recorder's final audio frame under the server's 30 s limit.
const MAX_RECORDING_MS = 29_000;

async function localVoice(endpoint: string, signal: AbortSignal, body?: Blob) {
  const url = new URL(`${API_BASE}/api/voice/${endpoint}`, window.location.origin);
  if (!["localhost", "127.0.0.1", "[::1]"].includes(url.hostname)) {
    throw new Error("La voz requiere el asistente en este equipo.");
  }
  const response = await fetch(url, {
    method: body ? "POST" : "GET",
    body,
    signal,
    cache: "no-store",
    redirect: "error",
  });
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    throw new Error(typeof error?.detail === "string" ? error.detail : "Voz local no disponible.");
  }
  return response;
}

export async function voiceStatus(signal: AbortSignal): Promise<{ stt: boolean; tts: boolean }> {
  const response = await localVoice("status", signal);
  const { stt, tts } = await response.json();
  return {
    stt: !!(stt && typeof navigator.mediaDevices?.getUserMedia === "function" && window.MediaRecorder?.isTypeSupported(MIME)),
    tts: !!tts,
  };
}

export async function dictate(
  signal: AbortSignal,
  recording: (stop: () => void) => void,
  transcribing: () => void
): Promise<string> {
  const stream = await navigator.mediaDevices.getUserMedia({
    video: false,
    audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
  });
  let audio: Blob;
  let timeout: number | undefined;
  try {
    // Permission prompts cannot be aborted, and may resolve after the panel has closed.
    signal.throwIfAborted();
    const recorder = new MediaRecorder(stream, { mimeType: MIME });
    audio = await new Promise<Blob>((resolve, reject) => {
      const chunks: Blob[] = [];
      let stopped = false;
      const finish = () => {
        if (recorder.state === "inactive") return;
        stopped = true;
        recorder.stop();
      };
      const abort = () => {
        finish();
        reject(signal.reason);
      };
      signal.addEventListener("abort", abort, { once: true });
      recorder.ondataavailable = ({ data }) => chunks.push(data);
      recorder.onerror = () => reject(new Error("No se pudo grabar el audio."));
      recorder.onstop = () => {
        signal.removeEventListener("abort", abort);
        if (!stopped || !chunks.length) reject(new Error("Se interrumpió la grabación."));
        else resolve(new Blob(chunks, { type: MIME }));
      };
      recorder.start();
      timeout = window.setTimeout(finish, MAX_RECORDING_MS);
      recording(finish);
    });
  } finally {
    window.clearTimeout(timeout);
    stream.getTracks().forEach((track) => track.stop());
  }
  signal.throwIfAborted();
  transcribing();
  const response = await localVoice("transcribe", signal, audio);
  const { text } = await response.json();
  if (!text?.trim()) throw new Error("No se detectó voz. Inténtalo otra vez.");
  return text.trim();
}

function spokenText(content: string): string {
  const text = content
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/!?\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/https?:\/\/\S+/g, " ")
    .replace(/[*#_`|>]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  if (text.length <= 1200) return text;
  const excerpt = text.slice(0, 1199);
  return excerpt.slice(0, excerpt.lastIndexOf(" ") > 0 ? excerpt.lastIndexOf(" ") : 1199) + "…";
}

export async function readAloud(content: string, signal: AbortSignal): Promise<void> {
  const text = spokenText(content);
  if (!text) return;
  const body = new Blob([JSON.stringify({ text })], { type: "application/json" });
  const response = await localVoice("speak", signal, body);
  const wav = await response.blob();
  signal.throwIfAborted();
  const player = new Audio();
  const src = URL.createObjectURL(wav);
  try {
    await new Promise<void>((resolve, reject) => {
      signal.addEventListener("abort", () => reject(signal.reason), { once: true });
      player.onended = () => resolve();
      player.onerror = () => reject(new Error("No se pudo reproducir la respuesta."));
      player.src = src;
      player.play().catch(reject);
    });
  } finally {
    player.pause();
    player.removeAttribute("src");
    URL.revokeObjectURL(src);
  }
}
