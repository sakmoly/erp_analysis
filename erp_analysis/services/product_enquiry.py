"""Read-only product queries. The caller provides a verified access context."""
from decimal import Decimal, ROUND_CEILING

import frappe

from erp_analysis.permissions.access_profile import (
	resolve_warehouse_scope, si_territory_sql, warehouse_sql,
)


def text(value, maximum=140):
	if not isinstance(value, str) or not 0 < len(value.strip()) <= maximum:
		frappe.throw(f"Enter between 1 and {maximum} characters.")
	return value.strip()


def page(offset):
	try:
		n = int(offset or 0)
	except (TypeError, ValueError):
		n = -1
	if not 0 <= n <= 100000:
		frappe.throw("Invalid page.")
	return n


def search(query, offset=0):
	query = text(query)
	offset = page(offset)
	# Code and barcode lookups should not scan every description in a large catalogue.
	if not offset:
		exact = frappe.db.sql("""
			SELECT item_code, item_name, brand, stock_uom, 1 AS exact_match
			FROM tabItem WHERE disabled = 0 AND has_variants = 0
			AND (item_code = %s OR name IN (SELECT parent FROM `tabItem Barcode`
				WHERE barcode = %s AND parenttype = 'Item'))
			ORDER BY item_code LIMIT 16
		""", [query, query], as_dict=True)
		if len(exact) == 1:
			return {"items": exact, "next_offset": None}
	terms = query.split()
	if len(terms) > 12:
		frappe.throw("Use up to 12 search terms.")
	# Match every word, in any order. LOCATE treats % and _ literally.
	columns = "CONCAT_WS(' ', i.item_code, i.item_name, i.brand, i.description)"
	match = " AND ".join(f"LOCATE(%s, {columns}) > 0" for _ in terms)
	rows = frappe.db.sql(f"""
		SELECT i.item_code, i.item_name, i.brand, i.stock_uom,
			(i.item_code = %s OR bc.parent IS NOT NULL) AS exact_match
		FROM tabItem i
		LEFT JOIN (SELECT DISTINCT parent FROM `tabItem Barcode`
			WHERE barcode = %s AND parenttype = 'Item') bc ON bc.parent = i.name
		WHERE i.disabled = 0 AND i.has_variants = 0
			AND (i.item_code = %s OR bc.parent IS NOT NULL OR ({match}))
		ORDER BY exact_match DESC, (i.item_name = %s) DESC, i.item_code
		LIMIT 16 OFFSET %s
	""", [query, query, query, *terms, query, offset], as_dict=True)
	return {"items": rows[:15], "next_offset": offset + 15 if len(rows) > 15 else None}


def stock(company, code, include_cost):
	scope = resolve_warehouse_scope(company=company)
	if scope == []:
		return []
	clause, values = warehouse_sql(scope)
	cost = ", b.valuation_rate" if include_cost else ""
	return frappe.db.sql(f"""
		SELECT b.warehouse, b.actual_qty, b.reserved_qty,
			(b.actual_qty - b.reserved_qty) AS unreserved_qty {cost}
		FROM tabBin b JOIN tabWarehouse w ON w.name = b.warehouse
		WHERE w.company = %s AND b.item_code = %s AND w.disabled = 0 {clause}
		ORDER BY b.actual_qty DESC, b.warehouse
	""", [company, code, *values], as_dict=True)


def transactions(ctx, code, *, sales, customer=None, offset=0):
	"""Base currency and stock UOM for comparison, original price and UOM for audit."""
	company = ctx["company"]
	if sales:
		doctype = "Sales Invoice"
		scope = ctx["view_territory_scope"]
		clause, values = si_territory_sql(scope, "p.territory")
		fields = "p.customer, p.customer_name"
		if customer:
			clause += " AND p.customer = %s"
			values.append(text(customer))
	else:
		doctype = "Purchase Receipt"
		scope = resolve_warehouse_scope(company=company)
		clause, values = warehouse_sql(scope, "d.warehouse")
		# ERPNext receipt valuation includes allocated landed costs. Never add them twice.
		fields = """p.supplier, p.supplier_name, d.warehouse,
			d.valuation_rate AS receipt_valuation,
			d.landed_cost_voucher_amount / NULLIF(d.stock_qty, 0) AS voucher_cost_per_unit"""
	if scope == []:
		return []
	return frappe.db.sql(f"""
		SELECT p.name AS document, p.posting_date, p.posting_time, p.currency,
			d.qty, d.uom, d.net_rate, d.stock_qty, d.stock_uom,
			d.base_net_amount / NULLIF(d.stock_qty, 0) AS unit_net, {fields}
		FROM `tab{doctype}` p JOIN `tab{doctype} Item` d ON d.parent = p.name
		WHERE p.company = %s AND p.docstatus = 1 AND p.is_return = 0
			AND d.item_code = %s AND d.stock_qty > 0 {clause}
		ORDER BY p.posting_date DESC, p.posting_time DESC, p.creation DESC, p.name DESC, d.idx DESC
		LIMIT 11 OFFSET %s
	""", [company, code, *values, page(offset)], as_dict=True)


def prices(code):
	today = frappe.utils.today()
	return frappe.db.sql("""
		SELECT ip.price_list, ip.price_list_rate, ip.currency, ip.uom, ip.valid_upto
		FROM `tabItem Price` ip JOIN `tabPrice List` pl ON pl.name = ip.price_list
		WHERE ip.item_code = %s AND pl.enabled = 1 AND pl.selling = 1
			AND COALESCE(ip.customer, '') = '' AND COALESCE(ip.supplier, '') = ''
			AND COALESCE(ip.batch_no, '') = ''
			AND (ip.valid_from IS NULL OR ip.valid_from <= %s)
			AND (ip.valid_upto IS NULL OR ip.valid_upto >= %s)
		ORDER BY ip.price_list, ip.valid_from DESC, ip.name LIMIT 25
	""", [code, today, today], as_dict=True)


def margin(cost, price=None, target=None):
	"""Estimate from last receipt valuation, in company currency per stock unit."""
	if cost is None or Decimal(str(cost)) <= 0:
		frappe.throw("A positive receipt valuation is required.")
	cost = Decimal(str(cost))
	if (price is None) == (target is None):
		frappe.throw("Provide a price or a target margin.")
	try:
		value = Decimal(str(price if price is not None else target))
	except ArithmeticError:
		frappe.throw("Invalid number.")
	if not value.is_finite() or not 0 <= value <= 10**12 or (price is not None and value == 0):
		frappe.throw("Invalid number.")
	if target is not None:
		if value >= 100:
			frappe.throw("Target margin must be below 100%.")
		value = (cost * 100 / (100 - value)).quantize(Decimal("0.01"), rounding=ROUND_CEILING)
	return {"cost": float(cost), "price": float(value), "profit": float(value - cost),
		"margin_percent": round(float((value - cost) * 100 / value), 2)}
