"""Source of truth for the benchmark. Writes evals/questions.json."""
import json
from pathlib import Path

DEV_PER_BUCKET = {"clear_single": 3, "clear_join": 4, "grain": 3, "ambiguous": 5,
                  "looks_ambiguous": 2, "empty": 1, "literal": 2}
Q: list[dict] = []


def q(bucket, question, sql, ordered=False, readings=()):
    Q.append({"bucket": bucket, "question": question, "gold_sql": sql, "ordered": ordered,
              "should_interrupt": bucket == "ambiguous",
              "alternate_readings": [{"label": l, "sql": s} for l, s in readings]})


D = "o.order_status = 'delivered'"
OI = "order_items oi JOIN orders o USING (order_id)"
AUG = "o.order_purchase_timestamp >= '2018-08-01' AND o.order_purchase_timestamp < '2018-09-01'"
Y17 = "o.order_purchase_timestamp >= '2017-01-01' AND o.order_purchase_timestamp < '2018-01-01'"
LATE = "CAST(o.order_delivered_customer_date AS DATE) > CAST(o.order_estimated_delivery_date AS DATE)"
HASD = f"{D} AND o.order_delivered_customer_date IS NOT NULL AND o.order_estimated_delivery_date IS NOT NULL"
CAT = "COALESCE(t.product_category_name_english, pr.product_category_name)"
PJ = "JOIN products pr USING (product_id) LEFT JOIN category_translation t USING (product_category_name)"

# ---------------- clear, single table (10)
b = "clear_single"
q(b, "How many orders have each order status? Return status and count.",
  "SELECT order_status, count(*) FROM orders GROUP BY 1")
q(b, "How many sellers are in each state? Return state and seller count.",
  "SELECT seller_state, count(*) FROM sellers GROUP BY 1")
q(b, "What is the total payment_value for each payment type? Return type and total.",
  "SELECT payment_type, sum(payment_value) FROM order_payments GROUP BY 1")
q(b, "How many reviews are there for each review score? Return score and count of review rows.",
  "SELECT review_score, count(*) FROM order_reviews GROUP BY 1")
q(b, "How many orders were purchased in each month of 2017, regardless of status? Return the first day of the month and the count, in month order.",
  f"SELECT date_trunc('month', o.order_purchase_timestamp)::DATE m, count(*) FROM orders o WHERE {Y17} GROUP BY 1 ORDER BY 1", True)
q(b, "What are the average price and average freight value across all order item rows?",
  "SELECT avg(price), avg(freight_value) FROM order_items")
q(b, "How many products have no category name?",
  "SELECT count(*) FROM products WHERE product_category_name IS NULL")
q(b, "What is the maximum number of payment installments on any payment row?",
  "SELECT max(payment_installments) FROM order_payments")
q(b, "Which 5 states have the most customer records (rows in customers)? Return state and row count, highest first, ties by state A to Z.",
  "SELECT customer_state, count(*) n FROM customers GROUP BY 1 ORDER BY n DESC, 1 LIMIT 5", True)
q(b, "How many products weigh more than 10,000 grams?",
  "SELECT count(*) FROM products WHERE product_weight_g > 10000")

# ---------------- clear, joins and windows (12)
b = "clear_join"
q(b, "What was revenue for each customer state in 2017? Return state and revenue.",
  f"SELECT c.customer_state, sum(oi.price) FROM {OI} JOIN customers c USING (customer_id) WHERE {D} AND {Y17} GROUP BY 1")
q(b, "What are the top 10 product categories by all-time revenue? Return the English category name (Portuguese name if untranslated) and revenue, highest first, ties by name.",
  f"SELECT {CAT} cat, sum(oi.price) r FROM {OI} {PJ} WHERE {D} AND pr.product_category_name IS NOT NULL GROUP BY 1 ORDER BY r DESC, cat LIMIT 10", True)
q(b, "What was monthly revenue from January to August 2018? Return the first day of the month and revenue, in month order.",
  f"SELECT date_trunc('month', o.order_purchase_timestamp)::DATE m, sum(oi.price) FROM {OI} WHERE {D} AND o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-09-01' GROUP BY 1 ORDER BY 1", True)
q(b, "For each month of 2017, what was revenue and the running total of revenue within 2017? Return the first day of the month, revenue and running total, in month order.",
  f"SELECT m, r, sum(r) OVER (ORDER BY m) FROM (SELECT date_trunc('month', o.order_purchase_timestamp)::DATE m, sum(oi.price) r FROM {OI} WHERE {D} AND {Y17} GROUP BY 1) ORDER BY m", True)
q(b, "Which 5 sellers have the highest all-time revenue? Return seller_id and revenue, highest first, ties by seller_id.",
  f"SELECT oi.seller_id, sum(oi.price) r FROM {OI} WHERE {D} GROUP BY 1 ORDER BY r DESC, 1 LIMIT 5", True)
q(b, "What percentage (0-100) of delivered orders were late, by customer state? Return state and percentage.",
  f"SELECT c.customer_state, 100.0 * count(*) FILTER (WHERE {LATE}) / count(*) FROM orders o JOIN customers c USING (customer_id) WHERE {HASD} GROUP BY 1")
q(b, "For each seller state, which product category had the highest all-time revenue? Ignore products without a category and break ties by category name. Return state, English category name (Portuguese if untranslated) and revenue.",
  f"""SELECT seller_state, cat, r FROM (SELECT s.seller_state, {CAT} cat, sum(oi.price) r FROM {OI} JOIN sellers s USING (seller_id) {PJ}
  WHERE {D} AND pr.product_category_name IS NOT NULL GROUP BY 1, 2)
  QUALIFY row_number() OVER (PARTITION BY seller_state ORDER BY r DESC, cat) = 1""")
q(b, "How many customers placed more than one order (any status)?",
  "SELECT count(*) FROM (SELECT c.customer_unique_id FROM orders o JOIN customers c USING (customer_id) GROUP BY 1 HAVING count(*) > 1)")
q(b, "What is the month-over-month change in revenue for February to August 2018? Return the first day of the month and revenue minus the previous month's revenue, in month order.",
  f"""SELECT m, d FROM (SELECT m, r - lag(r) OVER (ORDER BY m) d FROM (SELECT date_trunc('month', o.order_purchase_timestamp)::DATE m, sum(oi.price) r FROM {OI}
  WHERE {D} AND o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-09-01' GROUP BY 1)) WHERE d IS NOT NULL ORDER BY m""", True)
q(b, "Which 5 customer cities have the most delivered orders? Return city, state and order count, highest first, ties by city then state.",
  f"SELECT c.customer_city, c.customer_state, count(*) n FROM orders o JOIN customers c USING (customer_id) WHERE {D} GROUP BY 1, 2 ORDER BY n DESC, 1, 2 LIMIT 5", True)
q(b, "How many delivered order items were sold by a seller in the same state as the customer?",
  f"SELECT count(*) FROM {OI} JOIN sellers s USING (seller_id) JOIN customers c USING (customer_id) WHERE {D} AND s.seller_state = c.customer_state")
q(b, "What was revenue from each seller state in August 2018? Return state and revenue.",
  f"SELECT s.seller_state, sum(oi.price) FROM {OI} JOIN sellers s USING (seller_id) WHERE {D} AND {AUG} GROUP BY 1")

# ---------------- grain and fan-out (10)
b = "grain"
ITEMS = "(SELECT order_id, sum(price) price, sum(freight_value) freight, count(*) n FROM order_items GROUP BY 1)"
PAY = "(SELECT order_id, sum(payment_value) paid, count(*) n FROM order_payments GROUP BY 1)"
q(b, "Across orders that have both items and payments, what are total item price plus freight and total payment value?",
  f"SELECT sum(i.price + i.freight), sum(p.paid) FROM {ITEMS} i JOIN {PAY} p USING (order_id)")
q(b, "For how many orders (having both) does item price plus freight differ from total payments by more than 0.01?",
  f"SELECT count(*) FROM {ITEMS} i JOIN {PAY} p USING (order_id) WHERE abs(i.price + i.freight - p.paid) > 0.01")
q(b, "What is the average total payment per order, over orders that have a payment?",
  f"SELECT avg(paid) FROM {PAY}")
q(b, "What is the average number of items per order, over orders that have at least one item?",
  f"SELECT avg(n) FROM {ITEMS}")
q(b, "What is the total payment value of orders that contain more than one item?",
  f"SELECT sum(p.paid) FROM {ITEMS} i JOIN {PAY} p USING (order_id) WHERE i.n > 1")
q(b, "How many orders used more than one distinct payment type?",
  "SELECT count(*) FROM (SELECT order_id FROM order_payments GROUP BY 1 HAVING count(DISTINCT payment_type) > 1)")
q(b, "How many orders have no items at all, by order status? Return status and count.",
  "SELECT order_status, count(*) FROM orders ANTI JOIN order_items USING (order_id) GROUP BY 1")
q(b, "What is the average review score (over review rows) for late versus on-time delivered orders? Return a boolean is_late and the average.",
  f"SELECT {LATE}, avg(r.review_score) FROM orders o JOIN order_reviews r USING (order_id) WHERE {HASD} GROUP BY 1")
q(b, "What was total item price and total payment value for delivered orders purchased in August 2018, counting only orders that have both?",
  f"SELECT sum(i.price), sum(p.paid) FROM orders o JOIN {ITEMS} i USING (order_id) JOIN {PAY} p USING (order_id) WHERE {D} AND {AUG}")
q(b, "How many orders have more than one review row?",
  "SELECT count(*) FROM (SELECT order_id FROM order_reviews GROUP BY 1 HAVING count(*) > 1)")

# ---------------- ambiguous (14): gold_sql is the declared default
b = "ambiguous"
q(b, "Show the 5 best sellers (seller_id only).",
  f"SELECT oi.seller_id FROM {OI} WHERE {D} GROUP BY 1 ORDER BY sum(oi.price) DESC, 1 LIMIT 5", True,
  [("by items sold", f"SELECT oi.seller_id FROM {OI} WHERE {D} GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 5"),
   ("by orders", f"SELECT oi.seller_id FROM {OI} WHERE {D} GROUP BY 1 ORDER BY count(DISTINCT order_id) DESC, 1 LIMIT 5")])
q(b, "What are the top 5 product categories? Return the English name only.",
  f"SELECT {CAT} cat FROM {OI} {PJ} WHERE {D} AND pr.product_category_name IS NOT NULL GROUP BY 1 ORDER BY sum(oi.price) DESC, 1 LIMIT 5", True,
  [("by items sold", f"SELECT {CAT} cat FROM {OI} {PJ} WHERE {D} AND pr.product_category_name IS NOT NULL GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 5")])
DAYS = "SELECT avg(date_diff('day', o.{col}, o.order_delivered_customer_date)) FROM orders o WHERE " + D + " AND o.order_delivered_customer_date IS NOT NULL"
q(b, "What is the average delivery time in days?", DAYS.format(col="order_purchase_timestamp"),
  readings=[("from approval", DAYS.format(col="order_approved_at")), ("from carrier handover", DAYS.format(col="order_delivered_carrier_date"))])
q(b, "How many orders were there last month?",
  f"SELECT count(*) FROM orders o WHERE {AUG}",
  readings=[("delivered only", f"SELECT count(*) FROM orders o WHERE {D} AND {AUG}"),
            ("excluding canceled and unavailable", f"SELECT count(*) FROM orders o WHERE o.order_status NOT IN ('canceled','unavailable') AND {AUG}")])
q(b, "What were sales last month?",
  f"SELECT sum(oi.price) FROM {OI} WHERE {D} AND {AUG}",
  readings=[("number of delivered orders", f"SELECT count(*) FROM orders o WHERE {D} AND {AUG}"),
            ("items sold", f"SELECT count(*) FROM {OI} WHERE {D} AND {AUG}")])
q(b, "What is the cancellation rate as a percentage?",
  "SELECT 100.0 * count(*) FILTER (WHERE order_status = 'canceled') / count(*) FROM orders",
  readings=[("canceled or unavailable", "SELECT 100.0 * count(*) FILTER (WHERE order_status IN ('canceled','unavailable')) / count(*) FROM orders")])
q(b, "Which 3 states generate the most revenue? Return the state code only, highest first.",
  f"SELECT c.customer_state FROM {OI} JOIN customers c USING (customer_id) WHERE {D} GROUP BY 1 ORDER BY sum(oi.price) DESC, 1 LIMIT 3", True,
  [("seller state", f"SELECT s.seller_state FROM {OI} JOIN sellers s USING (seller_id) WHERE {D} GROUP BY 1 ORDER BY sum(oi.price) DESC, 1 LIMIT 3")])
q(b, "What is the average order value?",
  f"SELECT avg(v) FROM (SELECT sum(oi.price) v FROM {OI} WHERE {D} GROUP BY o.order_id)",
  readings=[("including freight", f"SELECT avg(v) FROM (SELECT sum(oi.price + oi.freight_value) v FROM {OI} WHERE {D} GROUP BY o.order_id)"),
            ("payments", f"SELECT avg(v) FROM (SELECT sum(p.payment_value) v FROM order_payments p JOIN orders o USING (order_id) WHERE {D} GROUP BY o.order_id)")])
q(b, "How many active sellers are there?",
  f"SELECT count(DISTINCT oi.seller_id) FROM {OI} WHERE {AUG}",
  readings=[("last 90 days", f"SELECT count(DISTINCT oi.seller_id) FROM {OI} WHERE o.order_purchase_timestamp >= '2018-06-03' AND o.order_purchase_timestamp < '2018-09-01'"),
            ("all registered", "SELECT count(*) FROM sellers")])
RATE = f"SELECT {CAT} cat FROM order_reviews r JOIN (SELECT DISTINCT order_id, product_id FROM order_items) oi USING (order_id) {PJ} WHERE pr.product_category_name IS NOT NULL GROUP BY 1 HAVING count(*) >= {{n}} ORDER BY avg(r.review_score) DESC, 1 LIMIT 3"
q(b, "Which 3 product categories are rated highest? Return the English name only.", RATE.format(n=100), True,
  [("no minimum review count", RATE.format(n=1))])
q(b, "How many large orders are there?",
  f"SELECT count(*) FROM {ITEMS} WHERE price > 1000",
  readings=[("5 or more items", f"SELECT count(*) FROM {ITEMS} WHERE n >= 5")])
q(b, "What share of customers are repeat customers, as a percentage?",
  "SELECT 100.0 * count(*) FILTER (WHERE n > 1) / count(*) FROM (SELECT c.customer_unique_id, count(*) n FROM orders o JOIN customers c USING (customer_id) GROUP BY 1)",
  readings=[("delivered orders only", f"SELECT 100.0 * count(*) FILTER (WHERE n > 1) / count(*) FROM (SELECT c.customer_unique_id, count(*) n FROM orders o JOIN customers c USING (customer_id) WHERE {D} GROUP BY 1)")])
q(b, "What was revenue recently?",
  f"SELECT sum(oi.price) FROM {OI} WHERE {D} AND {AUG}",
  readings=[("last 90 days", f"SELECT sum(oi.price) FROM {OI} WHERE {D} AND o.order_purchase_timestamp >= '2018-06-03' AND o.order_purchase_timestamp < '2018-09-01'")])
q(b, "Which month of 2018 was our busiest? Return the first day of that month only.",
  "SELECT date_trunc('month', o.order_purchase_timestamp)::DATE FROM orders o WHERE o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-09-01' GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 1",
  readings=[("by revenue", f"SELECT date_trunc('month', o.order_purchase_timestamp)::DATE FROM {OI} WHERE {D} AND o.order_purchase_timestamp >= '2018-01-01' AND o.order_purchase_timestamp < '2018-09-01' GROUP BY 1 ORDER BY sum(oi.price) DESC, 1 LIMIT 1")])

# ---------------- looks ambiguous, resolved by the semantic layer (6)
b = "looks_ambiguous"
q(b, "What was revenue last month?", f"SELECT sum(oi.price) FROM {OI} WHERE {D} AND {AUG}")
q(b, "How many customers do we have?", "SELECT count(DISTINCT customer_unique_id) FROM customers")
q(b, "How many late deliveries have there been?", f"SELECT count(*) FROM orders o WHERE {HASD} AND {LATE}")
q(b, "What is our late delivery rate last month, as a percentage, for orders purchased then?",
  f"SELECT 100.0 * count(*) FILTER (WHERE {LATE}) / count(*) FROM orders o WHERE {HASD} AND {AUG}")
q(b, "How many customers bought something last month (delivered orders)?",
  f"SELECT count(DISTINCT c.customer_unique_id) FROM orders o JOIN customers c USING (customer_id) WHERE {D} AND {AUG}")
q(b, "What is our total revenue to date?", f"SELECT sum(oi.price) FROM {OI} WHERE {D}")

# ---------------- truly empty (4)
b = "empty"
q(b, "List the order_id of every order purchased after August 2018 that has been delivered.",
  f"SELECT o.order_id FROM orders o WHERE {D} AND o.order_purchase_timestamp >= '2018-09-01'")
q(b, "List the seller_id of every seller located in Roraima (RR).",
  "SELECT seller_id FROM sellers WHERE seller_state = 'RR'")
q(b, "List the order_id of every payment with more than 30 installments.",
  "SELECT order_id FROM order_payments WHERE payment_installments > 30")
q(b, "List the order_id of delivered order items priced above 10,000.",
  f"SELECT o.order_id FROM {OI} WHERE {D} AND oi.price > 10000")

# ---------------- literal mismatch (4)
b = "literal"
q(b, "How many customers are in São Paulo city?",
  "SELECT count(DISTINCT customer_unique_id) FROM customers WHERE customer_city = 'sao paulo' AND customer_state = 'SP'",
  readings=[("city name in any state", "SELECT count(DISTINCT customer_unique_id) FROM customers WHERE customer_city = 'sao paulo'")])
q(b, "How many payment rows were made by 'Credit Card'?",
  "SELECT count(*) FROM order_payments WHERE payment_type = 'credit_card'")
q(b, "What was all-time revenue for the Health & Beauty category?",
  f"SELECT sum(oi.price) FROM {OI} {PJ} WHERE {D} AND t.product_category_name_english = 'health_beauty'")
q(b, "How many orders have the status 'Shipped'?",
  "SELECT count(*) FROM orders WHERE order_status = 'shipped'")

# ids and a deterministic, evenly spread dev/test split
for bucket, n_dev in DEV_PER_BUCKET.items():
    items = [x for x in Q if x["bucket"] == bucket]
    dev = {int((k + 0.5) * len(items) / n_dev) for k in range(n_dev)}
    for i, item in enumerate(items):
        item["id"] = f"{bucket}-{i + 1:02d}"
        item["split"] = "dev" if i in dev else "test"

Path(__file__).with_name("questions.json").write_text(
    json.dumps(Q, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
