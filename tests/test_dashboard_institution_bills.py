"""The dashboard lists today's institution bills without adding them to sales.

Runs against a temp DB — billing.db is never touched.
"""
import os
import sys
from datetime import datetime, timedelta, timezone

from flask import Flask

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


def test_summary_lists_todays_institution_bills(tmp_path, monkeypatch):
    import db.connection as conn_mod
    monkeypatch.setattr(conn_mod, "DB_PATH", str(tmp_path / "billing_test.db"))

    from db import close_db, init_db
    from routes.analytics import analytics_bp
    from routes.institution_bills import inst_bills_bp

    init_db()
    app = Flask(__name__)
    app.secret_key = "test"
    app.register_blueprint(inst_bills_bp, url_prefix="/api")
    app.register_blueprint(analytics_bp, url_prefix="/api")
    app.teardown_appcontext(close_db)
    client = app.test_client()
    with client.session_transaction() as s:
        s["user_id"], s["role"], s["username"] = 1, "admin", "admin"

    today = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d")

    def make(company, bill_date):
        res = client.post("/api/institution-bills", json={
            "company_name": company, "bill_date": bill_date, "payment_mode_type": "Cash",
            "items": [{"cloth_type": "Shirting", "company_name": "ACME", "quality_number": "Q1",
                       "quantity_per_pc": 1.2, "rate_per_m": 100, "no_of_pcs": 5}],
            "payments": [],
        })
        assert res.status_code == 201
        return res.get_json()["id"]

    make("Old School", "2026-01-05")
    cancelled = make("Cancelled School", today)
    assert client.put(f"/api/institution-bills/{cancelled}/cancel").status_code == 200
    make("Today School", today)

    data = client.get("/api/analytics/summary").get_json()
    rows = data["today_institution_bills"]
    assert [r["company_name"] for r in rows] == ["Today School"]
    assert rows[0]["total"] == 600 and rows[0]["remaining"] == 600
    assert data["today_sales"] == 0 and data["this_month_sales"] == 0
