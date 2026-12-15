import { MessageProcessor, type SurfaceModel } from "@a2ui/web_core";
import { basicCatalog } from "@a2ui/web_core/catalogs/basic/v1";
import { useCallback, useEffect, useRef, useState } from "react";

import {
  follow,
  newSession,
  sendAction,
  sendMessage,
  sessionExists,
  type Item,
  type Preview,
} from "./api";

export type Entry =
  | { type: "user"; text: string; files: string[] }
  | { type: "assistant"; text: string }
  | { type: "activity"; lines: string[] }
  | { type: "surface"; surfaceId: string }
  | { type: "error"; text: string };

const STORAGE_KEY = "lasagnastack.session";

function remembered(): string | null {
  try {
    return localStorage.getItem(STORAGE_KEY);
  } catch {
    return null;
  }
}

function remember(id: string | null) {
  try {
    if (id) localStorage.setItem(STORAGE_KEY, id);
    else localStorage.removeItem(STORAGE_KEY);
  } catch {
    // Private mode: the conversation just won't survive a reload.
  }
}

/** One conversation with the editor: transcript, streaming reply, A2UI surfaces, preview. */
export function useConversation() {
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [entries, setEntries] = useState<Entry[]>([]);
  const [streaming, setStreaming] = useState("");
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [surfaces, setSurfaces] = useState<Map<string, SurfaceModel<never>>>(new Map());
  const processor = useRef<MessageProcessor<never> | null>(null);

  // Start (or resume) a conversation.
  const start = useCallback(async (fresh: boolean) => {
    setError(null);
    let id = fresh ? null : remembered();
    if (id && !(await sessionExists(id))) id = null;
    if (!id) id = await newSession();
    remember(id);
    setEntries([]);
    setStreaming("");
    setPreview(null);
    setBusy(false);
    setSessionId(id);
  }, []);

  useEffect(() => {
    start(false).catch((e: Error) => setError(e.message));
  }, [start]);

  // Follow it.
  useEffect(() => {
    if (!sessionId) return;
    const id = sessionId;
    const proc = new MessageProcessor([basicCatalog], async (action) => {
      try {
        await sendAction(id, action);
      } catch (e) {
        setError((e as Error).message);
      }
    });
    processor.current = proc as MessageProcessor<never>;
    const sync = () => setSurfaces(new Map(proc.model.surfacesMap as Map<string, SurfaceModel<never>>));
    const created = proc.onSurfaceCreated(sync);
    const deleted = proc.onSurfaceDeleted(sync);

    const onItem = (item: Item) => {
      switch (item.kind) {
        case "user":
          setEntries((e) => [...e, { type: "user", text: item.text, files: item.files }]);
          break;
        case "assistant":
          setStreaming("");
          setEntries((e) => [...e, { type: "assistant", text: item.text }]);
          break;
        case "delta":
          setStreaming((s) => s + item.text);
          break;
        case "activity":
          setEntries((e) => {
            const last = e[e.length - 1];
            if (last?.type === "activity") {
              return [...e.slice(0, -1), { type: "activity", lines: [...last.lines, item.text] }];
            }
            return [...e, { type: "activity", lines: [item.text] }];
          });
          break;
        case "a2ui": {
          proc.processMessages([item.message as never]);
          const created = (item.message as { createSurface?: { surfaceId: string } }).createSurface;
          if (created) setEntries((e) => [...e, { type: "surface", surfaceId: created.surfaceId }]);
          break;
        }
        case "preview":
          setPreview(item);
          break;
        case "error":
          setEntries((e) => [...e, { type: "error", text: item.text }]);
          break;
        case "status":
          setBusy(item.busy);
          if (!item.busy) setStreaming("");
          break;
        case "files":
          break; // Shown with the message they were sent with.
      }
    };
    const stop = follow(id, onItem);
    return () => {
      stop();
      created.unsubscribe();
      deleted.unsubscribe();
      proc.dispose();
    };
  }, [sessionId]);

  const send = useCallback(
    async (text: string) => {
      if (!sessionId) return;
      setError(null);
      try {
        await sendMessage(sessionId, text);
      } catch (e) {
        setError((e as Error).message);
      }
    },
    [sessionId],
  );

  return {
    sessionId,
    entries,
    streaming,
    busy,
    preview,
    error,
    setError,
    surfaces,
    send,
    restart: () => start(true).catch((e: Error) => setError(e.message)),
  };
}
