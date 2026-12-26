"""Institution bills deduct inventory for items with a known code.

Runs against a temp DB — billing.db is never touched.
"""
import os
import sys

import pytest
from flask import Flask

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


@pytest.fixture
def app(tmp_path, monkeypatch):
    import db.connection as conn_mod
    monkeypatch.setattr(conn_mod, "DB_PATH", str(tmp_path / "billing_test.db"))

    from db import close_db, get_db, init_db
    from routes.institution_bills import inst_bills_bp
    from routes.inventory import inventory_bp

    init_db()
    app = Flask(__name__)
    app.secret_key = "test"
    app.register_blueprint(inst_bills_bp, url_prefix="/api")
    app.register_blueprint(inventory_bp, url_prefix="/api")
    app.teardown_appcontext(close_db)
    with app.app_context():
        db = get_db()
        db.execute(
            "INSERT INTO inventory_items (id, cloth_type, company_name, quality_number, "
            "current_stock, item_code) VALUES (1, 'Shirting', 'ACME', 'Q1', 100, 'SHT-004')"
        )
        db.commit()
    return app


@pytest.fixture
def client(app):
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"], s["role"], s["username"] = 1, "admin", "admin"
    return c


def _body(code="SHT-004", pcs=10):
    return {
        "company_name": "Acme School", "bill_date": "2026-08-06", "payment_mode_type": "Cash",
        "items": [{"cloth_type": "Shirting", "company_name": "ACME", "quality_number": "Q1",
                   "item_code": code, "quantity_per_pc": 1.2, "rate_per_m": 100, "no_of_pcs": pcs}],
        "payments": [],
    }


def _sql(app, statement):
    from db import get_db
    with app.app_context():
        db = get_db()
        rows = db.execute(statement).fetchall()
        db.commit()
        return rows


def _stock(app):
    return _sql(app, "SELECT current_stock FROM inventory_items WHERE id = 1")[0][0]


def _make(client, **kw):
    res = client.post("/api/institution-bills", json=_body(**kw))
    assert res.status_code == 201
    return f"/api/institution-bills/{res.get_json()['id']}"


def test_save_edit_cancel_restore_delete(app, client):
    url = _make(client, code="sht4")          # typed loosely, still found
    assert _stock(app) == 88
    assert client.put(url, json=_body(pcs=5)).status_code == 200
    assert _stock(app) == 94
    assert client.put(url + "/cancel").status_code == 200
    assert _stock(app) == 100
    assert client.put(url + "/restore").status_code == 200
    assert _stock(app) == 94
    assert client.delete(url).status_code == 200
    assert _stock(app) == 100


def test_deleting_a_cancelled_bill_returns_stock_once(app, client):
    url = _make(client)
    client.put(url + "/cancel")
    client.delete(url)
    assert _stock(app) == 100


def test_unknown_or_missing_code_leaves_stock(app, client):
    _make(client, code="")
    _make(client, code="SHT-999")
    assert _stock(app) == 100


def test_bills_saved_before_deduction_never_move_stock(app, client):
    url = _make(client, code="")
    _sql(app, "UPDATE institution_bills SET stock_tracked = 0")
    client.put(url, json=_body())
    client.put(url + "/cancel")
    client.put(url + "/restore")
    client.delete(url)
    assert _stock(app) == 100


def test_renaming_the_code_keeps_the_link(app, client):
    url = _make(client)
    _sql(app, "UPDATE inventory_items SET item_code = 'SHT-500' WHERE id = 1")
    client.put(url, json=_body())
    assert _stock(app) == 88


def test_stock_history_shows_the_institution_bill_number(client):
    _make(client)
    rows = client.get("/api/inventory/1/transactions").get_json()
    assert rows[0]["reference_type"] == "institution_bill"
    assert rows[0]["bill_number"].startswith("INST-")
