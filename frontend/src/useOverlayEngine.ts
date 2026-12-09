// Which engine draws overlays (Settings → General), polled while a switch is under way.
import { useQuery } from "@tanstack/react-query";
import { overlayEngine } from "./overlayEngineApi";

export function useOverlayEngine() {
  return useQuery({
    queryKey: ["overlay-engine", "engine"],
    queryFn: overlayEngine.engine,
    refetchInterval: (query) => (query.state.data?.switching_to && !query.state.data.error ? 2000 : false),
  });
}
