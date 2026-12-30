import {
  ArrowUpRight, Bot, Boxes, FolderGit2, GitPullRequest, Network, ScanSearch, Waypoints, type LucideIcon,
} from "lucide-react";
import type { ShortcutGroup } from "@arc-ui/react";
import type { Route } from "@base/types";

/** Pages that need nothing but their name. Services and APIs have pages with an id. */
export type PageKind = Exclude<Route["kind"], "service" | "api">;

interface PageInfo {
  label: string;
  /** Name in breadcrumbs and commands, when it differs from the sidebar. */
  title?: string;
  icon: LucideIcon;
  /** Keys that open the page, pressed one after the other. */
  shortcut?: string;
}

/** The sidebar, the breadcrumbs, the commands and the shortcuts all come from this list. */
export const PAGES: Record<PageKind, PageInfo> = {
  ask: { label: "Ask Axon", icon: Bot, shortcut: "g a" },
  services: { label: "Services", icon: Boxes, shortcut: "g s" },
  apis: { label: "APIs", title: "API catalog", icon: Waypoints, shortcut: "g c" },
  consumed: { label: "APIs consumed", icon: ArrowUpRight },
  workspace: { label: "Workspace graph", icon: Network },
  function: { label: "Function → APIs", icon: ScanSearch },
  impact: { label: "PR impact", icon: GitPullRequest },
  onboard: { label: "Onboard repo", icon: FolderGit2 },
};

export const PAGE_KINDS = Object.keys(PAGES) as PageKind[];

export const pageTitle = (kind: PageKind) => PAGES[kind].title ?? PAGES[kind].label;

/** Every shortcut of the app, for the dialog that opens with "?". */
export const SHORTCUTS: ShortcutGroup[] = [
  {
    label: "Go to",
    shortcuts: PAGE_KINDS.flatMap((kind) => {
      const { shortcut } = PAGES[kind];
      return shortcut ? [{ keys: shortcut, label: pageTitle(kind) }] : [];
    }),
  },
  {
    label: "Everywhere",
    shortcuts: [
      { keys: "mod+k", label: "Search commands, services and APIs" },
      { keys: "mod+shift+l", label: "Switch between light and dark" },
      { keys: "mod+b", label: "Fold the sidebar" },
      { keys: "?", label: "Show this list" },
    ],
  },
];
