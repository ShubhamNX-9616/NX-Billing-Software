import re
from flask import Blueprint, jsonify, request, session
from db import get_db, generate_inst_bill_number, current_fy, IST_NOW
from services.auth import api_login_required, api_admin_required
from services.errors import server_error
from db.connection import begin_write
from services.paging import page_args, page_sql, paged_json
from services.inventory import apply_inventory_diff, find_item_by_code
from utils import money_float, r2, valid_iso_date
from services.billing import (
    calculate_inst_items, parse_inst_advance, parse_inst_advance_percent,
    parse_inst_round_off, apply_payment, validate_inst_payments,
    sync_bill_payments,
)

inst_bills_bp = Blueprint("institution_bills", __name__)

VALID_INST_PAYMENT_MODES = {"Cash", "Card", "UPI", "Cheque", "NEFT", "Combination"}


def _link_inventory(db, items, known=None):
    """Set each item's inventory_item_id from its typed code (None if no code or
    no match). `known` maps codes already on the bill to their stock row, so an
    edit keeps the link even if the code was since changed in Inventory."""
    known = known or {}
    for item in items:
        code = item["item_code"]
        inv_id = known.get(code.upper())
        if code and not inv_id:
            found = find_item_by_code(db, code)
            inv_id = found["id"] if found else None
        item["inventory_item_id"] = inv_id


def _stock_used(items):
    """{inventory_item_id: quantity} taken from stock: quantity per piece x pieces."""
    used = {}
    for item in items:
        inv_id = item["inventory_item_id"]
        qty = r2(item["quantity_per_pc"] * item["no_of_pcs"])
        if inv_id and qty > 0:
            used[inv_id] = r2(used.get(inv_id, 0) + qty)
    return used


def _bill_items(db, bill_id):
    return db.execute(
        "SELECT item_code, quantity_per_pc, no_of_pcs, inventory_item_id "
        "FROM institution_bill_items WHERE bill_id = ?",
        (bill_id,),
    ).fetchall()


def _move_stock(db, bill_id, old_used, new_used):
    apply_inventory_diff(
        db, old_used, new_used, bill_id, session.get("username"), "institution_bill"
    )


@inst_bills_bp.route("/institution-bills", methods=["POST"])
@api_admin_required
def create_institution_bill():
    body = request.get_json(force=True) or {}

    company_name          = (body.get("company_name")          or "").strip()
    company_address       = (body.get("company_address")       or "").strip()
    company_gst_number    = (body.get("company_gst_number")    or "").strip()
    contact_person_name   = (body.get("contact_person_name")   or "").strip()
    contact_person_mobile = (body.get("contact_person_mobile") or "").strip()
    bill_date             = (body.get("bill_date")             or "").strip()
    payment_mode_type     = (body.get("payment_mode_type")     or "").strip()
    items                 = body.get("items", [])
    payments              = body.get("payments", [])
    errors = []
    if not company_name:    errors.append("company_name is required")
    if not bill_date:       errors.append("bill_date is required")
    elif not valid_iso_date(bill_date):
        errors.append("bill_date must be a real date (YYYY-MM-DD)")
    if not items:           errors.append("At least one item is required")
    if payment_mode_type and payment_mode_type not in VALID_INST_PAYMENT_MODES:
        errors.append("Invalid payment_mode_type")
    if errors:
        return jsonify({"error": "; ".join(errors)}), 400

    try:
        validate_inst_payments(payments)
        calc_items, subtotal = calculate_inst_items(items)
        round_off, final_total = parse_inst_round_off(body.get("round_off"), subtotal)
        advance_paid, remaining = parse_inst_advance(body.get("advance_paid"), final_total)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    advance_percent = parse_inst_advance_percent(body.get("advance_percent"))
    stored_mode = payment_mode_type or "Pending"

    db = None
    try:
        db = get_db()
        begin_write(db)
        bill_number = generate_inst_bill_number(db)

        cursor = db.execute(
            f"""
            INSERT INTO institution_bills (
                bill_number, company_name, company_address, company_gst_number, contact_person_name, contact_person_mobile,
                bill_date, subtotal, round_off, final_total, advance_paid, remaining, advance_percent,
                payment_mode_type, stock_tracked, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, {IST_NOW})
            """,
            (bill_number, company_name, company_address, company_gst_number, contact_person_name, contact_person_mobile,
             bill_date, subtotal, round_off, final_total, advance_paid, remaining, advance_percent,
             stored_mode),
        )
        bill_id = cursor.lastrowid

        _link_inventory(db, calc_items)
        db.executemany(
            """
            INSERT INTO institution_bill_items
                (bill_id, cloth_type, company_name, quality_number, item_code,
                 quantity_per_pc, rate_per_m, no_of_pcs, stitching_per_unit, total,
                 inventory_item_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [(bill_id, i["cloth_type"], i["company_name"], i["quality_number"], i["item_code"],
              i["quantity_per_pc"], i["rate_per_m"], i["no_of_pcs"], i["stitching_per_unit"], i["total"],
              i["inventory_item_id"])
             for i in calc_items],
        )
        # Like regular bills: a shortfall never blocks the sale.
        _move_stock(db, bill_id, {}, _stock_used(calc_items))

        if payments:
            db.executemany(
                "INSERT INTO institution_bill_payments (bill_id, payment_method, amount) VALUES (?, ?, ?)",
                [(bill_id, p["payment_method"], money_float(p["amount"], "Payment amount")) for p in payments],
            )

        db.commit()

        return jsonify({
            "id":                    bill_id,
            "bill_number":           bill_number,
            "company_name":          company_name,
            "contact_person_name":   contact_person_name,
            "contact_person_mobile": contact_person_mobile,
            "bill_date":             bill_date,
            "subtotal":              subtotal,
            "round_off":             round_off,
            "final_total":           final_total,
            "advance_paid":          advance_paid,
            "remaining":             remaining,
            "advance_percent":       advance_percent,
            "payment_mode_type":     stored_mode,
            "items":                 calc_items,
            "payments":              [{"payment_method": p["payment_method"], "amount": money_float(p["amount"], "Payment amount")} for p in payments],
        }), 201

    except Exception as e:
        if db:
            try:
                db.rollback()
            except Exception:
                pass
        return server_error(e)


@inst_bills_bp.route("/institution-bills", methods=["GET"])
@api_login_required
def list_institution_bills():
    db = get_db()
    limit, offset = page_args()
    total = db.execute("SELECT COUNT(*) FROM institution_bills").fetchone()[0]
    rows = db.execute("""
        SELECT ib.*, COUNT(ibi.id) AS item_count
        FROM institution_bills ib
        LEFT JOIN institution_bill_items ibi ON ibi.bill_id = ib.id
        GROUP BY ib.id
        ORDER BY ib.id DESC
    """ + page_sql(limit, offset)).fetchall()
    return paged_json(rows, total)


@inst_bills_bp.route("/institution-bills/search", methods=["GET"])
@api_login_required
def search_institution_bills():
    bill_number    = (request.args.get("billNumber")    or "").strip()
    company        = (request.args.get("name")          or "").strip()
    contact        = (request.args.get("mobile")        or "").strip()
    date_from      = (request.args.get("dateFrom")       or "").strip()
    date_to        = (request.args.get("dateTo")         or "").strip()
    payment_status = (request.args.get("paymentStatus")  or "").strip().lower()
    payment_mode   = (request.args.get("paymentMode")    or "").strip()

    db = get_db()
    conditions, params = [], []
    if bill_number:
        conditions.append("ib.bill_number LIKE ?")
        params.append(f"%{bill_number}%")
    if company:
        conditions.append("ib.company_name LIKE ?")
        params.append(f"%{company}%")
    if contact:
        conditions.append("ib.contact_person_name LIKE ?")
        params.append(f"%{contact}%")
    if date_from:
        conditions.append("ib.bill_date >= ?")
        params.append(date_from)
    if date_to:
        conditions.append("ib.bill_date <= ?")
        params.append(date_to)
    if payment_status == "paid":
        conditions.append("ib.remaining <= 0")
    elif payment_status == "due":
        conditions.append("ib.remaining > 0")
    if payment_mode:
        conditions.append("ib.payment_mode_type = ?")
        params.append(payment_mode)

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    limit, offset = page_args()
    total = db.execute(f"SELECT COUNT(*) FROM institution_bills ib {where}", params).fetchone()[0]
    rows = db.execute(f"""
        SELECT ib.*, COUNT(ibi.id) AS item_count
        FROM institution_bills ib
        LEFT JOIN institution_bill_items ibi ON ibi.bill_id = ib.id
        {where}
        GROUP BY ib.id
        ORDER BY ib.id DESC
    """ + page_sql(limit, offset), params).fetchall()
    return paged_json(rows, total)


@inst_bills_bp.route("/institution-bills/<int:bill_id>", methods=["GET"])
@api_login_required
def get_institution_bill(bill_id):
    db = get_db()
    bill = db.execute(
        "SELECT * FROM institution_bills WHERE id = ?", (bill_id,)
    ).fetchone()
    if not bill:
        return jsonify({"error": "Not found"}), 404

    items = db.execute(
        "SELECT * FROM institution_bill_items WHERE bill_id = ? ORDER BY id", (bill_id,)
    ).fetchall()

    payments = db.execute(
        "SELECT payment_method, amount, paid_at FROM institution_bill_payments WHERE bill_id = ? ORDER BY id",
        (bill_id,),
    ).fetchall()

    return jsonify({
        "bill":     dict(bill),
        "items":    [dict(i) for i in items],
        "payments": [dict(p) for p in payments],
    })


# ---------------------------------------------------------------------------
# PUT /api/institution-bills/<id>  — update bill
# ---------------------------------------------------------------------------
@inst_bills_bp.route("/institution-bills/<int:bill_id>", methods=["PUT"])
@api_login_required
def update_institution_bill(bill_id):
    db = get_db()
    begin_write(db)
    existing = db.execute(
        "SELECT id, status, stock_tracked FROM institution_bills WHERE id = ?", (bill_id,)
    ).fetchone()
    if not existing:
        return jsonify({"error": "Bill not found"}), 404
    if existing["status"] == "cancelled":
        return jsonify({"error": "Cannot edit a cancelled bill"}), 400

    body = request.get_json(force=True) or {}
    company_name          = (body.get("company_name")          or "").strip()
    company_address       = (body.get("company_address")       or "").strip()
    company_gst_number    = (body.get("company_gst_number")    or "").strip()
    contact_person_name   = (body.get("contact_person_name")   or "").strip()
    contact_person_mobile = (body.get("contact_person_mobile") or "").strip()
    bill_date             = (body.get("bill_date")             or "").strip()
    payment_mode_type     = (body.get("payment_mode_type")     or "").strip()
    items                 = body.get("items", [])
    payments              = body.get("payments", [])
    errors = []
    if not company_name:    errors.append("company_name is required")
    if not bill_date:       errors.append("bill_date is required")
    elif not valid_iso_date(bill_date):
        errors.append("bill_date must be a real date (YYYY-MM-DD)")
    if not items:           errors.append("At least one item is required")
    if payment_mode_type and payment_mode_type not in VALID_INST_PAYMENT_MODES:
        errors.append("Invalid payment_mode_type")
    if errors:
        return jsonify({"error": "; ".join(errors)}), 400

    try:
        validate_inst_payments(payments)
        calc_items, subtotal = calculate_inst_items(items)
        round_off, final_total = parse_inst_round_off(body.get("round_off"), subtotal)
        advance_paid, remaining = parse_inst_advance(body.get("advance_paid"), final_total)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    advance_percent = parse_inst_advance_percent(body.get("advance_percent"))
    stored_mode = payment_mode_type or "Pending"

    try:
        db.execute(
            f"""
            UPDATE institution_bills SET
                company_name = ?, company_address = ?, company_gst_number = ?, contact_person_name = ?, contact_person_mobile = ?,
                bill_date = ?, subtotal = ?, round_off = ?, final_total = ?,
                advance_paid = ?, remaining = ?, advance_percent = ?, payment_mode_type = ?,
                updated_at = {IST_NOW}
            WHERE id = ?
            """,
            (company_name, company_address, company_gst_number, contact_person_name, contact_person_mobile,
             bill_date, subtotal, round_off, final_total,
             advance_paid, remaining, advance_percent, stored_mode, bill_id),
        )
        old_items = _bill_items(db, bill_id)
        if existing["stock_tracked"]:
            _link_inventory(db, calc_items, {
                i["item_code"].upper(): i["inventory_item_id"]
                for i in old_items if i["inventory_item_id"]
            })
        else:
            # Saved before stock was deducted: leave inventory alone.
            for item in calc_items:
                item["inventory_item_id"] = None
        db.execute("DELETE FROM institution_bill_items    WHERE bill_id = ?", (bill_id,))

        db.executemany(
            """INSERT INTO institution_bill_items
               (bill_id, cloth_type, company_name, quality_number, item_code,
                quantity_per_pc, rate_per_m, no_of_pcs, stitching_per_unit, total,
                inventory_item_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [(bill_id, i["cloth_type"], i["company_name"], i["quality_number"], i["item_code"],
              i["quantity_per_pc"], i["rate_per_m"], i["no_of_pcs"], i["stitching_per_unit"], i["total"],
              i["inventory_item_id"])
             for i in calc_items],
        )
        _move_stock(db, bill_id, _stock_used(old_items), _stock_used(calc_items))
        # Reconcile rather than delete + re-insert, so payments received on
        # different days keep their own dates through an edit.
        sync_bill_payments(db, "institution_bill_payments", bill_id, payments)
        db.commit()
    except Exception as e:
        try: db.rollback()
        except Exception: pass
        return server_error(e)

    bill = db.execute("SELECT * FROM institution_bills WHERE id = ?", (bill_id,)).fetchone()
    return jsonify({
        "id":          bill_id,
        "bill_number": bill["bill_number"],
        "round_off":   round_off,
        "final_total": final_total,
        "advance_paid": advance_paid,
        "remaining":   remaining,
        "advance_percent": advance_percent,
        "items":       calc_items,
        "payments":    [{"payment_method": p["payment_method"], "amount": money_float(p["amount"], "Payment amount")} for p in payments],
    }), 200


# ---------------------------------------------------------------------------
# PUT /api/institution-bills/<id>/cancel
# ---------------------------------------------------------------------------
@inst_bills_bp.route("/institution-bills/<int:bill_id>/cancel", methods=["PUT"])
@api_login_required
def cancel_institution_bill(bill_id):
    try:
        db = get_db()
        begin_write(db)
        bill = db.execute("SELECT id, status FROM institution_bills WHERE id = ?", (bill_id,)).fetchone()
        if not bill:
            return jsonify({"error": "Bill not found"}), 404
        if bill["status"] == "cancelled":
            return jsonify({"error": "Bill is already cancelled"}), 400
        db.execute(
            f"UPDATE institution_bills SET status = 'cancelled', updated_at = {IST_NOW} WHERE id = ?",
            (bill_id,),
        )
        _move_stock(db, bill_id, _stock_used(_bill_items(db, bill_id)), {})
        db.commit()
        return jsonify({"success": True}), 200
    except Exception as e:
        try: db.rollback()
        except Exception: pass
        return server_error(e)


# ---------------------------------------------------------------------------
# PUT /api/institution-bills/<id>/restore
# ---------------------------------------------------------------------------
@inst_bills_bp.route("/institution-bills/<int:bill_id>/restore", methods=["PUT"])
@api_admin_required
def restore_institution_bill(bill_id):
    try:
        db = get_db()
        begin_write(db)
        bill = db.execute("SELECT id, status FROM institution_bills WHERE id = ?", (bill_id,)).fetchone()
        if not bill:
            return jsonify({"error": "Bill not found"}), 404
        if bill["status"] != "cancelled":
            return jsonify({"error": "Bill is not cancelled"}), 400
        db.execute(
            f"UPDATE institution_bills SET status = 'active', updated_at = {IST_NOW} WHERE id = ?",
            (bill_id,),
        )
        _move_stock(db, bill_id, {}, _stock_used(_bill_items(db, bill_id)))
        db.commit()
        return jsonify({"success": True}), 200
    except Exception as e:
        try: db.rollback()
        except Exception: pass
        return server_error(e)


# ---------------------------------------------------------------------------
# DELETE /api/institution-bills/<id>  — hard delete + renumber
# ---------------------------------------------------------------------------
@inst_bills_bp.route("/institution-bills/<int:bill_id>", methods=["DELETE"])
@api_admin_required
def delete_institution_bill(bill_id):
    try:
        db = get_db()
        begin_write(db)
        bill = db.execute("SELECT bill_number, status FROM institution_bills WHERE id = ?", (bill_id,)).fetchone()
        if not bill:
            return jsonify({"error": "Bill not found"}), 404

        bill_number = bill["bill_number"]
        m = re.match(r'^INST-(\d+)/(.+)$', bill_number)
        if not m:
            return jsonify({"error": "Unexpected bill_number format"}), 500
        deleted_num = int(m.group(1))
        bill_fy     = m.group(2)

        # A cancelled bill has already given its stock back.
        if bill["status"] != "cancelled":
            _move_stock(db, bill_id, _stock_used(_bill_items(db, bill_id)), {})

        db.execute("DELETE FROM institution_bill_items    WHERE bill_id = ?", (bill_id,))
        db.execute("DELETE FROM institution_bill_payments WHERE bill_id = ?", (bill_id,))
        db.execute("DELETE FROM institution_bills         WHERE id = ?",      (bill_id,))

        higher_bills = db.execute(
            """
            SELECT id, bill_number FROM institution_bills
            WHERE bill_number LIKE ?
              AND CAST(SUBSTR(bill_number, 6) AS INTEGER) > ?
            ORDER BY CAST(SUBSTR(bill_number, 6) AS INTEGER) ASC
            """,
            (f"INST-%/{bill_fy}", deleted_num),
        ).fetchall()
        for b in higher_bills:
            bm = re.match(r'^INST-(\d+)/(.+)$', b["bill_number"])
            if bm:
                db.execute(
                    "UPDATE institution_bills SET bill_number = ? WHERE id = ?",
                    (f"INST-{int(bm.group(1)) - 1:04d}/{bm.group(2)}", b["id"]),
                )

        fy_now = current_fy()
        db.execute(
            "UPDATE inst_bill_number_seq SET next_val = "
            "(SELECT COALESCE(MAX(CAST(SUBSTR(bill_number, 6) AS INTEGER)), 0) "
            "FROM institution_bills WHERE bill_number LIKE ?) "
            "WHERE id = 1",
            (f"INST-%/{fy_now}",),
        )
        db.commit()
        return jsonify({"success": True, "message": "Institution bill deleted and renumbered"}), 200
    except Exception as e:
        try: db.rollback()
        except Exception: pass
        return server_error(e)


# ---------------------------------------------------------------------------
# POST /api/institution-bills/<id>/record-payment  — record a balance payment
# ---------------------------------------------------------------------------
@inst_bills_bp.route("/institution-bills/<int:bill_id>/record-payment", methods=["POST"])
@api_login_required
def record_inst_payment(bill_id):
    try:
        db = get_db()
        begin_write(db)
        bill = db.execute(
            "SELECT id, status, remaining, advance_paid FROM institution_bills WHERE id = ?",
            (bill_id,),
        ).fetchone()
        if not bill:
            return jsonify({"error": "Bill not found"}), 404
        if bill["status"] == "cancelled":
            return jsonify({"error": "Cannot record payment on a cancelled bill"}), 400

        if float(bill["remaining"] or 0) <= 0:
            return jsonify({"error": "No balance due on this bill"}), 400

        body = request.get_json(force=True)
        payment_method = (body.get("payment_method") or "").strip()
        if payment_method not in {"Cash", "Card", "UPI", "Cheque", "NEFT"}:
            return jsonify({"error": "payment_method must be Cash, Card, UPI, Cheque, or NEFT"}), 400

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
            "INSERT INTO institution_bill_payments (bill_id, payment_method, amount, paid_at)"
            " VALUES (?, ?, ?, ?)",
            (bill_id, payment_method, amount, paid_date),
        )
        db.execute(
            f"""UPDATE institution_bills
               SET advance_paid = ?, remaining = ?,
                   updated_at = {IST_NOW}
               WHERE id = ?""",
            (new_advance, new_remaining, bill_id),
        )
        db.commit()
        return jsonify({"success": True, "advance_paid": new_advance, "remaining": new_remaining}), 200
    except Exception as e:
        try:
            db.rollback()
        except Exception:
            pass
        return server_error(e)
