/* dashboard.js — Dashboard page logic with analytics */

// ---- State ----
let salesChart = null;
let currentPeriod = 'monthly';
let customRange = { from: '', to: '' };

// ---- Formatters ----
function fmtCurrency(amount) {
  return Number(amount || 0).toLocaleString('en-IN', {
    style: 'currency',
    currency: 'INR',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

function fmtAmount(amount) {
  return '\u20B9' + Number(amount || 0).toLocaleString('en-IN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

function paymentBadge(mode) {
  const map = { Cash: 'badge-success', Card: 'badge-info', UPI: 'badge-warning', Combination: 'badge-neutral', Pending: 'badge-secondary' };
  return `<span class="badge ${map[mode] || 'badge-neutral'}">${mode}</span>`;
}

function pct(part, total) {
  if (!total) return '0%';
  return (part / total * 100).toFixed(1) + '%';
}

// ---- Section 1: Summary Cards ----
function removeSkeleton(id) {
  var el = document.getElementById(id);
  if (el) el.classList.remove('skeleton-val');
}

function renderPaymentSplit(containerId, cash, card, upi) {
  const el = document.getElementById(containerId);
  if (!el) return;
  const parts = [];
  if (cash > 0) parts.push(`<span class="txt-cash" style="font-weight:600;">Cash</span> <span>${fmtCurrency(cash)}</span>`);
  if (card > 0) parts.push(`<span class="txt-card" style="font-weight:600;">Card</span> <span>${fmtCurrency(card)}</span>`);
  if (upi  > 0) parts.push(`<span class="txt-upi" style="font-weight:600;">UPI</span> <span>${fmtCurrency(upi)}</span>`);
  el.innerHTML = parts.map(p => `<span style="white-space:nowrap;">${p}</span>`).join(
    '<span style="color:var(--border);margin:0 2px;">|</span>'
  );
}

// Dues collected today on earlier bills: first 3 rows, "+N more" for the rest,
// so the Today's Sales card keeps its size.
function renderTodayDues(list) {
  const el = document.getElementById('val-today-dues');
  if (!el) return;
  list = list || [];
  if (!list.length) { el.innerHTML = ''; return; }
  const rows = list.slice(0, 3).map(p => `
    <div style="display:flex;justify-content:space-between;gap:8px;white-space:nowrap;">
      <span style="overflow:hidden;text-overflow:ellipsis;">${escapeHtml(p.customer || p.bill_number)} <span style="color:var(--text-muted);">${escapeHtml(p.bill_number)}</span></span>
      <span style="font-weight:600;">${fmtCurrency(p.amount)} <span style="color:var(--text-muted);font-weight:400;">${escapeHtml(p.method)}</span></span>
    </div>`).join('');
  const more = list.length > 3
    ? `<div style="color:var(--text-muted);">+${list.length - 3} more</div>` : '';
  el.innerHTML = `<div style="color:var(--text-muted);margin-bottom:2px;">Dues received today</div>${rows}${more}`;
}

// Today's institution bills, laid out like the dues list. Not part of the sales
// figures above, which the heading says so nobody adds them up twice.
function renderTodayInstBills(list) {
  const el = document.getElementById('val-today-inst');
  if (!el) return;
  list = list || [];
  if (!list.length) { el.innerHTML = ''; return; }
  const rows = list.slice(0, 3).map(b => `
    <a href="/institution-bills/${b.id}" style="display:flex;justify-content:space-between;gap:8px;white-space:nowrap;color:inherit;text-decoration:none;">
      <span style="overflow:hidden;text-overflow:ellipsis;">${escapeHtml(b.company_name)} <span style="color:var(--text-muted);">${escapeHtml(b.bill_number)}</span></span>
      <span style="font-weight:600;">${fmtCurrency(b.total)} <span style="color:var(--text-muted);font-weight:400;">${b.remaining > 0 ? `Due ${fmtCurrency(b.remaining)}` : 'Paid'}</span></span>
    </a>`).join('');
  const more = list.length > 3
    ? `<a href="/bill-history" style="color:var(--text-muted);">+${list.length - 3} more in Bill History</a>` : '';
  el.innerHTML = `<div style="color:var(--text-muted);margin-bottom:2px;">Institution bills today (not in total above)</div>${rows}${more}`;
}

function renderSummary(data) {
  ['val-total-bills', 'val-total-customers', 'val-today-sales', 'val-month-sales'].forEach(removeSkeleton);
  document.getElementById('val-total-bills').textContent      = data.total_bills ?? '—';
  document.getElementById('val-total-customers').textContent  = data.total_customers ?? '—';
  document.getElementById('val-today-sales').textContent      = fmtCurrency(data.today_sales);
  document.getElementById('val-today-bills-count').textContent =
    data.today_bills ? `${data.today_bills} bill${data.today_bills !== 1 ? 's' : ''} today` : '';
  document.getElementById('val-month-sales').textContent      = fmtCurrency(data.this_month_sales);
  renderPaymentSplit('val-today-split', data.today_cash, data.today_card, data.today_upi);
  renderPaymentSplit('val-month-split', data.month_cash, data.month_card, data.month_upi);
  renderTodayDues(data.today_due_payments);
  renderTodayInstBills(data.today_institution_bills);
}

// ---- Section 2 & 3: Period Tabs + Chart ----
const PERIOD_TITLES = {
  daily:   'Daily Sales \u2014 Last 30 Days',
  monthly: 'Monthly Sales \u2014 Last 12 Months',
  yearly:  'Yearly Sales \u2014 Last 5 Years',
  custom:  'Sales \u2014 Custom Date Range',
};

function todayISO() {
  return istToday();  // IST calendar day, independent of operator timezone
}

function shiftDays(dateStr, delta) {
  const d = new Date(`${dateStr}T00:00:00`);
  d.setDate(d.getDate() + delta);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function ensureCustomRangeDefaults() {
  if (customRange.from && customRange.to) return;
  const to = todayISO();
  customRange = { from: shiftDays(to, -29), to };
}

function syncCustomRangeInputs() {
  ensureCustomRangeDefaults();
  document.getElementById('custom-date-from').value = customRange.from;
  document.getElementById('custom-date-to').value = customRange.to;
}

function setCustomRangeVisibility(show) {
  document.getElementById('custom-range-controls').style.display = show ? 'block' : 'none';
  if (show) syncCustomRangeInputs();
}

function setActiveTab(period) {
  ['daily', 'monthly', 'yearly', 'custom'].forEach(p => {
    const btn = document.getElementById(`tab-${p}`);
    if (p === period) {
      btn.classList.add('btn-primary');
      btn.classList.remove('btn-secondary');
    } else {
      btn.classList.remove('btn-primary');
      btn.classList.add('btn-secondary');
    }
  });
  document.getElementById('chart-title').textContent = PERIOD_TITLES[period];
  setCustomRangeVisibility(period === 'custom');
}

// Read the chart palette + axis colours from the CSS custom properties so
// the bars, ticks and grid stay in step with the theme. Re-read on every
// call — the values change when the user toggles the theme.
function chartColors() {
  const css = getComputedStyle(document.documentElement);
  const pay = n => css.getPropertyValue('--pay-' + n).trim();
  return {
    cash: pay('cash'),
    card: pay('card'),
    upi:  pay('upi'),
    tick: css.getPropertyValue('--text-muted').trim(),
    grid: css.getPropertyValue('--border').trim(),
  };
}

function buildChart(labels, cashData, cardData, upiData) {
  const ctx = document.getElementById('sales-chart').getContext('2d');
  if (salesChart) salesChart.destroy();
  const c = chartColors();
  salesChart = new Chart(ctx, {
    type: 'bar',
    data: {
      labels,
      datasets: [
        { label: 'Cash', data: cashData, backgroundColor: c.cash, stack: 'sales' },
        { label: 'Card', data: cardData, backgroundColor: c.card, stack: 'sales' },
        { label: 'UPI',  data: upiData,  backgroundColor: c.upi,  stack: 'sales' },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { position: 'bottom', labels: { color: c.tick } },
        tooltip: {
          callbacks: {
            label(item) {
              return ` ${item.dataset.label}: ${fmtAmount(item.raw)}`;
            },
            footer(items) {
              const total = items.reduce((s, i) => s + (i.raw || 0), 0);
              return `Total: ${fmtAmount(total)}`;
            },
          },
        },
      },
      scales: {
        x: {
          stacked: true,
          ticks: { color: c.tick },
        },
        y: {
          stacked: true,
          ticks: {
            color: c.tick,
            callback(value) {
              if (value >= 100000) return '\u20B9' + (value / 100000).toFixed(1) + 'L';
              if (value >= 1000)   return '\u20B9' + (value / 1000).toFixed(0) + 'K';
              return '\u20B9' + value;
            },
          },
          grid: { color: c.grid },
        },
      },
    },
  });
}

// Re-theme an existing chart in place when the user toggles the theme.
function restyleChartForTheme() {
  if (!salesChart) return;
  const c = chartColors();
  salesChart.data.datasets[0].backgroundColor = c.cash;
  salesChart.data.datasets[1].backgroundColor = c.card;
  salesChart.data.datasets[2].backgroundColor = c.upi;
  salesChart.options.plugins.legend.labels.color = c.tick;
  salesChart.options.scales.x.ticks.color = c.tick;
  salesChart.options.scales.y.ticks.color = c.tick;
  salesChart.options.scales.y.grid.color  = c.grid;
  salesChart.update();
}

document.addEventListener('snx:themechange', restyleChartForTheme);

function updateChart(labels, cashData, cardData, upiData) {
  if (!salesChart) {
    buildChart(labels, cashData, cardData, upiData);
    return;
  }
  salesChart.data.labels           = labels;
  salesChart.data.datasets[0].data = cashData;
  salesChart.data.datasets[1].data = cardData;
  salesChart.data.datasets[2].data = upiData;
  salesChart.update();
}

// ---- Section 4: Payment Method Cards ----
function renderPaymentCards(data) {
  ['pcard-cash-amount', 'pcard-card-amount', 'pcard-upi-amount'].forEach(removeSkeleton);

  const totalSales = data.reduce((s, d) => s + d.total_sales, 0);
  const totalCash  = data.reduce((s, d) => s + d.cash, 0);
  const totalCard  = data.reduce((s, d) => s + d.card, 0);
  const totalUpi   = data.reduce((s, d) => s + d.upi, 0);

  document.getElementById('pcard-cash-amount').textContent = fmtCurrency(totalCash);
  document.getElementById('pcard-card-amount').textContent = fmtCurrency(totalCard);
  document.getElementById('pcard-upi-amount').textContent  = fmtCurrency(totalUpi);

  document.getElementById('pcard-cash-pct').textContent = `${pct(totalCash, totalSales)} of period sales`;
  document.getElementById('pcard-card-pct').textContent = `${pct(totalCard, totalSales)} of period sales`;
  document.getElementById('pcard-upi-pct').textContent  = `${pct(totalUpi,  totalSales)} of period sales`;
}

function periodLabel(period) {
  if (period === 'custom') {
    ensureCustomRangeDefaults();
    return `${customRange.from} to ${customRange.to}`;
  }
  if (period === 'daily') return 'Last 30 days';
  if (period === 'yearly') return 'Last 5 years';
  return 'Last 12 months';
}

function renderSalespersonTable(rows, period) {
  const loading = document.getElementById('salesperson-loading');
  const empty = document.getElementById('salesperson-empty');
  const wrap = document.getElementById('salesperson-table-wrap');
  const tbody = document.getElementById('salesperson-body');
  const label = document.getElementById('salesperson-period-label');

  loading.style.display = 'none';
  label.textContent = periodLabel(period);

  if (!rows.length) {
    wrap.style.display = 'none';
    empty.style.display = 'block';
    return;
  }

  empty.style.display = 'none';
  wrap.style.display = 'block';
  tbody.innerHTML = rows.map(row => `
    <tr>
      <td><span class="fw-600">${row.salesperson_name}</span></td>
      <td class="text-right">${row.bill_count}</td>
      <td class="text-right fw-600">${fmtCurrency(row.total_sales)}</td>
    </tr>
  `).join('');
}

// ---- Section 5: Recent Bills ----
function renderRecentBills(bills) {
  const loading = document.getElementById('recent-bills-loading');
  const empty   = document.getElementById('recent-bills-empty');
  const wrap    = document.getElementById('recent-bills-table-wrap');
  const tbody   = document.getElementById('recent-bills-body');

  loading.style.display = 'none';

  if (!bills.length) {
    empty.style.display = 'block';
    return;
  }

  wrap.style.display = 'block';
  tbody.innerHTML = bills.slice(0, 10).map(b => `
    <tr onclick="location.href='/bills/${b.id}'" style="cursor:pointer;">
      <td><span class="fw-600">${b.bill_number}</span></td>
      <td>${escapeHtml(b.customer_name_snapshot) || '—'}</td>
      <td class="col-date">${b.bill_date || '—'}</td>
      <td class="text-right fw-600">${fmtCurrency(b.final_total)}</td>
      <td class="col-payment">${paymentBadge(b.payment_mode_type)}</td>
      <td>
        <a href="/bills/${b.id}" class="btn btn-secondary btn-sm" onclick="event.stopPropagation()">View</a>
      </td>
    </tr>
  `).join('');
}

// ---- Load analytics period ----
async function loadPeriodData(period) {
  const loading = document.getElementById('chart-loading');
  const wrap    = document.getElementById('chart-wrap');
  const customRangeError = document.getElementById('custom-range-error');
  const salespersonLoading = document.getElementById('salesperson-loading');
  const salespersonWrap = document.getElementById('salesperson-table-wrap');
  const salespersonEmpty = document.getElementById('salesperson-empty');

  loading.style.display = 'block';
  wrap.style.display    = 'none';
  customRangeError.textContent = '';
  salespersonLoading.style.display = 'flex';
  salespersonWrap.style.display = 'none';
  salespersonEmpty.style.display = 'none';

  try {
    let url = `/api/analytics?period=${period}`;
    let salespersonUrl = `/api/analytics/salespersons?period=${period}`;
    if (period === 'custom') {
      ensureCustomRangeDefaults();
      url += `&from=${encodeURIComponent(customRange.from)}&to=${encodeURIComponent(customRange.to)}`;
      salespersonUrl += `&from=${encodeURIComponent(customRange.from)}&to=${encodeURIComponent(customRange.to)}`;
    }

    const [res, salespersonRes] = await Promise.all([
      fetch(url),
      fetch(salespersonUrl),
    ]);
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || 'API error');
    }
    if (!salespersonRes.ok) {
      const err = await salespersonRes.json().catch(() => ({}));
      throw new Error(err.error || 'Failed to load salesperson analytics');
    }
    let data = await res.json();
    const salespersonRows = await salespersonRes.json();

    // On mobile: trim visible buckets to avoid crowded axis
    const isMobile = window.innerWidth <= 768;
    if (isMobile && period === 'daily')   data = data.slice(-7);
    if (isMobile && period === 'monthly') data = data.slice(-6);
    if (isMobile && period === 'custom' && data.length > 7) data = data.slice(-7);

    const labels   = data.map(d => d.label);
    const cashData = data.map(d => d.cash);
    const cardData = data.map(d => d.card);
    const upiData  = data.map(d => d.upi);

    updateChart(labels, cashData, cardData, upiData);
    renderPaymentCards(data);
    renderSalespersonTable(salespersonRows, period);
  } catch (err) {
    console.error('Analytics load error:', err);
    if (period === 'custom') {
      customRangeError.textContent = err.message;
    }
    salespersonLoading.style.display = 'none';
  } finally {
    loading.style.display = 'none';
    wrap.style.display    = 'block';
  }
}

// ---- Period tab switch ----
async function switchPeriod(period) {
  currentPeriod = period;
  setActiveTab(period);
  await loadPeriodData(period);
}

async function applyCustomRange() {
  const from = document.getElementById('custom-date-from').value;
  const to = document.getElementById('custom-date-to').value;
  const errorEl = document.getElementById('custom-range-error');

  errorEl.textContent = '';
  if (!from || !to) {
    errorEl.textContent = 'Select both from and to dates.';
    return;
  }
  if (from > to) {
    errorEl.textContent = 'From date cannot be after to date.';
    return;
  }

  customRange = { from, to };
  currentPeriod = 'custom';
  setActiveTab('custom');
  await loadPeriodData('custom');
}

// ---- Main load ----
async function loadDashboard() {
  // Summary + bills in parallel
  try {
    const [summaryRes, billsRes] = await Promise.all([
      fetch('/api/analytics/summary'),
      fetch('/api/bills?limit=10'),
    ]);

    if (summaryRes.ok) renderSummary(await summaryRes.json());

    if (billsRes.ok) {
      renderRecentBills(await billsRes.json());
    } else {
      document.getElementById('recent-bills-loading').innerHTML =
        '<span class="text-danger">Failed to load bills.</span>';
    }
  } catch (err) {
    console.error(err);
    document.getElementById('recent-bills-loading').innerHTML =
      `<span class="text-danger">Failed to load data: ${err.message}</span>`;
  }

  // Load default period chart
  setActiveTab('monthly');
  await loadPeriodData('monthly');
}

// ---- Export ----
function exportSales() {
  let url = `/api/export/bills?period=${currentPeriod}`;
  if (currentPeriod === 'custom') {
    ensureCustomRangeDefaults();
    url += `&from=${encodeURIComponent(customRange.from)}&to=${encodeURIComponent(customRange.to)}`;
  }
  window.location.href = url;
}

document.addEventListener('DOMContentLoaded', loadDashboard);
