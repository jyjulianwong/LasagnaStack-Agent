import { A2uiSurface, MarkdownContext } from "@a2ui/react";
import { renderMarkdown } from "@a2ui/markdown-it";
import { MessageProcessor } from "@a2ui/web_core";
import { basicCatalog } from "@a2ui/web_core/catalogs/basic/v1";
import { useEffect, useState } from "react";

import { followRun, sendAction, type RunStatus } from "../lib/api";

// Whatever order surfaces arrive in, show them as the run unfolds.
const ORDER = ["review", "result", "progress"];

interface Props {
  runId: string;
  onStatus: (status: RunStatus) => void;
}

/** Renders the A2UI surfaces the backend streams for one run, and sends back actions. */
export function AgentStage({ runId, onStatus }: Props) {
  const [actionError, setActionError] = useState<string | null>(null);
  const [processor] = useState(
    () =>
      new MessageProcessor([basicCatalog], async (action) => {
        setActionError(null);
        try {
          await sendAction(runId, action);
        } catch (error) {
          setActionError((error as Error).message);
        }
      }),
  );
  const [surfaces, setSurfaces] = useState(() => Array.from(processor.model.surfacesMap.values()));

  useEffect(() => {
    const sync = () => setSurfaces(Array.from(processor.model.surfacesMap.values()));
    const created = processor.onSurfaceCreated(sync);
    const deleted = processor.onSurfaceDeleted(sync);
    const stop = followRun(
      runId,
      (item) => {
        if (item.kind === "status") onStatus(item.status);
        else processor.processMessages([item.message as never]);
      },
      () => undefined,
    );
    return () => {
      stop();
      created.unsubscribe();
      deleted.unsubscribe();
    };
  }, [processor, runId, onStatus]);

  const ordered = [...surfaces].sort((a, b) => ORDER.indexOf(a.id) - ORDER.indexOf(b.id));

  return (
    <MarkdownContext.Provider value={renderMarkdown}>
      <div className="stage flex flex-col gap-6" data-testid="stage">
        {actionError && (
          <p role="alert" className="rounded-xl bg-plate p-3 text-sm">
            {actionError}
          </p>
        )}
        {ordered.map((surface) => (
          <section
            key={surface.id}
            data-surface={surface.id}
            className={`rounded-[22px] bg-plate p-5 ${
              surface.id === "review" ? "ring-4 ring-saffron" : ""
            }`}
          >
            <A2uiSurface surface={surface} />
          </section>
        ))}
      </div>
    </MarkdownContext.Provider>
  );
}
