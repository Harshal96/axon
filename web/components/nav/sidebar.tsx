import { Boxes, FolderGit2, Keyboard, Plus, RefreshCw } from "lucide-react";
import {
  Dot, MenuItem, MenuSeparator, NavGroup, NavItem, PopoverBody, Shortcut, Sidebar, SidebarFooter,
  SidebarHeader, SidebarNav, SidebarPopover, ThemePicker, Tile, WorkspaceSwitcher, plural,
  type NavItemProps, type Tone,
} from "@arc-ui/react";
import { apiAddress, apiOperation } from "@base/catalog";
import { repositoryRoute } from "@base/routing";
import type { GNode, Route } from "@base/types";
import { useNavigation } from "./navigation";
import { PAGES, type PageKind } from "./pages";

/** Whether the data comes from a server, from the demo or not at all. */
export interface Connection {
  label: string;
  /** What it means, or what to do about it. */
  detail: string;
  tone?: Tone;
}

/** The service that the open page belongs to. */
function openService(route: Route, services: GNode[]): GNode | undefined {
  const id = route.kind === "service" ? route.id : "service" in route ? route.service : undefined;
  return services.find((s) => s.service_id === id && (!route.repo || s.repo_id === route.repo));
}

/** Repositories, the pages of the catalog, the services, and the connection. */
export function AppSidebar({ services, apis, connection, onReconnect, onShortcuts }: {
  services: GNode[];
  /** Undefined until they are loaded. */
  apis: GNode[] | undefined;
  connection: Connection;
  onReconnect: () => void;
  onShortcuts: () => void;
}) {
  const { route, href, go } = useNavigation();
  const repos = [...new Set([...services.map((s) => s.repo_id), route.repo ?? ""].filter(Boolean))];
  const deprecated = apis?.filter((a) => a.props.deprecated === "true").length ?? 0;
  const opened = openService(route, services);
  const area = route.kind === "service" ? "services" : route.kind === "api" ? "apis" : route.kind;

  const page = (kind: PageKind, props?: Partial<NavItemProps>) => {
    const { label, icon: Icon } = PAGES[kind];
    return <NavItem label={label} icon={<Icon size={16} strokeWidth={1.8} />} href={href({ kind })}
      active={kind === area && !opened} {...props} />;
  };

  return (
    <Sidebar>
      <SidebarHeader>
        <WorkspaceSwitcher
          label={repos.length ? "Indexed repositories" : "No repositories indexed yet"}
          switchLabel="change repository"
          current={route.repo || (repos.length === 1 ? repos[0] : "")}
          onSwitch={(repo) => go(repositoryRoute(route, repo))}
          workspaces={[
            { id: "", name: "All repositories", mark: <Boxes size={16} /> },
            ...repos.map((repo) => ({
              id: repo,
              name: repo,
              sub: `${services.filter((s) => s.repo_id === repo).length} svc`,
            })),
          ]}
        >
          <MenuItem icon={<Plus size={15} />} href={href({ kind: "services" })}>Index a repo</MenuItem>
          <MenuItem icon={<FolderGit2 size={15} />} href={href({ kind: "onboard" })}>Onboard new repo</MenuItem>
          <MenuItem icon={<RefreshCw size={15} />} onSelect={onReconnect}>Reconnect to API</MenuItem>
        </WorkspaceSwitcher>
      </SidebarHeader>
      <SidebarNav>
        {page("ask")}
        <NavGroup label="Catalog">
          {page("services", { count: services.length })}
          {page("apis", { count: deprecated || apis?.length, attention: deprecated > 0 })}
          {page("consumed")}
        </NavGroup>
        <NavGroup label="Services" scroll>
          {services.filter((s) => !route.repo || s.repo_id === route.repo).map((service) => (
            <ServiceItem key={service.id} service={service} open={service === opened}
              apis={apis?.filter((a) => a.service_id === service.service_id && a.repo_id === service.repo_id)} />
          ))}
        </NavGroup>
        <NavGroup label="Explore">
          {page("workspace")}
          {page("function")}
          {page("impact")}
          {page("onboard")}
        </NavGroup>
      </SidebarNav>
      <SidebarFooter>
        <SidebarPopover label={connection.label} icon={<Dot tone={connection.tone} size={8} />}>
          <PopoverBody><p className="muted t-sm">{connection.detail}</p></PopoverBody>
          <ThemePicker />
          <MenuSeparator />
          <MenuItem icon={<RefreshCw size={15} />} onSelect={onReconnect}>Reconnect</MenuItem>
          <MenuItem icon={<Keyboard size={15} />} end={<Shortcut keys="?" />} onSelect={onShortcuts}>
            Keyboard shortcuts</MenuItem>
        </SidebarPopover>
      </SidebarFooter>
    </Sidebar>
  );
}

/** Most APIs that the open service lists. */
const LISTED = 6;

function ServiceItem({ service, apis, open }: { service: GNode; apis: GNode[] | undefined; open: boolean }) {
  const { route, href } = useNavigation();
  const { service_id: id, repo_id: repo } = service;
  const current = route.kind === "api" ? route.id : undefined;
  const deprecated = apis?.filter((a) => a.props.deprecated === "true").length ?? 0;
  return (
    <NavItem
      label={route.repo ? id : `${repo}::${id}`}
      icon={<Tile size="sm">{id[0]?.toUpperCase()}</Tile>}
      href={href({ kind: "service", id, repo })}
      active={open && route.kind === "service"}
      defaultOpen={open}
      end={apis && <Dot size={6} tone={!apis.length ? "off" : deprecated ? "risk" : "ok"}
        label={plural(apis.length, "API") + (deprecated ? `, ${deprecated} deprecated` : "")} />}
    >
      {open && <>
        {apis?.filter((a, index) => index < LISTED || a.id === current).map((a) => (
          <NavItem key={a.id} className="mono" label={apiAddress(a)} end={apiOperation(a)}
            href={href({ kind: "api", id: a.id })} active={a.id === current} />
        ))}
        <NavItem label={`All ${service.api_count ?? apis?.length ?? ""} APIs`}
          href={href({ kind: "apis", service: id, repo })} active={route.kind === "apis"} />
        <NavItem label="APIs consumed"
          href={href({ kind: "consumed", service: id, repo })} active={route.kind === "consumed"} />
      </>}
    </NavItem>
  );
}
