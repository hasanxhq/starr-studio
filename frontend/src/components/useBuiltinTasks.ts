// Built-in tasks on System → Tasks: polling hook and short descriptions (labels come from the API).

import { useQuery } from "@tanstack/react-query";

import { api, type BuiltinTask } from "../api";

export const builtinTaskDescriptions: Record<string, string> = {
  full_backup: "A zip of Kometa's config folder, including the Original Posters, and Studio's database. Waits while Kometa runs.",
  full_check: "Kometa reads the whole config and connects to Plex and every service in it. Changes nothing.",
  ready_made_counts: "Asks Plex how many titles each ready-made collection would hold, so the gallery can show counts.",
  overlay_check: "Redraws overlays on libraries Studio keeps drawn: new posters, changed fingerprints and posters someone else replaced.",
};

/** Polls while a task runs, so its outcome shows when it ends. */
export function useBuiltinTasks() {
  return useQuery({
    queryKey: ["tasks"],
    queryFn: api.tasks.list,
    refetchInterval: (query) => (query.state.data?.tasks.some((t: BuiltinTask) => t.running) ? 2000 : 30_000),
  });
}