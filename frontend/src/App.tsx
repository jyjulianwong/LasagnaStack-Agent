import { useCallback, useState } from "react";

import { AgentStage } from "./components/AgentStage";
import { ShootForm } from "./components/ShootForm";
import { startRun, type NewRun, type RunStatus } from "./lib/api";

const STATUS_TEXT: Record<RunStatus, string> = {
  running: "The agents are editing",
  waiting: "Your turn: review the cut",
  done: "Saved to CapCut",
  failed: "The run failed",
};

export default function App() {
  const [runId, setRunId] = useState<string | null>(null);
  const [status, setStatus] = useState<RunStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const onStatus = useCallback((next: RunStatus) => setStatus(next), []);

  const submit = async (run: NewRun) => {
    setError(null);
    setStarting(true);
    try {
      setRunId(await startRun(run));
      setStatus("running");
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setStarting(false);
    }
  };

  const busy = starting || status === "running" || status === "waiting";

  return (
    <div className="mx-auto flex min-h-screen max-w-6xl flex-col px-4 pb-16 sm:px-8">
      <header className="flex flex-wrap items-end justify-between gap-4 py-8">
        <h1 className="text-4xl font-extrabold leading-none tracking-tight sm:text-5xl">
          LasagnaStack
          <span className="block text-lg font-medium tracking-normal text-muted sm:text-xl">
            Raw clips in, a CapCut draft out.
          </span>
        </h1>
        {status && (
          <p
            aria-live="polite"
            className={`rounded-full px-4 py-2 font-semibold ${
              status === "waiting" ? "bg-saffron text-ink" : "bg-plate text-ink"
            }`}
          >
            {STATUS_TEXT[status]}
          </p>
        )}
      </header>

      <main className="grid gap-10 lg:grid-cols-[minmax(0,5fr)_minmax(0,6fr)]">
        <section aria-labelledby="shoot-heading">
          <h2 id="shoot-heading" className="mb-4 text-2xl font-bold">
            The shoot
          </h2>
          <ShootForm busy={busy} error={error} onSubmit={submit} />
        </section>
        <section aria-labelledby="edit-heading">
          <h2 id="edit-heading" className="mb-4 text-2xl font-bold">
            The edit
          </h2>
          {runId ? (
            <AgentStage key={runId} runId={runId} onStatus={onStatus} />
          ) : (
            <p className="max-w-prose text-muted">
              Add your clips and a brief. The agents analyse the footage, cut it, watch their
              own cut and fix it, then stop for your review before they style it and save it to
              CapCut.
            </p>
          )}
        </section>
      </main>
    </div>
  );
}
