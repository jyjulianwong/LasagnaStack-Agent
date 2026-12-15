import { useRef, useState } from "react";

import { Chat } from "./components/Chat";
import { PreviewPanel } from "./components/PreviewPanel";
import { saveSettings } from "./lib/api";
import { useConversation } from "./lib/useConversation";

export default function App() {
  const chat = useConversation();
  const [showPreview, setShowPreview] = useState(false);

  return (
    <div className="flex h-dvh flex-col">
      <header className="flex items-center justify-between gap-3 border-b border-rule px-4 py-3 sm:px-6">
        <h1 className="text-2xl font-extrabold tracking-tight">LasagnaStack</h1>
        <nav className="flex items-center gap-1 text-sm font-semibold">
          <button
            type="button"
            className="rounded-full px-3 py-2 hover:bg-plate lg:hidden"
            onClick={() => setShowPreview((v) => !v)}
            aria-expanded={showPreview}
          >
            {showPreview ? "Chat" : "Preview"}
          </button>
          <SkillButton sessionId={chat.sessionId} onError={chat.setError} />
          <button
            type="button"
            className="rounded-full px-3 py-2 hover:bg-plate"
            onClick={() => chat.restart()}
          >
            New chat
          </button>
        </nav>
      </header>

      <main className="grid min-h-0 flex-1 lg:grid-cols-[minmax(0,1.35fr)_minmax(22rem,1fr)]">
        <div className={`min-h-0 flex-col ${showPreview ? "hidden lg:flex" : "flex"}`}>
          <Chat
            sessionId={chat.sessionId}
            entries={chat.entries}
            streaming={chat.streaming}
            busy={chat.busy}
            surfaces={chat.surfaces}
            error={chat.error}
            onError={chat.setError}
            onSend={chat.send}
          />
        </div>
        <div
          className={`min-h-0 border-l border-rule bg-plate/50 ${showPreview ? "block" : "hidden lg:block"}`}
        >
          <PreviewPanel preview={chat.preview} busy={chat.busy} />
        </div>
      </main>
    </div>
  );
}

/** The account skill (v1's skill file): style, title cards, CTA wording for every reel. */
function SkillButton({
  sessionId,
  onError,
}: {
  sessionId: string | null;
  onError: (message: string | null) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [skill, setSkill] = useState("");
  const save = async () => {
    if (!sessionId) return;
    try {
      await saveSettings(sessionId, { skill });
      dialog.current?.close();
    } catch (e) {
      onError((e as Error).message);
    }
  };
  return (
    <>
      <button
        type="button"
        className="rounded-full px-3 py-2 hover:bg-plate"
        onClick={() => dialog.current?.showModal()}
      >
        Account skill
      </button>
      <dialog
        ref={dialog}
        className="w-[min(40rem,calc(100vw-2rem))] rounded-[22px] bg-plate p-6 text-ink backdrop:bg-ink/40"
      >
        <h2 className="text-xl font-bold">Account skill</h2>
        <p className="mt-1 text-sm text-muted">
          Your account's house style: tone, title cards, colours, CTA wording. The editor follows it
          for every reel in this chat.
        </p>
        <textarea
          aria-label="Account skill"
          rows={12}
          value={skill}
          onChange={(event) => setSkill(event.target.value)}
          className="mt-4 w-full rounded-xl border border-rule bg-porcelain p-3 text-sm focus:border-basil focus:outline-none"
        />
        <div className="mt-4 flex justify-end gap-2">
          <button type="button" className="rounded-full px-4 py-2" onClick={() => dialog.current?.close()}>
            Cancel
          </button>
          <button type="button" className="rounded-full bg-basil px-5 py-2 font-bold text-white" onClick={save}>
            Save skill
          </button>
        </div>
      </dialog>
    </>
  );
}
