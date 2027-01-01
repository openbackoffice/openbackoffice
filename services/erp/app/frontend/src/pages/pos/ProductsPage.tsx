import Icon from "@/components/Icon";
import { FormEvent, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { PosProduct } from "@/lib/types";
import { PosShell } from "@/components/pos/PosNav";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/contexts/AuthContext";
import TenantBadge, { useTenantCurrency, useTenants } from "@/components/TenantBadge";
import { formatMoney } from "@/lib/invoiceFormat";
import { useIsMobile } from "@/lib/useIsMobile";
import {
  Badge,
  Button,
  Card,
  CardBody,
  EmptyState,
  FLAT_ON_PHONE,
  Field,
  FilePicker,
  FilterSheet,
  Input,
  Modal,
  OverflowMenu,
  ROW,
  RowList,
  RowText,
  Segmented,
  Select,
  Td,
  TableWrap,
  SkeletonList,
  TOUCH_TARGET,
  Th,
  cx,
} from "@/components/ui";

// The price list. Two rules from the backend shape this screen:
//   * a product that was ever sold cannot be deleted, only deactivated — its
//     receipts point at it;
//   * changing a price here never touches a receipt that was already printed.
// Both are stated on screen rather than left to be discovered by a 409.


type Filter = "active" | "inactive" | "all";

function ProductForm({
  product,
  categories,
  onClose,
  onSaved,
}: {
  product: PosProduct | null;
  categories: string[];
  onClose: () => void;
  onSaved: () => void;
}) {
  const toast = useToast();
  const { user } = useAuth();
  const tenants = useTenants();
  const [name, setName] = useState(product?.name ?? "");
  const [category, setCategory] = useState(product?.category ?? "");
  const [price, setPrice] = useState(product?.price ?? "");
  const [active, setActive] = useState(product?.active ?? true);
  const [isFavourite, setIsFavourite] = useState(product?.is_favourite ?? false);
  // Asked on create, fixed afterwards — like an invoice's company. Defaults to
  // the one you are working in, so the common case stays one field shorter.
  const [tenantId, setTenantId] = useState<number | undefined>(
    product?.tenant_id ?? user?.default_tenant_id ?? undefined,
  );
  const [image, setImage] = useState<File | null>(null);
  const [saving, setSaving] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setSaving(true);
    try {
      const body = {
        name: name.trim(),
        category: category.trim() || null,
        price: price.trim(),
        active,
        is_favourite: isFavourite,
      };
      const saved = product
        ? await api.put(`/pos/products/${product.id}`, body)
        : await api.post("/pos/products", { ...body, tenant_id: tenantId });

      if (image) {
        const form = new FormData();
        form.append("file", image);
        await api.post(`/pos/products/${saved.data.id}/image`, form);
      }
      // Say where it landed when that is NOT where you are standing: the till
      // only ever sells the active company, so a product created for the other
      // one would otherwise seem to vanish.
      const target = tenants.find((t) => t.id === saved.data.tenant_id);
      const elsewhere = !product && saved.data.tenant_id !== user?.default_tenant_id;
      toast(
        product
          ? "Product updated."
          : elsewhere && target
            ? `Product added for ${target.display_name}. Switch company to sell it.`
            : "Product added.",
      );
      onSaved();
      onClose();
    } catch (err: any) {
      toast(err?.response?.data?.detail ?? "Could not save the product.", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      title={product ? "Edit product" : "New product"}
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={submit} disabled={saving}>
            {saving ? "Saving…" : "Save"}
          </Button>
        </>
      }
    >
      <form onSubmit={submit} className="space-y-3">
        {product ? (
          <Field label="Company" hint="Fixed after creation, like an invoice's.">
            <div className="h-9 flex items-center">
              <TenantBadge tenantId={product.tenant_id} />
            </div>
          </Field>
        ) : (
          tenants.length > 1 && (
            <Field label="Company" hint="Which price list this product belongs to.">
              <Select value={tenantId ?? ""} onChange={(e) => setTenantId(Number(e.target.value))}>
                {tenants.map((t) => (
                  <option key={t.id} value={t.id}>{t.display_name}</option>
                ))}
              </Select>
            </Field>
          )
        )}
        <Field label="Name">
          <Input
            required
            autoFocus
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="e.g. Castle Lager 340ml"
          />
        </Field>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <Field label="Price" hint="What the guest pays, VAT included.">
            <Input
              required
              type="number"
              step="0.01"
              min="0.01"
              value={price}
              onChange={(e) => setPrice(e.target.value)}
              placeholder="35.00"
            />
          </Field>
          <Field label="Category" hint="Free text. Groups the sell grid.">
            <Input
              list="pos-categories"
              value={category}
              onChange={(e) => setCategory(e.target.value)}
              placeholder="e.g. Beverages"
            />
            <datalist id="pos-categories">
              {categories.map((c) => (
                <option key={c} value={c} />
              ))}
            </datalist>
          </Field>
        </div>
        <Field label="Photo" hint="Optional. Shown on the sell tile.">
          <FilePicker
            file={image}
            onChange={setImage}
            accept="image/jpeg,image/png,image/webp"
            buttonLabel="Choose photo…"
          />
        </Field>
        <label className="flex items-center gap-2 text-sm text-gray-700">
          <input
            type="checkbox"
            checked={active}
            onChange={(e) => setActive(e.target.checked)}
            className="rounded border-border-strong"
          />
          Available on the sell screen
        </label>
        <label className="flex items-center gap-2 text-sm text-gray-700">
          <input
            type="checkbox"
            checked={isFavourite}
            onChange={(e) => setIsFavourite(e.target.checked)}
            className="rounded border-border-strong"
          />
          Quick key on the dashboard till widget
        </label>
        {product?.was_sold && (
          <p className="text-xs text-gray-400">
            This product has been sold. Changing the price applies to future sales only, receipts
            already printed keep their figures.
          </p>
        )}
      </form>
    </Modal>
  );
}

export default function ProductsPage() {
  const toast = useToast();
  const isMobile = useIsMobile();
  const currencyOf = useTenantCurrency();
  const queryClient = useQueryClient();
  const tenants = useTenants();
  const [params, setParams] = useSearchParams();
  const [filter, setFilter] = useState<Filter>("active");
  const [search, setSearch] = useState("");
  const [editing, setEditing] = useState<PosProduct | null>(null);
  const [formOpen, setFormOpen] = useState(false);

  // Which company's price list. In the URL, like every other filter in the app,
  // so a link to "both catalogues" survives being reloaded or sent on. The SELL
  // screen has no such switch on purpose — a till sells for one company (D83);
  // this is the maintenance view, and it has to be able to show a product you
  // just created for the company you are not standing in.
  const tenantParam = params.get("tenant") ?? "active";
  function setTenantParam(value: string) {
    const next = new URLSearchParams(params);
    if (value === "active") next.delete("tenant");
    else next.set("tenant", value);
    setParams(next, { replace: true });
  }

  const { data: products = [], isLoading, refetch } = useQuery<PosProduct[]>({
    queryKey: ["pos-products", "all", tenantParam],
    queryFn: () =>
      api
        .get("/pos/products", { params: tenantParam === "active" ? {} : { tenant: tenantParam } })
        .then((r) => r.data),
  });

  const categories = useMemo(() => {
    const found = new Set<string>();
    products.forEach((p) => p.category && found.add(p.category));
    return [...found].sort();
  }, [products]);

  const visible = useMemo(() => {
    const term = search.trim().toLowerCase();
    return products.filter(
      (p) =>
        (filter === "all" || (filter === "active" ? p.active : !p.active)) &&
        (!term || p.name.toLowerCase().includes(term)),
    );
  }, [products, filter, search]);

  function invalidate() {
    // Both keys: the sell screen holds the active-only list.
    queryClient.invalidateQueries({ queryKey: ["pos-products"] });
    refetch();
  }

  /** PUT replaces the whole product, so every field it does not send falls back
   *  to the schema default. That is why both toggles below spell out `active`
   *  AND `is_favourite`: leaving `is_favourite` out of the deactivate call would
   *  quietly clear a quick key as a side effect of an unrelated click. */
  async function patchProduct(product: PosProduct, changes: Partial<PosProduct>) {
    await api.put(`/pos/products/${product.id}`, {
      name: product.name,
      category: product.category,
      price: product.price,
      active: product.active,
      is_favourite: product.is_favourite,
      ...changes,
    });
    invalidate();
    // The dashboard widget reads its own list.
    queryClient.invalidateQueries({ queryKey: ["pos-favourites"] });
  }

  async function toggleActive(product: PosProduct) {
    try {
      await patchProduct(product, { active: !product.active });
      toast(product.active ? "Product deactivated." : "Product activated.");
    } catch {
      toast("Could not change the product.", "error");
    }
  }

  async function toggleFavourite(product: PosProduct) {
    try {
      await patchProduct(product, { is_favourite: !product.is_favourite });
      toast(
        product.is_favourite
          ? "Removed from the till widget."
          : "Added to the till widget.",
      );
    } catch {
      toast("Could not change the product.", "error");
    }
  }

  async function remove(product: PosProduct) {
    try {
      await api.delete(`/pos/products/${product.id}`);
      toast("Product deleted.");
      invalidate();
    } catch (err: any) {
      toast(err?.response?.data?.detail ?? "Could not delete the product.", "error");
    }
  }

  function open(product: PosProduct) {
    setEditing(product);
    setFormOpen(true);
  }

  const starButton = (p: PosProduct) => (
    <button
      type="button"
      onClick={() => toggleFavourite(p)}
      aria-pressed={p.is_favourite}
      title={
        p.is_favourite
          ? "Remove from the dashboard till widget"
          : "Show on the dashboard till widget"
      }
      className={cx(
        "text-base leading-none rounded px-0.5 transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
        p.is_favourite
          ? "text-accent-500"
          : "text-gray-400 hover:text-gray-700",
        TOUCH_TARGET,
      )}
    >
      <Icon name="star" filled={p.is_favourite} className="h-5 w-5" />
      <span className="sr-only">
        {p.is_favourite ? "Starred" : "Not starred"}
      </span>
    </button>
  );

  const rowActions = (p: PosProduct) => (
    <span className="inline-flex gap-1.5">
      <Button size="sm" onClick={() => open(p)}>
        Edit
      </Button>
      <Button size="sm" onClick={() => toggleActive(p)}>
        {p.active ? "Deactivate" : "Activate"}
      </Button>
      {/* Only ever offered where it can succeed. A sold
          product's receipts point at it, so the backend
          refuses — showing the button anyway would train the
          seller to expect an error. */}
      {!p.was_sold && (
        <Button size="sm" variant="danger-ghost" onClick={() => remove(p)}>
          Delete
        </Button>
      )}
    </span>
  );

  return (
    <PosShell
      actions={
        <Button
          variant="primary"
          icon="plus"
          onClick={() => {
            setEditing(null);
            setFormOpen(true);
          }}
        >
          New product
        </Button>
      }
    >
      <div className="flex flex-wrap items-center gap-2">
        <Input
          dense
          fluid
          className="max-md:flex-1 md:w-56"
          type="search"
          placeholder="Search products"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          aria-label="Search products"
        />
        <FilterSheet activeCount={(filter !== "active" ? 1 : 0) + (tenantParam !== "active" ? 1 : 0)}>
          <Segmented
            size="sm"
            ariaLabel="Show"
            value={filter}
            onChange={setFilter}
            options={[
              { value: "active", label: "Active" },
              { value: "inactive", label: "Inactive" },
              { value: "all", label: "All" },
            ]}
          />
          {tenants.length > 1 && (
            <Select
              dense
              value={tenantParam}
              onChange={(e) => setTenantParam(e.target.value)}
              aria-label="Company"
            >
              <option value="active">Active company</option>
              {tenants.map((t) => (
                <option key={t.id} value={String(t.id)}>{t.display_name}</option>
              ))}
              <option value="all">All companies</option>
            </Select>
          )}
        </FilterSheet>
      </div>
      <Card as="section" className={FLAT_ON_PHONE}>
        <CardBody className="p-0">
          {isLoading ? (
            <SkeletonList rows={6} className="p-3" />
          ) : visible.length === 0 ? (
            <EmptyState
              title={products.length === 0 ? "No products yet" : "Nothing matches"}
              hint={
                products.length === 0
                  ? "Add the drinks and snacks you sell over the counter."
                  : "Try another search or filter."
              }
            />
          ) : isMobile ? (
            // A phone gets the product as a row (MOB-MAIL): the table needs 601px
            // and has 326, and what fell off the edge was the price. A tap opens
            // it, everything rarer is behind the three dots.
            <RowList label="Products" >
              {visible.map((p) => (
                <li key={p.id} className="flex items-center pl-1 pr-1">
                  {starButton(p)}
                  <button type="button" onClick={() => open(p)} className={cx(ROW, "min-w-0 flex-1 !px-2")}>
                    {p.image_url && (
                      <img src={p.image_url} alt="" className="w-9 h-9 rounded object-cover flex-shrink-0" />
                    )}
                    <RowText
                      // "Castle Lager 340ml" and "… 440ml" differ at the end.
                      title={<span className="line-clamp-2 whitespace-normal">{p.name}</span>}
                      aside={formatMoney(p.price, currencyOf(p.tenant_id))}
                      sub={[p.category, !p.active && "Inactive"].filter(Boolean).join(" · ")}
                      subAside={tenantParam === "all" ? <TenantBadge tenantId={p.tenant_id} short /> : undefined}
                    />
                  </button>
                  <OverflowMenu
                    quiet
                    label={`More for ${p.name}`}
                    items={[
                      { label: p.active ? "Deactivate" : "Activate", onSelect: () => toggleActive(p) },
                      ...(p.was_sold ? [] : [{ label: "Delete", onSelect: () => remove(p) }]),
                    ]}
                  />
                </li>
              ))}
            </RowList>
          ) : (
            <TableWrap>
              <thead>
                <tr>
                  {/* Header stays empty: a column of stars explains itself, and
                      the word "Favourite" would be wider than the column. */}
                  <Th className="w-8" />
                  <Th>Product</Th>
                  <Th>Category</Th>
                  <Th className="text-right">Price</Th>
                  <Th>Status</Th>
                  <Th />
                </tr>
              </thead>
              <tbody>
                {visible.map((p) => (
                  <tr key={p.id}>
                    <Td>
                      {starButton(p)}
                    </Td>
                    <Td>
                      <span className="flex items-center gap-2 min-w-0">
                        {p.image_url && (
                          <img src={p.image_url} alt="" className="w-8 h-8 rounded object-cover flex-shrink-0" />
                        )}
                        <span className="truncate text-gray-900">{p.name}</span>
                        {/* Only where the list actually spans companies —
                            otherwise every row would repeat the same badge. */}
                        {tenantParam === "all" && <TenantBadge tenantId={p.tenant_id} short />}
                      </span>
                    </Td>
                    <Td className="text-gray-500">{p.category ?? "—"}</Td>
                    <Td className="text-right tabular-nums" title={formatMoney(p.price, currencyOf(p.tenant_id))}>
                      {formatMoney(p.price, currencyOf(p.tenant_id))}
                    </Td>
                    <Td>
                      {p.active ? (
                        <Badge tone="success">Active</Badge>
                      ) : (
                        <Badge tone="neutral">Inactive</Badge>
                      )}
                    </Td>
                    <Td className="text-right whitespace-nowrap">
                      {rowActions(p)}
                    </Td>
                  </tr>
                ))}
              </tbody>
            </TableWrap>
          )}
        </CardBody>
      </Card>

      {formOpen && (
        <ProductForm
          product={editing}
          categories={categories}
          onClose={() => setFormOpen(false)}
          onSaved={invalidate}
        />
      )}
    </PosShell>
  );
}
