import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { ConfirmDialog } from "../../../components/ConfirmDialog";
import { Button, Card } from "../../../components/ui";
import { overlayEngine, type PassAction, type PassInfo } from "../../../overlayEngineApi";
import { formatRelative } from "../../../runs";
import { useOverlayPasses } from "../../../useOverlayPasses";

function countSummary(counts: Record<string, number>): string {
  let drawn = 0;
  const parts: string[] = [];
  for (const [kind, n] of Object.entries(counts)) {
    if (kind === "draw" || kind === "redraw" || kind === "replaced") drawn += n;
    else if (kind === "skip") parts.push(`${n} up to date`);
    else if (kind === "excluded") parts.push(`${n} in Maintainerr`);
    else if (kind === "restore") parts.push(`${n} restored`);
    else if (kind === "unchanged") parts.push(`${n} unchanged`);
    else if (kind === "error") parts.push(`${n} failed`);
  }
  const head = drawn > 0 ? [`${drawn} drawn`] : [];
  return [...head, ...parts].join(", ");
}

function finishedLabel(when: number): string {
  return formatRelative(new Date(when * 1000).toISOString());
}

function ProgressBar({ done, total }: { done: number; total: number }) {
  return (
    <span className="block h-2 w-full overflow-hidden rounded-full bg-border-strong" role="progressbar" aria-valuenow={done} aria-valuemax={total}>
      <span className="block h-full rounded-full bg-accent transition-[width]" style={{ width: total > 0 ? `${Math.min(100, (done / total) * 100)}%` : "0%" }} />
    </span>
  );
}

function LastPass({ pass }: { pass: PassInfo }) {
  const when = pass.finished_at;
  const summary = countSummary(pass.counts);
  return (
    <div className="flex flex-col gap-1 text-sm">
      {when != null && <p className="text-muted">Last pass {finishedLabel(when)}</p>}
      {pass.error && <p className="text-err">{pass.error}</p>}
      {summary && <p>{summary}</p>}
      {pass.errors.length > 0 && (
        <details>
          <summary className="cursor-pointer text-muted hover:text-text">Errors ({pass.errors.length})</summary>
          <ul className="mt-1 list-inside list-disc text-xs text-muted">
            {pass.errors.map((line, index) => (
              <li key={`${index}:${line}`}>{line}</li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

type ConfirmKind = { action: PassAction; title: string; confirm: string; danger?: boolean; body: string };

const CONFIRM: Record<PassAction, ConfirmKind> = {
  apply: {
    action: "apply",
    title: "Apply to library",
    confirm: "Apply to library",
    body: "Every poster in this library will be uploaded to Plex with the saved style.",
  },
  redraw: {
    action: "redraw",
    title: "Redraw all posters",
    confirm: "Redraw all",
    body: "Every poster in this library will be uploaded to Plex with the style, including ones that are already up to date.",
  },
  restore: {
    action: "restore",
    title: "Restore all originals",
    confirm: "Restore all",
    danger: true,
    body: "Every original poster will go back to Plex and Studio will stop keeping this library drawn.",
  },
};

export function LibraryPassPanel({ library }: { library: string }) {
  const queryClient = useQueryClient();
  const passes = useOverlayPasses();
  const libraryStyle = useQuery({ queryKey: ["overlay-engine", "library-style", library], queryFn: () => overlayEngine.library.style(library) });
  const [confirm, setConfirm] = useState<ConfirmKind | null>(null);
  const [alert, setAlert] = useState<string | null>(null);

  const wasCurrent = useRef(false);
  const prevFinishedAt = useRef<number | null | undefined>(undefined);
  useEffect(() => {
    const runningHere = passes.data?.current?.library === library;
    if (wasCurrent.current && !runningHere) {
      void queryClient.invalidateQueries({ queryKey: ["overlay-engine", "posters", library] });
    }
    wasCurrent.current = runningHere;

    const finishedAt = passes.data?.last[library]?.finished_at ?? null;
    if (prevFinishedAt.current === undefined) {
      prevFinishedAt.current = finishedAt;
      return;
    }
    if (finishedAt !== prevFinishedAt.current) {
      prevFinishedAt.current = finishedAt;
      void queryClient.invalidateQueries({ queryKey: ["overlay-engine", "posters", library] });
    }
  }, [passes.data?.current, passes.data?.last, library, queryClient]);

  const start = useMutation({
    mutationFn: (action: PassAction) => overlayEngine.startPass(library, action),
    onSuccess: (data) => {
      queryClient.setQueryData(["overlay-engine", "passes"], data);
      setConfirm(null);
      setAlert(null);
    },
    onError: (error) => {
      setConfirm(null);
      setAlert(error.message);
    },
  });

  const dialog =
    confirm &&
    createPortal(
      <ConfirmDialog
        title={confirm.title}
        confirm={confirm.confirm}
        danger={confirm.danger}
        busy={start.isPending}
        onCancel={() => setConfirm(null)}
        onConfirm={() => start.mutate(confirm.action)}
      >
        <p>{confirm.body}</p>
        {confirm.action !== "restore" && <p className="mt-2 text-warn">This changes posters in Plex.</p>}
      </ConfirmDialog>,
      document.body,
    );

  if (!passes.data) {
    return (
      <Card title="Library">
        <p className="text-sm text-muted">{passes.isError ? passes.error.message : "Loading…"}</p>
      </Card>
    );
  }

  const drawn = passes.data.drawn.includes(library);
  const current = passes.data.current?.library === library ? passes.data.current : null;
  const waiting = passes.data.waiting.find((pass) => pass.library === library) ?? null;
  const last = passes.data.last[library] ?? null;
  const styleSaved = libraryStyle.data?.saved ?? false;
  const busy = current !== null || waiting !== null;

  return (
    <Card title="Library">
      {drawn ? (
        <p className="text-sm">Studio keeps {library} drawn: new imports and a nightly check redraw it.</p>
      ) : (
        <p className="text-sm">Studio hasn't drawn {library} yet.</p>
      )}

      {current && (
        <div className="mt-3 flex flex-col gap-2">
          <p className="text-sm">
            {current.reason}: {current.done} of {current.total}
          </p>
          <ProgressBar done={current.done} total={current.total} />
        </div>
      )}

      {!current && waiting && <p className="mt-3 text-sm text-muted">Waiting: {waiting.reason}</p>}

      <div className="mt-4 flex flex-wrap gap-2">
        {!drawn ? (
          <Button
            variant="primary"
            disabled={libraryStyle.isPending || !styleSaved || busy || start.isPending}
            title={libraryStyle.data && !styleSaved ? "Save a style first" : undefined}
            onClick={() => setConfirm(CONFIRM.apply)}
          >
            Apply to library
          </Button>
        ) : (
          <>
            <Button disabled={busy || start.isPending} onClick={() => setConfirm(CONFIRM.redraw)}>
              Redraw all
            </Button>
            <Button disabled={busy || start.isPending} onClick={() => setConfirm(CONFIRM.restore)}>
              Restore all
            </Button>
          </>
        )}
      </div>
      {!drawn && libraryStyle.data && !styleSaved && <p className="mt-2 text-xs text-muted">Save a style first</p>}

      {alert && (
        <p role="alert" className="mt-3 text-sm text-err">
          {alert}
        </p>
      )}

      {last && last.finished_at != null && !current && (
        <div className="mt-4 border-t border-border pt-4">
          <LastPass pass={last} />
        </div>
      )}

      {dialog}
    </Card>
  );
}