"use client";

import { useState } from "react";
import { Info, PencilLine } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { PageHeader } from "@/components/page";
import { DataTable, useTableState, type Column } from "@/components/data-table";
import { Spinner, ErrorState } from "@/components/states";
import { apiGet, apiPost } from "@/lib/api";
import { useApiMutation, useMe, useProducts } from "@/lib/queries";
import { money } from "@/lib/format";
import type { Product } from "@/lib/types";

type CostChange = { old: number; new: number; recommended_unit_price: number; affected_quotes: string[] };
type Guidance = { product: Product; recommended_unit_price: number; alternatives: Product[]; warning: string };

function RepriceDialog({ product, onClose }: { product: Product | null; onClose: () => void }) {
  const [dollars, setDollars] = useState("");
  const [result, setResult] = useState<CostChange | null>(null);
  const cents = Math.round(Number(dollars) * 100);
  const valid = Number.isFinite(cents) && cents > 0 && cents <= 100_000_000;
  const change = useApiMutation((v: { sku: string; cost: number }) => apiPost<CostChange>(`/products/${encodeURIComponent(v.sku)}/cost`, { cost: v.cost }), {
    invalidate: ["products", "quotes", "audit"],
    success: "Unit cost updated",
  });
  return (
    <Dialog open={!!product} onOpenChange={(o) => { if (!o) { setResult(null); setDollars(""); onClose(); } }}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Update unit cost · {product?.id}</DialogTitle>
          <DialogDescription>
            {product?.name}. Current cost {money(product?.cost)} per {product?.unit}. Open quotations with this SKU are re-validated before dispatch.
          </DialogDescription>
        </DialogHeader>
        {result ? (
          <div className="space-y-1 text-sm">
            <p>
              Cost changed {money(result.old)} → <strong>{money(result.new)}</strong>
            </p>
            <p>Recommended unit price at target margin: {money(result.recommended_unit_price)}</p>
            <p>Quotations referencing this SKU: {result.affected_quotes.length}</p>
          </div>
        ) : (
          <form
            id="reprice"
            className="space-y-2"
            onSubmit={async (e) => {
              e.preventDefault();
              if (product && valid) setResult(await change.mutateAsync({ sku: product.id, cost: cents }));
            }}
          >
            <Label htmlFor="cost">New unit cost (USD)</Label>
            <Input id="cost" inputMode="decimal" type="number" step="0.01" min="0.01" value={dollars} onChange={(e) => setDollars(e.target.value)} aria-invalid={!!dollars && !valid} required />
          </form>
        )}
        <DialogFooter>
          {!result && (
            <Button type="submit" form="reprice" disabled={!valid || change.isPending}>
              Save cost
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function GuidanceSheet({ sku, onClose }: { sku: string | null; onClose: () => void }) {
  const g = useQuery({ queryKey: ["guidance", sku], queryFn: () => apiGet<Guidance>(`/guidance/${encodeURIComponent(sku!)}`), enabled: !!sku });
  return (
    <Sheet open={!!sku} onOpenChange={(o) => !o && onClose()}>
      <SheetContent className="w-full overflow-y-auto sm:max-w-md">
        <SheetHeader>
          <SheetTitle>Sales guidance · {sku}</SheetTitle>
          <SheetDescription>Pricing guidance and same-unit candidates. Candidates are not approved substitutes.</SheetDescription>
        </SheetHeader>
        <div className="space-y-4 px-4 pb-6 text-sm">
          {g.isPending ? (
            <Spinner />
          ) : g.isError ? (
            <ErrorState error={g.error} />
          ) : (
            <>
              <p className="font-medium">{g.data.product.name}</p>
              <p>Recommended unit price: <strong>{money(g.data.recommended_unit_price)}</strong> / {g.data.product.unit}</p>
              <p className="rounded-md bg-amber-50 p-2 text-amber-900">{g.data.warning}</p>
              <ul className="divide-y rounded-md border">
                {g.data.alternatives.map((a) => (
                  <li key={a.id} className="flex justify-between p-2">
                    <span>{a.name}</span>
                    <span className="font-mono text-xs">{a.id}</span>
                  </li>
                ))}
              </ul>
            </>
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}

export default function CatalogPage() {
  const me = useMe();
  const isManager = me.data?.role === "manager" || me.data?.role === "admin";
  const table = useTableState({ sort: "id" });
  const products = useProducts(table.params);
  const [editing, setEditing] = useState<Product | null>(null);
  const [guide, setGuide] = useState<string | null>(null);

  const columns: Column<Product>[] = [
    { key: "id", header: "SKU", sortable: true, cell: (p) => <span className="font-mono text-xs">{p.id}</span> },
    { key: "name", header: "Product", sortable: true, cell: (p) => p.name },
    ...(products.data?.items.some((p) => p.category) ? [{ key: "category", header: "Category", sortable: true, cell: (p: Product) => p.category ?? "—" }] : []),
    { key: "unit", header: "Unit", cell: (p) => p.unit },
    ...(products.data?.items.some((p) => p.cost !== undefined)
      ? [{ key: "cost", header: "Unit cost", sortable: true, align: "right" as const, cell: (p: Product) => money(p.cost) }]
      : []),
    { key: "stock", header: "Stock", sortable: true, align: "right", cell: (p) => <span className={p.stock <= 0 ? "text-destructive" : undefined}>{p.stock.toLocaleString()}</span> },
    {
      key: "actions",
      header: "Actions",
      cell: (p) => (
        <div className="flex gap-1" onClick={(e) => e.stopPropagation()}>
          <Button variant="ghost" size="xs" onClick={() => setGuide(p.id)}>
            <Info /> Guidance
          </Button>
          {isManager && (
            <Button variant="ghost" size="xs" onClick={() => setEditing(p)}>
              <PencilLine /> Cost
            </Button>
          )}
        </div>
      ),
    },
  ];
  return (
    <>
      <PageHeader title="Product catalog" description="ERP catalog for this tenant, with inventory on hand." />
      <DataTable caption="Product catalog" table={table} query={products} columns={columns} searchPlaceholder="Search SKU or product…" emptyTitle="No products found" />
      <RepriceDialog product={editing} onClose={() => setEditing(null)} />
      <GuidanceSheet sku={guide} onClose={() => setGuide(null)} />
    </>
  );
}
