"use client";

import { useRouter } from "next/navigation";
import { PackageCheck, Truck, XCircle } from "lucide-react";
import { PageHeader } from "@/components/page";
import { DataTable, useTableState, type Column } from "@/components/data-table";
import { StatusBadge } from "@/components/status-badge";
import { ConfirmAction } from "@/components/confirm-action";
import { apiPost } from "@/lib/api";
import { dateTime, money, shortId } from "@/lib/format";
import { useApiMutation, useMe, useOrders } from "@/lib/queries";
import type { Order } from "@/lib/types";

export default function OrdersPage() {
  const router = useRouter();
  const table = useTableState({ sort: "-created_at" });
  const orders = useOrders(table.params);
  const me = useMe();
  const canFulfil = !!me.data?.permissions?.includes("order:fulfil");
  const act = useApiMutation(({ id, action }: { id: string; action: string }) => apiPost<Order>(`/orders/${id}/${action}`), {
    invalidate: ["orders", "analytics-overview"],
    success: (o) => `Order ${o.number ?? ""} is now ${o.status}`,
  });
  const columns: Column<Order>[] = [
    { key: "id", header: "Order", cell: (o) => <span className="font-mono text-xs">{o.number ?? shortId(o.id)}</span> },
    { key: "customer", header: "Customer", cell: (o) => o.customer ?? "—" },
    { key: "created_at", header: "Booked", sortable: true, cell: (o) => <span className="whitespace-nowrap">{dateTime(o.created_at)}</span> },
    { key: "delivered_at", header: "Delivered", cell: (o) => <span className="whitespace-nowrap">{o.delivered_at ? dateTime(o.delivered_at) : "—"}</span> },
    { key: "total", header: "Value", sortable: true, align: "right", cell: (o) => <span className="font-medium">{money(o.total)}</span> },
    { key: "status", header: "Status", sortable: true, cell: (o) => <StatusBadge status={o.status} /> },
    { key: "external_ref", header: "ERP", cell: (o) => <span className="font-mono text-xs">{o.external_ref ?? "—"}</span> },
  ];
  if (canFulfil) {
    columns.push({
      key: "actions",
      header: "Fulfilment",
      cell: (o) => (
        <div className="flex gap-1" onClick={(e) => e.stopPropagation()}>
          {o.status === "reserved" && (
            <ConfirmAction size="xs" variant="outline" icon={<Truck />} label="Ship" title={`Mark ${o.number} shipped?`} description="Records the shipment time. Revenue is recognized at delivery." onConfirm={() => act.mutateAsync({ id: o.id, action: "ship" })} />
          )}
          {["reserved", "shipped"].includes(o.status) && (
            <ConfirmAction size="xs" variant="outline" icon={<PackageCheck />} label="Deliver" title={`Mark ${o.number} delivered?`} description="Records proof of delivery and recognizes the order's revenue now." onConfirm={() => act.mutateAsync({ id: o.id, action: "deliver" })} />
          )}
          {o.status === "reserved" && !o.external_ref && (
            <ConfirmAction size="xs" variant="ghost" icon={<XCircle />} label="Cancel" title={`Cancel ${o.number}?`} description="Releases the reserved inventory. Cancelled orders stay in bookings and are reported as cancellations." confirmLabel="Cancel order" onConfirm={() => act.mutateAsync({ id: o.id, action: "cancel" })} />
          )}
        </div>
      ),
    });
  }
  return (
    <>
      <PageHeader title="Orders" description="Orders from accepted quotations: reserved → shipped → delivered (revenue recognized). ERP shipment and delivery events sync automatically." />
      <DataTable caption="Orders" table={table} query={orders} columns={columns} statuses={["reserved", "shipped", "delivered", "cancelled"]} emptyTitle="No orders yet" emptyDescription="Orders appear when a sent quotation is accepted." onRowClick={(o) => router.push(`/quotes/${o.quote_id}`)} />
    </>
  );
}
