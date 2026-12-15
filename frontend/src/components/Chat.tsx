import { A2uiSurface, MarkdownContext } from "@a2ui/react";
import { renderMarkdown } from "@a2ui/markdown-it";
import type { SurfaceModel } from "@a2ui/web_core";
import { useEffect, useMemo, useRef, useState, type DragEvent, type KeyboardEvent } from "react";

import { upload } from "../lib/api";
import type { Entry } from "../lib/useConversation";
import { Markdown } from "./Markdown";

const ACCEPT = ".mp4,.mov,.jpg,.jpeg,.png,.mp3,.m4a,.wav,.aac";
const VIDEO = /\.(mp4|mov)$/i;

const SUGGESTIONS = [
  "Make a 30-second reel from my clips",
  "Which of my clips are strongest?",
  "Give me three ideas for the opening",
];

interface Props {
  sessionId: string | null;
  entries: Entry[];
  streaming: string;
  busy: boolean;
  surfaces: Map<string, SurfaceModel<never>>;
  error: string | null;
  onError: (message: string | null) => void;
  onSend: (text: string) => void;
}

export function Chat({ sessionId, entries, streaming, busy, surfaces, error, onError, onSend }: Props) {
  const end = useRef<HTMLDivElement>(null);
  const [dragging, setDragging] = useState(false);
  const [attached, setAttached] = useState<File[]>([]);
  const [uploading, setUploading] = useState(false);

  useEffect(() => {
    end.current?.scrollIntoView({ block: "end" });
  }, [entries, streaming, busy]);

  const attach = async (files: File[]) => {
    if (!sessionId || files.length === 0) return;
    onError(null);
    setUploading(true);
    try {
      await upload(sessionId, files);
      setAttached((a) => [...a, ...files]);
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setUploading(false);
    }
  };

  const onDrop = (event: DragEvent) => {
    event.preventDefault();
    setDragging(false);
    attach(Array.from(event.dataTransfer.files));
  };

  const submit = (text: string) => {
    const message = text.trim() || (attached.length ? "Here are my clips." : "");
    if (!message) return;
    onSend(message);
    setAttached([]);
  };

  const lastActivity = entries.reduce((n, e, i) => (e.type === "activity" ? i : n), -1);

  return (
    <section
      aria-label="Chat with the editor"
      className={`relative flex min-h-0 flex-1 flex-col ${dragging ? "bg-plate/60" : ""}`}
      onDragOver={(event) => {
        event.preventDefault();
        setDragging(true);
      }}
      onDragLeave={(event) => {
        if (event.currentTarget === event.target) setDragging(false);
      }}
      onDrop={onDrop}
    >
      <div className="flex-1 overflow-y-auto px-4 sm:px-6" data-testid="messages">
        <div className="mx-auto flex max-w-[44rem] flex-col gap-5 py-6">
          {entries.length === 0 && !busy && (
            <Welcome onPick={(text) => (attached.length ? submit(text) : onSend(text))} />
          )}
          <MarkdownContext.Provider value={renderMarkdown}>
            {entries.map((entry, i) => (
              <EntryView
                key={i}
                entry={entry}
                live={busy && i === lastActivity && i === entries.length - 1}
                surface={entry.type === "surface" ? surfaces.get(entry.surfaceId) : undefined}
              />
            ))}
          </MarkdownContext.Provider>
          {streaming && <Markdown text={streaming} className="text-ink" />}
          {busy && !streaming && entries[entries.length - 1]?.type !== "activity" && (
            <p className="thinking text-muted">Thinking</p>
          )}
          <div ref={end} />
        </div>
      </div>

      {dragging && (
        <div className="pointer-events-none absolute inset-3 grid place-items-center rounded-[28px] border-2 border-dashed border-basil text-lg font-semibold text-basil">
          Drop to upload
        </div>
      )}

      <Composer
        busy={busy}
        uploading={uploading}
        attached={attached}
        error={error}
        onAttach={attach}
        onSubmit={submit}
      />
    </section>
  );
}

function Welcome({ onPick }: { onPick: (text: string) => void }) {
  return (
    <div className="flex flex-col gap-4 py-10">
      <h2 className="text-4xl font-extrabold leading-tight tracking-tight sm:text-5xl">
        What are we making?
      </h2>
      <p className="max-w-prose text-lg text-muted">
        Attach the clips from a shoot and tell me about it: the place, the food, the mood. I'll cut a
        reel in CapCut, show you it on the right, and keep changing it until you're happy.
      </p>
      <ul className="flex flex-wrap gap-2">
        {SUGGESTIONS.map((s) => (
          <li key={s}>
            <button
              type="button"
              onClick={() => onPick(s)}
              className="rounded-full border border-rule bg-plate px-4 py-2 text-left hover:border-basil"
            >
              {s}
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

function EntryView({
  entry,
  live,
  surface,
}: {
  entry: Entry;
  live: boolean;
  surface?: SurfaceModel<never>;
}) {
  switch (entry.type) {
    case "user":
      return (
        <div className="flex flex-col items-end gap-2">
          {entry.files.length > 0 && (
            <ul className="flex flex-wrap justify-end gap-1.5 text-sm">
              {entry.files.map((f) => (
                <li key={f} className="rounded-full bg-plate px-3 py-1 text-muted">
                  {f}
                </li>
              ))}
            </ul>
          )}
          <p className="max-w-[85%] whitespace-pre-wrap rounded-[22px] rounded-br-md bg-basil px-4 py-2.5 text-white">
            {entry.text}
          </p>
        </div>
      );
    case "assistant":
      return <Markdown text={entry.text} className="text-ink" />;
    case "activity":
      return <Activity lines={entry.lines} live={live} />;
    case "surface":
      return surface ? (
        <div className="choice rounded-[22px] bg-plate p-4" data-surface={entry.surfaceId}>
          <A2uiSurface surface={surface} />
        </div>
      ) : null;
    case "error":
      return (
        <p role="alert" className="rounded-xl border border-rule bg-plate p-3 text-sm">
          Something went wrong: {entry.text}
        </p>
      );
  }
}

/** The tools the editor and its specialists used this turn, folded into one line. */
function Activity({ lines, live }: { lines: string[]; live: boolean }) {
  const latest = lines[lines.length - 1];
  return (
    <details className="activity group text-sm text-muted">
      <summary className="flex cursor-pointer list-none items-center gap-2">
        <span
          aria-hidden
          className={`inline-block h-2 w-2 rounded-full ${live ? "pulse bg-saffron" : "bg-rule"}`}
        />
        <span className={live ? "text-ink" : ""}>{live ? latest : `${lines.length} ${lines.length === 1 ? "step" : "steps"}`}</span>
        <span className="text-xs group-open:hidden">show</span>
      </summary>
      <ol className="mt-2 border-l-2 border-rule pl-4">
        {lines.map((line, i) => (
          <li key={i}>{line}</li>
        ))}
      </ol>
    </details>
  );
}

function Composer({
  busy,
  uploading,
  attached,
  error,
  onAttach,
  onSubmit,
}: {
  busy: boolean;
  uploading: boolean;
  attached: File[];
  error: string | null;
  onAttach: (files: File[]) => void;
  onSubmit: (text: string) => void;
}) {
  const [text, setText] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const canSend = !busy && !uploading && (text.trim().length > 0 || attached.length > 0);
  const send = () => {
    if (!canSend) return;
    onSubmit(text);
    setText("");
  };
  const onKey = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      send();
    }
  };

  return (
    <div className="border-t border-rule bg-porcelain px-4 pb-4 pt-3 sm:px-6">
      <div className="mx-auto max-w-[44rem]">
        {error && (
          <p role="alert" className="mb-2 text-sm text-ink">
            {error}
          </p>
        )}
        {(attached.length > 0 || uploading) && <Attachments files={attached} uploading={uploading} />}
        <div className="flex items-end gap-2 rounded-[26px] border border-rule bg-plate p-2 focus-within:border-basil">
          <button
            type="button"
            onClick={() => input.current?.click()}
            className="grid h-10 w-10 shrink-0 place-items-center rounded-full text-2xl leading-none text-basil hover:bg-porcelain"
            aria-label="Attach clips, stills or music"
          >
            +
          </button>
          <input
            ref={input}
            type="file"
            multiple
            accept={ACCEPT}
            className="sr-only"
            data-testid="file-input"
            onChange={(event) => {
              onAttach(Array.from(event.target.files ?? []));
              event.target.value = "";
            }}
          />
          <label className="sr-only" htmlFor="message">
            Message
          </label>
          <textarea
            id="message"
            rows={1}
            value={text}
            onChange={(event) => setText(event.target.value)}
            onKeyDown={onKey}
            placeholder={busy ? "The editor is working…" : "Message the editor"}
            className="max-h-48 min-h-10 flex-1 resize-none bg-transparent px-1 py-2 focus:outline-none"
            style={{ fieldSizing: "content" } as React.CSSProperties}
          />
          <button
            type="button"
            onClick={send}
            disabled={!canSend}
            className="h-10 shrink-0 rounded-full bg-basil px-5 font-bold text-white disabled:opacity-35"
          >
            Send
          </button>
        </div>
      </div>
    </div>
  );
}

/** Attached-but-unsent files: videos as tiny live 9:16 tiles, the rest as names. */
function Attachments({ files, uploading }: { files: File[]; uploading: boolean }) {
  const urls = useMemo(() => files.map((f) => (VIDEO.test(f.name) ? URL.createObjectURL(f) : null)), [files]);
  useEffect(() => () => urls.forEach((u) => u && URL.revokeObjectURL(u)), [urls]);
  return (
    <ul className="mb-2 flex gap-2 overflow-x-auto pb-1" aria-label="Attached files">
      {files.map((file, i) => (
        <li key={file.name} className="w-14 shrink-0">
          {urls[i] ? (
            <video
              src={urls[i] ?? undefined}
              muted
              loop
              playsInline
              autoPlay
              className="aspect-[9/16] w-full rounded-lg bg-ink object-cover"
            />
          ) : (
            <span className="grid aspect-[9/16] w-full place-items-center rounded-lg bg-plate text-[10px] text-muted">
              {file.name.split(".").pop()}
            </span>
          )}
          <span className="block truncate text-[10px] text-muted" title={file.name}>
            {file.name}
          </span>
        </li>
      ))}
      {uploading && <li className="self-center text-sm text-muted">Uploading…</li>}
    </ul>
  );
}
