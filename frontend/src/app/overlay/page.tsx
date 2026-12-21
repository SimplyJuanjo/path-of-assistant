import type { Metadata } from "next";
import OverlayHUD from "@/components/OverlayHUD";

export const metadata: Metadata = {
  title: "Path of Assistant — In-Game Overlay",
  description:
    "Path of Exile 2 overlay with Ctrl+C item comparison, zone and level tracking, an adaptive loot filter and AI chat.",
};

export default function OverlayPage() {
  return <OverlayHUD />;
}
