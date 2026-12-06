// Whole-library overlay passes (apply / redraw / restore), polled while one runs or waits.
import { useQuery } from "@tanstack/react-query";

import { overlayEngine } from "./overlayEngineApi";

export function useOverlayPasses() {
  return useQuery({
    queryKey: ["overlay-engine", "passes"],
    queryFn: overlayEngine.passes,
    refetchInterval: (query) => {
      const data = query.state.data;
      if (!data) return false;
      return data.current || data.waiting.length > 0 ? 2000 : false;
    },
  });
}