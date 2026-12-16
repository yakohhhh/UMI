import type { Metadata } from "next";
import { LiveMonitor } from "@/components/live/live-monitor";

export const metadata: Metadata = {
  title: "Live ingest",
  description: "Rides arriving over MQTT: sessions, receipts and the streets they light up.",
};

export default function LivePage() {
  return <LiveMonitor />;
}
