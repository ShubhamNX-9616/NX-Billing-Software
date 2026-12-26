import glob
import logging
import os
import sqlite3

import db.connection as _conn
from db.connection import _open_connection, current_fy
from utils import cloth_type_prefix as _cloth_prefix, ist_now

log = logging.getLogger(__name__)


# ----------------------------------------------------------------
# schema_version helpers
# ----------------------------------------------------------------

def _ensure_schema_version_table(conn):
    """Create schema_version if it doesn't exist. Returns True if just created."""
    exists = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_version'"
    ).fetchone()
    if exists:
        return False
    conn.execute("""
        CREATE TABLE schema_version (
            version    INTEGER PRIMARY KEY,
            applied_at TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes'))
        )
    """)
    return True


def _applied_versions(conn):
    return {row[0] for row in conn.execute("SELECT version FROM schema_version").fetchall()}


def _mark_applied(conn, version):
    conn.execute("INSERT OR IGNORE INTO schema_version (version) VALUES (?)", (version,))


# ----------------------------------------------------------------
# Migrations
# ----------------------------------------------------------------

def _m01_baseline_schema(conn):
    """Full schema as of the initial release — all tables with all current columns."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS customers (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            name              TEXT NOT NULL,
            mobile            TEXT NOT NULL,
            normalized_mobile TEXT NOT NULL UNIQUE,
            created_at        TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes')),
            updated_at        TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes'))
        );

        CREATE TABLE IF NOT EXISTS cloth_types (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            type_name       TEXT NOT NULL,
            normalized_name TEXT NOT NULL UNIQUE,
            is_default      INTEGER DEFAULT 0,
            has_company     INTEGER DEFAULT 1,
            created_at      TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes'))
        );

        CREATE TABLE IF NOT EXISTS companies (
            id                      INTEGER PRIMARY KEY AUTOINCREMENT,
            cloth_type              TEXT NOT NULL,
            company_name            TEXT NOT NULL,
            normalized_company_name TEXT NOT NULL,
            is_default              INTEGER DEFAULT 0,
            created_at              TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes')),
            UNIQUE(cloth_type, normalized_company_name)
        );

        CREATE TABLE IF NOT EXISTS salespersons (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            name            TEXT NOT NULL,
            normalized_name TEXT NOT NULL UNIQUE,
            is_default      INTEGER DEFAULT 0,
            created_at      TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes'))
        );

        CREATE TABLE IF NOT EXISTS bills (
            id                       INTEGER PRIMARY KEY AUTOINCREMENT,
            bill_number              TEXT NOT NULL UNIQUE,
            customer_id              INTEGER REFERENCES customers(id),
            customer_name_snapshot   TEXT NOT NULL,
            customer_mobile_snapshot TEXT NOT NULL,
            bill_date                TEXT NOT NULL,
            subtotal                 REAL NOT NULL DEFAULT 0,
            total_discount           REAL NOT NULL DEFAULT 0,
            final_total              REAL NOT NULL DEFAULT 0,
            total_savings            REAL NOT NULL DEFAULT 0,
            round_off                REAL NOT NULL DEFAULT 0,
            advance_paid             REAL NOT NULL DEFAULT 0,
            remaining                REAL NOT NULL DEFAULT 0,
            salesperson_name         TEXT NOT NULL DEFAULT 'Self',
            payment_mode_type        TEXT NOT NULL,
            status                   TEXT NOT NULL DEFAULT 'active',
            created_at               TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes')),
            updated_at               TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes'))
        );

        CREATE TABLE IF NOT EXISTS bill_items (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            bill_id           INTEGER NOT NULL REFERENCES bills(id) ON DELETE CASCADE,
            cloth_type        TEXT NOT NULL,
            company_name      TEXT NOT NULL,
            quality_number    TEXT,
            quantity          REAL NOT NULL,
            unit_label        TEXT NOT NULL,
            mrp               REAL NOT NULL,
            line_total        REAL NOT NULL DEFAULT 0,
            discount_percent  REAL NOT NULL DEFAULT 0,
            discount_amount   REAL NOT NULL DEFAULT 0,
            rate_after_disc   REAL NOT NULL DEFAULT 0,
            final_amount      REAL NOT NULL,
            inventory_item_id INTEGER REFERENCES inventory_items(id),
            created_at        TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes'))
        );

        CREATE TABLE IF NOT EXISTS bill_payments (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            bill_id        INTEGER NOT NULL REFERENCES bills(id) ON DELETE CASCADE,
            payment_method TEXT NOT NULL,
            amount         REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS users (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            username      TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            role          TEXT NOT NULL DEFAULT 'staff',
            is_active     INTEGER NOT NULL DEFAULT 1,
            created_at    TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes')),
            updated_at    TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes'))
        );

        CREATE TABLE IF NOT EXISTS bill_number_seq (
            id       INTEGER PRIMARY KEY CHECK (id = 1),
            next_val INTEGER NOT NULL DEFAULT 0,
            fy       TEXT    NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS suppliers (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            name            TEXT NOT NULL,
            normalized_name TEXT NOT NULL UNIQUE,
            created_at      TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes'))
        );

        CREATE TABLE IF NOT EXISTS inventory_items (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            cloth_type      TEXT NOT NULL,
            company_name    TEXT NOT NULL,
            quality_number  TEXT NOT NULL DEFAULT '',
            unit_label      TEXT NOT NULL DEFAULT 'm',
            current_stock   REAL NOT NULL DEFAULT 0,
            min_stock_alert REAL NOT NULL DEFAULT 2,
            mrp             REAL NOT NULL DEFAULT 0,
            notes           TEXT,
            item_code       TEXT UNIQUE,
            supplier_id     INTEGER REFERENCES suppliers(id),
            created_at      TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes')),
            updated_at      TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes')),
            UNIQUE(cloth_type, company_name, quality_number)
        );

        CREATE TABLE IF NOT EXISTS inventory_transactions (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            item_id        INTEGER NOT NULL REFERENCES inventory_items(id) ON DELETE CASCADE,
            txn_type       TEXT NOT NULL,
            quantity       REAL NOT NULL,
            reference_type TEXT,
            reference_id   INTEGER,
            notes          TEXT,
            created_by     TEXT,
            created_at     TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes'))
        );
    """)


def _m02_bills_extra_columns(conn):
    """Add columns that were introduced after the initial release."""
    bills_cols = {row[1] for row in conn.execute("PRAGMA table_info(bills)").fetchall()}
    for col, defn in [
        ("advance_paid",     "REAL NOT NULL DEFAULT 0"),
        ("remaining",        "REAL NOT NULL DEFAULT 0"),
        ("status",           "TEXT NOT NULL DEFAULT 'active'"),
        ("salesperson_name", "TEXT NOT NULL DEFAULT 'Self'"),
        ("round_off",        "REAL NOT NULL DEFAULT 0"),
    ]:
        if col not in bills_cols:
            conn.execute(f"ALTER TABLE bills ADD COLUMN {col} {defn}")


def _m03_bill_items_rate_after_disc(conn):
    existing = {row[1] for row in conn.execute("PRAGMA table_info(bill_items)").fetchall()}
    if "rate_after_disc" not in existing:
        conn.execute("ALTER TABLE bill_items ADD COLUMN rate_after_disc REAL NOT NULL DEFAULT 0")


def _m04_bill_items_inventory_item_id(conn):
    existing = {row[1] for row in conn.execute("PRAGMA table_info(bill_items)").fetchall()}
    if "inventory_item_id" not in existing:
        conn.execute(
            "ALTER TABLE bill_items ADD COLUMN inventory_item_id INTEGER REFERENCES inventory_items(id)"
        )


def _m05_inventory_item_code(conn):
    inv_cols = {row[1] for row in conn.execute("PRAGMA table_info(inventory_items)").fetchall()}
    if "item_code" not in inv_cols:
        conn.execute("ALTER TABLE inventory_items ADD COLUMN item_code TEXT")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_inventory_item_code ON inventory_items(item_code)"
        )
        items = conn.execute("SELECT id, cloth_type FROM inventory_items ORDER BY id").fetchall()
        counters = {}
        for item in items:
            prefix = _cloth_prefix(item[1])
            counters[prefix] = counters.get(prefix, 0) + 1
            code = f"{prefix}-{counters[prefix]:03d}"
            conn.execute("UPDATE inventory_items SET item_code = ? WHERE id = ?", (code, item[0]))


def _m06_inventory_supplier_id(conn):
    inv_cols = {row[1] for row in conn.execute("PRAGMA table_info(inventory_items)").fetchall()}
    if "supplier_id" not in inv_cols:
        conn.execute(
            "ALTER TABLE inventory_items ADD COLUMN supplier_id INTEGER REFERENCES suppliers(id)"
        )


def _m07_cloth_type_gift_accessories(conn):
    for type_name, normalized_name in [("Gift Sets", "gift sets"), ("Accessories", "accessories")]:
        conn.execute(
            "INSERT OR IGNORE INTO cloth_types (type_name, normalized_name, is_default, has_company)"
            " VALUES (?, ?, 1, 1)",
            (type_name, normalized_name),
        )


def _m08_bill_number_seq_fy(conn):
    seq_cols = {row[1] for row in conn.execute("PRAGMA table_info(bill_number_seq)").fetchall()}
    if "fy" not in seq_cols:
        conn.execute("ALTER TABLE bill_number_seq ADD COLUMN fy TEXT NOT NULL DEFAULT ''")


def _m09_seed_defaults(conn):
    _seed_cloth_types(conn)
    _seed_companies(conn)
    _seed_salespersons(conn)


def _m10_stitching_company_dropdown(conn):
    conn.execute("UPDATE cloth_types SET has_company = 1 WHERE normalized_name = 'stitching'")


def _m11_stitching_garment_types(conn):
    conn.executemany(
        "INSERT OR IGNORE INTO companies"
        " (cloth_type, company_name, normalized_company_name, is_default) VALUES (?, ?, ?, 1)",
        [
            ("Stitching", "Pant",   "pant"),
            ("Stitching", "Shirt",  "shirt"),
            ("Stitching", "Suit",   "suit"),
            ("Stitching", "Blazer", "blazer"),
            ("Stitching", "Kurta",  "kurta"),
            ("Stitching", "Pyjama", "pyjama"),
            ("Stitching", "Jacket", "jacket"),
        ],
    )


def _m12_invoices_and_item_fields(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS invoices (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            invoice_number TEXT NOT NULL,
            invoice_date   TEXT NOT NULL,
            supplier_id    INTEGER REFERENCES suppliers(id),
            notes          TEXT,
            created_at     TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes'))
        )
    """)
    try:
        conn.execute("ALTER TABLE inventory_items ADD COLUMN invoice_id   INTEGER REFERENCES invoices(id)")
    except Exception:
        pass
    try:
        conn.execute("ALTER TABLE inventory_items ADD COLUMN item_name    TEXT")
    except Exception:
        pass
    try:
        conn.execute("ALTER TABLE inventory_items ADD COLUMN shade_number TEXT")
    except Exception:
        pass


def _m13_cost_price(conn):
    try:
        conn.execute("ALTER TABLE inventory_items ADD COLUMN cost_price REAL NOT NULL DEFAULT 0")
    except Exception:
        pass


def _m14_drop_item_unique_constraint(conn):
    """Remove UNIQUE(cloth_type, company_name, quality_number) so items with identical
    specs but different stock quantities can coexist as separate entries."""
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.executescript("""
        DROP TABLE IF EXISTS inventory_items_new;   -- left over if an earlier attempt stopped half way

        CREATE TABLE inventory_items_new (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            cloth_type      TEXT NOT NULL,
            company_name    TEXT NOT NULL,
            quality_number  TEXT NOT NULL DEFAULT '',
            unit_label      TEXT NOT NULL DEFAULT 'm',
            current_stock   REAL NOT NULL DEFAULT 0,
            min_stock_alert REAL NOT NULL DEFAULT 2,
            mrp             REAL NOT NULL DEFAULT 0,
            notes           TEXT,
            item_code       TEXT UNIQUE,
            supplier_id     INTEGER REFERENCES suppliers(id),
            created_at      TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes')),
            updated_at      TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes')),
            item_name       TEXT,
            shade_number    TEXT,
            invoice_id      INTEGER REFERENCES invoices(id),
            cost_price      REAL NOT NULL DEFAULT 0
        );

        INSERT INTO inventory_items_new
            (id, cloth_type, company_name, quality_number, unit_label,
             current_stock, min_stock_alert, mrp, notes, item_code,
             supplier_id, created_at, updated_at, item_name, shade_number,
             invoice_id, cost_price)
        SELECT id, cloth_type, company_name, quality_number, unit_label,
               current_stock, min_stock_alert, mrp, notes, item_code,
               supplier_id, created_at, updated_at, item_name, shade_number,
               invoice_id, cost_price
        FROM inventory_items;

        DROP TABLE inventory_items;
        ALTER TABLE inventory_items_new RENAME TO inventory_items;
    """)
    conn.execute("PRAGMA foreign_keys = ON")


def _m15_special_code(conn):
    try:
        conn.execute("ALTER TABLE inventory_items ADD COLUMN special_code TEXT")
    except Exception:
        pass


def _m16_institution_bills(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS institution_bills (
            id                    INTEGER PRIMARY KEY AUTOINCREMENT,
            bill_number           TEXT NOT NULL UNIQUE,
            company_name          TEXT NOT NULL,
            contact_person_name   TEXT NOT NULL,
            contact_person_mobile TEXT NOT NULL,
            bill_date             TEXT NOT NULL,
            subtotal              REAL NOT NULL DEFAULT 0,
            final_total           REAL NOT NULL DEFAULT 0,
            advance_paid          REAL NOT NULL DEFAULT 0,
            remaining             REAL NOT NULL DEFAULT 0,
            salesperson_name      TEXT NOT NULL DEFAULT '',
            payment_mode_type     TEXT NOT NULL,
            status                TEXT NOT NULL DEFAULT 'active',
            created_at            TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes')),
            updated_at            TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes'))
        );

        CREATE TABLE IF NOT EXISTS institution_bill_items (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            bill_id         INTEGER NOT NULL REFERENCES institution_bills(id) ON DELETE CASCADE,
            cloth_type      TEXT NOT NULL,
            company_name    TEXT NOT NULL,
            quality_number  TEXT,
            quantity_per_pc REAL NOT NULL,
            rate_per_m      REAL NOT NULL,
            no_of_pcs       INTEGER NOT NULL,
            total           REAL NOT NULL,
            created_at      TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes'))
        );

        CREATE TABLE IF NOT EXISTS institution_bill_payments (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            bill_id        INTEGER NOT NULL REFERENCES institution_bills(id) ON DELETE CASCADE,
            payment_method TEXT NOT NULL,
            amount         REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS inst_bill_number_seq (
            id       INTEGER PRIMARY KEY CHECK (id = 1),
            next_val INTEGER NOT NULL DEFAULT 0,
            fy       TEXT    NOT NULL DEFAULT ''
        );
    """)


def _m17_inst_item_stitching(conn):
    cols = {row[1] for row in conn.execute("PRAGMA table_info(institution_bill_items)").fetchall()}
    if "stitching_per_unit" not in cols:
        conn.execute(
            "ALTER TABLE institution_bill_items ADD COLUMN stitching_per_unit REAL NOT NULL DEFAULT 0"
        )


def _m18_inst_company_address(conn):
    cols = {row[1] for row in conn.execute("PRAGMA table_info(institution_bills)").fetchall()}
    if "company_address" not in cols:
        conn.execute(
            "ALTER TABLE institution_bills ADD COLUMN company_address TEXT NOT NULL DEFAULT ''"
        )


def _m28_inst_advance_percent(conn):
    cols = {row[1] for row in conn.execute("PRAGMA table_info(institution_bills)").fetchall()}
    if "advance_percent" not in cols:
        conn.execute(
            "ALTER TABLE institution_bills ADD COLUMN advance_percent REAL NOT NULL DEFAULT 70"
        )


def _m29_inst_company_gst(conn):
    cols = {row[1] for row in conn.execute("PRAGMA table_info(institution_bills)").fetchall()}
    if "company_gst_number" not in cols:
        conn.execute(
            "ALTER TABLE institution_bills ADD COLUMN company_gst_number TEXT NOT NULL DEFAULT ''"
        )


def _m30_inst_round_off(conn):
    cols = {row[1] for row in conn.execute("PRAGMA table_info(institution_bills)").fetchall()}
    if "round_off" not in cols:
        conn.execute(
            "ALTER TABLE institution_bills ADD COLUMN round_off REAL NOT NULL DEFAULT 0"
        )


def _m31_inst_item_code(conn):
    cols = {row[1] for row in conn.execute("PRAGMA table_info(institution_bill_items)").fetchall()}
    if "item_code" not in cols:
        conn.execute("ALTER TABLE institution_bill_items ADD COLUMN item_code TEXT")


def _m19_bill_payments_paid_at(conn):
    cols = {row[1] for row in conn.execute("PRAGMA table_info(bill_payments)").fetchall()}
    if "paid_at" not in cols:
        conn.execute("ALTER TABLE bill_payments ADD COLUMN paid_at TEXT")


def _m20_inst_bill_payments_paid_at(conn):
    cols = {row[1] for row in conn.execute("PRAGMA table_info(institution_bill_payments)").fetchall()}
    if "paid_at" not in cols:
        conn.execute("ALTER TABLE institution_bill_payments ADD COLUMN paid_at TEXT")


def _m21_loyalty_gifts(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS loyalty_gifts (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id INTEGER NOT NULL REFERENCES customers(id),
            tier        TEXT    NOT NULL,
            fy          TEXT    NOT NULL,
            bill_id     INTEGER REFERENCES bills(id),
            given_at    TEXT,
            given_by    TEXT,
            created_at  TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes')),
            UNIQUE(customer_id, tier, fy)
        )
    """)


def _m22_loyalty_settings(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS loyalty_settings (
            id      INTEGER PRIMARY KEY CHECK (id = 1),
            enabled INTEGER NOT NULL DEFAULT 1
        )
    """)
    conn.execute("INSERT OR IGNORE INTO loyalty_settings (id, enabled) VALUES (1, 1)")


def _m23_loyalty_cycles(conn):
    """Loyalty runs on a rolling 1-year cycle from an admin-chosen activation
    date rather than the government fiscal year. loyalty_cycles rows are
    immutable once created; loyalty_settings.activation_date is only used to
    seed the *next* cycle, so editing it never touches a cycle already
    running."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS loyalty_cycles (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            cycle_number INTEGER NOT NULL,
            start_date   TEXT NOT NULL,
            end_date     TEXT NOT NULL,
            created_at   TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes'))
        )
    """)

    cols = {row[1] for row in conn.execute("PRAGMA table_info(loyalty_settings)").fetchall()}
    if "activation_date" not in cols:
        conn.execute("ALTER TABLE loyalty_settings ADD COLUMN activation_date TEXT")

    gift_cols = {row[1] for row in conn.execute("PRAGMA table_info(loyalty_gifts)").fetchall()}
    if "cycle_id" not in gift_cols:
        conn.execute("DROP TABLE IF EXISTS loyalty_gifts_new")
        conn.execute("""
            CREATE TABLE loyalty_gifts_new (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_id INTEGER NOT NULL REFERENCES customers(id),
                tier        TEXT    NOT NULL,
                fy          TEXT    NOT NULL,
                cycle_id    INTEGER REFERENCES loyalty_cycles(id),
                bill_id     INTEGER REFERENCES bills(id),
                given_at    TEXT,
                given_by    TEXT,
                created_at  TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes')),
                UNIQUE(customer_id, tier, cycle_id)
            )
        """)
        conn.execute("""
            INSERT INTO loyalty_gifts_new
                (id, customer_id, tier, fy, cycle_id, bill_id, given_at, given_by, created_at)
            SELECT id, customer_id, tier, fy, NULL, bill_id, given_at, given_by, created_at
            FROM loyalty_gifts
        """)
        conn.execute("DROP TABLE loyalty_gifts")
        conn.execute("ALTER TABLE loyalty_gifts_new RENAME TO loyalty_gifts")


def _m24_loyalty_cycles_unique(conn):
    """Cycles are created lazily by get_current_cycle during request
    handling; two concurrent requests hitting a rollover could both insert
    the same cycle. These indexes make the second insert fail so the code
    can fall back to the row the winner created."""
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_loyalty_cycles_number ON loyalty_cycles(cycle_number)"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_loyalty_cycles_start ON loyalty_cycles(start_date)"
    )


def _m25_drop_loyalty_gifts_fy(conn):
    """Gifts are keyed by loyalty cycle (cycle_id) since _m23; the fy column
    was a leftover from the fiscal-year design and is no longer written."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(loyalty_gifts)").fetchall()}
    if "fy" in cols:
        conn.execute("ALTER TABLE loyalty_gifts DROP COLUMN fy")


def _m26_bill_search_indexes(conn):
    """Bill search/list and get_bill all join bill_items/bill_payments on
    bill_id with no index backing it, so SQLite rebuilds a throwaway
    covering index on every call. Indexing the FK columns removes that
    per-query cost; indexing bills.created_at lets the DESC listing order
    come straight off the index instead of a temp b-tree sort."""
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bill_items_bill_id ON bill_items(bill_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bill_payments_bill_id ON bill_payments(bill_id)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_inst_bill_items_bill_id ON institution_bill_items(bill_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_inst_bill_payments_bill_id ON institution_bill_payments(bill_id)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bills_created_at ON bills(created_at DESC)")


def _m27_bills_customer_id_index(conn):
    """bills.customer_id is scanned on every mobile-number lookup on the new
    bill screen (customer_summary) and on every bill creation (loyalty's
    get_cycle_spent sums a customer's bills for the active cycle) — both hit
    the full bills table with no index backing the join/filter."""
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bills_customer_id ON bills(customer_id)")


def _m32_tryon_photos(conn):
    """Mirror Try-On pictures saved from the tablet app. One row per
    (garment, inventory code): saving the same fabric in the same garment
    again replaces the earlier picture. `storage` is 'r2' or 'local' so a
    picture can be found again wherever it landed."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS tryon_photos (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            garment    TEXT NOT NULL,
            item_code  TEXT NOT NULL,
            storage    TEXT NOT NULL DEFAULT 'local',
            created_at TEXT DEFAULT (datetime('now', '+5 hours', '+30 minutes')),
            UNIQUE(garment, item_code)
        )
    """)


def _create_perf_indexes(conn):
    """Indexes for the queries that scan whole tables as the data grows. All are
    CREATE IF NOT EXISTS, so this is safe to run on every start.

      bills.bill_date            date-range search, analytics, the Excel export
      bills(customer_id, date)   loyalty: one customer's bills inside a cycle
      institution_bills.bill_date  the same date filters on the institution list
      inventory_transactions.item_id  an item's stock history, and the cascade when
                                 an item is deleted (otherwise a full table scan)
    """
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bills_bill_date ON bills(bill_date)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_bills_customer_date ON bills(customer_id, bill_date)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_inst_bills_bill_date ON institution_bills(bill_date)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_inventory_transactions_item_id "
        "ON inventory_transactions(item_id)"
    )


def _m33_performance_indexes(conn):
    _create_perf_indexes(conn)


def _m34_bills_notes(conn):
    cols = {row[1] for row in conn.execute("PRAGMA table_info(bills)").fetchall()}
    if "notes" not in cols:
        conn.execute("ALTER TABLE bills ADD COLUMN notes TEXT NOT NULL DEFAULT ''")


def _m35_inst_stock_deduction(conn):
    """Institution bills deduct inventory. `stock_tracked` marks bills saved since
    then: older ones never took stock, so editing one must not take or return any.
    `inventory_item_id` is the stock row a line was deducted from (NULL = none)."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(institution_bills)").fetchall()}
    if "stock_tracked" not in cols:
        conn.execute(
            "ALTER TABLE institution_bills ADD COLUMN stock_tracked INTEGER NOT NULL DEFAULT 0"
        )
    cols = {row[1] for row in conn.execute("PRAGMA table_info(institution_bill_items)").fetchall()}
    if "inventory_item_id" not in cols:
        conn.execute("ALTER TABLE institution_bill_items ADD COLUMN inventory_item_id INTEGER")


MIGRATIONS = [
    (1,  _m01_baseline_schema),
    (2,  _m02_bills_extra_columns),
    (3,  _m03_bill_items_rate_after_disc),
    (4,  _m04_bill_items_inventory_item_id),
    (5,  _m05_inventory_item_code),
    (6,  _m06_inventory_supplier_id),
    (7,  _m07_cloth_type_gift_accessories),
    (8,  _m08_bill_number_seq_fy),
    (9,  _m09_seed_defaults),
    (10, _m10_stitching_company_dropdown),
    (11, _m11_stitching_garment_types),
    (12, _m12_invoices_and_item_fields),
    (13, _m13_cost_price),
    (14, _m14_drop_item_unique_constraint),
    (15, _m15_special_code),
    (16, _m16_institution_bills),
    (17, _m17_inst_item_stitching),
    (18, _m18_inst_company_address),
    (19, _m19_bill_payments_paid_at),
    (20, _m20_inst_bill_payments_paid_at),
    (21, _m21_loyalty_gifts),
    (22, _m22_loyalty_settings),
    (23, _m23_loyalty_cycles),
    (24, _m24_loyalty_cycles_unique),
    (25, _m25_drop_loyalty_gifts_fy),
    (26, _m26_bill_search_indexes),
    (27, _m27_bills_customer_id_index),
    (28, _m28_inst_advance_percent),
    (29, _m29_inst_company_gst),
    (30, _m30_inst_round_off),
    (31, _m31_inst_item_code),
    (32, _m32_tryon_photos),
    (33, _m33_performance_indexes),
    (34, _m34_bills_notes),
    (35, _m35_inst_stock_deduction),
]


# ----------------------------------------------------------------
# Startup sync — runs every boot, always idempotent
# ----------------------------------------------------------------

def _sync_inst_bill_number_seq(conn):
    fy = current_fy()
    conn.execute(
        "INSERT OR IGNORE INTO inst_bill_number_seq (id, next_val, fy) VALUES (1, 0, ?)", (fy,)
    )
    conn.execute("UPDATE inst_bill_number_seq SET fy = ? WHERE id = 1 AND fy = ''", (fy,))
    conn.execute(
        "UPDATE inst_bill_number_seq SET next_val = MAX(next_val, "
        "(SELECT COALESCE(MAX(CAST(SUBSTR(bill_number, 6) AS INTEGER)), 0) "
        "FROM institution_bills WHERE bill_number LIKE ?)) "
        "WHERE id = 1",
        (f"INST-%/{fy}",),
    )


def _sync_bill_number_seq(conn):
    """Ensure the sequence row exists for the current FY and is ahead of the max bill number."""
    fy = current_fy()
    conn.execute(
        "INSERT OR IGNORE INTO bill_number_seq (id, next_val, fy) VALUES (1, 0, ?)", (fy,)
    )
    conn.execute("UPDATE bill_number_seq SET fy = ? WHERE id = 1 AND fy = ''", (fy,))
    conn.execute(
        "UPDATE bill_number_seq SET next_val = MAX(next_val, "
        "(SELECT COALESCE(MAX(CAST(SUBSTR(bill_number, 5) AS INTEGER)), 0) "
        "FROM bills WHERE bill_number LIKE ?)) "
        "WHERE id = 1",
        (f"SHN-%/{fy}",),
    )


# ----------------------------------------------------------------
# Running migrations safely
# ----------------------------------------------------------------

PRE_MIGRATION_BACKUPS_KEPT = 5


def _backup_before_migrating(conn, first_pending):
    """Copy billing.db aside before an upgrade changes its structure, so a bad
    migration can always be undone by putting the copy back. Uses SQLite's own
    backup (consistent even though the database is in WAL mode). A failure to back
    up is logged but does not stop the app from starting. Only the newest few
    copies are kept."""
    try:
        folder = os.path.join(os.path.dirname(os.path.abspath(_conn.DB_PATH)), "backups")
        os.makedirs(folder, exist_ok=True)
        stamp = ist_now().strftime("%Y%m%d-%H%M%S")
        dest_path = os.path.join(folder, f"billing_before_migration_v{first_pending}_{stamp}.db")
        dest = sqlite3.connect(dest_path)
        try:
            conn.backup(dest)
        finally:
            dest.close()
        old = sorted(glob.glob(os.path.join(folder, "billing_before_migration_*.db")))
        for path in old[:-PRE_MIGRATION_BACKUPS_KEPT]:
            try:
                os.remove(path)
            except OSError:
                pass
        log.warning("Backed up billing.db to %s before applying migration %s", dest_path, first_pending)
        return dest_path
    except Exception:
        log.exception("Could not back up billing.db before migrating - continuing without a copy")
        return None


def _apply_migration(conn, version, fn):
    """Run one migration and record it as applied in a single transaction: either
    both happen or neither does. Before this, a crash half way left some changes
    in place but the migration unrecorded, so the next start tried again and died
    on "duplicate column name" - the site would not come back up. (A migration that
    uses executescript() commits as it goes, so those are written to be re-runnable.)"""
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        fn(conn)
        _mark_applied(conn, version)
        conn.commit()
    except Exception:
        conn.rollback()
        raise


# ----------------------------------------------------------------
# init_db — called once at app startup
# ----------------------------------------------------------------

def init_db():
    conn = _open_connection()
    try:
        is_new = _ensure_schema_version_table(conn)

        if is_new:
            # First time running with the migration system on an existing database:
            # stamp all migrations as applied without re-running them.
            bills_exists = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='bills'"
            ).fetchone()
            if bills_exists:
                for version, _ in MIGRATIONS:
                    _mark_applied(conn, version)
                _create_perf_indexes(conn)       # stamped as applied, so make sure they exist
                _sync_bill_number_seq(conn)
                conn.commit()
                return

        applied = _applied_versions(conn)
        pending = [(version, fn) for version, fn in MIGRATIONS if version not in applied]
        if pending and applied:
            # an existing database is about to be upgraded: keep a copy first
            conn.commit()
            _backup_before_migrating(conn, pending[0][0])
        for version, fn in pending:
            _apply_migration(conn, version, fn)

        _sync_bill_number_seq(conn)
        _sync_inst_bill_number_seq(conn)
        conn.commit()
    finally:
        conn.close()


# ----------------------------------------------------------------
# Seed helpers (called by _m09_seed_defaults)
# ----------------------------------------------------------------

def _seed_cloth_types(conn):
    # No "already has rows" shortcut: on a brand-new database migration 7 has
    # already inserted Gift Sets and Accessories by the time this runs, so such a
    # check made a fresh install end up with only those two types. INSERT OR
    # IGNORE (normalized_name is UNIQUE) makes re-seeding harmless, and this only
    # ever runs once per database (migration 9).
    conn.executemany(
        "INSERT OR IGNORE INTO cloth_types (type_name, normalized_name, is_default, has_company)"
        " VALUES (?, ?, ?, ?)",
        [
            ("Shirting",    "shirting",    1, 1),
            ("Suiting",     "suiting",     1, 1),
            ("Readymade",   "readymade",   1, 1),
            ("Stitching",   "stitching",   1, 1),
            ("Gift Sets",   "gift sets",   1, 1),
            ("Accessories", "accessories", 1, 1),
        ],
    )


def _seed_companies(conn):
    if conn.execute("SELECT COUNT(*) as cnt FROM companies").fetchone()["cnt"] > 0:
        return
    defaults = [
        ("Shirting",  "Monti"),
        ("Shirting",  "Raymonds"),
        ("Shirting",  "Arvind"),
        ("Suiting",   "Raymond"),
        ("Suiting",   "Siyarams"),
        ("Suiting",   "Mayur"),
        ("Suiting",   "Augustus"),
        ("Readymade", "Shubh"),
        ("Stitching", "Pant"),
        ("Stitching", "Shirt"),
        ("Stitching", "Suit"),
        ("Stitching", "Blazer"),
        ("Stitching", "Kurta"),
        ("Stitching", "Pyjama"),
        ("Stitching", "Jacket"),
    ]
    conn.executemany(
        "INSERT OR IGNORE INTO companies"
        " (cloth_type, company_name, normalized_company_name, is_default) VALUES (?, ?, ?, 1)",
        [(ct, name, name.strip().lower()) for ct, name in defaults],
    )


def _seed_salespersons(conn):
    conn.executemany(
        "INSERT OR IGNORE INTO salespersons (name, normalized_name, is_default) VALUES (?, ?, 1)",
        [("Self", "self"), ("Geetesh", "geetesh")],
    )
