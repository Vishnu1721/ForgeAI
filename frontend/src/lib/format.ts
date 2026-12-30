const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const compactUsd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", notation: "compact", maximumFractionDigits: 1 });

/** Format integer cents as USD. */
export function money(cents: number | null | undefined, compact = false): string {
  if (cents === null || cents === undefined || Number.isNaN(cents)) return "—";
  return (compact ? compactUsd : usd).format(cents / 100);
}

export function percent(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `${value.toFixed(digits)}%`;
}

export function toDate(value: number | string | null | undefined): Date | null {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value === "number") return new Date(value < 1e12 ? value * 1000 : value);
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function dateTime(value: number | string | null | undefined): string {
  const d = toDate(value);
  if (!d) return "—";
  // ISO calendar dates are not instants: UTC formatting prevents a day shift west of UTC.
  if (typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value)) {
    return d.toLocaleDateString("en-US", { dateStyle: "medium", timeZone: "UTC" });
  }
  return d.toLocaleString("en-US", {
    year: "numeric", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short",
  });
}

export function shortId(id: string) {
  return id.length > 10 ? `${id.slice(0, 8)}…` : id;
}

export function titleCase(s: string) {
  return s.replace(/[_-]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

/** Legacy persisted Decimal labels may contain scientific notation (e.g. −1E+1%). */
export function waterfallLabel(label: string): string {
  return label.replace(/(\d+(?:\.\d+)?[eE][+-]?\d+)(?=%$)/, (raw) => {
    const n = Number(raw);
    return Number.isFinite(n) && n >= 0 && n <= 100 ? String(n) : raw;
  });
}
