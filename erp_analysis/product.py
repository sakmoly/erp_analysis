"""Access Profile gated product assistant API. No automatic profile grants."""
import frappe

from erp_analysis.access_context import guard_mobile_api, has_module_access
from erp_analysis.permissions.access_profile import PermissionDenied, evaluate
from erp_analysis.services import product_enquiry as service

OBJECTS = {
	"search_items": ("Product enquiry and stock", "inventory"),
	"get_sales_history": ("Product customer and sales history", "sales"),
	"get_cost_details": ("Product costs and purchase receipts", "purchase"),
	"get_price_list": ("Product selling prices", "sales"),
	"chat": ("Product assistant conversation and voice", "inventory"),
}


def object_key(action):
	module = "ai_assistant" if action == "chat" else "product"
	return f"erp_analysis.{module}.{action}"


def _allowed(ctx, action):
	user, company = ctx["user"], ctx["company"]
	if not company:
		return False
	try:
		rule = evaluate(user, company, None, None, object_key(action))
	except PermissionDenied:
		return False
	return bool(rule.get("can_view") and has_module_access(OBJECTS[action][1], user, company))


def _context(company=None, action="search_items"):
	ctx = guard_mobile_api(company=company, module_key="inventory", scope_module="sales")
	if not _allowed(ctx, "search_items") or (action != "search_items" and not _allowed(ctx, action)):
		frappe.throw("Product enquiry is not enabled for this profile.", frappe.PermissionError)
	return ctx


def _item(item_code):
	item = frappe.db.get_value("Item", {"item_code": service.text(item_code), "disabled": 0,
		"has_variants": 0}, ["item_code", "item_name", "stock_uom", "brand"], as_dict=True)
	if not item:
		frappe.throw("Item not found.")
	return item


@frappe.whitelist(methods=["POST"])
def capabilities(company=None):
	ctx = _context(company)
	allowed = [action for action in OBJECTS if _allowed(ctx, action)]
	return {"actions": allowed, "ai": bool("chat" in allowed and frappe.conf.get("product_openai_key")),
		"company": ctx["company"]}


@frappe.whitelist(methods=["POST"])
def search_items(query, company=None, offset=0):
	_context(company)
	return service.search(query, offset)


@frappe.whitelist(methods=["POST"])
def get_product_360(item_code, company=None, section="overview", customer=None, offset=0,
					price=None, target=None):
	actions = {"stock": "search_items", "overview": "search_items", "sales": "get_sales_history",
		"cost": "get_cost_details", "prices": "get_price_list", "margin": "get_cost_details"}
	if section not in actions:
		frappe.throw("Invalid product section.")
	ctx = _context(company, actions[section])
	item = _item(item_code)
	code, company = item.item_code, ctx["company"]
	result = {"item": item, "company": company, "section": section,
		"currency": frappe.get_cached_value("Company", company, "default_currency"),
		"as_of": frappe.utils.now()}
	cost = _allowed(ctx, "get_cost_details")
	if section in ("overview", "stock"):
		result["stock"] = service.stock(company, code, cost)
	if section == "prices" or (section == "overview" and _allowed(ctx, "get_price_list")):
		result["prices"] = service.prices(code)
	if section == "sales" or (section == "overview" and _allowed(ctx, "get_sales_history")):
		rows = service.transactions(ctx, code, sales=True, customer=customer, offset=offset)
		result["sales"] = rows[:1 if section == "overview" else 10]
		if section == "sales" and len(rows) > 10:
			result["next_offset"] = service.page(offset) + 10
	if section in ("cost", "margin") or (section == "overview" and cost):
		rows = service.transactions(ctx, code, sales=False, offset=offset)
		if section == "margin":
			result["estimate"] = service.margin(rows[0].receipt_valuation if rows else None, price, target)
		else:
			result["receipts"] = rows[:1 if section == "overview" else 10]
			if section == "cost" and len(rows) > 10:
				result["next_offset"] = service.page(offset) + 10
	return result


@frappe.whitelist(methods=["POST"])
def get_sales_history(item_code, company=None, customer=None, offset=0):
	return get_product_360(item_code, company, "sales", customer, offset)


@frappe.whitelist(methods=["POST"])
def get_cost_details(item_code, company=None, offset=0):
	return get_product_360(item_code, company, "cost", offset=offset)


@frappe.whitelist(methods=["POST"])
def get_price_list(item_code, company=None):
	return get_product_360(item_code, company, "prices")
