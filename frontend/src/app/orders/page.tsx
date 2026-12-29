"use client";

import { useRouter } from "next/navigation";
import { PageHeader } from "@/components/page";
import { DataTable, useTableState, type Column } from "@/components/data-table";
import { StatusBadge } from "@/components/status-badge";
import { dateTime, money, shortId } from "@/lib/format";
import { useOrders } from "@/lib/queries";
import type { Order } from "@/lib/types";

export default function OrdersPage() {
  const router = useRouter();
  const table = useTableState({ sort: "-created_at" });
  const orders = useOrders(table.params);
  const columns: Column<Order>[] = [
    { key: "id", header: "Order", cell: (o) => <span className="font-mono text-xs">{o.number ?? shortId(o.id)}</span> },
    { key: "quote_id", header: "Quotation", cell: (o) => <span className="font-mono text-xs">{shortId(o.quote_id)}</span> },
    { key: "created_at", header: "Created", sortable: true, cell: (o) => dateTime(o.created_at) },
    { key: "total", header: "Booked value", sortable: true, align: "right", cell: (o) => <span className="font-medium">{money(o.total)}</span> },
    { key: "status", header: "Status", sortable: true, cell: (o) => <StatusBadge status={o.status} /> },
  ];
  return (
    <>
      <PageHeader title="Orders" description="Orders created from accepted quotations. Inventory is reserved atomically on creation." />
      <DataTable caption="Orders" table={table} query={orders} columns={columns} statuses={["reserved", "confirmed", "shipped", "cancelled"]} emptyTitle="No orders yet" emptyDescription="Orders appear when a sent quotation is accepted." onRowClick={(o) => router.push(`/quotes/${o.quote_id}`)} />
    </>
  );
}
