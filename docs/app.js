(() => {
  const STORAGE_KEY = "expim_analytics_demo_v1";

  const SEED_DATA = {
    products: [
      { id: 1, internal_sku: "SKU-A", name: "Товар А" },
      { id: 2, internal_sku: "SKU-B", name: "Товар Б" },
    ],
    purchases: [
      { id: 1, product_id: 1, purchase_date: "2026-12-01", quantity: 1, unit_cost: 800 },
      { id: 2, product_id: 1, purchase_date: "2026-12-03", quantity: 3, unit_cost: 1000 },
      { id: 3, product_id: 2, purchase_date: "2026-12-04", quantity: 5, unit_cost: 600 },
    ],
    sales: [
      { id: 1, sale_date: "2026-12-05", marketplace: "Ozon", product_id: 1, quantity: 2, unit_price: 1500, commission: 300, logistics: 100, ads: 150 },
      { id: 2, sale_date: "2026-12-06", marketplace: "WB",   product_id: 1, quantity: 1, unit_price: 1500, commission: 150, logistics: 50,  ads: 100 },
      { id: 3, sale_date: "2026-12-07", marketplace: "Ozon", product_id: 2, quantity: 2, unit_price: 1200, commission: 240, logistics: 120, ads: 80 },
    ],
  };

  let useBackend = false;

  const fmtMoney = (val) => `${Number(val || 0).toLocaleString("ru-RU", { maximumFractionDigits: 2 })} ₽`;
  const fmtPct = (val) => `${Number(val || 0).toLocaleString("ru-RU", { minimumFractionDigits: 1, maximumFractionDigits: 2 })}%`;
  const fmtDate = (iso) => {
    if (!iso) return "";
    const [y, m, d] = iso.split("-");
    return `${d}.${m}.${y}`;
  };

  // --- Browser fallback FIFO engine (mirrors app/fifo.py + app/db.py) ---
  function loadLocalState() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (raw) return JSON.parse(raw);
    } catch (_) {}
    const fresh = structuredClone(SEED_DATA);
    localStorage.setItem(STORAGE_KEY, JSON.stringify(fresh));
    return fresh;
  }

  function saveLocalState(state) {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
  }

  function computeLocalFifo(state) {
    const batchesByProduct = {};
    const sortedBatches = [...state.purchases].sort((a, b) =>
      a.purchase_date.localeCompare(b.purchase_date) || a.id - b.id
    );
    for (const b of sortedBatches) {
      if (!batchesByProduct[b.product_id]) batchesByProduct[b.product_id] = [];
      batchesByProduct[b.product_id].push({
        ...b,
        remaining: Number(b.quantity),
      });
    }

    const sortedSales = [...state.sales].sort((a, b) =>
      a.sale_date.localeCompare(b.sale_date) || a.id - b.id
    );

    const allocBySale = {};
    for (const s of sortedSales) {
      const list = batchesByProduct[s.product_id] || [];
      let need = Number(s.quantity);
      const avail = list
        .filter((b) => b.purchase_date <= s.sale_date)
        .reduce((acc, b) => acc + b.remaining, 0);
      if (avail < need) {
        throw new Error(
          `Недостаточно остатков на дату ${s.sale_date}: нужно ${need} шт., доступно ${avail} шт.`
        );
      }

      const saleAllocs = [];
      for (const b of list) {
        if (need === 0) break;
        if (b.purchase_date > s.sale_date || b.remaining <= 0) continue;
        const take = Math.min(need, b.remaining);
        b.remaining -= take;
        need -= take;
        saleAllocs.push({
          batch_id: b.id,
          purchase_date: b.purchase_date,
          quantity: take,
          unit_cost: b.unit_cost,
          subtotal: Math.round(take * b.unit_cost * 100) / 100,
        });
      }
      allocBySale[s.id] = saleAllocs;
    }

    const remainingByBatch = {};
    for (const list of Object.values(batchesByProduct)) {
      for (const b of list) remainingByBatch[b.id] = b.remaining;
    }
    return { allocBySale, remainingByBatch, sortedBatches, sortedSales };
  }

  function buildLocalAnalytics(dateFrom, dateTo) {
    const state = loadLocalState();
    const { allocBySale, remainingByBatch, sortedBatches, sortedSales } = computeLocalFifo(state);
    const prodMap = Object.fromEntries(state.products.map((p) => [p.id, p]));

    const invByProd = Object.fromEntries(
      state.products.map((p) => [
        p.id,
        { product_id: p.id, product_name: p.name, remaining_qty: 0, remaining_value: 0 },
      ])
    );

    const enrichedBatches = sortedBatches.map((b) => {
      const rem = remainingByBatch[b.id] || 0;
      const remVal = Math.round(rem * b.unit_cost * 100) / 100;
      invByProd[b.product_id].remaining_qty += rem;
      invByProd[b.product_id].remaining_value = Math.round((invByProd[b.product_id].remaining_value + remVal) * 100) / 100;
      return {
        id: b.id,
        product_id: b.product_id,
        product_name: prodMap[b.product_id].name,
        purchase_date: b.purchase_date,
        quantity: b.quantity,
        remaining_qty: rem,
        unit_cost: b.unit_cost,
        total_cost: Math.round(b.quantity * b.unit_cost * 100) / 100,
        remaining_value: remVal,
      };
    });

    const filteredSales = sortedSales
      .filter((s) => (!dateFrom || s.sale_date >= dateFrom) && (!dateTo || s.sale_date <= dateTo))
      .map((s) => {
        const allocs = allocBySale[s.id] || [];
        const fifoCogs = Math.round(allocs.reduce((acc, a) => acc + a.subtotal, 0) * 100) / 100;
        const revenue = Math.round(s.quantity * s.unit_price * 100) / 100;
        const totalExp = Math.round((s.commission + s.logistics + s.ads) * 100) / 100;
        const netProfit = Math.round((revenue - fifoCogs - totalExp) * 100) / 100;
        return {
          sale_id: s.id,
          sale_date: s.sale_date,
          marketplace: s.marketplace,
          product_id: s.product_id,
          product_name: prodMap[s.product_id].name,
          quantity: s.quantity,
          unit_price: s.unit_price,
          revenue,
          fifo_cogs: fifoCogs,
          commission: s.commission,
          logistics: s.logistics,
          ads: s.ads,
          total_expenses: totalExp,
          net_profit: netProfit,
          allocations: allocs,
        };
      });

    const revenue = Math.round(filteredSales.reduce((a, r) => a + r.revenue, 0) * 100) / 100;
    const fifoCogs = Math.round(filteredSales.reduce((a, r) => a + r.fifo_cogs, 0) * 100) / 100;
    const commission = Math.round(filteredSales.reduce((a, r) => a + r.commission, 0) * 100) / 100;
    const logistics = Math.round(filteredSales.reduce((a, r) => a + r.logistics, 0) * 100) / 100;
    const ads = Math.round(filteredSales.reduce((a, r) => a + r.ads, 0) * 100) / 100;
    const expenses = Math.round((commission + logistics + ads) * 100) / 100;
    const netProfit = Math.round((revenue - fifoCogs - expenses) * 100) / 100;
    const marginPct = revenue > 0 ? Math.round((netProfit / revenue) * 10000) / 100 : 0;
    const invQty = Object.values(invByProd).reduce((a, v) => a + v.remaining_qty, 0);
    const invVal = Math.round(Object.values(invByProd).reduce((a, v) => a + v.remaining_value, 0) * 100) / 100;

    const byProduct = state.products.map((p) => {
      const rows = filteredSales.filter((r) => r.product_id === p.id);
      const rev = rows.reduce((a, r) => a + r.revenue, 0);
      const cogs = rows.reduce((a, r) => a + r.fifo_cogs, 0);
      const exp = rows.reduce((a, r) => a + r.total_expenses, 0);
      const prof = Math.round((rev - cogs - exp) * 100) / 100;
      return {
        product_id: p.id,
        product_name: p.name,
        sold_qty: rows.reduce((a, r) => a + r.quantity, 0),
        revenue: rev,
        fifo_cogs: cogs,
        expenses: exp,
        net_profit: prof,
        margin_pct: rev > 0 ? Math.round((prof / rev) * 10000) / 100 : 0,
        remaining_qty: invByProd[p.id].remaining_qty,
        remaining_value: invByProd[p.id].remaining_value,
      };
    });

    const byMarketplace = ["Ozon", "WB"].map((mp) => {
      const rows = filteredSales.filter((r) => r.marketplace === mp);
      const rev = rows.reduce((a, r) => a + r.revenue, 0);
      const cogs = rows.reduce((a, r) => a + r.fifo_cogs, 0);
      const exp = rows.reduce((a, r) => a + r.total_expenses, 0);
      const prof = Math.round((rev - cogs - exp) * 100) / 100;
      return {
        marketplace: mp,
        sold_qty: rows.reduce((a, r) => a + r.quantity, 0),
        revenue: rev,
        fifo_cogs: cogs,
        expenses: exp,
        net_profit: prof,
        margin_pct: rev > 0 ? Math.round((prof / rev) * 10000) / 100 : 0,
      };
    });

    return {
      products: state.products,
      kpis: {
        revenue,
        fifo_cogs: fifoCogs,
        expenses,
        commission,
        logistics,
        ads,
        net_profit: netProfit,
        margin_pct: marginPct,
        inventory_qty: invQty,
        inventory_value: invVal,
      },
      by_product: byProduct,
      by_marketplace: byMarketplace,
      sales: filteredSales,
      purchases: enrichedBatches,
    };
  }

  // --- Data transport abstraction ---
  async function detectBackend() {
    try {
      const res = await fetch("/api/health", { cache: "no-store" });
      if (res.ok) {
        const data = await res.json();
        if (data && data.status === "ok") {
          useBackend = true;
          return;
        }
      }
    } catch (_) {}
    useBackend = false;
  }

  async function fetchAnalytics() {
    const dateFrom = document.getElementById("dateFrom").value;
    const dateTo = document.getElementById("dateTo").value;
    if (useBackend) {
      const params = new URLSearchParams();
      if (dateFrom) params.set("date_from", dateFrom);
      if (dateTo) params.set("date_to", dateTo);
      const res = await fetch(`/api/analytics?${params.toString()}`);
      if (!res.ok) throw new Error("Не удалось загрузить аналитику");
      return res.json();
    }
    return buildLocalAnalytics(dateFrom || null, dateTo || null);
  }

  async function createPurchase(payload) {
    if (useBackend) {
      const res = await fetch("/api/purchases", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Ошибка добавления поступления");
      return data;
    }
    const state = loadLocalState();
    const nextId = state.purchases.reduce((m, p) => Math.max(m, p.id), 0) + 1;
    state.purchases.push({ id: nextId, ...payload });
    computeLocalFifo(state);
    saveLocalState(state);
  }

  async function createSale(payload) {
    if (useBackend) {
      const res = await fetch("/api/sales", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Ошибка добавления продажи");
      return data;
    }
    const state = loadLocalState();
    const nextId = state.sales.reduce((m, s) => Math.max(m, s.id), 0) + 1;
    state.sales.push({ id: nextId, ...payload });
    computeLocalFifo(state); // throws if insufficient stock
    saveLocalState(state);
  }

  async function resetAllData() {
    if (useBackend) {
      await fetch("/api/reset", { method: "POST" });
    } else {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(structuredClone(SEED_DATA)));
    }
  }

  // --- Rendering ---
  function populateSelects(products) {
    const selP = document.getElementById("purchaseProductSelect");
    const selS = document.getElementById("saleProductSelect");
    if (selP.options.length === products.length) return;
    const opts = products.map((p) => `<option value="${p.id}">${p.name}</option>`).join("");
    selP.innerHTML = opts;
    selS.innerHTML = opts;
  }

  function renderDashboard(data) {
    populateSelects(data.products);
    const k = data.kpis;

    document.getElementById("kpiRevenue").textContent = fmtMoney(k.revenue);
    document.getElementById("kpiSalesCount").textContent = `Продаж в выборке: ${data.sales.length}`;
    document.getElementById("kpiCogs").textContent = fmtMoney(k.fifo_cogs);
    document.getElementById("kpiExpenses").textContent = fmtMoney(k.expenses);
    const expShare = k.revenue > 0 ? Math.round((k.expenses / k.revenue) * 1000) / 10 : 0;
    document.getElementById("kpiExpensesShare").textContent = `Доля от выручки: ${fmtPct(expShare)}`;
    document.getElementById("kpiProfit").textContent = fmtMoney(k.net_profit);
    document.getElementById("kpiMargin").textContent = `Маржинальность: ${fmtPct(k.margin_pct)}`;
    document.getElementById("kpiInventoryValue").textContent = fmtMoney(k.inventory_value);
    document.getElementById("kpiInventoryQty").textContent = `На складе: ${k.inventory_qty} шт.`;

    // By product
    document.getElementById("productTableBody").innerHTML = data.by_product
      .map(
        (p) => `
        <tr>
          <td><strong>${p.product_name}</strong></td>
          <td class="num">${p.sold_qty} шт.</td>
          <td class="num">${fmtMoney(p.revenue)}</td>
          <td class="num">${fmtMoney(p.fifo_cogs)}</td>
          <td class="num">${fmtMoney(p.expenses)}</td>
          <td class="num ${p.net_profit >= 0 ? "profit-pos" : "profit-neg"}">${fmtMoney(p.net_profit)}</td>
          <td class="num">${fmtPct(p.margin_pct)}</td>
          <td class="num">${p.remaining_qty} шт. · <strong>${fmtMoney(p.remaining_value)}</strong></td>
        </tr>`
      )
      .join("");

    // By marketplace
    document.getElementById("mpTableBody").innerHTML = data.by_marketplace
      .map(
        (m) => `
        <tr>
          <td><span class="mp-pill ${m.marketplace === "Ozon" ? "mp-ozon" : "mp-wb"}">${m.marketplace}</span></td>
          <td class="num">${m.sold_qty}</td>
          <td class="num">${fmtMoney(m.revenue)}</td>
          <td class="num">${fmtMoney(m.fifo_cogs)}</td>
          <td class="num">${fmtMoney(m.expenses)}</td>
          <td class="num ${m.net_profit >= 0 ? "profit-pos" : "profit-neg"}">${fmtMoney(m.net_profit)}</td>
          <td class="num">${fmtPct(m.margin_pct)}</td>
        </tr>`
      )
      .join("");

    // Expense structure bars
    const totalExp = k.expenses || 1;
    const bars = [
      { label: "Комиссия", val: k.commission, cls: "fill-comm" },
      { label: "Логистика", val: k.logistics, cls: "fill-log" },
      { label: "Реклама", val: k.ads, cls: "fill-ads" },
    ];
    document.getElementById("expenseBars").innerHTML = bars
      .map((b) => {
        const pct = k.expenses > 0 ? Math.round((b.val / totalExp) * 100) : 0;
        return `
        <div class="bar-row">
          <span>${b.label}</span>
          <div class="bar-track"><div class="bar-fill ${b.cls}" style="width:${pct}%"></div></div>
          <span class="num">${fmtMoney(b.val)} (${pct}%)</span>
        </div>`;
      })
      .join("");

    // Sales table with FIFO batch breakdown
    document.getElementById("salesTableBody").innerHTML =
      data.sales.length === 0
        ? `<tr><td colspan="8" style="text-align:center;color:#64748b;padding:20px;">За выбранный период продаж нет</td></tr>`
        : data.sales
            .map((s) => {
              const parts = s.allocations
                .map((a) => `${a.quantity} шт × ${fmtMoney(a.unit_cost)} (${fmtDate(a.purchase_date).slice(0, 5)})`)
                .join(" + ");
              return `
              <tr>
                <td>${fmtDate(s.sale_date)}</td>
                <td><span class="mp-pill ${s.marketplace === "Ozon" ? "mp-ozon" : "mp-wb"}">${s.marketplace}</span></td>
                <td><strong>${s.product_name}</strong></td>
                <td class="num">${s.quantity} × ${fmtMoney(s.unit_price)}</td>
                <td class="num"><strong>${fmtMoney(s.revenue)}</strong></td>
                <td>
                  <div class="fifo-detail">
                    <span><strong>${fmtMoney(s.fifo_cogs)}</strong></span>
                    <span class="fifo-formula">${parts}</span>
                  </div>
                </td>
                <td class="num">
                  <div class="fifo-detail">
                    <span><strong>${fmtMoney(s.total_expenses)}</strong></span>
                    <span class="fifo-formula">Ком. ${s.commission} · Лог. ${s.logistics} · Рек. ${s.ads}</span>
                  </div>
                </td>
                <td class="num ${s.net_profit >= 0 ? "profit-pos" : "profit-neg"}">${fmtMoney(s.net_profit)}</td>
              </tr>`;
            })
            .join("");

    // Purchases & remaining batches
    document.getElementById("purchasesTableBody").innerHTML = data.purchases
      .map(
        (b) => `
        <tr>
          <td>${fmtDate(b.purchase_date)}</td>
          <td><strong>${b.product_name}</strong></td>
          <td class="num">${b.quantity} шт.</td>
          <td class="num">${fmtMoney(b.unit_cost)}</td>
          <td class="num">${fmtMoney(b.total_cost)}</td>
          <td class="num">${b.remaining_qty} шт.</td>
          <td class="num"><strong>${fmtMoney(b.remaining_value)}</strong></td>
        </tr>`
      )
      .join("");
  }

  async function refresh() {
    const data = await fetchAnalytics();
    renderDashboard(data);
  }

  function setMsg(id, text, isErr) {
    const el = document.getElementById(id);
    el.textContent = text;
    el.className = `form-msg ${isErr ? "err" : "ok"}`;
    if (!isErr) {
      setTimeout(() => {
        el.textContent = "";
      }, 3000);
    }
  }

  function switchTab(target) {
    document.querySelectorAll(".tab").forEach((t) => {
      t.classList.toggle("active", t.dataset.tab === target);
    });
    document.getElementById("tabSales").classList.toggle("hidden", target !== "sales");
    document.getElementById("tabPurchases").classList.toggle("hidden", target !== "purchases");
  }

  async function init() {
    await detectBackend();

    document.getElementById("dateFrom").addEventListener("change", refresh);
    document.getElementById("dateTo").addEventListener("change", refresh);

    document.getElementById("btnAllPeriod").addEventListener("click", () => {
      document.getElementById("dateFrom").value = "";
      document.getElementById("dateTo").value = "";
      refresh();
    });

    document.getElementById("btnTestWindow").addEventListener("click", () => {
      document.getElementById("dateFrom").value = "2026-12-06";
      document.getElementById("dateTo").value = "2026-12-07";
      refresh();
    });

    document.getElementById("btnReset").addEventListener("click", async () => {
      await resetAllData();
      document.getElementById("dateFrom").value = "";
      document.getElementById("dateTo").value = "";
      await refresh();
    });

    document.querySelectorAll(".tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    document.querySelectorAll(".kpi-clickable").forEach((card) => {
      card.addEventListener("click", () => {
        switchTab(card.dataset.targetTab);
        const panel = document.getElementById("operationsPanel");
        panel.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    });

    document.getElementById("purchaseForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      try {
        await createPurchase({
          purchase_date: fd.get("purchase_date"),
          product_id: Number(fd.get("product_id")),
          quantity: Number(fd.get("quantity")),
          unit_cost: Number(fd.get("unit_cost")),
        });
        setMsg("purchaseMsg", "Поступление добавлено, FIFO пересчитан", false);
        await refresh();
      } catch (err) {
        setMsg("purchaseMsg", err.message, true);
      }
    });

    document.getElementById("saleForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      try {
        await createSale({
          sale_date: fd.get("sale_date"),
          marketplace: fd.get("marketplace"),
          product_id: Number(fd.get("product_id")),
          quantity: Number(fd.get("quantity")),
          unit_price: Number(fd.get("unit_price")),
          commission: Number(fd.get("commission")),
          logistics: Number(fd.get("logistics")),
          ads: Number(fd.get("ads")),
        });
        setMsg("saleMsg", "Продажа добавлена, остатки и прибыль обновлены", false);
        await refresh();
      } catch (err) {
        setMsg("saleMsg", err.message, true);
      }
    });

    await refresh();
  }

  init();
})();
