// Turning a SceneItem's SVG into markup the page can show.

import { api } from "../../../../api";
import { overlayEngine, POSTER_HREF, type SceneItem } from "../../../../overlayEngineApi";

const escapeAttr = (s: string) => s.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");

type Drawn = Extract<SceneItem, { svg: string }>;

/** The scene's SVG with the poster /preview draws on (the untouched original if Studio has one, else Plex's) where
 * the server left POSTER_HREF, so the draft matches the exact render. */
export function sceneMarkup(library: string, item: Drawn): string {
  const href = item.original
    ? overlayEngine.originalUrl(library, item.rating_key)
    : api.plexLibraries.imageUrl(item.thumb, 1000, 1500);
  return item.svg.split(POSTER_HREF).join(escapeAttr(href));
}
