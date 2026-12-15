"""Explicit current-record review projections, never raw database documents."""
from core import recovery_care_editors as recovery

COMMON = {'id', 'status', 'updated_at', 'created_at', 'version', 'title', 'name'}
ACCESS = {
 'horses': {'name', 'owner_id', 'member_sharing', 'ledger_viewer_user_ids', 'removed_custodian_user_ids', 'leasee_user_ids', 'listing_status'},
 'guardian_links': {'guardian_user_id', 'status', 'restricted_scopes', 'restricted_workflows', 'disputed', 'version'},
 'student_profiles': {'full_name', 'status', 'minor_status'},
 'minor_contact_restrictions': {'scope', 'adult_user_id', 'status', 'reason'},
 'barn_privilege_grants': {'capability', 'privilege', 'grantor_user_id', 'grantee_user_id', 'status'},
 'delegations': {'from_user_id', 'to_user_id', 'capabilities', 'starts_at', 'ends_at', 'status'},
 'horse_access_grants': {'grant_type', 'grantee_user_id', 'user_id', 'category', 'scope', 'status', 'expires_at', 'redactions'},
 'custodian_removal_requests': {'target_user_id', 'status', 'reason', 'successor_user_id'},
 'safeguarding_reports': {'status', 'details', 'about_description', 'outcome'},
 'users': {'role', 'workspace', 'barn_id'},
 'barn_join_requests': {'barn_name','status','role'},
 'horse_moves': {'horse_name','kind','status','source_barn_id','destination_barn_name','to_trainer_name'},
}

# The lead, 15 Nov 2026 (the #1483 follow-up): account id lists a horse move's review never shows.
MOVE_HIDDEN = {'removed_custodian_user_ids', 'ledger_viewer_user_ids', 'leasee_user_ids'}


def pick(row, allowed):
    return {k: row[k] for k in sorted(allowed | COMMON) if k in row} if isinstance(row, dict) else {}


def project(snapshot, context):
    name = context['adapter'].removeprefix('care_editor_')
    output = []
    def add(label, row):
        if row: output.append({'label': label, 'values': row})
    if name.startswith('access_') or name in recovery.TRANSITION_FORMS:
        stubs = snapshot.get('_review_stubs') or {}   # the move gap: rows another barn wrote, as this reader sees them
        for collection, rows in snapshot.get('_access_rows', {}).items():
            allowed = ACCESS.get(collection, set())
            if collection == 'horses' and name in recovery.TRANSITION_FORMS:
                allowed = allowed - MOVE_HIDDEN   # a move's review needs the horse, not who is fenced, viewing or leasing
            if not allowed: continue
            for row in rows:
                stub = (stubs.get(collection) or {}).get(row.get('id')) if isinstance(row, dict) else None
                if stub is not None and collection == 'horses':
                    stub = {**pick(row, allowed), **stub}
                add(collection.replace('_', ' '), stub if stub is not None else pick(row, allowed))
        return output
    horse = snapshot.get('horse') or {}
    add('Horse', pick(horse, {'name', 'owner_id', 'status'}))
    if name in {'profile', 'plan_change'}:
        source = snapshot.get('source') or {}
        for section, fields in recovery.PROFILE_FIELDS.items():
            if name == 'profile' and section != context.get('record_id'): continue
            add(section.replace('_', ' '), pick(source.get(section), fields))
    else:
        allowed = recovery.FORMS.get(name, set()) | {'status', 'allow', 'reason', 'review_date', 'ended_at', 'outcome', 'restrictions_notes'}
        add('Saved record', pick(snapshot.get('source'), allowed))
    for key, fields in {
      'template': {'allow'}, 'task': {'title', 'status', 'horse_id', 'due_at', 'completed_at'},
      'miss': {'status', 'reason', 'action_taken', 'horse_id', 'task_id'},
      'incident': {'title', 'status', 'summary', 'severity', 'escalation_level', 'resolution'},
    }.items(): add(key.replace('_', ' '), pick(snapshot.get(key), fields))
    if name == 'emergency':
        from core.emergency_vet_record import current_record
        current, _ = current_record(horse)
        add('Emergency veterinary authorization', pick(current, recovery.FORMS['emergency']))
    for key in ('service_requests', 'community_help_reports', 'community_help_alerts'):
        for row in snapshot.get(key, []): add(key.replace('_', ' '), pick(row, {'status', 'horse_id', 'kind', 'request_type'}))
    return output
