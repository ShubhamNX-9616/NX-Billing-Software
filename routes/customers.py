from flask import Blueprint, jsonify, request
from db import get_db
from db.tailoring import get_tailoring_db
from services.auth import api_login_required, api_admin_required
from services.errors import server_error
from services.customer_lookup import order_customers
from services.customers import get_customer_by_mobile, get_customer_stats
from utils import normalize_mobile

customers_bp = Blueprint("customers", __name__)


@customers_bp.route("/customers", methods=["GET"])
@api_admin_required
def get_customers():
    try:
        search = request.args.get("search", "").strip()
        db = get_db()
        # bill_count / last_bill_date ride along so the customers list doesn't
        # have to download every bill just to count them per customer.
        base = """
            SELECT c.*, COALESCE(s.bill_count, 0) AS bill_count, s.last_bill_date
            FROM customers c
            LEFT JOIN (
                SELECT customer_id, COUNT(*) AS bill_count, MAX(bill_date) AS last_bill_date
                FROM bills GROUP BY customer_id
            ) s ON s.customer_id = c.id
        """
        if search:
            like = f"%{search}%"
            rows = db.execute(
                base + " WHERE c.name LIKE ? OR c.mobile LIKE ? ORDER BY c.name",
                (like, like),
            ).fetchall()
        else:
            rows = db.execute(base + " ORDER BY c.name").fetchall()
        return jsonify([dict(r) for r in rows])
    except Exception as e:
        return server_error(e)


@customers_bp.route("/customers/search", methods=["GET"])
@api_login_required
def search_customer_by_mobile():
    try:
        raw = request.args.get("mobile", "").strip()
        if not raw:
            return jsonify({"error": "mobile param required"}), 400
        db = get_db()
        norm, customer = get_customer_by_mobile(db, raw)
        if customer:
            return jsonify({"found": True, "customer": customer})
        # Not billed yet — fall back to tailoring/suit orders so the person
        # still autofills. They are saved to customers on their first bill.
        other = order_customers(get_tailoring_db()).get(norm)
        if other and other["mobile"]:
            return jsonify({"found": True, "customer": {
                "name": other["customer_name"], "mobile": other["mobile"],
            }})
        return jsonify({"found": False})
    except Exception as e:
        return server_error(e)


@customers_bp.route("/customers/suggest", methods=["GET"])
@api_login_required
def suggest_customers():
    try:
        q = request.args.get("q", "").strip()
        if not q:
            return jsonify([])
        db = get_db()
        like = f"%{q}%"
        rows = db.execute(
            """
            SELECT name, mobile FROM customers
            WHERE name LIKE ?
            ORDER BY name
            LIMIT 20
            """,
            (like,),
        ).fetchall()
        matches = [dict(r) for r in rows]
        # Add tailoring/suit customers not already billed (matched by mobile).
        seen = {normalize_mobile(m["mobile"] or "") for m in matches}
        ql = q.lower()
        for norm, c in order_customers(get_tailoring_db()).items():
            if (c["mobile"] and norm not in seen
                    and ql in (c["customer_name"] or "").lower()):
                matches.append({"name": c["customer_name"], "mobile": c["mobile"]})
        matches.sort(key=lambda m: (m["name"] or "").lower())
        return jsonify(matches[:20])
    except Exception as e:
        return server_error(e)


@customers_bp.route("/customers/name", methods=["PUT"])
@api_login_required
def update_customer_name():
    """Rename the saved customer with this mobile. Bills keep the name they
    were saved with (customer_name_snapshot)."""
    try:
        body = request.get_json(silent=True) or {}
        mobile = str(body.get("mobile") or "").strip()
        name = str(body.get("name") or "").strip()
        if not mobile or not name:
            return jsonify({"error": "mobile and name are required"}), 400
        db = get_db()
        _, customer = get_customer_by_mobile(db, mobile)
        if not customer:
            return jsonify({"error": "Customer not found"}), 404
        db.execute("UPDATE customers SET name = ? WHERE id = ?", (name, customer["id"]))
        db.commit()
        return jsonify({"name": name})
    except Exception as e:
        return server_error(e)


@customers_bp.route("/customers/summary", methods=["GET"])
@api_login_required
def customer_summary():
    try:
        raw = request.args.get("mobile", "").strip()
        if not raw:
            return jsonify({"error": "mobile required"}), 400
        db = get_db()
        _, stats, last = get_customer_stats(db, raw, request.args.get("exclude_bill_id", type=int))
        return jsonify({
            "total_bills":       int(stats["total_bills"]  or 0),
            "total_spent":       round(float(stats["total_spent"] or 0), 2),
            "total_due":         round(float(stats["total_due"] or 0), 2),
            "due_bills":         int(stats["due_bills"] or 0),
            "last_bill_amount":  round(float(last["final_total"]), 2) if last else None,
            "last_bill_date":    last["bill_date"]   if last else None,
            "last_bill_number":  last["bill_number"] if last else None,
        })
    except Exception as e:
        return server_error(e)


@customers_bp.route("/customers/<int:customer_id>", methods=["GET"])
@api_admin_required
def get_customer(customer_id):
    try:
        db = get_db()
        row = db.execute(
            "SELECT * FROM customers WHERE id = ?", (customer_id,)
        ).fetchone()
        if not row:
            return jsonify({"error": "Customer not found"}), 404
        return jsonify(dict(row))
    except Exception as e:
        return server_error(e)


@customers_bp.route("/customers/<int:customer_id>/bills", methods=["GET"])
@api_admin_required
def get_customer_bills(customer_id):
    try:
        db = get_db()
        customer = db.execute(
            "SELECT id FROM customers WHERE id = ?", (customer_id,)
        ).fetchone()
        if not customer:
            return jsonify({"error": "Customer not found"}), 404
        rows = db.execute(
            """
            SELECT id, bill_number, bill_date, final_total,
                   payment_mode_type, created_at
            FROM bills
            WHERE customer_id = ?
            ORDER BY created_at DESC
            """,
            (customer_id,),
        ).fetchall()
        return jsonify([dict(r) for r in rows])
    except Exception as e:
        return server_error(e)
