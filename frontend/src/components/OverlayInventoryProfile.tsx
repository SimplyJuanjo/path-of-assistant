"use client";

import { Loader2 } from "lucide-react";
import type { InventoryFocus, InventoryProfile, OverlayStateResponse } from "@/lib/api";

const traits: Record<string, string> = {
  bow: "Arco", poison: "Veneno", minion: "Esbirros", attack: "Ataque",
  spell: "Hechizo", chaos: "Caos", physical: "Físico", projectile: "Proyectil",
  melee: "Cuerpo a cuerpo", fire: "Fuego", cold: "Frío", lightning: "Rayo",
};

const damage = { auto: "Automático", player: "Personaje", minion: "Esbirros" };

export default function OverlayInventoryProfile({
  profile, buildLevel, sync, disabled, saving, error, refreshing, notice, onRefresh, onChange,
}: {
  profile: InventoryProfile;
  buildLevel?: number | null;
  sync: OverlayStateResponse["character_sync"];
  disabled: boolean;
  saving: boolean;
  error: string;
  refreshing: boolean;
  notice: string;
  onRefresh: () => void;
  onChange: (focus: InventoryFocus, decisive: boolean) => void;
}) {
  const { focus = "auto", decisive = false, customizable } = profile;
  const detected = (profile.traits || []).map((key) => traits[key]).filter(Boolean);
  const behind = Boolean(buildLevel && buildLevel < profile.level);
  const locked = disabled || saving || refreshing || !profile.revision;

  return (
    <div className="space-y-2 rounded-md border border-[#382123] bg-[#090506] p-2.5 leading-snug">
      <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1">
        <strong className="break-all text-xs text-[#e7c68b]">{profile.name || "Build local"}</strong>
        <span className="text-[#cbb6a5]">
          {[buildLevel && `PoB nv. ${buildLevel}`, profile.league].filter(Boolean).join(" · ")}
        </span>
      </div>
      {detected.length ? (
        <ul aria-label="Rasgos detectados" className="flex flex-wrap gap-1">
          {detected.map((trait) => (
            <li key={trait} className="rounded border border-[#4e3422] bg-[#22150d] px-1.5 py-0.5 text-[#e9c98d]">{trait}</li>
          ))}
        </ul>
      ) : <p className="text-[#baa6a0]">Aún no se han detectado rasgos de la build.</p>}

      {customizable ? (
        <>
          <fieldset disabled={locked} className="space-y-1">
            <legend className="font-medium text-[#efe6da]">Daño que quieres priorizar</legend>
            <div className="grid grid-cols-3 gap-1">
              {(Object.keys(damage) as InventoryFocus[]).map((key) => (
                <button key={key} type="button" aria-pressed={focus === key}
                  onClick={() => { if (focus !== key) onChange(key, decisive); }}
                  className={`rounded border px-1 py-1.5 font-medium transition disabled:opacity-60 ${
                    focus === key
                      ? "border-[#b8904a] bg-[#362313] text-[#ffdb91]"
                      : "border-[#382123] bg-[#170c0e] text-[#d6c9bf] hover:border-[#805533]"
                  }`}>
                  {damage[key]}
                </button>
              ))}
            </div>
          </fieldset>
          <p className="text-[#baa6a0]">La elección se guarda para este personaje. Al cambiar de build se recalculan los rasgos y se borran las marcas anteriores.</p>
          <label className="flex items-center justify-between gap-2 border-t border-[#331d1f] pt-2">
            <span className="font-medium text-[#efe6da]">Modo directo</span>
            <input type="checkbox" role="switch" checked={decisive} disabled={locked} aria-describedby="inventory-direct-hint"
              onChange={(event) => onChange(focus, event.target.checked)}
              className="relative h-4 w-7 shrink-0 cursor-pointer appearance-none rounded-full border border-[#74534a] bg-[#362326] after:absolute after:left-0.5 after:top-0.5 after:h-2.5 after:w-2.5 after:rounded-full after:bg-[#efe6da] after:transition-transform checked:border-[#dfba78] checked:bg-[#b8904a] checked:after:translate-x-3 checked:after:bg-[#190e10] disabled:opacity-60" />
          </label>
          <p id="inventory-direct-hint" className={decisive ? "text-amber-200" : "text-[#baa6a0]"}>
            Al activarlo, el asesor puede recomendar vender o reciclar incluso sin un precio fiable. Tú decides en el juego.
          </p>
          {saving && <p role="status" className="flex items-center gap-1 text-[#dfba78]"><Loader2 className="h-3 w-3 animate-spin" /> Guardando para este personaje…</p>}
        </>
      ) : (
        <p>Daño · {damage[focus]} · {decisive ? "Modo directo" : "Modo prudente"} · Solo lectura</p>
      )}
      {error && <p role="alert" className="text-rose-300">{error}</p>}
      {(profile.stale || behind) && (
        <p className="text-amber-300">
          {behind ? `El registro ya indica nivel ${profile.level}.` : "La captura del personaje es antigua."} Actualiza el equipo antes de decidir.
        </p>
      )}
      <div className="space-y-1 border-t border-[#331d1f] pt-2 text-[#baa6a0]">
        {profile.refresh ? (
          <button type="button" className="text-[#b9dbfb] underline disabled:opacity-60"
            disabled={disabled || saving || refreshing} onClick={onRefresh}>
            {refreshing ? "Consultando…" : "Actualizar desde poe.ninja"}
          </button>
        ) : sync?.source === "pob_auto" && sync.snapshot_at ? (
          <p>PoB2 · Última captura {new Date(sync.snapshot_at * 1000).toLocaleString("es-ES")}</p>
        ) : <p>Se usa el equipo de la build local.</p>}
        {notice && <p role="status">{notice}</p>}
        <p>{profile.trade ? "Ofertas activas · hasta 4 consultas nuevas/min" : "Consulta de ofertas desactivada"}</p>
      </div>
    </div>
  );
}
