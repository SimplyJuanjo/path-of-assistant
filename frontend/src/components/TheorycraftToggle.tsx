"use client";

import { Check, FlaskConical } from "lucide-react";
import { useI18n } from "@/lib/i18n";

interface TheorycraftToggleProps {
  enabled: boolean;
  onChange: (enabled: boolean) => void;
}

export default function TheorycraftToggle({ enabled, onChange }: TheorycraftToggleProps) {
  const { t } = useI18n();
  const Icon = enabled ? Check : FlaskConical;
  return (
    <button
      type="button"
      aria-pressed={enabled}
      title={t("toolbar.theorycraft_tip")}
      onClick={() => onChange(!enabled)}
      className={`inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium transition focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#dfba78] ${
        enabled
          ? "border-[#dfba78] bg-[#dfba78] text-[#140b0c] hover:brightness-110"
          : "border-[#3f2023] bg-[#140b0c] text-[#e6dfd7] hover:border-[#dfba78]"
      }`}
    >
      <Icon aria-hidden="true" className={`h-3.5 w-3.5 ${enabled ? "" : "text-[#dfba78]"}`} />
      Theorycraft
    </button>
  );
}
