"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { UserPlus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { QueryState } from "@/components/states";
import { apiGet, apiPost } from "@/lib/api";
import { useApiMutation, useMe } from "@/lib/queries";
import { getAccessToken } from "@/lib/session";
import { dateTime, titleCase } from "@/lib/format";
import type { Role, User } from "@/lib/types";

const ROLES: Role[] = ["sales", "manager", "admin"];

async function patchUser(id: number, body: Partial<User>) {
  const res = await fetch(`/api/users/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${getAccessToken()}` },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error((await res.json()).detail ?? "Update failed");
  return res.json();
}

function CreateUser() {
  const [open, setOpen] = useState(false);
  const [form, setForm] = useState({ email: "", name: "", role: "sales", password: "" });
  const create = useApiMutation((b: typeof form) => apiPost<User>("/users", b), { invalidate: ["users", "audit"], success: "User created" });
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button size="sm">
          <UserPlus /> Add user
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Add user</DialogTitle>
          <DialogDescription>The user can sign in immediately. Passwords need 12+ characters mixing three character classes.</DialogDescription>
        </DialogHeader>
        <form
          id="create-user"
          className="space-y-3"
          onSubmit={async (e) => {
            e.preventDefault();
            await create.mutateAsync(form);
            setOpen(false);
            setForm({ email: "", name: "", role: "sales", password: "" });
          }}
        >
          <div className="space-y-1.5">
            <Label htmlFor="u-name">Name</Label>
            <Input id="u-name" required value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="u-email">Email</Label>
            <Input id="u-email" type="email" required value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="u-role">Role</Label>
            <Select value={form.role} onValueChange={(role) => setForm({ ...form, role })}>
              <SelectTrigger id="u-role" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {ROLES.map((r) => (
                  <SelectItem key={r} value={r}>
                    {titleCase(r)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="u-pass">Initial password</Label>
            <Input id="u-pass" type="password" minLength={12} required autoComplete="new-password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} />
          </div>
        </form>
        <DialogFooter>
          <Button type="submit" form="create-user" disabled={create.isPending}>
            Create user
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function UserAdmin() {
  const me = useMe();
  const users = useQuery({ queryKey: ["users"], queryFn: () => apiGet<User[]>("/users") });
  const update = useApiMutation(({ id, body }: { id: number; body: Partial<User> }) => patchUser(id, body), { invalidate: ["users", "audit"], success: "User updated" });
  return (
    <div className="space-y-3">
      <div className="flex justify-end">
        <CreateUser />
      </div>
      <QueryState query={users}>
        {(list) => (
          <div className="overflow-x-auto rounded-lg border">
            <Table>
              <caption className="sr-only">Users in this tenant</caption>
              <TableHeader>
                <TableRow>
                  <TableHead>Name</TableHead>
                  <TableHead>Email</TableHead>
                  <TableHead>Role</TableHead>
                  <TableHead>Last sign-in</TableHead>
                  <TableHead>Active</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {list.map((u) => {
                  const self = u.id === me.data?.user_id;
                  return (
                    <TableRow key={u.id}>
                      <TableCell>{u.name}</TableCell>
                      <TableCell className="font-mono text-xs">{u.email}</TableCell>
                      <TableCell>
                        <Select value={u.role} disabled={self} onValueChange={(role) => update.mutate({ id: u.id, body: { role: role as Role } })}>
                          <SelectTrigger className="h-8 w-32" aria-label={`Role for ${u.email}`}>
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            {ROLES.map((r) => (
                              <SelectItem key={r} value={r}>
                                {titleCase(r)}
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      </TableCell>
                      <TableCell className="text-sm">{dateTime(u.last_login_at)}</TableCell>
                      <TableCell>
                        <Switch checked={u.active} disabled={self} aria-label={`Active: ${u.email}`} onCheckedChange={(active) => update.mutate({ id: u.id, body: { active } })} />
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </div>
        )}
      </QueryState>
    </div>
  );
}
