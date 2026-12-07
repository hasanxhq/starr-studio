// Studio overlays tab: the library's style, whole-library apply/redraw/restore, and the per-title gallery.
// Kometa's tab stays on the engine switch until Settings → General chooses Kometa.

import { PosterGallery } from "../gallery/PosterGallery";
import { StyleSettings } from "../styles/StyleSettings";
import { LibraryPassPanel } from "./LibraryPassPanel";

export function StudioOverlays({ library }: { library: string }) {
  return (
    <div className="flex flex-col gap-6">
      <StyleSettings library={library} />
      <LibraryPassPanel library={library} />
      <PosterGallery library={library} />
    </div>
  );
}
