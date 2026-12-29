"use client";

import { useSyncExternalStore } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { ApiError, apiGet, apiList, apiPost, type ListParams } from "./api";
import { readSession, subscribeSession } from "./session";
import type {
  AnalyticsSummary,
  AuditEntry,
  Customer,
  InboxEntry,
  IntegrationStatus,
  Me,
  Order,
  OutboxMessage,
  PricingPolicy,
  Product,
  Quote,
  WorkflowRow,
} from "./types";

let cachedRaw: string | null = null;
let cachedSession: ReturnType<typeof readSession> = null;
function snapshot() {
  const s = readSession();
  const raw = s ? JSON.stringify(s) : null;
  if (raw !== cachedRaw) {
    cachedRaw = raw;
    cachedSession = s;
  }
  return cachedSession;
}

export function useSession() {
  return useSyncExternalStore(subscribeSession, snapshot, () => null);
}

export function useMe() {
  const session = useSession();
  return useQuery({ queryKey: ["me", session?.token], queryFn: () => apiGet<Me>("/me"), enabled: !!session });
}

export function useList<T>(resource: string, params: ListParams = {}, enabled = true) {
  return useQuery({
    queryKey: [resource, params],
    queryFn: () => apiList<T>(`/${resource}`, params),
    placeholderData: keepPreviousData,
    enabled,
  });
}

export const useQuotes = (p?: ListParams) => useList<Quote>("quotes", p);
export const useProducts = (p?: ListParams) => useList<Product>("products", p);
export const useCustomers = (p?: ListParams) => useList<Customer>("customers", p);
export const useOrders = (p?: ListParams) => useList<Order>("orders", p);
export const useOutbox = (p?: ListParams) => useList<OutboxMessage>("outbox", p);
export const useAudit = (p?: ListParams) => useList<AuditEntry>("audit", p);
export const useInbox = (p?: ListParams) => useList<InboxEntry>("inbox", p);
export const useWorkflows = (p?: ListParams) => useList<WorkflowRow>("workflows", p);

export function useQuote(id: string | undefined) {
  return useQuery({ queryKey: ["quote", id], queryFn: () => apiGet<Quote>(`/quotes/${encodeURIComponent(id!)}`), enabled: !!id });
}

export function useAnalytics(params?: Record<string, string | number | undefined>) {
  return useQuery({ queryKey: ["analytics", params], queryFn: () => apiGet<AnalyticsSummary>("/analytics/summary", params) });
}

export function usePolicy() {
  return useQuery({ queryKey: ["policy"], queryFn: () => apiGet<PricingPolicy>("/pricing/policy") });
}

export function useIntegrations() {
  return useQuery({ queryKey: ["integrations"], queryFn: () => apiGet<IntegrationStatus>("/integrations/status") });
}

/** Mutation helper that toasts errors and invalidates the given query keys on success. */
export function useApiMutation<TVars, TResult = unknown>(
  fn: (vars: TVars) => Promise<TResult>,
  opts: { invalidate?: string[]; success?: string | ((r: TResult) => string) } = {},
) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSuccess: (result) => {
      (opts.invalidate ?? []).forEach((key) => qc.invalidateQueries({ queryKey: [key] }));
      if (opts.success) toast.success(typeof opts.success === "function" ? opts.success(result) : opts.success);
    },
    onError: (error: Error) =>
      toast.error(error.message, error instanceof ApiError && error.requestId ? { description: `Reference ${error.requestId}` } : undefined),
  });
}

export const QUOTE_KEYS = ["quotes", "quote", "analytics", "orders", "outbox", "audit", "inbox", "workflows", "products"];

export function useQuoteAction() {
  return useApiMutation(({ id, action }: { id: string; action: string }) => apiPost<Quote>(`/quotes/${encodeURIComponent(id)}/${action}`), {
    invalidate: QUOTE_KEYS,
    success: (q) => `Quote is now ${q.status}`,
  });
}
