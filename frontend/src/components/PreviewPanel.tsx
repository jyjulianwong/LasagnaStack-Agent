import type { Preview } from "../lib/api";

/** The current cut: a phone-shaped player, then the timeline as proportional blocks. */
export function PreviewPanel({ preview, busy }: { preview: Preview | null; busy: boolean }) {
  const total = preview?.duration_s || 1;
  return (
    <aside aria-label="Preview" className="flex h-full flex-col items-center gap-5 overflow-y-auto px-6 py-6">
      <div className="phone relative w-full max-w-[19rem]">
        {preview?.url ? (
          <video
            key={preview.url}
            src={preview.url}
            controls
            playsInline
            loop
            className="aspect-[9/16] w-full rounded-[30px] bg-ink object-contain"
            data-testid="preview-video"
          />
        ) : (
          <div className="grid aspect-[9/16] w-full place-items-center rounded-[30px] bg-ink p-8 text-center text-white/70">
            Your cut will play here.
          </div>
        )}
        {busy && preview?.url && (
          <span className="absolute left-1/2 top-3 -translate-x-1/2 rounded-full bg-saffron px-3 py-1 text-xs font-semibold text-ink">
            Editing…
          </span>
        )}
      </div>

      {preview && (
        <div className="w-full max-w-[26rem]">
          <div className="flex items-baseline justify-between gap-3">
            <h2 className="truncate text-xl font-bold">{preview.name}</h2>
            <span className="shrink-0 tabular-nums text-muted">{preview.duration_s.toFixed(1)}s</span>
          </div>

          <ol className="mt-3 flex h-10 w-full gap-[3px]" aria-label="Timeline">
            {preview.clips.map((clip) => (
              <li
                key={clip.index}
                title={`${clip.source}, ${clip.duration_s.toFixed(1)}s${clip.caption ? `: “${clip.caption}”` : ""}`}
                style={{ flexGrow: clip.duration_s / total, flexBasis: 0 }}
                className={`grid min-w-[14px] place-items-center rounded-md text-xs font-bold text-white ${
                  clip.index % 2 ? "bg-basil-soft" : "bg-basil"
                }`}
              >
                {clip.index + 1}
              </li>
            ))}
          </ol>

          <ul className="mt-4 flex flex-col text-sm">
            {preview.clips.map((clip) => (
              <li key={clip.index} className="flex gap-3 border-b border-rule py-1.5">
                <span className="w-5 shrink-0 font-bold text-basil">{clip.index + 1}</span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate">{clip.source}</span>
                  {clip.caption && <span className="block truncate text-muted">“{clip.caption}”</span>}
                </span>
                <span className="shrink-0 tabular-nums text-muted">{clip.duration_s.toFixed(1)}s</span>
              </li>
            ))}
          </ul>

          {(preview.overlays.length > 0 || preview.audio.length > 0) && (
            <p className="mt-3 text-sm text-muted">
              {preview.overlays.length > 0 && <>Text over the reel: {preview.overlays.join(", ")}. </>}
              {preview.audio.length > 0 && <>Music: {preview.audio.join(", ")}.</>}
            </p>
          )}

          <p className="mt-4 text-sm">
            {preview.saved_path ? (
              <>
                In CapCut as <strong>{preview.saved_path.split("/").pop()}</strong>
              </>
            ) : (
              <span className="text-muted">Not in CapCut yet: ask the editor to save it.</span>
            )}
          </p>
        </div>
      )}
    </aside>
  );
}
