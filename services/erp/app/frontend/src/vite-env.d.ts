/// <reference types="vite/client" />

// First use of import.meta.env in this project (the OneDrive picker) — typed
// explicitly so a typo'd variable name is a compile error, not an undefined.
interface ImportMetaEnv {
  /** Azure app registration "OpenBackoffice Onedrive Picker" (public by design).
   *  Absent = picker disabled, link fields are paste-only. */
  readonly VITE_MS_CLIENT_ID?: string;
  readonly VITE_API_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
