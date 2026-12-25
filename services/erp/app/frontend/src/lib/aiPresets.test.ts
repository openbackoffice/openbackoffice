import { describe, expect, it } from "vitest";
import { activePresetFor } from "./aiPresets";
import type { AiPreset } from "./types";

const presets = [
  { key: "ppq", label: "PPQ (cloud)", base_url: "https://api.ppq.ai" },
  { key: "ollama_local", label: "Ollama (local)", base_url: "http://localhost:11434/v1" },
] as AiPreset[];

describe("activePresetFor", () => {
  it("trusts the backend for the stored URL, even when it is not the prefill", () => {
    const task = { stored_base_url: "http://10.0.0.5:11434/v1", preset_key: "ollama_local" };
    expect(activePresetFor(presets, "http://10.0.0.5:11434/v1/", task)?.key).toBe("ollama_local");
  });

  it("matches an edited URL literally", () => {
    const task = { stored_base_url: "http://10.0.0.5:11434/v1", preset_key: "ollama_local" };
    expect(activePresetFor(presets, "https://api.ppq.ai/", task)?.key).toBe("ppq");
    expect(activePresetFor(presets, "https://other.example", task)).toBeUndefined();
  });

  it("is custom when the backend knows no preset", () => {
    const task = { stored_base_url: "https://other.example", preset_key: null };
    expect(activePresetFor(presets, "https://other.example", task)).toBeUndefined();
  });
});
