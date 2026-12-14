// The backend contract (src/lasagnastack_agent/web/app.py).

export type RunStatus = "running" | "waiting" | "done" | "failed";

export type StreamItem =
  | { kind: "a2ui"; message: Record<string, unknown> }
  | { kind: "status"; status: RunStatus };

export interface NewRun {
  files: File[];
  brief: string;
  name: string;
  skill: string;
}

export async function startRun(run: NewRun): Promise<string> {
  const form = new FormData();
  for (const file of run.files) form.append("files", file);
  form.append("brief", run.brief);
  form.append("name", run.name);
  form.append("skill", run.skill);
  const response = await fetch("/api/runs", { method: "POST", body: form });
  if (!response.ok) throw new Error(await errorText(response));
  return ((await response.json()) as { run_id: string }).run_id;
}

/** Follows a run's event stream; returns a function that stops following. */
export function followRun(
  runId: string,
  onItem: (item: StreamItem) => void,
  onClosed: () => void,
): () => void {
  const source = new EventSource(`/api/runs/${runId}/events`);
  source.onmessage = (event) => onItem(JSON.parse(event.data) as StreamItem);
  // The server ends the stream when the run finishes; don't let EventSource reconnect.
  source.onerror = () => {
    source.close();
    onClosed();
  };
  return () => source.close();
}

export async function sendAction(runId: string, action: unknown): Promise<void> {
  const response = await fetch(`/api/runs/${runId}/actions`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(action),
  });
  if (!response.ok) throw new Error(await errorText(response));
}

async function errorText(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown };
    if (typeof body.detail === "string") return body.detail;
  } catch {
    // Fall through to the status line.
  }
  return `${response.status} ${response.statusText}`;
}
