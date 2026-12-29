# Product assistant

Pair this branch with the mobile product assistant based on mobile `develop`.
The backend base is `feature/multi-tenant-mobile-platform`. Review its existing migrations
before deploying to a site still running main. Use a backed-up staging site first.

## Enable

1. Install the updated app code and dependencies in the bench. Run
   `bench --site SITE migrate`, clear site cache and restart the web workers.
   The migration registers API objects without granting them to any profile.
2. In Access Profile, enable **Can View** on the following objects for selected
   users. Existing Inventory access is required. Sales and Purchase modules
   must also be enabled for their respective data.

| Access object | Data |
| --- | --- |
| erp_analysis.product.search_items | Required. Active products and scoped warehouse balances |
| erp_analysis.product.get_sales_history | Submitted invoices, customers and prices |
| erp_analysis.product.get_cost_details | Current valuation, receipts, supplier, estimates |
| erp_analysis.product.get_price_list | General selling prices |
| erp_analysis.ai_assistant.chat | Optional question routing and transcription |

3. To enable hosted features, set `product_openai_key` in the site's private
   configuration through your normal secret provisioning process. Do not store
   credentials in Git, mobile builds, diagnostic output or shared screenshots.
   Optional site settings `product_chat_model` and `product_voice_model` default
   to `gpt-4.1-mini` and `gpt-transcribe`. The text model must support the
   Responses API and strict structured outputs. Configure provider spending
   alerts. The service limits each user to 20 combined requests per minute.
4. Rebuild the mobile app including the native audio, speech and camera modules.
   Sign out and back in after changing access. Removing the site key disables
   hosted features while keeping the direct product endpoint available.

## Request contract

Authenticated POST JSON under `/api/method/erp_analysis.`. All methods accept
an optional company within the current profile. Frappe wraps results in `message`.

| Method | Arguments |
| --- | --- |
| product.capabilities | none |
| product.search_items | query, offset (15 matches per page) |
| product.get_product_360 | item_code, section, customer, offset, price or target |
| product.get_sales_history | item_code, optional customer ID and offset |
| product.get_cost_details | item_code, optional offset |
| product.get_price_list | item_code |
| ai_assistant.chat | question, optional selected item_code |
| ai_assistant.transcribe | audio as base64 M4A, maximum 3 million encoded characters |

Sections include overview, stock, sales, cost, prices and margin. Overview returns
the latest permitted invoice and purchase receipt line. Detailed history returns
10 lines with next_offset when more exist. Search includes zero-stock items and
excludes disabled items and variant templates. Price lists show up to 25 current
general rates. Customer-specific figures come from submitted invoices.

Use the invoice net rate per invoice UOM for the actual deal. For comparisons,
unit_net is base net amount divided by stock quantity. Receipt valuation is the
rate on the latest submitted non-return Purchase Receipt line. The landed cost
voucher allocation is shown separately and is never added again. The rate can
differ from today's warehouse valuation. Invoice-only purchases have no receipt
valuation here. Gross margin uses receipt valuation per stock unit, excluding
tax and overhead. Target price rounds up to 0.01. Stock after sales reservations
is actual_qty minus reserved_qty and excludes other commitments.

Only the entered question and whether an item is selected are sent to the text
model. Voice sends the recording for transcription. Questions may themselves
contain confidential information. No ERP results are passed to the provider.
History lives in mobile screen memory for up to 20 turns. Clear or leave the
screen to remove it. Spoken summaries use the device speech engine.

## Verification

Run `python -m unittest discover -s tests -v` from the repository root.
The local suite uses synthetic SQLite fixtures with Frappe and AI doubles.
On staging compare a sample invoice, returns, multiple currencies and UOMs,
receipt valuation after a landed cost voucher, zero stock, warehouse and
territory exclusions, and denied cost access. Confirm a failed purchase or
payables query returns an error rather than an empty financial report.
Test real voice transcription and product codes with the selected models.
