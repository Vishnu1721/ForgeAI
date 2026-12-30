"use client";

import { useTheme } from "next-themes";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { PageHeader, Section } from "@/components/page";
import { QueryState } from "@/components/states";
import { useIntegrations, useMe } from "@/lib/queries";
import { titleCase } from "@/lib/format";
import { UserAdmin } from "@/components/user-admin";
import { McpConsole } from "@/components/mcp-console";
import { IntegrationsPanel } from "@/components/integrations-panel";
import { TemplatesEditor } from "@/components/document-parts";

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
        <Section title="Documents & email templates" description="Branding, terms and email templates used for quotation PDFs and customer emails. Sent documents are stored and never change." className="lg:col-span-2">
          <TemplatesEditor canEdit={!!me.data?.permissions?.includes("policy:write")} />
        </Section>
        <Section title="Agent tools (MCP)" description="Tools discovered from the ForgeAI MCP server and invoked through the MCP client with your permissions." className="lg:col-span-2">
          <McpConsole />
        </Section>
        <Section title="Integrations" description="Connectors report their actual mode. Live connectors talk to the local mock ERP/CRM services (stand-ins, not vendor systems); simulated connectors use ForgeAI's own database." className="lg:col-span-2">
          <QueryState query={integrations}>{(data) => <IntegrationsPanel data={data} canSync={!!me.data?.permissions?.includes("integration:sync")} />}</QueryState>
        </Section>
      </div>
    </>
  );
}
