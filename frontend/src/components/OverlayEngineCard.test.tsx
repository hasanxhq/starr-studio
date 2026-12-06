import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";
import type { EngineStatus } from "../overlayEngineApi";
import { mockApi } from "../test-utils";
import { OverlayEngineCard } from "./OverlayEngineCard";

const kometa: EngineStatus = {
  engine: "kometa",
  switching_to: null,
  step: null,
  done: 0,
  total: 0,
  run_id: null,
  error: null,
  busy: false,
  kometa_libraries: ["Movies"],
  studio_posters: 0,
};

function show() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <OverlayEngineCard />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("OverlayEngineCard", () => {
  it("warns that every poster goes back to its original before switching to Starr Studio", async () => {
    const calls = mockApi({
      "GET /overlay-engine/engine": () => kometa,
      "POST /overlay-engine/engine": () => ({ ...kometa, switching_to: "studio", step: "restoring" }),
    });
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Switch to Starr Studio" }));
    const dialog = screen.getByRole("dialog", { name: "Switch overlays to Starr Studio?" });
    expect(dialog).toHaveTextContent("Every poster goes back to its original until you apply a Starr Studio style");
    expect(dialog).toHaveTextContent("Kometa runs once now to take its overlays off Movies");
    expect(dialog).toHaveTextContent("Kometa runs no overlays at all");
    fireEvent.click(within(dialog).getByRole("button", { name: "Switch to Starr Studio" }));
    await waitFor(() => expect(calls.find((c) => c.route === "POST /overlay-engine/engine")?.body).toEqual({ engine: "studio" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Putting Starr Studio's posters back");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("shows Kometa's run while it puts the originals back", async () => {
    mockApi({ "GET /overlay-engine/engine": () => ({ ...kometa, switching_to: "studio", step: "kometa_run", run_id: 12 }) });
    show();
    expect(await screen.findByRole("link", { name: "run #12" })).toHaveAttribute("href", "/activity/queue/12");
    expect(screen.queryByRole("button", { name: /Switch to/ })).not.toBeInTheDocument();
  });

  it("offers to start a stopped switch again", async () => {
    const calls = mockApi({
      "GET /overlay-engine/engine": () => ({ ...kometa, switching_to: "studio", step: "kometa_run", run_id: 12, error: "Kometa's run #12 didn't finish" }),
      "POST /overlay-engine/engine": () => ({ ...kometa, switching_to: "studio", step: "restoring" }),
    });
    show();
    expect(await screen.findByRole("alert")).toHaveTextContent("The switch to Starr Studio stopped: Kometa's run #12 didn't finish");
    fireEvent.click(screen.getByRole("button", { name: "Start it again" }));
    await waitFor(() => expect(calls.some((c) => c.route === "POST /overlay-engine/engine")).toBe(true));
  });

  it("offers to put leftover Studio posters back while Kometa draws", async () => {
    const calls = mockApi({
      "GET /overlay-engine/engine": () => ({ ...kometa, studio_posters: 2 }),
      "POST /overlay-engine/engine": () => ({ ...kometa, switching_to: "kometa", step: "restoring" }),
    });
    show();
    expect(await screen.findByText(/2 titles still carry a Starr Studio poster/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Put the originals back" }));
    await waitFor(() => expect(calls.find((c) => c.route === "POST /overlay-engine/engine")?.body).toEqual({ engine: "kometa" }));
  });

  it("warns about Studio's posters before switching back to Kometa", async () => {
    mockApi({ "GET /overlay-engine/engine": () => ({ ...kometa, engine: "studio", kometa_libraries: [], studio_posters: 340 }) });
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Switch to Kometa" }));
    expect(screen.getByRole("dialog")).toHaveTextContent("Every poster goes back to its original (340 posters Starr Studio drew), then Kometa draws its overlays again");
  });
});
