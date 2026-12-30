import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AppShell, ErrorBoundary, LinkProvider, PageMetadata, ShortcutsDialog, StatusLabel, TopBar, useHotkeys,
  useResource, useTheme, type Crumb, type Resource,
} from "@arc-ui/react";
import {
  AppSidebar, NavigationContext, PAGES, PAGE_KINDS, SHORTCUTS, pageTitle, type Connection, type Navigation,
  type PageKind,
} from "@components";
import { nodeLabel } from "@base/catalog";
import { parseRoute, resolveRoute, routeUrl } from "@base/routing";
import type { GNode } from "@base/types";
import * as api from "@client";
import { Palette } from "./Palette";
import { ServicesPage } from "./pages/ServicesPage";
import { ServicePage } from "./pages/ServicePage";
import { ConsumedPage } from "./pages/ConsumedPage";
import { ApisPage } from "./pages/ApisPage";
import { ApiPage } from "./pages/ApiPage";
import { WorkspacePage } from "./pages/WorkspacePage";
import { AskPage } from "./pages/AskPage";
import { FunctionsPage } from "./pages/FunctionsPage";
import { ImpactPage, OnboardPage } from "./pages/ToolsPages";

function connectionOf({ loading, error }: Resource<GNode[]>): Connection {
  if (__AXON_DEMO__) return { tone: "risk", label: "Demo data", detail: "Fixture graph. The API is not in use." };
  if (loading) return { label: "Connecting…", detail: "Waiting for an answer from /api/v1." };
  return error
    ? { tone: "risk", label: "API unreachable", detail: "Start axon-server, then reconnect." }
    : { tone: "ok", label: "Live API", detail: "/api/v1 is reachable." };
}

/** Catalog data, the address and the frame around every page. */
export function App() {
  const [route, setRoute] = useState(() => parseRoute(window.location));
  /** Counts the reconnects. Pages load their own data again after each. */
  const [revision, setRevision] = useState(0);
  const [dialog, setDialog] = useState<"palette" | "shortcuts">();
  const theme = useTheme();
  const services = useResource("services", api.fetchServices);
  const apis = useResource("apis", () => api.fetchApis());
  const connection = connectionOf(services);

  useEffect(() => {
    const restore = () => setRoute(parseRoute(window.location));
    window.addEventListener("popstate", restore);
    return () => window.removeEventListener("popstate", restore);
  }, []);
  const open = useCallback((address: string, replace = false) => {
    if (address !== window.location.pathname + window.location.search)
      window.history[replace ? "replaceState" : "pushState"](null, "", address);
    setRoute(parseRoute(window.location));
  }, []);
  const navigation = useMemo((): Navigation => {
    const href: Navigation["href"] = (next) => routeUrl(resolveRoute(next, route, services.data ?? [], apis.data ?? []));
    return { route, href, go: (next, replace) => open(href(next), replace) };
  }, [route, services.data, apis.data, open]);
  const { href, go } = navigation;

  const reconnect = () => {
    services.refresh();
    apis.refresh();
    setRevision((count) => count + 1);
  };
  const openShortcuts = () => setDialog("shortcuts");
  const closeDialog = () => setDialog(undefined);
  // Pressed again, it closes the palette. It never opens it above another dialog.
  const searching = dialog === "palette";
  useHotkeys({
    "mod+k": () => setDialog(searching ? undefined : "palette"),
    "mod+shift+l": theme.toggle,
  }, { inDialogs: searching });
  useHotkeys({
    "?": openShortcuts,
    ...Object.fromEntries(PAGE_KINDS.flatMap((kind) => {
      const { shortcut } = PAGES[kind];
      return shortcut ? [[shortcut, () => go({ kind })]] : [];
    })),
  });

  const inRepo = (nodes: Resource<GNode[]>) =>
    route.repo ? { ...nodes, data: nodes.data?.filter((node) => node.repo_id === route.repo) } : nodes;
  const scopedServices = inRepo(services);
  const repos = new Set(services.data?.map((service) => service.repo_id).filter(Boolean));
  const repo = route.repo || (repos.size === 1 ? [...repos][0] : undefined);

  const endpoint = route.kind === "api" ? apis.data?.find((a) => a.id === route.id) : undefined;
  const crumb = (kind: PageKind, label = pageTitle(kind)): Crumb => ({ label, href: href({ kind }) });
  const crumbs = (): Crumb[] => {
    switch (route.kind) {
      case "service": return [crumb("services"), { label: route.id }];
      case "api": return [crumb("apis", PAGES.apis.label), { label: endpoint ? nodeLabel(endpoint) : "API" }];
      case "apis":
      case "consumed":
        if (route.service) return [crumb(route.kind, PAGES[route.kind].label), { label: route.service }];
    }
    return [crumb(route.kind)];
  };
  const trail = crumbs();
  // Filters are not part of it: a page that is filtered stays the same page.
  const pageKey = JSON.stringify([route.kind, route.repo, "id" in route && route.id, "service" in route && route.service]);

  const page = () => {
    switch (route.kind) {
      case "services": return <ServicesPage services={scopedServices} apis={inRepo(apis)} onIndexed={reconnect} />;
      case "service": return <ServicePage id={route.id} services={scopedServices} apis={inRepo(apis)} />;
      case "apis": return <ApisPage key={route.repo} repo={route.repo} service={route.service}
        services={scopedServices.data ?? []} revision={revision} />;
      case "consumed": return <ConsumedPage key={route.repo} route={route} services={scopedServices.data ?? []} revision={revision} />;
      case "api": return <ApiPage key={route.id} id={route.id} repo={route.repo} revision={revision} />;
      case "workspace": return <WorkspacePage route={route} refresh={revision} go={go} />;
      case "ask": return <AskPage key={route.q} initial={route.q} />;
      case "function": return <FunctionsPage key={route.repo} route={route}
        multiRepo={!route.repo && repos.size > 1} revision={revision} />;
      case "impact": return <ImpactPage />;
      case "onboard": return <OnboardPage />;
    }
  };

  return (
    <LinkProvider navigate={open}>
      <NavigationContext.Provider value={navigation}>
        <AppShell
          storageKey="axon-sidebar"
          sidebar={<AppSidebar services={services.data ?? []} apis={apis.data} connection={connection}
            onReconnect={reconnect} onShortcuts={openShortcuts} />}
        >
          <PageMetadata
            title={route.kind === "api" && !endpoint && apis.loading ? undefined
              : [...trail.map(({ label }) => label).reverse(), route.repo].filter(Boolean).join(" · ")}
            appName="Axon" routeKey={pageKey} />
          <TopBar crumbs={[{ label: repo ?? "Axon", href: href({ kind: "apis" }) }, ...trail]}
            onSearch={() => setDialog("palette")}>
            <StatusLabel tone={connection.tone} busy={services.loading}>{connection.label}</StatusLabel>
          </TopBar>
          <ErrorBoundary resetKey={pageKey}>{page()}</ErrorBoundary>
          {searching && <Palette services={services.data ?? []} apis={apis.data ?? []}
            onClose={closeDialog} onShortcuts={openShortcuts} onReconnect={reconnect} />}
          {dialog === "shortcuts" && <ShortcutsDialog groups={SHORTCUTS} onClose={closeDialog} />}
        </AppShell>
      </NavigationContext.Provider>
    </LinkProvider>
  );
}
