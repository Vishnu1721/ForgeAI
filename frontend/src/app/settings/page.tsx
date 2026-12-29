"use client";

import { useTheme } from "next-themes";
import { Plug } from "lucide-react";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { PageHeader, Section } from "@/components/page";
import { QueryState } from "@/components/states";
import { StatusBadge } from "@/components/status-badge";
import { useIntegrations, useMe } from "@/lib/queries";
import { titleCase } from "@/lib/format";
import { UserAdmin } from "@/components/user-admin";
import { McpConsole } from "@/components/mcp-console";

export default function SettingsPage() {
  const me = useMe();
  const integrations = useIntegrations();
  const { resolvedTheme, setTheme } = useTheme();
  return (
    <>
      <PageHeader title="Settings & integrations" description="Session, appearance and connector health." />
      <div className="grid gap-6 lg:grid-cols-2">
        <Section title="Session">
          <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2 text-sm">
            <dt className="text-muted-foreground">Tenant</dt>
            <dd>{me.data?.tenant}</dd>
            <dt className="text-muted-foreground">Role</dt>
            <dd>{me.data?.role && titleCase(me.data.role)}</dd>
            {me.data?.email && (
              <>
                <dt className="text-muted-foreground">User</dt>
                <dd>{me.data.email}</dd>
              </>
            )}
          </dl>
        </Section>
        <Section title="Appearance">
          <div className="flex items-center gap-3">
            <Switch id="dark" checked={resolvedTheme === "dark"} onCheckedChange={(v) => setTheme(v ? "dark" : "light")} />
            <Label htmlFor="dark">Dark mode</Label>
          </div>
        </Section>
        {me.data?.permissions?.includes("user:manage") && (
          <Section title="Users & roles" description="Role changes and deactivation take effect on the user's next request; their sessions are revoked." className="lg:col-span-2">
            <UserAdmin />
          </Section>
        )}
        <Section title="Agent tools (MCP)" description="Tools discovered from the ForgeAI MCP server and invoked through the MCP client with your permissions." className="lg:col-span-2">
          <McpConsole />
        </Section>
        <Section title="Integrations" description="Connectors report their actual mode. Simulated connectors do not contact external systems." className="lg:col-span-2">
          <QueryState query={integrations}>
            {(data) => (
              <ul className="divide-y rounded-md border">
                {Object.entries(data).map(([name, s]) => (
                  <li key={name} className="flex flex-wrap items-center justify-between gap-2 p-3">
                    <span className="flex items-center gap-2 font-medium">
                      <Plug className="size-4 text-muted-foreground" aria-hidden /> {name.toUpperCase()}
                    </span>
                    <span className="flex items-center gap-2 text-sm text-muted-foreground">
                      Provider: {s.provider}
                      <StatusBadge status={s.mode} />
                      {"healthy" in s && <StatusBadge status={s.healthy ? "completed" : "failed"} />}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </QueryState>
        </Section>
      </div>
    </>
  );
}
