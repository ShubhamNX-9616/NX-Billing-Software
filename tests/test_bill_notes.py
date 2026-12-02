"""Bill notes: optional, saved on create, replaced on edit, returned by GET."""
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from tests.test_payment_dates_on_edit import client, _bill_body  # noqa: F401


def test_notes_round_trip(client):
    pay = [{"payment_method": "Cash", "amount": 1000}]
    bid = client.post("/api/bills", json=_bill_body(1000, pay, notes="  Alter hem  ")).get_json()["id"]
    assert client.get(f"/api/bills/{bid}").get_json()["notes"] == "Alter hem"

    client.put(f"/api/bills/{bid}", json=_bill_body(1000, pay, notes="Collect Friday"))
    assert client.get(f"/api/bills/{bid}").get_json()["notes"] == "Collect Friday"

    client.put(f"/api/bills/{bid}", json=_bill_body(1000, pay))
    assert client.get(f"/api/bills/{bid}").get_json()["notes"] == ""


def test_notes_optional_on_create(client):
    pay = [{"payment_method": "Cash", "amount": 1000}]
    res = client.post("/api/bills", json=_bill_body(1000, pay))
    assert res.status_code == 201
    assert res.get_json()["notes"] == ""
