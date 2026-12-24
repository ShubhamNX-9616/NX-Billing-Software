/* ============================================================
   bill-form.js — Form init, validation, save, and mobile search
   Depends on: all other bill-*.js modules
   ============================================================ */

// ---- Validation helpers ----
function setError(elId, msg) {
  const el = document.getElementById(elId);
  if (el) el.textContent = msg;
}

function clearErrors() {
  ['mobile-error','name-error','salesperson-error','items-error','payment-error','save-error','advance-error','roundoff-error'].forEach(id => setError(id, ''));
}

// ---- Load next bill number ----
async function loadNextBillNumber() {
  try {
    const res  = await fetch('/api/bills/next-number');
    const data = await res.json();
    document.getElementById('bill-number').value = data.next_number || 'Auto';
  } catch {
    document.getElementById('bill-number').value = 'Auto';
  }
}

// ---- Customer summary panel ----
function fmtINR(amount) {
  return '₹' + Number(amount).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

async function fetchAndShowCustomerSummary(mobile) {
  const el = document.getElementById('customer-summary');
  if (!el || !mobile) return;
  try {
    // When editing an existing bill, its own balance is not a "previous" due.
    const exclude = EDIT_MODE ? `&exclude_bill_id=${encodeURIComponent(BILL_ID)}` : '';
    const res  = await fetch(`/api/customers/summary?mobile=${encodeURIComponent(mobile)}${exclude}`);
    const data = await res.json();
    if (!res.ok || !data.total_bills) { el.style.display = 'none'; return; }

    const lastPart = data.last_bill_amount != null
      ? `<span style="font-weight:700;color:var(--text);">${fmtINR(data.last_bill_amount)}</span>
         <span style="color:var(--text-muted);font-size:11px;margin-left:4px;">${data.last_bill_date || ''}</span>`
      : '<span style="color:var(--text-muted);">—</span>';

    // Unpaid balance left on this customer's earlier bills, so it is seen before billing.
    const due = Number(data.total_due || 0);
    const duePart = due > 0
      ? `<span style="font-weight:700;font-size:16px;color:var(--danger);">${fmtINR(due)}</span>
         <span style="color:var(--text-muted);font-size:11px;margin-left:4px;">on ${data.due_bills} bill${data.due_bills === 1 ? '' : 's'}</span>`
      : '<span style="color:var(--text-muted);">No dues</span>';

    el.innerHTML = `
      <div style="display:flex;gap:24px;flex-wrap:wrap;align-items:flex-start;">
        <div>
          <div style="color:var(--text-muted);font-size:11px;text-transform:uppercase;letter-spacing:.4px;margin-bottom:2px;">Total Bills</div>
          <div style="font-weight:700;font-size:16px;color:var(--text);">${data.total_bills}</div>
        </div>
        <div>
          <div style="color:var(--text-muted);font-size:11px;text-transform:uppercase;letter-spacing:.4px;margin-bottom:2px;">Total Spent</div>
          <div style="font-weight:700;font-size:16px;color:var(--text);">${fmtINR(data.total_spent)}</div>
        </div>
        <div>
          <div style="color:var(--text-muted);font-size:11px;text-transform:uppercase;letter-spacing:.4px;margin-bottom:2px;">Last Bill</div>
          <div style="font-size:14px;">${lastPart}</div>
        </div>
        <div id="customer-summary-due">
          <div style="color:var(--text-muted);font-size:11px;text-transform:uppercase;letter-spacing:.4px;margin-bottom:2px;">Previous Due</div>
          <div style="font-size:14px;">${duePart}</div>
        </div>
      </div>`;
    el.style.display = '';
  } catch (_) {
    el.style.display = 'none';
  }
}

function clearCustomerSummary() {
  const el = document.getElementById('customer-summary');
  if (el) { el.innerHTML = ''; el.style.display = 'none'; }
}

// ---- Saved customer name ----
// A bill keeps its own copy of the name, so correcting it on the form leaves the
// customer record as it was. When the two differ, offer to update the record.
let savedCustomer = null;   // { mobile, name } as stored in billing

function setSavedCustomer(mobile, customer) {
  // Only billing records carry an id; tailoring-only matches have nothing to rename.
  savedCustomer = customer && customer.id ? { mobile, name: customer.name } : null;
  renderSavedNameHint();
}

async function loadSavedCustomer(mobile) {
  if (!mobile) return;
  try {
    const res  = await fetch(`/api/customers/search?mobile=${encodeURIComponent(mobile)}`);
    const data = await res.json();
    setSavedCustomer(mobile, data.found ? data.customer : null);
  } catch (_) {
    setSavedCustomer(mobile, null);
  }
}

function renderSavedNameHint() {
  const hint = document.getElementById('saved-name-hint');
  if (!hint) return;
  const mobile = normalizeMobile(document.getElementById('customer-mobile').value.trim());
  const name   = document.getElementById('customer-name').value.trim();
  const differs = !!savedCustomer && savedCustomer.mobile === mobile
                  && !!name && name !== savedCustomer.name;
  document.getElementById('saved-name-text').textContent =
    differs ? `Saved as "${savedCustomer.name}".` : '';
  hint.style.display = differs ? '' : 'none';
}

async function updateSavedName() {
  const name = document.getElementById('customer-name').value.trim();
  if (!savedCustomer || !name) return;
  const { mobile, name: oldName } = savedCustomer;
  if (!confirm(`Change the saved name for ${mobile}\nfrom "${oldName}"\nto "${name}"?`)) return;

  const btn = document.getElementById('btn-update-saved-name');
  btn.disabled = true;
  setError('name-error', '');
  try {
    const res  = await fetch('/api/customers/name', {
      method:  'PUT',
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify({ mobile, name }),
    });
    const result = await res.json();
    if (!res.ok) { setError('name-error', result.error || 'Failed to update name.'); return; }
    setSavedCustomer(mobile, { id: true, name: result.name });
  } catch (err) {
    setError('name-error', 'Network error: ' + err.message);
  } finally {
    btn.disabled = false;
  }
}

function setupSavedNameHint() {
  ['customer-name', 'customer-mobile'].forEach(id =>
    document.getElementById(id).addEventListener('input', renderSavedNameHint));
  document.getElementById('btn-update-saved-name').addEventListener('click', updateSavedName);
}

// ---- Mobile search ----
function setupMobileSearch() {
  const input = document.getElementById('customer-mobile');
  input.addEventListener('input', debounce(doMobileSearch, 300));
}

async function doMobileSearch() {
  const raw      = document.getElementById('customer-mobile').value.trim();
  const norm     = normalizeMobile(raw);
  const statusEl = document.getElementById('customer-status');
  const nameEl   = document.getElementById('customer-name');
  const spinner  = document.getElementById('mobile-spinner');
  const errEl    = document.getElementById('mobile-error');

  errEl.textContent    = '';
  statusEl.textContent = '';

  if (norm.length < 10) { if (raw.length > 0) nameEl.value = ''; return; }
  if (norm.length > 10) { errEl.textContent = 'Enter a valid 10-digit mobile number.'; return; }

  spinner.style.display = 'inline-block';
  try {
    const res  = await fetch(`/api/customers/search?mobile=${norm}`);
    const data = await res.json();
    if (data.found) {
      nameEl.value = data.customer.name;
      setSavedCustomer(norm, data.customer);
      nameEl.style.transition = 'background 0.15s';
      nameEl.classList.add('field-flash');
      setTimeout(() => {
        nameEl.classList.remove('field-flash');
        setTimeout(() => { nameEl.style.transition = ''; }, 300);
      }, 700);
      statusEl.innerHTML = '<span class="badge badge-success"><svg class="ico" aria-hidden="true"><use href="#i-check-circle"/></svg> Existing Customer</span>';
      fetchAndShowCustomerSummary(norm);
    } else {
      nameEl.value = '';
      statusEl.innerHTML = '<span class="badge badge-info">New Customer</span>';
      clearCustomerSummary();
      nameEl.focus();
    }
  } catch {
    statusEl.innerHTML = '<span class="text-danger">Search failed</span>';
    clearCustomerSummary();
  } finally {
    spinner.style.display = 'none';
  }
}

// ---- Name search (suggestion dropdown) ----
let _nameActiveIdx = -1;

function setupNameSearch() {
  const input = document.getElementById('customer-name');
  if (!input) return;
  input.addEventListener('input', debounce(doNameSuggest, 250));
  input.addEventListener('keydown', onNameSuggestKeydown);
  input.addEventListener('blur', () => setTimeout(hideNameSuggestions, 150));
}

function hideNameSuggestions() {
  const box = document.getElementById('name-suggestions');
  if (box) { box.innerHTML = ''; box.style.display = 'none'; }
  _nameActiveIdx = -1;
}

function _nameHighlight(idx) {
  const box = document.getElementById('name-suggestions');
  if (!box) return;
  const items = box.querySelectorAll('[data-suggest-item]');
  items.forEach((el, i) => { el.style.background = i === idx ? 'var(--bg)' : ''; });
  if (items[idx]) items[idx].scrollIntoView({ block: 'nearest' });
}

function onNameSuggestKeydown(e) {
  const box = document.getElementById('name-suggestions');
  if (!box || box.style.display === 'none') return;
  const items = box.querySelectorAll('[data-suggest-item]');
  if (!items.length) return;

  if (e.key === 'ArrowDown') {
    e.preventDefault();
    _nameActiveIdx = (_nameActiveIdx + 1) % items.length;
    _nameHighlight(_nameActiveIdx);
  } else if (e.key === 'ArrowUp') {
    e.preventDefault();
    _nameActiveIdx = (_nameActiveIdx - 1 + items.length) % items.length;
    _nameHighlight(_nameActiveIdx);
  } else if (e.key === 'Enter' && _nameActiveIdx >= 0) {
    e.preventDefault();
    items[_nameActiveIdx].dispatchEvent(new MouseEvent('mousedown'));
  } else if (e.key === 'Escape') {
    hideNameSuggestions();
  }
}

async function doNameSuggest() {
  const input = document.getElementById('customer-name');
  const q = input.value.trim();
  const box = document.getElementById('name-suggestions');
  if (!box) return;
  if (q.length < 2) { hideNameSuggestions(); return; }
  try {
    const res  = await fetch(`/api/customers/suggest?q=${encodeURIComponent(q)}`);
    const list = await res.json();
    if (!Array.isArray(list) || !list.length) { hideNameSuggestions(); return; }
    _nameActiveIdx = -1;
    box.innerHTML = '';
    list.forEach(c => {
      const item = document.createElement('div');
      item.setAttribute('data-suggest-item', '');
      item.style.cssText = 'padding:8px 12px;cursor:pointer;border-bottom:1px solid var(--border);font-size:14px;color:var(--text);';
      const nameSpan = document.createElement('strong');
      nameSpan.textContent = c.name;
      nameSpan.style.cssText = 'color:var(--text);';
      const mobileSpan = document.createElement('span');
      mobileSpan.textContent = c.mobile ? ` ${c.mobile}` : '';
      mobileSpan.style.cssText = 'color:var(--text-muted);font-size:12px;margin-left:6px;';
      item.appendChild(nameSpan);
      item.appendChild(mobileSpan);
      item.addEventListener('mouseover', () => { item.style.background = 'var(--bg)'; });
      item.addEventListener('mouseout',  () => { if (item !== box.querySelectorAll('[data-suggest-item]')[_nameActiveIdx]) item.style.background = ''; });
      item.addEventListener('mousedown', () => {
        document.getElementById('customer-name').value   = c.name;
        document.getElementById('customer-mobile').value = c.mobile || '';
        document.getElementById('customer-status').innerHTML =
          '<span class="badge badge-success"><svg class="ico" aria-hidden="true"><use href="#i-check-circle"/></svg> Existing Customer</span>';
        hideNameSuggestions();
        fetchAndShowCustomerSummary(c.mobile);
        loadSavedCustomer(c.mobile);
      });
      box.appendChild(item);
    });
    box.style.display = 'block';
  } catch {
    hideNameSuggestions();
  }
}

// ---- Collect bill data ----
function collectBillData() {
  const mobile = normalizeMobile(document.getElementById('customer-mobile').value.trim());
  const name   = document.getElementById('customer-name').value.trim();
  const date   = document.getElementById('bill-date').value;
  const salespersonName = document.getElementById('salesperson-name').value;
  const notes  = document.getElementById('bill-notes').value.trim();
  const mode   = currentMode;

  const items = activeItemIds.map(id => ({
    cloth_type:        document.getElementById(`cloth-${id}`).value,
    company_name:      document.getElementById(`company-${id}`)?.value || '',
    quality_number:    document.getElementById(`quality-${id}`).value.trim() || null,
    quantity:          parseFloat(document.getElementById(`qty-${id}`).value)   || 0,
    unit_label:        (document.getElementById(`unit-${id}`).textContent || 'm').trim(),
    mrp:               parseFloat(document.getElementById(`mrp-${id}`).value)   || 0,
    discount_percent:  itemDataStore[id]?.effectiveDiscPct || 0,
    discount_amount:   itemDataStore[id]?.discPerUnit || 0,
    inventory_item_id: itemDataStore[id]?.inventoryItemId || null,
  }));

  const payments = [];
  if (mode === 'Combination') {
    ['Cash','Card','UPI'].forEach(m => {
      if (document.getElementById(`combo-chk-${m}`).checked) {
        payments.push({ payment_method: m,
                        amount: parseFloat(document.getElementById(`combo-amt-${m}`).value) || 0 });
      }
    });
  } else if (mode && mode !== 'Pending') {
    payments.push({ payment_method: mode,
                    amount: parseFloat(document.getElementById('payment-single-amount').value) || 0 });
  }

  const roundOff    = round2(parseFloat(document.getElementById('sum-roundoff')?.value) || 0);
  const advancePaid = round2(parseFloat(document.getElementById('advance-paid')?.value) || 0);
  const remaining   = round2(getFinalTotal() - advancePaid);

  return { customer_name: name, customer_mobile: mobile, bill_date: date,
           salesperson_name: salespersonName,
           notes,
           payment_mode_type: mode, items, payments,
           round_off:    roundOff,
           advance_paid: Math.max(0, advancePaid),
           remaining:    Math.max(0, remaining) };
}

// ---- Client-side validation ----
function validateBillData(data) {
  clearErrors();
  let valid = true;

  if (!/^[6-9]\d{9}$/.test(data.customer_mobile)) {
    setError('mobile-error', 'Enter a valid 10-digit Indian mobile number.');
    valid = false;
  }
  if (!data.customer_name) {
    setError('name-error', 'Customer name is required.');
    valid = false;
  }
  if (!data.bill_date) {
    setError('save-error', 'Bill date is required.');
    valid = false;
  }
  if (!data.salesperson_name) {
    setError('salesperson-error', 'Sales person is required.');
    valid = false;
  }

  if (!data.items.length) {
    setError('items-error', 'Add at least one item.');
    valid = false;
  } else {
    for (let i = 0; i < data.items.length; i++) {
      const item    = data.items[i];
      const itemCt  = clothTypes.find(t => t.type_name === item.cloth_type);
      const itemHasCo = itemCt ? itemCt.has_company !== 0 : true;
      if (itemHasCo && !item.company_name) {
        setError('items-error', `Item ${i+1}: Select a company.`); valid = false; break;
      }
      if (item.quantity <= 0) {
        setError('items-error', `Item ${i+1}: Quantity must be > 0.`); valid = false; break;
      }
      if (item.mrp <= 0) {
        setError('items-error', `Item ${i+1}: MRP must be greater than 0.`); valid = false; break;
      }
      if (item.discount_percent < 0 || item.discount_percent > 100) {
        setError('items-error', `Item ${i+1}: Discount must be 0–100.`); valid = false; break;
      }
    }
  }

  const finalTotal  = getFinalTotal();
  const advancePaid = data.advance_paid || 0;
  if (advancePaid < 0) {
    setError('advance-error', 'Advance paid cannot be negative.');
    valid = false;
  } else if (advancePaid > finalTotal) {
    setError('advance-error', 'Advance paid cannot exceed total payable.');
    valid = false;
  }

  if (data.payment_mode_type === 'Combination') {
    const checked = ['Cash','Card','UPI'].filter(m =>
      document.getElementById(`combo-chk-${m}`).checked);
    if (checked.length < 2) {
      setError('payment-error', 'Select at least 2 methods for Combination.');
      valid = false;
    } else {
      const sum = round2(data.payments.reduce((s, p) => s + p.amount, 0));
      if (Math.abs(sum - advancePaid) > 0.01) {
        setError('payment-error', `Payment sum (${fmt(sum)}) must equal advance paid (${fmt(advancePaid)}).`);
        valid = false;
      }
    }
  }

  return valid;
}

// ---- Edit mode: pre-fill all fields from existing bill ----
async function prefillEditForm() {
  try {
    const res = await fetch(`/api/bills/${BILL_ID}`);
    if (!res.ok) throw new Error('Failed to load bill for editing.');
    const bill = await res.json();

    document.getElementById('bill-number').value = bill.bill_number;
    document.getElementById('bill-date').value   = bill.bill_date;
    renderSalespersonOptions(bill.salesperson_name || 'Self');
    document.getElementById('bill-notes').value = bill.notes || '';

    const bnEl = document.getElementById('edit-warning-bill-num');
    if (bnEl) bnEl.textContent = bill.bill_number;

    document.getElementById('customer-mobile').value = bill.customer_mobile_snapshot;
    document.getElementById('customer-name').value   = bill.customer_name_snapshot;
    const statusEl = document.getElementById('customer-status');
    if (statusEl) statusEl.innerHTML = '<span class="badge badge-success"><svg class="ico" aria-hidden="true"><use href="#i-check-circle"/></svg> Existing Customer</span>';
    loadSavedCustomer(bill.customer_mobile_snapshot);

    for (const item of bill.items) {
      addItemRow();
      const id = activeItemIds[activeItemIds.length - 1];
      await setItemRowValues(id, item);
    }

    setPaymentMode(bill.payment_mode_type, bill.payments || []);

    const roEl = document.getElementById('sum-roundoff');
    if (roEl) roEl.value = (bill.round_off || 0) !== 0 ? Number(bill.round_off).toFixed(2) : '';
    roundOffUserModified = true;   // keep the saved R/O; don't re-derive it on edit

    const advEl = document.getElementById('advance-paid');
    if (advEl) advEl.value = (bill.advance_paid || 0).toFixed(2);
    advancePaidUserModified = true;

    const saveBtn = document.getElementById('btn-save');
    if (saveBtn) saveBtn.textContent = 'Update Bill';

    updateSummary();
  } catch (err) {
    document.getElementById('save-error').textContent = 'Failed to load bill data: ' + err.message;
  }
}

async function setItemRowValues(id, item) {
  const qtyEl     = document.getElementById(`qty-${id}`);
  const mrpEl     = document.getElementById(`mrp-${id}`);
  const discEl    = document.getElementById(`disc-${id}`);
  const discAmtEl = document.getElementById(`discamt-${id}`);
  const qualEl    = document.getElementById(`quality-${id}`);
  if (qtyEl)  qtyEl.value  = item.quantity;
  if (mrpEl)  mrpEl.value  = item.mrp;
  // Restore discount as flat ₹ to avoid lossy percentage round-trip
  const discPerUnit = round2((item.mrp || 0) - (item.rate_after_disc || 0));
  if (discEl)    discEl.value    = '';
  if (discAmtEl) discAmtEl.value = discPerUnit > 0 ? discPerUnit : '';
  if (qualEl)    qualEl.value    = item.quality_number || '';
  if (item.inventory_item_id) {
    itemDataStore[id].inventoryItemId = item.inventory_item_id;
    const codeEl = document.getElementById(`code-${id}`);
    if (codeEl && item.item_code) { codeEl.value = item.item_code; codeEl.dataset.looked = item.item_code; }
    showInventoryBadge(id, true);
  }
  await onClothChangeRestoring(id, item.cloth_type, item.company_name || '');
}

function setPaymentMode(mode, payments) {
  currentMode = mode || '';
  document.querySelectorAll('.payment-mode-tab').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.mode === mode);
  });
  if (mode && mode !== 'Pending') onPaymentModeChange(mode);

  if (mode === 'Combination') {
    ['Cash', 'Card', 'UPI'].forEach(m => {
      const chk = document.getElementById(`combo-chk-${m}`);
      const amt = document.getElementById(`combo-amt-${m}`);
      if (chk) chk.checked = false;
      if (amt) { amt.disabled = true; amt.value = ''; }
    });
    payments.forEach(p => {
      const chk = document.getElementById(`combo-chk-${p.payment_method}`);
      const amt = document.getElementById(`combo-amt-${p.payment_method}`);
      if (chk) {
        chk.checked = true;
        if (amt) { amt.disabled = false; amt.value = parseFloat(p.amount).toFixed(2); }
      }
    });
    syncComboAutoFill();
  }
}

// ---- Save bill ----
// The bill this save should write to: the one being edited, or — on the
// new-bill page after a first save — the bill that save created. Null only
// until the very first save, which is the one POST that creates a bill.
function saveTargetId() {
  return EDIT_MODE ? BILL_ID : savedBillId;
}

function saveButtonLabel() {
  return saveTargetId() ? 'Update Bill' : 'Save Bill';
}

// Error slots in top-to-bottom page order, so a blocked save can point at the
// first thing that needs fixing.
const ERROR_FIELD_IDS = ['salesperson-error', 'mobile-error', 'name-error',
                         'items-error', 'payment-error', 'roundoff-error', 'advance-error'];

// A failed validation used to just return: the button never moved and the
// reason sat in a small line elsewhere on the page, so the click looked like
// it did nothing. Say so next to the button and scroll to the cause.
function reportBlockedSave() {
  const firstEl = ERROR_FIELD_IDS
    .map(id => document.getElementById(id))
    .find(el => el && el.textContent.trim());
  if (!firstEl) return;
  const saveErr = document.getElementById('save-error');
  if (saveErr && !saveErr.textContent.trim()) {
    saveErr.textContent = 'Not saved — ' + firstEl.textContent.trim();
  }
  firstEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
}

async function saveBill() {
  const data = collectBillData();
  if (!validateBillData(data)) { reportBlockedSave(); return; }

  const targetId = saveTargetId();
  const saveBtn  = document.getElementById('btn-save');
  saveBtn.disabled    = true;
  saveBtn.textContent = targetId ? 'Updating…' : 'Saving…';
  document.getElementById('save-error').textContent      = '';
  document.getElementById('save-success').style.display = 'none';
  hidePostSaveWarning();

  try {
    const url    = targetId ? `/api/bills/${targetId}` : '/api/bills';
    const method = targetId ? 'PUT' : 'POST';

    const res    = await fetch(url, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify(data),
    });
    const result = await res.json();

    if (!res.ok) {
      document.getElementById('save-error').textContent = result.error || 'Failed to save bill.';
      saveBtn.disabled    = false;
      saveBtn.textContent = saveButtonLabel();
      return;
    }

    billSaved     = true;   // disable beforeunload guard
    postSaveDirty = false;  // everything on screen is now on the server
    loadSavedCustomer(data.customer_mobile);  // the save may have just created the customer

    const loyaltyUnlocked = !!(result.loyalty_unlocked && result.loyalty_unlocked.length);

    if (EDIT_MODE) {
      const successEl         = document.getElementById('save-success');
      successEl.style.display = 'inline';
      successEl.textContent   = 'Bill updated successfully!';
      saveBtn.textContent     = 'Updated';
      // Give the admin time to read the loyalty banner before redirecting
      setTimeout(() => { window.location.href = `/bills/${BILL_ID}`; }, loyaltyUnlocked ? 4000 : 1500);
    } else {
      const wasUpdate         = !!savedBillId;
      savedBillId             = result.id;
      const successEl         = document.getElementById('save-success');
      successEl.style.display = 'inline';
      successEl.textContent   = wasUpdate
        ? `Bill ${result.bill_number} updated successfully!`
        : `Bill ${result.bill_number} saved successfully!`;
      document.getElementById('btn-print').disabled = false;
      saveBtn.textContent = wasUpdate ? 'Updated' : 'Saved';
      // Rebuild share/WhatsApp/payment actions from the values just stored,
      // so they never carry the amounts of a superseded version.
      showPostSaveActions(result);
      armPostSaveEditing();
    }

    if (loyaltyUnlocked) showLoyaltyAlert(result.loyalty_unlocked);

  } catch (err) {
    document.getElementById('save-error').textContent = 'Network error: ' + err.message;
    saveBtn.disabled    = false;
    saveBtn.textContent = saveButtonLabel();
  }
}

// ---- Editing after a save (new-bill page) ----
// The form stays live once the bill is saved, so a later change used to sit
// on screen looking applied while the Save button was disabled — the edit was
// silently dropped on navigation. Now any such change re-arms the button as
// "Update Bill", and the leave-page guard comes back with it.
let postSaveWatchArmed = false;

function armPostSaveEditing() {
  if (EDIT_MODE || !savedBillId) return;
  if (!CAN_UPDATE_BILLS) { lockFormAfterSave(); return; }
  if (postSaveWatchArmed) return;
  postSaveWatchArmed = true;

  ['input', 'change'].forEach(evt => {
    document.addEventListener(evt, e => {
      // Modals (add company/cloth type, etc.) and the action bar manage
      // their own saving — typing there is not a bill edit.
      if (!e.target || !e.target.closest) return;
      if (e.target.closest('.modal-overlay, .bill-submit-bar')) return;
      markPostSaveDirty();
    }, true);
  });
}

function markPostSaveDirty() {
  if (EDIT_MODE || !savedBillId || postSaveDirty || !CAN_UPDATE_BILLS) return;
  postSaveDirty = true;

  const saveBtn = document.getElementById('btn-save');
  if (saveBtn) {
    saveBtn.disabled    = false;
    saveBtn.textContent = 'Update Bill';
  }
  const successEl = document.getElementById('save-success');
  if (successEl) successEl.style.display = 'none';
  showPostSaveWarning('Unsaved changes — press "Update Bill" to apply them to this bill.');
}

// Staff can create a bill but not update it, so leaving the form editable
// would only invite changes the server will reject. Freeze it instead.
function lockFormAfterSave() {
  document.querySelectorAll('.card, .bill-summary-box').forEach(section => {
    if (section.closest('.modal-overlay') || section.closest('.bill-submit-bar')) return;
    section.querySelectorAll('input, select, textarea, button').forEach(el => { el.disabled = true; });
  });
  showPostSaveWarning('Bill saved. Ask an admin to open Edit Bill if it needs changes.');
}

function showPostSaveWarning(text) {
  const el = document.getElementById('post-save-warning');
  if (!el) return;
  el.textContent   = text;
  el.style.display = '';
}

function hidePostSaveWarning() {
  const el = document.getElementById('post-save-warning');
  if (el) el.style.display = 'none';
}

// ---- Loyalty milestone alert ----
// TIER_LABEL / TIER_CSS come from common.js
function showLoyaltyAlert(tiers) {
  const successEl = document.getElementById('save-success');
  if (!successEl) return;

  const banner = document.createElement('div');
  banner.className = 'notice-box notice-box--warning';
  banner.style.cssText = 'margin-top:10px;position:relative;';

  const badges = tiers.map(t => `
    <span class="badge ${TIER_CSS[t] || 'badge-neutral'}" style="margin-right:6px;">
      ${TIER_LABEL[t] || t} — Give the ${TIER_LABEL[t] || t} Gift now!
    </span>
  `).join('');

  banner.innerHTML = `
    <button type="button" aria-label="Dismiss"
            style="position:absolute;top:6px;right:8px;background:none;border:none;
                   cursor:pointer;font-size:14px;color:var(--warning-fg);"
            onclick="this.parentElement.remove()">&#10005;</button>
    <div style="font-weight:700;color:var(--warning-fg);margin-bottom:6px;">Loyalty Milestone Reached!</div>
    <div style="margin-bottom:8px;">${badges}</div>
    <a href="/loyalty" style="font-size:13px;color:var(--warning-fg);font-weight:600;">View all pending gifts &#8594;</a>
  `;

  successEl.insertAdjacentElement('afterend', banner);
}

// ---- Print / PDF ----
function doPrint() {
  if (savedBillId) window.location.href = `/bills/${savedBillId}`;
}

// ---- Page init ----
document.addEventListener('DOMContentLoaded', async () => {
  if (EDIT_MODE) {
    await Promise.all([loadClothTypes(), loadSalespersons()]);
    await prefillEditForm();
  } else {
    document.getElementById('bill-date').value = todayISO();
    await Promise.all([loadNextBillNumber(), loadClothTypes(), loadSalespersons(), refreshDateFromServer('bill-date')]);
    addItemRow();
  }
  setupMobileSearch();
  setupNameSearch();
  setupSavedNameHint();
  setupPaymentTabs();
  window.addEventListener('resize', debounce(handleResponsiveItemsLayout, 150));
  lastIsMobile = isMobile();
});
