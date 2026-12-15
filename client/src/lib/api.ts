// The backend contract (src/lasagnastack_agent/server/app.py).

export interface PreviewClip {
  index: number;
  source: string;
  start_s: number;
  duration_s: number;
  caption: string | null;
  transition: string;
}

export interface Preview {
  url: string | null;
  name: string;
  duration_s: number;
  clips: PreviewClip[];
  overlays: string[];
  audio: string[];
  saved_path: string | null;
}

export type Item =
  | { kind: "user"; text: string; files: string[] }
  | { kind: "files"; names: string[] }
  | { kind: "assistant"; text: string }
  | { kind: "delta"; text: string }
  | { kind: "activity"; text: string; agent?: string; tool?: string }
  | { kind: "a2ui"; message: Record<string, unknown> }
  | ({ kind: "preview" } & Preview)
  | { kind: "error"; text: string }
  | { kind: "status"; busy: boolean };

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  if (!response.ok) throw new Error(await errorText(response));
  return (await response.json()) as T;
}

const json = (body: unknown): RequestInit => ({
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const newSession = async (): Promise<string> =>
  (await call<{ session_id: string }>("/api/sessions", { method: "POST", ...json({}) })).session_id;

/** False once the server has restarted (conversations live in its memory). */
export async function sessionExists(id: string): Promise<boolean> {
  return (await fetch(`/api/sessions/${id}`)).ok;
}

export const saveSettings = (id: string, settings: { skill?: string; name?: string }) =>
  call(`/api/sessions/${id}/settings`, { method: "PUT", ...json(settings) });

export async function upload(id: string, files: File[]): Promise<string[]> {
  const form = new FormData();
  for (const file of files) form.append("files", file);
  return (await call<{ names: string[] }>(`/api/sessions/${id}/files`, { method: "POST", body: form }))
    .names;
}

export const sendMessage = (id: string, text: string) =>
  call(`/api/sessions/${id}/messages`, { method: "POST", ...json({ text }) });

export const sendAction = (id: string, action: unknown) =>
  call(`/api/sessions/${id}/actions`, { method: "POST", ...json(action) });

/** Follows a conversation: its transcript first, then live. Returns a stop function. */
export function follow(id: string, onItem: (item: Item) => void): () => void {
  const source = new EventSource(`/api/sessions/${id}/events`);
  source.onmessage = (event) => onItem(JSON.parse(event.data) as Item);
  return () => source.close();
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
