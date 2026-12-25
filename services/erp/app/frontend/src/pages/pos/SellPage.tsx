import { useEffect, useMemo, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { PosPaymentMethod, PosProduct, PosSale } from "@/lib/types";
import { PosShell } from "@/components/pos/PosNav";
import { ReceiptHandover } from "@/components/pos/ReceiptHandover";
import { SaleBooks, useSaleBooks } from "@/components/pos/SaleBooks";
import { BitcoinPayment } from "@/components/pos/BitcoinPayment";
import { useToast } from "@/components/Toast";
import { PrintPdfButton } from "@/components/PrintPdfButton";
import { formatMoney } from "@/lib/invoiceFormat";
import { useTenantCurrency } from "@/components/TenantBadge";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  EmptyState,
  Input,
  Modal,
  ScrollArea,
  Select,
  Stat,
} from "@/components/ui";

// The till. Tap a tile, it lands in the basket; tap it again and the line
// counts up rather than repeating (the backend merges by product, so the guest
// gets "3x Castle" and not three lines to add up).
//
// Deliberately NOT in the URL: the basket is not a filter. A half-rung-up sale
// that survives a browser back button is worse than one that does not, because
// the seller cannot tell which of the two states the screen is in.

type Cart = Record<number, number>;


function cartTotal(cart: Cart, products: PosProduct[]): number {
  return products.reduce((sum, p) => sum + (cart[p.id] ?? 0) * Number(p.price), 0);
}

/** One product tile. Big enough to hit without aiming — this screen is used
 *  standing up, often one-handed, sometimes with a drink in the other. */
function ProductTile({
  product,
  count,
  onAdd,
}: {
  product: PosProduct;
  count: number;
  onAdd: () => void;
}) {
  const currency = useTenantCurrency()(product.tenant_id);
  return (
    <button
      type="button"
      onClick={onAdd}
      className={`relative text-left rounded-xl border p-3 transition-colors min-h-24 flex flex-col justify-between focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500 ${
        count > 0
          ? "border-accent-500 bg-accent-50"
          : "border-border bg-card hover:bg-card-raised"
      }`}
    >
      {count > 0 && (
        <span className="absolute top-2 right-2 h-5 min-w-5 px-1 rounded-full bg-accent-fill text-accent-fg text-xs font-semibold flex items-center justify-center leading-none">
          {count}
        </span>
      )}
      {product.image_url && (
        <img
          src={product.image_url}
          alt=""
          className="w-full h-16 object-cover rounded-lg mb-2"
        />
      )}
      <span className="text-sm font-medium text-gray-900 leading-snug pr-6">{product.name}</span>
      <span className="text-sm text-gray-500 tabular-nums mt-1">
        {formatMoney(product.price, currency)}
      </span>
    </button>
  );
}

/** What the screen shows after a sale went through: the number to read out, the
 *  QR the guest scans, the receipt to print if they want paper, and one obvious
 *  way back to selling.
 *
 *  The QR appears WITHOUT being asked for (D93). It is the only second in which
 *  the guest is still standing at the counter, and a button that has to be
 *  pressed first does not get pressed on a busy Saturday. Whoever does not want
 *  it simply carries on to the next sale. */
function CompletedSale({ sale: sold, onNext }: { sale: PosSale; onNext: () => void }) {
  const [sale, setSale] = useState(sold);
  const book = useSaleBooks(setSale);
  return (
    <Card as="section">
      <CardHeader
        title={sale.payment_status === "pending" ? "Handed over" : "Sale complete"}
        subtitle={sale.receipt_number}
      />
      <CardBody className="space-y-4">
        <Stat
          label={
            // Handed over before the confirmation (D3): say so, the money is
            // not in yet. It counts in the day-end once BTCPay settles it.
            sale.payment_status === "pending"
              ? `${sale.payment_label}, confirming`
              : `Paid by ${sale.payment_label}`
          }
          value={formatMoney(sale.total_amount, sale.currency)}
          size="sm"
          title={formatMoney(sale.total_amount, sale.currency)}
        />
        <div className="space-y-1">
          {sale.lines.map((line) => (
            <div key={line.id} className="flex justify-between gap-3 text-sm">
              <span className="text-gray-700 truncate">
                {Number(line.quantity)}× {line.description}
              </span>
              <span className="text-gray-500 tabular-nums flex-shrink-0">
                {formatMoney(line.line_total, sale.currency)}
              </span>
            </div>
          ))}
        </div>
        {Number(sale.discount_amount) > 0 && (
          <div className="flex justify-between gap-3 text-sm">
            <span className="text-gray-700">Bitcoin discount {Number(sale.discount_percent)} %</span>
            <span className="text-gray-500 tabular-nums flex-shrink-0">
              -{formatMoney(sale.discount_amount, sale.currency)}
            </span>
          </div>
        )}
        {Number(sale.vat_amount) > 0 && (
          <p className="text-xs text-gray-400">
            Includes {formatMoney(sale.vat_amount, sale.currency)} VAT.
          </p>
        )}

        <div className="border-t border-border pt-4">
          <ReceiptHandover
            sale={sale}
            onDelivery={(delivery) => {
              // Sharing records the sale on the server; read back what it says.
              if (delivery.sent_at) {
                void api.get<PosSale>(`/pos/sales/${sale.id}`).then((r) => setSale(r.data)).catch(() => {});
              }
            }}
          />
        </div>

        <div className="space-y-1 text-sm">
          <p className="text-xs text-gray-500">
            In the books? A sale counts once its receipt is printed, opened or shared. For a guest
            who wants none, record it here.
          </p>
          <SaleBooks sale={sale} onChanged={setSale} />
        </div>

        <div className="flex gap-2 flex-wrap">
          <Button variant="primary" onClick={onNext}>New sale</Button>
          {/* The one counter in this app where the detour actually costs
              something: a guest is standing there. DRUCK-1 makes this reach the
              print dialog instead of a viewer tab. */}
          <PrintPdfButton url={`/pos/sales/${sale.id}/receipt`} label="Print receipt" size="md"
            onPrinted={() => void book(sale, "printed")} />
        </div>
      </CardBody>
    </Card>
  );
}

/** A basket handed over by the dashboard till widget (D126). Router state, not a
 *  query param, for the reason given at the top of this file: a basket is not a
 *  filter, and one that survives a browser back button leaves the seller unable
 *  to tell which of two states the screen is in. State is consumed once — React
 *  Router keeps it across a re-render, so it is cleared on mount. */
function usePrefilledCart(): Cart {
  const location = useLocation();
  const navigate = useNavigate();
  const prefill = (location.state as { prefill?: Cart } | null)?.prefill;
  const [initial] = useState<Cart>(() => prefill ?? {});
  useEffect(() => {
    if (prefill) navigate(location.pathname, { replace: true, state: null });
    // Only on mount: re-running this on every location change would fight the
    // replace it just performed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return initial;
}

export default function SellPage() {
  const toast = useToast();
  const currencyOf = useTenantCurrency();
  const queryClient = useQueryClient();
  // Hook first, then seed the state from its (stable) result — a hook cannot be
  // called from inside useState's lazy initializer.
  const prefilled = usePrefilledCart();
  const [cart, setCart] = useState<Cart>(prefilled);
  const [search, setSearch] = useState("");
  const [category, setCategory] = useState("all");
  // Which button is recording a sale right now, so only that one says so.
  const [selling, setSelling] = useState<string | null>(null);
  // HK-1b: the basket dialog below lg (the desktop has its column).
  const [basketOpen, setBasketOpen] = useState(false);
  const basketEmpty = Object.keys(cart).length === 0;
  // Emptied from inside the dialog (minus to zero, or Clear): close it for
  // real, or the next tile tapped would pop it straight back open.
  useEffect(() => {
    if (basketEmpty) setBasketOpen(false);
  }, [basketEmpty]);
  const [completed, setCompleted] = useState<PosSale | null>(null);
  // A Bitcoin sale waiting for its money, and the basket it came from — kept
  // so an expired or cancelled payment can go straight back to "take cash".
  const [paying, setPaying] = useState<{ sale: PosSale; cart: Cart } | null>(null);

  const { data: products = [], isLoading } = useQuery<PosProduct[]>({
    queryKey: ["pos-products", "active"],
    queryFn: () => api.get("/pos/products", { params: { active: true } }).then((r) => r.data),
  });

  const { data: methods = [] } = useQuery<PosPaymentMethod[]>({
    queryKey: ["pos-payment-methods"],
    queryFn: () => api.get("/pos/payment-methods").then((r) => r.data),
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
        (category === "all" || p.category === category) &&
        (!term || p.name.toLowerCase().includes(term)),
    );
  }, [products, category, search]);

  const lines = products.filter((p) => (cart[p.id] ?? 0) > 0);
  const total = cartTotal(cart, products);
  // The till rings into the ACTIVE company, whose products this list holds.
  const saleCurrency = currencyOf(products[0]?.tenant_id);
  // POS-BTC-2 (the operator): one button per way to pay, "Take cash" and "Take
  // bitcoin", instead of a method picker plus one "Take" button. Card is
  // still registered on the server but not shown here until a terminal exists.
  const tillMethods = methods.filter((m) => m.shown);

  function add(productId: number, by = 1) {
    setCart((prev) => {
      const next = { ...prev };
      const count = (next[productId] ?? 0) + by;
      if (count <= 0) delete next[productId];
      else next[productId] = count;
      return next;
    });
  }

  async function takePayment(method: string) {
    setSelling(method);
    setBasketOpen(false);
    try {
      const res = await api.post("/pos/sales", {
        payment_method: method,
        lines: lines.map((p) => ({ product_id: p.id, quantity: String(cart[p.id]) })),
      });
      const sale: PosSale = res.data;
      if (sale.payment_status === "pending") {
        // Bitcoin: the sale exists, the money does not yet. No "recorded"
        // toast — nothing has been paid, and the screen says what to do.
        setPaying({ sale, cart });
      } else {
        setCompleted(sale);
        toast(`Sale ${sale.receipt_number} paid.`);
      }
      setCart({});
      // Day end must show this sale immediately. The app sets staleTime to 60s
      // globally, so without this the seller can ring up a drink, open Day end
      // to check the drawer and see the previous minute's figures — on a till
      // that sequence is not an edge case, it is the normal one. Found in the
      // browser, not by a test: every API call involved was correct.
      queryClient.invalidateQueries({ queryKey: ["pos-journal"] });
      queryClient.invalidateQueries({ queryKey: ["pos-sales"] });
    } catch (err: any) {
      toast(err?.response?.data?.detail ?? "Could not record the sale.", "error");
      // A Bitcoin invoice that could not be created still spent a (voided)
      // receipt number, and BTCPay may be down: refresh both, keep the basket.
      queryClient.invalidateQueries({ queryKey: ["pos-journal"] });
      queryClient.invalidateQueries({ queryKey: ["pos-sales"] });
      queryClient.invalidateQueries({ queryKey: ["pos-payment-methods"] });
    } finally {
      setSelling(null);
    }
  }

  // The basket's content, shared by the desktop column and the phone dialog,
  // so the two can never drift into different rules about what a till shows.
  const basketBody = (
    <>
      {lines.length === 0 ? (
        <p className="text-sm text-gray-400">Tap a product to start.</p>
      ) : (
        <ScrollArea max="lg" className="-mx-1 px-1">
          <div className="space-y-2">
            {lines.map((p) => (
              <div key={p.id} className="flex items-center gap-2">
                <div className="min-w-0 flex-1">
                  <p className="text-sm text-gray-900 truncate">{p.name}</p>
                  <p className="text-xs text-gray-400 tabular-nums">
                    {formatMoney(p.price, currencyOf(p.tenant_id))} each
                  </p>
                </div>
                <div className="flex items-center gap-1 flex-shrink-0">
                  <Button size="sm" onClick={() => add(p.id, -1)} aria-label={`One less ${p.name}`}>
                    −
                  </Button>
                  <span className="w-6 text-center text-sm tabular-nums text-gray-900">
                    {cart[p.id]}
                  </span>
                  <Button size="sm" onClick={() => add(p.id, 1)} aria-label={`One more ${p.name}`}>
                    +
                  </Button>
                </div>
                <span className="w-20 text-right text-sm tabular-nums text-gray-700 flex-shrink-0">
                  {formatMoney(String(cart[p.id] * Number(p.price)), currencyOf(p.tenant_id))}
                </span>
              </div>
            ))}
          </div>
        </ScrollArea>
      )}

      <div className="pt-3 border-t border-border">
        <Stat
          label="Total"
          value={formatMoney(String(total), saleCurrency)}
          size="sm"
          title={formatMoney(String(total), saleCurrency)}
        />
      </div>

      <div className="space-y-1.5">
        {/* One button per way to pay, side by side and equally weighted:
            this is the choice, not a confirmation of an earlier one. */}
        <div className="flex gap-2">
          {tillMethods.map((m) => (
            <Button
              key={m.code}
              variant="primary"
              className="flex-1"
              disabled={lines.length === 0 || selling !== null || !m.available}
              onClick={() => takePayment(m.code)}
            >
              {selling === m.code ? "Recording…" : `Take ${m.label.toLowerCase()}`}
            </Button>
          ))}
        </div>
        {/* A greyed-out method says why rather than vanishing (D84), as
            text: a disabled button's title is a hover tooltip, and the
            Bitcoinize is a touch screen with no hover. Bitcoin is the one
            whose availability changes while the till runs (BTCPay down,
            key wrong, not armed). */}
        {/* GS-BTC: the discount is the server's (instance value); the till
            only says that it exists. The exact price appears on the
            payment screen and the receipt, computed where the rule lives. */}
        {tillMethods
          .filter((m) => m.available && m.discount_percent && Number(m.discount_percent) > 0)
          .map((m) => (
            <p key={`${m.code}-discount`} className="text-xs text-gray-500">
              {m.label} is {Number(m.discount_percent)} % cheaper. The discount shows on the payment screen and the receipt.
            </p>
          ))}
        {tillMethods
          .filter((m) => !m.available)
          .map((m) => (
            <p key={m.code} className="text-xs text-gray-400">
              {m.label}: {m.unavailable_reason}
            </p>
          ))}
      </div>
      {Number(total) > 0 && (
        <p className="text-xs text-gray-400 text-center">
          <Badge tone="neutral">Prices include VAT where applicable</Badge>
        </p>
      )}
    </>
  );

  if (paying) {
    // Full screen, above the app chrome — see BitcoinPayment's Screen.
    return (
      <BitcoinPayment
        sale={paying.sale}
        onSettled={(sale) => {
          setPaying(null);
          setCompleted(sale);
        }}
        onBackToBasket={() => {
          setCart(paying.cart);
          setPaying(null);
        }}
        onNewSale={() => setPaying(null)}
      />
    );
  }

  if (completed) {
    return (
      <PosShell>
        {/* Wider than a plain confirmation needs: the QR tile sits beside its
            explanation rather than under it, so the guest can scan while the
            seller reads the total out. */}
        <div className="max-w-xl">
          <CompletedSale sale={completed} onNext={() => setCompleted(null)} />
        </div>
      </PosShell>
    );
  }

  return (
    <PosShell
      compact
      actions={
        <>
          {/* Always rendered, disabled while empty: a button that appears with
              the first tap would make the header row jump under the finger.
              Next to the section tabs, and "Clear" alone on a phone, so both
              share one row on the Bitcoinize's 375px (measured: four rows
              before, two now). */}
          <Button
            size="sm"
            disabled={lines.length === 0}
            onClick={() => setCart({})}
            aria-label="Clear basket"
          >
            <span className="sm:hidden">Clear</span>
            <span className="hidden sm:inline">Clear basket</span>
          </Button>
          <div className="flex items-center gap-2 w-full sm:w-auto">
            <Input
              dense
              fluid
              className="flex-1 min-w-0 sm:flex-none sm:w-48"
              type="search"
              placeholder="Search…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              aria-label="Search products"
            />
            {/* A dropdown, not a row of chips (the operator 2026-10-16): the filter
                is rarely used, and the chips took a whole row on the till. */}
            {categories.length > 0 && (
              <Select
                dense
                aria-label="Category"
                value={category}
                onChange={(e) => setCategory(e.target.value)}
              >
                <option value="all">All categories</option>
                {categories.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </Select>
            )}
          </div>
        </>
      }
    >
      {/* Catalogue left, basket right. The basket keeps a fixed column so the
          running total never moves as lines are added — on a till that is the
          number the seller reads out while the guest is still deciding. */}
      <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_20rem] gap-4 items-start">
        <div className="space-y-3 min-w-0">
          {isLoading ? (
            <p className="text-sm text-gray-400 py-8 text-center">Loading catalogue…</p>
          ) : visible.length === 0 ? (
            <Card>
              <EmptyState
                title={products.length === 0 ? "No products yet" : "Nothing matches"}
                hint={
                  products.length === 0
                    ? "Add what you sell over the counter, then it appears here."
                    : "Try another search or category."
                }
                action={
                  products.length === 0 ? (
                    <Link to="/pos/products">
                      <Button variant="primary">Add products</Button>
                    </Link>
                  ) : undefined
                }
              />
            </Card>
          ) : (
            <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-4 2xl:grid-cols-5 gap-2">
              {visible.map((p) => (
                <ProductTile
                  key={p.id}
                  product={p}
                  count={cart[p.id] ?? 0}
                  onAdd={() => add(p.id)}
                />
              ))}
            </div>
          )}
        </div>

        {/* The basket column is a desktop thing. Below lg it used to sit under
            the catalogue, a scroll away, and the pay buttons then appeared
            twice once the pinned bar came (the operator 2026-10-16, second look on
            the Bitcoinize). Below lg the floating Take button opens it as a
            dialog instead. */}
        <Card as="section" className="hidden lg:block lg:sticky lg:top-0">
          <CardHeader title="Basket" subtitle={lines.length === 0 ? "Empty" : `${lines.length} item${lines.length === 1 ? "" : "s"}`} />
          <CardBody className="space-y-4">{basketBody}</CardBody>
        </Card>
      </div>

      {/* HK-1b: ONE way to the pay buttons below lg, floating bottom right.
          Fixed, so it never moves the catalogue: a button that appeared ABOVE
          the tiles on the first tap would push them down, and the second tap
          would land on the wrong product. Bottom right because the ☰ button
          owns the bottom left and the thumb reaches here; <main>'s bottom
          padding (96px below md) lets the last tiles scroll clear of it, and
          the extra padding on this page covers md to lg, where <main> only
          pads 24px. */}
      {lines.length > 0 && (
        <button
          type="button"
          onClick={() => setBasketOpen(true)}
          className="lg:hidden fixed right-4 z-20 h-14 pl-5 pr-4 rounded-full bg-accent-fill text-accent-fg font-semibold flex items-center gap-3 shadow-overlay active:scale-95 transition-transform"
          style={{ bottom: "max(1rem, env(safe-area-inset-bottom))" }}
          aria-label={`Take payment, ${lines.length} item${lines.length === 1 ? "" : "s"}, ${formatMoney(String(total), saleCurrency)}`}
        >
          <span className="text-base">Take</span>
          <span className="text-base tabular-nums">{formatMoney(String(total), saleCurrency)}</span>
          <span className="h-6 min-w-6 px-1.5 rounded-full bg-accent-fg text-accent-fill text-xs flex items-center justify-center tabular-nums">
            {Object.values(cart).reduce((n, c) => n + c, 0)}
          </span>
        </button>
      )}
      <div aria-hidden className="h-20 lg:hidden" />

      {basketOpen && lines.length > 0 && (
        <Modal title="Basket" onClose={() => setBasketOpen(false)}>
          <div className="space-y-4">{basketBody}</div>
        </Modal>
      )}
    </PosShell>
  );
}
