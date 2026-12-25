// Types for themeMath.js (plain JS so the Node build script can import it).
export type ThemeName = "dark" | "light";
export type Ramp = Record<string, string>;
export type AccentVars = Record<
  | "accent-fill"
  | "accent-fill-hover"
  | "accent-fg"
  | "accent"
  | "accent-hover"
  | "accent-deep"
  | "accent-tint"
  | "accent-tint-border",
  string
>;

export function clamp01(x: number): number;
export function hexToRgb(hex: string): [number, number, number];
export function rgbToHex(rgb: number[]): string;
export function luminance(rgb: number[]): number;
export function contrast(a: number[], b: number[]): number;
export function contrastHex(a: string, b: string): number;
export function hexToOklch(hex: string): { L: number; C: number; h: number };
export function oklchToHex(L: number, C: number, h: number): string;
export function solveLightness(
  hue: number,
  chroma: number,
  bgHex: string,
  target: number,
  dir: "lighter" | "darker",
): { L: number; hex: string; ratio: number };

export const THEMES: Record<ThemeName, {
  dir: "lighter" | "darker";
  surfaces: Record<string, string>;
  hover: string;
  fg: string;
  ink: string;
  tintDelta: Record<number, number>;
  tintChroma: Record<number, number>;
  shadow: Record<string, string>;
}>;
export const TEXT_LADDER: Record<number, number>;
export const DEFAULT_ACCENT: { bright: string; deep: string };

export function bindingBg(theme: ThemeName, extras?: string[]): string;
export function buildRamp(theme: ThemeName, seedHex: string, pin?: Record<number, string> | null): Ramp;
export function deriveDeep(bright: string): string;
export function buildAccent(theme: ThemeName, bright: string, deep?: string): AccentVars;
export function buildCompanyRamp(theme: ThemeName, bright: string, deep?: string): Ramp;
