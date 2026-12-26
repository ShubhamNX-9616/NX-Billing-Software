import re
from collections import defaultdict
from flask import Blueprint, current_app, jsonify, request, session
from db import get_db, generate_bill_number, IST_NOW
from db import current_fy
from services.auth import api_admin_required, api_staff_or_admin_required
from services.errors import server_error
from services.paging import page_args, page_sql, paged_json
from db.connection import begin_write
from utils import normalize_mobile, valid_iso_date, money_float
from services.billing import (
    validate_and_calculate_items,
    calculate_bill_totals,
    validate_payments,
    parse_advance,
    derive_payment_mode,
    find_or_create_customer,
    remove_customer_if_unused,
    sync_bill_payments,
    normalize_and_validate_mobile,
    apply_payment,
    compute_bill_display_fields,
)
from services.inventory import deduct_stock, restore_stock, apply_inventory_diff
from services.loyalty import check_and_unlock_gifts

bills_bp = Blueprint("bills", __name__)

VALID_PAYMENT_MODES = {"Cash", "Card", "UPI", "Combination"}


def _run_loyalty_check(db, customer_id, bill_id):
    """Unlock any newly earned loyalty gifts in a follow-up transaction.
    Runs after the bill itself is committed: a loyalty failure must never
    fail the bill, but it is rolled back and logged. Returns the list of
    newly unlocked tier names (empty on failure)."""
    try:
        unlocked = check_and_unlock_gifts(db, customer_id, bill_id)
        db.commit()
        return unlocked
    except Exception:
        db.rollback()
        current_app.logger.exception(
            "Loyalty gift check failed for bill %s (customer %s)", bill_id, customer_id
        )
        return []


# ---------------------------------------------------------------------------
# GET /api/bills
# ---------------------------------------------------------------------------
@bills_bp.route("/bills/next-number", methods=["GET"])
@api_staff_or_admin_required
def get_next_bill_number():
    try:
        db  = get_db()
        fy  = current_fy()
        row = db.execute("SELECT next_val, fy FROM bill_number_seq WHERE id = 1").fetchone()
        if row["fy"] != fy:
            next_val = 1
        else:
            next_val = row["next_val"] + 1
        return jsonify({"next_number": f"SHN-{next_val:04d}/{fy}"})
    except Exception as e:
        return server_error(e)


# The new-bill form defaults its date field from the operator's own PC clock
# (see istToday() in common.js) so it works with no network round trip. That
# clock can be wrong — a dead CMOS battery is a classic cause, freezing the
# date at whatever it read last time the machine was powered off — and it's
# always the first bill of the day that shows it, since a later save on the
# same page carries the date forward correctly. This endpoint hands back the
# server's own IST calendar day so the client can self-correct against it.
@bills_bp.route("/server-date", methods=["GET"])
@api_staff_or_admin_required
def get_server_date():
    from datetime import datetime, timezone, timedelta
    today = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d")
    return jsonify({"date": today})


@bills_bp.route("/bills", methods=["GET"])
@api_admin_required
def get_bills():
    try:
        search = request.args.get("search", "").strip()
        # Optional ?limit=/?offset=: the dashboard only wants the latest few bills
        # and the history page loads a page at a time (see services/paging.py).
        limit, offset = page_args()
        limit_sql = page_sql(limit, offset)
        db = get_db()
        if search:
            like = f"%{search}%"
            total = db.execute(
                "SELECT COUNT(*) FROM bills WHERE bill_number LIKE ? "
                "OR customer_name_snapshot LIKE ? OR customer_mobile_snapshot LIKE ?",
                (like, like, like),
            ).fetchone()[0]
            rows = db.execute(
                """
                SELECT b.id, b.bill_number, b.customer_id, b.customer_name_snapshot,
                       b.customer_mobile_snapshot, b.bill_date,
                       b.subtotal, b.total_discount, b.final_total, b.total_savings,
                       b.payment_mode_type, b.salesperson_name, b.advance_paid, b.remaining,
                       b.status, b.created_at,
                       COUNT(bi.id) AS item_count
                FROM bills b
                LEFT JOIN bill_items bi ON bi.bill_id = b.id
                WHERE b.bill_number LIKE ?
                   OR b.customer_name_snapshot LIKE ?
                   OR b.customer_mobile_snapshot LIKE ?
                GROUP BY b.id
                ORDER BY b.created_at DESC, b.id DESC
                """ + limit_sql,
                (like, like, like),
            ).fetchall()
        else:
            total = db.execute("SELECT COUNT(*) FROM bills").fetchone()[0]
            rows = db.execute(
                """
                SELECT b.id, b.bill_number, b.customer_id, b.customer_name_snapshot,
                       b.customer_mobile_snapshot, b.bill_date,
                       b.subtotal, b.total_discount, b.final_total, b.total_savings,
                       b.payment_mode_type, b.salesperson_name, b.advance_paid, b.remaining,
                       b.status, b.created_at,
                       COUNT(bi.id) AS item_count
                FROM bills b
                LEFT JOIN bill_items bi ON bi.bill_id = b.id
                GROUP BY b.id
                ORDER BY b.created_at DESC, b.id DESC
                """ + limit_sql
            ).fetchall()
        return paged_json(rows, total)
    except Exception as e:
        return server_error(e)


# ---------------------------------------------------------------------------
# GET /api/bills/search
# ---------------------------------------------------------------------------
@bills_bp.route("/bills/search", methods=["GET"])
@api_admin_required
def search_bills():
    try:
        bill_number = request.args.get("billNumber", "").strip()
        mobile = request.args.get("mobile", "").strip()
        name = request.args.get("name", "").strip()
        date_from = request.args.get("dateFrom", "").strip()
        date_to = request.args.get("dateTo", "").strip()
        payment_status = request.args.get("paymentStatus", "").strip().lower()
        payment_mode = request.args.get("paymentMode", "").strip()

        db = get_db()
        conditions = []
        params = []

        if bill_number:
            conditions.append("bill_number LIKE ?")
            params.append(f"%{bill_number}%")
        if mobile:
            norm = normalize_mobile(mobile)
            conditions.append("customer_mobile_snapshot LIKE ?")
            params.append(f"%{norm}%")
        if name:
            conditions.append("customer_name_snapshot LIKE ?")
            params.append(f"%{name}%")
        if date_from:
            conditions.append("bill_date >= ?")
            params.append(date_from)
        if date_to:
            conditions.append("bill_date <= ?")
            params.append(date_to)
        if payment_status == "paid":
            conditions.append("remaining <= 0")
        elif payment_status == "due":
            conditions.append("remaining > 0")
        if payment_mode:
            conditions.append("payment_mode_type = ?")
            params.append(payment_mode)

        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        limit, offset = page_args()
        total = db.execute(f"SELECT COUNT(*) FROM bills {where}", params).fetchone()[0]
        rows = db.execute(
            f"""
            SELECT b.id, b.bill_number, b.customer_name_snapshot,
                   b.customer_mobile_snapshot, b.bill_date,
                   b.subtotal, b.total_discount, b.final_total, b.total_savings,
                   b.payment_mode_type, b.salesperson_name, b.advance_paid, b.remaining,
                   b.status, b.created_at,
                   COUNT(bi.id) AS item_count
            FROM bills b
            LEFT JOIN bill_items bi ON bi.bill_id = b.id
            {where}
            GROUP BY b.id
            ORDER BY b.created_at DESC, b.id DESC
            """ + page_sql(limit, offset),
            params,
        ).fetchall()
        return paged_json(rows, total)
    except Exception as e:
        return server_error(e)


# ---------------------------------------------------------------------------
# GET /api/bills/<id>
# ---------------------------------------------------------------------------
@bills_bp.route("/bills/<int:bill_id>", methods=["GET"])
@api_admin_required
def get_bill(bill_id):
    try:
        db = get_db()
        bill = db.execute(
            "SELECT * FROM bills WHERE id = ?", (bill_id,)
        ).fetchone()
        if not bill:
            return jsonify({"error": "Bill not found"}), 404

        items = db.execute(
            """
            SELECT bi.cloth_type, bi.company_name, bi.quality_number,
                   bi.quantity, bi.unit_label, bi.mrp, bi.rate_after_disc,
                   bi.discount_percent, bi.discount_amount, bi.line_total, bi.final_amount,
                   bi.inventory_item_id, ii.item_code
            FROM bill_items bi
            LEFT JOIN inventory_items ii ON ii.id = bi.inventory_item_id
            WHERE bi.bill_id = ?
            ORDER BY bi.id
            """,
            (bill_id,),
        ).fetchall()
        payments = db.execute(
            "SELECT payment_method, amount, paid_at FROM bill_payments WHERE bill_id = ? ORDER BY id",
            (bill_id,),
        ).fetchall()

        gross_final_total, round_off = compute_bill_display_fields(bill, items)

        result = dict(bill)
        result["gross_final_total"] = gross_final_total
        result["round_off"] = round_off
        result["items"] = [dict(i) for i in items]
        result["payments"] = [dict(p) for p in payments]
        return jsonify(result)
    except Exception as e:
        return server_error(e)


# ---------------------------------------------------------------------------
# POST /api/bills
# ---------------------------------------------------------------------------
@bills_bp.route("/bills", methods=["POST"])
@api_staff_or_admin_required
def create_bill():
    db = None
    try:
        body = request.get_json(force=True, silent=True) or {}

        customer_name     = (body.get("customer_name")     or "").strip()
        customer_mobile   = (body.get("customer_mobile")   or "").strip()
        bill_date         = (body.get("bill_date")         or "").strip()
        payment_mode_type = (body.get("payment_mode_type") or "").strip()
        salesperson_name  = (body.get("salesperson_name")  or "").strip()
        notes             = (body.get("notes") or "").strip()[:500]
        items             = body.get("items",    [])
        payments          = body.get("payments", [])

        errors = []
        if not customer_name:    errors.append("customer_name is required")
        if not customer_mobile:  errors.append("customer_mobile is required")
        if not bill_date:        errors.append("bill_date is required")
        elif not valid_iso_date(bill_date):
            errors.append("bill_date must be a real date (YYYY-MM-DD)")
        if not salesperson_name: errors.append("salesperson_name is required")
        if payment_mode_type and payment_mode_type not in VALID_PAYMENT_MODES:
            errors.append(f"payment_mode_type must be one of {sorted(VALID_PAYMENT_MODES)}")
        if errors:
            return jsonify({"error": "; ".join(errors)}), 400

        try:
            norm_mobile = normalize_and_validate_mobile(customer_mobile)
        except ValueError as e:
            return jsonify({"error": str(e)}), 400

        db = get_db()
        begin_write(db)

        salesperson = db.execute(
            "SELECT name FROM salespersons WHERE lower(name) = lower(?)", (salesperson_name,)
        ).fetchone()
        if not salesperson:
            return jsonify({"error": "Invalid sales person"}), 400
        salesperson_name = salesperson["name"]

        calculated_items          = validate_and_calculate_items(db, items)
        totals                    = calculate_bill_totals(calculated_items, body.get("round_off"))
        advance_paid, remaining   = parse_advance(body.get("advance_paid"), totals["final_total"])
        validate_payments(payments, advance_paid)
        customer_id               = find_or_create_customer(db, customer_name, norm_mobile)
        bill_number               = generate_bill_number(db)
        stored_payment_mode       = derive_payment_mode(payments, advance_paid, payment_mode_type)

        # Attach inventory_item_id from raw request to calculated items
        for raw, calc in zip(items, calculated_items):
            inv_id = raw.get("inventory_item_id")
            calc["inventory_item_id"] = int(inv_id) if inv_id else None

        bill_cursor = db.execute(
            f"""
            INSERT INTO bills (
                bill_number, customer_id,
                customer_name_snapshot, customer_mobile_snapshot,
                bill_date, subtotal, total_discount, final_total,
                total_savings, advance_paid, remaining, salesperson_name, payment_mode_type,
                round_off, notes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, {IST_NOW})
            """,
            (
                bill_number, customer_id,
                customer_name, norm_mobile, bill_date,
                totals["subtotal"], totals["total_discount"], totals["final_total"],
                totals["total_savings"], advance_paid, remaining,
                salesperson_name, stored_payment_mode,
                totals["round_off"], notes,
            ),
        )
        bill_id = bill_cursor.lastrowid

        db.executemany(
            """
            INSERT INTO bill_items (
                bill_id, cloth_type, company_name, quality_number,
                quantity, unit_label, mrp, line_total,
                discount_percent, discount_amount, rate_after_disc, final_amount,
                inventory_item_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    bill_id,
                    i["cloth_type"], i["company_name"], i["quality_number"],
                    i["quantity"], i["unit_label"], i["mrp"], i["line_total"],
                    i["discount_percent"], i["discount_amount"], i["rate_after_disc"], i["final_amount"],
                    i["inventory_item_id"],
                )
                for i in calculated_items
            ],
        )
        if payments:
            db.executemany(
                "INSERT INTO bill_payments (bill_id, payment_method, amount) VALUES (?, ?, ?)",
                [(bill_id, p["payment_method"], money_float(p["amount"], "Payment amount")) for p in payments],
            )

        # Deduct inventory stock for linked items (soft warn — never blocks)
        username = session.get("username")
        for i in calculated_items:
            if i["inventory_item_id"]:
                deduct_stock(db, i["inventory_item_id"], i["quantity"], bill_id, username)

        db.commit()

        loyalty_unlocked = _run_loyalty_check(db, customer_id, bill_id)

        return jsonify({
            "id":                       bill_id,
            "bill_number":              bill_number,
            "customer_id":              customer_id,
            "customer_name":            customer_name,
            "customer_mobile":          norm_mobile,
            "customer_name_snapshot":   customer_name,
            "customer_mobile_snapshot": norm_mobile,
            "bill_date":                bill_date,
            "subtotal":                 totals["subtotal"],
            "total_discount":           totals["total_discount"],
            "gross_final_total":        totals["gross_final_total"],
            "final_total":              totals["final_total"],
            "round_off":                totals["round_off"],
            "total_savings":            totals["total_savings"],
            "advance_paid":             advance_paid,
            "remaining":                remaining,
            "salesperson_name":         salesperson_name,
            "notes":                    notes,
            "payment_mode_type":        stored_payment_mode,
            "share_link":               f"/bill/share/{bill_number}",
            "loyalty_unlocked":         loyalty_unlocked,
        }), 201

    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        if db:
            try:
                db.rollback()
            except Exception:
                pass
        return server_error(e)


# ---------------------------------------------------------------------------
# PUT /api/bills/<id>
# ---------------------------------------------------------------------------
@bills_bp.route("/bills/<int:bill_id>", methods=["PUT"])
@api_admin_required
def update_bill(bill_id):
    db = None
    try:
        body = request.get_json(force=True, silent=True) or {}

        customer_name     = (body.get("customer_name")     or "").strip()
        customer_mobile   = (body.get("customer_mobile")   or "").strip()
        bill_date         = (body.get("bill_date")         or "").strip()
        payment_mode_type = (body.get("payment_mode_type") or "").strip()
        salesperson_name  = (body.get("salesperson_name")  or "").strip()
        notes             = (body.get("notes") or "").strip()[:500]
        items             = body.get("items",    [])
        payments          = body.get("payments", [])

        errors = []
        if not customer_name:    errors.append("customer_name is required")
        if not customer_mobile:  errors.append("customer_mobile is required")
        if not bill_date:        errors.append("bill_date is required")
        elif not valid_iso_date(bill_date):
            errors.append("bill_date must be a real date (YYYY-MM-DD)")
        if not salesperson_name: errors.append("salesperson_name is required")
        if payment_mode_type and payment_mode_type not in VALID_PAYMENT_MODES:
            errors.append(f"payment_mode_type must be one of {sorted(VALID_PAYMENT_MODES)}")
        if errors:
            return jsonify({"error": "; ".join(errors)}), 400

        try:
            norm_mobile = normalize_and_validate_mobile(customer_mobile)
        except ValueError as e:
            return jsonify({"error": str(e)}), 400

        db = get_db()
        begin_write(db)

        salesperson = db.execute(
            "SELECT name FROM salespersons WHERE lower(name) = lower(?)", (salesperson_name,)
        ).fetchone()
        if not salesperson:
            return jsonify({"error": "Invalid sales person"}), 400
        salesperson_name = salesperson["name"]

        existing_bill = db.execute("SELECT * FROM bills WHERE id = ?", (bill_id,)).fetchone()
        if not existing_bill:
            return jsonify({"error": "Bill not found"}), 404

        calculated_items        = validate_and_calculate_items(db, items)
        totals                  = calculate_bill_totals(calculated_items, body.get("round_off"))
        advance_paid, remaining = parse_advance(body.get("advance_paid"), totals["final_total"])
        validate_payments(payments, advance_paid)
        customer_id             = find_or_create_customer(db, customer_name, norm_mobile)
        stored_payment_mode     = derive_payment_mode(payments, advance_paid, payment_mode_type or existing_bill["payment_mode_type"])

        # Attach inventory_item_id from raw request to calculated items
        for raw, calc in zip(items, calculated_items):
            inv_id = raw.get("inventory_item_id")
            calc["inventory_item_id"] = int(inv_id) if inv_id else None

        # Build net inventory diff — only record what actually changed
        username = session.get("username")
        old_items = db.execute(
            "SELECT inventory_item_id, quantity FROM bill_items WHERE bill_id = ? AND inventory_item_id IS NOT NULL",
            (bill_id,),
        ).fetchall()

        old_qty_map = defaultdict(float)
        for old in old_items:
            old_qty_map[old["inventory_item_id"]] += float(old["quantity"])

        new_qty_map = defaultdict(float)
        for new_item in calculated_items:
            if new_item["inventory_item_id"]:
                new_qty_map[new_item["inventory_item_id"]] += float(new_item["quantity"])

        db.execute("DELETE FROM bill_items    WHERE bill_id = ?", (bill_id,))

        db.execute(f"""
            UPDATE bills SET
                customer_id              = ?,
                customer_name_snapshot   = ?,
                customer_mobile_snapshot = ?,
                bill_date                = ?,
                subtotal                 = ?,
                total_discount           = ?,
                final_total              = ?,
                total_savings            = ?,
                advance_paid             = ?,
                remaining                = ?,
                salesperson_name         = ?,
                payment_mode_type        = ?,
                round_off                = ?,
                notes                    = ?,
                updated_at               = {IST_NOW}
            WHERE id = ?
        """, (
            customer_id, customer_name, norm_mobile, bill_date,
            totals["subtotal"], totals["total_discount"], totals["final_total"],
            totals["total_savings"], advance_paid, remaining,
                salesperson_name, stored_payment_mode,
                totals["round_off"], notes,
                bill_id,
            ))

        db.executemany(
            """
            INSERT INTO bill_items (
                bill_id, cloth_type, company_name, quality_number,
                quantity, unit_label, mrp, line_total,
                discount_percent, discount_amount, rate_after_disc, final_amount,
                inventory_item_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    bill_id,
                    i["cloth_type"], i["company_name"], i["quality_number"],
                    i["quantity"], i["unit_label"], i["mrp"], i["line_total"],
                    i["discount_percent"], i["discount_amount"], i["rate_after_disc"], i["final_amount"],
                    i["inventory_item_id"],
                )
                for i in calculated_items
            ],
        )
        # Reconcile rather than delete + re-insert, so payments received on
        # different days keep their own dates through an edit.
        sync_bill_payments(db, "bill_payments", bill_id, payments)

        # Apply only the net change per inventory item. A cancelled bill has already
        # handed its stock back, so editing it must not move stock again: doing so
        # inflated (or drained) inventory by the size of every edit. Restoring the
        # bill later deducts whatever quantities it holds at that point.
        if existing_bill["status"] != "cancelled":
            apply_inventory_diff(db, old_qty_map, new_qty_map, bill_id, username)

        # The edit may have moved this bill off a customer (corrected a mistyped
        # mobile). Drop that customer if it is now empty so it doesn't linger.
        if existing_bill["customer_id"] != customer_id:
            remove_customer_if_unused(db, existing_bill["customer_id"])

        db.commit()

        loyalty_unlocked = _run_loyalty_check(db, customer_id, bill_id)

        return jsonify({
            "id":                       bill_id,
            "bill_number":              existing_bill["bill_number"],
            "customer_id":              customer_id,
            # Same shape as the create response: the new-bill screen rebuilds
            # its WhatsApp / share-link actions from whichever one it got.
            "customer_name":            customer_name,
            "customer_mobile":          norm_mobile,
            "share_link":               f"/bill/share/{existing_bill['bill_number']}",
            "customer_name_snapshot":   customer_name,
            "customer_mobile_snapshot": norm_mobile,
            "bill_date":                bill_date,
            "subtotal":                 totals["subtotal"],
            "total_discount":           totals["total_discount"],
            "gross_final_total":        totals["gross_final_total"],
            "final_total":              totals["final_total"],
            "round_off":                totals["round_off"],
            "total_savings":            totals["total_savings"],
            "advance_paid":             advance_paid,
            "remaining":                remaining,
            "salesperson_name":         salesperson_name,
            "notes":                    notes,
            "payment_mode_type":        stored_payment_mode,
            "loyalty_unlocked":         loyalty_unlocked,
        }), 200

    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        if db:
            try:
                db.rollback()
            except Exception:
                pass
        return server_error(e)


def _renumber_bills_after_delete(db, deleted_num, bill_fy):
    """Shift bill numbers down by 1 for all bills in the same FY above the deleted sequence number."""
    if bill_fy:
        higher = db.execute(
            """
            SELECT id, bill_number FROM bills
            WHERE bill_number LIKE ?
              AND CAST(SUBSTR(bill_number, 5) AS INTEGER) > ?
            ORDER BY CAST(SUBSTR(bill_number, 5) AS INTEGER) ASC
            """,
            (f"SHN-%/{bill_fy}", deleted_num),
        ).fetchall()
        for b in higher:
            m = re.match(r'^SHN-(\d+)/(.+)$', b["bill_number"])
            if m:
                db.execute(
                    "UPDATE bills SET bill_number = ? WHERE id = ?",
                    (f"SHN-{int(m.group(1)) - 1:04d}/{m.group(2)}", b["id"]),
                )
    else:
        # Legacy bills without a FY suffix
        higher = db.execute(
            """
            SELECT id, bill_number FROM bills
            WHERE bill_number NOT LIKE '%/%'
              AND CAST(SUBSTR(bill_number, 5) AS INTEGER) > ?
            ORDER BY CAST(SUBSTR(bill_number, 5) AS INTEGER) ASC
            """,
            (deleted_num,),
        ).fetchall()
        for b in higher:
            m = re.match(r'^SHN-(\d+)$', b["bill_number"])
            if m:
                db.execute(
                    "UPDATE bills SET bill_number = ? WHERE id = ?",
                    (f"SHN-{int(m.group(1)) - 1:04d}", b["id"]),
                )


# ---------------------------------------------------------------------------
# DELETE /api/bills/<id>  — hard delete + renumber higher bills
# ---------------------------------------------------------------------------
@bills_bp.route("/bills/<int:bill_id>", methods=["DELETE"])
@api_admin_required
def delete_bill(bill_id):
    try:
        db = get_db()
        begin_write(db)

        bill = db.execute(
            "SELECT bill_number, status FROM bills WHERE id = ?", (bill_id,)
        ).fetchone()
        if not bill:
            return jsonify({"error": "Bill not found"}), 404

        # Supports "SHN-0003/26-27" (new format) and "SHN-0003" (legacy)
        m = re.match(r'^SHN-(\d+)(?:/(.+))?$', bill["bill_number"])
        if not m:
            return jsonify({"error": "Unexpected bill_number format"}), 500
        deleted_num = int(m.group(1))
        bill_fy     = m.group(2)

        # A cancelled bill already gave its stock back; returning it again here
        # would add the same cloth to inventory twice.
        if bill["status"] != "cancelled":
            inv_items = db.execute(
                "SELECT inventory_item_id, quantity FROM bill_items WHERE bill_id = ? AND inventory_item_id IS NOT NULL",
                (bill_id,),
            ).fetchall()
            for inv in inv_items:
                restore_stock(db, inv["inventory_item_id"], inv["quantity"], bill_id, session.get("username"))

        # A loyalty gift remembers which bill unlocked it (foreign key). Deleting
        # that bill used to fail with "FOREIGN KEY constraint failed". The gift
        # itself must stay - it may already have been handed to the customer - so
        # only the link to the deleted bill is cleared.
        db.execute("UPDATE loyalty_gifts SET bill_id = NULL WHERE bill_id = ?", (bill_id,))

        db.execute("DELETE FROM bill_items    WHERE bill_id = ?", (bill_id,))
        db.execute("DELETE FROM bill_payments WHERE bill_id = ?", (bill_id,))
        db.execute("DELETE FROM bills         WHERE id = ?",      (bill_id,))

        _renumber_bills_after_delete(db, deleted_num, bill_fy)

        fy = current_fy()
        db.execute(
            "UPDATE bill_number_seq SET next_val = "
            "(SELECT COALESCE(MAX(CAST(SUBSTR(bill_number, 5) AS INTEGER)), 0) "
            "FROM bills WHERE bill_number LIKE ?) "
            "WHERE id = 1",
            (f"SHN-%/{fy}",),
        )

        db.commit()

        return jsonify({
            "success": True,
            "message": "Bill deleted and remaining bills renumbered",
        }), 200

    except Exception as e:
        try:
            db.rollback()
        except Exception:
            pass
        return server_error(e)


# ---------------------------------------------------------------------------
# PUT /api/bills/<id>/cancel  — mark cancelled, restore inventory
# ---------------------------------------------------------------------------
@bills_bp.route("/bills/<int:bill_id>/cancel", methods=["PUT"])
@api_admin_required
def cancel_bill(bill_id):
    try:
        db = get_db()
        begin_write(db)
        bill = db.execute("SELECT id, status FROM bills WHERE id = ?", (bill_id,)).fetchone()
        if not bill:
            return jsonify({"error": "Bill not found"}), 404
        if bill["status"] == "cancelled":
            return jsonify({"error": "Bill is already cancelled"}), 400

        inv_items = db.execute(
            "SELECT inventory_item_id, quantity FROM bill_items "
            "WHERE bill_id = ? AND inventory_item_id IS NOT NULL",
            (bill_id,),
        ).fetchall()
        for inv in inv_items:
            restore_stock(db, inv["inventory_item_id"], inv["quantity"], bill_id, session.get("username"))

        db.execute(
            f"UPDATE bills SET status = 'cancelled', updated_at = {IST_NOW} WHERE id = ?",
            (bill_id,),
        )
        db.commit()
        return jsonify({"success": True}), 200
    except Exception as e:
        try:
            db.rollback()
        except Exception:
            pass
        return server_error(e)


# ---------------------------------------------------------------------------
# PUT /api/bills/<id>/restore  — reactivate a cancelled bill, re-deduct inventory
# ---------------------------------------------------------------------------
@bills_bp.route("/bills/<int:bill_id>/restore", methods=["PUT"])
@api_admin_required
def restore_bill(bill_id):
    try:
        db = get_db()
        begin_write(db)
        bill = db.execute("SELECT id, status FROM bills WHERE id = ?", (bill_id,)).fetchone()
        if not bill:
            return jsonify({"error": "Bill not found"}), 404
        if bill["status"] != "cancelled":
            return jsonify({"error": "Bill is not cancelled"}), 400

        inv_items = db.execute(
            "SELECT inventory_item_id, quantity FROM bill_items "
            "WHERE bill_id = ? AND inventory_item_id IS NOT NULL",
            (bill_id,),
        ).fetchall()
        for inv in inv_items:
            deduct_stock(db, inv["inventory_item_id"], inv["quantity"], bill_id, session.get("username"))

        db.execute(
            f"UPDATE bills SET status = 'active', updated_at = {IST_NOW} WHERE id = ?",
            (bill_id,),
        )
        db.commit()
        return jsonify({"success": True}), 200
    except Exception as e:
        try:
            db.rollback()
        except Exception:
            pass
        return server_error(e)


# ---------------------------------------------------------------------------
# POST /api/bills/<id>/record-payment  — record a balance payment
# ---------------------------------------------------------------------------
@bills_bp.route("/bills/<int:bill_id>/record-payment", methods=["POST"])
@api_staff_or_admin_required
def record_payment(bill_id):
    try:
        db   = get_db()
        begin_write(db)
        bill = db.execute(
            "SELECT id, status, remaining, advance_paid FROM bills WHERE id = ?",
            (bill_id,),
        ).fetchone()
        if not bill:
            return jsonify({"error": "Bill not found"}), 404
        if bill["status"] == "cancelled":
            return jsonify({"error": "Cannot record payment on a cancelled bill"}), 400

        if float(bill["remaining"] or 0) <= 0:
            return jsonify({"error": "No balance due on this bill"}), 400

        body           = request.get_json(force=True)
        payment_method = (body.get("payment_method") or "").strip()
        if payment_method not in {"Cash", "Card", "UPI"}:
            return jsonify({"error": "payment_method must be Cash, Card, or UPI"}), 400

        paid_date = (body.get("paid_date") or "").strip()
        if paid_date and not valid_iso_date(paid_date):
            return jsonify({"error": "paid_date must be a real date (YYYY-MM-DD)"}), 400
        if not paid_date:
            from datetime import datetime, timezone, timedelta
            paid_date = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d")

        try:
            remaining, amount, new_advance, new_remaining = apply_payment(
                bill["remaining"], bill["advance_paid"], body.get("amount")
            )
        except ValueError as e:
            return jsonify({"error": str(e)}), 400

        db.execute(
            "INSERT INTO bill_payments (bill_id, payment_method, amount, paid_at) VALUES (?, ?, ?, ?)",
            (bill_id, payment_method, amount, paid_date),
        )
        stored = db.execute(
            "SELECT payment_method, amount FROM bill_payments WHERE bill_id = ? ORDER BY id",
            (bill_id,),
        ).fetchall()
        new_mode = derive_payment_mode(stored, new_advance)
        db.execute(
            f"""UPDATE bills
               SET advance_paid = ?, remaining = ?, payment_mode_type = ?,
                   updated_at = {IST_NOW}
               WHERE id = ?""",
            (new_advance, new_remaining, new_mode, bill_id),
        )
        db.commit()
        return jsonify({"success": True, "advance_paid": new_advance, "remaining": new_remaining,
                        "payment_mode_type": new_mode}), 200
    except Exception as e:
        try:
            db.rollback()
        except Exception:
            pass
        return server_error(e)
