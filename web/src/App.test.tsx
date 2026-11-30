import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "./App";

describe("App navigation shell and Hub health indicator", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders navigation tabs and shows live Hub Online status", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/health")) {
        return new Response(
          JSON.stringify({
            status: "ok",
            service: "homeros-hub",
            version: "0.1.0",
            database: "ok",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }
      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    render(<App />);

    expect(screen.getByRole("button", { name: "Library" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Active Queue" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Workers" })).toBeInTheDocument();

    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent("Hub Online v0.1.0");
    });

    fireEvent.click(screen.getByRole("button", { name: "Workers" }));
    expect(screen.getByRole("heading", { name: "Workers" })).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByText("No Workers Registered")).toBeInTheDocument();
    });
  });
});
