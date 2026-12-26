import type { ThemeStorageOptions } from "@arc-ui/react/theme";

/** Where the browser keeps the chosen theme, and what a new visitor gets. */
export const theme: ThemeStorageOptions = {
  storageKey: "axon-theme",
  hueStorageKey: "axon-hue",
  defaultTheme: "dark",
};
