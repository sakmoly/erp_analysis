"""Run from repository root with python -m unittest discover -s tests.
No site, API key, network or production records needed.
"""
import json
import sqlite3
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch


class Row(dict):
	__getattr__ = dict.get


def fail(message, exc=ValueError):
	raise exc(message)


def filter_sql(scope, field="b.warehouse"):
	return (" AND " + field + " = %s", scope) if scope else ("", [])


class ProductTests(unittest.TestCase):
	def setUp(self):
		self.ctx = dict(company="A", user="alice", view_territory_scope=["East"])
		self.scope = ["Main"]
		self.allowed = {"search_items", "chat", "get_sales_history", "get_cost_details", "get_price_list"}
		db = self.db = sqlite3.connect(":memory:")
		self.addCleanup(db.close)
		db.create_function("LOCATE", 2, lambda term, value: value.lower().find(term.lower()) + 1)
		db.create_function("CONCAT_WS", -1, lambda sep, *args: sep.join(str(v) for v in args if v is not None))
		db.executescript("""
			CREATE TABLE tabItem(name,item_code,item_name,brand,stock_uom,description,disabled,has_variants);
			INSERT INTO tabItem VALUES('X','X','85A Toner','HP','pc','black',0,0),('Old','Old','Toner','HP','pc','',1,0);
			CREATE TABLE "tabItem Barcode"(parent,parenttype,barcode);
			INSERT INTO "tabItem Barcode" VALUES('X','Item','001234');
			CREATE TABLE tabWarehouse(name,company,disabled);
			INSERT INTO tabWarehouse VALUES('Main','A',0),('Other','A',0),('Remote','B',0);
			CREATE TABLE tabBin(item_code,warehouse,actual_qty,reserved_qty,valuation_rate);
			INSERT INTO tabBin VALUES('X','Main',9,2,40),('X','Other',15,0,30),('X','Remote',8,0,20);
			CREATE TABLE "tabSales Invoice"(name,company,docstatus,is_return,posting_date,posting_time,creation,currency,customer,customer_name,territory);
			CREATE TABLE "tabSales Invoice Item"(parent,item_code,idx,qty,uom,net_rate,stock_qty,stock_uom,base_net_amount);
			CREATE TABLE "tabPurchase Receipt"(name,company,docstatus,is_return,posting_date,posting_time,creation,currency,supplier,supplier_name);
			CREATE TABLE "tabPurchase Receipt Item"(parent,item_code,idx,qty,uom,net_rate,stock_qty,stock_uom,base_net_amount,warehouse,valuation_rate,landed_cost_voucher_amount);
			INSERT INTO "tabPurchase Receipt" VALUES('P','A',1,0,1,1,1,'SAR','S','Supplier');
			INSERT INTO "tabPurchase Receipt Item" VALUES('P','X',1,1,'box',100,4,'pc',100.0,'Main',30,20.0);
			CREATE TABLE "tabItem Price"(price_list,price_list_rate,currency,uom,valid_upto,valid_from,item_code,customer,supplier,batch_no,name);
			CREATE TABLE "tabPrice List"(name,enabled,selling);
			INSERT INTO "tabPrice List" VALUES('Retail',1,1);
			INSERT INTO "tabItem Price" VALUES('Retail',90,'SAR','pc',NULL,NULL,'X',NULL,NULL,NULL,'P'),
				('Retail',10,'SAR','pc',NULL,NULL,'X','Private',NULL,NULL,'Q');
		""")
		for i, (company, status, ret, territory) in enumerate([
			("A",1,0,"East"), ("A",1,0,"East"), ("A",2,0,"East"), ("A",1,1,"East"),
			("B",1,0,"East"), ("A",1,0,"West"), ("A",0,0,"East")]):
			db.execute('INSERT INTO "tabSales Invoice" VALUES(?,?,?,?,?,1,1,?,?,?,?)',
				(i,company,status,ret,i,"USD",str(i),"Buyer"+str(i),territory))
			db.execute('INSERT INTO "tabSales Invoice Item" VALUES(?,"X",1,1,"box",50,4,"pc",187.5)', (i,))

		def sql(query, args, as_dict):
			cursor = db.execute(query.replace("%s","?"), args)
			return [Row(zip([d[0] for d in cursor.description], row)) for row in cursor.fetchall()]

		self.frappe = SimpleNamespace(db=SimpleNamespace(sql=sql, get_value=lambda *a, **k: Row(item_code="X")),
			PermissionError=PermissionError, throw=fail, whitelist=lambda **kw: lambda fn: fn,
			conf={}, get_cached_value=lambda *a: "SAR", utils=SimpleNamespace(today=lambda: "2026-12-01", now=lambda: "2026-12-01 12:00"))
		modules = patch.dict(sys.modules, {
			"frappe": self.frappe,
			"erp_analysis.access_context": SimpleNamespace(guard_mobile_api=lambda **kw: self.ctx, has_module_access=lambda *a: True),
			"erp_analysis.permissions.access_profile": SimpleNamespace(
				resolve_warehouse_scope=lambda **kw: self.scope, si_territory_sql=filter_sql,
				warehouse_sql=filter_sql, PermissionDenied=PermissionError,
				evaluate=lambda *a: {"can_view": a[-1].split(".")[-1] in self.allowed}),
			"requests": Mock(),
		})
		modules.start()
		self.addCleanup(modules.stop)
		import erp_analysis.product as product
		import erp_analysis.ai_assistant as assistant
		self.product, self.ai = product, assistant

	def test_search_without_stock(self):
		self.db.execute("DELETE FROM tabBin")
		for q in ("001234","HP toner","black 85a","X"):
			self.assertEqual(self.product.search_items(q)["items"][0].item_code, "X")
		self.assertEqual(self.product.search_items("%")["items"], [])
		self.assertEqual(self.product.search_items("Old")["items"], [])

	def test_pages(self):
		self.db.executemany("INSERT INTO tabItem VALUES(?,?,'Toner','HP','pc','',0,0)", [(i,i) for i in range(22)])
		first = self.product.search_items("toner")
		second = self.product.search_items("toner", offset=first["next_offset"])
		self.assertEqual(len(first["items"]), 15)
		self.assertEqual(len(second["items"]), 8)
		with self.assertRaises(ValueError):
			self.product.search_items("toner", offset=-1)

	def test_scope_and_rates(self):
		result = self.product.get_product_360("X")
		self.assertEqual([row.unreserved_qty for row in result["stock"]], [7])
		self.assertEqual(result["sales"][0].customer_name, "Buyer1")
		self.assertEqual(result["sales"][0].unit_net, 46.875)
		self.assertEqual(result["receipts"][0].voucher_cost_per_unit, 5)
		self.assertEqual(result["receipts"][0].receipt_valuation, 30)
		self.assertEqual([p.price_list_rate for p in result["prices"]], [90])
		self.assertEqual(self.product.get_sales_history("X",customer="0")["sales"][0].customer_name,"Buyer0")

	def test_empty_scope_is_not_unrestricted(self):
		self.scope = []
		self.ctx["view_territory_scope"] = []
		result = self.product.get_product_360("X")
		for field in ("sales","stock","receipts"):
			self.assertEqual(result[field], [])

	def test_cost_redaction_and_denied_sections(self):
		self.allowed = {"search_items"}
		result = self.product.get_product_360("X")
		self.assertNotIn("valuation_rate",result["stock"][0])
		for field in ("sales","receipts","prices"):
			self.assertNotIn(field,result)
		for section in ("sales","margin","cost","prices"):
			with self.assertRaises(PermissionError):
				self.product.get_product_360("X", section=section)
		self.allowed.clear()
		with self.assertRaises(PermissionError):
			self.product.search_items("X")

	def test_margin(self):
		calc = self.product.service.margin
		self.assertEqual(calc(142.5,target=20)["price"],178.13)
		self.assertEqual(calc(142.5,price=165)["margin_percent"],13.64)
		for args in ({"price":0},{"target":100},{"target":"NaN"},{"price":1,"target":1}):
			with self.assertRaises(ValueError):
				calc(30, **args)

	def test_no_key(self):
		self.assertFalse(self.product.capabilities()["ai"])
		with self.assertRaises(ValueError):
			self.ai.chat("who bought it?", item_code="X")
		with self.assertRaises(ValueError):
			self.ai.transcribe("invalid")

	def test_intents_and_ambiguous_results(self):
		def provider(section, query=""):
			return {"output":[{"content":[{"type":"output_text","text":json.dumps(dict(section=section, query=query))}]}]}
		with patch.object(self.ai,"_provider") as call:
			call.return_value = provider("sales")
			self.assertEqual(self.ai.chat("last buyer?",item_code="X")["sales"][0].customer_name,"Buyer1")
			self.assertNotIn("Buyer1",str(call.call_args))
			call.return_value = provider("cost","HP")
			self.assertEqual(self.ai.chat("cost of HP")["items"][0].item_code,"X")
			call.return_value = provider("invalid")
			with self.assertRaises(ValueError):
				self.ai.chat("invalid")

	def test_voice_and_provider_fail_closed(self):
		import base64
		recording = base64.b64encode(b"0000ftypM4A ").decode()
		with patch.object(self.ai, "_provider", return_value={"text": "  HP 85A  "}) as call:
			self.assertEqual(self.ai.transcribe(recording), {"text": "HP 85A"})
			self.assertEqual(call.call_args.args[1], "audio/transcriptions")
			self.allowed.remove("chat")
			with self.assertRaises(PermissionError):
				self.ai.transcribe(recording)
			self.assertEqual(call.call_count, 1)

	def test_duplicate_barcode_requires_selection(self):
		self.db.execute("INSERT INTO tabItem VALUES('Y','Y','New','HP','pc','',0,0)")
		self.db.execute('INSERT INTO "tabItem Barcode" VALUES(?,?,?)', ('Y','Item','001234'))
		rows = self.product.search_items("001234")["items"]
		self.assertEqual([r.item_code for r in rows if r.exact_match], ["X","Y"])

	def test_failed_reports_do_not_return_zero(self):
		from importlib import import_module
		self.frappe.form_dict = {}
		self.frappe.log_error = Mock()
		self.frappe.get_traceback = Mock()
		for module in ("purchase", "payables"):
			service = Mock()
			method = "get_" + module + "_dashboard"
			getattr(service,method + "_payload").side_effect = RuntimeError("unavailable")
			with patch.dict(sys.modules, {"erp_analysis.services." + module: service}):
				api = import_module("erp_analysis." + module)
				with self.assertRaisesRegex(ValueError, "Report unavailable"):
					getattr(api,method)(company="A")

	def test_provider_request_contains_no_erp_rows(self):
		from datetime import datetime
		self.frappe.conf = {"product_openai_key": "fixture"}
		self.frappe.local = SimpleNamespace(site="test.site")
		self.frappe.utils.now_datetime = datetime.now
		cache = Mock()
		cache.incr.return_value = 1
		self.frappe.cache = lambda: cache
		client = self.ai.requests.post
		client.return_value.json.return_value = {"output":[{"content":[{"type":"output_text",
			"text":json.dumps({"section":"stock","query":"","price":None,"target":None})}]}]}
		self.assertEqual(self.ai.chat("Stock?",item_code="X")["stock"][0].actual_qty,9)
		payload = client.call_args.kwargs["json"]
		self.assertEqual(json.loads(payload["input"]), {"question":"Stock?","has_selection":True})
		self.assertFalse(payload["store"])
		self.assertEqual(payload["model"], "gpt-5.4-mini")
		cache.incr.return_value = 21
		with self.assertRaisesRegex(ValueError,"minute"):
			self.ai.chat("Stock?",item_code="X")
		self.assertEqual(client.call_count,1)
