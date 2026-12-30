import {
  Bot, FolderGit2, Keyboard, Moon, Palette as Colours, PanelLeft, Plus, RefreshCw, Sun, TriangleAlert,
} from "lucide-react";
import { CommandPalette, plural, useShell, useTheme, type CommandGroup } from "@arc-ui/react";
import { PAGES, PAGE_KINDS, pageTitle, useNavigation } from "@components";
import { nodeLabel } from "@base/catalog";
import type { GNode } from "@base/types";

/** Search that reaches every page, service, API and action. */
export function Palette({ services, apis, onClose, onShortcuts, onReconnect }: {
  services: GNode[]; apis: GNode[];
  onClose: () => void; onShortcuts: () => void; onReconnect: () => void;
}) {
  const { go } = useNavigation();
  const { resolved, toggle, setTheme } = useTheme();
  const sidebar = useShell();
  const dark = resolved === "dark";
  const Service = PAGES.services.icon;
  const Api = PAGES.apis.icon;

  const groups: CommandGroup[] = [
    {
      label: "Suggestions",
      items: [
        { label: "Ask Axon…", icon: <Bot size={16} />, onSelect: () => go({ kind: "ask" }) },
        { label: "Index a repo", icon: <Plus size={16} />, onSelect: () => go({ kind: "services" }) },
        { label: "Onboard a repo", icon: <FolderGit2 size={16} />, onSelect: () => go({ kind: "onboard" }) },
        {
          label: dark ? "Switch to light mode" : "Switch to dark mode",
          icon: dark ? <Sun size={16} /> : <Moon size={16} />, shortcut: "mod+shift+l", onSelect: toggle,
        },
        { label: "Colour theme", sub: "a hint of your colour", icon: <Colours size={16} />, onSelect: () => setTheme("colour") },
        { label: "Toggle sidebar", icon: <PanelLeft size={16} />, shortcut: "mod+b", onSelect: sidebar.toggle },
        { label: "Keyboard shortcuts", icon: <Keyboard size={16} />, shortcut: "?", onSelect: onShortcuts },
      ],
    },
    {
      label: "Navigation",
      items: [
        ...PAGE_KINDS.map((kind) => {
          const { icon: Icon, shortcut } = PAGES[kind];
          return { label: `Go to ${pageTitle(kind)}`, icon: <Icon size={16} />, shortcut, onSelect: () => go({ kind }) };
        }),
        ...(__AXON_DEMO__ ? [] : [{ label: "Reconnect to API", icon: <RefreshCw size={16} />, onSelect: onReconnect }]),
      ],
    },
    {
      label: "Services",
      items: services.map((s) => ({
        id: s.id, label: s.service_id, sub: s.repo_id, end: plural(s.api_count ?? 0, "API"),
        icon: <Service size={16} />, onSelect: () => go({ kind: "service", id: s.service_id, repo: s.repo_id }),
      })),
    },
    {
      label: "APIs",
      items: apis.map((a) => {
        const deprecated = a.props.deprecated === "true";
        return {
          id: a.id, label: nodeLabel(a), sub: `${a.repo_id}::${a.service_id}${deprecated ? " · deprecated" : ""}`,
          keywords: a.props.operation_id, end: a.props.operation_id,
          icon: deprecated ? <TriangleAlert size={16} /> : <Api size={16} />, onSelect: () => go({ kind: "api", id: a.id }),
        };
      }),
    },
  ];
  return <CommandPalette groups={groups} onClose={onClose}
    emptyHint="Try an API path (/v1/charges), a service name, or a command like “ask”." />;
}
