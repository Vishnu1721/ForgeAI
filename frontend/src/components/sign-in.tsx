"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Factory, Loader2, LogIn, ShieldAlert } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { login } from "@/lib/session";

/** Seeded development accounts (only offered when the backend reports development mode). */
const DEV_PASSWORD = "ForgeAI-Demo-2026!";
const DEMO = [
  { email: "sales@demo.example", label: "Demo tenant · Sales representative" },
  { email: "manager@demo.example", label: "Demo tenant · Sales manager" },
  { email: "admin@demo.example", label: "Demo tenant · Administrator" },
  { email: "sales@other.example", label: "Other tenant · Sales representative" },
];

export function SignIn({ error: initialError }: { error?: string }) {
  const config = useQuery({
    queryKey: ["auth-config"],
    queryFn: async () => (await (await fetch("/api/auth/config")).json()) as { demo_accounts: boolean },
  });
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState(initialError ?? "");
  const [busy, setBusy] = useState(false);

  async function submit(e?: React.FormEvent, creds?: { email: string; password: string }) {
    e?.preventDefault();
    setBusy(true);
    setError("");
    try {
      await login(creds?.email ?? email, creds?.password ?? password);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign-in failed");
    } finally {
      setBusy(false);
    }
  }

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
        <CardContent className="space-y-4">
          <form className="space-y-3" onSubmit={submit}>
            <div className="space-y-1.5">
              <Label htmlFor="email">Work email</Label>
              <Input id="email" type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="password">Password</Label>
              <Input id="password" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
            </div>
            {error && (
              <p role="alert" className="rounded-md bg-destructive/10 p-2 text-sm text-destructive">
                {error}
              </p>
            )}
            <Button type="submit" className="w-full" disabled={busy}>
              {busy ? <Loader2 className="animate-spin" /> : <LogIn />} Sign in
            </Button>
          </form>
          {config.data?.demo_accounts && (
            <div className="space-y-2 border-t pt-4">
              <div className="flex items-start gap-2 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
                <ShieldAlert className="mt-0.5 size-4 shrink-0" aria-hidden />
                <span>
                  Development mode: seeded demo accounts (password <code className="font-mono">{DEV_PASSWORD}</code>). Unavailable in production.
                </span>
              </div>
              {DEMO.map((d) => (
                <Button key={d.email} variant="outline" className="w-full justify-start" disabled={busy} onClick={() => submit(undefined, { email: d.email, password: DEV_PASSWORD })}>
                  {d.label}
                </Button>
              ))}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
