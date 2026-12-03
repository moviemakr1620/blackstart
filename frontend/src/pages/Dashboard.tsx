import { useEffect, useMemo, useState } from "react";
import {
  Area,
  AreaChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { api, openLiveSocket } from "../api";
import { BatteryRing, formatRuntime, statusLabel } from "../components/BatteryRing";
import { formatDateTime, formatTime } from "../time";
import type { AppSettings, Policy, Sample, UpsStatus } from "../types";

export function Dashboard() {
  const [ups, setUps] = useState<UpsStatus>({});
  const [samples, setSamples] = useState<Sample[]>([]);
  const [events, setEvents] = useState<{ id: number; ts: string; level: string; message: string }[]>([]);
  const [policies, setPolicies] = useState<Policy[]>([]);
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [busy, setBusy] = useState("");
  const [selectedId, setSelectedId] = useState<number | null>(null);

  async function refresh() {
    const [u, e, p, s] = await Promise.all([
      api.get<UpsStatus>("/api/ups/status"),
      api.get<{ id: number; ts: string; level: string; message: string }[]>("/api/events/recent"),
      api.get<Policy[]>("/api/policies"),
      api.get<AppSettings>("/api/settings"),
    ]);
    setUps(u);
    setEvents(e);
    setPolicies(p);
    setSettings(s);
    const sid = selectedId ?? u.primary_id ?? u.source_id ?? null;
    const hist = await api.get<Sample[]>(
      sid ? `/api/ups/history?hours=12&source_id=${sid}` : "/api/ups/history?hours=12",
    );
    setSamples(hist);
  }

  useEffect(() => {
    refresh().catch(console.error);
    const ws = openLiveSocket((data) => {
      if (data.event === "ups.sample") setUps((prev) => ({ ...prev, ...data.payload }));
      if (data.event === "run.event") {
        setEvents((prev) => [...prev.slice(-80), { id: Date.now(), ts: new Date().toISOString(), ...data.payload }]);
      }
      if (data.event === "hello") setUps((prev) => ({ ...prev, ...(data.payload?.ups || {}) }));
    });
    const poll = setInterval(() => refresh().catch(() => undefined), 8000);
    return () => {
      ws.close();
      clearInterval(poll);
    };
  }, []);

  const fleet = (ups.sources && ups.sources.length > 0 ? ups.sources : [ups]).filter((s) => s.source_id || s.source_name);
  const view = fleet.find((s) => s.source_id === (selectedId ?? ups.primary_id ?? ups.source_id)) || ups;

  useEffect(() => {
    const sid = selectedId ?? ups.primary_id ?? ups.source_id;
    if (!sid) return;
    api
      .get<Sample[]>(`/api/ups/history?hours=12&source_id=${sid}`)
      .then(setSamples)
      .catch(() => undefined);
  }, [selectedId, ups.primary_id, ups.source_id]);

  const onBattery = Boolean(view.on_battery);
  const mode =
    ups.power_mode && ups.power_mode !== "unknown"
      ? ups.power_mode
      : onBattery
        ? "on_battery"
        : view.status || ups.status || "unknown";

  async function simulate(event: string, extra: Record<string, unknown> = {}) {
    setBusy(event);
    try {
      const res = await api.post<{ snapshot: UpsStatus }>("/api/ups/simulate", { event, ...extra });
      setUps((prev) => ({ ...prev, ...res.snapshot, source_kind: prev.source_kind || "simulator" }));
    } finally {
      setBusy("");
    }
  }

  const nextSteps = useMemo(() => {
    const charge = ups.charge ?? 100;
    const kind = onBattery ? "shed" : "restore";
    return policies
      .filter((p) => p.enabled && p.kind === kind)
      .flatMap((p) => p.steps.filter((s) => s.enabled).map((s) => ({ ...s, playbook: p.name })))
      .sort((a, b) => a.order - b.order)
      .slice(0, 5);
  }, [policies, onBattery, ups.charge]);

  const chart = useMemo(() => {
    const pts = samples
      .filter((s) => s.charge != null && Number.isFinite(Number(s.charge)))
      .map((s) => ({ ts: new Date(s.ts).getTime(), charge: Number(s.charge) }))
      .filter((p) => Number.isFinite(p.ts));
    if (view.charge != null && Number.isFinite(Number(view.charge))) {
      pts.push({ ts: Date.now(), charge: Number(view.charge) });
    }
    if (pts.length === 1) {
      pts.unshift({ ts: pts[0].ts - 60_000, charge: pts[0].charge });
    }
    if (pts.length > 360) {
      const step = Math.ceil(pts.length / 360);
      return pts.filter((_, i) => i % step === 0 || i === pts.length - 1);
    }
    return pts;
  }, [samples, view.charge]);

  return (
    <div className="p-4 sm:p-6 space-y-6 min-w-0">
      <header className="flex flex-wrap items-end justify-between gap-3 sm:gap-4">
        <div className="min-w-0">
          <div className="text-[11px] uppercase tracking-[0.22em] text-slate-500">Control room</div>
          <h1 className="text-xl sm:text-2xl font-semibold break-words">
            {view.model || view.source_name || "EcoFlow Delta 3 Plus"}
            <span className="text-slate-500 font-normal text-sm sm:text-base block sm:inline sm:ml-3">
              {view.device || view.source_name}
            </span>
          </h1>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <ModePill mode={mode} connected={Boolean(view.connected) && !view.error} />
          {settings && !settings.live_actions && (
            <span className="text-xs px-2 py-1 rounded-full bg-amber/15 text-amber border border-amber/30">
              Dry-run mode — actions will not touch hosts
            </span>
          )}
          {settings?.engine_paused && (
            <span className="text-xs px-2 py-1 rounded-full bg-rose/15 text-rose">Engine paused</span>
          )}
          {ups.running_run_id ? (
            <button
              className="btn-danger"
              onClick={() => api.post("/api/runs/abort").then(() => refresh())}
            >
              Abort run #{ups.running_run_id}
            </button>
          ) : null}
        </div>
      </header>

      {fleet.length > 1 && (
        <div className="grid grid-cols-1 min-w-0 sm:grid-cols-2 lg:grid-cols-3 gap-3">
          {fleet.map((s) => {
            const active = (selectedId ?? ups.primary_id ?? ups.source_id) === s.source_id;
            return (
              <button
                key={s.source_id}
                onClick={() => setSelectedId(s.source_id ?? null)}
                className={`card p-4 text-left ${active ? "ring-1 ring-mint/50" : ""}`}
              >
                <div className="flex justify-between gap-2">
                  <div className="font-medium">{s.source_name || s.device || "UPS"}</div>
                  <span className={`text-xs ${s.on_battery ? "text-amber" : s.connected ? "text-mint" : "text-rose"}`}>
                    {s.on_battery ? "on battery" : s.connected ? "online" : "down"}
                  </span>
                </div>
                <div className="text-2xl mt-1">{s.charge != null ? `${Math.round(s.charge)}%` : "—"}</div>
                <div className="text-xs text-slate-500">
                  {s.watts != null ? `${Math.round(s.watts)} W` : ""} {s.source_kind}
                </div>
              </button>
            );
          })}
        </div>
      )}

      {view.error && (
        <div className="card px-4 py-3 text-sm text-rose border-rose/30 space-y-1">
          <div>UPS source error: {view.error}</div>
          {(view.error.includes("401") || view.error.toLowerCase().includes("unauthorized")) && (
            <div className="text-slate-300">
              PeaNUT&apos;s dashboard can be logged in while the API still rejects Blackstart. Edit the PeaNUT source
              in Settings and save the same username/password you use to sign into PeaNUT, then click Test.
            </div>
          )}
        </div>
      )}

      <div className="grid grid-cols-1 min-w-0 xl:grid-cols-[280px_1fr_320px] gap-5">
        <section className="card p-5 min-w-0">
          <BatteryRing charge={view.charge} onBattery={onBattery} />
          <div className="text-center text-sm text-slate-400 -mt-2">{statusLabel(view.status, onBattery)}</div>
          <div className="mt-4 grid grid-cols-2 gap-3 text-sm min-w-0">
            <Stat label="Runtime" value={formatRuntime(view.runtime_sec)} />
            <Stat
              label="Output"
              value={view.watts != null ? `${Math.round(view.watts)} W` : "Not reported"}
            />
            <Stat
              label="UPS load"
              value={view.load_pct != null ? `${Math.round(view.load_pct)}%` : "Not reported"}
            />
            <Stat
              label="Input"
              value={
                view.input_voltage != null
                  ? `${Math.round(view.input_voltage)} V`
                  : view.input_watts != null
                    ? `${Math.round(view.input_watts)} W`
                    : "Not reported"
              }
            />
          </div>
          {view.reported_keys && view.reported_keys.length > 0 && (
            <details className="mt-3 text-[11px] text-slate-500">
              <summary className="cursor-pointer">What PeaNUT actually sent</summary>
              <div className="mono mt-2 break-all">{view.reported_keys.join(", ")}</div>
            </details>
          )}
        </section>

        <section className="card p-5 min-h-[340px] min-w-0 overflow-hidden">
          <div className="flex justify-between items-center gap-2 mb-3 min-w-0">
            <h2 className="text-sm font-medium text-slate-300 shrink-0">Charge · last 12 hours</h2>
            <span className="text-[11px] text-slate-500 mono truncate min-w-0">{view.status_raw || "—"}</span>
          </div>
          <div className="h-64 relative min-w-0">
            {chart.length < 2 ? (
              <div className="absolute inset-0 grid place-items-center text-sm text-slate-500">
                Collecting charge samples…
              </div>
            ) : (
              <ResponsiveContainer width="100%" height="100%">
                <AreaChart data={chart}>
                  <defs>
                    <linearGradient id="g" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="0%" stopColor="#5ce1c5" stopOpacity={0.35} />
                      <stop offset="100%" stopColor="#5ce1c5" stopOpacity={0} />
                    </linearGradient>
                  </defs>
                  <XAxis
                    dataKey="ts"
                    type="number"
                    domain={["dataMin", "dataMax"]}
                    stroke="#334"
                    tick={{ fill: "#7b8", fontSize: 11 }}
                    tickFormatter={(v) => formatTime(v)}
                    minTickGap={40}
                  />
                  <YAxis domain={[0, 100]} stroke="#334" tick={{ fill: "#7b8", fontSize: 11 }} />
                  <Tooltip
                    contentStyle={{ background: "#121821", border: "1px solid #243040", borderRadius: 8 }}
                    labelFormatter={(v) => formatDateTime(Number(v))}
                    formatter={(value: number) => [`${Math.round(value)}%`, "Charge"]}
                  />
                  <Area type="monotone" dataKey="charge" stroke="#5ce1c5" fill="url(#g)" strokeWidth={2} />
                </AreaChart>
              </ResponsiveContainer>
            )}
          </div>
          {view.source_kind === "simulator" ? (
            <div className="mt-4 flex flex-wrap gap-2">
              <button className="btn-warn" disabled={!!busy} onClick={() => simulate("pull_plug")}>
                Pull the plug
              </button>
              <button className="btn-primary" disabled={!!busy} onClick={() => simulate("restore_grid")}>
                Restore grid
              </button>
              <button className="btn-ghost" onClick={() => simulate("set_charge", { charge: 80 })}>
                80%
              </button>
              <button className="btn-ghost" onClick={() => simulate("set_charge", { charge: 40 })}>
                40%
              </button>
              <button className="btn-ghost" onClick={() => simulate("set_charge", { charge: 15 })}>
                15%
              </button>
            </div>
          ) : (
            <p className="mt-4 text-xs text-slate-500">
              Simulator (fake EcoFlow) is in Settings → UPS sources. Enable the “EcoFlow simulator” source to rehearse
              shed/restore without pulling the real plug. Buttons appear here once that source is active.
            </p>
          )}
        </section>

        <section className="card p-5 min-w-0">
          <h2 className="text-sm font-medium text-slate-300 mb-3">
            {onBattery ? "Armed shed steps" : "Armed restore steps"}
          </h2>
          <ol className="space-y-3">
            {nextSteps.length === 0 && <li className="text-sm text-slate-500">No enabled playbook steps.</li>}
            {nextSteps.map((s) => (
              <li key={`${s.playbook}-${s.id}`} className="text-sm">
                <div className="flex justify-between gap-2 min-w-0">
                  <span className="min-w-0 break-words">{s.name}</span>
                  <span className="mono text-[11px] text-slate-500 shrink-0">
                    {describeTrigger(s.trigger)}
                  </span>
                </div>
                <div className="text-[11px] text-slate-500">
                  {s.playbook} · {s.action.type}
                </div>
              </li>
            ))}
          </ol>
        </section>
      </div>

      <section className="card p-5">
        <h2 className="text-sm font-medium text-slate-300 mb-3">Live log</h2>
        <div className="mono text-xs space-y-2 max-h-64 overflow-y-auto overflow-x-hidden">
          {events.length === 0 && <div className="text-slate-500">Waiting for events…</div>}
          {events.map((e) => (
            <div key={e.id} className="flex flex-col gap-0.5 sm:grid sm:grid-cols-[150px_60px_1fr] sm:gap-3">
              <div className="flex gap-2 sm:contents">
                <span className="text-slate-500 shrink-0">{formatDateTime(e.ts)}</span>
                <span className={e.level === "error" ? "text-rose" : e.level === "warn" ? "text-amber" : "text-mint"}>
                  {e.level}
                </span>
              </div>
              <span className="break-words">{e.message}</span>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}

function Stat({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-xl bg-ink-900/70 px-3 py-2">
      <div className="text-[10px] uppercase tracking-[0.16em] text-slate-500">{label}</div>
      <div className="text-base">{value}</div>
      {hint && <div className="text-[10px] text-slate-500 mt-1">{hint}</div>}
    </div>
  );
}

function ModePill({ mode, connected }: { mode: string; connected: boolean }) {
  const color = !connected
    ? "bg-rose/15 text-rose"
    : mode === "on_battery" || mode === "shedding"
      ? "bg-amber/15 text-amber"
      : "bg-mint/15 text-mint";
  return <span className={`text-xs px-2 py-1 rounded-full ${color}`}>{connected ? mode.replace("_", " ") : "disconnected"}</span>;
}

function describeTrigger(t: Policy["steps"][0]["trigger"]) {
  if (t.all) return "compound";
  if (t.type === "battery_lte") return `≤ ${t.value}%`;
  if (t.type === "battery_gte") return `≥ ${t.value}%`;
  if (t.type === "on_battery") return "on battery";
  if (t.type === "on_online") return "online";
  return t.type || "—";
}
