import type { Metadata } from "next";
import { Suspense } from "react";
import { Geist, Geist_Mono } from "next/font/google";
import { Factory } from "lucide-react";
import "./globals.css";
import { Providers } from "@/components/providers";
import { AppShell } from "@/components/app-shell";

const geistSans = Geist({ variable: "--font-geist-sans", subsets: ["latin"] });
const geistMono = Geist_Mono({ variable: "--font-geist-mono", subsets: ["latin"] });

export const metadata: Metadata = {
  title: { default: "ForgeAI", template: "%s · ForgeAI" },
  description: "Agentic industrial sales automation: RFQ intake, product matching, pricing, approvals and orders.",
};

function ShellFallback() {
  return (
    <div className="flex min-h-svh items-center justify-center gap-3 text-muted-foreground" role="status">
      <Factory className="size-5 animate-pulse" aria-hidden />
      <span>Loading ForgeAI…</span>
    </div>
  );
}

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" suppressHydrationWarning className={`${geistSans.variable} ${geistMono.variable} h-full antialiased`}>
      <body className="min-h-full font-sans">
        <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:z-50 focus:m-2 focus:rounded focus:bg-background focus:p-2">
          Skip to content
        </a>
        <Suspense fallback={<ShellFallback />}>
          <Providers>
            <AppShell>{children}</AppShell>
          </Providers>
        </Suspense>
      </body>
    </html>
  );
}
