import { shortCompanyName } from "@/lib/tenantFormat";
import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Project } from "@/lib/types";
import { useTenants } from "@/components/TenantBadge";
import TenantBadge from "@/components/TenantBadge";
import { useToast } from "@/components/Toast";
import { useProjects } from "@/lib/useProjects";
import { Badge, Button, EmptyState, Field, Input, Modal, Select } from "@/components/ui";

// Managing the board's groupings (Session 22-B).
//
// A project is a thin entity on purpose (D135): name, company badge, archive
// flag. No status — the state lives in the tasks, and a second one would start
// contradicting them the first time somebody forgot to update it.
//
// Delete detaches rather than cascades, and the button says so. Losing a folder
// must never lose what was in it.

export default function ProjectsModal({ onClose }: { onClose: () => void }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const tenants = useTenants();
  const projects = useProjects(true);

  const [name, setName] = useState("");
  const [tenantId, setTenantId] = useState<string>("");
  const [editing, setEditing] = useState<{ id: number; name: string } | null>(null);
  const [busy, setBusy] = useState(false);

  function refresh() {
    queryClient.invalidateQueries({ queryKey: ["projects"] });
    queryClient.invalidateQueries({ queryKey: ["board"] });
  }

  async function create() {
    if (name.trim() === "" || busy) return;
    setBusy(true);
    try {
      await api.post("/projects", {
        name: name.trim(),
        // Omitted entirely = default to the active company; an explicit null =
        // no company at all (D138). The two are different requests, not
        // different values of the same one.
        ...(tenantId === "" ? {} : { tenant_id: tenantId === "__none__" ? null : Number(tenantId) }),
      });
      setName("");
      refresh();
      toast("Project created.");
    } catch {
      toast("The project could not be created.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function rename() {
    if (!editing || editing.name.trim() === "") return;
    setBusy(true);
    try {
      await api.put(`/projects/${editing.id}`, { name: editing.name.trim() });
      setEditing(null);
      refresh();
    } catch {
      toast("The project could not be renamed.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function setArchived(project: Project, archived: boolean) {
    setBusy(true);
    try {
      await api.put(`/projects/${project.id}`, { archived });
      refresh();
    } catch {
      toast("That could not be changed.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function remove(project: Project) {
    const total = project.open_task_count + project.done_task_count;
    const question =
      total > 0
        ? `Delete "${project.name}"? Its ${total} task${total === 1 ? "" : "s"} stay, they just stop being grouped.`
        : `Delete "${project.name}"?`;
    if (!window.confirm(question)) return;
    setBusy(true);
    try {
      await api.delete(`/projects/${project.id}`);
      refresh();
      toast("Project deleted. Its tasks were kept.");
    } catch {
      toast("The project could not be deleted.", "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal title="Projects" onClose={onClose} wide footer={<Button onClick={onClose}>Done</Button>}>
      <div className="space-y-4">
        <div className="flex items-end gap-2 flex-wrap">
          <Field label="New project" htmlFor="project-name" className="flex-1 min-w-48">
            <Input
              id="project-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  void create();
                }
              }}
              placeholder="What is this a project for"
            />
          </Field>
          <Field label="Company" htmlFor="project-tenant" className="w-48">
            <Select
              id="project-tenant"
              value={tenantId}
              onChange={(e) => setTenantId(e.target.value)}
            >
              <option value="__none__">No company / both</option>
              <option value="">Active company</option>
              {tenants.map((tenant) => (
                <option key={tenant.id} value={tenant.id}>
                  {shortCompanyName(tenant.display_name)}
                </option>
              ))}
            </Select>
          </Field>
          <Button variant="primary" onClick={create} disabled={busy || name.trim() === ""}>
            Add
          </Button>
        </div>

        {projects.length === 0 ? (
          <EmptyState
            compact
            title="No projects yet."
            hint="A project groups cards on the board; the field above creates one."
          />
        ) : (
          <ul className="divide-y divide-border border border-border rounded-lg">
            {projects.map((project) => (
              <li key={project.id} className="px-3 py-2 flex items-center gap-2 flex-wrap">
                {editing?.id === project.id ? (
                  <>
                    <Input
                      fluid
                      className="flex-1 min-w-40"
                      value={editing.name}
                      onChange={(e) => setEditing({ id: project.id, name: e.target.value })}
                      aria-label={`Rename ${project.name}`}
                      autoFocus
                    />
                    <Button size="sm" variant="primary" onClick={rename} disabled={busy}>
                      Save
                    </Button>
                    <Button size="sm" onClick={() => setEditing(null)}>
                      Cancel
                    </Button>
                  </>
                ) : (
                  <>
                    <span className="text-sm text-gray-900 min-w-0 truncate">{project.name}</span>
                    {project.tenant_id !== null ? (
                      <TenantBadge tenantId={project.tenant_id} short />
                    ) : (
                      <Badge>Both companies</Badge>
                    )}
                    {project.archived_at !== null && <Badge>Archived</Badge>}
                    <span className="text-xs text-gray-400 ml-auto whitespace-nowrap">
                      {project.open_task_count} open, {project.done_task_count} done
                    </span>
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => setEditing({ id: project.id, name: project.name })}
                    >
                      Rename
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busy}
                      onClick={() => setArchived(project, project.archived_at === null)}
                    >
                      {project.archived_at === null ? "Archive" : "Re-open"}
                    </Button>
                    <Button size="sm" variant="danger-ghost" disabled={busy} onClick={() => remove(project)}>
                      Delete
                    </Button>
                  </>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
    </Modal>
  );
}
