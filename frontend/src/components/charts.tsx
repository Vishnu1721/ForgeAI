"use client";

import { Bar, BarChart, CartesianGrid, Cell, Legend, Line, LineChart, Pie, PieChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { money, titleCase } from "@/lib/format";

export const PALETTE = ["#2563eb", "#7c3aed", "#059669", "#d97706", "#dc2626", "#0891b2", "#4b5563", "#db2777"];

const axis = { fontSize: 12, stroke: "var(--muted-foreground)" };

export function StatusBarChart({ data, onSelect }: { data: Record<string, number>; onSelect?: (status: string) => void }) {
  const rows = Object.entries(data).map(([status, count]) => ({ status, label: titleCase(status), count }));
  return (
    <div className="h-64" role="img" aria-label={`Quotes by status: ${rows.map((r) => `${r.label} ${r.count}`).join(", ")}`}>
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={rows} margin={{ left: -16 }}>
          <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="var(--border)" />
          <XAxis dataKey="label" tick={axis} />
          <YAxis allowDecimals={false} tick={axis} />
          <Tooltip cursor={{ fill: "var(--muted)" }} />
          <Bar dataKey="count" name="Quotes" radius={[4, 4, 0, 0]} onClick={(d) => onSelect?.((d as unknown as { status: string }).status)} className={onSelect ? "cursor-pointer" : undefined}>
            {rows.map((_, i) => (
              <Cell key={i} fill={PALETTE[i % PALETTE.length]} />
            ))}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

export function MoneyBarChart({ data, xKey, bars, height = 280 }: { data: Record<string, unknown>[]; xKey: string; bars: { key: string; name: string }[]; height?: number }) {
  return (
    <div style={{ height }} role="img" aria-label={`Chart of ${bars.map((b) => b.name).join(" and ")} by ${xKey}`}>
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ left: 8 }}>
          <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="var(--border)" />
          <XAxis dataKey={xKey} tick={axis} interval={0} angle={data.length > 6 ? -20 : 0} textAnchor={data.length > 6 ? "end" : "middle"} height={data.length > 6 ? 60 : 30} />
          <YAxis tick={axis} tickFormatter={(v) => money(Number(v), true)} />
          <Tooltip formatter={(v) => money(Number(v))} cursor={{ fill: "var(--muted)" }} />
          <Legend />
          {bars.map((b, i) => (
            <Bar key={b.key} dataKey={b.key} name={b.name} fill={PALETTE[i % PALETTE.length]} radius={[4, 4, 0, 0]} />
          ))}
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

export function TrendLineChart({ data, xKey, lines, format = "money", height = 280 }: { data: Record<string, unknown>[]; xKey: string; lines: { key: string; name: string }[]; format?: "money" | "percent" | "number"; height?: number }) {
  const fmt = (v: unknown) => (format === "money" ? money(Number(v), true) : format === "percent" ? `${Number(v).toFixed(1)}%` : String(v));
  return (
    <div style={{ height }} role="img" aria-label={`Trend of ${lines.map((l) => l.name).join(" and ")}`}>
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} margin={{ left: 8 }}>
          <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="var(--border)" />
          <XAxis dataKey={xKey} tick={axis} />
          <YAxis tick={axis} tickFormatter={fmt} />
          <Tooltip formatter={(v) => (format === "money" ? money(Number(v)) : fmt(v))} />
          <Legend />
          {lines.map((l, i) => (
            <Line key={l.key} type="monotone" dataKey={l.key} name={l.name} stroke={PALETTE[i % PALETTE.length]} strokeWidth={2} dot={{ r: 3 }} />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}

export function ShareDonut({ data }: { data: { name: string; value: number }[] }) {
  return (
    <div className="h-64" role="img" aria-label={`Share: ${data.map((d) => `${d.name} ${money(d.value)}`).join(", ")}`}>
      <ResponsiveContainer width="100%" height="100%">
        <PieChart>
          <Pie data={data} dataKey="value" nameKey="name" innerRadius={55} outerRadius={90} paddingAngle={2}>
            {data.map((_, i) => (
              <Cell key={i} fill={PALETTE[i % PALETTE.length]} />
            ))}
          </Pie>
          <Tooltip formatter={(v) => money(Number(v))} />
          <Legend />
        </PieChart>
      </ResponsiveContainer>
    </div>
  );
}
