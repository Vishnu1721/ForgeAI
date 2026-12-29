"use client";

import { Factory, ShieldAlert } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { writeSession } from "@/lib/session";

/**
 * Development sign-in. The backend accepts these demo tokens only outside production mode.
 * Replaced by credential-based JWT login in the authentication milestone.
 */
const DEMO = [
  { token: "demo-sales", label: "Demo tenant · Sales representative" },
  { token: "demo-manager", label: "Demo tenant · Sales manager" },
  { token: "other-sales", label: "Other tenant · Sales representative" },
];

export function SignIn({ error }: { error?: string }) {
  return (
    <div className="flex min-h-svh items-center justify-center bg-muted/40 p-4">
      <Card className="w-full max-w-md">
        <CardHeader>
          <div className="mb-2 flex size-10 items-center justify-center rounded-lg bg-primary text-primary-foreground">
            <Factory className="size-5" />
          </div>
          <CardTitle className="text-xl">Sign in to ForgeAI</CardTitle>
          <CardDescription>Industrial sales automation workspace</CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          {error && (
            <p role="alert" className="rounded-md bg-destructive/10 p-2 text-sm text-destructive">
              {error}
            </p>
          )}
          <div className="flex items-start gap-2 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
            <ShieldAlert className="mt-0.5 size-4 shrink-0" aria-hidden />
            Development identities only. The backend rejects demo tokens in production mode.
          </div>
          {DEMO.map((d) => (
            <Button key={d.token} variant="outline" className="w-full justify-start" onClick={() => writeSession(d)}>
              {d.label}
            </Button>
          ))}
        </CardContent>
      </Card>
    </div>
  );
}
