"""Work refusal resolution policy. Rendering never grants authority or retries an effect."""
import time
from dataclasses import dataclass
from enum import Enum

from .messages import msg


class ResolutionKind(str, Enum):
    SELF_RESOLVE = 'self_resolve'
    ASK_VALUE = 'ask_value'
    EXACT_APPROVAL = 'exact_approval'
    HARD_STOP = 'hard_stop'


@dataclass(frozen=True)
class Resolution:
    kind: ResolutionKind
    message_key: str


REGISTRY = {}


def _register(kind, message, codes):
    for code in codes.split():
        if code in REGISTRY:
            raise ValueError(f'Duplicate refusal resolution for {code}')
        REGISTRY[code] = Resolution(kind, f'refusal.{message}')


def _stop(message, codes):
    _register(ResolutionKind.HARD_STOP, message, codes)


_register(ResolutionKind.SELF_RESOLVE, 'read_again',
          '''protective_observation_required transient_failure context_unverified browser_timeout browser_busy
             destination_check_failed destination_check_timeout dns_timeout''')
_register(ResolutionKind.ASK_VALUE, 'supply_input', 'input_required')
_register(ResolutionKind.ASK_VALUE, 'supply_baseline', 'loss_baseline_required')
_register(ResolutionKind.EXACT_APPROVAL, 'exact_approval', 'approval_required')
_register(ResolutionKind.EXACT_APPROVAL, 'unknown_loss', 'loss_unknown')

# #1915: a balance sample the ledger could not use is discarded with its reason; the next read tries again.
_register(ResolutionKind.SELF_RESOLVE, 'read_again',
          '''ledger_candidate_address ledger_candidate_ambiguous_field ledger_candidate_credentials
             ledger_candidate_destination ledger_candidate_endpoint_format ledger_candidate_header_authority
             ledger_candidate_ineligible ledger_candidate_protected_path ledger_candidate_protected_query
             ledger_candidate_query_fields ledger_candidate_query_limit
             ledger_candidate_redaction ledger_candidate_response_json ledger_candidate_response_shape
             ledger_candidate_response_size ledger_candidate_response_status ledger_candidate_transport''')
_stop('connect', 'ledger_exchange_unavailable')
_stop('day_cap', 'loss_cap_day')
_stop('cumulative_cap', 'loss_cap_cumulative')
_stop('line', 'line_not_active line_inactive line_stopped line_active')
_stop('delegation', '''
    root_ended other_root effect_outside_root capability_outside_root amount_outside_root
    payment_autonomy_changed unattended_run allowance_changed compensation_outside_root
''')
_stop('verify_effect', '''
    effect_unknown effect_route_unavailable press_unconfirmed peer_outcome_unknown
    check_state_unsaved code_run_interrupted code_run_timeout
''')
_stop('declined', 'owner_declined')
_stop('already_sent', 'effect_replayed api_effect_replayed payment_replayed compensation_exists')
_stop('continue_work', '''
    attempt_budget turn_budget deadline deadline_exceeded browser_step_budget budget_unavailable
    host_judgment_budget presentation_budget owner_update_limit skill_limit
''')
_stop('new_work', 'stopped work_stopped api_work_inactive run_superseded')
_stop('connect', '''
    needs_setup api_unauthorized api_subject_mismatch api_token_unavailable api_slot_unknown
    api_slot_changed drive_forbidden mail_forbidden provider_auth
    ai_connections_disabled peer_channel_unavailable provider_sign_in_off skill_revoked
''')
_stop('destination', '''
    blocked_destination api_host_not_allowed api_redirect_refused api_path_refused
    browser_network_refused secret_in_address unsafe_connector_input work_mode
    code_run_host_not_allowed intranet_not_declared
''')
_stop('route', '''
    api_slot_code_only api_read_only api_body_refused approval_note_required
    api_approval_unrepresentable code_run_read_only code_run_approval_unrepresentable
    code_run_check_read_only peer_tool_denied tool_not_allowed submit_refused
    provider_interaction_refused protective_unavailable
''')
_stop('workspace', '''
    code_run_workspace_unavailable read_checkpoint_unavailable read_checkpoint_corrupt
    read_checkpoint_missing read_checkpoint_superseded
''')
_stop('rehearsal', 'effect_rehearsal')
_stop('privacy', '''
    redaction_unavailable api_redaction_unavailable api_secret_cleanup_pending
    information_use_unavailable private_capability_query context_withdrawn
''')
_stop('check', '''
    check_credential check_digest_mismatch check_inactive check_not_proven check_outside_preparation_tree
    check_plan_call check_plan_held check_target_required check_widened check_window
    invalid_check invalid_check_state read_back_invalid_outcome read_back_not_found read_back_not_read
''')
_stop('delegation', '''
    standing_changed standing_not_found standing_widen standing_window self_change_refused
    line_change_needs_owner line_owner_rule line_rehearsal_owner_only terms_owner_only protective_owner_only
''')
_stop('schedule', '''
    already_running due_in_past due_too_far expired invalid_due invalid_recurrence invalid_rrule
    invalid_window line_piece_exists line_pieces_daily line_pieces_limit line_resume_already_offered
    line_resume_stale line_resume_unavailable line_stopped_before line_too_many line_waiting_max
    not_proposed queue_full resume_expired resume_line_day_plan_only running timezone_unknown too_many
    too_many_checks window_retry_required
''')
_stop('line', '''
    line_evidence_held line_evidence_one_day line_evidence_sources line_mismatch line_not_announced
    line_not_found line_unnamed line_unreadable line_version_required terms_not_running
''')
_stop('day_cap', 'cap cap_day_passed cap_not_reached cap_owner_only cap_unmeasured continue_invalid')
_stop('edit_request', '''
    ambiguous_target api_argument_invalid api_path_invalid api_slot_invalid code_run_argument_invalid
    command_not_found duplicate_call goal_not_editable invalid_arguments invalid_call invalid_connector_tool
    invalid_delivery invalid_edit invalid_goal invalid_kind invalid_line_resume_offer invalid_max_runs
    invalid_offer invalid_reason invalid_source invalid_state invalid_text line_invalid line_invalid_account
    line_invalid_action line_invalid_open line_invalid_pace line_invalid_rehearsal line_invalid_rule_scope
    line_invalid_rules line_invalid_scope line_nothing_to_change line_nothing_to_undo line_unknown_field
    mail_invalid_id mail_invalid_query no_page not_found offer_required presentation_fixed protective_invalid
    repeat_path replace_not_allowed replace_not_found standing_amount standing_capabilities standing_effects
    standing_end standing_line standing_loss_limit standing_loss_line standing_note standing_too_many
    target_not_found target_unavailable terms_invalid terms_invalid_horizon terms_invalid_review
    terms_invalid_rule_change terms_not_found terms_stale terms_unknown_field terms_version_conflict unknown_tool
''')
_stop('verify_effect', '''
    api_error api_not_json api_response_too_large code_run_failed compensation_not_contraction
    compensation_target_not_applied compensation_target_unknown reconcile_account_exists reconcile_ambiguous
''')
_stop('privacy', 'chrome_history_private copied_outside_text secret_in_name declined_before')
_stop('workspace', '''
    public_download_invalid_checkpoint public_download_invalid_range public_download_invalid_response
    public_download_needs_full public_download_range_unavailable public_download_refused public_download_size_limit
    public_download_source_changed read_checkpoint_invalid read_checkpoint_limit read_checkpoint_position
    read_checkpoint_source public_download_interrupted
''')
_stop('connect', '''
    api_unavailable api_not_ready browser_failed browser_relay_unavailable
    browser_unavailable_platform code_run_unavailable drive_not_found drive_unavailable host_not_found
    host_unreachable mail_not_found mail_rate_limited mail_rejected mail_unavailable native_search_empty
    native_search_off native_search_rejected native_search_unavailable native_search_unfinished provider_rate_limited provider_unavailable
    relay_refused settings_unavailable skill_unavailable source_unavailable location_unavailable
    tls_failed
''')
_stop('edit_request', 'already_installed identity_collision invalid_package pin_mismatch registry_query_shape unsupported')
_stop('continue_work', 'limit line_decision_limit')
_stop('review_work', '''
    failed_ref goal_not_observed invalid_claim no_evidence unknown_ref tool_incomplete
    tool_failed code_run_refusal_overflow provider_error peer_message_refused owner_update_not_sent owner_update_unavailable
    settings_refused line_lesson_refused memory_not_current replay_withheld owner_steer_first
''')

_stop('destination', 'invalid_peer_endpoint invalid_peer_port unregistered_peer_destination')
_stop('privacy', '''
    agent_card_contains_credential peer_card_url_contains_credential peer_cross_conversation_disclosure
    peer_disclosure_scope_exceeded peer_source_scope_unknown secret-shaped-value invalid_disclosure_scope
''')
_stop('delegation', '''
    card_confirmation_required duplicate_peer_request_conflict invalid_owner_decision owner_item_not_pending
    owner_work_required peer_revision_changed unauthenticated_peer
''')
_stop('continue_work', 'peer_budget_exhausted peer_model_budget_exhausted')
_stop('verify_effect', 'peer_task_not_completed peer_exchange_failed')
_stop('edit_request', '''
    bad_input invalid_agent_card invalid_peer_limits invalid_peer_message not_shown
    forgotten-value value-is-the-request value-not-in-owner-request
''')
_stop('connect', '''
    health_check_failed install_failed integrity_mismatch invalid_peer_credential invalid_peer_json
    no_registered_peers node_unavailable optional_a2a_extra_required peer_card_too_large peer_card_unavailable
    peer_listener_already_running peer_listener_bind_failed peer_listener_must_be_127_0_0_1
    peer_listener_start_failed peer_listener_stopping peer_main_ai_route_not_contained peer_response_empty
    peer_response_too_large peer_secret_key_unavailable peer_task_not_running peer_unavailable preparing
    unsupported_engine worker_exited worker_unavailable
''')
_stop('memory_review', '''
    no-owner-memory-request replaces-a-memory-the-request-did-not-name third-party-write
''')

_UNKNOWN = Resolution(ResolutionKind.HARD_STOP, 'refusal.review_work')


def problem(code, *, detail=None, lang='ko'):
    """RFC 9457-shaped data for an owner or Work record, using only safe text.

    A caller supplying detail must use trusted text or the existing redaction
    boundary. The default is the catalog reason, never the raw exception.
    """
    entry = REGISTRY.get(code, _UNKNOWN)
    key = entry.message_key
    title = msg(f'{key}.title', lang)
    return {
        'type': f'urn:still:refusal:{code}' if code in REGISTRY else 'urn:still:refusal:unclassified',
        'title': title,
        'detail': detail or title,
        'resolution': {'kind': entry.kind.value, 'action': msg(f'{key}.action', lang)},
    }


def resolution_message(record):
    return f"{record['detail']} {record['resolution']['action']}"


def mark_refusal(error, code=None):
    """Keep the specific guard code alongside a legacy tool error code."""
    error.refusal_code = code or error.code
    return error


def refusal_code(error):
    return getattr(error, 'refusal_code', None) or getattr(error, 'code', None)


def registered_refusal_code(error, classified_code):
    code = refusal_code(error)
    if classified_code == 'effect_unknown' or code not in REGISTRY:
        return classified_code
    return code


def refusal_fields(error, classified_code):
    # An untyped tool failure has its own observation. Its fallback code is
    # still available to the owner projection from the recorded event.
    if classified_code == 'tool_failed' and not refusal_code(error):
        return {}
    code = registered_refusal_code(error, classified_code)
    return {'problem': problem(code)} if code in REGISTRY else {}


def _record_code(record):
    problem_type = record.get('type') if isinstance(record, dict) else None
    if isinstance(problem_type, str) and problem_type.startswith('urn:still:refusal:'):
        return problem_type.removeprefix('urn:still:refusal:')
    return None


def pending_problems(steps, *, lang='ko'):
    """Read unresolved refusal records from the paired tool trail."""
    from .agent_runtime import (CODE_ACTIONS, FAILED_CALL_STATES, RECOVERED,
                                recorded_evidence, refused_rows, step_recovery)

    codes = {}
    recovered = step_recovery(steps)
    sent_later = set()
    for index in range(len(steps) - 1, -1, -1):
        _tool, action, state, detail, _reason = steps[index]
        if action in CODE_ACTIONS:
            for row in refused_rows(detail):
                if not row.get('input_digest') or row['input_digest'] not in sent_later:
                    codes.setdefault(_record_code(row.get('problem')) or 'code_run_failed', None)
            if state == 'succeeded':
                sent_later.update(recorded_evidence(detail).get('effect_digests') or ())
        if state == 'withheld':
            evidence = recorded_evidence(detail)
            code = evidence.get('refused_because')
            if evidence.get('state') == 'refused' and isinstance(code, str) and code in REGISTRY:
                codes.setdefault(code, None)
        if state not in FAILED_CALL_STATES or recovered.get(index) == RECOVERED:
            continue
        code = _record_code(detail.get('problem')) or detail.get('code')
        if isinstance(code, str) and code:
            codes.setdefault(code, None)
    return [problem(code, lang=lang) for code in codes]


INPUT_NOTICE_KIND = 'refusal_input_needed'


def input_notice_text(store, job):
    """A public lookup can ask for its missing input in the owner's conversation."""
    from .telegram_locale import owner_language
    return resolution_message(problem('input_required', lang=owner_language(store, job['id'])))


def input_notice_current(service, job):
    return (job and job['status'] in ('failed', 'partial') and not service.work_stopped(job['id'])
            and not service.store.work_turn_forgotten(job['id']))


def queue_refusal_notice(service, job, since):
    """Send a missing-input question via the Work's authenticated conversation.

    The registry records hard stops and their documented next steps in Evidence.
    Read recovery is observed in the Work trail. A baseline question and an exact
    approval require the original gate's bound notice (#1900), which carries
    the settlement day or the exact effect.
    """
    from .preparations import CHANNEL_WEB
    from .quickstart_store import NOTICE_PROJECTION

    if not input_notice_current(service, job):
        return
    store = service.store
    work_id = job['id']
    steps = service.work_steps(work_id, since=since)
    if not any(_record_code(record) == 'input_required' for record in pending_problems(steps)):
        return
    target = service.preparations_service.notice_job(job)
    if target['channel'] != CHANNEL_WEB or target.get('chat_id') is not None:
        service.queue_notification(job, INPUT_NOTICE_KIND)
        return
    text = input_notice_text(store, job)
    with store.db() as db:
        db.execute(
            "INSERT INTO messages(role,content,channel,created,workspace_id,job_id,delivery_projection) "
            "SELECT 'assistant',?,?,?,?,id,? FROM jobs WHERE id=? AND status IN ('failed','partial') "
            "AND NOT EXISTS (SELECT 1 FROM messages WHERE job_id=? AND delivery_projection=? AND content=?)",
            (text, CHANNEL_WEB, time.time(), job.get('workspace_id'), NOTICE_PROJECTION, work_id,
             work_id, NOTICE_PROJECTION, text))
