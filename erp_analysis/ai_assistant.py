"""An optional language router. ERP results never enter the provider prompt."""
import base64
import binascii
import json

import frappe
import requests

from erp_analysis import product
from erp_analysis.services.product_enquiry import text

SECTIONS = ("overview", "stock", "cost", "sales", "prices", "margin", "clarify")
INSTRUCTIONS = """Classify a product enquiry in any language. Never answer it.
Return JSON fields section, query, price, target. section is overview, stock, cost
(purchase history or landed cost), sales (last sale, price or customer), prices
(price list), margin (selling price or target gross margin), or clarify for unrelated requests.
query is only the explicitly named product, preserving brand, digits, SKU and spelling.
Use empty query for a follow-up on the selected product. Never guess a code.
price is the proposed selling price, target is a margin percent like 20. Otherwise null.
Never treat model numbers as prices. Only one number for a margin question."""


def _provider(ctx, route, **kwargs):
	key = frappe.conf.get("product_openai_key")
	if not key:
		frappe.throw("AI is not configured. Use product search.")
	# Per-site Redis, fixed one-minute buckets shared by voice and chat.
	bucket = f'product-ai:{frappe.local.site}:{ctx["user"]}:{int(frappe.utils.now_datetime().timestamp()) // 60}'
	cache = frappe.cache()
	count = cache.incr(bucket)
	if count == 1:
		cache.expire(bucket, 120)
	if count > 20:
		frappe.throw("Please try again in a minute.")
	try:
		response = requests.post("https://api.openai.com/v1/" + route,
			headers={"Authorization": "Bearer " + key}, timeout=(4, 24),
			allow_redirects=False, **kwargs)
		response.raise_for_status()
		return response.json()
	except (requests.RequestException, ValueError):
		frappe.throw("Assistant service unavailable. Use product search.")


@frappe.whitelist(methods=["POST"])
def transcribe(audio, company=None):
	ctx = product._context(company, "chat")
	if not isinstance(audio, str) or len(audio) > 3_000_000:
		frappe.throw("Record a shorter question.")
	try:
		data = base64.b64decode(audio, validate=True)
	except (ValueError, binascii.Error):
		frappe.throw("Invalid recording.")
	if data[4:8] != b"ftyp":
		frappe.throw("Expected an M4A recording.")
	result = _provider(ctx, "audio/transcriptions",
		data={"model": frappe.conf.get("product_voice_model") or "gpt-transcribe"},
		files={"file": ("question.m4a", data, "audio/mp4")})
	return {"text": text(result.get("text"), 500)}


def _intent(ctx, question, selected):
	result = _provider(ctx, "responses", json={
		"model": frappe.conf.get("product_chat_model") or "gpt-4.1-mini",
		"store": False, "instructions": INSTRUCTIONS,
		"input": json.dumps({"has_selection": bool(selected), "question": text(question, 500)}),
		"max_output_tokens": 300,
		"text": {"format": {"type": "json_schema", "name": "product_intent", "strict": True,
			"schema": {"type": "object", "additionalProperties": False,
				"properties": {"section": {"type": "string", "enum": list(SECTIONS)},
					"query": {"type": "string"}, "price": {"type": ["number", "null"]},
					"target": {"type": ["number", "null"]}},
				"required": ["section", "query", "price", "target"]}}},
	})
	try:
		raw = next(part["text"] for event in result["output"] for part in event.get("content", [])
			if part.get("type") == "output_text")
		intent = json.loads(raw)
		if intent["section"] in SECTIONS and isinstance(intent["query"], str):
			return intent
	except (KeyError, StopIteration, TypeError, ValueError, AttributeError):
		pass
	frappe.throw("Please rephrase the product question.")


@frappe.whitelist(methods=["POST"])
def chat(question, company=None, item_code=None):
	ctx = product._context(company, "chat")
	intent = _intent(ctx, question, item_code)
	section = intent["section"]
	query = intent["query"].strip()
	if section == "clarify" or (not query and not item_code):
		return {"prompt": "Which product? Enter its name or item code."}
	numbers = {k: intent.get(k) for k in ("price", "target") if intent.get(k) is not None}
	if section == "margin" and len(numbers) != 1:
		return {"prompt": "Specify a selling price or a target gross margin percentage."}
	if query:
		found = product.search_items(query, company)
		rows = found["items"]
		if not rows or not rows[0].exact_match or (len(rows) > 1 and rows[1].exact_match):
			return {**found, "query": query, "section": section, **numbers}
		item_code = rows[0].item_code
	return product.get_product_360(item_code, company, section, **numbers)
