"""Download the 9 Olist CSVs (pinned commit), build data/olist.duckdb, verify."""
from __future__ import annotations

import sys
import urllib.request
from pathlib import Path

import duckdb

COMMIT = "d9e49802f3e92d09ee94ab9ccc5e457f207a8959"
BASE = f"https://raw.githubusercontent.com/olist/work-at-olist-data/{COMMIT}/datasets"
DATA = Path(__file__).resolve().parent
RAW, DB = DATA / "raw", DATA / "olist.duckdb"

S, I, TS, M = "VARCHAR", "INTEGER", "TIMESTAMP", "DECIMAL(10,2)"

# table: (csv name, columns in file order). Zip prefixes stay text: leading zeros.
TABLES: dict[str, tuple[str, dict[str, str]]] = {
    "customers": ("olist_customers_dataset", {
        "customer_id": S, "customer_unique_id": S, "customer_zip_code_prefix": S,
        "customer_city": S, "customer_state": S}),
    "orders": ("olist_orders_dataset", {
        "order_id": S, "customer_id": S, "order_status": S,
        "order_purchase_timestamp": TS, "order_approved_at": TS,
        "order_delivered_carrier_date": TS, "order_delivered_customer_date": TS,
        "order_estimated_delivery_date": TS}),
    "order_items": ("olist_order_items_dataset", {
        "order_id": S, "order_item_id": I, "product_id": S, "seller_id": S,
        "shipping_limit_date": TS, "price": M, "freight_value": M}),
    "order_payments": ("olist_order_payments_dataset", {
        "order_id": S, "payment_sequential": I, "payment_type": S,
        "payment_installments": I, "payment_value": M}),
    "order_reviews": ("olist_order_reviews_dataset", {
        "review_id": S, "order_id": S, "review_score": I,
        "review_comment_title": S, "review_comment_message": S,
        "review_creation_date": TS, "review_answer_timestamp": TS}),
    "products": ("olist_products_dataset", {
        "product_id": S, "product_category_name": S, "product_name_lenght": I,
        "product_description_lenght": I, "product_photos_qty": I,
        "product_weight_g": I, "product_length_cm": I, "product_height_cm": I,
        "product_width_cm": I}),
    "sellers": ("olist_sellers_dataset", {
        "seller_id": S, "seller_zip_code_prefix": S, "seller_city": S,
        "seller_state": S}),
    "geolocation": ("olist_geolocation_dataset", {
        "geolocation_zip_code_prefix": S, "geolocation_lat": "DOUBLE",
        "geolocation_lng": "DOUBLE", "geolocation_city": S,
        "geolocation_state": S}),
    "category_translation": ("product_category_name_translation", {
        "product_category_name": S, "product_category_name_english": S}),
}

ROW_COUNTS = {
    "customers": 99441, "orders": 99441, "order_items": 112650,
    "order_payments": 103886, "order_reviews": 99224, "products": 32951,
    "sellers": 3095, "geolocation": 1000163, "category_translation": 71,
}

LATE = """order_status = 'delivered' AND order_delivered_customer_date IS NOT NULL
  AND order_estimated_delivery_date IS NOT NULL"""

# name: (expected, SQL returning one value)
TRAPS: dict[str, tuple[object, str]] = {
    "orders with several items": (9803,
        "SELECT count(*) FROM (SELECT order_id FROM order_items GROUP BY 1 HAVING count(*) > 1)"),
    "orders with several payments": (2961,
        "SELECT count(*) FROM (SELECT order_id FROM order_payments GROUP BY 1 HAVING count(*) > 1)"),
    "orders with several reviews": (547,
        "SELECT count(*) FROM (SELECT order_id FROM order_reviews GROUP BY 1 HAVING count(*) > 1)"),
    "orders without items": (775,
        "SELECT count(*) FROM orders ANTI JOIN order_items USING (order_id)"),
    "unique customers": (96096,
        "SELECT count(DISTINCT customer_unique_id) FROM customers"),
    "delivered, no delivery date": (8,
        "SELECT count(*) FROM orders WHERE order_status = 'delivered' AND order_delivered_customer_date IS NULL"),
    "canceled, has delivery date": (6,
        "SELECT count(*) FROM orders WHERE order_status = 'canceled' AND order_delivered_customer_date IS NOT NULL"),
    "products without category": (610,
        "SELECT count(*) FROM products WHERE product_category_name IS NULL"),
    "products without translation": (13,
        """SELECT count(*) FROM products p ANTI JOIN category_translation t USING (product_category_name)
           WHERE p.product_category_name IS NOT NULL"""),
    "late orders (locked definition)": (None,
        f"""SELECT count(*) FROM orders WHERE {LATE}
            AND CAST(order_delivered_customer_date AS DATE) > CAST(order_estimated_delivery_date AS DATE)"""),
    "revenue (locked, all time)": (None,
        """SELECT sum(oi.price) FROM order_items oi JOIN orders o USING (order_id)
           WHERE o.order_status = 'delivered'"""),
}


def download() -> None:
    RAW.mkdir(parents=True, exist_ok=True)
    for name, _ in TABLES.values():
        dest = RAW / f"{name}.csv"
        if dest.exists():
            continue
        print(f"downloading {dest.name}")
        part = dest.with_suffix(".part")
        urllib.request.urlretrieve(f"{BASE}/{dest.name}", part)
        part.replace(dest)


def build(target: Path) -> None:
    target.unlink(missing_ok=True)
    with duckdb.connect(str(target)) as con:
        for table, (name, cols) in TABLES.items():
            path = RAW / f"{name}.csv"
            with path.open(encoding="utf-8-sig") as f:  # translation file has a BOM
                header = f.readline().strip().replace('"', "").split(",")
            if header != list(cols):
                raise ValueError(f"{path.name}: unexpected header {header}")
            con.execute(f"CREATE TABLE {table} ({', '.join(f'{c} {t}' for c, t in cols.items())})")
            con.execute(f"INSERT INTO {table} SELECT * FROM read_csv(?, header=true, columns={cols!r})", [str(path)])


def verify(path: Path) -> bool:
    ok = True
    with duckdb.connect(str(path), read_only=True) as con:
        checks = [(f"rows: {t}", n, f"SELECT count(*) FROM {t}") for t, n in ROW_COUNTS.items()]
        checks += [(k, exp, sql) for k, (exp, sql) in TRAPS.items()]
        for label, expected, sql in checks:
            got = con.execute(sql).fetchone()[0]
            status = "info" if expected is None else ("ok" if got == expected else "FAIL")
            ok &= status != "FAIL"
            print(f"{status:4}  {label:34} {got}")
    return ok


def main() -> int:
    download()
    tmp = DB.with_suffix(".building.duckdb")
    build(tmp)
    if not verify(tmp):
        print(f"Verification failed; {DB.name} left unchanged.")
        return 1
    tmp.replace(DB)
    print(f"built {DB}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
