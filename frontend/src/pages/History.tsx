import { Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../api";
import { ConfirmDialog } from "../confirm";
import { formatDateTime, formatTime } from "../time";
import type { Episode, Run, RunEvent } from "../types";

export function History() {
  const [runs, setRuns] = useState<Run[]>([]);
  const [episodes, setEpisodes] = useState<Episode[]>([]);
  const [detail, setDetail] = useState<(Run & { events: RunEvent[] }) | null>(null);
  const [confirmClear, setConfirmClear] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");

  async function load() {
    const [r, e] = await Promise.all([api.get<Run[]>("/api/runs"), api.get<Episode[]>("/api/episodes")]);
    setRuns(r);
    setEpisodes(e);
    if (r[0]) {
      const d = await api.get<Run & { events: RunEvent[] }>(`/api/runs/${r[0].id}`);
      setDetail(d);
    } else {
      setDetail(null);
    }
  }

  useEffect(() => {
    load().catch((e) => setErr(e instanceof Error ? e.message : "Failed to load"));
  }, []);

  async function openRun(id: number) {
    setDetail(await api.get<Run & { events: RunEvent[] }>(`/api/runs/${id}`));
  }

  async function clearHistory() {
    setBusy(true);
    setErr("");
    try {
      const res = await api.del<{ runs: number; events: number; episodes: number }>("/api/history");
      setConfirmClear(false);
      setMsg(
        `Cleared ${res.runs} run${res.runs === 1 ? "" : "s"}, ${res.events} log line${res.events === 1 ? "" : "s"}, ${res.episodes} episode${res.episodes === 1 ? "" : "s"}.`,
      );
      await load();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Clear failed");
    } finally {
      setBusy(false);
    }
  }

  const openEpisode = episodes.some((e) => e.status === "open");
  const empty = runs.length === 0 && episodes.length === 0;

  return (
    <div className="p-4 sm:p-6 space-y-6 min-w-0">
      <header className="flex flex-wrap justify-between gap-3">
        <div className="min-w-0">
          <div className="text-[11px] uppercase tracking-[0.22em] text-slate-500">Outages and executions</div>
          <h1 className="text-xl sm:text-2xl font-semibold">History</h1>
          <p className="text-sm text-slate-500 mt-1">
            Dry runs, live runs, and real outages land here. Tap a run to see every step.
          </p>
        </div>
        <button className="btn-danger" onClick={() => setConfirmClear(true)} disabled={busy || empty}>
          <Trash2 size={14} /> Clear history
        </button>
      </header>
      {msg && <div className="text-sm text-mint">{msg}</div>}
      {err && <div className="text-sm text-rose">{err}</div>}

      <section className="card p-5">
        <h2 className="font-medium mb-3">Outage episodes</h2>
        <div className="space-y-2 text-sm">
          {episodes.length === 0 && (
            <div className="text-slate-500">
              No real (or simulated) outages yet. An episode starts when the UPS goes on battery. To rehearse, enable
              the EcoFlow simulator in Settings and use Pull the plug on the Dashboard.
            </div>
          )}
          {episodes.map((e) => (
            <div key={e.id} className="flex flex-col sm:flex-row sm:justify-between gap-1 border-b border-white/5 py-2">
              <div className="break-words">
                #{e.id} · {e.cause} · {e.status}
              </div>
              <div className="text-slate-400 shrink-0">
                {formatDateTime(e.started_at)}
                {e.min_charge != null && <span className="ml-3">min {Math.round(e.min_charge)}%</span>}
              </div>
            </div>
          ))}
        </div>
      </section>

      <div className="grid grid-cols-1 min-w-0 lg:grid-cols-2 gap-5">
        <section className="card overflow-hidden">
          {runs.length === 0 ? (
            <div className="p-5 text-sm text-slate-500">
              No runs yet. Open Playbooks and click Dry run — a window will show each step, and the log will appear
              here.
            </div>
          ) : (
            <>
              <ul className="md:hidden divide-y divide-white/5">
                {runs.map((r) => (
                  <li key={r.id}>
                    <button
                      type="button"
                      onClick={() => openRun(r.id)}
                      className={`w-full text-left px-4 py-3 min-h-11 space-y-1 ${
                        detail?.id === r.id ? "bg-white/5" : ""
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span>
                          #{r.id} {r.dry_run && <span className="text-amber text-xs">dry</span>}
                        </span>
                        <span className={runStatusClass(r.status)}>{r.status}</span>
                      </div>
                      <div>{r.kind}</div>
                      <div className="text-slate-400">{formatDateTime(r.started_at)}</div>
                    </button>
                  </li>
                ))}
              </ul>
              <div className="hidden md:block overflow-x-auto">
                <table className="w-full min-w-[28rem] text-sm">
                  <thead className="text-left text-[11px] uppercase tracking-[0.16em] text-slate-500 bg-ink-900/60">
                    <tr>
                      <th className="px-4 py-3">Run</th>
                      <th>Kind</th>
                      <th>Status</th>
                      <th className="pr-4">When</th>
                    </tr>
                  </thead>
                  <tbody>
                    {runs.map((r) => (
                      <tr
                        key={r.id}
                        className={`border-t border-white/5 cursor-pointer hover:bg-white/5 ${
                          detail?.id === r.id ? "bg-white/5" : ""
                        }`}
                        onClick={() => openRun(r.id)}
                      >
                        <td className="px-4 py-3">
                          #{r.id} {r.dry_run && <span className="text-amber text-xs">dry</span>}
                        </td>
                        <td>{r.kind}</td>
                        <td className={runStatusClass(r.status)}>{r.status}</td>
                        <td className="text-slate-400 pr-4 whitespace-nowrap">{formatDateTime(r.started_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </section>
        <section className="card p-5">
          <h2 className="font-medium mb-3">{detail ? `Run #${detail.id}` : "No run selected"}</h2>
          <div className="mono text-xs space-y-2 max-h-[480px] overflow-y-auto overflow-x-hidden">
            {!detail && <div className="text-slate-500">Pick a run from the list.</div>}
            {detail?.events.map((e) => (
              <div key={e.id} className="break-words">
                <span className="text-slate-500">{formatTime(e.ts, true)} </span>
                <span className={e.level === "error" ? "text-rose" : "text-mint"}>{e.level}</span> {e.message}
              </div>
            ))}
          </div>
        </section>
      </div>
      {confirmClear && (
        <ConfirmDialog
          title="Clear all history?"
          body={
            `This deletes every run log and outage episode (${runs.length} run${runs.length === 1 ? "" : "s"}, ${episodes.length} episode${episodes.length === 1 ? "" : "s"}). The dashboard UPS chart is kept.` +
            (openEpisode
              ? "\n\nAn outage is still marked open. Restore will no longer remember what this outage stopped."
              : "")
          }
          confirmLabel="Clear history"
          busy={busy}
          onCancel={() => setConfirmClear(false)}
          onConfirm={() => void clearHistory()}
        />
      )}
    </div>
  );
}

function runStatusClass(status: string) {
  return status === "error" ? "text-rose" : status === "ok" ? "text-mint" : "";
}
