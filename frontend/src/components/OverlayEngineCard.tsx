// Settings → General: which engine draws every library's overlays, and the switch between them (overlay engine plan, 3.5).
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { overlayEngine, type EngineName, type EngineStatus } from "../overlayEngineApi";
import { plural } from "../libraries";
import { useOverlayEngine } from "../useOverlayEngine";
import { ConfirmDialog } from "./ConfirmDialog";
import { Button, Card } from "./ui";

const NAMES: Record<EngineName, string> = { kometa: "Kometa", studio: "Starr Studio" };

function Warning({ target, status }: { target: EngineName; status: EngineStatus }) {
  const libraries = status.kometa_libraries.join(", ");
  if (target === "studio") {
    return (
      <>
        <p>
          <strong>Every poster goes back to its original</strong> until you apply a Starr Studio style to a library on the Overlays page.
        </p>
        {status.kometa_libraries.length > 0 && (
          <p>
            Kometa runs once now to take its overlays off {libraries}. Its overlay settings are kept, so switching back brings them back.
          </p>
        )}
        <p>While Starr Studio draws, Kometa runs no overlays at all, and Kometa's overlay schedules are paused until you switch back.</p>
      </>
    );
  }
  return (
    <>
      <p>
        <strong>Every poster goes back to its original</strong>
        {status.studio_posters > 0 && <> ({plural(status.studio_posters, "poster")} Starr Studio drew)</>}, then Kometa draws its overlays again.
      </p>
      <p>Your Starr Studio styles are kept.</p>
    </>
  );
}

function Progress({ status }: { status: EngineStatus }) {
  if (!status.switching_to) return null;
  if (status.error) return null;
  if (status.step === "restoring") {
    return (
      <p role="status" className="text-sm">
        Putting Starr Studio's posters back{status.total > 0 && `: ${status.done} of ${status.total}`}…
      </p>
    );
  }
  return (
    <p role="status" className="text-sm">
      Kometa is putting its original posters back
      {status.run_id !== null && (
        <>
          {" "}
          (<Link className="underline" to={`/activity/queue/${status.run_id}`}>run #{status.run_id}</Link>)
        </>
      )}
      . Starr Studio takes over when it finishes.
    </p>
  );
}

export function OverlayEngineCard() {
  const queryClient = useQueryClient();
  const engine = useOverlayEngine();
  const [confirm, setConfirm] = useState<EngineName | null>(null);
  const start = useMutation({
    mutationFn: overlayEngine.switchEngine,
    onSuccess: (data) => {
      setConfirm(null);
      queryClient.setQueryData(["overlay-engine", "engine"], data);
    },
  });

  if (engine.isPending) return <Card title="Overlays">Loading…</Card>;
  if (engine.isError)
    return (
      <Card title="Overlays">
        <p role="alert" className="text-sm text-err">
          {engine.error.message}
        </p>
      </Card>
    );
  const status = engine.data;
  const switching = status.switching_to !== null && !status.error;
  const other: EngineName = status.engine === "kometa" ? "studio" : "kometa";

  return (
    <Card title="Overlays">
      <div className="flex flex-col gap-3">
        <p>
          Overlays are drawn by <strong>{NAMES[status.engine]}</strong> in every library.
        </p>
        <Progress status={status} />
        {status.error && status.switching_to && (
          <div role="alert" className="flex flex-col gap-2 text-sm text-err">
            <p>
              The switch to {NAMES[status.switching_to]} stopped: {status.error}
            </p>
            <div>
              <Button disabled={start.isPending} onClick={() => start.mutate(status.switching_to!)}>
                Start it again
              </Button>
            </div>
          </div>
        )}
        {!status.switching_to && (
          <div>
            <Button onClick={() => setConfirm(other)}>Switch to {NAMES[other]}</Button>
          </div>
        )}
        {!status.switching_to && status.engine === "kometa" && status.studio_posters > 0 && (
          <p className="text-sm text-muted">
            {plural(status.studio_posters, "title")} still {status.studio_posters === 1 ? "carries" : "carry"} a Starr Studio poster, so Kometa won't draw
            overlays in that library.{" "}
            <button type="button" className="underline" disabled={start.isPending} onClick={() => start.mutate("kometa")}>
              Put the originals back
            </button>
          </p>
        )}
        {start.isError && !confirm && (
          <p role="alert" className="text-sm text-err">
            {start.error.message}
          </p>
        )}
        {switching && <p className="text-sm text-muted">You can leave this page; the switch carries on.</p>}
      </div>
      {confirm && (
        <ConfirmDialog
          title={`Switch overlays to ${NAMES[confirm]}?`}
          confirm={`Switch to ${NAMES[confirm]}`}
          danger
          busy={start.isPending}
          onConfirm={() => start.mutate(confirm)}
          onCancel={() => setConfirm(null)}
        >
          <div className="flex flex-col gap-2">
            <Warning target={confirm} status={status} />
          </div>
          {start.isError && (
            <p role="alert" className="text-err">
              {start.error.message}
            </p>
          )}
        </ConfirmDialog>
      )}
    </Card>
  );
}
