import { cn } from "@/lib/utils";
import { titleCase } from "@/lib/format";

const STYLES: Record<string, string> = {
  clarification: "bg-amber-100 text-amber-900 dark:bg-amber-900/30 dark:text-amber-200",
  review: "bg-sky-100 text-sky-900 dark:bg-sky-900/30 dark:text-sky-200",
  approval: "bg-violet-100 text-violet-900 dark:bg-violet-900/30 dark:text-violet-200",
  approved: "bg-emerald-100 text-emerald-900 dark:bg-emerald-900/30 dark:text-emerald-200",
  sent: "bg-blue-100 text-blue-900 dark:bg-blue-900/30 dark:text-blue-200",
  ordered: "bg-green-600 text-white",
  rejected: "bg-zinc-200 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300",
  stale: "bg-orange-100 text-orange-900",
  completed: "bg-emerald-100 text-emerald-900",
  running: "bg-blue-100 text-blue-900",
  retryable: "bg-orange-100 text-orange-900",
  partial: "bg-amber-100 text-amber-900",
  queued: "bg-sky-100 text-sky-900",
  sending: "bg-sky-100 text-sky-900",
  blocked: "bg-red-100 text-red-900",
  dead: "bg-red-200 text-red-950",
  simulated: "bg-zinc-100 text-zinc-700",
  smtp: "bg-emerald-100 text-emerald-900",
  failed: "bg-red-100 text-red-900",
  extracted: "bg-sky-100 text-sky-900",
  awaiting_approval: "bg-violet-100 text-violet-900",
  awaiting_customer: "bg-blue-100 text-blue-900",
  confirming: "bg-sky-100 text-sky-900",
  expired: "bg-zinc-200 text-zinc-700",
  superseded: "bg-zinc-100 text-zinc-500 line-through",
  needs_customer: "bg-amber-100 text-amber-900",
  reserved: "bg-sky-100 text-sky-900",
  shipped: "bg-indigo-100 text-indigo-900",
  delivered: "bg-emerald-100 text-emerald-900",
};

export function StatusBadge({ status, className }: { status: string | undefined | null; className?: string }) {
  const s = status ?? "unknown";
  return (
    <span
      className={cn(
        "inline-flex h-5 items-center rounded-full px-2 text-xs font-medium whitespace-nowrap",
        STYLES[s] ?? "bg-muted text-muted-foreground",
        className,
      )}
    >
      {titleCase(s)}
    </span>
  );
}
