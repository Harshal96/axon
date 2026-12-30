import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { readFileSync } from "node:fs";
import path from "node:path";
import { themeScript } from "@arc-ui/react/theme";
import { theme } from "./src/theme";

// App and component code uses the @base and @components aliases. base/*.ts
// and src/lib/*.ts stay relative-only, because node --test loads them directly.
//
// Demo is a separate build, brought up only with `--mode demo`
// (npm run dev:demo / build:demo). In demo mode the @client alias resolves
// to src/lib/demo-client.ts (fixture dataset); in every other mode it
// resolves to src/lib/live-client.ts and demo code/data is not part of
// the module graph at all. __AXON_DEMO__ gates the few demo-only labels.
export default defineConfig(({ mode }) => {
  const demo = mode === "demo";
  return {
    plugins: [react(), {
      name: "arc-ui",
      // Applies the saved theme before the first paint.
      transformIndexHtml: () => [{ tag: "script", children: themeScript(theme), injectTo: "head-prepend" }],
      // The library contains work of others. Their licenses ask that these notices stay with every copy.
      generateBundle() {
        this.emitFile({ type: "asset", fileName: "ARC_UI_LICENSE.md",
          source: readFileSync(path.resolve(__dirname, "node_modules/@arc-ui/react/LICENSE.md")) });
        this.emitFile({ type: "asset", fileName: "THIRD_PARTY_NOTICES.md",
          source: readFileSync(path.resolve(__dirname, "node_modules/@arc-ui/react/THIRD_PARTY_NOTICES.md")) });
      },
    }],
    define: { __AXON_DEMO__: JSON.stringify(demo) },
    resolve: {
      alias: {
        "@client": path.resolve(__dirname, demo ? "src/lib/demo-client.ts" : "src/lib/live-client.ts"),
        "@base": path.resolve(__dirname, "base"),
        "@components": path.resolve(__dirname, "components"),
      },
    },
    build: {
      rollupOptions: { output: { manualChunks: (id: string) => {
        if (id.includes("node_modules/lucide-react")) return "icons";
        if (id.includes("node_modules/@arc-ui/react")) return "ui";
        if (id.includes("node_modules/react") || id.includes("node_modules/scheduler")) return "vendor";
        return undefined;
      } } },
    },
    server: {
      port: 5174,
      proxy: {
        "/api": { target: "http://127.0.0.1:8080", changeOrigin: true },
      },
    },
  };
});
