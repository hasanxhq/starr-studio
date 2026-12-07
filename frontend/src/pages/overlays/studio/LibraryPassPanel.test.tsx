import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { overlayEngine, type PassInfo, type PassesStatus } from "../../../overlayEngineApi";
import { mockApi } from "../../../test-utils";
import { LibraryPassPanel } from "./LibraryPassPanel";

const emptyPasses: PassesStatus = { drawn: [], current: null, waiting: [], last: {} };

function pass(over: Partial<PassInfo> = {}): PassInfo {
  return {
    library: "Movies",
    action: "apply",
    reason: "Apply to library",
    titles: null,
    total: 120,
    done: 0,
    counts: {},
    errors: [],
    started_at: null,
    finished_at: null,
    error: null,
    ...over,
  };
}

function routes(passes: PassesStatus, extra: Record<string, (body: unknown) => unknown> = {}) {
  return {
    "GET /overlay-engine/passes": () => passes,
    "GET /overlay-engine/libraries/Movies/style": () => ({ style: "modern", values: {}, saved: true }),
    ...extra,
  };
}

function renderPanel(passes: PassesStatus, extra: Record<string, (body: unknown) => unknown> = {}) {
  mockApi(routes(passes, extra));
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <LibraryPassPanel library="Movies" />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const fail = (status: number, detail: string) => () => new Response(JSON.stringify({ detail }), { status });

describe("LibraryPassPanel", () => {
  it("shows loading while passes status loads", async () => {
    let finish: (value: PassesStatus) => void = () => {};
    const passesPromise = new Promise<PassesStatus>((resolve) => {
      finish = resolve;
    });
    mockApi(routes(emptyPasses));
    vi.spyOn(overlayEngine, "passes").mockReturnValue(passesPromise);
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <LibraryPassPanel library="Movies" />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(screen.getByText("Loading…")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Apply to library" })).toBeNull();
    await act(async () => {
      finish(emptyPasses);
      await passesPromise;
    });
    expect(await screen.findByText(/Studio hasn't drawn Movies yet/)).toBeInTheDocument();
  });

  it("invalidates posters when this library's last pass finished_at changes", async () => {
    const finished = Math.floor(Date.now() / 1000) - 60;
    const status: PassesStatus = {
      ...emptyPasses,
      drawn: ["Movies"],
      last: { Movies: pass({ finished_at: finished, counts: { draw: 1 } }) },
    };
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidate = vi.spyOn(queryClient, "invalidateQueries");
    mockApi(routes(status));
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <LibraryPassPanel library="Movies" />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await screen.findByText(/Last pass/);
    invalidate.mockClear();
    queryClient.setQueryData<PassesStatus>(["overlay-engine", "passes"], {
      ...status,
      last: { Movies: pass({ finished_at: finished + 30, counts: { draw: 2 } }) },
    });
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ["overlay-engine", "posters", "Movies"] }));
  });

  it("says the library is not drawn yet and needs a saved style before apply", async () => {
    renderPanel(emptyPasses, { "GET /overlay-engine/libraries/Movies/style": () => ({ style: "modern", values: {}, saved: false }) });
    expect(await screen.findByText(/Studio hasn't drawn Movies yet/)).toBeInTheDocument();
    const apply = screen.getByRole("button", { name: "Apply to library" });
    await waitFor(() => expect(apply).toBeDisabled());
    expect(await screen.findByText("Save a style first")).toBeInTheDocument();
  });

  it("shows apply when the style is saved and the library is not drawn", async () => {
    renderPanel(emptyPasses);
    const apply = await screen.findByRole("button", { name: "Apply to library" });
    await waitFor(() => expect(apply).toBeEnabled());
  });

  it("shows redraw and restore when the library is drawn", async () => {
    renderPanel({ ...emptyPasses, drawn: ["Movies"] });
    expect(await screen.findByText(/Studio keeps Movies drawn/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Redraw all" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Restore all" })).toBeInTheDocument();
  });

  it("shows progress while a pass runs for this library", async () => {
    renderPanel({
      ...emptyPasses,
      drawn: ["Movies"],
      current: pass({ done: 40, total: 120, reason: "Redraw all" }),
    });
    expect(await screen.findByText("Redraw all: 40 of 120")).toBeInTheDocument();
    const bar = screen.getByRole("progressbar");
    expect(bar).toHaveAttribute("aria-valuenow", "40");
    expect(bar).toHaveAttribute("aria-valuemax", "120");
    expect(screen.getByRole("button", { name: "Redraw all" })).toBeDisabled();
  });

  it("shows waiting when this library's pass is queued", async () => {
    renderPanel({
      ...emptyPasses,
      current: pass({ library: "TV Shows", reason: "Nightly check", done: 1, total: 200 }),
      waiting: [pass({ reason: "Apply to library" })],
    });
    expect(await screen.findByText("Waiting: Apply to library")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Apply to library" })).toBeDisabled();
  });

  it("summarises the last pass and lists errors in a disclosure", async () => {
    const finished = Math.floor(Date.now() / 1000) - 3600;
    renderPanel({
      ...emptyPasses,
      drawn: ["Movies"],
      last: {
        Movies: pass({
          finished_at: finished,
          counts: { draw: 100, redraw: 18, skip: 2, excluded: 1, error: 1 },
          errors: ["Westworld: upload failed"],
        }),
      },
    });
    expect(await screen.findByText(/Last pass/)).toBeInTheDocument();
    expect(screen.getByText("118 drawn, 2 up to date, 1 in Maintainerr, 1 failed")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Errors (1)"));
    expect(screen.getByText("Westworld: upload failed")).toBeInTheDocument();
  });

  it("shows a failed whole-library pass error in red", async () => {
    renderPanel({
      ...emptyPasses,
      drawn: ["Movies"],
      last: {
        Movies: pass({
          finished_at: Math.floor(Date.now() / 1000),
          error: "Plex unreachable",
          counts: { error: 3 },
        }),
      },
    });
    expect(await screen.findByText("Plex unreachable")).toHaveClass("text-err");
  });

  it("confirms apply and posts the apply action", async () => {
    const calls = mockApi(
      routes(emptyPasses, {
        "POST /overlay-engine/libraries/Movies/pass": (body) => {
          expect(body).toEqual({ action: "apply" });
          return { ...emptyPasses, current: pass({ done: 0, total: 5 }) };
        },
      }),
    );
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <LibraryPassPanel library="Movies" />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const apply = await screen.findByRole("button", { name: "Apply to library" });
    await waitFor(() => expect(apply).toBeEnabled());
    fireEvent.click(apply);
    const dialog = await screen.findByRole("dialog", { name: /Apply to library/ });
    expect(within(dialog).getByText(/Every poster in this library/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Apply to library" }));
    await waitFor(() => expect(calls.some((c) => c.route === "POST /overlay-engine/libraries/Movies/pass")).toBe(true));
  });

  it("confirms redraw and posts the redraw action", async () => {
    const calls = mockApi(
      routes(
        { ...emptyPasses, drawn: ["Movies"] },
        {
          "POST /overlay-engine/libraries/Movies/pass": (body) => {
            expect(body).toEqual({ action: "redraw" });
            return emptyPasses;
          },
        },
      ),
    );
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <LibraryPassPanel library="Movies" />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    fireEvent.click(await screen.findByRole("button", { name: "Redraw all" }));
    const dialog = await screen.findByRole("dialog", { name: /Redraw all posters/ });
    fireEvent.click(within(dialog).getByRole("button", { name: "Redraw all" }));
    await waitFor(() => expect(calls.some((c) => c.route === "POST /overlay-engine/libraries/Movies/pass")).toBe(true));
  });

  it("confirms restore and posts the restore action", async () => {
    const calls = mockApi(
      routes(
        { ...emptyPasses, drawn: ["Movies"] },
        {
          "POST /overlay-engine/libraries/Movies/pass": (body) => {
            expect(body).toEqual({ action: "restore" });
            return emptyPasses;
          },
        },
      ),
    );
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <LibraryPassPanel library="Movies" />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    fireEvent.click(await screen.findByRole("button", { name: "Restore all" }));
    const dialog = await screen.findByRole("dialog", { name: /Restore all originals/ });
    fireEvent.click(within(dialog).getByRole("button", { name: "Restore all" }));
    await waitFor(() => expect(calls.some((c) => c.route === "POST /overlay-engine/libraries/Movies/pass")).toBe(true));
  });

  it("shows the server's 409 message inline", async () => {
    mockApi(routes(emptyPasses, { "POST /overlay-engine/libraries/Movies/pass": fail(409, "A pass is already running") }));
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <LibraryPassPanel library="Movies" />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const apply = await screen.findByRole("button", { name: "Apply to library" });
    await waitFor(() => expect(apply).toBeEnabled());
    fireEvent.click(apply);
    const dialog = await screen.findByRole("dialog", { name: /Apply to library/ });
    fireEvent.click(within(dialog).getByRole("button", { name: "Apply to library" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("A pass is already running");
  });
});