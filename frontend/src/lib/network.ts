// A remote server may have high latency even on broadband. Use throughput when available.
export function constrainedNetwork() {
  if (typeof navigator === "undefined") return true;
  const network = (navigator as Navigator & {
    connection?: { saveData?: boolean; downlink?: number; effectiveType?: string; type?: string };
  }).connection;
  if (!network) return false;
  if (network.saveData || network.type === "cellular" || network.effectiveType?.includes("2g")) return true;
  return network.downlink !== undefined ? network.downlink < 3 : network.effectiveType === "3g";
}
