export function serviceOwner(repo: string, service: string) {
  return [repo || "Unknown repository", service || "No service"].join("::");
}

/** Older snapshots may have no provenance field at all. */
export function indexOrigin(plugin?: string) {
  return plugin === undefined ? "" : plugin ? `Plugin · ${plugin}` : "Native";
}

/** Manual graph corrections show their version-controlled source. */
export function evidenceLabel(rule?: string, props?: Record<string, string>, fallback = "unknown rule"): string {
  if (!rule?.startsWith("manual:")) return rule || fallback;
  const source = props?.source_file || rule.slice("manual:".length).split("#", 1)[0];
  return source ? `manual (${source})` : "manual";
}
