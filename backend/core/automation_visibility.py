"""Financial recommendations keep finance authority inside the mixed AI module.

This classifies saved operational suggestions; it does not inspect free text or
call an AI provider. Unknown legacy shapes are withheld from nonfinancial users
until a financial operator reviews them. Ordinary operational suggestions stay
available under their existing automation permissions.
"""
from core.financial_report_projection import financial_read_allowed, require_financial_read

MODULE = 'ai-automation'
COLLECTION = 'automation_suggestions'
OPERATIONAL_TYPES = frozenset({'care_summary', 'health_risk', 'schedule_reminder', 'owner_update'})
DATA_FIELDS = frozenset({'suggestion_type', 'subject', 'summary', 'confidence', 'status', 'source', 'generated_key'})
ROW_FIELDS = frozenset({'_id', 'id', 'barn_id', 'data', 'created_at', 'updated_at', 'created_by', 'updated_by', 'archived_at', 'financial_context'})
FINANCIAL_COLLECTIONS = frozenset({'invoices', 'provider_invoices', 'expenses', 'payment_profiles', 'recurring_billing_rules'})


def operational_data(data):
    if not isinstance(data, dict) or not isinstance(data.get('suggestion_type'), str) or data['suggestion_type'] not in OPERATIONAL_TYPES or set(data) - DATA_FIELDS:
        return False
    if any(value is not None and not isinstance(value, (str, int, float, bool)) for value in data.values()):
        return False
    if not isinstance(data.get('subject'), str) or not isinstance(data.get('summary'), str):
        return False
    return not str(data.get('generated_key') or '').endswith(':billing_recommendation')


def visible(user, row):
    return financial_read_allowed(user) or (
        isinstance(row, dict) and visible_without_finance(row)
    )


def query(user, base):
    if financial_read_allowed(user):
        return dict(base)
    # Apply the complete safe shape before database limits/counts. Hidden legacy
    # data cannot consume a visible slot or suppress an operational candidate.
    # This is a read predicate, not a collection/schema migration.
    scalar = {"bsonType": ["string", "int", "long", "double", "bool", "null"]}
    properties = {key: scalar for key in DATA_FIELDS}
    properties.update({
        "suggestion_type": {"enum": sorted(OPERATIONAL_TYPES)},
        "subject": {"bsonType": "string"},
        "summary": {"bsonType": "string"},
    })
    return {"$and": [dict(base), {
        "financial_context": {"$in": [None, False]},
        "data.generated_key": {"$not": {"$regex": ":billing_recommendation$"}},
        "$jsonSchema": {"required": ["data"], "additionalProperties": False,
          "properties": {**{key: {} for key in ROW_FIELDS}, "data": {
            "bsonType": "object", "required": ["suggestion_type", "subject", "summary"],
            "additionalProperties": False, "properties": properties,
        }}},
    }]}


def project(user, rows):
    return [row for row in rows if visible(user, row)]


def require_write(user, data, existing=None):
    financial = (existing is not None and not visible_without_finance(existing)) or not operational_data(data)
    if financial:require_financial_read(user)
    return financial


def visible_without_finance(row):
    return (not set(row) - ROW_FIELDS and (row.get('financial_context') is None or row.get('financial_context') is False)
            and operational_data(row.get('data')))


def audit_visible(user, row):
    if financial_read_allowed(user):return True
    metadata = row.get('metadata') if isinstance(row.get('metadata'), dict) else {}
    if row.get('collection') in FINANCIAL_COLLECTIONS or row.get('module_key') in {'payments','expenses','recurring-billing'}:
        return False
    module_keys = metadata.get('module_keys', [])
    if not isinstance(module_keys, list) or any(not isinstance(key, str) for key in module_keys):
        return False
    if row.get('action') == 'quickbooks_export_requested' or set(module_keys) & {'payments','expenses','recurring-billing', MODULE}:
        # An old mixed-export count has no trustworthy per-row classification.
        return False
    if row.get('module_key') == MODULE or row.get('collection') == COLLECTION:
        snapshots = [row.get(key) for key in ('before', 'after') if row.get(key) is not None]
        return bool(snapshots) and all(isinstance(item, dict) and visible_without_finance(item) for item in snapshots)
    return True
