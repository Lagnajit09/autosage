/** Number / time formatting shared by the Agent Dashboard cards. */

export const formatNumber = (n: number): string => n.toLocaleString();

/** 950 → "950", 18_412 → "18.4k", 2_300_000 → "2.3M". */
export const compactNumber = (n: number): string => {
  if (n < 1000) return String(Math.round(n));
  if (n < 1_000_000) {
    const k = n / 1000;
    return `${k.toFixed(k >= 100 ? 0 : 1).replace(/\.0$/, "")}k`;
  }
  const m = n / 1_000_000;
  return `${m.toFixed(m >= 100 ? 0 : 1).replace(/\.0$/, "")}M`;
};

/** 0.42 → "0.4s", 12.3 → "12s", 75 → "1m 15s". */
export const formatDuration = (seconds: number | null | undefined): string => {
  if (seconds == null) return "—";
  if (seconds < 10) return `${seconds.toFixed(1).replace(/\.0$/, "")}s`;
  if (seconds < 60) return `${Math.round(seconds)}s`;
  const m = Math.floor(seconds / 60);
  return `${m}m ${String(Math.round(seconds % 60)).padStart(2, "0")}s`;
};

/** "read_run_logs" → "Read run logs". */
export const toolLabel = (name: string): string => {
  const words = name.replace(/_/g, " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : name;
};

export const formatClock = (iso: string): string =>
  new Date(iso).toLocaleTimeString(undefined, {
    hour: "2-digit",
    minute: "2-digit",
  });

export const percent = (part: number, whole: number): string =>
  whole > 0 ? `${Math.round((part / whole) * 100)}%` : "0%";
