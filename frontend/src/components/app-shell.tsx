"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  BarChart3,
  Bot,
  BadgeDollarSign,
  Boxes,
  Building2,
  CheckSquare,
  ClipboardList,
  Cog,
  FileText,
  Inbox,
  LayoutDashboard,
  LogOut,
  Mail,
  ScrollText,
  ShoppingCart,
  Sparkles,
  Workflow,
  Factory,
} from "lucide-react";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarInset,
  SidebarMenu,
  SidebarMenuBadge,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarProvider,
  SidebarRail,
  SidebarTrigger,
  useSidebar,
} from "@/components/ui/sidebar";
import { Separator } from "@/components/ui/separator";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { useMe, useQuotes, useSession } from "@/lib/queries";
import { bootstrapSession, logout } from "@/lib/session";
import { useQuery } from "@tanstack/react-query";
import { titleCase } from "@/lib/format";
import { SignIn } from "@/components/sign-in";
import { LoadingState } from "@/components/states";

type NavItem = { href: string; label: string; icon: React.ComponentType; badge?: string };
export const NAV: { label: string; items: NavItem[] }[] = [
  {
    label: "Sales operations",
    items: [
      { href: "/", label: "Overview", icon: LayoutDashboard },
      { href: "/rfqs", label: "RFQ inbox", icon: Inbox },
      { href: "/workspace", label: "Processing workspace", icon: ClipboardList },
      { href: "/quotes", label: "Quotations", icon: FileText },
      { href: "/approvals", label: "Approval center", icon: CheckSquare, badge: "approval" },
      { href: "/orders", label: "Orders", icon: ShoppingCart },
      { href: "/outbox", label: "Email outbox", icon: Mail },
    ],
  },
  {
    label: "Commercial data",
    items: [
      { href: "/catalog", label: "Product catalog", icon: Boxes },
      { href: "/customers", label: "Customer accounts", icon: Building2 },
      { href: "/assistant", label: "Sales assistant", icon: Bot },
      { href: "/selling", label: "Guided selling", icon: Sparkles },
      { href: "/pricing", label: "Pricing intelligence", icon: BadgeDollarSign },
    ],
  },
  {
    label: "Operations",
    items: [
      { href: "/workflows", label: "Workflow monitor", icon: Workflow },
      { href: "/analytics", label: "Analytics", icon: BarChart3 },
      { href: "/audit", label: "Audit logs", icon: ScrollText },
      { href: "/settings", label: "Settings & integrations", icon: Cog },
    ],
  },
];

function isActive(pathname: string, href: string) {
  return href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(`${href}/`);
}

function ApprovalCount() {
  const q = useQuotes({ status: "approval", page_size: 1 });
  const n = q.data?.total ?? 0;
  return n ? <SidebarMenuBadge aria-label={`${n} pending approvals`}>{n}</SidebarMenuBadge> : null;
}

/** Sidebar link that also closes the mobile sidebar sheet, so the destination page is not hidden behind it. */
function NavLink(props: React.ComponentProps<typeof Link>) {
  const { isMobile, setOpenMobile } = useSidebar();
  return (
    <Link
      {...props}
      onClick={(e) => {
        props.onClick?.(e);
        if (isMobile) setOpenMobile(false);
      }}
    />
  );
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const boot = useQuery({ queryKey: ["session-bootstrap"], queryFn: async () => { await bootstrapSession(); return true; }, staleTime: Infinity });
  const session = useSession();
  const me = useMe();
  const pathname = usePathname();

  if (boot.isPending) return <div className="p-10"><LoadingState rows={6} label="Restoring session" /></div>;
  if (!session) return <SignIn />;
  if (me.isPending) return <div className="p-10"><LoadingState rows={6} label="Loading workspace" /></div>;
  if (me.isError) return <SignIn error={me.error instanceof Error ? me.error.message : undefined} />;

  const current = NAV.flatMap((g) => g.items).find((i) => isActive(pathname, i.href));

  return (
    <SidebarProvider>
      <Sidebar collapsible="icon">
        <SidebarHeader>
          <SidebarMenu>
            <SidebarMenuItem>
              <SidebarMenuButton size="lg" asChild tooltip="ForgeAI">
                <Link href="/">
                  <span className="flex size-8 items-center justify-center rounded-md bg-primary text-primary-foreground">
                    <Factory className="size-4" />
                  </span>
                  <span className="flex flex-col leading-tight">
                    <span className="font-semibold">ForgeAI</span>
                    <span className="text-xs text-muted-foreground">Industrial sales</span>
                  </span>
                </Link>
              </SidebarMenuButton>
            </SidebarMenuItem>
          </SidebarMenu>
        </SidebarHeader>
        <SidebarContent>
          {NAV.map((group) => (
            <SidebarGroup key={group.label}>
              <SidebarGroupLabel>{group.label}</SidebarGroupLabel>
              <SidebarGroupContent>
                <SidebarMenu>
                  {group.items.map((item) => (
                    <SidebarMenuItem key={item.href}>
                      <SidebarMenuButton asChild isActive={isActive(pathname, item.href)} tooltip={item.label}>
                        <NavLink href={item.href} aria-current={isActive(pathname, item.href) ? "page" : undefined}>
                          <item.icon />
                          <span>{item.label}</span>
                        </NavLink>
                      </SidebarMenuButton>
                      {item.badge && <ApprovalCount />}
                    </SidebarMenuItem>
                  ))}
                </SidebarMenu>
              </SidebarGroupContent>
            </SidebarGroup>
          ))}
        </SidebarContent>
        <SidebarFooter>
          <SidebarMenu>
            <SidebarMenuItem>
              <SidebarMenuButton tooltip="Sign out" onClick={() => logout()}>
                <LogOut />
                <span>Sign out</span>
              </SidebarMenuButton>
            </SidebarMenuItem>
          </SidebarMenu>
        </SidebarFooter>
        <SidebarRail />
      </Sidebar>
      <SidebarInset>
        <header className="sticky top-0 z-20 flex h-14 items-center gap-2 border-b bg-background/95 px-4 backdrop-blur">
          <SidebarTrigger aria-label="Toggle sidebar" />
          <Separator orientation="vertical" className="mx-1 h-5" />
          <span className="flex items-center gap-2 text-sm font-medium">
            <Activity className="size-4 text-muted-foreground" aria-hidden />
            {current?.label ?? "ForgeAI"}
          </span>
          <div className="ml-auto flex items-center gap-2 text-sm">
            <Badge variant="outline">Tenant: {me.data.tenant}</Badge>
            <Badge variant="secondary">{titleCase(me.data.role)}</Badge>
            <span className="hidden text-muted-foreground md:inline">{me.data.name ?? me.data.email ?? session.label}</span>
            <Button variant="ghost" size="sm" onClick={() => logout()} className="md:hidden" aria-label="Sign out">
              <LogOut />
            </Button>
          </div>
        </header>
        <main id="main" tabIndex={-1} className="mx-auto w-full max-w-7xl flex-1 p-4 outline-none md:p-6">
          {children}
        </main>
      </SidebarInset>
    </SidebarProvider>
  );
}
