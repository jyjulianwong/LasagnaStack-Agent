import { useEffect, useId, useMemo, useRef, useState, type DragEvent } from "react";

import type { NewRun } from "../lib/api";

const VIDEO = /\.(mp4|mov)$/i;
const ACCEPT = ".mp4,.mov,.jpg,.jpeg,.png,.mp3,.m4a,.wav,.aac";

interface Props {
  busy: boolean;
  error: string | null;
  onSubmit: (run: NewRun) => void;
}

export function ShootForm({ busy, error, onSubmit }: Props) {
  const [files, setFiles] = useState<File[]>([]);
  const [brief, setBrief] = useState("");
  const [name, setName] = useState("");
  const [skill, setSkill] = useState("");
  const [dragging, setDragging] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const ids = { name: useId(), brief: useId(), skill: useId() };

  const add = (incoming: FileList | null) => {
    if (!incoming) return;
    const seen = new Set(files.map((f) => f.name));
    setFiles([...files, ...Array.from(incoming).filter((f) => !seen.has(f.name))]);
  };
  const onDrop = (event: DragEvent) => {
    event.preventDefault();
    setDragging(false);
    add(event.dataTransfer.files);
  };

  const videos = files.filter((f) => VIDEO.test(f.name));
  const others = files.filter((f) => !VIDEO.test(f.name));
  const ready = videos.length > 0 && brief.trim().length > 0 && !busy;

  return (
    <form
      className="flex flex-col gap-6"
      onSubmit={(event) => {
        event.preventDefault();
        if (ready) onSubmit({ files, brief, name, skill });
      }}
    >
      <div
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
        className={`rounded-[22px] border-2 border-dashed p-4 transition-colors ${
          dragging ? "border-basil bg-plate" : "border-rule"
        }`}
      >
        {videos.length > 0 ? (
          <ClipStrip files={videos} onRemove={(f) => setFiles(files.filter((x) => x !== f))} />
        ) : (
          <p className="px-2 py-8 text-center text-muted">
            Drop the clips from one shoot here. Stills and a music track are welcome too.
          </p>
        )}
        {others.length > 0 && (
          <ul className="mt-3 flex flex-wrap gap-2 text-sm">
            {others.map((f) => (
              <li key={f.name} className="rounded-full bg-plate px-3 py-1">
                {f.name}{" "}
                <button
                  type="button"
                  className="text-muted hover:text-ink"
                  aria-label={`Remove ${f.name}`}
                  onClick={() => setFiles(files.filter((x) => x !== f))}
                >
                  ×
                </button>
              </li>
            ))}
          </ul>
        )}
        <div className="mt-3 text-center">
          <button
            type="button"
            className="rounded-full px-4 py-2 font-medium text-basil underline-offset-4 hover:underline"
            onClick={() => input.current?.click()}
          >
            {files.length ? "Add more files" : "Choose files"}
          </button>
          <input
            ref={input}
            type="file"
            multiple
            accept={ACCEPT}
            className="sr-only"
            data-testid="file-input"
            onChange={(event) => {
              add(event.target.files);
              event.target.value = "";
            }}
          />
        </div>
      </div>

      <label className="flex flex-col gap-1" htmlFor={ids.brief}>
        <span className="font-semibold">Brief</span>
        <span className="text-sm text-muted">
          The place, what you ordered, scores, the mood you want, anything the edit must include.
        </span>
        <textarea
          id={ids.brief}
          required
          rows={5}
          value={brief}
          onChange={(event) => setBrief(event.target.value)}
          className="rounded-xl border border-rule bg-plate p-3 focus:border-basil focus:outline-none"
        />
      </label>

      <label className="flex flex-col gap-1" htmlFor={ids.name}>
        <span className="font-semibold">Project name</span>
        <input
          id={ids.name}
          value={name}
          placeholder="Shown in CapCut, e.g. Hana Don"
          onChange={(event) => setName(event.target.value)}
          className="rounded-xl border border-rule bg-plate p-3 focus:border-basil focus:outline-none"
        />
      </label>

      <details className="group">
        <summary className="cursor-pointer font-semibold">Account skill (optional)</summary>
        <label className="mt-2 flex flex-col gap-1" htmlFor={ids.skill}>
          <span className="text-sm text-muted">
            Paste a LasagnaStack skill file: your account's style, title cards, CTA wording.
          </span>
          <textarea
            id={ids.skill}
            rows={6}
            value={skill}
            onChange={(event) => setSkill(event.target.value)}
            className="rounded-xl border border-rule bg-plate p-3 font-[inherit] text-sm focus:border-basil focus:outline-none"
          />
        </label>
      </details>

      {error && (
        <p role="alert" className="rounded-xl bg-plate p-3 text-sm">
          {error}
        </p>
      )}

      <button
        type="submit"
        disabled={!ready}
        className="rounded-full bg-basil px-6 py-3 text-lg font-bold text-white disabled:cursor-not-allowed disabled:opacity-40"
      >
        {busy ? "Editing…" : "Edit the reel"}
      </button>
    </form>
  );
}

/** Every uploaded clip as a live, muted 9:16 tile: the shoot at a glance. */
function ClipStrip({ files, onRemove }: { files: File[]; onRemove: (file: File) => void }) {
  const urls = useMemo(() => files.map((f) => URL.createObjectURL(f)), [files]);
  useEffect(() => () => urls.forEach((u) => URL.revokeObjectURL(u)), [urls]);
  const reduceMotion =
    typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  return (
    <ul className="flex gap-3 overflow-x-auto pb-2" aria-label="Clips">
      {files.map((file, i) => (
        <li key={file.name} className="relative w-24 shrink-0 sm:w-28">
          <video
            src={urls[i]}
            muted
            loop
            playsInline
            autoPlay={!reduceMotion}
            className="aspect-[9/16] w-full rounded-2xl bg-ink object-cover"
          />
          <span className="mt-1 block truncate text-xs text-muted" title={file.name}>
            {file.name}
          </span>
          <button
            type="button"
            aria-label={`Remove ${file.name}`}
            onClick={() => onRemove(file)}
            className="absolute right-1 top-1 h-7 w-7 rounded-full bg-plate/90 text-sm font-bold"
          >
            ×
          </button>
        </li>
      ))}
    </ul>
  );
}
