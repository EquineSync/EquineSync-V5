import json
import html
from pathlib import Path
p=Path(__file__).parent
r=json.loads((p/'d2_surfaces_probe.json').read_text())
checks={}
for name, case in r.items():
    kpi=html.unescape(case['kpi_text'])
    b=case['billing']
    assert 'Population coverage (billing workspaces)' not in kpi
    assert 'Population coverage (billing workspaces)' not in b['coverage']
    assert 'not a count of workspaces or customers' in kpi and 'not a count of workspaces or customers' in b['coverage']
    assert 'All currencies and rows without a currency (subscription rows)' in kpi
    assert 'All currencies (subscription rows)' in b['active'] and 'All currencies (subscription rows)' in b['past_due']
    if name=='one_workspace_two_subscriptions':
        assert case['summary']['population']['included']==2
        assert '2 billed to a classified customer' in kpi and '2 billed to a classified customer' in b['coverage']
    elif name=='eur_unknown_discount':
        assert 'active 0 at zero, 1 unknown' in kpi
        assert b['active'].endswith('All currencies (subscription rows): 0 zero · 1 unknown')
        assert 'discount_unknown 1' in kpi and 'discount_unknown 1' in b['coverage']
    elif name=='currency_missing':
        assert 'active 0 at zero, 1 unknown' in kpi
        assert b['active'].endswith('All currencies (subscription rows): 0 zero · 1 unknown')
        assert 'currency_missing 1' in kpi and 'currency_missing 1' in b['coverage']
    elif name=='eur_explicit_zero':
        assert 'active 1 at zero, 0 unknown' in kpi
        assert b['active'].endswith('All currencies (subscription rows): 1 zero · 0 unknown')
    elif name=='eur_past_due_resolved':
        assert 'past-due €123.45 actual (1)' in kpi
        assert 'past-due 123.45 EUR actual (1)' in b['coverage']
    elif name=='eur_conditional_past_due':
        assert case['summary']['currencies']=={}
        assert case['summary']['conditional_value']['eur']['past_due']['actual_cents']==12345
        assert 'Not counted (population or live mode unknown)' in kpi and 'Not counted (population or live mode unknown)' in b['coverage']
        assert 'past-due €123.45 actual (1)' in kpi
        assert 'past-due 123.45 EUR actual (1)' in b['coverage']
    checks[name]='passed'
(p/'d2_surfaces_assertions.json').write_text(json.dumps(checks,indent=2)+'\n')
print(json.dumps(checks,indent=2))
