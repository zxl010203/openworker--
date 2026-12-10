// P1 capability overrides in the Pick/settings dialog: auto/on/off per capability,
// saved as null (auto) or an explicit boolean, with the detected value as the note.
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import { PickModelDialog } from "./PickModelDialog";
import type { ModelSettings, ProviderInfo } from "../../api";

const PROVIDER = {
  name: "deepseek",
  title: "DeepSeek",
  kind: "api_key",
  auth: "api_key",
  needs_key: true,
  configured: true,
  suggested_models: ["deepseek-chat"],
} as unknown as ProviderInfo;

const SETTINGS = {
  model: "deepseek:weird-model-x",
  model_labels: {},
  models: ["deepseek:weird-model-x"],
  compaction_threshold_pct: 0.8,
} as unknown as ModelSettings;

const BASE_VIEW = {
  model: "deepseek:weird-model-x",
  max_output_tokens: { value: 32000, from: "recommended" },
  vision: { value: true, from: "detected" },
  tools: { value: true, from: "detected" },
  pdf: { value: false, from: "detected" },
  default: { value: false, from: "user" },
};

function stubFetch(view: Record<string, unknown>) {
  const posts: Array<{ url: string; body: Record<string, unknown> }> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        const body = JSON.parse(String(init.body || "{}"));
        posts.push({ url, body });
        return { ok: true, json: async () => ({ ok: true, ...view }) } as Response;
      }
      return { ok: true, json: async () => view } as Response;
    }),
  );
  return posts;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function renderConfigured() {
  return render(
    <PickModelDialog
      providers={[PROVIDER]}
      settings={SETTINGS}
      keylessOk={new Set()}
      configure="deepseek:weird-model-x"
      onClose={() => {}}
      onChanged={() => {}}
    />,
  );
}

describe("PickModelDialog capability overrides", () => {
  it("shows the detected value as the note and saves an explicit vision=off", async () => {
    const posts = stubFetch(BASE_VIEW);
    renderConfigured();
    const select = (await screen.findByTestId("pick-vision")) as HTMLSelectElement;
    await waitFor(() => expect(select.value).toBe("")); // auto until the user picks a side
    await waitFor(() => expect(screen.getByTestId("pick-settings").textContent).toContain("detected:"));
    fireEvent.change(select, { target: { value: "off" } });
    fireEvent.click(screen.getByTestId("pick-save"));
    await waitFor(() => {
      const call = posts.find((p) => p.url.includes("/v1/settings/model-config"));
      expect(call?.body.values).toMatchObject({ vision: false });
    });
  });

  it("preselects a user-forced value and saves auto back as null", async () => {
    const posts = stubFetch({ ...BASE_VIEW, vision: { value: false, from: "user" } });
    renderConfigured();
    const select = (await screen.findByTestId("pick-vision")) as HTMLSelectElement;
    await waitFor(() => expect(select.value).toBe("off"));
    fireEvent.change(select, { target: { value: "" } }); // back to auto
    fireEvent.click(screen.getByTestId("pick-save"));
    await waitFor(() => {
      const call = posts.find((p) => p.url.includes("/v1/settings/model-config"));
      expect(call?.body.values).toMatchObject({ vision: null });
    });
  });

  it("saves tools and pdf overrides alongside vision", async () => {
    const posts = stubFetch(BASE_VIEW);
    renderConfigured();
    await waitFor(() => expect(screen.getByTestId("pick-tools_cap")).toBeTruthy());
    fireEvent.change(screen.getByTestId("pick-tools_cap"), { target: { value: "off" } });
    fireEvent.change(screen.getByTestId("pick-pdf"), { target: { value: "on" } });
    fireEvent.click(screen.getByTestId("pick-save"));
    await waitFor(() => {
      const call = posts.find((p) => p.url.includes("/v1/settings/model-config"));
      expect(call?.body.values).toMatchObject({ tools: false, pdf: true, vision: null });
    });
  });
});
