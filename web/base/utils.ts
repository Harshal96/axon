/** Manual graph corrections show their version-controlled source. */
export function evidenceLabel(rule?: string, props?: Record<string, string>, fallback = "unknown rule"): string {
  if (!rule?.startsWith("manual:")) return rule || fallback;
  const source = props?.source_file || rule.slice("manual:".length).split("#", 1)[0];
  return source ? `manual (${source})` : "manual";
}
