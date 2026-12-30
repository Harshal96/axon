import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { ThemeProvider, setDefaultLocale } from "@arc-ui/react";
import "@arc-ui/react/styles/tokens.css";
import "@arc-ui/react/styles/reset.css";
import "@arc-ui/react/styles/base.css";
import "@arc-ui/react/styles/components.css";
import "@arc-ui/react/styles/ai.css";
import "./app.css";
import { App } from "./App";
import { theme } from "./theme";

setDefaultLocale(navigator.language);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ThemeProvider {...theme}><App /></ThemeProvider>
  </StrictMode>,
);
