"""Register objects only. Administrators choose which profiles receive them."""
from erp_analysis.patches.sync_mobile_access_registry import _insert_registry_row
from erp_analysis.product import OBJECTS, object_key


def execute():
	for action, (label, _) in OBJECTS.items():
		_insert_registry_row(object_key(action), label)
