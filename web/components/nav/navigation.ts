import { createContext, useContext } from "react";
import { routeUrl } from "@base/routing";
import type { Route } from "@base/types";

export interface Navigation {
  route: Route;
  /** Address of a page. Without a repository of its own it stays in the one that is open. */
  href: (next: Route) => string;
  /** Opens a page. `replace` leaves no step for Back, for example while someone types a filter. */
  go: (next: Route, replace?: boolean) => void;
}

/** The app provides it. Without the app every page still has its address. */
export const NavigationContext = createContext<Navigation>({
  route: { kind: "apis" },
  href: routeUrl,
  go: (next) => window.location.assign(routeUrl(next)),
});

/** Where the app is, and the ways to its other pages. */
export const useNavigation = () => useContext(NavigationContext);
