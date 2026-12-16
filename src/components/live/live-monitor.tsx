"use client";

import type { FeatureCollection, LineString, Point } from "geojson";
import type { MqttClient } from "mqtt";
import { useEffect, useMemo, useRef, useState } from "react";
import { Layer, Source } from "react-map-gl/maplibre";
import { BaseMap } from "@/components/map/base-map";
import { getStreetSegments } from "@/lib/api";
import type { StreetSegment } from "@/lib/types";
import { cn } from "@/lib/utils";

/**
 * Developer monitor for the MQTT transport (protocol/README.md §3.2).
 * Subscribes over WebSockets to every UMI topic and shows, as they happen:
 * sessions published by phones, receipts sent back by the backend, and the
 * live summary of each new ride (the streets it lit up, its events and flags).
 */

const BROKER = process.env.NEXT_PUBLIC_MQTT_WS_URL ?? "ws://127.0.0.1:9001";
const TOPICS = "umi/v1/#";
const LOG_SIZE = 60;

type Status = "connecting" | "connected" | "offline";

interface LiveRide {
  activityId: string;
  type: string;
  distanceM: number;
  durationS: number;
  scores: { comfort: number; safety: number; air: number; noise: number };
  segments: string[];
  events: { type: string; lon: number; lat: number; street: string | null }[];
  flags: { lon: number; lat: number; street: string | null }[];
}

interface LogLine {
  id: number;
  at: string;
  kind: "session" | "receipt" | "ride";
  topic: string;
  text: string;
  ok?: boolean;
}

interface Counters {
  sessions: number;
  bytes: number;
  accepted: number;
  duplicates: number;
  refused: number;
  rides: number;
  events: number;
  flags: number;
}

const ZERO: Counters = { sessions: 0, bytes: 0, accepted: 0, duplicates: 0, refused: 0, rides: 0, events: 0, flags: 0 };

const EVENT_COLOR: Record<string, string> = {
  hard_brake: "#ff5b1f",
  pothole: "#f5c542",
  pm_spike: "#a78bfa",
  noise_peak: "#38bdf8",
};

function shortDevice(topic: string) {
  const id = topic.split("/")[3] ?? "";
  return `${id.slice(0, 4)}…${id.slice(-4)}`;
}

function clock() {
  return new Date().toLocaleTimeString("en-GB", { hour12: false });
}

export function LiveMonitor() {
  const [status, setStatus] = useState<Status>("connecting");
  const [streets, setStreets] = useState<StreetSegment[]>([]);
  const [lit, setLit] = useState<Record<string, number>>({});
  const [points, setPoints] = useState<{ lon: number; lat: number; kind: string }[]>([]);
  const [log, setLog] = useState<LogLine[]>([]);
  const [counters, setCounters] = useState<Counters>(ZERO);
  const [lastRide, setLastRide] = useState<LiveRide | null>(null);
  const seq = useRef(0);

  useEffect(() => {
    getStreetSegments().then(setStreets).catch(() => setStreets([]));
  }, []);

  useEffect(() => {
    let client: MqttClient | null = null;
    let cancelled = false;
    const push = (line: Omit<LogLine, "id" | "at">) =>
      setLog((l) => [{ ...line, id: ++seq.current, at: clock() }, ...l].slice(0, LOG_SIZE));

    import("mqtt").then(({ default: mqtt }) => {
      if (cancelled) return;
      client = mqtt.connect(BROKER, { protocolVersion: 5, clientId: `umi-live-${Math.random().toString(16).slice(2, 10)}`, reconnectPeriod: 2000 });
      client.on("connect", () => {
        setStatus("connected");
        client?.subscribe(TOPICS, { qos: 0 });
      });
      client.on("offline", () => setStatus("offline"));
      client.on("error", () => setStatus("offline"));
      client.on("message", (topic, payload) => {
        if (topic.endsWith("/sessions")) {
          setCounters((c) => ({ ...c, sessions: c.sessions + 1, bytes: c.bytes + payload.length }));
          push({ kind: "session", topic, text: `Clip ${shortDevice(topic)} → ${(payload.length / 1024).toFixed(1)} KB session` });
          return;
        }
        let body: Record<string, unknown>;
        try {
          body = JSON.parse(new TextDecoder().decode(payload));
        } catch {
          return;
        }
        if (topic.endsWith("/receipts")) {
          const status = Number(body.status);
          const ok = status === 200 || status === 201;
          setCounters((c) => ({
            ...c,
            accepted: c.accepted + (status === 201 ? 1 : 0),
            duplicates: c.duplicates + (status === 200 ? 1 : 0),
            refused: c.refused + (ok ? 0 : 1),
          }));
          push({
            kind: "receipt",
            topic,
            ok,
            text: ok
              ? `${status} ${status === 201 ? "stored" : "already there"} · ${body.activityId} · ${body.segmentsMatched} streets`
              : `${status} refused · ${body.detail ?? ""}`,
          });
          return;
        }
        if (topic === "umi/v1/live/rides") {
          const ride = body as unknown as LiveRide;
          setLastRide(ride);
          setCounters((c) => ({ ...c, rides: c.rides + 1, events: c.events + ride.events.length, flags: c.flags + ride.flags.length }));
          setLit((prev) => {
            const next = { ...prev };
            for (const id of ride.segments) next[id] = (next[id] ?? 0) + 1;
            return next;
          });
          setPoints((p) => [
            ...ride.events.map((e) => ({ lon: e.lon, lat: e.lat, kind: e.type })),
            ...ride.flags.map((f) => ({ lon: f.lon, lat: f.lat, kind: "flag" })),
            ...p,
          ].slice(0, 400));
          push({
            kind: "ride",
            topic,
            text: `${ride.type} ${(ride.distanceM / 1000).toFixed(1)} km · ${ride.segments.length} streets · ${ride.events.length} events · ${ride.flags.length} flags`,
          });
        }
      });
    });
    return () => {
      cancelled = true;
      client?.end(true);
    };
  }, []);

  const streetData = useMemo<FeatureCollection<LineString>>(
    () => ({
      type: "FeatureCollection",
      features: streets.map((s) => ({
        type: "Feature",
        properties: { id: s.id, passes: lit[s.id] ?? 0 },
        geometry: { type: "LineString", coordinates: s.coordinates },
      })),
    }),
    [streets, lit],
  );

  const pointData = useMemo<FeatureCollection<Point>>(
    () => ({
      type: "FeatureCollection",
      features: points.map((p, i) => ({ type: "Feature", properties: { kind: p.kind, i }, geometry: { type: "Point", coordinates: [p.lon, p.lat] } })),
    }),
    [points],
  );

  const litCount = Object.keys(lit).length;

  return (
    <div className="flex h-dvh flex-col bg-asphalt-950 text-paper lg:flex-row">
      <aside className="flex w-full flex-col gap-5 overflow-hidden border-white/10 p-5 lg:w-[420px] lg:border-r">
        <header>
          <p className="label-mono text-signal">MQTT · live ingest</p>
          <h1 className="mt-1 font-display text-2xl font-semibold tracking-tight">Rides arriving now</h1>
          <p className="mt-2 flex items-center gap-2 text-sm text-asphalt-300">
            <span
              aria-hidden
              className={cn(
                "inline-block size-2.5 rounded-full",
                status === "connected" ? "bg-emerald-400" : status === "connecting" ? "bg-amber-300" : "bg-signal",
              )}
            />
            {status === "connected" ? "Connected to" : status === "connecting" ? "Connecting to" : "Cannot reach"} <code className="font-mono text-asphalt-200">{BROKER}</code>
          </p>
        </header>

        <dl className="grid grid-cols-3 gap-2">
          {[
            ["Sessions", counters.sessions],
            ["Stored", counters.accepted],
            ["Refused", counters.refused],
            ["Streets lit", litCount],
            ["Events", counters.events],
            ["Flags", counters.flags],
          ].map(([label, value]) => (
            <div key={label} className="rounded-xl border border-white/10 bg-asphalt-900 px-3 py-2.5">
              <dt className="text-[11px] text-asphalt-300">{label}</dt>
              <dd className="font-num text-2xl font-semibold">{value}</dd>
            </div>
          ))}
        </dl>

        {lastRide && (
          <section className="rounded-xl border border-white/10 bg-asphalt-900 p-3 text-sm">
            <p className="text-[11px] text-asphalt-300">Last ride · {lastRide.activityId}</p>
            <div className="mt-2 grid grid-cols-4 gap-2 text-center">
              {(["comfort", "safety", "air", "noise"] as const).map((k) => (
                <div key={k}>
                  <div className="font-num text-lg font-semibold">{lastRide.scores[k]}</div>
                  <div className="text-[11px] capitalize text-asphalt-300">{k}</div>
                </div>
              ))}
            </div>
          </section>
        )}

        <section className="flex min-h-0 flex-1 flex-col">
          <p className="mb-2 text-[11px] text-asphalt-300">
            Messages on <code className="font-mono">{TOPICS}</code> · {(counters.bytes / 1024).toFixed(0)} KB received
          </p>
          <ol className="min-h-0 flex-1 space-y-1 overflow-y-auto pr-1 font-mono text-[12px] leading-5" aria-live="polite">
            {log.length === 0 && <li className="text-asphalt-300">Waiting for a Clip to publish… start the simulator.</li>}
            {log.map((l) => (
              <li key={l.id} className="flex gap-2">
                <span className="shrink-0 text-asphalt-400">{l.at}</span>
                <span
                  className={cn(
                    "shrink-0 rounded px-1.5 text-[10px] font-semibold uppercase leading-5",
                    l.kind === "session" && "bg-lane/20 text-lane-300",
                    l.kind === "receipt" && (l.ok ? "bg-emerald-400/15 text-emerald-300" : "bg-signal/20 text-signal-300"),
                    l.kind === "ride" && "bg-signal/15 text-signal-300",
                  )}
                >
                  {l.kind}
                </span>
                <span className="text-asphalt-100">{l.text}</span>
              </li>
            ))}
          </ol>
        </section>
      </aside>

      <div className="relative min-h-[50vh] flex-1">
        <BaseMap label="Streets lit by rides received over MQTT" className="absolute inset-0" initialViewState={{ longitude: 2.165, latitude: 41.395, zoom: 13 }}>
          <Source id="live-streets" type="geojson" data={streetData}>
            <Layer id="live-streets-base" type="line" layout={{ "line-cap": "round" }} paint={{ "line-color": "#3a4a66", "line-width": 1.5, "line-opacity": 0.6 }} />
            <Layer
              id="live-streets-lit"
              type="line"
              filter={[">", ["get", "passes"], 0]}
              layout={{ "line-cap": "round", "line-join": "round" }}
              paint={{
                "line-color": ["interpolate", ["linear"], ["get", "passes"], 1, "#ff9e78", 4, "#ff5b1f", 10, "#e8480f"],
                "line-width": ["interpolate", ["linear"], ["get", "passes"], 1, 3, 10, 7],
              }}
            />
          </Source>
          <Source id="live-points" type="geojson" data={pointData}>
            <Layer
              id="live-points"
              type="circle"
              paint={{
                "circle-radius": 5,
                "circle-color": ["match", ["get", "kind"], "flag", "#2f7fff", ...Object.entries(EVENT_COLOR).flat(), "#ffffff"] as never,
                "circle-stroke-color": "#070b14",
                "circle-stroke-width": 1.5,
              }}
            />
          </Source>
        </BaseMap>
        <div className="pointer-events-none absolute bottom-4 left-4 flex flex-wrap gap-3 rounded-xl bg-asphalt-950/85 px-3 py-2 text-[12px] text-asphalt-200">
          <span className="flex items-center gap-1.5"><i className="inline-block h-1 w-5 rounded bg-signal" /> street ridden</span>
          {[["Hard brake", EVENT_COLOR.hard_brake], ["Pothole", EVENT_COLOR.pothole], ["Air spike", EVENT_COLOR.pm_spike], ["Noise peak", EVENT_COLOR.noise_peak], ["Flag", "#2f7fff"]].map(([n, c]) => (
            <span key={n} className="flex items-center gap-1.5"><i className="inline-block size-2.5 rounded-full" style={{ background: c }} /> {n}</span>
          ))}
        </div>
      </div>
    </div>
  );
}
