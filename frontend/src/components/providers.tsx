"use client";

import { use, useEffect, useState } from "react";
import { browser } from "react-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ThemeProvider } from "next-themes";
import { TooltipProvider } from "@/components/ui/tooltip";
import { Toaster } from "@/components/ui/sonner";
import { ApiError } from "@/lib/api";
import { readSession, subscribeSession } from "@/lib/session";

export function Providers({ children }: { children: React.ReactNode }) {
  // The workspace is an authenticated, token-based client app: render it only in the browser.
  use(browser("The ForgeAI workspace reads the session token from browser storage."));
  const [client] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            staleTime: 10_000,
            refetchOnWindowFocus: false,
            retry: (count, error) => !(error instanceof ApiError && error.status < 500) && count < 2,
          },
        },
      }),
  );
  // Never let one user's cached data survive into the next session (possibly another tenant).
  useEffect(() => {
    const unsubscribe = subscribeSession(() => {
      if (!readSession()) client.clear();
    });
    return () => {
      unsubscribe();
    };
  }, [client]);
  return (
    <ThemeProvider attribute="class" defaultTheme="light" enableSystem disableTransitionOnChange>
      <QueryClientProvider client={client}>
        <TooltipProvider delayDuration={200}>
          {children}
          <Toaster richColors position="top-right" />
        </TooltipProvider>
      </QueryClientProvider>
    </ThemeProvider>
  );
}
