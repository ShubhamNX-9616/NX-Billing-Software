from datetime import datetime, timedelta, timezone

_IST = timezone(timedelta(hours=5, minutes=30))
from flask import Blueprint, jsonify, request
from db import get_db
from services.auth import api_admin_required
from services.errors import server_error

analytics_bp = Blueprint("analytics", __name__)


# ---------------------------------------------------------------------------
# GET /api/analytics/summary
# ---------------------------------------------------------------------------
@analytics_bp.route("/analytics/summary", methods=["GET"])
@api_admin_required
def analytics_summary():
    try:
        db = get_db()
        now = datetime.now(_IST)
        today_str  = now.strftime("%Y-%m-%d")
        this_month = now.strftime("%Y-%m")

        overall = db.execute("""
            SELECT
                COUNT(DISTINCT b.id)                                                     AS total_bills,
                ROUND(COALESCE(SUM(b.final_total), 0), 2)                                          AS total_sales,
                COUNT(DISTINCT b.customer_id)                                            AS total_customers,
                ROUND(COALESCE(SUM(cp.cash), 0), 2)                                                AS total_cash,
                ROUND(COALESCE(SUM(cp.card), 0), 2)                                                AS total_card,
                ROUND(COALESCE(SUM(cp.upi), 0), 2)                                                 AS total_upi
            FROM bills b
            LEFT JOIN (
                SELECT bill_id,
                    SUM(CASE WHEN payment_method='Cash' THEN amount ELSE 0 END) AS cash,
                    SUM(CASE WHEN payment_method='Card' THEN amount ELSE 0 END) AS card,
                    SUM(CASE WHEN payment_method='UPI'  THEN amount ELSE 0 END) AS upi
                FROM bill_payments GROUP BY bill_id
            ) cp ON cp.bill_id = b.id
            WHERE b.status != 'cancelled'
        """).fetchone()

        today_row = db.execute("""
            SELECT
                COUNT(b.id)                  AS cnt,
                ROUND(COALESCE(SUM(b.final_total), 0), 2) AS sales,
                ROUND(COALESCE(SUM(cp.cash), 0), 2)    AS cash,
                ROUND(COALESCE(SUM(cp.card), 0), 2)    AS card,
                ROUND(COALESCE(SUM(cp.upi), 0), 2)     AS upi
            FROM bills b
            LEFT JOIN (
                SELECT bill_id,
                    SUM(CASE WHEN payment_method='Cash' THEN amount ELSE 0 END) AS cash,
                    SUM(CASE WHEN payment_method='Card' THEN amount ELSE 0 END) AS card,
                    SUM(CASE WHEN payment_method='UPI'  THEN amount ELSE 0 END) AS upi
                FROM bill_payments GROUP BY bill_id
            ) cp ON cp.bill_id = b.id
            WHERE b.status != 'cancelled' AND b.bill_date = ?
        """, (today_str,)).fetchone()

        # Dues collected today on bills from an earlier day. These never reach
        # today_row (that one is keyed on bill_date), so list them separately.
        due_rows = db.execute("""
            SELECT b.id AS bill_id, b.bill_number, b.customer_name_snapshot AS customer,
                   bp.payment_method AS method, ROUND(bp.amount, 2) AS amount
            FROM bill_payments bp
            JOIN bills b ON b.id = bp.bill_id
            WHERE bp.paid_at = ? AND b.bill_date < ? AND b.status != 'cancelled'
            ORDER BY bp.id DESC
        """, (today_str, today_str)).fetchall()

        # Today's institution bills. They live in their own table and are only
        # listed on the dashboard, not added to any of the sales figures.
        inst_rows = db.execute("""
            SELECT id, bill_number, company_name,
                   ROUND(final_total, 2) AS total, ROUND(remaining, 2) AS remaining
            FROM institution_bills
            WHERE status != 'cancelled' AND bill_date = ?
            ORDER BY id DESC
        """, (today_str,)).fetchall()

        month_row = db.execute("""
            SELECT
                ROUND(COALESCE(SUM(b.final_total), 0), 2) AS sales,
                ROUND(COALESCE(SUM(cp.cash), 0), 2)    AS cash,
                ROUND(COALESCE(SUM(cp.card), 0), 2)    AS card,
                ROUND(COALESCE(SUM(cp.upi), 0), 2)     AS upi
            FROM bills b
            LEFT JOIN (
                SELECT bill_id,
                    SUM(CASE WHEN payment_method='Cash' THEN amount ELSE 0 END) AS cash,
                    SUM(CASE WHEN payment_method='Card' THEN amount ELSE 0 END) AS card,
                    SUM(CASE WHEN payment_method='UPI'  THEN amount ELSE 0 END) AS upi
                FROM bill_payments GROUP BY bill_id
            ) cp ON cp.bill_id = b.id
            WHERE b.status != 'cancelled' AND strftime('%Y-%m', b.bill_date) = ?
        """, (this_month,)).fetchone()

        return jsonify({
            "total_bills":       int(overall["total_bills"] or 0),
            "total_sales":       round(float(overall["total_sales"] or 0), 2),
            "total_customers":   int(overall["total_customers"] or 0),
            "total_cash":        round(float(overall["total_cash"] or 0), 2),
            "total_card":        round(float(overall["total_card"] or 0), 2),
            "total_upi":         round(float(overall["total_upi"] or 0), 2),
            "today_bills":       int(today_row["cnt"] or 0),
            "today_sales":       round(float(today_row["sales"] or 0), 2),
            "today_cash":        round(float(today_row["cash"]  or 0), 2),
            "today_card":        round(float(today_row["card"]  or 0), 2),
            "today_upi":         round(float(today_row["upi"]   or 0), 2),
            "today_due_payments": [dict(r) for r in due_rows],
            "today_institution_bills": [dict(r) for r in inst_rows],
            "this_month_sales":  round(float(month_row["sales"] or 0), 2),
            "month_cash":        round(float(month_row["cash"]  or 0), 2),
            "month_card":        round(float(month_row["card"]  or 0), 2),
            "month_upi":         round(float(month_row["upi"]   or 0), 2),
        })
    except Exception as e:
        return server_error(e)


# ---------------------------------------------------------------------------
# GET /api/analytics?period=daily|monthly|yearly|custom
# ---------------------------------------------------------------------------
@analytics_bp.route("/analytics", methods=["GET"])
@api_admin_required
def get_analytics():
    try:
        period = request.args.get("period", "monthly")
        db     = get_db()
        today  = datetime.now(_IST).date()

        if period == "daily":
            buckets = [
                (today - timedelta(days=i)).strftime("%Y-%m-%d")
                for i in range(29, -1, -1)
            ]
            date_filter = f"b.bill_date >= '{buckets[0]}'"
            group_expr  = "strftime('%Y-%m-%d', b.bill_date)"

        elif period == "yearly":
            buckets = [str(today.year - i) for i in range(4, -1, -1)]
            date_filter = f"strftime('%Y', b.bill_date) >= '{buckets[0]}'"
            group_expr  = "strftime('%Y', b.bill_date)"

        elif period == "custom":
            from_date = (request.args.get("from") or "").strip()
            to_date   = (request.args.get("to")   or "").strip()
            if not from_date or not to_date:
                return jsonify({"error": "from and to query params are required"}), 400
            try:
                start = datetime.strptime(from_date, "%Y-%m-%d").date()
                end   = datetime.strptime(to_date,   "%Y-%m-%d").date()
            except ValueError:
                return jsonify({"error": "Dates must be in YYYY-MM-DD format"}), 400
            if start > end:
                return jsonify({"error": "from date cannot be after to date"}), 400
            if (end - start).days > 366:
                return jsonify({"error": "Custom date range cannot exceed 366 days"}), 400
            buckets = [
                (start + timedelta(days=i)).strftime("%Y-%m-%d")
                for i in range((end - start).days + 1)
            ]
            date_filter = "b.bill_date BETWEEN ? AND ?"
            group_expr  = "strftime('%Y-%m-%d', b.bill_date)"

        else:  # monthly (default)
            buckets = []
            for i in range(11, -1, -1):
                total_m = today.year * 12 + (today.month - 1) - i
                b_year  = total_m // 12
                b_month = (total_m % 12) + 1
                buckets.append(f"{b_year:04d}-{b_month:02d}")
            date_filter = f"strftime('%Y-%m', b.bill_date) >= '{buckets[0]}'"
            group_expr  = "strftime('%Y-%m', b.bill_date)"

        params = (from_date, to_date) if period == "custom" else ()
        rows = db.execute(f"""
            SELECT
                {group_expr}                                                              AS bucket,
                ROUND(SUM(b.final_total), 2)                                                        AS total_sales,
                COUNT(b.id)                                                               AS bill_count,
                ROUND(COALESCE(SUM(cp.cash), 0), 2)                                                AS cash,
                ROUND(COALESCE(SUM(cp.card), 0), 2)                                                AS card,
                ROUND(COALESCE(SUM(cp.upi), 0), 2)                                                 AS upi
            FROM bills b
            LEFT JOIN (
                SELECT bill_id,
                    SUM(CASE WHEN payment_method='Cash' THEN amount ELSE 0 END) AS cash,
                    SUM(CASE WHEN payment_method='Card' THEN amount ELSE 0 END) AS card,
                    SUM(CASE WHEN payment_method='UPI'  THEN amount ELSE 0 END) AS upi
                FROM bill_payments GROUP BY bill_id
            ) cp ON cp.bill_id = b.id
            WHERE b.status != 'cancelled'
              AND {date_filter}
            GROUP BY bucket
            ORDER BY bucket ASC
        """, params).fetchall()

        data_map = {r["bucket"]: dict(r) for r in rows}
        result = []
        for bucket in buckets:
            row = data_map.get(bucket, {})
            if period == "daily":
                label = datetime.strptime(bucket, "%Y-%m-%d").strftime("%d %b")
            elif period == "monthly":
                label = datetime.strptime(bucket + "-01", "%Y-%m-%d").strftime("%b %Y")
            else:
                label = bucket
            result.append({
                "label":       label,
                "bucket":      bucket,
                "total_sales": round(float(row.get("total_sales") or 0), 2),
                "cash":        round(float(row.get("cash") or 0), 2),
                "card":        round(float(row.get("card") or 0), 2),
                "upi":         round(float(row.get("upi") or 0), 2),
                "bill_count":  int(row.get("bill_count") or 0),
            })
        return jsonify(result)
    except Exception as e:
        return server_error(e)


# ---------------------------------------------------------------------------
# GET /api/analytics/salespersons
# ---------------------------------------------------------------------------
@analytics_bp.route("/analytics/salespersons", methods=["GET"])
@api_admin_required
def analytics_salespersons():
    try:
        period = request.args.get("period", "monthly")
        db     = get_db()
        today  = datetime.now(_IST).date()

        if period == "daily":
            start_date = (today - timedelta(days=29)).strftime("%Y-%m-%d")
            end_date   = today.strftime("%Y-%m-%d")
            where_sql  = "b.bill_date BETWEEN ? AND ?"
            params     = (start_date, end_date)
        elif period == "yearly":
            start_date = f"{today.year - 4:04d}-01-01"
            end_date   = today.strftime("%Y-%m-%d")
            where_sql  = "b.bill_date BETWEEN ? AND ?"
            params     = (start_date, end_date)
        elif period == "custom":
            from_date = (request.args.get("from") or "").strip()
            to_date   = (request.args.get("to")   or "").strip()
            if not from_date or not to_date:
                return jsonify({"error": "from and to query params are required"}), 400
            try:
                start = datetime.strptime(from_date, "%Y-%m-%d").date()
                end   = datetime.strptime(to_date,   "%Y-%m-%d").date()
            except ValueError:
                return jsonify({"error": "Dates must be in YYYY-MM-DD format"}), 400
            if start > end:
                return jsonify({"error": "from date cannot be after to date"}), 400
            if (end - start).days > 366:
                return jsonify({"error": "Custom date range cannot exceed 366 days"}), 400
            where_sql = "b.bill_date BETWEEN ? AND ?"
            params    = (from_date, to_date)
        else:  # monthly
            start_month = f"{today.year:04d}-{today.month:02d}"
            total_m     = today.year * 12 + (today.month - 1) - 11
            start_year  = total_m // 12
            start_mon   = (total_m % 12) + 1
            where_sql   = "strftime('%Y-%m', b.bill_date) BETWEEN ? AND ?"
            params      = (f"{start_year:04d}-{start_mon:02d}", start_month)

        rows = db.execute(
            f"""
            SELECT
                COALESCE(NULLIF(TRIM(b.salesperson_name), ''), 'Unassigned') AS salesperson_name,
                COUNT(*) AS bill_count,
                ROUND(COALESCE(SUM(b.final_total), 0), 2) AS total_sales
            FROM bills b
            WHERE b.status != 'cancelled'
              AND {where_sql}
            GROUP BY COALESCE(NULLIF(TRIM(b.salesperson_name), ''), 'Unassigned')
            ORDER BY total_sales DESC, salesperson_name ASC
            """,
            params,
        ).fetchall()
        return jsonify([
            {
                "salesperson_name": row["salesperson_name"],
                "bill_count":       int(row["bill_count"] or 0),
                "total_sales":      round(float(row["total_sales"] or 0), 2),
            }
            for row in rows
        ])
    except Exception as e:
        return server_error(e)
