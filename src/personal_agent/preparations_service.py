"""Preparations coordination extracted from AgentService (#21).

AgentService remains the composition root and owns all mutable service state.
The collaborator uses the service on every call, including calls between moved
methods, preserving service forwarding entry points and patch targets. Scheduling,
approvals, budgets, recovery, secrets and database transactions are unchanged.
The existing preparations.Preparations store retains persistence ownership.
"""

import json
import os
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone

from . import entrusted_lines as el
from . import condition_checks as checks
from .line_decisions import LineDecisions
from .line_ledger import LineLedger
from . import preparations as prep
from . import premise_changes
from . import line_pace
from . import line_terms as lt
from . import owner_model as om
from . import work_status as ws
from .agent_runtime import WORK_STOP_KEEP, WORK_STOP_KEY, ToolError, WorkLedger, not_run, ran_field
from .runtime_shared import SKILL_ACTIONS
from .api_credentials import CredentialError
from .conversation_handoff import JUDGMENT_NO, JUDGMENT_YES
from .conversation_projection import earlier_turn_line
from .messages import LANGUAGES, msg
from .telegram_locale import owner_language
from .quickstart_store import forgotten_turn, owner_words_work
from .prompt_files import prompt
from .providers import ProviderError
from .procedures import digest as source_digest
from .quickstart_service import (LOG, PREPARATION_CONVERSATION_CHARS,
                                 PREPARATION_CONVERSATION_TURNS, PREPARED_IDS_PREFIX,
                                 UNATTENDED_APPROVAL_TEXT, prepared_ids)


#: #1688 (#1619 R6a): the live switch for routing a frequent commanded ``send`` row's runs through the
#: ``when_needed`` notify judgment (``prep.frequent_send_row``), read at call time from this environment
#: variable: ``off`` (default, and any other value), ``on``, or ``alternate`` (on when the KST date of the
#: run's clock, the preparations clock, is even), so on-days and off-days can be compared live.
FREQUENT_NOTIFY_JUDGMENT = 'STILL_FREQUENT_NOTIFY_JUDGMENT'
LINE_TASK_JUDGMENT_ZONE = timezone(timedelta(hours=9))


def switch_on(name, now, environ=None):
    """Whether the live switch ``name`` is on at ``now``: ``on``, or ``alternate`` on an even KST date."""
    mode = str((os.environ if environ is None else environ).get(name) or 'off').strip().lower()
    if mode == 'on':
        return True
    if mode == 'alternate':
        return datetime.fromtimestamp(now, LINE_TASK_JUDGMENT_ZONE).day % 2 == 0
    return False


def frequent_notify_judgment_on(now, environ=None):
    """Whether a frequent ``send`` row's run started at ``now`` goes through the notify judgment (#1688)."""
    return switch_on(FREQUENT_NOTIFY_JUDGMENT, now, environ)


#: #2107: what the schedules a Work set up do, as its outcome judgment reads it; shared by its rows.
SCHEDULED_WORK_CHARS=3000

class SchedulingAuthority:
    """#1757: the scheduling-authority questions of one schedule call, asked together.

    The save path registers each question it will read (``ask``); the first answer it reads asks every
    question registered so far in one structured judgment (``scheduling_authority``).  An engine that
    cannot answer a structured question, and a question registered after that one call, are asked alone,
    exactly as before #1757, in the order the save path reads them.  A field the one call could not answer
    is unavailable, which every reader already treats as no (fail-closed).
    """

    REQUEST, LINE, COMMAND = 'requested', 'line_today', 'commanded'

    def __init__(self, judge, words, conversation, clock):
        self.judge, self.words, self.conversation, self.clock = judge, words, conversation, clock
        self.questions, self.answers, self.batched = {}, {}, False

    def ask(self, name, text):
        if name not in self.answers:
            self.questions[name] = text

    def answer(self, name):
        if name in self.answers:
            return self.answers[name]
        if not self.batched:
            self.batched = True
            together = self.judge.scheduling_authority(
                self.words, self.conversation, self.clock, request=self.questions.get(self.REQUEST),
                line=self.questions.get(self.LINE), command=self.questions.get(self.COMMAND))
            if together is not None:
                self.answers.update(together)
                if name in self.answers:
                    return self.answers[name]
        text = self.questions[name]
        if name == self.COMMAND:
            judged = self.judge.commanded_action_run(self.words, text, self.conversation, clock=self.clock)
        else:
            judged = self.judge.explicit_preparation_request(self.words, text, self.conversation)
        self.answers[name] = judged
        return judged

    def yes(self, name):
        return self.answer(name).outcome == JUDGMENT_YES


#: #780: the daily plan's brief: a method for reading the day, never a topic.
DAY_PLAN_LINES = prompt('day_plan_lines')
DAY_PLAN_GOAL = prompt('day_plan') + '\n\n' + DAY_PLAN_LINES
#: #780: the store config row for the daily plan: ``{'row': id}`` once set up, ``{'opted_out': True}``
#: after the owner cancelled or deleted it.
DAY_PLAN_KEY = 'day_plan'
#: #780: the recent conversation a plan run is shown, as an owner-present Work is.
PLAN_HISTORY_MESSAGES = 16
BUNDLE_SETTLE_SECONDS = 1800
#: Finished runs of one row with no change sent before the next run is told so.
ROW_NOTHING_SENT_RUNS = 3
#: The owner's own messages a commanded row's run reads, the newest kept, each cut to this length.
ROW_OWNER_WORDS, ROW_OWNER_WORDS_CHARS = 5, 900
BUNDLE_CHARS = el.BUNDLE_CHARS


#: #1270 review: the states whose row the scheduler still runs (a run's own row is running).
LIVE_SCHEDULE_STATES=(prep.STATE_RUNNING,prep.STATE_SCHEDULED)
#: ``_record_line_read``: take the day-rule mark at the moment of recording.
CURRENT_MARK=object()


#: A run's job row (``j``) with whether its result reached the owner by its watch notification or in a bundle.
#: One parameter: ``prep.NOTIFY_KIND``.
REACHED_COLUMNS=("j.*,EXISTS(SELECT 1 FROM telegram_notifications n WHERE n.job_id=j.id AND n.kind=? AND n.state='sent') "
                 "AS notified, EXISTS(SELECT 1 FROM tool_events b JOIN jobs bundle ON bundle.id=json_extract(b.detail,'$.bundle_id') "
                 "WHERE b.job_id=j.id AND b.tool='line_bundled' "
                 "AND NOT EXISTS(SELECT 1 FROM tool_events s WHERE s.job_id=b.job_id AND s.tool='line_bundle_suppressed' "
                 "AND json_extract(s.detail,'$.bundle_id')=bundle.id "
                 "AND json_extract(s.detail,'$.line_id')=json_extract(b.detail,'$.line_id')) "
                 "AND (bundle.delivery='sent' OR (bundle.channel='web' AND bundle.delivery='none'))) AS bundled")
#: #2313: how many held-back answers a run is shown, and how much of each.
UNSENT_ANSWERS,UNSENT_CHARS=3,1500


class PreparationsService:
    """Preparation operations over one owning service's existing state."""

    def __init__(self, service):
        self.service = service
        #: #1896: per Work, the lines whose entrusting was judged (line id -> root id or None); bounded.
        self._entrust_judged = {}

    @property
    def terms_service(self):
        """#1838: an entrusted line's terms (draft, owner confirmation, reviews)."""
        from .line_terms_service import TermsService
        return TermsService(self)

    @property
    def protective_orders(self):
        from .protective_orders import ProtectiveOrders
        return ProtectiveOrders(self.service)

    @property
    def ledger_service(self):
        """#1831: an entrusted line's ledger (daily settlement from Still's own reads, progress, losses)."""
        from .line_ledger_service import LedgerService
        return LedgerService(self)

    def failed_preparation_watch_goals(self, job_id):
        """Redacted goals of this Work's failed bounded-watch attempts.

        Reconstruct from the normal tool Evidence so the retry guard survives
        a resumable Work and a service restart. The running event already
        stores the goal with the standard secret redactor; failed events pair
        it by tool-call ID and stable refusal code.
        """
        service=self.service
        with service.store.db() as db:
            rows=db.execute("SELECT status,detail FROM tool_events WHERE job_id=? AND tool='schedule_preparation' ORDER BY id",
                            (job_id,)).fetchall()
        goals_by_call={}
        failed=[]
        for row in rows:
            try:detail=json.loads(row['detail'])
            except (TypeError,ValueError):continue
            call_id=detail.get('call_id')
            if not isinstance(call_id,str):continue
            if row['status']=='running' and detail.get('host_action')=='schedule_preparation':
                args=detail.get('arguments')
                goal=args.get('goal') if isinstance(args,dict) else None
                if isinstance(goal,str) and not goal.startswith('[가림:'):
                    goals_by_call[call_id]=goal
            elif row['status']=='failed' and detail.get('code')=='invalid_window':
                goal=goals_by_call.get(call_id)
                if goal:failed.append(goal)
        return failed

    def repeats_refused_watch(self, job_id, goal):
        """Whether ``goal`` repeats a watch this Work was refused for lacking a window (#860, #173 slice B).

        The guard keeps a refused repeated check from fanning out into dated
        one-time preparations.  The same stored goal text is the exact identity;
        any other wording is the Judgment AI's ``same_preparation_goal`` call
        (asked only here, never per turn) instead of a particle/filler table.
        Unavailable keeps the guard closed: the worker's correction, a window,
        is always open to it.
        """
        service=self.service
        refused=service.failed_preparation_watch_goals(job_id)
        if not refused:
            return False
        if goal in refused:
            return True
        judged=service.decision_judge.same_preparation_goal(goal,refused,work_id=job_id)
        return judged.outcome!=JUDGMENT_NO

    def declined_before(self, job_id, goal, now, judge=None, *, owner_message='', conversation=''):
        """Did the owner recently decline a proposal of this same preparation (#582)?

        The same stored goal text is the exact identity; any other wording is the
        Judgment AI's ``declined_preparation_goal`` call, asked only when there are
        declined goals.  Unavailable lets the proposal through: it still waits for
        the owner's yes.  ``judge`` is the caller's ``ConversationJudgments`` (#583: the look-back's own).

        #2026: a decline holds against the AI's own initiative.  In a Work the owner's own words started, those
        words are newer than every decline, so the same judgment reads them (``owner_message``): work they direct
        is not the declined proposal again, even with the same goal text.  Unavailable keeps an exact match closed.
        """
        service=self.service
        declined=service.preparations.declined_goals(now)
        if not declined:return False
        exact=goal in declined
        if exact and not owner_message:return True
        judged=(judge or service.decision_judge).declined_preparation_goal(
            goal,declined,work_id=job_id,**({'owner_message':owner_message,'conversation':conversation} if owner_message else {}))
        return judged.outcome==JUDGMENT_YES or (exact and judged.outcome!=JUDGMENT_NO)

    def prepared_text(self, job):
        """The bounded "Prepared for you" section for this Work, or None (#659).

        Fresh answers of owner-accepted ``prepare`` preparations, stored
        secrets redacted.  A failure here never blocks the turn.
        """
        service=self.service
        try:
            now=service.preparations.clock()
            rows=service.preparations.fresh(now,exclude_job=job.get('id'))
            text=prep.render_prepared(rows,now,service._redact_known_secrets) if rows else None
            if text and not service.unattended_work(job):
                # #780: which results were placed in the context of a Work the owner started, once per
                # Work: the observed half of a hit.  Whether one was useful is the daily plan's own judgment.
                shown=[row['id'] for row in rows if 'prep:'+row['id'] in text]
                try:service.preparations.record_offered(job.get('id'),shown,now)
                except Exception:LOG.info('prepared answers shown but not recorded job=%s',job.get('id'))
            return text
        except Exception:
            LOG.warning('prepared answers unavailable job=%s',job.get('id'))
            return None

    def preparation_conversation(self, job, *, own_channel=False):
        """The exchange before this Work's request, as the acceptance judgment reads it (#573).

        The last ``PREPARATION_CONVERSATION_TURNS`` earlier owner and assistant
        rows, labelled as earlier Works like the plan call's (#170), document
        excerpts left out (#826), stored secrets redacted and the text bounded.
        '' when there is none or it cannot be read; the judgment then reads the
        message alone, as before.  #2120: ``own_channel`` leaves out what was said on another surface.
        """
        service=self.service
        try:
            rows=service.store.history(through=job['id'])
            if not rows or rows[-1].get('job_id')!=job['id']:return ''
            if own_channel:rows=[row for row in rows if row.get('channel')==rows[-1].get('channel')]
            earlier=service.planner_history(rows,service.store.config('file_workspace_document_jobs',[]))
            earlier=earlier[-PREPARATION_CONVERSATION_TURNS:]
            try:
                from .current_context import host_zone
                _zone,tz=host_zone(service.store)
            except Exception:
                tz=None
            lines=[earlier_turn_line(row,{'role':row['role'],'content':service._redact_known_secrets(row.get('content') or '')},tz)
                   for row in earlier]
            return '\n'.join(lines)[-PREPARATION_CONVERSATION_CHARS:]
        except Exception:
            LOG.info('preparation conversation unavailable job=%s',job.get('id'))
            return ''

    def preparation_fields(self, args, now, refused_watch=None):
        """The validated fields of one ``schedule_preparation`` call (#659), or a ``PreparationRefusal``.

        Shared by the worker's tool and the look-back's suggestions (#583), so both pass the same
        normalisers.  ``refused_watch(goal)`` is the tool's check that a refused watch is not split.
        """
        service=self.service
        has_check=args.get('check') not in (None,'')
        has_window=args.get('every_minutes') not in (None,'') or args.get('until') not in (None,'')
        kind=args.get('kind')
        if kind not in prep.KINDS:raise prep.PreparationRefusal('invalid_kind')
        # Pilot boundary 1: a stored secret never becomes goal text.
        goal=prep.normalize_goal(service._redact_known_secrets(args.get('goal')),
                                 prep.BRIEF_MAX_CHARS if kind==prep.KIND_PREPARE else prep.GOAL_MAX_CHARS,kind)
        # #393: what the owner reads and accepts, apart from the run's brief (a reminder's goal already is it).
        title,offer=(prep.normalize_offer(service._redact_known_secrets(args.get('title') or ''),
                                          service._redact_known_secrets(args.get('offer') or ''))
                     if kind==prep.KIND_PREPARE else (None,None))
        if not has_window and refused_watch is not None and refused_watch(goal):
            raise prep.PreparationRefusal('window_retry_required')
        zone_name=service.context_observations.settings().get('timezone') or ''
        due_at,timezone=prep.parse_due(args.get('due'),args.get('timezone') or '',zone_name,now)
        # #580: rules and the legacy/window languages are mutually exclusive.
        if args.get('rrule') is not None and (args.get('recurrence') is not None or has_window
                                                 or args.get('max_runs') not in (None,'')):
            raise prep.PreparationRefusal('invalid_rrule')
        recurrence=(prep.normalize_rrule(args['rrule']) if args.get('rrule') is not None else
                    prep.normalize_recurrence(args.get('recurrence')))
        # #719: a watch - every N minutes from due until a deadline, bounded.
        window=None
        requested_until=None
        check_args=None
        if has_check:
            # #1634: each refusal names what to change, so the owner's AI does not retry the same call blind.
            if kind!=prep.KIND_PREPARE or recurrence is not None:
                raise prep.PreparationRefusal('invalid_check',msg('preparations.check_kind'))
            extra=[key for key in ('every_minutes','report_every_minutes','report_times') if args.get(key) not in (None,'')]
            if extra:
                raise prep.PreparationRefusal('invalid_check',msg('preparations.check_extra',keys=', '.join(extra)))
            check_args,interval=checks.parse_for_store(service.store,args['check'])
            until_at=prep.parse_due(args.get('until'),timezone,timezone,now)[0]
            if not due_at<until_at<=due_at+prep.MAX_WINDOW_SECONDS:
                raise prep.PreparationRefusal('invalid_check',msg('preparations.check_until',
                                                                   hours=prep.MAX_WINDOW_SECONDS//3600))
            budget_zone=service.preparations._owner_zone()
            max_wakes=checks.DAILY_WAKES*((datetime.fromtimestamp(until_at,budget_zone).date()-
                                         datetime.fromtimestamp(due_at,budget_zone).date()).days+1)
            runs=max_wakes if args.get('max_runs') in (None,'') else prep._whole_number(args['max_runs'])
            if runs is None or not 1<=runs<=max_wakes:raise prep.PreparationRefusal('invalid_max_runs')
            window=interval,until_at,runs
        elif has_window:
            window=prep.normalize_window(args.get('every_minutes'),args.get('until'),args.get('max_runs'),
                                         due_at,timezone,now,recurrence=recurrence)
            if args.get('until') not in (None,''):
                requested_until=prep.parse_due(args.get('until'),timezone,timezone,now)[0]
        delivery=args.get('delivery')
        if kind==prep.KIND_PREPARE and window and not has_check and delivery=='send' and args.get('every_result') is not True:
            delivery=prep.DELIVERY_WHEN_NEEDED
        when_needed=delivery==prep.DELIVERY_WHEN_NEEDED
        if when_needed and kind!=prep.KIND_PREPARE:raise prep.PreparationRefusal('invalid_delivery')
        delivery_mode=prep.DELIVERY_WHEN_NEEDED if when_needed else None
        report_every_minutes=args.get('report_every_minutes')
        # Send already delivers each check, so an equal report interval adds nothing.
        if delivery=='send' and window and prep._whole_number(report_every_minutes)==window[0]//60:
            report_every_minutes=None
        terms=prep.window_terms(window,recurrence,due_at,timezone,report_every_minutes,delivery_mode,requested_until,
                                report_times=args.get('report_times'))
        return {'kind':kind,'goal':goal,'title':title,'offer':offer,'due_at':due_at,'timezone':timezone,
                'recurrence':recurrence,'window':window,'delivery_mode':delivery_mode,'window_terms':terms,
                'report_every_minutes':report_every_minutes,'report_times':args.get('report_times'),
                'requested_until':requested_until,'check_args':check_args}

    def preparation_channel(self, job, kind, delivery):
        """Where a preparation's results go (#306 review): the surface ``job`` came from, or kept in Still.

        A reminder is sent back to the surface the request came from (Telegram for a request made
        elsewhere, as before); ``CHANNEL_WEB`` keeps the result in Still.
        """
        service=self.service
        surface=service.surface_of(job) if job else None
        return ((surface.name if surface else prep.CHANNEL_TELEGRAM)
                if kind==prep.KIND_REMINDER or delivery in ('send',prep.DELIVERY_WHEN_NEEDED)
                else prep.CHANNEL_WEB)

    def preparation_scheduler(self, job, prompt):
        """The ``schedule_preparation`` handler bound to one Work (#659).

        #717 (owner direction 2026-11-07): what the owner's AI sets up inside a Work the owner's own
        typed message started is ``scheduled`` at once - the owner asked for it or the AI judged it
        serves them - and the owner gets the existing message with a cancel button (act, then tell,
        as C5's ask-less memory policy).  A prepared run still cannot take an approval-requiring
        step (#619), so this schedules reading and reporting only.  A goal the owner declined
        before is scheduled only when the owner's own message asks for it again (judged); otherwise
        it is refused, as before.  A Work the owner did not type - a continuation, a retry, a
        replayed turn - still only proposes; a scheduled run proposes nothing.

        #968: a scheduled run the owner steered (``owner_steer_words``) may replace its own
        preparation (``replaces``, the owner-typed correction path), judged against those words.
        #984: without replaces it may start new work, with that steer recorded as its acceptance.
        """
        service=self.service
        def schedule(args):
            if args.get('line'):args={**args,'line':el.line_id_of(args['line'])}
            # #1710: ``replaces: none`` adds work alongside the command's rows instead of revising one of them.
            alongside=args.get('replaces')=='none'
            if alongside:args={**args,'replaces':None}
            # #780: the daily plan's own run sets up reading-and-reporting work; what it sets up never
            # pays (``SELF_SET``) and cannot schedule in turn, so one misled plan run stays bounded.
            planning=self.day_plan_run(job) and self.day_plan_on()
            resume_offer=args.get('resume_line') is True
            # #961: every prepare is a card with the AI's one-line summary; refused before anything is scheduled.
            if args.get('kind')==prep.KIND_PREPARE and not ' '.join(str(args.get('offer') or '').split()):
                raise not_run(ToolError(str(prep.PreparationRefusal(
                    'offer_required',sent={'kind':prep.KIND_PREPARE,'offer':args.get('offer')})),'offer_required'))
            unattended=service.unattended_work(job)
            if resume_offer and not planning:
                if unattended:
                    raise not_run(ToolError(UNATTENDED_APPROVAL_TEXT,'unattended_run'))
                raise not_run(ToolError(msg('preparations.resume_line_day_plan_only'),'resume_line_day_plan_only'))
            steers=service.owner_steer_words(job)
            steered=bool(unattended and not planning and steers)
            resume=None
            if unattended and not planning:
                # #938: the run of a qualifying line row schedules its line's next piece, and only that.
                # #968/#984: a steered run's own replacement, or work that is not piece-shaped, takes the
                # owner-present path below instead.
                parent=self.piece_parent(job)
                if parent and self.piece_shaped(args,parent['line_id']):
                    return self.schedule_piece(job,parent,args)
                if (parent and parent['origin']==prep.ORIGIN_LINE_RESUME
                        and parent['accepted_by'] in prep.OWNER_ACCEPTED and args.get('line')==parent['line_id']
                        and args.get('kind')==prep.KIND_PREPARE and not args.get('replaces')):
                    resume=parent
                if not steered and resume is None:
                    if parent:
                        return self.schedule_piece(job,parent,args)  # the normal piece shape refusal
                    # #619: a scheduled run leaves no proposal waiting; it says what it would schedule.
                    raise not_run(ToolError(UNATTENDED_APPROVAL_TEXT,'unattended_run'))  # #618: Still refused it, ran: false
            if steered and (not self.own_running_row(job) or args.get('replaces') not in
                            (None, '', prep.preparation_of(job.get('request_key')))):
                # A steer may start work or replace this row; it never replaces another row.
                raise not_run(ToolError(msg('preparations.steered_replace_only'),'unattended_run'))
            now=service.preparations.clock()
            try:
                fields=service.preparation_fields(args,now,lambda goal:service.repeats_refused_watch(job['id'],goal))
                if resume_offer and not self.piece_shaped(args,args.get('line')):
                    raise not_run(prep.PreparationRefusal('invalid_line_resume_offer'))
                spec=(checks.prove(service.store,job['id'],fields['check_args'],fields['window'][0])
                      if fields['check_args'] is not None else None)
            except prep.PreparationRefusal as exc:
                # #785: the failure record keeps only bounded window arguments, never the brief or offer.
                window_args={key:service._redact_known_secrets(str(args.get(key)))[:160]
                             for key in ('every_minutes','until','max_runs','recurrence','due','report_every_minutes','report_times') if args.get(key) not in (None,'')}
                detail=service._redact_known_secrets(str(exc))[:600]+' '+json.dumps(window_args,ensure_ascii=False)
                raise not_run(ToolError(detail,exc.code)) from None
            kind,goal,title,offer=fields['kind'],fields['goal'],fields['title'],fields['offer']
            due_at,timezone,recurrence,window=fields['due_at'],fields['timezone'],fields['recurrence'],fields['window']
            delivery_mode=fields['delivery_mode']
            # #780: what a plan run wants the owner to hear goes where the owner last talked to Still.
            channel=service.preparation_channel(self.owner_last_work() if planning else job,kind,delivery_mode or args.get('delivery'))
            if resume_offer:
                return self.offer_line_resume(job,args.get('line'),fields,channel)
            summary=prep.proposal_summary({'kind':kind,'goal_text':goal,'due_at':due_at,'timezone':timezone,
                                           'recurrence':prep.RECURRENCE_WINDOW if window else recurrence,
                                           'every_seconds':window and window[0],'until_at':window and window[1],
                                           'max_runs':window and window[2],'delivery_mode':delivery_mode,'window_terms':fields['window_terms'],
                                           'channel':channel,'title_text':title,'offer_text':offer,
                                           'check_spec':json.dumps(spec) if spec else None},service.home_zone())
            # #717: the owner's own typed Work (the same test as a direct settings request, #619);
            # #774: a location continuation re-runs an earlier message, so it is not one.
            owner_work=service.owner_typed_work(job) or steered
            # #1234: the owner's correction of work they accepted is judged as that change, over the
            # accepted work and every changed place, not as a new schedule the owner never asked for.
            replaced=(service.preparations.get(args['replaces']) if owner_work and not planning
                      and isinstance(args.get('replaces'),str) else None)
            judged=summary
            if replaced and replaced['state'] in prep.ACTIVE_STATES and prep.has_owner_root(replaced):
                judged=('Change scheduled work the owner already accepted.\nAccepted work: '
                         +prep.proposal_summary(replaced,service.home_zone())+'\nReplacement: '+summary
                         +'\nIts instruction changed at these places:\n'
                         +(prep.hunks_text(prep.changed_hunks(replaced.get('goal_text'),goal)) or 'none'))
            # #717: the judgment no longer decides whether it is scheduled, only who asked: a run the
            # owner asked for keeps what the owner's payment autonomy allows (``self_set_run``).
            # #1757: every scheduling-authority question this call reads is registered first and answered
            # in one structured judgment when the first answer is read.
            words,exchange=service.owner_request_words(job),service.preparation_conversation(job)
            authority=SchedulingAuthority(service.decision_judge,words,exchange,service.preparations.owner_clock(now))
            if owner_work:authority.ask(authority.REQUEST,judged)
            # A steered Work asks no line or command question (both need ``not steered``), so reading its
            # request answer here asks only that one.
            if steered and service.store.outside_content_sources(job['id']) and not (authority.yes(authority.REQUEST) and self.steer_asked(
                    job,('replace this scheduled work with: ' if args.get('replaces') else 'start new scheduled work: ')+summary
                    +'\nits whole instruction changed at these places:\n'
                    +prep.hunks_text(prep.changed_hunks((self.own_running_row(job) or {}).get('goal_text') if args.get('replaces') else '',goal)))):
                # #968, C17 case 3: after outside content, only what the owner's own words asked for, judged
                # over the whole replacement (every changed place of its instruction), not a display preview.
                raise not_run(ToolError(msg('preparations.steer_not_asked'),'unattended_run'))
            accepted_from=(resume['accepted_from'] if resume else
                           steers[-1][0] if steered and not args.get('replaces') else None)
            # #1757: whether the row is accepted never depends on the answers (an owner's own Work is accepted
            # either way; they decide only who asked and under which root), so it is known before asking.
            accepted=(resume['accepted_by'] is not None if resume else bool(accepted_from or planning or owner_work))
            # #766: the preparation this one takes the place of (a changed target or plan); it stops
            # once this one is scheduled. A proposal never stops what is running.
            replaces=args.get('replaces')
            current=None
            if replaces not in (None,''):
                current=service.preparations.get(replaces) if isinstance(replaces,str) else None
                if not current or current['state'] not in prep.ACTIVE_STATES:
                    raise not_run(ToolError(str(prep.PreparationRefusal('replace_not_found')),'replace_not_found'))
                # #780: a plan run adds work; it never stops what the owner or an earlier run set up.
                if not accepted or planning:
                    raise not_run(ToolError(str(prep.PreparationRefusal('replace_not_allowed')),'replace_not_allowed'))
            # #798: the entrusted line this row works for: the replaced row's line, kept through the
            # replacement, or the line the owner's AI continues when the owner starts the same work again.
            line_arg=args.get('line')
            if line_arg=='none':line_arg=None
            elif line_arg in (None,'') and current is None and accepted and not planning and service.owner_typed_work(job):
                # #1169: a Work holding a line it read must say whether this schedule continues it.
                held=self.held_line(job['id'])
                if held:raise not_run(ToolError(msg('lines.refused_line_unnamed',line=held),'line_unnamed'))
            line_id=self.scheduled_line(line_arg,current,accepted=accepted,planning=planning)
            keep_today=False
            standing_end=None
            # #1704: the owner root the new row points at; by default an owner-accepted row gets its own.
            root=resume['root_id'] if resume and resume.get('root_id') else prep.AUTO_ROOT
            commanded=False
            line_end=None
            if (line_id and not current and not recurrence and not resume and not planning
                    and not steered and owner_work and owner_words_work(job)):
                # #1479: the owner's current day, or the owner's next day when the work starts then (an
                # evening ask for work that runs in the morning); the standing never outlives that day.
                today_end=service.preparations.owner_day_end(now)
                end=today_end if due_at<today_end else service.preparations.owner_day_end(today_end)
                if now<=due_at<end and (not window or window[1]<=end):
                    brief=service.lines.current(line_id)
                    if brief:
                        day='today' if end==today_end else "the owner's next day (tomorrow)"
                        authority.ask(authority.LINE,
                                      f"Continue the line {el.line_name(brief)!r} for {day} with the owner's current "
                                      f"payment autonomy. Line task: {brief['task']}. Proposed work: {summary}")
                        line_end=end
            command_ready=bool(not resume and not planning and not steered and owner_work and owner_words_work(job))
            entrusted=None
            if command_ready:
                # #1678, #1704 (C17 as amended by #1703): a schedule the owner's AI sets up to carry out the action
                # the owner's own message commanded is derived work of that command: it points at the Work's
                # command root.  The judgment answers the action from the owner's own words (C17 case 3), and
                # #1727 how long those words ask for it: the root ends there (``commanded_end``), whatever
                # schedule the AI set; a command for recurring, ongoing or conditional work stands until the
                # owner stops it.
                # Codex P1 on #1741: the command is judged over the whole instruction that will run, not the
                # folded preview, and for a replacement over every place it changes the replaced work.
                command_judged=summary
                # #1896: a row of an entrusted line is judged as that line's work, in the same one judgment
                # (#1757): the owner names the line's work, never each check the owner's AI derives from it.
                entrusted=service.lines.current(line_id) if line_id else None
                if entrusted and entrusted['state']==el.STATE_ACTIVE:
                    command_judged=self.entrust_proposal(entrusted)+'\nThis scheduled work is part of it: '+summary
                else:entrusted=None
                if current or len(goal)>prep.BRIEF_PREVIEW_CHARS:
                    command_judged+='\nIts complete instruction:\n'+goal
                if current:
                    command_judged+=('\nIt replaces scheduled work; its instruction changed at these places:\n'
                                     +(prep.hunks_text(prep.changed_hunks(current.get('goal_text'),goal)) or 'none'))
                authority.ask(authority.COMMAND,command_judged)
            asked=bool(owner_work and authority.yes(authority.REQUEST))
            accepted_by=(resume['accepted_by'] if resume else
                         prep.ACCEPTED_OWNER_STEER if accepted_from else
                         prep.ACCEPTED_DAY_PLAN if planning else
                         prep.ACCEPTED_OWNER_REQUEST if asked else
                         prep.ACCEPTED_OWNER_WORK if owner_work else None)
            if line_end is not None and authority.yes(authority.LINE):
                keep_today=True
                asked=True
                accepted_by=prep.ACCEPTED_OWNER_REQUEST
                standing_end=window[1] if window else line_end
            if command_ready and (not asked or current or entrusted):
                # #1740: also when this Work replaces a row, asked for or not: the owner's command now, and the end
                # its words ask for, is the replacement's authority, not the replaced row's end.
                judged_command=authority.answer(authority.COMMAND)
                if judged_command.outcome==JUDGMENT_YES:
                    asked=True
                    accepted_by=prep.ACCEPTED_OWNER_REQUEST
                    commanded=True
                    command_end=service.preparations.commanded_end(judged_command.value,now,due_at)
                    # #1896: the line's standing authority replaces a continuation for the day only (#1479).
                    if entrusted:keep_today=False
                    # Codex P2 on #1734: this action's end is the row's own; the Work's other commanded actions
                    # share the root but keep their own ends.
                    standing_end=command_end
            stopped=None
            try:
                # #582: a goal the owner declined is not set up again unless they ask for it again.
                # #2026: nor is a piece of work the owner entrusted (an active line) that the owner's own message set
                # going: cancelling a schedule ends that schedule, not the line.  The judgments above say whose
                # request the row is; one of them misread never keeps entrusted work from being scheduled.
                if not asked and not (owner_work and line_id) and service.declined_before(
                        job['id'],goal,now,**({'owner_message':words,'conversation':exchange} if owner_work else {})):
                    raise not_run(prep.PreparationRefusal('declined_before'))
                with (service.store.db() if current or line_id or commanded else nullcontext()) as db:
                    if db is not None:
                        db.execute('BEGIN IMMEDIATE')
                        service.store.require_read_checkpoint_writer(db)
                        if commanded and entrusted:
                            # #1896: the owner's words entrusted the line: the root is the line's, not this row's.
                            root=self.record_line_root(db,job,line_id,command_end,now)
                        elif commanded:
                            from . import owner_roots
                            root=owner_roots.command_root(db,now,work_id=job['id'],ends_at=command_end)
                        if resume:
                            live=db.execute('SELECT * FROM preparations WHERE id=?',(resume['id'],)).fetchone()
                            active=db.execute('SELECT status FROM jobs WHERE id=?',(job['id'],)).fetchone()
                            end=resume['standing_end'] or service.preparations.owner_day_end(resume['created_at'],db)
                            if (not live or not prep.Preparations.owns_running(live,job)
                                    or not active or active['status']!='running'
                                    or prep.Preparations.run_refusal(db,job['id'],now)
                                    or service.stop.is_set() or service._stopped_in(db,job['id'])
                                    or recurrence or not now<=due_at<end or (window and window[1]>end)):
                                raise not_run(ToolError(msg('preparations.resume_followup_today'),'unattended_run'))
                            standing_end=end
                        if current:
                            target=db.execute('SELECT * FROM preparations WHERE id=?',(replaces,)).fetchone()
                            if not target or target['state'] not in prep.ACTIVE_STATES:
                                raise not_run(prep.PreparationRefusal('replace_not_found'))
                            if target['accepted_by']!=current['accepted_by']:
                                raise not_run(prep.PreparationRefusal('replace_not_allowed'))
                            target=dict(target)
                            if not commanded:
                                # #1416: a change never stands past the replaced row's end unless the owner's own
                                # words in this Work commanded it (#1740): then its end is the one they asked for.
                                standing_end=target['standing_end']
                            if commanded:
                                pass  # #1740: the Work's command root and the end its words asked for (set above).
                            elif prep.has_owner_root(target):
                                # #1704: a replacement is the same derived work: it keeps the replaced row's root.
                                if asked and line_id:
                                    accepted_by=target['accepted_by']
                                    accepted_from=target['accepted_from']
                                    root=target['root_id']
                                elif not asked and service.owner_typed_work(job) and service.row_standing_refusal(target,db=db) is None:
                                    # #1416: the owner's own typed Work changing work the owner entrusted keeps
                                    # the root the owner gave it, never past the replaced row's end.  A
                                    # replacement first due after that end stays the owner's AI's own, as before.
                                    known,cap=prep.replaced_standing_end(target)
                                    if known and (cap is None or cap>due_at):
                                        accepted_by=target['accepted_by']
                                        accepted_from=target['accepted_from']
                                        standing_end=cap
                                        root=target['root_id']
                                    else:
                                        accepted_by=prep.ACCEPTED_OWNER_WORK
                            elif not asked and target['accepted_by'] not in (*prep.OWNER_ACCEPTED,prep.ACCEPTED_LINE_PIECE_OWNER,
                                                                             prep.ACCEPTED_LINE_INHERIT):
                                # A replacement keeps a self-set row's label unless the owner's own
                                # words asked for this work, judged as a new schedule (#1259).
                                accepted_by=target['accepted_by'] or prep.ACCEPTED_OWNER_WORK
                            if not asked and root is prep.AUTO_ROOT:
                                # #1704: a replacement the owner did not ask for gets only a root it kept above.
                                root=None
                        if (not current and not asked and line_id and accepted_by==prep.ACCEPTED_OWNER_WORK
                                and service.owner_typed_work(job)):
                            # #1568, #1704: work the owner's AI sets up in the owner's own conversation for a line the
                            # owner entrusted is derived work of the line's root: the root of a current row of the
                            # line that stands, never past that row's end.  It stays labelled the AI's own.
                            for parent in db.execute('SELECT * FROM preparations WHERE line_id=? AND state IN (?,?,?,?) '
                                                     'ORDER BY updated_at DESC',(line_id,*prep.ACTIVE_STATES)).fetchall():
                                parent=dict(parent)
                                if not prep.has_owner_root(parent) or service.row_standing_refusal(parent,db=db):
                                    continue
                                known,cap=prep.replaced_standing_end(parent)
                                if known and (cap is None or cap>due_at):
                                    root,standing_end=parent['root_id'],cap
                                    break
                                # #1568 review P2: a row whose authority ends before this work runs leaves the others to try.
                        if (line_id and not commanded and not resume
                                and (root is None or root is prep.AUTO_ROOT and accepted_by not in prep.OWNER_ACCEPTED)):
                            # #1896: work the owner's AI adds to a line the owner entrusted records the line's root.
                            # A row the owner asked for keeps the acceptance root of its own (#1704).
                            from . import owner_roots
                            line_root=owner_roots.standing_line_root(db,now,line_id)
                            if line_root:root=line_root['id']
                        if line_id and prep.line_refusal(db,line_id):
                            raise not_run(prep.PreparationRefusal('line_inactive'))
                    row=service.preparations.create(kind=kind,goal=goal,due_at=due_at,timezone=timezone,recurrence=recurrence,
                                                 channel=channel,created_from=job['id'],
                                                 state=prep.STATE_SCHEDULED if accepted else prep.STATE_PROPOSED,
                                                 accepted_by=accepted_by,accepted_from=accepted_from,
                                                 window=window,delivery_mode=delivery_mode,title=title,offer=offer,
                                                 report_every_minutes=fields['report_every_minutes'],report_times=fields['report_times'],line_id=line_id,
                                                 requested_until=fields['requested_until'],check=spec,db=db,replaces=replaces,
                                                 standing_end=standing_end,root_id=root,
                                                 # #1710: a later owner-typed Work about the same command revises its rows.
                                                 reconcile=bool(service.owner_typed_work(job) and not planning and not alongside))
                    # #574: another Work's identical proposal is this one; the owner's own Work accepts it.
                    already=bool(row.get('already_proposed'))
                    # #1796: what this work rests on, as the owner's AI declared it; replaces the carried keys.
                    unknown=self.declare_premises(db,row,job['id'],args.get('premises'),now)
                    if already and accepted:
                        row=service.preparations.accept(row['id'],accepted_by,accepted_from=accepted_from,db=db,
                                                        replaces=replaces,standing_end=standing_end,root_id=root)
                    if replaces and row['state']==prep.STATE_SCHEDULED and replaces!=row['id']:
                        current_target=dict(db.execute('SELECT * FROM preparations WHERE id=?',(replaces,)).fetchone())
                        if asked:
                            checks.clear_line_plans(service.store,db,line_id)
                        # #1704: a replacement that took the replaced row's root takes over its acceptance too.
                        stopped=service.preparations.cancel(replaces,db=db,successor=(
                            row['id'] if row.get('root_id') and row['root_id']==current.get('root_id') else None))
                        if stopped['changed']:
                            # Keep the dispatch lineage even if either row is later deleted.
                            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                                       (row['id'],'preparation_lineage','replaced',json.dumps({'replaces':replaces,'replaces_root':current_target.get('root_id')}),now))
                            # #1616: the replacement is the commitment's next brief version; its promises carry over.
                            version=service.preparations.revised(db,current_target,row['id'],work_id=job['id'])
                            row={**row,**dict(db.execute('SELECT * FROM preparations WHERE id=?',(row['id'],)).fetchone()),
                                 'brief_versions':version}
                    if keep_today and row['state']==prep.STATE_SCHEDULED and row['accepted_by'] in prep.OWNER_ACCEPTED:
                        self.today_notice(job,row,db)
            except prep.PreparationRefusal as exc:
                raise ToolError(str(exc),exc.code,**ran_field(exc)) from None
            LOG.info('preparation %s id=%s work=%s kind=%s already_proposed=%s',row['state'],row['id'],job['id'],kind,already)
            scheduled=row['state']==prep.STATE_SCHEDULED
            when=prep.local_text(row['due_at'],row['timezone'])
            label='알림' if kind==prep.KIND_REMINDER else '준비'
            if already:
                # The earlier proposal's own message already went; no new message follows for it.
                next_step=(f'이미 제안되어 있던 {when} {label}을 소유자의 요청대로 예약했습니다. 대화로 취소를 요청할 수 있습니다.' if scheduled else
                           f'{when} {label}은 이미 제안되어 있어 새로 만들지 않았습니다. 소유자가 그 제안을 수락해야 예약됩니다(Telegram의 수락 버튼이나 대화로 수락).')
            elif planning:
                next_step=msg('preparations.day_plan_scheduled',when=when)
            else:
                # #1455: managed in the conversation: a cancel button follows, and the owner may just say so.
                next_step=(f'{when}에 {label}을 예약했습니다. 취소 버튼이 담긴 메시지가 따로 가고, 대화로 취소를 요청해도 됩니다.' if scheduled else
                           f'{when} {label}을 제안했습니다. 소유자가 수락해야 예약됩니다(Telegram의 수락 버튼이나 대화로 수락).')
            result={'preparation_id':row['id'],'kind':kind,'state':row['state'],'scheduled':scheduled,
                    'requires_owner_acceptance':row['state']==prep.STATE_PROPOSED,
                    'already_proposed':already,
                    'due':prep.iso(row['due_at'],row['timezone']),'due_local':when,'now_local':prep.local_text(now,row['timezone']),
                    'recurrence':row['recurrence'] or 'none','delivery':service.preparation_delivery(row),
                    'accepted_by':row['accepted_by'],'accepted_from':row.get('accepted_from'),'next_step':next_step}
            if unknown:result['premises_unknown']=unknown
            if scheduled and not planning and service.row_standing_refusal(row):
                # #1480: told when it is set up, so the owner learns in this reply that its runs cannot pay.
                result['payment']=msg('preparations.payment_not_entrusted',standing=service.row_payment_text(row))
            if row.get('line_id'):
                result['line_id']=row['line_id']
                if scheduled and service.owner_typed_work(job):
                    brief=service.lines.readable(row['line_id'])
                    note=self.line_schedule_note(brief,row)
                    if note:result['line_schedule_note']=note
            if spec:
                result['check']={key:spec['arguments'][key] for key in ('hosts','secrets')}
                result['check'].update(digest=spec['digest'],every_seconds=spec['every_seconds'])
                result['next_step']+=' '+msg('checks.scheduled')
                if note:=checks.printed_note(service.store,job['id'],spec):result['next_step']+=' '+note
            if stopped:
                self.withdraw_cancelled_location(stopped)
                LOG.info('preparation replaced id=%s by=%s work=%s changed=%s',replaces,row['id'],job['id'],stopped['changed'])
                result['replaced']={'preparation_id':replaces,'title':prep.owner_title(stopped),'state':stopped['state'],
                                    **(row.get('brief_versions') or {})}
                result['next_step']+=' '+msg('preparations.replaced_stops',id=replaces,title=prep.owner_title(stopped))
            revised=row.get('revised')
            if revised:
                # As for an explicit replacement: a revised running row's waiting location request is withdrawn.
                self.withdraw_cancelled_location(service.preparations.get(revised['preparation_id']) or {'state':None})
                result['revised']=revised
                result['next_step']+=' '+msg('preparations.reconcile_revised',id=revised['preparation_id'],title=revised['title'])
            left=self.checks_left(replaces if stopped else revised['preparation_id'] if revised else None,row)
            if left:
                result['checks_left']=left
                result['next_step']+=' '+msg('preparations.checks_left',checks=json.dumps(left,ensure_ascii=False))
            # #1616: the earlier brief is kept for an exact undo, and the earlier row's report promises carry over.
            versioned=revised or (result.get('replaced') if result.get('replaced',{}).get('brief_version') else None)
            if versioned:
                result['next_step']+=' '+msg('preparations.brief_version_kept',previous=versioned['previous_brief_version'],
                                              id=versioned['preparation_id'])
                promises=versioned.get('carried_report_promises')
                if promises:
                    shown=[*promises.get('report_times',[]),
                           *([f"every {promises['report_seconds']//60} min"] if promises.get('report_seconds') else [])]
                    result['next_step']+=' '+msg('preparations.report_promises_carried',promises=', '.join(shown))
                if versioned.get('report_interval_not_carried'):
                    result['next_step']+=' '+msg('preparations.report_interval_not_carried',
                                                  minutes=versioned['report_interval_not_carried'])
            if scheduled and not planning:
                # #1482: what else still runs, so the reply says what was stopped and what was not from Still's rows,
                # not from what the worker assumed it replaced.
                others=service.preparations.active_rows(exclude=(row['id'],replaces if isinstance(replaces,str) else None,
                                                               revised['preparation_id'] if revised else None))
                if others:
                    result['still_active']=[{'preparation_id':other['id'],'title':prep.owner_title(other),
                                             'runs_can_order':service.row_standing_refusal(other) is None} for other in others]
                    result['next_step']+=' '+msg('preparations.still_active')
            if window:
                result.update(every_minutes=row['every_seconds']//60,until=prep.iso(row['until_at'],row['timezone']),
                              max_runs=row['max_runs'],
                              # #404: the model sees when its last check is (#701: at most until).
                              last_check=prep.iso(row['until_at'] if spec else prep.last_slot(row),row['timezone']))
                if spec:result.pop('every_minutes')
                terms=prep.stored_window_terms(row)
                if terms.get('requested_until') is not None:
                    result.update(requested_until=prep.iso(terms['requested_until'],row['timezone']),
                                  covering_every_minutes=terms['covering_every_minutes'])
                if terms.get('recurrence'):result['window_recurrence']=terms['recurrence']
                if terms.get('report_seconds'):result['report_every_minutes']=terms['report_seconds']//60
                if terms.get('report_times'):result['report_times']=terms['report_times']
            return result
        return schedule

    def checks_left(self, replaced_id, row):
        """#2131: the checks set up beside a replaced row that still run, which its replacement cannot address.

        A check acts under the command of the Work that set it up, so a row of a later Work never hands it a
        plan.  The Work that replaces the row is told, while it can still set the check up again as its own.
        """
        replaced=self.service.preparations.get(replaced_id) if replaced_id else None
        if not replaced or not replaced.get('line_id') or replaced['created_from'] in (None,row['created_from']):return []
        return [{'preparation_id':other['id'],'title':prep.owner_title(other)}
                for other in self.line_rows(replaced['line_id'])
                if other.get('check_spec') and other['created_from']==replaced['created_from']
                and other['id'] not in (replaced['id'],row['id'])
                and other['state'] in (prep.STATE_SCHEDULED,prep.STATE_RUNNING,prep.STATE_PAUSED)]

    def offer_line_resume(self, job, line_id, fields, channel):
        """#1027: make an offer through #659 without scheduling or changing the line."""
        service=self.service
        try:
            with service.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                service.store.require_read_checkpoint_writer(db)
                if prep.Preparations.run_refusal(db,job['id'],service.preparations.clock()):
                    raise not_run(ToolError(UNATTENDED_APPROVAL_TEXT,'unattended_run'))
                row=service.preparations.create(kind=fields['kind'],goal=fields['goal'],due_at=fields['due_at'],
                                                timezone=fields['timezone'],recurrence=None,channel=channel,
                                                created_from=job['id'],state=prep.STATE_PROPOSED,
                                                delivery_mode=fields['delivery_mode'],title=fields['title'],offer=fields['offer'],
                                                origin=prep.ORIGIN_LINE_RESUME,line_id=line_id,db=db)
        except prep.PreparationRefusal as exc:
            raise ToolError(str(exc),exc.code,**ran_field(exc)) from None
        return {'preparation_id':row['id'],'kind':row['kind'],'state':row['state'],'scheduled':False,
                'requires_owner_acceptance':True,'accepted_by':None,'line_id':line_id,
                'due':prep.iso(row['due_at'],row['timezone']),'delivery':service.preparation_delivery(row),
                'next_step':msg('preparations.line_resume_proposed')}

    def piece_parent(self, job):
        """#938 (D1): the row ``job`` is the current run of, when that run may schedule its line's next piece.

        A one-off or repeating ``prepare`` row of a line the owner set up (not a look-back line), that the
        owner accepted, that an owner-typed Work set up, or that is itself a piece; never the look back's,
        the daily plan's or a periodic account's row.  Only the slot's current Work counts (a continuation
        keeps the slot, ``continue_run``).  None for every other unattended run, which stays refused.
        """
        service=self.service
        preparation_id=prep.preparation_of((job or {}).get('request_key'))
        row=service.preparations.get(preparation_id) if preparation_id else None
        if not (row and row.get('line_id') and row['kind']==prep.KIND_PREPARE
                and row.get('origin') in (None,prep.ORIGIN_LINE_PIECE,prep.ORIGIN_LINE_RESUME)
                and row.get('accepted_by') in prep.LINE_PIECE_PARENTS
                and row['state']==prep.STATE_RUNNING and row.get('last_run_job_id')==job.get('id')):
            return None
        if service.lines.provenance(row['line_id']).get('by')=='look-back':return None
        return row

    @staticmethod
    def piece_misfits(args, line_id=None):
        """#938: the arguments that keep a call from being one plain ``prepare`` of the run's own line."""
        wrong={} if args.get('kind')==prep.KIND_PREPARE else {'kind':args.get('kind')}
        if args.get('line') not in (None,'',line_id):wrong['line']=args.get('line')
        wrong.update({key:args[key] for key in
                      ('recurrence','rrule','every_minutes','until','max_runs','report_every_minutes','report_times','replaces','check')
                      if args.get(key) not in (None,'')})
        return wrong

    def piece_shaped(self, args, line_id=None):
        """#938: whether a ``schedule_preparation`` call is one plain ``prepare`` of the run's own line."""
        return not self.piece_misfits(args,line_id)

    def schedule_piece(self, job, parent, args):
        """#938: schedule the next piece of ``parent``'s line from its run ``job`` (D1-D6).

        The piece is one ``prepare`` of the same line, with no recurrence, window or ``replaces``.  Its
        goal is the handoff the run writes.  Who stands behind it, where it goes and how it is told are
        inherited from ``parent`` and never read from the call: ``prep.piece_standing`` (payment follows
        the chain's owner-accepted root and its cutoff), the parent's channel and delivery
        mode.  The parent run, line and bounds are re-checked in the same transaction that keeps one
        child per run.  No proposal, no message, no declined-goal judgment: the owner's line and its stop
        control stand for it.
        """
        service=self.service
        def refused(code,sent=None):
            return not_run(ToolError(str(prep.PreparationRefusal(code,sent=sent)),code))
        wrong=self.piece_misfits(args,parent['line_id'])
        if wrong:
            raise refused('line_piece_invalid',{key:service._redact_known_secrets(str(value))[:80]
                                                for key,value in wrong.items()})
        now=service.preparations.clock()
        try:
            fields=service.preparation_fields(args,now)
        except prep.PreparationRefusal as exc:
            raise not_run(ToolError(service._redact_known_secrets(str(exc))[:600],exc.code)) from None
        accepted_by=prep.piece_standing(parent)
        if accepted_by is None:raise refused('line_piece_invalid')
        try:
            ledger = getattr(service.current_decision_budget(),'ledger',None)
            with service.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                service.store.require_read_checkpoint_writer(db)
                current = db.execute('SELECT status FROM jobs WHERE id=?',(job['id'],)).fetchone()
                refusal=prep.Preparations.run_refusal(db,job['id'],now)
                if refusal in (prep.LINE_STOPPED,prep.LINE_UNREADABLE):raise refused('line_stopped')
                if refusal:raise not_run(ToolError(UNATTENDED_APPROVAL_TEXT,'unattended_run'))
                if (not current or current['status'] not in ('queued','running')
                        or (ledger is not None and (current['status']!='running' or ledger.lapse(db=db))) or service.work_stopped(job['id'])):
                    raise refused('line_piece_invalid')
                row=service.preparations.create(kind=prep.KIND_PREPARE,goal=fields['goal'],due_at=fields['due_at'],
                                                timezone=fields['timezone'],recurrence=None,channel=parent['channel'],
                                                created_from=job['id'],state=prep.STATE_SCHEDULED,accepted_by=accepted_by,
                                                delivery_mode=parent.get('delivery_mode'),title=fields['title'],offer=fields['offer'],
                                                origin=prep.ORIGIN_LINE_PIECE,line_id=parent['line_id'],
                                                piece_of=prep.slot_key(job['request_key']),db=db,
                                                standing_end=parent['standing_end'],
                                                # #1704: a piece is derived work of its parent's root (#973).
                                                root_id=parent['root_id'] if prep.has_owner_root(parent) else None)
        except prep.PreparationRefusal as exc:
            raise ToolError(str(exc),exc.code,**ran_field(exc)) from None
        replaced=bool(row.get('piece_replaced'))
        revised=bool(row.get('revised'))
        with service.store.db() as db:
            left=service.preparations.pieces_left_today(db,row['line_id'],now)
        # #1385: the time was moved to the lead time; the run is told, not refused.
        moved=row['due_at']>fields['due_at']
        LOG.info('line piece %s id=%s line=%s work=%s',('replaced' if replaced else 'scheduled'),row['id'],row['line_id'],job['id'])
        when=prep.local_text(row['due_at'],row['timezone'])
        return {'preparation_id':row['id'],'kind':row['kind'],'state':row['state'],'scheduled':True,
                'requires_owner_acceptance':False,'already_proposed':False,'replaced_pending':replaced,
                'due':prep.iso(row['due_at'],row['timezone']),'due_local':when,'now_local':prep.local_text(now,row['timezone']),
                'recurrence':'none','delivery':service.preparation_delivery(row),'accepted_by':row['accepted_by'],
                'line_id':row['line_id'],'pieces_left_today':left,
                **({'requested_due':args['due']} if moved else {}),
                **({'revised_pending':True} if revised else {}),
                'next_step':msg('preparations.line_piece_scheduled',when=when)
                +(' '+msg('preparations.line_piece_due_moved',minutes=prep.PIECE_LEAD_SECONDS//60) if moved else '')
                +(' '+msg('preparations.reconcile_piece_revised') if revised else '')}

    def scheduled_line(self, line, replaced, *, accepted, planning):
        """#798: the line a new row is linked to, or None; a refusal when it cannot be."""
        inherited=(replaced or {}).get('line_id')
        if line in (None,''):
            if not inherited or self.service.lines.provenance(inherited).get('by')!='look-back':return inherited
            line=inherited
        if not isinstance(line,str):
            raise not_run(ToolError(msg('lines.refused_line_not_found'),'line_not_found'))
        if inherited and inherited!=line:
            raise not_run(ToolError(msg('lines.refused_line_mismatch'),'line_mismatch'))
        stood=self.service.lines.provenance(line).get('by')=='look-back'
        if stood and not self.line_announced(line):
            raise not_run(ToolError(msg('lines.refused_line_not_announced'),'line_not_announced'))
        if (planning or not accepted) and not (planning and stood and self.line_announced(line)):
            # A plan run or a proposal never continues the owner's line on its own.
            raise not_run(ToolError(msg('lines.refused_unattended_run'),'unattended_run'))
        brief=self.service.lines.readable(line)
        if brief is None:
            raise not_run(ToolError(msg('lines.refused_line_not_found'),'line_not_found'))
        if brief['state']!=el.STATE_ACTIVE:
            raise not_run(ToolError(msg('lines.refused_line_stopped'),'line_stopped'))
        return line

    def day_plan_run(self, job):
        """Whether ``job`` is a run of the daily plan itself (#780), not of something it set up."""
        preparation_id=prep.preparation_of((job or {}).get('request_key'))
        if preparation_id is None:return False
        row=self.service.preparations.get(preparation_id)
        return bool(row and row.get('origin')==prep.ORIGIN_DAY_PLAN)

    def owner_last_work(self):
        """The newest Work no schedule started (#780): where the owner last talked to Still, or None."""
        with self.service.store.db() as db:
            row=db.execute("SELECT * FROM jobs WHERE request_key IS NULL OR (request_key NOT LIKE ? AND request_key NOT LIKE 'line-announce:%' AND request_key NOT LIKE 'line-bundle:%') ORDER BY created DESC LIMIT 1",
                           (prep.REQUEST_KEY_PREFIX+'%',)).fetchone()
        return dict(row) if row else None

    def look_back_on(self):
        """The owner's look-back switch (and the pause above it), which the daily plan follows (#780)."""
        settings=self.service.owner_model.settings()
        return bool(settings.get('enabled') and settings.get('dream'))

    def day_plan_on(self):
        """Whether the daily plan may run and schedule now (#780): the switch is on and the owner has not opted out."""
        return self.look_back_on() and not (self.service.store.config(DAY_PLAN_KEY,{}) or {}).get('opted_out')

    def ensure_day_plan(self, now):
        """Keep the daily plan as the owner left it (#780); the row it created, or None.

        ``DAY_PLAN_KEY`` remembers the row Still set up.  When that row is cancelled or no longer
        exists (the owner deleted it from the list), that is the owner's no: it is recorded as an
        opt-out and nothing is set up again until the owner turns the look back on again
        (``day_plan_opt_in``).  While the look-back switch is off, the plan's due slots pass unrun
        and no plan is created.  The plan is one ordinary daily ``prepare`` whose result is kept;
        the owner changes its time or pauses it like any other.  Its brief is a method
        (``prompts/day_plan``), never a topic.
        """
        service=self.service
        state=dict(service.store.config(DAY_PLAN_KEY,{}) or {})
        if state.get('opted_out'):return None
        row=service.preparations.get(state['row']) if state.get('row') else None
        if state.get('row') and (row is None or row['state']==prep.STATE_CANCELLED):
            service.store.put(DAY_PLAN_KEY,{'opted_out':True})
            LOG.info('daily plan opted out id=%s',state['row'])
            return None
        if not state.get('row'):
            # The row and its marker are two writes: a stop between them leaves an active plan with
            # no marker.  That plan is the one Still set up; it is tracked again, never doubled.
            row=service.preparations.day_plan()
            if row and row['state'] in prep.ACTIVE_STATES:service.store.put(DAY_PLAN_KEY,{'row':row['id']})
            else:row=None
        on=self.look_back_on()
        if row:
            # The tracked plan is the owner's to shape: one they gave an end (no repeat, an end
            # date) stays finished and is not replaced by a new indefinite one.
            if not on and row['state'] in prep.ACTIVE_STATES:service.preparations.defer(row['id'],now)
            return None
        if not on:return None
        from .current_context import resolve_local_timezone
        timezone=self.home_zone() or resolve_local_timezone(service.store)
        today=datetime.fromtimestamp(now,prep.zone(timezone)).replace(hour=prep.DAY_PLAN_HOUR,minute=prep.DAY_PLAN_MINUTE,
                                                                      second=0,microsecond=0).timestamp()
        first=today if today>now else prep.next_due(today,timezone,'daily',now)
        row=service.preparations.create(kind=prep.KIND_PREPARE,goal=DAY_PLAN_GOAL,due_at=first,timezone=timezone,
                                        recurrence='daily',channel=prep.CHANNEL_WEB,created_from=None,
                                        state=prep.STATE_SCHEDULED,accepted_by=prep.ACCEPTED_DAY_PLAN,
                                        title=msg('preparations.day_plan_title'),offer=msg('preparations.day_plan_offer'),
                                        origin=prep.ORIGIN_DAY_PLAN)
        service.store.put(DAY_PLAN_KEY,{'row':row['id']})
        LOG.info('daily plan set up id=%s due=%s',row['id'],prep.iso(row['due_at'],timezone))
        return row

    def day_plan_opt_in(self):
        """The owner turned the look back on (#780): an earlier opt-out of the daily plan ends."""
        service=self.service
        state=dict(service.store.config(DAY_PLAN_KEY,{}) or {})
        # A plan cancelled or deleted since the last tick is an opt-out the tick has not recorded
        # yet; the owner's later yes ends it all the same, whichever came first.  So it does for a
        # plan the owner let finish.
        row=service.preparations.get(state['row']) if state.get('row') else None
        if state.get('opted_out') or (state.get('row') and (row is None or row['state'] not in prep.ACTIVE_STATES)):
            service.store.put(DAY_PLAN_KEY,{})

    def day_plan_record(self, job):
        """What earlier plan runs set up and how it went, as one block for a plan run (#780); '' when none.

        Observed fields only: when each was due, its state and last outcome, and in how many later
        Works its result was placed in the assistant's context.  Whether that was useful is the
        plan run's own judgment against the conversation it is shown.
        """
        service=self.service
        now=service.preparations.clock()
        rows=service.preparations.set_by_day_plan(now-prep.DAY_PLAN_RECORD_SECONDS)
        if not rows:return ''
        items=[]
        for row in rows:
            state=row['state']
            resume_offer=row.get('origin')==prep.ORIGIN_LINE_RESUME
            if resume_offer and not service.lines.readable(row['line_id']):continue
            reason=None
            if state==prep.STATE_RUNNING and ws.is_awaiting_connection(row['last_work_status']):
                state,reason='blocked','awaiting_connection'
            elif state==prep.STATE_EXPIRED:
                reason='expired'
            item={'title':prep.owner_title(row),'due':prep.iso(row['due_at'],row['timezone']),'state':state,
                  'last_outcome':row.get('last_outcome') or 'none',
                  'result_ready_at':prep.iso(row['prepared_at'],row['timezone']) if row.get('prepared_at') else None,
                  'placed_in_later_requests':row['offered_works']}
            if reason:item['reason']=reason
            if resume_offer:
                item.update(line_id=row['line_id'],resume_offer=True,declined=row['last_outcome']=='declined')
            items.append(item)
        return 'earlier_plans: '+service._redact_known_secrets(json.dumps(items,ensure_ascii=False,separators=(',',':'))) if items else ''

    def preparation_delivery(self, row):
        """``send`` / ``keep`` / ``when_needed`` / ``bundle`` for one preparation row."""
        if self.held_row(row):return 'bundle'
        if row.get('delivery_mode')==prep.DELIVERY_WHEN_NEEDED:return prep.DELIVERY_WHEN_NEEDED
        return 'send' if row['channel']!=prep.CHANNEL_WEB else 'keep'

    def notice_destination(self, channel):
        """Resolve only the preparation's own conversation surface and current pairing."""
        surface = next((item for item in self.service.surfaces if item.name == channel), None)
        pairing = surface.pairing() if surface is not None else None
        if pairing is None:
            return None
        generation = surface.owner_generation()
        if generation and pairing.channel == surface.channel_prefix + generation:
            return pairing.owner, generation, surface.name
        return None

    def notice_job(self, job):
        """Transient address for a held run's notices; its result Work stays web.

        Preserve current-run and paired-owner checks, including the pairing
        bound at start when present. A local/unpaired run gains no destination.
        """
        if not job or job.get('channel') != prep.CHANNEL_WEB or job.get('chat_id') is not None:
            return job
        service = self.service
        row = service.preparations.get(prep.preparation_of(job.get('request_key')))
        if (not row or row['last_run_job_id'] != job['id']
                or row.get('delivery_mode') == prep.DELIVERY_WHEN_NEEDED):
            return job
        channel = service.preparations.notice_channel(row)
        if channel == row['channel']:
            # An ordinary quiet/unpaired run was never held for a bundle.  #1688: a run kept in Still for the notify
            # judgment still asks the owner on its row's own surface.
            with service.store.db() as db:
                judged = prep.run_notify_judged(db, job.get('request_key'))
            if not judged:
                return job
        destination = self.notice_destination(channel)
        if not destination:
            return job
        owner, generation, surface = destination
        with service.store.db() as db:
            try:origin = WorkLedger.request_chain(db, job['id'])[-1]
            except ValueError:return job
            anchor = db.execute('SELECT channel,chat_id FROM jobs WHERE id=?', (row['created_from'],)).fetchone()
            held = db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool='line_held' "
                              "AND json_extract(detail,'$.phase')='started' ORDER BY id LIMIT 1", (origin['id'],)).fetchone()
        if (anchor and str(anchor['channel']).startswith(surface + ':')
                and anchor['chat_id'] is not None and str(anchor['chat_id']) != str(owner)):
            return job
        if held and json.loads(held['detail'])['bundle_to'] != list(destination):
            return job
        return {**job, 'channel': surface + ':' + generation, 'chat_id': owner}

    def self_change_destination(self, row):
        """The existing self-change receipt destination, independent of report delivery."""
        service = self.service
        channel = service.preparations.notice_channel(row)
        if channel == prep.CHANNEL_WEB:
            origin = service.store.job(row['created_from']) if row.get('created_from') else self.owner_last_work()
            channel = self.preparation_channel(origin, prep.KIND_PREPARE, 'send')
        destination = self.notice_destination(channel)
        anchor = service.store.job(row['created_from']) if row.get('created_from') else None
        if (destination and anchor and str(anchor['channel']).startswith(destination[2] + ':')
                and anchor['chat_id'] is not None and str(anchor['chat_id']) != str(destination[0])):
            return None
        return destination

    def self_change_text(self, event):
        """One readable receipt, shared by messenger notices and the existing Settings result.

        #1681: one plain sentence in the owner's terms - what now happens differently and the
        run's own reason - then the undo.  No check digest, host, secret-set name or full
        before-schedule: a check change reads from the spec's own cadence and whether its
        method changed.  The outside-content marker is the undo line itself, worded as what
        to look at, so it never stands apart from the change it qualifies (C17 case 3).
        """
        lang = owner_language(self.service.store) or 'ko'
        row = {**(self.service.preparations.get(event['preparation_id']) or {'goal_text': ''}),
               **event.get('snapshot', {})}
        operation = event['target'].split('.')[-1]
        after = {**row, **event['after']}
        # #968: a rewritten goal is shown at every place it changed, before and after (none left out:
        # past a bound the receipt counts the rest and points to the whole goal in Settings).
        hunks = (prep.changed_hunks(event['before']['goal_text'], event['after']['goal_text'])
                 if 'goal_text' in event.get('after', {}) and 'goal_text' in event.get('before', {}) else [])
        # Display only: keep the complete hunks in the authorization judgment and stored receipt.
        def excerpt(text):
            return text[:399] + '…' if len(text) > 400 else text

        shown, used, shortened = [], 0, False
        for hunk in hunks:
            displayed = tuple(excerpt(side) for side in hunk)
            size = sum(map(len, displayed)) + 2 * (len(str(len(shown) + 1)) + 6)
            if used + size > prep.BRIEF_PREVIEW_CHARS:break
            shown.append(displayed)
            used += size
            shortened = shortened or displayed != hunk
        # What now happens differently, read from what the change set (one run's changes are merged
        # into one receipt, so each changed part is named once), never from the row's later state.
        changed, parts = event['after'], []
        if changed.get('state') == prep.STATE_CANCELLED:
            parts.append(msg('preparations.self_change_cancel', lang))
        if changed.get('run_return_state') == prep.STATE_PAUSED:
            parts.append(msg('preparations.self_change_pause', lang))
        if 'check_spec' in changed:
            # #1259: a first check has no before spec; the row ran on its timed runs only.
            before_spec, after_spec = (json.loads(event[side]['check_spec']) if event[side].get('check_spec') else None
                                       for side in ('before', 'after'))
            every = lambda spec: prep._seconds_text(spec['every_seconds'], lang)
            if before_spec is None:
                parts.append(msg('preparations.self_change_check_started', lang, interval=every(after_spec)))
            elif before_spec['every_seconds'] != after_spec['every_seconds']:
                parts.append(msg('preparations.self_change_check_both' if before_spec['arguments'] != after_spec['arguments']
                                 else 'preparations.self_change_check_interval', lang,
                                 before=every(before_spec), after=every(after_spec)))
            else:
                parts.append(msg('preparations.self_change_check', lang))
        elif set(changed) & {'every_seconds', 'until_at', 'max_runs', 'window_terms', 'window_end'}:
            parts.append(msg('preparations.self_change_edit_now', lang,
                             # The schedule line as it now runs (its limits included), not the before side.
                             schedule=prep.schedule_text(after, self.service.home_zone(), lang).rstrip('.。')))
        if 'goal_text' in changed:
            parts.append(msg('preparations.self_change_goal', lang))
        change = ' / '.join(parts) or msg('preparations.self_change_' + operation, lang)
        # #1097: named by its title (its schedule added when another row shares it), the same
        # name the owner may say back to undo; the id stays out of the owner's text.
        name = prep.owner_name({**row, 'id': event['preparation_id']},
                               self.service.preparations.rows(finished_pieces=False),
                               self.service.home_zone(), lang)
        reason = excerpt(event['reason']) if hunks else event['reason']
        # #2274: that the check's method changed says nothing by itself, so there the run's own sentence leads.
        told = ('preparations.self_change_check_told' if reason and parts == [msg('preparations.self_change_check', lang)]
                else 'preparations.self_change_notice')
        lines = [msg(told, lang, name=name, change=change, reason=reason or msg('label.none', lang))]
        if shown:
            lines.append(prep.hunks_text(shown))
            if len(hunks) > len(shown):
                lines.append(msg('preparations.self_change_more', lang, count=len(hunks) - len(shown)))
            if shortened:
                lines.append(msg('preparations.self_change_excerpt', lang))
        lines.append(msg('preparations.self_change_outside' if event.get('outside_content')
                         else 'preparations.self_change_undo_hint', lang, undo=msg('button.undo', lang)))
        return self.service._redact_known_secrets('\n'.join(lines))

    def budget_notice_destinations(self):
        """The same current owner pairings used by watches, across all conversation surfaces."""
        return [destination for surface in self.service.surfaces
                if (destination := self.notice_destination(surface.name)) is not None]

    def status_notice_text(self, notification):
        """Suppress obsolete waiting episodes and notices for stopped preparations."""
        service = self.service
        kind = notification['kind']
        if kind.startswith(prep.SELF_CHANGE_NOTICE_PREFIX):
            with service.store.db() as db:
                receipt = db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool='preparation_self_change' "
                                     "AND json_extract(detail,'$.fingerprint')=?",
                                     (notification['job_id'], notification['fingerprint'])).fetchone()
            if not receipt:
                return None
            event = json.loads(receipt['detail'])
            return self.self_change_text(event)
        if kind in (prep.SCHEDULED_BUDGET_NOTICE, prep.LEDGER_FLOWS_NOTICE_KIND):
            with service.store.db() as db:
                notice = db.execute('SELECT content FROM messages WHERE job_id IN (?,?) ORDER BY id LIMIT 1',
                                    (notification.get('fingerprint'), notification['job_id'])).fetchone()
            return notice['content'] if notice else None
        if kind == prep.LOSS_CAP_NOTICE_KIND and str(notification.get('fingerprint') or '').startswith('cap:'):
            # #1849 review: an owner-wide loss-cap notice (no acting row): the notice's own recorded text.
            with service.store.db() as db:
                record = db.execute('SELECT content FROM messages WHERE job_id=?', (notification['fingerprint'],)).fetchone()
            return record['content'] if record else None
        with service.store.db() as db:
            row = db.execute('SELECT * FROM preparations WHERE id=?',
                             (notification['fingerprint'],)).fetchone()
            if not row or service.preparations.notice_channel(row, db) != notification['surface']:
                return None
            if kind in (prep.CHECK_DISPATCH_NOTICE_KIND, prep.LOSS_CAP_NOTICE_KIND):
                record = db.execute('SELECT content FROM messages WHERE job_id=?', (notification['job_id'],)).fetchone()
                return record['content'] if record else None
            if row['state'] == prep.STATE_CANCELLED:
                return None
            if kind.startswith(checks.PAUSED_NOTICE):
                if row['state']!=prep.STATE_PAUSED or not json.loads(row['check_status'] or '{}').get('paused'):
                    return None
                record=db.execute('SELECT content FROM messages WHERE job_id=?',(notification['job_id'],)).fetchone()
                return record['content'] if record else None
            if kind.startswith(prep.BLOCKED_NOTICE_PREFIX):
                job = db.execute('SELECT status FROM jobs WHERE id=?', (notification['job_id'],)).fetchone()
                latest = db.execute('SELECT id FROM telegram_notifications WHERE job_id=? AND kind GLOB ? '
                                    'ORDER BY rowid DESC LIMIT 1',
                                    (notification['job_id'], prep.BLOCKED_NOTICE_PREFIX + '*')).fetchone()
                if (row['state'] != prep.STATE_RUNNING or row['last_run_job_id'] != notification['job_id']
                        or row['window_end'] is not None and service.preparations.clock() >= row['window_end']
                        or not job or not ws.is_awaiting_connection(job['status'])
                        or not latest or latest['id'] != notification['id']):
                    return None
        title = service._redact_known_secrets(prep.owner_title(dict(row)))
        return msg('preparations.notice_waiting' if kind.startswith(prep.BLOCKED_NOTICE_PREFIX)
                   else 'preparations.notice_elapsed', title=title)

    def run_due_preparation(self, now=None):
        """One tick of owner-accepted preparations (#659).

        One indexed query.  Nothing due: no model, no network, no Telegram
        call.  A due slot is claimed together with its Work (``Preparations.start``);
        a finished run is settled and its recurrence advanced.  Delivery is the
        existing ``deliver_one``, so a slot is sent at most once.
        """
        service=self.service
        now=service.preparations.clock() if now is None else now
        # Consume delivery receipts, never queue insertion as evidence that the owner was told.
        for suggestion in service.preparations.rows():
            if suggestion['state'] != prep.STATE_SCHEDULED or suggestion.get('accepted_by') != prep.ACCEPTED_DREAM:
                continue
            notice = service.store.notification_of(
                f"{suggestion['created_from']}/dream:{suggestion['id']}", 'preparation_scheduled')
            if not notice or notice.get('sent_at') is None:
                # Before per-row keys, a confirmed notice could cover several rows on the anchor.
                legacy = service.store.notification_of(suggestion['created_from'], 'preparation_scheduled')
                if suggestion['id'] in prepared_ids(legacy):
                    notice = legacy
            sent_at = notice.get('sent_at') if notice else None
            if self.line_preparation_announced(suggestion):
                # The first work/account pair was told by the confirmed line announcement.
                # Preserve that observation; a queue insertion never qualifies.
                sent_at = suggestion.get('offered_at') or now
            if suggestion.get('offered_at') != sent_at:
                # Repair old queue-time marks too: only the existing send receipt is evidence.
                with service.store.db() as db:
                    db.execute('UPDATE preparations SET offered_at=? WHERE id=? AND state=?',
                               (sent_at, suggestion['id'], prep.STATE_SCHEDULED))
                suggestion['offered_at'] = sent_at
            held = not self.look_back_on() or suggestion.get('offered_at') is None
            # A first delivery after the due time must also release a previously unobserved hold.
            if suggestion.get('offered_at') is None or (notice and notice.get('sent_at') is not None
                                                       and notice['sent_at'] > suggestion['due_at']):
                service.preparations.hold_suggestion(suggestion, True, now)
            service.preparations.hold_suggestion(suggestion, held, now)
        # #583: an unanswered look-back suggestion lapses after a week (one read when there is none).
        service.preparations.expire_suggestions(now)
        # #1413: a paused row whose time has run out can never run again; it ends.
        service.preparations.expire_ended_paused(now)
        # Tell each untold dream row in waking hours, without waiting for another owner Work.
        try:service.offer_one_off_suggestion(now)
        except Exception as exc:  # noqa: BLE001 - an offer never stops the preparations tick
            LOG.warning('dream suggestion not told kind=%s',type(exc).__name__)
        # #780: the daily plan exists once the look back is on (one read when it already does).
        try:self.ensure_day_plan(now)
        except Exception as exc:  # noqa: BLE001 - setting the plan up never stops the preparations tick
            LOG.warning('daily plan not set up kind=%s',type(exc).__name__)
        try:self.line_tick(now)
        except Exception as exc:  # noqa: BLE001 - line upkeep never stops existing preparations
            LOG.warning('line tick unavailable kind=%s',type(exc).__name__)
        picked=0
        # Fetch enough to skip paused/untold dream rows without hiding due owner work.
        rows=service.preparations.due(now,limit=prep.MAX_ACTIVE+prep.TICK_LIMIT,busy=service.lane_work_ids())
        for row in rows:
            if row['state']==prep.STATE_SCHEDULED and row.get('accepted_by')==prep.ACCEPTED_DREAM:
                if not self.look_back_on() or row.get('offered_at') is None:
                    continue
            if picked>=prep.TICK_LIMIT:break
            picked+=1
            try:
                # If holding itself failed, leave legacy stood rows due until the hold can commit.
                if row['channel']!=prep.CHANNEL_WEB and self.held_row(row):continue
                # #306 review: delivered on the surface the preparation was made for, through its pairing now.
                surface=next((item for item in service.surfaces if item.name==row['channel']),None)
                pairing=surface.pairing() if surface is not None else None
                paired=pairing is not None
                when_needed=row.get('delivery_mode')==prep.DELIVERY_WHEN_NEEDED
                # Holding changes only the presentation Work. Retain the pairing
                # where the ordinary path would bind it: start for a reply,
                # settlement for a when-needed notification. Empty means local.
                bundle_to=None
                if self.held_row(row):
                    with service.store.db() as db:
                        held=db.execute("SELECT detail FROM tool_events WHERE tool='line_held' "
                                        "AND json_extract(detail,'$.preparation_id')=? ORDER BY id LIMIT 1",(row['id'],)).fetchone()
                    if held:
                        bundle_to=self.notice_destination(json.loads(held['detail'])['channel']) or []
                if row['state']==prep.STATE_RUNNING:
                    work_id=row.get('last_run_job_id')
                    if work_id:
                        with service.store.db() as db:
                            db.execute('BEGIN IMMEDIATE')
                            service.store.require_read_checkpoint_writer(db)
                            current=db.execute('SELECT state,last_run_job_id FROM preparations WHERE id=?',(row['id'],)).fetchone()
                            request=db.execute('SELECT id,state,expires FROM context_location_requests WHERE job_id=? '
                                               'ORDER BY created DESC LIMIT 1',(work_id,)).fetchone()
                            unanswered=(request and (request['state'] in ('expired','cancelled','superseded','cleared')
                                        or request['state']=='pending' and request['expires']<=now))
                            if current and current['state']==prep.STATE_RUNNING and current['last_run_job_id']==work_id and unanswered:
                                # #1301: the input prompt was delivered, not the
                                # requested result. Expiry/withdrawal must not
                                # promote that prompt into a prepared answer.
                                cause=msg('quickstart_service.scheduled_input_incomplete')
                                changed=db.execute("UPDATE jobs SET status='failed',error=?,owner_cause=? WHERE id=? "
                                                   f"AND status IN {ws.sql_in(ws.DELIVERED_RESULT)}",(cause,cause,work_id)).rowcount
                                if changed:
                                    if request['state']=='pending':
                                        db.execute("UPDATE context_location_requests SET state='expired' WHERE id=?",(request['id'],))
                                    db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                                               (work_id,'preparation','withheld',json.dumps({'reason':'owner-input-unanswered','resumed':False}),now))
                                    refusal=service.preparations.run_refusal(db,work_id,now)
                                    if refusal:service.preparations.refuse_run(db,work_id,now,refusal)
                    waiting=bool(work_id and service.work_has_pending_resume(work_id,now))
                    if work_id and (waiting or row.get('job_status')=='queued'):
                        with service.store.db() as db:
                            db.execute('BEGIN IMMEDIATE')
                            service.store.require_read_checkpoint_writer(db)
                            refusal=service.preparations.run_refusal(db,work_id,now)
                            current=db.execute('SELECT status FROM jobs WHERE id=?',(work_id,)).fetchone()
                            if refusal and current and (current['status']=='queued' or service.work_has_pending_resume(work_id,now)):
                                service.preparations.refuse_run(db,work_id,now,refusal)
                        if waiting:continue
                    # #719 and #797: settle a watch and queue any report in one transaction.
                    judged=False
                    if not when_needed and work_id:
                        with service.store.db() as db:
                            job=db.execute('SELECT request_key FROM jobs WHERE id=?',(work_id,)).fetchone()
                            judged=bool(job) and prep.run_notify_judged(db,job['request_key'])
                    settled=service.preparations.settle(row,now,scrub=service.scrub_prepared_answer,decide=service.watch_judgment,
                                                     notify_to=(pairing.owner,surface.owner_generation(),surface.name) if paired else None,
                                                     waiting=lambda work:service.work_has_pending_resume(work,now),
                                                     close=self.watch_window_closed,judged=judged,rest=self.rest_judgment)
                    if settled and when_needed and bundle_to is not None:
                        self.record_held_pairing(row,work_id,bundle_to,'settled',now)
                    if settled:LOG.info('preparation settled id=%s outcome=%s next=%s decision=%s',row['id'],settled['last_outcome'],
                                        settled['state'],settled.get('last_decision') if when_needed else '-')
                    continue
                # #719: a when_needed run is kept in Still; only its notify decision reaches Telegram.
                # #1688: so is a frequent commanded send run while its switch is on (decided at start).
                judged=not when_needed and prep.frequent_send_row(row) and frequent_notify_judgment_on(now)
                send=paired and not when_needed and not judged
                work_id=service.preparations.start(row,channel=pairing.channel if send else 'web',
                                                chat_id=pairing.owner if send else None,now=now,notify_judged=judged)
                if work_id and bundle_to is not None:
                    self.record_held_pairing(row,work_id,bundle_to,'started',now)
                if work_id:LOG.info('preparation started id=%s work=%s kind=%s',row['id'],work_id,row['kind'])
            except Exception as exc:
                LOG.warning('preparation tick failed id=%s kind=%s',row['id'],type(exc).__name__)
        return bool(picked)

    def watch_judgment(self, row, answer):
        """``'yes'`` / ``'no'`` / None: should this watch run reach the owner (#719)?

        The DecisionEngine's bounded judgment over the accepted goal, the
        run's scrubbed result and the last notification; never a text rule.
        """
        service=self.service
        result=str(answer or '')
        if len(result)>service.WATCH_RESULT_CHARS:result=result[:service.WATCH_RESULT_CHARS]+' [...]'
        brief=service.lines.readable(row['line_id']) if row.get('line_id') else None
        with self._judged_for_run(row):
            judged=service.decision_judge.watch_notification_needed(row['goal_text'],result,row.get('last_notified_text'),
                                                                 work_id=row.get('last_run_job_id'),
                                                                 offer=prep.accepted_offer(row) or None,
                                                                 report_promise=brief['report_promise'] if brief else None)
            # #2276: a new check that finds nothing is told once, so the owner sees that it works and what it looks at.
            if judged.outcome==JUDGMENT_NO and self.first_check_result(row):
                judged=service.decision_judge.first_result_told(row['goal_text'],result,offer=prep.accepted_offer(row) or None,
                                                                work_id=row.get('last_run_job_id'))
        return {JUDGMENT_YES:'yes',JUDGMENT_NO:'no'}.get(judged.outcome)

    @staticmethod
    def first_check_result(row):
        """#2276: whether this is a repeating check, no more often than daily, of which nothing reached the owner yet."""
        return bool(row.get('recurrence')) and not row.get('every_seconds') and not row.get('last_notified_at')

    @contextmanager
    def _judged_for_run(self, row):
        """Link a watch judgment's audit row to the run it judged (#818).

        The tick runs outside any Work, and ``record_decision`` links a judgment to the thread's current
        Work only.  The run's result now reaches the Judgment AI as written, so the run's information-use
        record must list that call.  No Work budget is attached; ``current_work_id`` is per thread.
        """
        service=self.service
        work_id=row.get('last_run_job_id')
        if not work_id or service.current_work_id:
            yield
            return
        service.current_work_id=work_id
        try:yield
        finally:service.current_work_id=None

    #: #2204: what the rest judgment reads of one run: its latest results, the rules and the answers just before.
    REST_RECORDS, REST_RECORD_CHARS, REST_RULE_CHARS, REST_EARLIER = 7, 1500, 6000, 3

    def rest_judgment(self, row, answer):
        """The words by which this run established that its work cannot be done for the rest of today (#2204), or None.

        The run's own tool results come first: an answer that says only "no change" is no evidence.  An unavailable
        judgment rests nothing.
        """
        service=self.service
        now,work_id=service.preparations.clock(),row.get('last_run_job_id')
        try:
            with service.store.db() as db:
                earlier=db.execute("SELECT created,response FROM jobs WHERE request_key GLOB ? AND id!=? AND response IS NOT NULL "
                                   "ORDER BY created DESC LIMIT ?",(f"{prep.REQUEST_KEY_PREFIX}{row['id']}:*",work_id,self.REST_EARLIER)).fetchall()
            brief=service.lines.readable(row['line_id']) if row.get('line_id') else None
            rules=[rule['text'] for rule in brief['rules']] if brief else []
            if brief:rules+=service.lines.day_rules(row['line_id'],prep.local_day(row,now))
            read=[item for item in service.store.read_results(work_id) if item['tool'] not in SKILL_ACTIONS and item['tool']!='settings_read']
            facts={'now':prep.local_text(now,row['timezone'],service.home_zone()),'row_request':row['goal_text'],
                   'owner_rules':'\n'.join('- '+str(rule) for rule in rules)[-self.REST_RULE_CHARS:] or 'none',
                   'this_run_records':'\n---\n'.join(f"{item['tool']}: {str(item['excerpt'] or '')[:self.REST_RECORD_CHARS]}"
                                                     for item in reversed(read[:self.REST_RECORDS])) or 'none',
                   'this_run_answer':str(answer)[:service.WATCH_RESULT_CHARS],
                   'earlier_answers':'\n---\n'.join(f"[{prep.local_text(item['created'],row['timezone'],service.home_zone())}] "
                                                    f"{str(item['response'])[:500]}" for item in reversed(earlier)) or 'none'}
            with self._judged_for_run(row):
                judged=service.decision_judge.closed_for_today(facts,work_id=work_id)
        except Exception as exc:
            LOG.warning('rest judgment failed id=%s kind=%s',row['id'],type(exc).__name__)
            return None
        return judged.value if judged.outcome==JUDGMENT_YES else None

    def watch_window_closed(self, row, answer):
        """A positive judgment ends only the current window, keeping any daily rhythm."""
        service=self.service
        result=str(answer)[:service.WATCH_RESULT_CHARS]
        try:
            with self._judged_for_run(row):
                # #1299: the judgment sees when it judges and what is left of the window.
                now=service.preparations.clock()
                window={'judged_at':prep.local_text(now,row['timezone'],service.home_zone()),
                        'window_last_check':prep.local_text(row['until_at'],row['timezone'],service.home_zone()),
                        'checks_left':str(prep.window_checks_left(row,now))}
                judged=service.decision_judge.watch_window_closed(row['goal_text'],result,
                                                                  work_id=row.get('last_run_job_id'),
                                                                  offer=prep.accepted_offer(row) or None,
                                                                  window=window)
        except Exception as exc:  # A failed judgment leaves the accepted schedule active.
            LOG.warning('watch closing judgment unavailable kind=%s',type(exc).__name__)
            return False
        return judged.outcome==JUDGMENT_YES

    def watch_notification_text(self, notification):
        """The one Telegram message of a ``notify`` decision, or None when it no longer applies (#719)."""
        service=self.service
        job=service.store.job(notification.get('job_id'))
        row=service.preparations.get(prep.preparation_of((job or {}).get('request_key')))
        if not job or not row or row['state']==prep.STATE_CANCELLED:return None
        body=service.telegram_result_text(job['response'],
                                       job.get('owner_cause') or job.get('error'),job.get('status'),
                                       verified=job.get('owner_verified'),note=job.get('owner_note'))
        # #1034: the result leads, so a notification preview shows it; the footer names the watch as
        # the owner accepted it (#393), not by its run's brief.
        text=body+'\n\n'+msg('quickstart_service.watch_notification', title=prep.owner_title(row))
        # #1681: a run that brought a result carries something the owner may act on; the Stop
        # watching button stays on it, but the stop sentence is said only when the run brought
        # nothing (the same empty-answer signal ``prep.watch_decision`` tells once).
        if not str(job.get('response') or '').strip():
            text+='\n'+msg('quickstart_service.stop_watching_hint')
        return text

    def scrub_prepared_answer(self, job):
        """A prepared answer with stored secrets removed before reuse in later turns."""
        service=self.service
        return service.scrub_work_text(job['id'],job.get('response'))

    def scrub_work_text(self, work_id, text):
        """Apply only the stored-secret pass to text reused from a Work."""
        service=self.service
        return service._redact_known_secrets(str(text or ''))

    def preparation_run_fact(self, job):
        """What Still records about this run of a preparation, for the worker and the judgment (#671, #682).

        Which run it is, when the next is due (or that it is the last), when a watch's window ends,
        and that Still delivers the reply after the Work: read from the preparation row with the
        scheduler's own slot functions, so a reply that states them can be checked against them.
        '' for a Work no preparation started; the fixed #671 sentence when the row cannot be read.
        """
        service=self.service
        preparation_id=prep.preparation_of(job.get('request_key'))
        if not preparation_id or job.get('model')=='preparation':return ''
        try:
            row=service.preparations.get(preparation_id)
            # #969: the owner's goal and accepted risk lead; limits the AI set itself are its plan.
            if not row:return msg('preparations.run_fact')+'\n'+msg('preparations.own_limits')
            count,maximum=int(row['run_count']),row.get('max_runs')
            local=lambda slot:prep.local_text(slot,row['timezone'])
            recurrence=row.get('recurrence')
            until_at=row.get('until_at')
            following=self.run_following(row,service.preparations.clock())
            schedule=(msg('preparations.run_next',due=local(following)) if following is not None
                      else msg('preparations.run_last'))
            if row.get('check_spec'):
                # #2042: a check added to a row with regular runs works between them (#1779); the run is told both,
                # or it schedules the next run itself.
                schedule=msg('checks.scheduled')
                if row.get('slot_seconds'):
                    slot=prep.check_slot_after(row,service.preparations.clock())
                    # Codex P2 on #2043: a next regular run only inside the window and the run limit.
                    exhausted=((until_at is not None and slot>=until_at)
                               or (row.get('max_runs') and (row.get('run_count') or 0)>=row['max_runs']))
                    schedule=(msg('preparations.run_last') if exhausted else
                              msg('checks.scheduled_regular',minutes=max(1,row['slot_seconds']//60),due=local(slot)))
            if until_at is not None:
                schedule+=msg('preparations.run_end',end=local(until_at))
            terms=prep.stored_window_terms(row)
            if recurrence==prep.RECURRENCE_WINDOW and following is None and terms.get('requested_until') is not None:
                requested=terms['requested_until']
                if terms.get('recurrence'):
                    tz=prep.zone(row['timezone'])
                    requested=datetime.combine(datetime.fromtimestamp(row['until_at'],tz).date(),
                                               datetime.fromtimestamp(requested,tz).time(),tzinfo=tz).timestamp()
                schedule+=msg('preparations.run_daily_cap_end',end=local(row['until_at']),requested=local(requested))
            skipped=service.preparations.budget_skipped_fact(job)
            if skipped:
                facts={**skipped, 'first_slot':local(skipped['first_slot_at']), 'last_slot':local(skipped['last_slot_at'])}
                schedule+='\n'+msg('preparations.run_budget_skipped',facts=json.dumps(facts,ensure_ascii=False))
            if self.owner_requested_held_run(job):
                delivery=msg('preparations.run_delivery',channel=job['channel'].split(':',1)[0])
            else:
                delivery=msg('preparations.run_delivery_bundle') if self.held_row(row) else msg('preparations.run_delivery_needed' if row.get('delivery_mode')==prep.DELIVERY_WHEN_NEEDED
                             else 'preparations.run_delivery',channel=row['channel'])
            targets=service.condition_checks.state_targets(preparation_id)
            check_state=('\n'+msg('checks.update_targets', targets=json.dumps(targets))) if targets else ''
            # #1262: whether this run may pay, by the payment gate's own rule.
            return msg('preparations.run_record', id=preparation_id,
                       position=msg('preparations.run_bounded',run=count,maximum=maximum) if maximum else str(count),
                       schedule=schedule,delivery=delivery)+'\n'+service.row_payment_text(row)+'\n'+msg('preparations.own_limits')+check_state
        except Exception:
            LOG.info('preparation run fact unavailable job=%s',job.get('id'))
            return msg('preparations.run_fact')+'\n'+msg('preparations.own_limits')

    @staticmethod
    def run_following(row, now=None):
        """The slot after the run at ``row['due_at']``, by the scheduler's own slot functions, or None.

        ``now`` (the scheduler's clock) skips slots that already passed, as ``Preparations.settle``
        does, so a run that started late is told the next live slot.

        A row no longer running or scheduled (cancelled, paused, done) has none: the scheduler admits only
        a scheduled row.  An extra run (``run_return_state``, an owner's run now) leaves the regular schedule as it was: its
        settlement returns to the preserved ``due_at`` (#575), or to a pause, which has no next slot.
        """
        if row.get('state') not in LIVE_SCHEDULE_STATES:
            return None
        if row.get('run_return_state'):
            return row['due_at'] if row['run_return_state']==prep.STATE_SCHEDULED else None
        if row.get('recurrence')==prep.RECURRENCE_WINDOW:
            # A recurring window's last slot of the day is followed by the next day's opening (``settle``).
            after=max(row['due_at'],now if now is not None else row['due_at'])
            following=prep.next_window_slot(row,after)
            return following if following is not None else prep.next_day_window(row,after).get('due_at')
        after=max(row['due_at'],now if now is not None else row['due_at'])
        return prep.next_due(row['due_at'],row['timezone'],row.get('recurrence'),after,row.get('rule_start'),
                             int(row['run_count']))

    @staticmethod
    def check_following(row):
        """The next condition check of a check row, or None when there is none.

        None, as the scheduler's own settlement decides (``Preparations.settle``): the run returns the
        row to a pause, it used the last permitted run (``run_count >= max_runs``), or the next check
        would fall at or after the window's end (``until_at``).
        """
        if row.get('state') not in LIVE_SCHEDULE_STATES:
            return None
        if row.get('run_return_state') and row['run_return_state']!=prep.STATE_SCHEDULED:
            return None
        at,end,maximum=row.get('check_next_at'),row.get('until_at'),row.get('max_runs')
        if at is None or (maximum is not None and int(row.get('run_count') or 0)>=int(maximum)):
            return None
        if end is not None and at>=end:
            return None
        return at

    def preparation_next_start(self, job):
        """#1269: when the next run of the schedule this run belongs to starts, for the plan's time.

        ``{'at', 'kind', 'local'}``: a row with a condition check names the check's next time (``check``),
        which acts on the plan this run leaves; any other row its next slot (``run``).  None for a Work no
        preparation started, the last run, or an unreadable row.
        """
        service=self.service
        preparation_id=prep.preparation_of(job.get('request_key'))
        if not preparation_id or job.get('model')=='preparation':return None
        try:
            row=service.preparations.get(preparation_id)
            if not row:return None
            kind,at=('check',self.check_following(row)) if row.get('check_spec') else ('run',self.run_following(row,service.preparations.clock()))
            if at is None:return None
            return {'at':float(at),'kind':kind,'local':prep.local_text(at,row['timezone'])}
        except Exception:
            LOG.info('preparation next start unavailable job=%s',job.get('id'))
            return None

    @staticmethod
    def schedule_end_text(row):
        """#1402: when ``row``'s schedule ends, as the run judgment reads it: its until_at or its bounded rule's last slot."""
        end=prep.schedule_end(row)
        return prep.local_text(end,row['timezone']) if end is not None else msg('label.none')

    def work_schedule_fact(self, job):
        """#1270: Still's record of the schedule ``job`` is a run of, or set up, for its outcome judgment.

        One line per schedule: this run (which run, the next start, the end) and each active row this
        Work created (its state, what it does, next start, end), read from the rows at judgment time.
        #2107: what a row does is told only for a Work that is not itself a run.  Without it, the judgment
        could not tell a right arrangement from an empty one and said the owner's content was missing.
        A run is judged by its own result: told what it booked next, the judgment missed its shortfalls.
        '' when there is none or the rows cannot be read.
        """
        service=self.service
        lines=[]
        try:
            preparation_id=prep.preparation_of(job.get('request_key'))
            if preparation_id and job.get('model')!='preparation':
                row=service.preparations.get(preparation_id)
                if row:
                    following=self.run_following(row,service.preparations.clock()) if not row.get('check_spec') else self.check_following(row)
                    lines.append(msg('preparations.schedule_run',id=preparation_id,run=int(row['run_count']),state=row['state'],
                                     next=prep.local_text(following,row['timezone']) if following is not None
                                     else msg('label.none'),
                                     end=self.schedule_end_text(row)))
                total=prep.rule_run_total(row.get('recurrence'))
                if total:lines[-1]+=' '+msg('preparations.schedule_run_total',total=total)
                # #1986: a goal may say what waits for the owner to confirm the line's terms; say which version is confirmed.
                terms=self.terms_service.status(row['line_id']) if row and row.get('line_id') else None
                if terms and terms['running'] and terms['state']!=lt.ENDED:
                    lines.append(msg('preparations.schedule_terms',version=terms['running']['version'],
                                     at=prep.local_text(terms['running']['confirmed_at'],row['timezone'])))
                elif terms and terms['pending']:
                    lines.append(self.terms_service.pending_line(terms['pending']))
            with service.store.db() as db:
                own=[dict(item) for item in db.execute(
                    'SELECT * FROM preparations WHERE created_from=? AND state IN (?,?,?,?) ORDER BY created_at LIMIT 8',
                    (job['id'],*prep.ACTIVE_STATES))]
            for row in own:
                start=row.get('check_next_at') if row.get('check_spec') else row.get('due_at')
                told={'id':row['id'],'state':row['state'],'end':self.schedule_end_text(row),
                      'next':prep.local_text(start,row['timezone']) if start is not None else msg('label.none')}
                if preparation_id:
                    lines.append(msg('preparations.schedule_set_up',**told))
                    continue
                goal=' '.join(service.redact_judgment_text(row['goal_text']).split())
                room=SCHEDULED_WORK_CHARS//len(own)
                if len(goal)>room:goal=goal[:room]+' … (cut here)'
                lines.append(msg('preparations.schedule_set_up_work',goal=goal,**told))
        except Exception:
            LOG.info('work schedule fact unavailable job=%s',job.get('id'))
            return ''
        return '\n'.join(lines)

    def work_recorded_changes(self, job):
        """#1760: the state changes Still itself recorded for ``job``, for its outcome judgment; '' when none.

        Read from the same records the continuation rule and the scheduler read, not from each tool's
        evidence projection: the rows this Work set up (state, ``accepted_by``, whether the row acts under
        an owner root, its line, the row it replaced), the day rules saved under this Work (line, day and
        count) and the line brief versions this Work wrote (line, version, kind of change).  Ids, labels,
        states, days and counts only: never a goal, rule or brief text.  '' when nothing was recorded or
        the records cannot be read, so the judgment is given no fact rather than a wrong one.
        """
        from .agent_runtime import RECORDED_CHANGES_CHARS, RECORDED_CHANGES_ROWS
        try:
            with self.service.store.db() as db:
                rows=[dict(item) for item in db.execute(
                    'SELECT id,state,accepted_by,root_id,origin,line_id FROM preparations WHERE created_from=? '
                    'ORDER BY created_at,rowid',(job['id'],))]
                replaced={item['job_id']:item['replaces'] for item in db.execute(
                    "SELECT job_id,json_extract(detail,'$.replaces') AS replaces FROM tool_events "
                    "WHERE tool='preparation_lineage' AND status='replaced' AND job_id IN "
                    "(SELECT id FROM preparations WHERE created_from=?)",(job['id'],))}
                days={}
                for item in db.execute("SELECT json_extract(detail,'$.line_id') AS line_id,json_extract(detail,'$.day') AS day "
                                       "FROM tool_events WHERE job_id=? AND tool=? AND status='succeeded' ORDER BY id",
                                       (job['id'],el.DAY_RULE_EVENT)):
                    key=(str(item['line_id']),str(item['day']))
                    days[key]=days.get(key,0)+1
                versions=[dict(item) for item in db.execute(
                    'SELECT slot,version,state,stats_json FROM procedure_versions WHERE work_id=? AND slot LIKE ? '
                    'ORDER BY created,rowid',(job['id'],el.SLOT_PREFIX+'%'))]
        except Exception:
            LOG.info('work recorded changes unavailable job=%s',job.get('id'))
            return ''
        record={}
        if rows:
            listed=[]
            for row in rows[:RECORDED_CHANGES_ROWS]:
                entry={'id':row['id'],'state':row['state'],'accepted_by':row['accepted_by'],
                       'owner_root':prep.has_owner_root(row)}
                if row.get('line_id'):entry['line']=row['line_id']
                if replaced.get(row['id']):entry['replaces']=replaced[row['id']]
                listed.append(entry)
            record['rows_set_up']={'count':len(rows),
                                   'with_owner_root':sum(1 for row in rows if prep.has_owner_root(row)),
                                   'rows':listed}
        if days:
            record['day_rules_saved']=[{'line':line,'day':day,'count':count}
                                       for (line,day),count in days.items()][:RECORDED_CHANGES_ROWS]
        if versions:
            changes=[]
            for row in versions:
                try:change=json.loads(row['stats_json'] or '{}').get('change')
                except (TypeError,ValueError):change=None
                changes.append({'line':row['slot'][len(el.SLOT_PREFIX):],'version':row['version'],'state':row['state'],
                                'change':change if isinstance(change,str) else None})
            record['line_changes']=changes[:RECORDED_CHANGES_ROWS]
        if not record:
            return ''
        text=json.dumps(record,ensure_ascii=False,separators=(',',':'))
        if len(text)>RECORDED_CHANGES_CHARS:
            # Whole JSON or nothing cut mid-value: past the bound only the counts are given.
            text=json.dumps({key:({'count':value['count'],'with_owner_root':value['with_owner_root']}
                                  if key=='rows_set_up' else {'count':len(value)})
                             for key,value in record.items()},separators=(',',':'))
        return text

    def preparation_history(self, job):
        """The only conversation a preparation's Work is shown (#659).

        Structural, not semantic: a Work started by a preparation (its
        request key) sees the scrubbed owner request that created it, its
        latest earlier delivered report and the accepted goal, never the
        unrelated conversation that happened since.  Profile, current context and
        prepared answers still arrive as the usual turn_context sections.
        """
        service=self.service
        rows=[]
        row=service.preparations.get(prep.preparation_of(job.get('request_key')))
        if row and row.get('origin')==prep.ORIGIN_DAY_PLAN:
            # #780: the daily plan reads the day, so it is shown the owner's recent conversation (the
            # same window as an owner-present Work, without other scheduled runs' turns) and Still's
            # record of what earlier plan runs set up.
            own=job.get('id')
            recent=[item for item in service.store.history(through=own)
                    if item.get('job_id')!=own and not prep.preparation_of(item.get('request_key'))][-PLAN_HISTORY_MESSAGES:]
            fact,record=service.preparation_run_fact(job),self.day_plan_record(job)
            # Existing rows keep their owner's schedule and brief; current line guidance reaches every run.
            goal=job['message']
            if DAY_PLAN_LINES not in goal:goal+='\n\n'+DAY_PLAN_LINES
            try:line_input=self.line_judgment_input(service.preparations.clock(),refs=False,lines_only=True)[0]
            except Exception as exc:  # noqa: BLE001 - optional context must not stop the plan
                LOG.warning('day-plan lines input unavailable kind=%s',type(exc).__name__)
                line_input=''
            content='\n\n'.join(part for part in (goal,fact,record,line_input) if part)
            return [*recent,{'role':'user','content':content,'job_id':own,'channel':job.get('channel'),'qualifier':None,
                             'line_judgment_input':line_input,
                             'request_key':job.get('request_key'),'created':job.get('created')}]
        # #583: a look-back suggestion was not made from its anchor's request; it is shown none.
        origin=(service.store.job(row['created_from'])
                if row and row.get('created_from') and row.get('origin')!=prep.ORIGIN_DREAM else None)
        # #367 review P1: a request the owner forgot is not shown to the preparation's Work again.
        if origin and origin.get('message') and not service.store.work_request_forgotten(origin['id']):
            rows.append({'role':'user','content':service.scrub_work_text(origin['id'],origin['message']),
                         'job_id':origin['id'],'channel':origin.get('channel'),'qualifier':None,
                         'request_key':origin.get('request_key'),'created':origin.get('created')})
        # #692: this preparation's latest earlier run that delivered a result, read from its own runs
        # (not the bounded recent window), so the run can say what changed since the last report.
        preparation_id=prep.preparation_of(job.get('request_key'))
        previous,unsent=None,[]
        # #798: a line's runs read the reports of every row of the line, not only this row's.
        own=[preparation_id]
        if row and row.get('line_id'):
            own=[item['id'] for item in self.line_rows(row['line_id'])] or own
        if preparation_id and job.get('created') is not None:
            # #938: a line's rows by subquery (a line done in pieces has many); one row by its own key.
            keys,key=((prep.line_works_sql('j.request_key'),row['line_id']) if row and row.get('line_id')
                      else ('j.request_key LIKE ?',prep.REQUEST_KEY_PREFIX+preparation_id+':%'))
            with service.store.db() as db:
                candidates=[dict(item) for item in db.execute(
                    f"SELECT {REACHED_COLUMNS} FROM jobs j WHERE j.created<? AND j.id<>? AND ({keys}) "
                    "AND j.response IS NOT NULL AND TRIM(j.response)<>'' "
                    "AND (j.delivery='sent' OR (j.chat_id IS NULL AND j.delivery='none')) ORDER BY j.created DESC,j.id DESC",
                    (prep.NOTIFY_KIND,job['created'],job['id'],key))]
            candidates=[item for item in candidates
                        if prep.preparation_of(item['request_key']) in own and item['response'].strip()
                        and ws.has_delivered_result(item['status'])
                        and not service.store.work_request_forgotten(item['id'])]
            # #2313: an answer the notify judgment held back was never told, so it is no earlier report.
            held={item['id'] for item in candidates if self.held_back(item)}
            previous=next((item for item in candidates if item['id'] not in held),None)
            if not (row or {}).get('every_seconds'):
                # Only this check's own answers: a report of another row of the line says nothing of what this one kept.
                mine=[item for item in candidates if prep.preparation_of(item['request_key'])==preparation_id]
                told=next((item['created'] for item in mine if item['id'] not in held),float('-inf'))
                unsent=[item for item in mine if item['id'] in held and item['created']>told][:UNSENT_ANSWERS]
        if previous:
            rows.append({'role':'assistant','content':service.scrub_work_text(previous['id'],previous['response']),
                         'job_id':previous['id'],'channel':previous.get('channel'),'qualifier':None,
                         'previous_report':True,   # #2339: kept in the run's turn whatever else is sent
                         'request_key':previous['request_key'],'created':previous['created']})
        # Both worker routes and the planner apply turn_context's existing earlier-turn bounds.
        # #671: the run is told it is one run of a schedule Still keeps and delivers.
        fact=service.preparation_run_fact(job)
        content=self.run_request(job,row)
        if fact:content+='\n\n'+fact
        if previous:
            # #692: the worker's envelope shows earlier turns without their time; say which report it is.
            row_zone=(row or {}).get('timezone')
            content+='\n\n'+msg('preparations.previous_report',at=prep.local_text(previous['created'],row_zone))
            # #1035: a run after a delivered report writes the next update of a series, not a fresh answer.
            content+='\n'+msg('preparations.series_update')
        if unsent:
            zone=(row or {}).get('timezone')
            content+='\n\n'+msg('preparations.unsent_answers')+''.join(
                f"\n\n[{prep.local_text(item['created'],zone)}]\n{el.excerpt(service.scrub_work_text(item['id'],item['response']),UNSENT_CHARS)}"
                for item in reversed(unsent))
        premises=self.premise_note(job,row)
        if premises:content+='\n\n'+premises
        if row and prep.offered(row):
            # #393: the run works within what the owner read and accepted, not only its brief.
            content+='\n\n'+msg('preparations.accepted_offer_label')+'\n'+prep.accepted_offer(row)
        if row and row.get('line_id'):
            # #798: the line's current brief (its standing rules) and its earlier outcomes.
            content+='\n\n'+self.line_run_input(job,row)
        handoff=checks.handoff_event(service.store,job)
        if handoff:
            from .quickstart_store import owner_words_work
            trace=handoff['trace']
            for event in trace.get('events',()):
                source=service.store.job(event['source_work_id']) if event.get('source_work_id') else None
                if owner_words_work(source) and not service.store.work_request_forgotten(source['id']):
                    event['output']=service._redact_known_secrets(source['message'])
            content+='\n\n'+checks.handoff_text(service.store,trace,(row or {}).get('timezone'))
        rows.append({'role':'user','content':content,'job_id':job['id'],'channel':job.get('channel'),'qualifier':None,
                     'request_key':job.get('request_key'),'created':job.get('created')})
        return rows

    def held_back(self, item):
        """#2313: whether this run's answer (``REACHED_COLUMNS``) stayed in Still though the owner has a messenger.

        A ``when_needed`` run is stored the way an answer read on this computer is; what tells them apart is that
        neither a notification nor a bundle took it to the owner.
        """
        if item['delivery']=='sent' or item['chat_id'] is not None or item['notified'] or item['bundled']:return False
        row=self.service.preparations.get(prep.preparation_of(item['request_key'])) or {}
        return (row.get('delivery_mode')==prep.DELIVERY_WHEN_NEEDED
                and any(surface.pairing() is not None for surface in self.service.surfaces))

    def declare_premises(self, db, row, work_id, names, now):
        """#1796: record what a row outside a line rests on, as the owner's AI named it; the names that hold no value.

        Inside ``db``'s transaction when there is one, else in its own.
        """
        # A line is one scope for all its pieces; what it rests on is declared by its decisions (``decide``),
        # so one piece cannot narrow or silence the whole line.
        if not isinstance(names,str) or not names.strip() or row.get('line_id'):return []
        scope=premise_changes.scope_of(row)
        if db is not None:return premise_changes.declare(db,scope,work_id,names,now)[1]
        store=self.service.store
        with store.db() as own:
            own.execute('BEGIN IMMEDIATE')
            store.require_read_checkpoint_writer(own)
            return premise_changes.declare(own,scope,work_id,names,now)[1]

    def premise_note(self, job, row):
        """#1785: the facts this row or line was set up with that changed since, told once to its next run.

        Read-only toward the row: it only records the values this run was told (``premise_changes``).
        """
        if not row or row.get('origin')==prep.ORIGIN_DREAM:return ''
        service=self.service
        try:
            setup=()
            if row.get('line_id'):
                brief=service.lines.current(row['line_id'])
                setup=(brief.get('written_in'),) if brief else ()
            changes,scope,premises=premise_changes.stale_premises(service.store,row,job,setup_works=setup)
            premise_changes.record_run(service.store,job.get('id'),scope,premises,changes,service.preparations.clock())
            text=premise_changes.note_text(changes,row.get('timezone'),redact=service._redact_known_secrets)
            return text
        except Exception as exc:  # noqa: BLE001 - an optional note must not stop the run
            LOG.warning('premise note unavailable work=%s kind=%s',job.get('id'),type(exc).__name__)
            return ''

    def home_zone(self):
        """The time zone for owner-facing schedule text, if configured."""
        service=self.service
        try:return service.context_observations.settings().get('timezone') or None
        except Exception:return None

    def preparation_proposal_html(self, bound):
        """#393: the Telegram proposal with each run's brief folded (expandable quote)."""
        service=self.service
        return service._redact_known_secrets(prep.proposal_html(bound['proposals'],bound['remaining'],service.home_zone()))

    def queue_preparation_proposal(self, job):
        """Offer this Work's unaccepted preparations to the paired owner once (#659).

        #1907 (owner direction 2026-12-15): work scheduled from an owner request or steer is told by the
        AI's own reply, not by a second receipt with a cancel button; the owner changes or cancels it by
        saying so (``settings_write preparations cancel``) or reacting to the reply.
        """
        service=self.service
        rows=service.preparations.proposed_from(job['id'])
        if rows:
            target=job
            if self.day_plan_run(job):
                # The plan's result stays local. Its offer goes to the owner's latest conversation.
                owner=self.owner_last_work()
                if owner:target={**job,'channel':owner['channel'],'chat_id':owner['chat_id']}
            service.queue_notification(target,'preparation_proposed',fingerprint=prep.digest(prep.proposal_page(rows)[0]))

    def suggest_preparations(self, anchor_id, items, judgments=None):
        """Schedule the look-back's preparations (#583, #717) as rows of its anchor Work; ``(outcomes, calls)``.

        ``items`` passed ``om.validate_suggestions`` (at least one cited turn).  Each
        is then validated by ``schedule_preparation``'s own normalisers and skipped when a preparation
        with the same goal is active or the owner declined it recently (``declined_before``, whose
        judgment is the only model call here, counted in ``calls`` and asked only while the upkeep
        budget has one left).  #717 (owner direction 2026-11-07): it is scheduled at once
        (``ACCEPTED_DREAM``, never paying, ``self_set_run``); the owner is told once, in waking hours, with
        a cancel button (``queue_preparation_suggestion``).  An anchor that already had a proposal or a
        scheduled notice gets none.  Outcomes hold ids and reasons, no text.
        """
        service=self.service
        now=service.preparations.clock()
        dream_anchor=service.store.job(anchor_id)

        def offered(work_id):
            with service.store.db() as db:
                told=db.execute("SELECT 1 FROM telegram_notifications n JOIN preparations p "
                                "ON n.job_id=p.created_from || '/dream:' || p.id "
                                "WHERE p.created_from=? AND n.kind='preparation_scheduled' LIMIT 1",
                                (work_id,)).fetchone()
                # #1907: the reply told what the owner's Work scheduled; that Work counts as told.
                scheduled=db.execute("SELECT 1 FROM preparations WHERE created_from=? AND accepted_by IN (?,?,?,?) LIMIT 1",
                                     (work_id,prep.ACCEPTED_OWNER_REQUEST,prep.ACCEPTED_OWNER_WORK,prep.ACCEPTED_OWNER_STEER,
                                      prep.ACCEPTED_LINE_INHERIT)).fetchone()
            return bool(told or scheduled or service.preparations.proposed_from(work_id)
                        or service.store.notification_of(work_id,'preparation_proposed')
                        or service.store.notification_of(work_id,'preparation_scheduled'))

        def source_anchor(item):
            """#1854: the newest cited Work that is a real Work on a conversation surface, else None."""
            cited=item.get('source_works')
            found=[]
            for work_id in (cited if isinstance(cited,list) else []):
                job=service.store.job(work_id) if isinstance(work_id,str) else None
                if job and service.surface_of(job) is not None:found.append(job)
            return max(found,key=lambda job:(job.get('created') or '',job['id'])) if found else None

        anchors=[source_anchor(item) or dream_anchor for item in items]
        verdicts={}
        for job in anchors:
            if job and job['id'] not in verdicts:
                verdicts[job['id']]='anchor-offered' if offered(job['id']) else ('no-surface' if service.surface_of(job) is None else None)
        if not dream_anchor or all(not job or verdicts[job['id']] for job in anchors):
            return [{'reason':'anchor-offered'} for _item in items],0
        outcomes,calls=[],0
        for item,anchor in zip(items,anchors):
            if not anchor or verdicts[anchor['id']]:
                outcomes.append({'reason':verdicts[anchor['id']] if anchor else 'anchor-offered'})
                continue
            args={name:item.get(name) for name in ('kind','goal','due','recurrence','delivery','title','offer')}
            once=args['recurrence']==om.SUGGESTION_ONCE
            if once:args['recurrence']=None
            try:
                if args['delivery']=='keep':raise prep.PreparationRefusal('invalid_delivery')
                runs=item.get('runs')
                if not once and (type(runs) is not int):raise prep.PreparationRefusal('invalid_max_runs')
                line=item.get('line')
                if line:
                    brief=service.lines.readable(line)
                    if not (brief and brief['state']==el.STATE_ACTIVE and service.lines.provenance(line).get('by')=='look-back'
                            and self.line_announced(line)):
                        line=None
                fields=service.preparation_fields(args,now)
                if fields['recurrence'] is None and not once:raise prep.PreparationRefusal('invalid_recurrence')
                goal=fields['goal']
                if service.preparations.has_active_goal(goal):
                    outcomes.append({'reason':'active'})
                    continue
                declined=service.preparations.declined_goals(now)
                if declined and goal not in declined:
                    if service.owner_model.allowance(service.owner_model.clock())[0]<1:
                        outcomes.append({'reason':om.STOPPED_CAP})
                        continue
                    calls+=1
                if service.declined_before(anchor_id,goal,now,judge=judgments):
                    outcomes.append({'reason':'declined_before'})
                    continue
                row=service.preparations.create(kind=fields['kind'],goal=goal,due_at=fields['due_at'],timezone=fields['timezone'],
                                             recurrence=fields['recurrence'],
                                             channel=service.preparation_channel(anchor,fields['kind'],args['delivery']),
                                             created_from=anchor['id'],state=prep.STATE_SCHEDULED,accepted_by=prep.ACCEPTED_DREAM,
                                             delivery_mode=fields['delivery_mode'],title=fields['title'],offer=fields['offer'],
                                             origin=prep.ORIGIN_DREAM,line_id=line or None,
                                             max_runs=None if once else max(1,min(runs,prep.DREAM_MAX_RUNS)))
            except prep.PreparationRefusal as exc:
                outcomes.append({'reason':exc.code})
                continue
            if row.get('already_proposed'):
                outcomes.append({'reason':'active'})
                continue
            outcomes.append({'preparation_id':row['id'],'kind':row['kind'],'recurrence':row['recurrence']})
            LOG.info('preparation scheduled by look back id=%s work=%s kind=%s',row['id'],anchor['id'],row['kind'])
        return outcomes,calls

    def queue_preparation_suggestion(self, job, one_off=False):
        """Tell every untold scheduled dream once, each with its own existing cancel notice.

        All anchors are considered together in waking hours.  A stable per-row notice key uses
        the queue's existing uniqueness. Delivery receipts are consumed by the tick.
        Legacy unaccepted proposals keep their existing acceptance path.
        ``one_off`` remains a compatibility argument; standing rows are told on the tick too.
        """
        service=self.service
        now=service.preparations.clock()
        if not self.look_back_on():
            return None
        first=None
        tellable=service._owner_local_hour(now) in prep.SUGGESTION_OFFER_HOURS
        rows=service.preparations.untold_scheduled_suggestions() if tellable else []
        for row in rows:
            if self.line_preparation_announced(row):continue
            anchor=service.store.job(row['created_from'])
            if not anchor:continue
            surface=service.surface_of(anchor)
            if surface is None:continue
            notice_key=f"{row['created_from']}/dream:{row['id']}"
            # This new schedule is announced now; work-mode guards apply to this notice's
            # lifetime, not the older conversation used as evidence for the dream.
            notification=service.store.telegram.queue_notification(
                notice_key,anchor['chat_id'],surface.owner_generation(),'preparation_scheduled',
                fingerprint=PREPARED_IDS_PREFIX+row['id'],surface=surface.name,created=now)
            if notification is None:continue
            first=first or notification
            LOG.info('preparation suggestion queued anchor=%s id=%s',row['created_from'],row['id'])
        # Only legacy proposals still need the old grouped offer/acceptance message.
        anchor,rows=service.preparations.unoffered_suggestions(now,one_off=job is None)
        if rows:
            target=job or service.store.job(anchor)
            if target:
                rows=prep.proposal_page(rows)[0]
                service.queue_notification({**target,'id':anchor},'preparation_proposed',fingerprint=prep.digest(rows))
                notification=service.store.notification_of(anchor,'preparation_proposed')
                if notification is not None:
                    service.preparations.mark_offered(rows,now)
                    first=first or notification
        return first

    def offer_one_off_suggestion(self, now=None):
        """Tell all untold dream rows on the tick, within the owner's waking hours.

        The historical entry point also tells standing rows so they do not wait for a new Work.
        """
        service=self.service
        now=service.preparations.clock() if now is None else now
        if service._owner_local_hour(now) not in prep.SUGGESTION_OFFER_HOURS:return None
        return service.queue_preparation_suggestion(None)

    def preparation_cancel_markup(self, notification_id):
        """#1455: the one button that cancels exactly the reservations a message confirmed."""
        service=self.service
        return {'inline_keyboard':[[{'text':msg('button.cancel_reservation'),'callback_data':f"p7p:{notification_id}:cancel"}]]}

    def preparation_restore_markup(self, notification_id):
        """Undo only the cancellations recorded on this message."""
        return {'inline_keyboard':[[{'text':msg('button.restore_reservation'),'callback_data':f"p7p:{notification_id}:restore"}]]}

    def undo_self_change(self, fingerprint, *, preparation_id=None):
        """#1097: the self-change notice's button: undo exactly the run whose receipt it shows.

        True when undone; False when the row changed since (owner edit, another run, an
        earlier undo), so a stale button never reverts a later change.
        """
        if not isinstance(fingerprint,str):return False
        service=self.service
        with service.store.db() as db:
            receipt=db.execute("SELECT detail FROM tool_events WHERE tool='preparation_self_change' "
                               "AND json_extract(detail,'$.fingerprint')=?",(fingerprint,)).fetchone()
        if not receipt:return False
        event=json.loads(receipt['detail'])
        if preparation_id is not None and event['preparation_id'] != preparation_id:
            return False
        try:service.preparations.restore(event['preparation_id'],self_change_run_key=event['run_key'])
        except prep.PreparationRefusal:return False
        return True

    def restore_preparation(self, preparation_id, *, cancelled_at=None):
        """Restore future runs without reopening a cancelled run's input requests."""
        return self.service.preparations.restore(preparation_id,cancelled_at=cancelled_at)

    def scheduled_notice_text(self, ids):
        """#1455, #1907: what a scheduled notice says: each reservation, and that the owner's words change it."""
        service=self.service
        # A one-off can finish while its already-queued notice is still waiting for delivery.
        # Keep that receipt visible too, so settling the first run cannot silently erase it.
        rows=[row for row in (service.preparations.get(item) for item in ids) if row and (
            row['state'] in prep.ACTIVE_STATES or row.get('accepted_by')==prep.ACCEPTED_DREAM
            and row['state'] in (prep.STATE_DELIVERED,prep.STATE_FAILED,prep.STATE_UNKNOWN))]
        if not rows:return None
        # #1570: the owner's own clock when no zone is set (the device's zone), the day's order, and plain terms.
        home=service.home_zone()
        if not home:
            from .current_context import host_zone
            try:home=host_zone()[0]
            except LookupError:home=None  # an unset container UTC: the zone stays named, as before
        rows=sorted(rows,key=lambda row:row['due_at'])
        # #1642: one entrusted line's day is often several rows (each row holds one time or rhythm). The owner
        # reads it as one plan under the line's name, a line per step, and learns the button cancels all of them.
        counts={}
        for row in rows:
            if row.get('line_id'):counts[row['line_id']]=counts.get(row['line_id'],0)+1
        names={}
        for line_id,count in counts.items():
            brief=service.lines.readable(line_id) if count>1 else None
            if brief:names[line_id]=el.line_name(brief,service._redact_known_secrets)
        parts,shown=[],set()
        for row in rows:
            line_id=row.get('line_id')
            if line_id not in names:
                parts.append(service._redact_known_secrets(prep.proposal_summary(row,home,brief=False,compact=True)))
                continue
            if line_id in shown:continue
            shown.add(line_id)
            steps=[item for item in rows if item.get('line_id')==line_id]
            parts.append('\n'.join([msg('notice.preparation_line_group',line=names[line_id],count=len(steps))]+[
                service._redact_known_secrets(msg('notice.preparation_line_step',title=prep.owner_title(item),
                                                  when=prep.schedule_text(item,home,compact=True))) for item in steps]))
        # #1907: no button; the owner changes or cancels by saying so or reacting.
        return msg('notice.preparation_scheduled')+'\n'+'\n'.join(parts)+'\n'+msg('notice.preparation_cancel_hint')

    def offered_proposals(self, notification):
        """The exact proposals a proposal message shows, or [] if they changed (#659).

        Recomputed from the Work's current proposals; the buttons act only
        when the rendered set still has the digest the message was queued with.
        """
        service=self.service
        shown,remaining=prep.proposal_page(service.preparations.proposed_from(notification['job_id']))
        if not shown or prep.digest(shown)!=notification['fingerprint']:return [],0
        return shown,remaining

    def answer_preparation_proposal(self, notification, proposals, accept, by='button', owner_work_id=None):
        """The owner's yes or no to exactly the ``proposals`` one sent message offered (#659; #172 judged answers).

        The button's path, shared with a judged reply or reaction.  An accepted
        message keeps a cancel button bound to exactly what it accepted (#1455).
        Returns what the message now says.
        """
        service=self.service
        accepted,expired,stale=[],[],[]
        capacity_refusal=None
        for row in proposals:
            try:
                resume_offer=row.get('origin')==prep.ORIGIN_LINE_RESUME
                if accept:
                    by_value=prep.ACCEPTED_OWNER_BUTTON if by=='button' else prep.ACCEPTED_OWNER_ANSWER
                    if resume_offer:
                        surface=next(item for item in service.surfaces if item.name==notification['surface'])
                        job={'id':owner_work_id or notification['job_id'],'chat_id':notification['chat_id'],
                             'channel':surface.channel_prefix+notification['generation']}
                        with service.store.db() as db:
                            db.execute('BEGIN IMMEDIATE')
                            kept=service.preparations.accept(row['id'],by_value,offer_digest=prep.digest([row]),
                                                             accepted_from=owner_work_id,db=db)
                            self.today_notice(job,kept,db)
                    else:
                        service.preparations.accept(row['id'],by_value)
                    accepted.append(row)
                elif resume_offer:
                    service.preparations.decline_line_resume(row['id'],prep.digest([row]))
                else:
                    service.cancel_preparation(row['id'])
            except prep.PreparationRefusal as exc:
                if resume_offer and exc.code=='too_many':
                    capacity_refusal=str(exc)
                    continue
                if resume_offer and exc.code in ('line_resume_stale','invalid_state','not_found'):
                    # It may have changed between binding the message and settling the button.
                    stale.append(row)
                    continue
                # #395: a watch whose window ended while the message waited is not started.
                if exc.code!='expired':raise
                service.cancel_preparation(row['id'])
                expired.append(row)
        if capacity_refusal and not (accepted or expired or stale):
            return capacity_refusal  # Keep the exact offer open so the owner can retry.
        if accept:
            result_kind='preparation_accepted' if accepted else 'preparation_expired' if expired else 'preparation_already_settled'
        else:
            result_kind='preparation_denied' if len(stale)<len(proposals) else 'preparation_already_settled'
        LOG.info('preparation %s by owner %s work=%s count=%s expired=%s','accept' if accept else 'deny',by,
                 notification['job_id'],len(proposals),len(expired))
        service.store.update_notification(notification['id'],result_kind,fingerprint=(
            PREPARED_IDS_PREFIX+','.join(row['id'] for row in accepted) if accepted else None))
        markup={'inline_keyboard':[]}  # #1907: the owner's words, not a button, change what was accepted
        text=service.notification_text(result_kind)
        if accepted and expired:text+='\n'+service.notification_text('preparation_expired')
        if stale:
            stale_text=msg('preparations.line_resume_stale')
            text=stale_text if result_kind=='preparation_already_settled' else text+'\n'+stale_text
        if capacity_refusal:text+='\n'+capacity_refusal
        if isinstance(notification.get('message_id'),int):
            try:service.telegram.edit_message_text(notification['chat_id'],notification['message_id'],text,markup)
            except ProviderError:pass
        return text

    def preparation_reply_prefix(self, job):
        """A prepared answer says what it was prepared for; a reminder needs nothing."""
        service=self.service
        preparation_id=prep.preparation_of(job.get('request_key'))
        if preparation_id is None or job.get('model')=='preparation':return ''
        row=service.preparations.get(preparation_id) or {'goal_text':job.get('message') or ''}
        return (msg('quickstart_service.prepared_result', title=prep.owner_title(row))+'\n\n')

    def settings_decision(self, row):
        """The row with the last decision Settings may claim.

        Preserve Lane S's decision Evidence; Settings claims a held failure was told
        only after its bundle has the same receipt meaning as line_outcomes.
        """
        if (row.get('last_decision_reason')==prep.REASON_RUN_FAILED_TOLD
                and row.get('line_id') and not self.held_failure_told(row)):
            return {**row,'last_decision':prep.DECISION_QUIET,'last_decision_reason':prep.REASON_RUN_FAILED}
        return row

    @staticmethod
    def short_result(response):
        """A run's answer as Settings lists it: the first 280 characters."""
        last=str(response or '')
        return last[:280]+('…' if len(last)>280 else '')

    def preparations_status(self):
        """The Settings 준비해 둔 일 list: owner's own view (#659)."""
        from . import owner_roots
        service=self.service
        home_zone=service.home_zone()
        now=service.preparations.clock()
        day=service.preparations.budget_day(now)
        rows=[]
        lines={brief['line_id']:el.line_name(brief) for brief in service.lines.lines()}
        # #1005: a line's finished pieces come back once per line in ``piece_groups``.
        source_rows=service.preparations.rows(finished_pieces=False)
        for row in source_rows:
            # Preserve Lane S's decision Evidence; Settings claims a held failure was told
            # only after its bundle has the same receipt meaning as line_outcomes.
            row=self.settings_decision(row)
            last=self.short_result(row.get('last_response'))
            terms=prep.stored_window_terms(row)
            if row.get('self_change') and not row.get('self_change_undone'):
                last += '\n' + self.self_change_text(json.loads(row['self_change']))
            rows.append({'id':row['id'],'kind':row['kind'],'goal':row['goal_text'],'state':row['state'],
                         # #393: the owner's name and offer for it, when the AI wrote them.
                         'title':row.get('title_text'),'offer':row.get('offer_text'),
                         # #581: native form values are local wall times; parse_due owns zone resolution.
                         'due_local_input':datetime.fromtimestamp(row['due_at'],prep.zone(row['timezone'])).strftime('%Y-%m-%dT%H:%M'),
                         'due':row['due_at'],'due_iso':datetime.fromtimestamp(row['due_at'],prep.zone(row['timezone'])).isoformat(),'due_local':prep.local_text(row['due_at'],row['timezone'],home_zone),
                         'recurrence_labels':{lang:prep.rule_text(row['recurrence'],lang,timezone_name=row['timezone'],home_zone=row['timezone'])
                                              for lang in LANGUAGES} if str(row['recurrence'] or '').startswith('RRULE:') else None,
                         'timezone':row['timezone'],'recurrence':row['recurrence'],'delivery':service.preparation_delivery(row),
                         'accepted_by':row['accepted_by'],'last_outcome':row['last_outcome'],'last_work_id':row['last_run_job_id'],
                         'last_status':row.get('last_status'),'last_delivery':row.get('last_delivery'),
                         'last_result':last,'prepared_at':row['prepared_at'],
                         'created_at':row['created_at'],
                         # #719: the watch window, its bound and the last typed decision.
                         'every_minutes':(row['every_seconds']//60) if row.get('every_seconds') else None,
                         'until_local_input':datetime.fromtimestamp(row['until_at'],prep.zone(row['timezone'])).strftime('%Y-%m-%dT%H:%M') if row.get('until_at') else None,
                         'until_local':prep.local_text(row['until_at'],row['timezone'],home_zone) if row.get('until_at') else None,
                         'until':datetime.fromtimestamp(row['until_at'],prep.zone(row['timezone'])).isoformat() if row.get('until_at') else None,
                         'max_runs':row.get('max_runs'),'run_count':row.get('run_count') or 0,
                         'max_window_runs':prep.MAX_DAILY_WINDOW_RUNS * (1 if terms.get('recurrence') else prep.MAX_WINDOW_SECONDS // 86400),
                         'window_recurrence':terms.get('recurrence'),
                         'report_every_minutes':terms['report_seconds']//60 if terms.get('report_seconds') else None,
                         'last_decision':row.get('last_decision'),'last_decision_reason':row.get('last_decision_reason'),
                         # #798: the short name of the line this row works for.
                         'line_id':row.get('line_id'),'line_task':lines.get(row.get('line_id')),
                         'line_account':row.get('origin')==prep.ORIGIN_LINE_ACCOUNT})
            if row['state']==prep.STATE_PROPOSED and row.get('origin')==prep.ORIGIN_LINE_RESUME:
                rows[-1]['resume_offer_fingerprint']=prep.digest([row])
            # #1636: a quiet row checks less often; the owner sees it with the time of the next check.
            now=service.preparations.clock()
            with service.store.db() as db:rested=prep.rest_next_check(row,now,db)
            if rested is not None:
                # #2204: the owner sees that the row rests for today, what said so and when it goes on.
                at,quote=prep.local_text(rested,row['timezone'],home_zone),service._redact_known_secrets(prep.rest_state(row)['quote'])
                rows[-1]['backed_off']={lang:msg('preparations.resting',lang,at=at,quote=quote) for lang in LANGUAGES}
            next_check=prep.backoff_next_check(row,now) if rested is None else None
            if next_check is not None:
                at=prep.local_text(next_check,row['timezone'],home_zone)
                rows[-1]['backed_off']={lang:msg('preparations.backed_off',lang,at=at) for lang in LANGUAGES}
            if row.get('check_spec'):
                try:
                    view=checks.owner_view(service.store,row,day,home_zone)
                    labels={lang:service._redact_known_secrets(prep.schedule_text(row,home_zone,lang))
                            for lang in LANGUAGES}
                except CredentialError:
                    view={'code':'[redacted]'}
                    labels=dict.fromkeys(LANGUAGES,'[redacted]')
                rows[-1]['check']=view
                if prep.Preparations.self_undoable(row,'check'):
                    rows[-1]['undo_check']=json.loads(row['self_change'])['fingerprint']
                rows[-1]['every_minutes']=None
                rows[-1]['recurrence_labels']=labels
        # #575: the page uses the same catalog in its selected language.
        labels={'check_code':'checks.code','check_undo':'button.undo','check_undone':'preparations.self_change_undone',
                **{'check_'+key:'checks.'+key for key in ('today','last_run','allowed_requests','result_quiet',
                   'result_hit','result_failure','result_none','failures','state_unsaved','setup_missing','library',
                   'credential','requested_pause')},
                **{'budget_'+key:'scheduled_budget.'+key for key in ('label','help')}, 'save':'label.save', 'accept':'button.preparation_accept','decline':'button.preparation_decline',
                **{'root_'+key:'preparations.root_'+key for key in ('command','standing','unnamed_command',
                   'unnamed_standing','count','revises','revised_by','revision_command','stop','keep','confirm','stop_warning','stopped','stop_done')},
                **{'delivery_'+mode:'preparations.delivery_'+mode for mode in ('send','keep','when_needed')},
                **{operation:'settings_orchestrator.label_preparations_'+operation for operation in ('pause','resume','edit','run_now')},
                **{field:'preparations.field_'+field for field in ('due','recurrence','every_minutes','until','max_runs',
                                                                              'rule','weekly_days','monthly_day','interval','rule_until')},
                **{'day_'+day:'preparations.day_'+day for day in prep.RULE_DAYS},
                'max_runs_hint':'preparations.max_runs_hint',
                'last_day':'preparations.rule_last_day','timezone':'label.time_zone','paused':'settings_orchestrator.paused','saved':'preparations.saved',
                'row_revised_from':'preparations.row_revised_from','pieces_finished':'preparations.pieces_finished','pieces_newest':'preparations.pieces_newest'}
        # The same daily notice is visible in local Settings when no sending surface is paired.
        from .telegram_locale import translate
        notice_id = prep.SCHEDULED_USAGE_PREFIX + day
        with service.store.db() as db:
            notice = db.execute('SELECT content FROM messages WHERE job_id=? ORDER BY id LIMIT 1', (notice_id,)).fetchone()
        budget = {**service.preparations.budget_settings(), 'max':prep.MAX_SCHEDULED_DAILY_CALLS,
                  'notice':{lang:translate(notice['content'], lang) for lang in LANGUAGES} if notice else {}}
        groups=[]
        for line_id,group in service.preparations.finished_pieces_by_line().items():
            group['rows']=[self.settings_decision(piece) for piece in group['rows']]
            source_rows.extend(group['rows'])
            groups.append({'line_id':line_id,'line_task':lines.get(line_id),'count':group['count'],'states':group['states'],
                           'pieces':[{'id':piece['id'],'state':piece['state'],'goal':piece['goal_text'],
                                      'due_local':prep.local_text(piece['due_at'],piece['timezone'],home_zone),
                                      'last_work_id':piece['last_run_job_id'],'last_decision':piece.get('last_decision'),
                                      'last_decision_reason':piece.get('last_decision_reason'),
                                      'last_result':self.short_result(piece.get('last_response'))}
                                     for piece in group['rows']]})
        with service.store.db() as db:
            display=service.preparations.display_roots(source_rows,db=db)
            # #1765: rows a later command revised, by the earlier commands whose work they were (display only).
            revised=service.preparations.revised_roots([{**row,'root_id':display.get(row['id'])} for row in source_rows],db=db)
            records=service.preparations.owner_root_records({*display.values(),*(root for ids in revised.values() for root in ids)},db=db)
            by_root={}
            for row in sorted(source_rows,key=lambda row:(row['state'] not in prep.ACTIVE_STATES,row['due_at'])):
                if root_id:=display.get(row['id']):
                    by_root.setdefault(root_id,[]).append(row['id'])
            def root_name(root):
                # As the check view above: an unreadable credential key masks the name, not the whole list.
                try:return owner_roots.label(db,root,redact=service._redact_known_secrets)
                except CredentialError:return '[redacted]'
            def named(root_id):
                return {'id':root_id,'name':root_name(records[root_id])} if root_id in records else None
            state_of={row['id']:row['state'] for row in source_rows}
            revised_from={row_id:[item for root_id in earlier_ids if (item:=named(root_id))] for row_id,earlier_ids in revised.items()}
            earlier={}  # #1765: root -> {earlier root: its live rows revised} and the reverse
            later={}
            for row_id,earlier_ids in revised.items():
                for earlier_id in earlier_ids:
                    earlier.setdefault(display[row_id],{}).setdefault(earlier_id,[]).append(row_id)
                    later.setdefault(earlier_id,{}).setdefault(display[row_id],[]).append(row_id)
            def links(table,root_id):
                return [{**item,'count':len(ids)} for earlier_id,ids in table.get(root_id,{}).items() if (item:=named(earlier_id))]
            roots=[{'id':root_id,'kind':root['kind'],'via':root['via'],
                    'name':root_name(root),
                    'revises':links(earlier,root_id),'revised_by':links(later,root_id),
                    'revision_only':bool(earlier.get(root_id)) and all(row_id in revised for row_id in row_ids if state_of[row_id] in prep.ACTIVE_STATES),
                    'stands':owner_roots.stands(root,now),'revoked_reason':root['revoked_reason'],
                    'stoppable':root['kind']==owner_roots.KIND_COMMAND and root['revoked_at'] is None,'rows':row_ids}
                   for root_id,row_ids in by_root.items() if (root:=records.get(root_id))]
        for row in rows:
            row['root_id']=display.get(row['id'])
            if revised_from.get(row['id']):row['revised_from']=revised_from[row['id']]
        for group in groups:
            for piece in group['pieces']:
                piece['root_id']=display.get(piece['id'])
        return {'preparations':rows,'roots':roots,'piece_groups':groups,'finished_total':service.preparations.finished_total(),'budget':budget,'management':{key:{lang:msg(message_id,lang) for lang in LANGUAGES} for key,message_id in labels.items()}}

    def stop_run(self, db, row):
        """The owner's stop of a schedule, a line or a command also ends its running Work, at that Work's next step."""
        if row['state']!=prep.STATE_RUNNING or not row['last_run_job_id']:return
        self.service.store.append_config_list(WORK_STOP_KEY,row['last_run_job_id'],WORK_STOP_KEEP,db=db)
        db.execute("UPDATE jobs SET status='cancelled',delivery='cancelled' WHERE id=? AND status='queued'",(row['last_run_job_id'],))

    def cancel_preparation(self, preparation_id, *, include_lineage=True, by_work=None):
        """``Preparations.cancel`` plus ending its run (#2203) and withdrawing that run's location request (#774).

        A run that asked the owner for a location would otherwise continue on
        the answer and run the cancelled preparation's goal again.
        ``by_work``: the Work whose settings change this is.  With no owner present a scheduled run can cancel only
        its own schedule, and it still finishes and reports; every other cancel is the owner's typed or confirmed word.
        """
        service=self.service
        asked=service.store.job(by_work) if by_work else None
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            service.store.require_read_checkpoint_writer(db)
            running={found['id']:dict(found) for found in db.execute(
                'SELECT id,state,last_run_job_id FROM preparations WHERE state=?',(prep.STATE_RUNNING,))}
            row=service.preparations.cancel(preparation_id,db=db,include_lineage=include_lineage)
            if not (asked and service.unattended_work(asked)):
                for stopped in set(row['stopped_rows'])&set(running):self.stop_run(db,running[stopped])
        self.withdraw_cancelled_location(row)
        for other in row.get('stopped_rows') or ():
            # #1752: the stop also ended the commitment's live row; its run's pending request goes too.
            if other!=row['id']:self.withdraw_cancelled_location(self.service.preparations.get(other))
        return row

    def withdraw_cancelled_location(self, row):
        service=self.service
        if row['state']==prep.STATE_CANCELLED and row.get('last_run_job_id'):
            if service.context_observations.cancel_work_requests(row['last_run_job_id']):
                service.store.remove_telegram_photo(row['last_run_job_id'])

    def preparation_request(self, body):
        """Owner Settings operations on one preparation (#659, #575)."""
        service=self.service
        if not isinstance(body,dict):raise ValueError(msg('quickstart_service.check_preparation_request'))
        operation=body.get('operation')
        if operation=='list':return service.preparations_status()
        if operation=='set_budget':
            service.preparations.set_budget(body.get('daily_calls'))
            return service.preparations_status()
        if operation=='delete_finished':
            result=service.preparations.delete_finished()
            LOG.info('preparation delete_finished count=%s by owner settings',result['deleted'])
            return {**service.preparations_status(),'deleted':result['deleted']}
        preparation_id=body.get('id')
        if not isinstance(preparation_id,str) or not preparation_id:raise ValueError(msg('quickstart_service.select_preparation'))
        if operation in ('accept','cancel'):
            row=service.preparations.get(preparation_id)
            fingerprint=body.get('fingerprint')
            if row and row.get('origin')==prep.ORIGIN_LINE_RESUME and (row['state']==prep.STATE_PROPOSED or fingerprint is not None):
                if operation=='accept':
                    with service.store.db() as db:
                        db.execute('BEGIN IMMEDIATE')
                        kept=service.preparations.accept(preparation_id,prep.ACCEPTED_OWNER_BUTTON,offer_digest=fingerprint,db=db)
                        self.today_notice({'id':row['created_from'],'channel':'web','chat_id':None},kept,db)
                else:
                    service.preparations.decline_line_resume(preparation_id,fingerprint)
            elif operation=='accept':
                service.preparations.accept(preparation_id,prep.ACCEPTED_OWNER_SETTINGS)
            else:
                service.cancel_preparation(preparation_id,by_work=body.get('by_work'))
        elif operation=='delete':service.preparations.delete(preparation_id)
        elif operation=='pause':service.preparations.pause(preparation_id)
        elif operation=='resume':service.preparations.resume(preparation_id)
        elif operation=='restore':
            fingerprint=body.get('fingerprint')
            if fingerprint is None and 'expected_successor' in body:
                # #1746: the owner's confirmed draft bound the live row this restore stops.
                service.preparations.restore(preparation_id,expected_successor=body['expected_successor'])
            elif fingerprint is None:
                service.restore_preparation(preparation_id)
            elif not self.undo_self_change(fingerprint,preparation_id=preparation_id):
                raise ValueError(msg('preparations.self_change_undo_stale'))
        elif operation=='edit':service.preparations.edit(preparation_id,**{key:value for key,value in body.items() if key not in ('operation','id')})
        elif operation=='run_now':
            row=service.preparations.get(preparation_id)
            if not row:raise prep.PreparationRefusal('not_found')
            held=self.held_row(row)
            channel=service.preparations.notice_channel(row) if held else row['channel']
            surface=next((item for item in service.surfaces if item.name==channel),None)
            pairing=surface.pairing() if surface is not None else None
            # The owner asked for this answer now. Only scheduled runs remain held;
            # the ordinary reply path rechecks work mode and this bound pairing.
            send=pairing is not None and (held or row.get('delivery_mode')!=prep.DELIVERY_WHEN_NEEDED)
            work_id=service.preparations.run_now(preparation_id,channel=pairing.channel if send else 'web',chat_id=pairing.owner if send else None)
            if held and work_id:
                destination=(pairing.owner,pairing.channel[len(surface.channel_prefix):],surface.name) if send else []
                self.record_held_pairing(row,work_id,destination,'owner_requested',service.preparations.clock())
        else:raise ValueError(msg('quickstart_service.unsupported_preparation'))
        LOG.info('preparation %s id=%s by owner settings',operation,preparation_id)
        return service.preparations_status()

    # -- #799: inferred lines, stood only by the look back -----------------------------------------

    def line_evidence(self, work_ids, now, *, minimum_days=2):
        """Resolve every citation from the store; no model-supplied provenance or dates."""
        from .current_context import owner_today
        from .quickstart_store import owner_words_work
        service=self.service
        if not isinstance(work_ids,list) or not work_ids:raise el.LineRefusal('line_evidence_sources')
        days=set()
        for work_id in work_ids:
            work=service.store.job(work_id) if isinstance(work_id,str) else None
            if (not owner_words_work(work) or not service.owner_typed_work(work)
                    or work.get('provider') in (None,'builtin') or work.get('status') not in ws.AVAILABLE_RESULT
                    or service.store.work_request_forgotten(work_id)
                    or service.store.managed_owner_state(work_id)
                    or not now-om.LINE_EVIDENCE_DAYS*86400 < work['created'] <= now):
                raise el.LineRefusal('line_evidence_sources')
            days.add(owner_today(service.store,work['created']))
        if len(days)<minimum_days:raise el.LineRefusal('line_evidence_one_day')
        return {'works':list(dict.fromkeys(work_ids)),'days':len(days)}

    def line_judgment_input(self, now, *, refs, exclude=(), lines_only=False):
        """Bounded lines/proposals/requests JSON and the whitelist of actually shown requests.

        ``lines_only`` is the daily plan's input: it includes eligibility for a resume offer, without
        raw owner requests or the look back's proposals.
        """
        from .current_context import owner_today
        service=self.service
        day=service.preparations.budget_day(now) if lines_only else None
        with service.store.db() as db:
            reads=db.execute('SELECT e.job_id,e.detail FROM tool_events e JOIN jobs j ON j.id=e.job_id '
                             'WHERE e.tool=? AND j.owner_typed=1',(el.READ_EVENT,)).fetchall()
        read_ids={}
        for read in reads:
            detail=json.loads(read['detail'] or '{}')
            line_id=(detail.get('evidence') or detail).get('line_id')
            if line_id and service.owner_typed_work(service.store.job(read['job_id'])):
                read_ids.setdefault(line_id,set()).add(read['job_id'])
        lines=[]
        for brief in service.lines.lines():
            provenance=service.lines.provenance(brief['line_id'])
            outcomes=self.line_outcomes(brief['line_id'],limit=None)
            use={'runs':len(outcomes),'reached_owner':sum(o['outcome']==el.OUTCOME_DELIVERED for o in outcomes),
                 'kept':sum(o['outcome']==el.OUTCOME_KEPT for o in outcomes),
                 'failed':sum(o['outcome']==el.OUTCOME_FAILED for o in outcomes),'read_in_answers':len(read_ids.get(brief['line_id'],())),
                 'last_report':next((owner_today(service.store,o['at']) for o in outcomes if o['outcome']==el.OUTCOME_DELIVERED),None)}
            lines.append({**{key:brief[key] for key in ('line_id','version','task','report_promise','rules','change')},
                          'state':'waiting' if self.waiting_line(brief) else brief['state'],
                          'stood_by':provenance.get('by','owner'),'stood_on':owner_today(service.store,service.lines.first_saved(brief['line_id'])),
                          'use':use,'stopped_on':owner_today(service.store,brief['saved']) if brief['state']==el.STATE_STOPPED else None})
            if lines_only:
                lines[-1].update(el.open_matters_for_day(brief,day),
                                 can_offer_resume=bool(service.preparations.line_resume_target(brief['line_id'])))
                day_rules=service.lines.day_rules(brief['line_id'],day)
                if day_rules:lines[-1]['today_rules']=[rule['text'] for rule in day_rules]
        if lines_only:
            block={'lines':lines}
            while len(json.dumps(block,ensure_ascii=False))>om.LINE_INPUT_CHARS//2 and lines:lines.pop()
            return json.dumps(block,ensure_ascii=False),{}
        with service.store.db() as db:
            rows=db.execute('SELECT * FROM preparations WHERE created_at>? AND created_at<=? '
                            'AND state IN (?,?,?) ORDER BY created_at DESC',
                            (now-om.LINE_EVIDENCE_DAYS*86400,now,prep.STATE_PROPOSED,prep.STATE_EXPIRED,prep.STATE_CANCELLED)).fetchall()
        proposals=[{'id':row['id'],'title':prep.owner_title(dict(row)),
                    'state':{prep.STATE_PROPOSED:'waiting',prep.STATE_EXPIRED:'expired',prep.STATE_CANCELLED:'declined'}[row['state']],
                    'date':owner_today(service.store,row['created_at']),'origin':row['origin']}
                   for row in rows if (row['accepted_by'] in prep.SELF_SET or row['origin']==prep.ORIGIN_DREAM)
                   and row['origin']!=prep.ORIGIN_LINE_PIECE]
        block={'lines':lines,'proposals':proposals,'requests':[]}
        # Keep complete entries only. Truncated owner words never gain refs outside this block.
        while len(json.dumps(block,ensure_ascii=False))>om.LINE_INPUT_CHARS//2 and (proposals or lines):
            (proposals if proposals else lines).pop()
        mapping={}
        works=service.owner_model.dream_works(now-om.LINE_EVIDENCE_DAYS*86400,now,limit=None)
        for work in reversed(works):
            if work['id'] in exclude:continue
            try:self.line_evidence([work['id']],now,minimum_days=1)
            except el.LineRefusal:continue
            words=service.scrub_work_text(work['id'],work['message'])
            if not words.strip():continue
            ref=f'r{len(mapping)+1}' if refs else work['id']
            entry={'ref':ref,'date':owner_today(service.store,work['created']),'words':el.excerpt(words,200)}
            block['requests'].append(entry)
            if len(json.dumps(block,ensure_ascii=False))>om.LINE_INPUT_CHARS:
                block['requests'].pop()
                break
            mapping[ref]=work['id']
        return json.dumps(block,ensure_ascii=False),mapping

    def waiting_line(self, brief):
        return (brief['state']==el.STATE_ACTIVE and self.service.lines.provenance(brief['line_id']).get('by')=='look-back'
                and not self.line_announced(brief['line_id']))

    def stand_line(self, anchor_id, item, judgments, *, used_calls=0, shown_proposals=()):
        """Apply the look back's stand in refusal order; semantic identity belongs to its AI."""
        service=self.service
        now=service.preparations.clock()
        anchor=service.store.job(anchor_id)
        if not anchor or not service.owner_typed_work(anchor):raise el.LineRefusal('unattended_run')
        evidence=self.line_evidence(item['sources'],now)
        task=' '.join(service._redact_known_secrets(item['task']).split())
        key='look-back:'+anchor_id+':'+source_digest(task)
        briefs=service.lines.lines()
        for brief in briefs:
            if service.lines.provenance(brief['line_id']).get('stand_key')==key:return brief,0
        if sum(self.waiting_line(brief) for brief in briefs)>=om.LINE_WAITING_MAX:raise el.LineRefusal('line_waiting_max')
        stopped=[brief for brief in briefs if brief['state']==el.STATE_STOPPED and brief['change']!='withdrawn']
        goals=[brief['task'] for brief in stopped]
        calls=0
        if task in goals:raise el.LineRefusal('line_stopped_before')
        if goals:
            if service.owner_model.allowance(service.owner_model.clock())[0]<=used_calls:raise el.LineRefusal('line_stopped_before')
            calls+=1
            if judgments.declined_preparation_goal(task,goals,work_id=anchor_id).outcome!=JUDGMENT_NO:
                exc=el.LineRefusal('line_stopped_before');exc.calls=calls;raise exc
        for brief in briefs:
            provenance=service.lines.provenance(brief['line_id'])
            if (brief['state']==el.STATE_STOPPED or provenance.get('by')=='look-back') and set(evidence['works']) & set(provenance.get('evidence',{}).get('works',[])):
                exc=el.LineRefusal('line_evidence_held');exc.calls=calls;raise exc
        if any(brief['task']==task and brief['state']==el.STATE_ACTIVE for brief in briefs):
            exc=el.LineRefusal('line_active');exc.calls=calls;raise exc
        first=item.get('first')
        try:
            if not isinstance(first,list) or len(first)!=1 or not isinstance(first[0],dict):raise prep.PreparationRefusal('invalid_kind')
            args=first[0]
            fields=service.preparation_fields(args,now)
            if (fields['kind']!=prep.KIND_PREPARE or not fields['recurrence'] or fields['window']
                    or args.get('delivery') not in ('send',prep.DELIVERY_WHEN_NEEDED)):
                raise prep.PreparationRefusal('invalid_recurrence')
            if service.preparations.has_active_goal(fields['goal']):raise el.LineRefusal('line_active')
            declined=service.preparations.declined_goals(now)
            if declined and fields['goal'] not in declined:
                if service.owner_model.allowance(service.owner_model.clock())[0]<=calls+used_calls:raise el.LineRefusal(om.STOPPED_CAP)
                calls+=1
            if self.declined_before(anchor_id,fields['goal'],now,judge=judgments):raise el.LineRefusal('declined_before')
        except (prep.PreparationRefusal,el.LineRefusal) as exc:
            exc.calls=calls;raise
        brief={'task':task,'report_promise':service._redact_known_secrets(item['report_promise']),
               'open_matters':service._redact_known_secrets(item['open_matters']),
               'rules':[{'text':service._redact_known_secrets(text),'from':evidence['works'][0],'at':now,'basis':'inferred'}
                        for text in item['rules']]}
        stats={'change':'stood','by':'look-back','stand_key':key,
               'evidence':{**evidence,'supporting':list(dict.fromkeys(ref for ref in item['supporting'] if ref in shown_proposals))},'first':{**fields,'delivery':args['delivery']}}
        try:return service.lines.stand(anchor_id,brief,stats),calls
        except el.LineRefusal as exc:
            exc.calls=calls;raise

    def amend_stood_line(self, anchor_id, item):
        service=self.service
        anchor=service.store.job(anchor_id)
        if not anchor or not service.owner_typed_work(anchor):raise el.LineRefusal('unattended_run')
        line_id=item['line']
        current=service.lines.current(line_id)
        if current is None:raise el.LineRefusal('line_not_found')
        if current['state']!=el.STATE_ACTIVE:raise el.LineRefusal('line_stopped')
        if service.lines.provenance(line_id).get('by')!='look-back' or self.line_touches_money(line_id):
            raise el.LineRefusal('line_change_needs_owner')
        now=service.preparations.clock()
        evidence=self.line_evidence(item['sources'],now,minimum_days=1)
        def update(brief):
            drops=set(item['drop_rules'])
            if any(pos<1 or pos>len(brief['rules']) or brief['rules'][pos-1].get('basis')!='inferred' for pos in drops):
                raise el.LineRefusal('line_owner_rule')
            changes={key:service._redact_known_secrets(item[key]) for key in ('task','report_promise','open_matters') if item[key]}
            if service.lines.owner_written(line_id) and any(brief[key]!=value for key,value in changes.items()):
                raise el.LineRefusal('line_change_needs_owner')
            if 'open_matters' in changes and changes['open_matters']!=brief['open_matters']:
                changes['open_matters_run_day']=None
            rules=[rule for pos,rule in enumerate(brief['rules'],1) if pos not in drops]
            rules.extend({'text':service._redact_known_secrets(text),'from':evidence['works'][0],'at':now,'basis':'inferred'}
                         for text in item['rules'])
            return {**brief,**changes,'rules':rules}
        _before,after=service.lines.write(line_id,anchor_id,item['expected_version'],'amended',update)
        return after

    def apply_line_actions(self, anchor_id, items, judgments, *, shown_proposals=()):
        """Only the look back's owner-typed anchor may produce these inferred writes."""
        service=self.service
        anchor=service.store.job(anchor_id)
        if not anchor or not service.owner_typed_work(anchor):return [{'reason':'unattended_run'} for _ in items],0
        outcomes,calls=[],0
        for item in items:
            if service.owner_model.allowance(service.owner_model.clock())[1]==om.STOPPED_PAUSED:
                outcomes.append({'reason':om.STOPPED_PAUSED});continue
            try:
                if item['action']=='stand':
                    brief,used=self.stand_line(anchor_id,item,judgments,used_calls=calls,shown_proposals=shown_proposals);calls+=used
                else:brief=self.amend_stood_line(anchor_id,item)
                outcomes.append({'line_id':brief['line_id'],'version':brief['version']})
            except (el.LineRefusal,prep.PreparationRefusal) as exc:
                calls+=getattr(exc,'calls',0)
                outcomes.append({'reason':exc.code})
        return outcomes,calls

    def line_announced(self, line_id):
        """A sent/web receipt or the owner's recorded restart; never an unattended inference."""
        with self.service.store.db() as db:
            return bool(db.execute("SELECT 1 FROM telegram_notifications WHERE kind LIKE ? AND state='sent' LIMIT 1",
                                   (el.NOTICE_OPENED+line_id+':%',)).fetchone()
                        or db.execute('SELECT 1 FROM jobs WHERE request_key=?',('line-announce:'+line_id+':1',)).fetchone()
                        or db.execute("SELECT 1 FROM procedure_versions WHERE slot=? AND state IN ('current','kept') "
                                      "AND work_id IS NOT NULL AND json_extract(stats_json,'$.change')='restarted' LIMIT 1",
                                      (el.slot(line_id),)).fetchone()
                        or db.execute("SELECT 1 FROM tool_events WHERE tool='line_restarted' AND status='succeeded' "
                                      "AND json_extract(detail,'$.line_id')=? LIMIT 1",(line_id,)).fetchone())

    def line_preparation_announced(self, row):
        """Only the initial work/account pair is covered by the line announcement.

        Later dream suggestions linked to the same line get their own per-row notice (#717).
        Identity comes from the saved first specification, independent of later brief versions.
        """
        line_id=row.get('line_id')
        if not line_id or row.get('accepted_by')!=prep.ACCEPTED_DREAM:return False
        stats=self.service.lines.provenance(line_id)
        if stats.get('by')!='look-back' or not self.line_announced(line_id):return False
        return (row.get('origin')==prep.ORIGIN_LINE_ACCOUNT
                or row.get('origin')==prep.ORIGIN_DREAM
                and row.get('created_from')==stats.get('stand_key','').split(':')[1]
                and row.get('goal_text')==stats.get('first',{}).get('goal'))

    def announce_stood_line(self, now):
        from .current_context import owner_today
        service=self.service
        day=owner_today(service.store,now)
        if service._owner_local_hour(now) not in prep.SUGGESTION_OFFER_HOURS:return
        anchor=self.owner_last_work()
        if not anchor:return
        waiting=sorted((brief for brief in service.lines.lines() if self.waiting_line(brief)),
                       key=lambda brief:service.lines.first_saved(brief['line_id']))
        for brief in waiting:
            line_id=brief['line_id']
            with service.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                service.store.require_read_checkpoint_writer(db)
                events=db.execute("SELECT detail FROM tool_events WHERE tool='line_announced'").fetchall()
                if any(json.loads(row['detail']).get('day')==day for row in events):return
                notices=db.execute("SELECT n.state,n.sent_at FROM telegram_notifications n "
                                   "JOIN procedure_versions v ON n.kind LIKE 'line_opened:'||substr(v.slot,6)||':%' "
                                   "WHERE v.version=1 AND v.slot LIKE 'line:%' "
                                   "AND json_extract(v.stats_json,'$.by')='look-back'").fetchall()
                if any(row['state'] in ('queued','sending','unknown') for row in notices):return
                if any(row['sent_at'] is not None
                       and owner_today(service.store,row['sent_at'])==day for row in notices):return
                attempt=1+sum(json.loads(row['detail']).get('line_id')==line_id for row in events)
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (anchor['id'],'line_announced','succeeded',json.dumps({'line_id':line_id,'version':brief['version'],
                            'day':day,'via':anchor['channel']}),now))
            kind=f'{el.NOTICE_OPENED}{line_id}:{brief["version"]}:{attempt}'
            service.queue_notification(anchor,kind,fingerprint=f'{line_id}:{brief["version"]}')
            if anchor['channel']==prep.CHANNEL_WEB and not service.store.notification_of(anchor['id'],kind):
                # Web-only conversation: a durable assistant message is the announcement receipt.
                text=self.line_notice_text({'kind':kind,'fingerprint':f'{line_id}:{brief["version"]}'})
                if not text:return
                with service.store.db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    service.store.require_read_checkpoint_writer(db)
                    key='line-announce:'+line_id+':1'
                    if db.execute('SELECT 1 FROM jobs WHERE request_key=?',(key,)).fetchone():return
                    work_id=uuid.uuid4().hex
                    db.execute('INSERT INTO jobs(id,request_key,message,channel,status,response,delivery,provider,model,created) '
                               "VALUES (?,?,?,'web','succeeded',?,'none','builtin','line-announce',?)",(work_id,key,'',text,now))
                    db.execute("INSERT INTO messages(job_id,role,content,channel,created) VALUES (?,'assistant',?,'web',?)",
                               (work_id,text,now))
            return

    def start_announced_lines(self, now, *, line_id=None):
        service=self.service
        for brief in service.lines.lines():
            if line_id is not None and brief['line_id']!=line_id:continue
            try:
                stats=service.lines.provenance(brief['line_id'])
                if stats.get('by')!='look-back' or brief['state']!=el.STATE_ACTIVE or not self.line_announced(brief['line_id']):continue
                # The opening anchor is stable even after later amendments.
                anchor=service.store.job(stats['stand_key'].split(':')[1])
                if not anchor:continue
                first=stats['first']
                with service.store.db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    service.store.require_read_checkpoint_writer(db)
                    restart=self.line_start_restart(brief['line_id'],db)
                    rows=self.line_rows(brief['line_id'],db)
                    work=[row for row in rows if row.get('origin')!=prep.ORIGIN_LINE_ACCOUNT]
                    if not self.line_row_started(brief['line_id'],'work',restart,db):
                        if not work:
                            due=first['due_at']
                            if due<=now:due=prep.next_due(due,first['timezone'],first['recurrence'],now)
                            if due is None:continue
                            row=service.preparations.create(kind=first['kind'],goal=first['goal'],due_at=due,timezone=first['timezone'],
                                                           recurrence=first['recurrence'],channel=prep.CHANNEL_WEB,
                                                           bundle_channel=service.preparation_channel(anchor,first['kind'],first['delivery']),
                                                           created_from=anchor['id'],state=prep.STATE_SCHEDULED,accepted_by=prep.ACCEPTED_DREAM,
                                                           delivery_mode=first['delivery_mode'],title=first['title'],offer=first['offer'],
                                                           origin=prep.ORIGIN_DREAM,line_id=brief['line_id'],
                                                           db=db)
                            work=[row]
                        self.record_line_row_started(anchor['id'],brief['line_id'],'work',restart,db)
                # A cancelled work/account row is an owner decision, not a missing row to repair.
                # If creating the account failed, an active first row may retry that creation only.
                if any(row['state'] in prep.ACTIVE_STATES for row in work):
                    self.ensure_line_account(anchor,brief,accepted_by=prep.ACCEPTED_DREAM,channel=prep.CHANNEL_WEB,
                                             bundle_channel=service.preparation_channel(anchor,prep.KIND_PREPARE,'send'))
            except (prep.PreparationRefusal,el.LineRefusal) as exc:
                LOG.warning('line rows not started id=%s code=%s',brief['line_id'],exc.code)

    @staticmethod
    def line_start_restart(line_id, db):
        """Each explicit owner restart permits another start, even for an unchanged brief."""
        return db.execute("SELECT COALESCE(MAX(id),0) FROM tool_events WHERE tool='line_restarted' "
                          "AND status='succeeded' AND json_extract(detail,'$.line_id')=?",(line_id,)).fetchone()[0]

    @staticmethod
    def line_row_started(line_id, role, restart, db):
        return db.execute("SELECT 1 FROM tool_events WHERE tool='line_row_started' AND status='succeeded' "
                          "AND json_extract(detail,'$.line_id')=? AND json_extract(detail,'$.role')=? "
                          "AND json_extract(detail,'$.restart')=? LIMIT 1",(line_id,role,restart)).fetchone() is not None

    def record_line_row_started(self, work_id, line_id, role, restart, db):
        # Commit with creation: a failed creation retries, but deleting a created row stays deleted.
        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (work_id,'line_row_started','succeeded',json.dumps({'line_id':line_id,'role':role,'restart':restart}),
                    self.service.preparations.clock()))

    def withdraw_unannounced(self, now):
        for brief in self.service.lines.lines():
            try:
                if self.waiting_line(brief) and now-self.service.lines.first_saved(brief['line_id'])>=prep.SUGGESTION_EXPIRY_SECONDS:
                    self.service.lines.write(brief['line_id'],None,brief['version'],'withdrawn',
                                             lambda item:{**item,'state':el.STATE_STOPPED})
            except el.LineRefusal as exc:
                LOG.warning('line not withdrawn id=%s code=%s',brief['line_id'],exc.code)

    def line_tick(self, now):
        for step in ('withdraw_unannounced','announce_stood_line','start_announced_lines',
                     'hold_line_rows','reconcile_line_bundles','flush_line_bundles'):
            try:getattr(self,step)(now)
            except (prep.PreparationRefusal,el.LineRefusal) as exc:
                LOG.warning('line tick step not applied step=%s code=%s',step,exc.code)
            except Exception as exc:
                # Upkeep failure must never skip holding or flushing already-held reports.
                LOG.warning('line tick step unavailable step=%s kind=%s',step,type(exc).__name__)

    def bundle_report_times(self, row, db):
        """Read-only display metadata using the same eligibility and frozen daily times as flushing."""
        if not self.held_row(row,db):return None
        # As with preparation budget days, an unset owner zone uses machine-local time.
        tz=prep.zone(self.home_zone())
        day=datetime.fromtimestamp(self.service.preparations.clock(),tz).date().isoformat()
        bundle=db.execute("SELECT e.detail FROM jobs j JOIN tool_events e ON e.job_id=j.id "
                          "WHERE e.tool='line_bundle' AND j.request_key LIKE ? ORDER BY j.created LIMIT 1",
                          ('line-bundle:'+day+':%',)).fetchone()
        return json.loads(bundle['detail'])['report_times'] if bundle else self.service.owner_model.settings(db)['report_times']


    def held_row(self, row, db=None):
        """Only unattended read/report rows of a look-back line spend the bundle budget.

        An event retains the send intent after routing the row to web. Owner-Work acceptance
        is deliberately excluded even though it is SELF_SET for payment purposes.
        """
        if (not row.get('line_id') or row.get('kind') != prep.KIND_PREPARE
                or row.get('accepted_by') not in (prep.ACCEPTED_DREAM, prep.ACCEPTED_DAY_PLAN)
                or row.get('recurrence') == prep.RECURRENCE_WINDOW):return False
        if self.service.lines.provenance(row['line_id']).get('by') != 'look-back':return False
        if row['channel'] != prep.CHANNEL_WEB or row.get('delivery_mode') == prep.DELIVERY_WHEN_NEEDED:return True
        if db is None:
            with self.service.store.db() as db:return self.held_row(row, db)
        return db.execute("SELECT 1 FROM tool_events WHERE tool='line_held' "
                          "AND json_extract(detail,'$.preparation_id')=?", (row['id'],)).fetchone() is not None

    def hold_line_rows(self, now):
        """Route held rows before the existing start/settle loop, without changing its slot logic."""
        with self.service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.service.store.require_read_checkpoint_writer(db)
            rows=[dict(r) for r in db.execute('SELECT * FROM preparations WHERE line_id IS NOT NULL')]
            for row in rows:
                if not self.held_row(row, db):
                    if row['accepted_by'] in (*prep.OWNER_ACCEPTED,prep.ACCEPTED_OWNER_WORK,prep.ACCEPTED_LINE_INHERIT) and row['channel']==prep.CHANNEL_WEB:
                        held=db.execute("SELECT detail FROM tool_events WHERE tool='line_held' "
                                        "AND json_extract(detail,'$.preparation_id')=? ORDER BY id LIMIT 1",(row['id'],)).fetchone()
                        if held:
                            channel=json.loads(held['detail'])['channel']
                            db.execute('UPDATE preparations SET channel=? WHERE id=?',(channel,row['id']))
                    continue
                if not db.execute("SELECT 1 FROM tool_events WHERE tool='line_held' "
                                  "AND json_extract(detail,'$.preparation_id')=?", (row['id'],)).fetchone():
                    db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                               (row['created_from'],'line_held','succeeded',json.dumps({'preparation_id':row['id'],'channel':row['channel']}),now))
                db.execute('UPDATE preparations SET channel=? WHERE id=?', (prep.CHANNEL_WEB,row['id']))

    def record_held_pairing(self, row, work_id, destination, phase, now):
        """Retain the original delivery identity in existing L2 holding Evidence.

        Start/settle remain lane S's transactions. If interrupted before this
        receipt commits, a missing identity keeps the part local, never rebound.
        """
        with self.service.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (work_id,'line_held','succeeded',json.dumps({'preparation_id':row['id'],
                        'bundle_to':destination,'phase':phase}),now))

    def owner_requested_held_run(self, job, db=None):
        """Run-now delivery belongs to the request, including its input continuations.

        Keep the local fallback out of bundles too: pairing later must neither
        readdress nor cancel an owner-requested answer that already stayed local.
        """
        if db is None:
            with self.service.store.db() as db:return self.owner_requested_held_run(job,db)
        try:origin=WorkLedger.request_chain(db,job['id'])[-1]
        except ValueError:return False
        return db.execute("SELECT 1 FROM tool_events WHERE job_id=? AND tool='line_held' "
                          "AND json_extract(detail,'$.phase')='owner_requested' LIMIT 1",(origin['id'],)).fetchone() is not None

    def line_bundle_parts(self, db, slot):
        """Re-read settled parts under the flush transaction; no latest-run pointer can lose a burst."""
        from . import work_mode
        from .direct_message_surface import DirectMessageSurface
        from .telegram_surface import TelegramSurface
        service=self.service
        parts=[]
        rows=[dict(r) for r in db.execute(
            "SELECT j.*, e.detail AS settlement, e.created AS settled_at FROM tool_events e JOIN jobs j ON j.id=e.job_id "
            "WHERE e.tool='preparation' AND json_type(e.detail,'$.outcome') IS NOT NULL "
            "AND j.delivery='none' "
            "AND EXISTS(SELECT 1 FROM tool_events h WHERE h.tool='line_held' "
            "AND json_extract(h.detail,'$.preparation_id')=json_extract(e.detail,'$.preparation_id') AND h.created<=e.created) "
            "AND NOT EXISTS(SELECT 1 FROM telegram_notifications n WHERE n.job_id=j.id AND n.kind=?) "
            # Consumption survives suppression: removed parts must never be bundled again.
            "AND NOT EXISTS(SELECT 1 FROM tool_events b WHERE b.job_id=j.id AND b.tool='line_bundled') "
            "AND NOT EXISTS(SELECT 1 FROM messages m JOIN forgotten_messages f ON f.message_id=m.id WHERE m.job_id=j.id) "
            "ORDER BY j.created,j.id",(prep.NOTIFY_KIND,))]
        seen=set()
        for job in rows:
            settlement=json.loads(job['settlement'])
            first_failure=(settlement.get('decision')==prep.DECISION_NOTIFY
                           and settlement.get('reason')==prep.REASON_RUN_FAILED_TOLD)
            if job['id'] in seen:continue
            if not first_failure and (not ws.has_delivered_result(job['status']) or not str(job['response'] or '').strip()):continue
            preparation_id=prep.preparation_of(job['request_key'])
            row=service.preparations.get(preparation_id)
            if not row:
                # Deleting a schedule retains its past Works/Evidence; it is not forgetting
                # the line or the finished answer. The first brief read is the run's
                # own line input; later tool calls may read unrelated lines too.
                read=db.execute("SELECT COALESCE(json_extract(detail,'$.evidence.line_id'),json_extract(detail,'$.line_id')) AS line_id "
                                "FROM tool_events WHERE job_id=? AND tool=? ORDER BY id LIMIT 1",(job['id'],el.READ_EVENT)).fetchone()
                if not read:continue
                row={'line_id':read['line_id'],'timezone':self.home_zone()}
            # L1 runs may already be in flight when the row is held. A report already handed
            # to notification delivery is excluded above, whatever that delivery's state.
            # An answered input keeps the same slot, with a new Work. Its original
            # start/pairing still owns bundle eligibility and the work-mode interval.
            try:origin = WorkLedger.request_chain(db, job['id'])[-1]
            except ValueError:continue
            if self.owner_requested_held_run(origin,db):continue
            started=db.execute("SELECT detail,created FROM tool_events WHERE job_id=? AND tool='preparation' "
                               "AND json_type(detail,'$.slot') IS NOT NULL ORDER BY id LIMIT 1",(origin['id'],)).fetchone()
            if started is None:continue
            run=json.loads(started['detail'])
            # Eligibility belongs to the run, not the row's later owner acceptance/channel.
            if run.get('accepted_by') not in (prep.ACCEPTED_DREAM,prep.ACCEPTED_DAY_PLAN) or run.get('channel')!=prep.CHANNEL_WEB:continue
            due=datetime.fromisoformat(run['slot']).timestamp()
            # An empty slot is not a licence to send a later report immediately. Only its
            # due work, finished within the settle allowance, can spend this slot.
            if due>slot or job['settled_at']>slot+BUNDLE_SETTLE_SECONDS:continue
            brief=service.lines.readable(row['line_id'])
            if not brief or brief['state']!=el.STATE_ACTIVE:continue
            # A stop discards old held parts permanently, including after an explicit restart.
            if db.execute("SELECT 1 FROM procedure_versions WHERE slot=? AND json_extract(stats_json,'$.change')='stopped' "
                          "AND saved>=?", (el.slot(row['line_id']),started['created'])).fetchone():continue
            when_needed=run.get('delivery_mode')==prep.DELIVERY_WHEN_NEEDED
            restricted=False
            if when_needed:
                if settlement.get('decision')!=prep.DECISION_NOTIFY:continue
                # The ordinary notification is no longer bound after its
                # preparation was cancelled/deleted (watch_notification_text).
                restricted=not service.watch_notification_text({'job_id':job['id']})
            text=service.lines.bundle_part_text(job)
            if not text:continue
            held=db.execute("SELECT detail FROM tool_events WHERE tool='line_held' "
                            "AND json_extract(detail,'$.preparation_id')=? ORDER BY id LIMIT 1",(preparation_id,)).fetchone()
            destination=json.loads(held['detail'])['channel']
            surface=next((s for s in service.surfaces if s.name==destination),None)
            # Apply the destination's existing per-run egress check, using the
            # original Work start just as deliver_one/deliver_reply do. A new
            # bundle timestamp must never release work-mode history.
            since=origin['created']
            if when_needed:
                # Notification content dates from the earlier of Work creation
                # and queueing (settlement), including a clock moving backward.
                since=min(job['created'],job['settled_at'])
            if isinstance(surface,TelegramSurface):
                if when_needed:
                    since=surface._notification_since({'job_id':job['id'],'created':job['settled_at']})
                restricted=work_mode.was_on_since(service.store,since) or restricted
            elif isinstance(surface,DirectMessageSurface):
                restricted=not surface._allowed(surface.config(),since) or restricted
            pairing=surface.pairing() if surface is not None else None
            if pairing is not None:
                receipt=db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool='line_held' "
                                   "AND json_extract(detail,'$.phase')=? ORDER BY id LIMIT 1",
                                   (job['id'] if when_needed else origin['id'],'settled' if when_needed else 'started')).fetchone()
                bound=json.loads(receipt['detail']).get('bundle_to') if receipt else None
                # Older held runs have no pairing receipt; keep them locally.
                # Never substitute a later owner/generation for a run's own.
                restricted=bound!=[pairing.owner,surface.owner_generation(),surface.name] or restricted
            if restricted:
                # Match an unbundled refused reply: the answer stays in its
                # web transcript, outcome 'kept', delivery cancelled forever.
                # No bundle receipt may later turn it into 'delivered'.
                db.execute("UPDATE jobs SET delivery='cancelled' WHERE id=? AND delivery='none'",(job['id'],))
                continue
            seen.add(job['id'])
            parts.append({'job':job,'row':row,'brief':brief,'text':text,
                          'destination':destination})
        return parts

    def reconcile_line_bundles(self, now):
        """Advance watch notification state only after an unsuppressed bundle reaches the owner."""
        service=self.service
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            service.store.require_read_checkpoint_writer(db)
            bundles=db.execute("SELECT j.id FROM jobs j WHERE j.model='line-bundle' AND j.provider='builtin' "
                               "AND (j.delivery='sent' OR (j.channel='web' AND j.delivery='none' "
                               "AND EXISTS(SELECT 1 FROM messages m WHERE m.job_id=j.id AND m.role='assistant'))) "
                               "AND EXISTS(SELECT 1 FROM tool_events e WHERE e.job_id=j.id AND e.tool='line_bundle') "
                               "AND NOT EXISTS(SELECT 1 FROM tool_events e WHERE e.job_id=j.id AND e.tool='line_bundle_notified') "
                               "ORDER BY j.created,j.id").fetchall()
            for bundle in bundles:
                parts=db.execute("SELECT j.* FROM tool_events b JOIN jobs j ON j.id=b.job_id "
                                 "WHERE b.tool='line_bundled' AND json_extract(b.detail,'$.bundle_id')=? "
                                 "AND NOT EXISTS(SELECT 1 FROM tool_events s WHERE s.job_id=b.job_id "
                                 "AND s.tool='line_bundle_suppressed' AND json_extract(s.detail,'$.bundle_id')=? "
                                 "AND json_extract(s.detail,'$.line_id')=json_extract(b.detail,'$.line_id')) "
                                 "ORDER BY j.created,j.id",(bundle['id'],bundle['id'])).fetchall()
                for part in parts:
                    # As in notification delivery, compare the scrubbed answer,
                    # not its displayed projection, note or empty-failure body.
                    text=service.scrub_prepared_answer(dict(part))
                    service.preparations.record_notified(part['id'],prep.text_digest(text),text,now,db=db)
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (bundle['id'],'line_bundle_notified','succeeded',json.dumps({'parts':len(parts)}),now))

    def held_failure_told(self, row):
        """Settlement selects the first notice; the bundle's receipt says whether it was told."""
        with self.service.store.db() as db:
            held=db.execute("SELECT 1 FROM tool_events WHERE tool='line_held' "
                            "AND json_extract(detail,'$.preparation_id')=?",(row['id'],)).fetchone()
            if not held or db.execute("SELECT 1 FROM telegram_notifications WHERE job_id=? AND kind=?",
                                      (row['last_run_job_id'],prep.NOTIFY_KIND)).fetchone():return True
            return db.execute("SELECT 1 FROM tool_events b JOIN jobs j ON j.id=json_extract(b.detail,'$.bundle_id') "
                              "WHERE b.job_id=? AND b.tool='line_bundled' "
                              "AND (j.delivery='sent' OR (j.channel='web' AND j.delivery='none')) "
                              "AND NOT EXISTS(SELECT 1 FROM tool_events s WHERE s.job_id=b.job_id "
                              "AND s.tool='line_bundle_suppressed' AND json_extract(s.detail,'$.bundle_id')=j.id "
                              "AND json_extract(s.detail,'$.line_id')=json_extract(b.detail,'$.line_id'))",
                              (row['last_run_job_id'],)).fetchone() is not None

    def compose_line_bundle(self, parts):
        return self.service.lines.compose_line_bundle(parts)

    def flush_line_bundles(self, now):
        """Atomically hand each destination's local-slot bundle to existing builtin delivery."""
        service=self.service
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            service.store.require_read_checkpoint_writer(db)
            # Ordinary preparations pay no per-run scan for a budget they do not use.
            if not db.execute("SELECT 1 FROM tool_events WHERE tool='line_held' LIMIT 1").fetchone():return None
            tz=prep.zone(self.home_zone())
            local=datetime.fromtimestamp(now,tz)
            day=local.date().isoformat()
            bundles=[dict(r) for r in db.execute("SELECT j.channel,j.created,e.detail FROM jobs j JOIN tool_events e ON e.job_id=j.id "
                                                "WHERE e.tool='line_bundle' AND j.request_key LIKE ? ORDER BY j.created",('line-bundle:'+day+':%',))]
            # Freeze today's schedule once it has spent a slot. Edits take effect tomorrow;
            # replacing times must not replenish a day's already-used attention budget.
            times=json.loads(bundles[0]['detail'])['report_times'] if bundles else service.owner_model.settings(db)['report_times']
            due=[t for t in times if t<=local.strftime('%H:%M')]
            if not due:return None
            at=due[-1]
            # The cap is per destination, including old bundles with unsuffixed keys.
            # Never backfill an earlier slot after this destination consumed the latest.
            used={b['channel'].split(':',1)[0] for b in bundles if json.loads(b['detail'])['slot']==at}
            slot=local.replace(hour=int(at[:2]),minute=int(at[3:]),second=0,microsecond=0).timestamp()
            if now<slot+BUNDLE_SETTLE_SECONDS:
                running=[dict(r) for r in db.execute('SELECT * FROM preparations WHERE state=? AND due_at<=?',(prep.STATE_RUNNING,slot))]
                if any(self.held_row(r,db) for r in running):return None
            # #1530: after a read that bundled nothing, the same inputs give the same answer. Skip the
            # full parts read until a new event/Work/line revision, pairing, slot, day or schedule appears.
            mark=self.bundle_idle_mark(db,day,at,times)
            if getattr(self,'_bundle_idle',None)==mark:return None
            parts=self.line_bundle_parts(db,slot)
            if not parts:
                self._bundle_idle=mark
                return None
            destinations={}
            for part in parts:
                surface=next((s for s in service.surfaces if s.name==part['destination']),None)
                pairing=surface.pairing() if surface is not None else None
                # Same fallback as an unbundled preparation: keep it in the web
                # conversation when its recorded send surface is no longer paired.
                channel=pairing.channel if pairing else prep.CHANNEL_WEB
                chat=pairing.owner if pairing else None
                destination=channel.split(':',1)[0]
                destinations.setdefault(destination,{'channel':channel,'chat':chat,'parts':[]})['parts'].append(part)
            created=[]
            for destination,group in destinations.items():
                if destination in used:continue
                key='line-bundle:'+day+':'+at.replace(':','')+':'+destination
                text=self.compose_line_bundle(group['parts'])
                work_id=uuid.uuid4().hex
                channel,chat=group['channel'],group['chat']
                db.execute('INSERT INTO jobs(id,request_key,message,channel,chat_id,status,response,delivery,provider,model,created) '
                           "VALUES (?,?,?,?,?,'succeeded',?,?,'builtin','line-bundle',?)",
                           (work_id,key,'',channel,chat,text,'pending' if chat is not None else 'none',now))
                db.execute("INSERT INTO messages(job_id,role,content,channel,created) VALUES (?,'assistant',?,?,?)",(work_id,text,channel,now))
                for part in group['parts']:
                    db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                               (part['job']['id'],'line_bundled','succeeded',json.dumps({'bundle_id':work_id,'line_id':part['brief']['line_id']}),now))
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (work_id,'line_bundle','succeeded',json.dumps({'day':day,'slot':at,'report_times':times,'parts':len(group['parts'])}),now))
                created.append(work_id)
            if not created:self._bundle_idle=mark
            return created[0] if created else None

    def bundle_idle_mark(self, db, day, at, times):
        """Everything the parts read depends on, cheaply: a changed value forces a fresh read.

        Parts depend on tool_events (settlement, line_held, line_bundled, pairing receipts), jobs
        (status, response, delivery), line revisions/stops (procedure_versions) and the surfaces'
        current pairing/config. Notification and forget rows only remove parts, never add them.
        """
        def top(table):return db.execute('SELECT MAX(rowid) FROM '+table).fetchone()[0]
        surfaces=[]
        for surface in self.service.surfaces:
            pairing=surface.pairing()
            config=surface.config() if hasattr(surface,'config') else None
            surfaces.append((surface.name,repr(pairing),repr(surface.owner_generation()) if pairing else None,repr(config)))
        return (day,at,json.dumps(times),top('tool_events'),top('jobs'),top('procedure_versions'),
                db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0],tuple(surfaces))

    # -- #798: entrusted lines ---------------------------------------------------------------------

    def line_rows(self, line_id, db=None):
        """Every preparation row of one line, newest first."""
        if db is None:
            with self.service.store.db() as db:
                return self.line_rows(line_id, db)
        return [dict(row) for row in db.execute(
            'SELECT p.*, j.status AS last_status, j.delivery AS last_delivery FROM preparations p '
            'LEFT JOIN jobs j ON j.id=p.last_run_job_id WHERE p.line_id=? ORDER BY p.created_at DESC', (line_id,))]

    def line_has_pending_work(self, line_id, exclude=None):
        """Whether a work row is scheduled, apart from the periodic account and the given row."""
        with self.service.store.db() as db:
            return prep.Preparations.line_has_pending_work(db,line_id,exclude)

    def line_schedule_note(self, brief, row):
        """The line's scheduling outlook after this row's current or first run."""
        if not brief or brief['state']!=el.STATE_ACTIVE or row.get('origin')==prep.ORIGIN_LINE_ACCOUNT:
            return ''
        if self.line_has_pending_work(brief['line_id'],exclude=row['id']):
            return ''
        now=max(self.service.preparations.clock(),row['due_at'])
        count=row['run_count']+(row['state']==prep.STATE_SCHEDULED)
        if row.get('run_return_state'):
            following=row['run_return_state']==prep.STATE_SCHEDULED
        elif row['recurrence']==prep.RECURRENCE_WINDOW:
            current={**row,'run_count':count}
            following=prep.next_window_slot(current,now) is not None or bool(prep.next_day_window(current,now))
        else:
            following=prep.next_due(row['due_at'],row['timezone'],row['recurrence'],now,row.get('rule_start'),count) is not None
        return '' if following else msg('lines.no_following_run')

    def line_outcomes(self, line_id, *, exclude=None, limit=el.OUTCOMES_SHOWN):
        """The line's earlier runs, newest first: each with what came of it and whether it reached the owner.

        Read from the runs of every row of the line (a replacement and a restart included), so a
        run sees what happened before under an earlier schedule.  A run whose request the owner
        forgot is left out; texts pass the stored-secret redaction (#818: saved values stay).
        """
        service=self.service
        with service.store.db() as db:
            ids=[row['id'] for row in db.execute('SELECT id FROM preparations WHERE line_id=?',(line_id,))]
            if not ids:return []
            # #938: a line done in pieces has a row per piece (``line_works_sql``).
            keys=prep.line_works_sql('j.request_key')
            jobs=[dict(row) for row in db.execute(
                f"SELECT {REACHED_COLUMNS} FROM jobs j WHERE ({keys}) AND j.id IS NOT ? ORDER BY j.created DESC,j.id DESC LIMIT ?",
                (prep.NOTIFY_KIND,line_id,exclude,limit*4 if limit is not None else -1))]
        out=[]
        for job in jobs:
            if prep.preparation_of(job.get('request_key')) not in ids or service.store.work_request_forgotten(job['id']):
                continue
            # Reached the owner: its own reply was sent, or its watch notification was.
            label=el.outcome_label(job.get('status'),job.get('delivery')=='sent' or bool(job.get('notified')) or bool(job.get('bundled')))
            if label is None:continue
            text=(job.get('response') if label in (el.OUTCOME_DELIVERED,el.OUTCOME_KEPT)
                  else job.get('owner_cause') or job.get('error') or '')
            out.append({'work_id':job['id'],'at':job['created'],'outcome':label,
                        'preparation_id':prep.preparation_of(job.get('request_key')),
                        'text':el.excerpt(service.scrub_work_text(job['id'],text))})
            if limit is not None and len(out)>=limit:break
        return out

    def line_entry(self, brief):
        """One line as the list answer shows it: name, promise, last delivered report, next run or blocker."""
        service=self.service
        rows=self.line_rows(brief['line_id'])
        home_zone=service.home_zone()
        zone=home_zone or (rows[0]['timezone'] if rows else None)
        delivered=[item for item in self.line_outcomes(brief['line_id'],limit=el.OUTCOMES_SHOWN)
                   if item['outcome']==el.OUTCOME_DELIVERED]
        entry={'line_id':brief['line_id'],'version':brief['version'],'state':brief['state'],
               'title':el.line_name(brief),'task':brief['task'],
               'report_promise':brief['report_promise'],
               'last_report':prep.local_text(delivered[0]['at'],zone) if delivered else None}
        day=service.preparations.budget_day(service.preparations.clock())
        for row in rows:
            if not row.get('check_spec'):continue
            spec=json.loads(row['check_spec'])
            status=json.loads(row['check_status'] or '{}')
            today=checks.daily_status(status,day)
            try:
                title=service._redact_known_secrets(prep.owner_title(row))
            except CredentialError:
                title='[redacted]'
            entry.setdefault('checks',[]).append({'title':title,'every_seconds':spec['every_seconds'],
                'last_result':status.get('last_result'),'runs':today.get('runs',0),'wakes':today.get('wakes',0),
                'daily_wakes':checks.DAILY_WAKES})
        if self.waiting_line(brief):entry['state']='waiting';return entry
        if brief['state']!=el.STATE_ACTIVE:return entry
        active=[row for row in rows if row['state'] in prep.ACTIVE_STATES]
        work=[row for row in active if row['state']==prep.STATE_SCHEDULED and row.get('origin')!=prep.ORIGIN_LINE_ACCOUNT]
        if not work:entry['nothing_scheduled']=True
        blocked=next((row for row in active if row['state']==prep.STATE_RUNNING
                      and row.get('last_status') in ws.WAITING_PREREQUISITE),None)
        if blocked:
            entry['blocked']=msg('lines.blocked_'+('connection' if blocked['last_status'] in ws.WAITING_CONNECTION_DRIVE
                                                   else 'owner_input'))
            return entry
        if any(row['state']==prep.STATE_RUNNING for row in active):
            entry['next']=msg('lines.running')
            return entry
        # The line's own work first; its periodic account is the fallback.
        account=[row for row in active if row['state']==prep.STATE_SCHEDULED and row.get('origin')==prep.ORIGIN_LINE_ACCOUNT]
        # #1636: a quiet row checking less often is next at its next real check.
        clock=service.preparations.clock()
        with service.store.db() as db:rests={row['id']:prep.rest_next_check(row,clock,db) for row in [*work,*account]}
        upcoming=lambda row:rests[row['id']] or prep.backoff_next_check(row,clock)
        following=min(work or account,key=lambda row:upcoming(row) or row['due_at'],default=None)
        if following:
            next_check=upcoming(following)
            entry['next']=prep.local_text(next_check or following['due_at'],following['timezone'],home_zone)
            if rests[following['id']] is not None:entry['resting']=True
            elif next_check is not None:entry['backed_off']=True
            if not work:entry['next_is_account']=True
        elif any(row['state']==prep.STATE_PAUSED for row in active):
            entry['blocked']=msg('settings_orchestrator.paused')
        else:
            entry['blocked']=msg('lines.blocked_unscheduled')
        return entry

    def lines_listing(self):
        """``entrusted_line`` list: one entry per active line, then the stopped ones marked; text the AI may quote."""
        entries=[self.line_entry(brief) for brief in self.service.lines.lines()]
        if not entries:return {'lines':[],'text':msg('lines.list_none')}
        return {'lines':entries,'text':'\n'.join(el.entry_text(entry) for entry in entries)}

    def line_read(self, line_id):
        """``entrusted_line`` read: one line's brief and latest outcomes, for a related answer."""
        brief=self.service.lines.current(line_id) if isinstance(line_id,str) and line_id else None
        if brief is None:raise el.LineRefusal('line_not_found')
        service=self.service
        day=service.preparations.budget_day(service.preparations.clock())
        day_rules=[rule['text'] for rule in service.lines.day_rules(line_id,day)]
        outcomes=self.line_outcomes(line_id,limit=el.READ_OUTCOMES)
        result={**el.public_brief(brief,day=day),'ref':el.REF_PREFIX+brief['line_id'],
                'outcomes':outcomes,
                'text':el.brief_text(brief,day=day,day_rules=day_rules,matters_at=self.matters_at(brief))+'\n'+el.outcomes_text(outcomes,service.home_zone())}
        if day_rules:result['today_rules']=day_rules
        terms=self.terms_service.read_part(line_id)
        if terms:result={**result,'terms':terms['terms'],'text':result['text']+'\n'+terms['terms_text']}
        # #2084: the owner command the line's work acts under, with its end, so no older delegation's end is read as it.
        with service.store.db() as db:
            command=service.payment_authority.line_command_text(line_id,db)
        if command:result={**result,'owner_command':command,'text':result['text']+'\nOwner command: '+command}
        # #1831: the line's ledger, as the destination reported it to Still's own reads.
        ledger=self.ledger_service.read_part(line_id)
        if ledger:result={**result,'ledger_text':ledger['ledger_text'],'text':result['text']+'\n'+ledger['ledger_text']}
        # #1833: the workspace's size (numbers only).
        from .line_workspace import read_part as workspace_part
        return {**result,**workspace_part(service.store,line_id)}

    def run_request(self, job, row=None):
        """The request a run, its plan and its judgment read: for a commanded row, the owner's own words first.

        #2036: the stored instruction follows as the plan the AI wrote for those words. Any other row's run, and one
        whose words cannot be read, has the instruction alone.
        """
        message=job['message']
        try:
            row=row or self.service.preparations.get(prep.preparation_of(job.get('request_key')))
            words=self.row_owner_words(row)
        except Exception as exc:  # noqa: BLE001 - a run without the words works from its instruction as before
            LOG.warning('row owner words unavailable job=%s kind=%s',job.get('id'),type(exc).__name__)
            words=''
        return msg('lines.row_request',words=words,plan=message) if words else message

    def row_owner_words(self, row):
        """What the owner typed to set this commanded row's work up, oldest first; '' when nothing is readable.

        #2036: the row's instruction is the AI's reading of these words, and a run saw at most the last of them.
        They are the Work the row was made in, the line's other commands of the day it was made, and the sources
        of today's day rules: text the owner typed only, never a forgotten one.
        """
        service=self.service
        if not row or not row.get('root_id') or not row.get('line_id') or row.get('origin')==prep.ORIGIN_LINE_ACCOUNT:return ''
        day=service.preparations.budget_day
        works={row.get('created_from')}|{rule.get('from') for rule in service.lines.day_rules(
            row['line_id'],day(service.preparations.clock()))}
        with service.store.db() as db:
            works|={root['source_work'] for root in db.execute(
                "SELECT source_work,created_at FROM owner_roots WHERE line_id=? AND kind='command' AND via='owner-typed' "
                "AND created_at BETWEEN ? AND ?",(row['line_id'],row['created_at']-86400,row['created_at']))
                if day(root['created_at'])==day(row['created_at'])}
            works=sorted(work for work in works if work)
            typed=[dict(item) for item in db.execute(
                'SELECT * FROM jobs WHERE id IN ('+','.join('?'*len(works))+f") AND NOT {forgotten_turn('user')} "
                'ORDER BY created,rowid',works)] if works else []
        # A stored value is taken out of the text as typed: joined lines would no longer match it.
        words=[' '.join(service._redact_known_secrets(str(item['message'] or '')).split())
               for item in typed if owner_words_work(item)][-ROW_OWNER_WORDS:]
        if not words:return ''
        return '\n'.join('- '+text[:ROW_OWNER_WORDS_CHARS] for text in words)

    def row_nothing_sent(self, row, job):
        """How many finished runs of a row that may order have gone by with no order authorised; 0 when not told.

        #2036, live 2026-12-17: 23 rounds of an owner-commanded schedule each held back on conditions its own AI
        had written into the instruction, and each round saw only the one before it. Only a commanded row of a
        line that works with money, while the payment gate would let it order. Requests that order nothing (a
        sign-in, a read) are in the effect ledger too, so the gate's own record decides.
        """
        if not row.get('root_id') or not row.get('line_id'):return 0
        ledger=LineLedger(self.service.store,self.service.preparations.clock)
        with self.service.store.db() as db:
            kept=bool(ledger.sources(row['line_id'],db))
        if not (kept or self.line_touches_money(row['line_id'])):return 0
        with self.service.store.db() as db:
            key=self.service.payment_authority.run_authority(row,db=db)['key']
            if key not in ('payment_autonomy.run_allowed','payment_autonomy.run_delegated'):return 0
            count,ordered=db.execute(
                'SELECT COUNT(*),SUM(EXISTS(SELECT 1 FROM tool_events t WHERE t.job_id=j.id AND t.tool=? '
                "AND t.status='authorized')) FROM jobs j "
                'WHERE j.request_key LIKE ? AND j.id<>? AND j.response IS NOT NULL',
                ('payment_autonomy',prep.REQUEST_KEY_PREFIX+row['id']+':%',job['id'])).fetchone()
        return 0 if ordered or count<ROW_NOTHING_SENT_RUNS else count

    def line_touches_money(self, line_id):
        """Whether a run of this line declared or reached a payment, or called a connection the owner marked money-capable.

        Observed from the line's own runs (their recorded steps), never from the brief.
        """
        from . import trust_record
        service=self.service
        money={(hand.get('engine'),hand.get('identity')) for hand in trust_record.hands(service.store).values()
               if hand.get('money') and hand.get('state')=='active'}
        with service.store.db() as db:
            ids=[row['id'] for row in db.execute('SELECT id FROM preparations WHERE line_id=?',(line_id,))]
            if not ids:return False
            rows=db.execute("SELECT t.tool,t.detail,j.request_key FROM tool_events t JOIN jobs j ON j.id=t.job_id "
                            "WHERE j.request_key LIKE ? AND (t.tool IN ('payment_autonomy','connector_permission') "
                            "OR t.detail LIKE '%\"payment\"%')",(prep.REQUEST_KEY_PREFIX+'%',)).fetchall()
        for row in rows:
            if prep.preparation_of(row['request_key']) not in ids:continue
            if row['tool']=='payment_autonomy':return True
            try:detail=json.loads(row['detail'] or '{}')
            except ValueError:continue
            evidence=detail.get('evidence') if isinstance(detail.get('evidence'),dict) else {}
            if detail.get('declared_effect')=='payment' or evidence.get('effect')=='payment':return True
            if (evidence.get('engine'),evidence.get('identity')) in money:return True
        return False

    def line_owner_rules(self, brief):
        """The rules in force, each beside the owner's own words it came from (#798, money-touching lines)."""
        lines=[msg('lines.rule_with_words',number=number,rule=self.rule_text(rule),words=self.rule_words(rule))
               for number,rule in enumerate(brief['rules'],1)]
        return '\n'.join(lines) or msg('lines.no_rules')

    @staticmethod
    def rule_text(rule, lang='ko'):
        return rule['text']+(' '+msg('lines.inferred',lang) if rule.get('basis')=='inferred' else '')

    def rule_words(self, rule, lang='ko'):
        """The owner's own words a rule came from, excerpted, or the not-recorded label."""
        service=self.service
        source=service.store.job(rule['from']) if rule.get('from') else None
        words=(service.scrub_work_text(source['id'],source.get('message'))
               if source and not service.store.work_request_forgotten(source['id']) else '')
        return el.excerpt(words,el.WORDS_CHARS) or msg('label.not_recorded',lang)

    def line_account_row(self, line_id):
        return next((row for row in self.line_rows(line_id) if row.get('origin')==prep.ORIGIN_LINE_ACCOUNT
                     and row['state'] in prep.ACTIVE_STATES),None)

    def ensure_line_account(self, job, brief, *, accepted_by=prep.ACCEPTED_OWNER_WORK, channel=None, bundle_channel=None):
        """The line's periodic account: one repeating ``prepare`` row of the line, delivered every time.

        It runs as any other row of the line (its brief and outcomes are its input), never pays
        (``ACCEPTED_OWNER_WORK`` is self-set, #717) and is cancelled with the line.
        """
        service=self.service
        stood=service.lines.provenance(brief['line_id']).get('by')=='look-back'
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            service.store.require_read_checkpoint_writer(db)
            restart=self.line_start_restart(brief['line_id'],db)
            if stood and self.line_row_started(brief['line_id'],'account',restart,db):return None
            # A cancelled account also stays cancelled on a tick; only a new owner act may restart it.
            result=service.preparations.ensure_line_account(
                brief,created_from=job['id'],db=db,accepted_by=accepted_by,bundle_channel=bundle_channel,
                channel=channel or service.preparation_channel(job,prep.KIND_PREPARE,'send'),
                replace_inactive=not stood or bool(restart))
            if stood:self.record_line_row_started(job['id'],brief['line_id'],'account',restart,db)
            return result

    def line_notice(self, job, kind, line_id, version):
        """Queue one owner notice of a line on ``job``'s conversation (``lines.NOTICE_*``).

        Returns '' when a surface took it, else the notice's text: this conversation has no
        surface that sends notices (the local web chat), so the reply says it instead.
        """
        service=self.service
        notice=f'{kind}{line_id}:{version}'
        service.queue_notification(job,notice,fingerprint=f'{line_id}:{version}')
        if service.store.notification_of(job['id'],notice):return ''
        return self.line_notice_text({'kind':notice,'fingerprint':f'{line_id}:{version}'}) or ''

    def today_notice(self, job, row, db):
        """Use the line notice outbox, or record the same notice on local chat."""
        service=self.service
        brief=service.lines.current(row['line_id'],db)
        now=service.preparations.clock()
        end=row['standing_end']
        surface=service.surface_of(job)
        if surface:
            generation=job['channel'][len(surface.channel_prefix):]
            day=service.preparations.budget_day(now,db)
            kind=f"{el.NOTICE_ENTRUSTED}{row['line_id']}:{day}"
            fingerprint=f"{row['line_id']}:{brief['version']}:{prep.iso(end)}"
            service.store.telegram.queue_notification(job['id'],job['chat_id'],generation,kind,
                                                      fingerprint,surface=surface.name,db=db)
        else:
            text=self.today_notice_text(brief,end,job['id'])
            if not db.execute("SELECT 1 FROM messages WHERE job_id=? AND role='assistant' AND content=?",
                              (job['id'],text)).fetchone():
                service.record_conversation_notice(text,job=job,db=db)

    def today_notice_text(self, brief, end, work_id):
        service=self.service
        lang=owner_language(service.store,work_id)
        return msg('lines.entrusted',lang,title=el.line_name(brief,service._redact_known_secrets),
                   end=prep.local_text(end,service.home_zone()))

    def line_rule_notice(self, job, line_id, version, *, in_reply=False):
        """#1227: the rule changes of one owner Work reach the owner as one notice.

        A later change in the same Work re-points the Work's still-queued notice of this line at
        ``line:first:last`` (a Work's notices wait while it is in its lane), when every version
        since ``first`` was written by this Work.  Otherwise, or with no surface, as ``line_notice``.

        #1920: ``in_reply`` (a change made while the Work's reply is still to come): in a Work the owner
        typed on Telegram, that reply closes with the change instead, and answering it undoes the set.
        Returns None then; the reply carries it, or its delivery falls back to this notice.
        """
        service=self.service
        surface=service.surface_of(job)
        if in_reply and surface is not None and surface.name=='telegram' and service.owner_typed_work(job):
            self.terms_service.rule_in_reply(job,line_id,version,self.rules_only_by)
            return None
        if surface is not None:
            prefix=f'{el.NOTICE_RULE}{line_id}:'
            with service.store.db() as db:
                row=db.execute("SELECT kind FROM telegram_notifications WHERE job_id=? AND kind LIKE ? AND state='queued' "
                               "ORDER BY rowid DESC LIMIT 1",(job['id'],prefix+'%')).fetchone()
            suffix=row['kind'].removeprefix(prefix) if row else ''
            if suffix.isdecimal():
                first=int(suffix)
                if self.rules_only_by(job,line_id,first,version):
                    if service.store.rebind_notification(job['id'],row['kind'],f'{line_id}:{first}:{version}'):return ''
        return self.line_notice(job,el.NOTICE_RULE,line_id,version)

    def rules_only_by(self, job, line_id, first, version):
        """Each version ``first..version`` was written by ``job`` and changed the rules and nothing else (#1227).

        Then the set's one undo reverts nothing that what the owner is told does not show.
        """
        service=self.service
        stored=[service.lines.version(line_id,number) for number in range(first-1,version+1)] if first<version else []
        texts=lambda brief:[rule['text'] for rule in (brief or {}).get('rules') or []]
        others=lambda brief:[brief.get(field) for field in el.FIELDS if field!='rules']
        return bool(stored) and all(prior and item and item['written_in']==job['id'] and texts(item)!=texts(prior)
                                    and others(item)==others(prior) for prior,item in zip(stored,stored[1:]))

    def rule_changes(self, line_id, first, last):
        """Return pairs of rules before and after the net change, with None for an absent rule."""
        service=self.service
        end=service.lines.version(line_id,last)
        if end is None:return []
        earlier=service.lines.version(line_id,first-1) if first>1 else None
        base={rule['text']:rule for rule in (earlier or {}).get('rules',[])}
        previous=base
        origins={}
        for number in range(first,last+1):
            stored=end if number==last else service.lines.version(line_id,number)
            if stored is None:
                # A missing version cannot establish a replacement across the gap.
                previous=None
                origins.clear()
                continue
            current={rule['text']:rule for rule in stored['rules']}
            if previous is not None:
                dropped=previous.keys()-current
                added=current.keys()-previous
                if len(dropped)==len(added)==1:
                    old=dropped.pop()
                    origins[added.pop()]=origins.pop(old,old)
            previous=current
        # Pair only net drops with net additions, even if a rule text returned later in the Work.
        dropped={text:rule for text,rule in base.items() if text not in current}
        changes=[(dropped.pop(origins.get(text),None),rule) for text,rule in current.items() if text not in base]
        changes.extend((rule,None) for rule in dropped.values())
        return changes

    @staticmethod
    def told(next_step, untold):
        """The worker's next step, with the notice to say in the reply when Still could not send it."""
        return next_step if not untold else msg('lines.say_in_reply',text=untold)

    def told_command(self, job, result):
        """#2084: ``result``, telling the AI when this Work's own typed words now entrust the line (``entrust_line_root``).

        The command is the owner root the line's work acts under until its end (C17, #1703), so the AI acts under it
        and says what is in force, instead of drafting an extension of an older standing delegation or asking the owner
        to renew what the owner just gave.  Facts only: nothing is granted here.
        """
        line_id=result.get('line_id') if isinstance(result,dict) else None
        if not isinstance(line_id,str) or not line_id or not self.service.owner_typed_work(job):
            return result
        from . import owner_roots
        service=self.service
        with service.store.db() as db:
            root=owner_roots.standing_line_root(db,service.preparations.clock(),line_id)
            if not root or root['source_work']!=job['id']:return result
            command=service.payment_authority.line_command_text(line_id,db)
        if not command:return result
        told=msg('lines.owner_command_next',command=command)
        return {**result,'owner_command':command,
                'next_step':f"{result['next_step']}\n{told}" if result.get('next_step') else told}

    def entrust_line_root(self, job, line_id):
        """#1896: the owner's own words entrusted this line's work: record that once, as the line's root.

        Authority belongs to the work the owner entrusted, not to each row the owner's AI derives from it: the
        owner never names the checks, follow-ups and revisions an AI sets up for a line, so judging each of them
        against the owner's words left every one without a root.  An authorization grant is given once for a
        scope and derived requests present it (RFC 6749 §1.3); here the scope is the line.

        Asked once per Work and line, only for a Work that is the owner's own typed words (C17 case 3), over
        those words and the line's recorded task.  The answer is the same ``commanded-action-run`` judgment a
        commanded row gets, with the end the owner's words give (``commanded_end``).  A yes records the root
        and gives it to the line's active rows that have none.  Returns the root id, or None.
        """
        service=self.service
        if not isinstance(line_id,str) or not line_id or not (service.owner_typed_work(job) and owner_words_work(job)):
            return None
        if len(self._entrust_judged)>256:self._entrust_judged.clear()
        judged=self._entrust_judged.setdefault(job['id'],{})
        if line_id in judged:
            return judged[line_id]
        judged[line_id]=None
        brief=service.lines.current(line_id)
        words=service.owner_request_words(job)
        if not brief or brief['state']!=el.STATE_ACTIVE or not words:
            return None
        now=service.preparations.clock()
        verdict=service.decision_judge.commanded_action_run(words,self.entrust_proposal(brief),
                                                            service.preparation_conversation(job),
                                                            clock=service.preparations.owner_clock(now))
        if verdict.outcome!=JUDGMENT_YES:
            return None
        end=service.preparations.commanded_end(verdict.value,now,now)
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            service.store.require_read_checkpoint_writer(db)
            if prep.line_refusal(db,line_id):
                return None
            root=self.record_line_root(db,job,line_id,end,now)
        judged[line_id]=root
        LOG.info('line entrusted id=%s work=%s root=%s',line_id,job['id'],root)
        return root

    @staticmethod
    def entrust_proposal(brief):
        """#1896: what the owner's words are judged to entrust: the line's work, as the line records it."""
        return (f"Carry out the entrusted line {el.line_name(brief)!r} from now on: its runs check, decide and act "
                f"toward its task within its rules. Task: {brief['task']}")

    @staticmethod
    def record_line_root(db, job, line_id, ends_at, now):
        """#1896: inside the caller's transaction, the line's root for this Work, given to the line's active work.

        Rows with no root get it, and so do rows under an earlier root of the same line's entrusting that reached
        its end, with the renewed end: the owner entrusting the line again renews the work already set up for it
        (Codex P2 on #1897).  Rows under a root that still stands (another command), or one the owner revoked or
        the line's stop ended, and rows with a root of their own (an acceptance) keep it.
        """
        from . import owner_roots
        root=owner_roots.line_root(db,now,work_id=job['id'],line_id=line_id,ends_at=ends_at)
        marks=','.join('?'*len(prep.ACTIVE_STATES))
        rootless=','.join('?'*len(prep.ROOTLESS_ORIGINS))
        db.execute(f'UPDATE preparations SET root_id=? WHERE line_id=? AND root_id IS NULL AND state IN ({marks}) '
                   f'AND (origin IS NULL OR origin NOT IN ({rootless}))',
                   (root,line_id,*prep.ACTIVE_STATES,*prep.ROOTLESS_ORIGINS))
        db.execute(f'UPDATE preparations SET root_id=?,standing_end=? WHERE line_id=? AND state IN ({marks}) '
                   f'AND (origin IS NULL OR origin NOT IN ({rootless})) '
                   'AND root_id IN (SELECT id FROM owner_roots WHERE kind=? AND via=? AND line_id=? '
                   'AND source_row IS NULL AND id<>? AND revoked_at IS NULL AND ends_at IS NOT NULL AND ends_at<=?)',
                   (root,ends_at,line_id,*prep.ACTIVE_STATES,*prep.ROOTLESS_ORIGINS,owner_roots.KIND_COMMAND,
                    owner_roots.VIA_TYPED,line_id,root,now))
        return root

    def stop_line(self, line_id, work_id=None, *, end_line=True):
        """Cancel the line's work and optionally end its brief. Return ``(brief, changed)``.

        The announcement button ends the line. Within the tool, the owner may stop just its work.
        A running row refuses at its next step through the Work Stop or line-state check.
        """
        service=self.service
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            service.store.require_read_checkpoint_writer(db)
            from .protective_orders import cancel_claims, end_line as end_protective_orders
            if end_line:
                before,after=service.lines.write(line_id,work_id,None,'stopped',
                                                 lambda brief:{**brief,'state':el.STATE_STOPPED},db=db)
                end_protective_orders(db, line_id, service.preparations.clock())
            else:
                before=after=service.lines.current(line_id,db)
                if after is None:raise el.LineRefusal('line_not_found')
                if after['state']!=el.STATE_ACTIVE:return after,False
            cancel_claims(db, line_id=line_id)
            checks.clear_line_plans(service.store,db,line_id)
            changes_before=db.total_changes
            keys=prep.line_works_sql('request_key')
            db.execute(f"UPDATE jobs SET delivery='cancelled' WHERE delivery='pending' AND {keys}",(line_id,))
            if not end_line:
                # Fence replies that have yet to be produced by a paired run.
                db.execute("UPDATE jobs SET delivery='cancelled' WHERE delivery='none' AND chat_id IS NOT NULL "
                           "AND id IN (SELECT last_run_job_id FROM preparations WHERE line_id=? AND state=?)",
                           (line_id,prep.STATE_RUNNING))
                # The brief stays active, so retire reports waiting to be bundled or notified.
                db.execute(f"UPDATE jobs SET delivery='cancelled' WHERE delivery='none' AND {keys} "
                           "AND EXISTS(SELECT 1 FROM tool_events e WHERE e.job_id=jobs.id AND e.tool='preparation' "
                           "AND json_type(e.detail,'$.outcome') IS NOT NULL AND EXISTS(SELECT 1 FROM tool_events h "
                           "WHERE h.tool='line_held' AND json_extract(h.detail,'$.preparation_id')="
                           "json_extract(e.detail,'$.preparation_id') AND h.created<=e.created)) "
                           "AND NOT EXISTS(SELECT 1 FROM tool_events b WHERE b.job_id=jobs.id AND b.tool='line_bundled') "
                           "AND NOT EXISTS(SELECT 1 FROM telegram_notifications n WHERE n.job_id=jobs.id AND n.kind=?)",
                           (line_id,prep.NOTIFY_KIND))
                db.execute("UPDATE telegram_notifications SET state='cancelled' WHERE kind=? AND state='queued' "
                           f"AND job_id IN (SELECT id FROM jobs WHERE {keys})",(prep.NOTIFY_KIND,line_id))
            service.lines.suppress_pending_bundles(line_id,db)
            replies_changed=db.total_changes!=changes_before
            cancelled=[]
            for row in self.line_rows(line_id,db):
                if row['state'] not in prep.ACTIVE_STATES:continue
                self.stop_run(db,row)
                cancelled.append(service.preparations.cancel(row['id'],db=db))
            # #1896: the owner's stop ends what the owner entrusted; a restart needs the owner's words again.
            from . import owner_roots
            if owner_roots.revoke_line_roots(db,service.preparations.clock(),line_id):replies_changed=True
        for row in cancelled:self.withdraw_cancelled_location(row)
        changed=(after['version']!=before['version']) if end_line else bool(cancelled or replies_changed)
        LOG.info('line stop id=%s end_line=%s changed=%s',line_id,end_line,changed)
        return after,changed

    def stopped_line_run(self, job):
        """Whether a line stop already cancelled this reply, or the brief is stopped or gone."""
        preparation_id=prep.preparation_of((job or {}).get('request_key'))
        if not preparation_id:return False
        with self.service.store.db() as db:
            row=db.execute('SELECT p.line_id,j.delivery FROM preparations p JOIN jobs j ON j.id=? WHERE p.id=?',
                           (job['id'],preparation_id)).fetchone()
            return bool(row and row['line_id'] and
                        (row['delivery']=='cancelled' or prep.line_refusal(db,row['line_id'])))

    def undo_line_version(self, line_id, version, work_id=None, *, through=None):
        """Put back the brief as it was before ``version``, only while ``through`` (else ``version``) is still current.

        #1227: one rule notice covers versions ``version``..``through`` of one owner Work; its undo
        reverts the whole set, or nothing once a later change followed.
        """
        service=self.service
        earlier=service.lines.version(line_id,int(version)-1) if int(version)>1 else None
        if earlier is None:raise el.LineRefusal('line_nothing_to_undo')
        def restore(brief):
            restored={key:earlier[key] for key in el.FIELDS}
            # Undo reverts a rule change; a stop since then stays the owner's.
            restored['state']=brief['state']
            # #1274: nor does it switch rehearsal: going live is the owner's own act, never an undo's side effect.
            restored['rehearsal']=brief.get('rehearsal',False)
            return restored
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            before,after=service.lines.write(line_id,work_id,int(through or version),'undo',restore,db=db)
            if after['version']!=before['version']:
                checks.clear_line_plans(service.store,db,line_id)
        if after['account_every_days']!=before['account_every_days']:self.retime_line_account(before,after)
        return after

    def retime_line_account(self, before, after):
        """#802: a changed account interval changes the pending account too, not only its rule.

        The pending account moves to the start of its current period (when the account row was set
        up, or its last run's slot) plus the new interval; one already past that point is due a
        minute from now.  The start is read from the record, never from the due time, so a clamped
        due time does not shift later changes (Codex review of #803).
        """
        service=self.service
        row=self.line_account_row(after['line_id'])
        if not row or row['state']==prep.STATE_RUNNING:return
        now=service.preparations.clock()
        due=max(self.account_period_start(row)+after['account_every_days']*86400,now+60)
        service.preparations.edit(row['id'],rrule=el.account_rule(after['account_every_days']),
                                  due=datetime.fromtimestamp(due,prep.zone(row['timezone'])).isoformat())

    def account_period_start(self, row):
        """When the current period of a line's account began: its last run's slot, else when the row was set up."""
        start=row['created_at']
        prefix=prep.REQUEST_KEY_PREFIX+row['id']+':'
        with self.service.store.db() as db:
            keys=[item['request_key'] for item in db.execute('SELECT request_key FROM jobs WHERE request_key LIKE ?',(prefix+'%',))]
        # A run's request key names its slot in whole seconds (``request_key``); a continuation keeps it.
        for key in keys:
            slot=prep.slot_key(key)[len(prefix):]
            if slot.isdigit():start=max(start,float(slot))
        return start

    def line_pieces_account(self, row, job):
        """#938 (D4): what the periodic account of ``row`` is told about the line's pieces, or ``''``.

        The account's own outcomes show only the newest runs; a line done in pieces may have run many
        more since the last account.  This counts every piece run of the period by what came of it
        (``line_outcomes``) and names the pending piece's due time.  Counts only; no new store.

        The period is bounded by observed times on both ends, so a late account counts no run twice:
        from when the account's previous run started to when this run started (``jobs.created``).
        """
        line_id=row['line_id']
        rows=self.line_rows(line_id)
        pieces={item['id'] for item in rows if item.get('origin')==prep.ORIGIN_LINE_PIECE}
        if not pieces:return ''
        current=prep.slot_key(job['request_key'])
        with self.service.store.db() as db:
            runs=[dict(item) for item in db.execute('SELECT request_key,created FROM jobs WHERE request_key LIKE ?',
                                                    (prep.REQUEST_KEY_PREFIX+row['id']+':%',))]
        since=max((item['created'] for item in runs if prep.slot_key(item['request_key'])!=current),default=row['created_at'])
        until=job['created']
        ran=[item for item in self.line_outcomes(line_id,exclude=job['id'],limit=None)
             if item['preparation_id'] in pieces and since<=item['at']<until]
        # Only a scheduled piece starts (``Preparations.start``); a paused one waits for the owner (as ``line_entry``).
        pending=min((item for item in rows if item['id'] in pieces and item['state']==prep.STATE_SCHEDULED),
                    key=lambda item:item['due_at'],default=None)
        paused=any(item['id'] in pieces and item['state']==prep.STATE_PAUSED for item in rows)
        if not ran and pending is None and not paused:return ''
        counts={label:sum(1 for item in ran if item['outcome']==label)
                for label in (el.OUTCOME_DELIVERED,el.OUTCOME_KEPT,el.OUTCOME_FAILED,el.OUTCOME_OPEN)}
        text=msg('lines.account_pieces',count=len(ran),**counts)
        if pending is not None:
            text+=' '+msg('lines.account_next_piece',at=prep.local_text(pending['due_at'],pending['timezone']))
        elif paused:
            text+=' '+msg('lines.account_piece_paused')
        return text

    #: #1252: at most this many unconfirmed changes are named one by one; the count is always whole.
    LINE_EFFECTS_NAMED=8

    def line_effects(self, line_id, *, works=None, window=None):
        """#1252: what Still's own records show of the line's external changes, across every Work and check of it.

        From the effect ledger (``classify_effect_rows``, as ``external_effect_events`` reads one Work):
        ``sent`` (a dispatch Still observed handed off, which is not the service's confirmation that the
        goal took effect), ``not_applied`` (reconciled as not applied), ``unconfirmed`` (claimed with no
        definite answer, so it may have run). From code-run Evidence: ``refused`` (Still refused it before
        sending, #1250; and a connector change Still refused, #1271) and ``asked`` (a Work of the line waiting now for the owner's approval). ``unconfirmed_items`` names up to
        ``LINE_EFFECTS_NAMED`` of them by operation, host and connection name; never a body or a value.

        #1333: ``works`` narrows it to some of the line's Works, and ``window`` (``(since, until)``) to what
        the line's check records wrote in that time, so one strategy version's share can be read.
        """
        from .manifests import LOCAL_WRITE_ACTIONS
        from .agent_runtime import (CODE_ACTIONS, EFFECT_CHANGED, EFFECT_UNKNOWN, REVISABLE_RECORD_ACTIONS,
                                    EFFECT_FREE_READS, _call_target, _state_free_actions, classify_effect_rows, dispatch_call_accounted,
                                    connector_refused_rows, dispatch_call_keys, effect_call_history_of, effect_rows,
                                    EFFECT_REHEARSAL, _window_sql, refused_rows, refused_state_change, rehearsed_rows,
                                    browser_step_kind, browser_step_rows)
        store=self.service.store
        with store.db() as db:
            every,checks_ids=prep.line_effect_record_ids(db,line_id)
            works=every if works is None else [work for work in every if work in set(works)]
            ledger=sorted([*effect_rows(db,works),*effect_rows(db,checks_ids,window=window)],key=lambda row:row['id'])
            # #1252 review: calls whose own record is unknown (a browser step, a connector or API call with no
            # ledger claim), classified by the one rule (``record_effect``) as ``unknown_effect_targets`` reads them.
            calls,unscoped=effect_call_history_of(db,works)
            check_calls,check_unscoped=effect_call_history_of(db,checks_ids,window=window)
            calls,unscoped=[*calls,*check_calls],[*unscoped,*check_unscoped]
            runs=db.execute("SELECT tool,detail FROM tool_events WHERE job_id IN ("+','.join('?' for _ in works)+") "
                            "AND status IN ('succeeded','failed') AND (tool='code_run' OR json_extract(detail,'$.host_action')='code_run')",
                            works).fetchall() if works else []
            browser=browser_step_rows(db,works)
        observed,claims=classify_effect_rows(ledger)
        out={'sent':0,'not_applied':0,'unconfirmed':len(claims),'refused':0,'asked':0,'rehearsed':0,'unconfirmed_items':[],
             'awaiting_read_back':0,'awaiting_read_back_items':[],'read_back_not_applied':[],
             'awaiting_connector_read_back':0,'awaiting_connector_read_back_items':[],'read_back_not_applied_reported':[],
             'awaiting_browser_read_back':0,'awaiting_browser_read_back_items':[]}
        for event,evidence in observed:
            out['not_applied' if evidence.get('resolution')=='not-applied' else 'sent']+=1
            if evidence.get('resolution'):continue
            read_back=evidence.get('read_back') if isinstance(evidence.get('read_back'),dict) else {}
            if evidence.get('kind')!='api-slot':
                if evidence.get('effect') not in ('mutate','payment'):continue
                item={'receipt':str(event)[:120],**{key:str(evidence.get(key,''))[:120] for key in ('operation','identity')}}
                if read_back.get('outcome')=='not-applied':
                    if len(out['read_back_not_applied_reported'])<self.LINE_EFFECTS_NAMED:
                        out['read_back_not_applied_reported'].append(item)
                elif not read_back or read_back.get('outcome')=='unknown':
                    out['awaiting_connector_read_back']+=1
                    if len(out['awaiting_connector_read_back_items'])<self.LINE_EFFECTS_NAMED:
                        out['awaiting_connector_read_back_items'].append({**item,'read':'open' if read_back else 'none'})
                continue
            # #1273: a sent API dispatch the service identifies by its request reference can have its outcome
            # read back (``reconcile_receipt``).  Until a read settles it, it is named with its receipt; only
            # the owner's AI's read counts, never Still's inference.  A read-back of not applied is told in the account.
            if not evidence.get('request_ref'):continue
            item={'receipt':str(event),**{key:str(evidence[key])[:120] for key in ('operation','host','identity')
                                         if isinstance(evidence.get(key),str) and evidence[key]}}
            if read_back.get('outcome')=='not-applied':
                if len(out['read_back_not_applied'])<self.LINE_EFFECTS_NAMED:out['read_back_not_applied'].append(item)
            elif read_back.get('outcome')!='applied':
                out['awaiting_read_back']+=1
                if len(out['awaiting_read_back_items'])<self.LINE_EFFECTS_NAMED:
                    out['awaiting_read_back_items'].append({**item,'read':'open' if read_back else 'none'})
        # #1382: a browser step that changed something (already counted as sent, below) has no ledger row; its own
        # record is the receipt.  Until the owner's AI reports reading it back it is named by receipt, operation,
        # host and step kind, never page content, a typed value or an address.
        for receipt,_work,action,effect,detail,host in browser:
            if effect!=EFFECT_CHANGED:continue
            evidence=detail.get('evidence') if isinstance(detail.get('evidence'),dict) else {}
            read_back=evidence.get('read_back') if isinstance(evidence.get('read_back'),dict) else {}
            item={'receipt':str(receipt),'operation':action,**({'host':host[:120]} if host else {}),'step':browser_step_kind(detail)}
            if read_back.get('outcome')=='not-applied':
                if len(out['read_back_not_applied_reported'])<self.LINE_EFFECTS_NAMED:
                    out['read_back_not_applied_reported'].append(item)
            elif read_back.get('outcome')!='applied':
                out['awaiting_browser_read_back']+=1
                if len(out['awaiting_browser_read_back_items'])<self.LINE_EFFECTS_NAMED:
                    out['awaiting_browser_read_back_items'].append({**item,'read':'open' if read_back else 'none'})
        for _event,evidence in claims[:self.LINE_EFFECTS_NAMED]:
            out['unconfirmed_items'].append({key:str(evidence[key])[:120] for key in ('operation','host','identity','service')
                                             if isinstance(evidence.get(key),str) and evidence[key]})
        # Not counted twice: a call its ledger row already accounts for (an API dispatch by its call reference, a
        # connector call by its permission event) is read through that row (#1252 review).
        accounted=dispatch_call_keys(observed,claims)
        ledger_ids={item['id'] for item in ledger}
        # Nor a code run (its state changes are its dispatch claims, #1456), nor a host action declared to write
        # only locally (``LOCAL_WRITE_ACTIONS``: no open world, such as a check's state or a setting), Still's own
        # records (``REVISABLE_RECORD_ACTIONS``), nor what the effect floor holds changes no outside state by its kind
        # (``_state_free_actions``: internal bookkeeping, a delegation, whose own calls are recorded as their own).
        # Its reads stay decided by their own record: a browser step that declared a change counts.
        local=CODE_ACTIONS|LOCAL_WRITE_ACTIONS|REVISABLE_RECORD_ACTIONS|(_state_free_actions()-EFFECT_FREE_READS)
        def own(action,detail):
            return (action not in local and not dispatch_call_accounted(detail,accounted)
                    and detail.get('permission_event') not in ledger_ids)
        # Unconfirmed: a call whose effect is unknown, and a change that did not end succeeded - one still in flight
        # (a stop does not wait for the running step) or one that failed after it reached the outside (a submission
        # that then timed out).  Only a succeeded change is a send.
        unknown=[(action,detail) for _work,action,effect,status,detail in calls
                 if (effect==EFFECT_UNKNOWN or (effect==EFFECT_CHANGED and status!='succeeded')) and own(action,detail)]
        out['unconfirmed']+=len(unknown)+len(unscoped)
        # A change a call's own record shows it made (a browser step, a package tool), once it ended: never one still running.
        out['sent']+=sum(1 for _work,action,effect,status,detail in calls if effect==EFFECT_CHANGED and status=='succeeded'
                         and own(action,detail))
        for action,detail in unknown:
            if len(out['unconfirmed_items'])>=self.LINE_EFFECTS_NAMED:break
            target=_call_target(action,detail)
            host=next(iter(sorted(target[2])),'') if target else ''
            item={'operation':str(action)[:120]}
            if host:item['host']=host[:120]
            if target and target[1] and target[1]!=host:item['identity']=str(target[1])[:120]
            out['unconfirmed_items'].append(item)
        for run in runs:
            try:detail=json.loads(run['detail'] or '{}')
            except (TypeError,ValueError):continue
            if not isinstance(detail,dict):continue
            # A run cut off after a refusal keeps it on its failure record (``refused_rows``).
            if refused_state_change('code_run',detail):out['refused']+=len(refused_rows(detail))
            out['rehearsed']+=len(rehearsed_rows(detail))
        # #1271: and a connector change Still refused before it left.
        with store.db() as db:
            out['refused']+=len(connector_refused_rows(db,works)[0])
            # #1274: a change a line in rehearsal recorded instead of sending: a connector change, and any
            # other call refused with the rehearsal code (an API request, a browser step, a package tool).
            if checks_ids:
                bound,params=_window_sql(window)
                out['rehearsed']+=sum(len(json.loads(item['detail'] or '{}').get('rehearsed') or ()) for item in db.execute(
                    "SELECT detail FROM tool_events WHERE tool=? AND job_id IN ("+','.join('?' for _ in checks_ids)+")"+bound,
                    (checks.CHECK_REHEARSAL_EVENT,*checks_ids,*params)))
            if works:
                marks=','.join('?' for _ in works)
                out['rehearsed']+=db.execute(
                    f"SELECT count(*) FROM tool_events WHERE job_id IN ({marks}) AND ((tool='connector_permission' "
                    "AND status='denied' AND json_extract(detail,'$.evidence.refused')='rehearsal') OR (status='failed' "
                    "AND json_extract(detail,'$.code')=?))",(*works,EFFECT_REHEARSAL)).fetchone()[0]
        # Waiting now, by the current approval state (``step_approval_pending``: requested, not expired), not by
        # the request ever having been made (#1252 review).  A Work holds at most one request, kept in one map by
        # Work id, so only the line's Works that have an entry there are asked.
        from .quickstart_service import BROWSER_REQUESTS_KEY
        requests=store.config(BROWSER_REQUESTS_KEY,{})
        requests=requests if isinstance(requests,dict) else {}
        out['asked']=sum(1 for work in works if work in requests and self.service.step_approval_pending(work))
        return out

    #: #1333: the strategy groups an account names, newest first, and the brief fields that start a new group.
    LINE_VERSIONS_SHOWN=5
    STRATEGY_FIELDS=('task','report_promise','rules','account_every_days','rehearsal')
    VERSION_EFFECTS=('sent','not_applied','unconfirmed','refused','rehearsed')

    def line_versions(self, line_id, *, exclude=None):
        """#1333: the line's runs and recorded external changes, grouped by the strategy version they ran under.

        A Work belongs to the version it first recorded reading (``READ_EVENT``), else to the one in force
        when it was created; a check record's changes belong to the version in force when they were written.
        Versions that differ only in run-written notes or in state (a stop, a restart) join the strategy
        before them.  Facts only, newest first: Still neither scores nor ranks them (C16).
        """
        from .procedures import CURRENT, KEPT
        service=self.service
        with service.store.db() as db:
            stored=db.execute('SELECT version,source,COALESCE(saved,created) AS at FROM procedure_versions '
                              'WHERE slot=? AND state IN (?,?) ORDER BY version',(el.slot(line_id),CURRENT,KEPT)).fetchall()
            works,_checks=prep.line_effect_record_ids(db,line_id)
            created={row['id']:row['created'] for row in db.execute(
                'SELECT id,created FROM jobs WHERE id IN ('+','.join('?' for _ in works)+')',works)} if works else {}
            reads={}
            if works:
                for row in db.execute('SELECT job_id,detail FROM tool_events WHERE tool=? AND job_id IN ('
                                      +','.join('?' for _ in works)+') ORDER BY id',(el.READ_EVENT,*works)):
                    try:detail=json.loads(row['detail'] or '{}')
                    except (TypeError,ValueError):continue
                    read=detail.get('evidence') if isinstance(detail.get('evidence'),dict) else detail
                    if isinstance(read,dict) and read.get('line_id')==line_id and isinstance(read.get('version'),int):
                        reads.setdefault(row['job_id'],read['version'])
        groups,group_of,key=[],{},None
        for row in stored:
            try:brief=el.validate(json.loads(row['source']))
            except (el.LineRefusal,TypeError,ValueError):continue
            strategy=json.dumps([[rule['text'] for rule in brief['rules']] if field=='rules' else brief[field]
                                 for field in self.STRATEGY_FIELDS],ensure_ascii=False)
            if strategy!=key:
                groups.append({'from_version':row['version'],'to_version':row['version'],'since':row['at'],
                               'rehearsal':brief['rehearsal'],'works':[]})
                key=strategy
            groups[-1]['to_version']=row['version']
            group_of[row['version']]=len(groups)-1
        if not groups:return []
        def at(when):
            return max((index for index,group in enumerate(groups) if group['since']<=when),default=0)
        outcomes={item['work_id']:item['outcome'] for item in self.line_outcomes(line_id,exclude=exclude,limit=None)}
        # Every Work of the line counts toward its group's changes, a deleted schedule's included (its Works and
        # Evidence stay, as in the line totals); only a run with a visible outcome counts as a run (#1333 review).
        for work in works:
            index=group_of.get(reads[work]) if work in reads else None
            groups[at(created.get(work,0)) if index is None else index]['works'].append(work)
        out=[]
        for index,group in enumerate(groups):
            until=groups[index+1]['since'] if index+1<len(groups) else None
            effects=self.line_effects(line_id,works=group['works'],window=(group['since'],until))
            counts={key:effects[key] for key in self.VERSION_EFFECTS}
            labels=[outcomes[work] for work in group['works'] if work in outcomes]
            if not labels and not any(counts.values()):continue
            out.append({**{key:group[key] for key in ('from_version','to_version','since','rehearsal')},
                        'runs':len(labels),'outcomes':{label:labels.count(label) for label in
                                                       (el.OUTCOME_DELIVERED,el.OUTCOME_KEPT,el.OUTCOME_FAILED,el.OUTCOME_OPEN)},
                        'effects':counts})
        return out[::-1][:self.LINE_VERSIONS_SHOWN]

    def line_versions_text(self, versions, timezone_name=None):
        """The account's per-version block, or ``''`` when fewer than two strategies have anything to compare."""
        if len(versions)<2:return ''
        lines=[msg('lines.versions_heading')]
        for item in versions:
            span=str(item['from_version']) if item['from_version']==item['to_version'] else \
                f"{item['from_version']}-{item['to_version']}"
            lines.append(msg('lines.version_result',versions=span,since=prep.local_text(item['since'],timezone_name),
                             mode=msg('lines.version_rehearsal' if item['rehearsal'] else 'lines.version_live'),
                             runs=item['runs'],**item['outcomes'],**item['effects']))
        return '\n'.join(lines)

    def line_effects_text(self, effects, *, account=False):
        """The run's fact lines from ``line_effects``, or ``''``.

        An account is told whenever the line recorded any change; another run of the line only while
        one is open (unconfirmed, refused, waiting for approval or awaiting read-back).
        """
        counts=('sent','not_applied','unconfirmed','refused','asked')
        rehearsed=effects.get('rehearsed',0) if effects else 0
        if not effects or not (any(effects[key] for key in counts) or rehearsed):return ''
        awaiting=effects.get('awaiting_read_back',0)
        connector_awaiting=effects.get('awaiting_connector_read_back',0)
        browser_awaiting=effects.get('awaiting_browser_read_back',0)
        if not account and not (effects['unconfirmed'] or effects['refused'] or effects['asked'] or awaiting
                                or connector_awaiting or browser_awaiting):return ''
        text=msg('lines.effects_recorded',**{key:effects[key] for key in counts})
        if rehearsed:
            # #1274: counted apart, never as sent: nothing of it reached the outside.
            text+='\n'+msg('lines.effects_rehearsed',count=rehearsed)
        if effects['unconfirmed']:
            named='; '.join(' '.join(item[key] for key in ('operation','host','identity','service') if key in item)
                            for item in effects['unconfirmed_items'])
            text+='\n'+msg('lines.effects_unconfirmed',items=named or '-')
        def receipts(items):
            return '; '.join(' '.join([msg('lines.effects_receipt',receipt=item['receipt']),
                                       *(item[key] for key in ('operation','host','identity','step') if key in item)])
                             for item in items) or '-'
        if awaiting:
            text+='\n'+msg('lines.effects_awaiting_read_back',count=awaiting,items=receipts(effects['awaiting_read_back_items']))
        if connector_awaiting:
            text+='\n'+msg('lines.effects_awaiting_connector_read_back',count=connector_awaiting,
                           items=receipts(effects['awaiting_connector_read_back_items']))
        if browser_awaiting:
            text+='\n'+msg('lines.effects_awaiting_browser_read_back',count=browser_awaiting,
                           items=receipts(effects['awaiting_browser_read_back_items']))
        if account and effects.get('read_back_not_applied'):
            text+='\n'+msg('lines.effects_read_back_not_applied',items=receipts(effects['read_back_not_applied']))
        if account and effects.get('read_back_not_applied_reported'):
            text+='\n'+msg('lines.effects_read_back_not_applied_reported',items=receipts(effects['read_back_not_applied_reported']))
        return text

    def line_checks_account(self, row, job):
        """Pin the cumulative counts and their delta to the slot whose account first reads them."""
        store=self.service.store
        slot=prep.slot_key(job['request_key'])
        with store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            store.require_read_checkpoint_writer(db)
            account=db.execute('SELECT * FROM preparations WHERE id=?',(row['id'],)).fetchone()
            if not account:return ''
            saved=json.loads(account['check_status'] or '{}')
            if saved.get('slot')==slot:
                delta=saved['delta']
            elif prep.Preparations.owns_running(account,job):
                # Include deleted rows through their existing lineage receipts so the line total only grows.
                counts={'runs':0,'wakes':0}
                observations=db.execute(
                    "SELECT check_status AS detail FROM preparations WHERE line_id=? AND check_spec IS NOT NULL "
                    "UNION ALL SELECT json_extract(detail,'$.check_totals') FROM tool_events "
                    "WHERE tool='preparation_lineage' AND status='deleted' AND json_extract(detail,'$.line_id')=? "
                    "AND json_extract(detail,'$.check_totals') IS NOT NULL", (row['line_id'],row['line_id'])).fetchall()
                if not observations:return ''
                for item in observations:
                    for key,value in checks.totals(json.loads(item['detail'] or '{}')).items():
                        counts[key]+=value
                previous=saved.get('totals',{})
                delta={key:count-previous.get(key,0) for key,count in counts.items()}
                db.execute('UPDATE preparations SET check_status=? WHERE id=?',
                           (json.dumps(dict(slot=slot,totals=counts,delta=delta)),row['id']))
            else:
                return ''
        return msg('lines.account_checks',**delta)

    # -- #968: a scheduled run revises its own plan ---------------------------------------------

    def own_running_row(self, job):
        """The preparation whose current slot ``job`` runs (``Preparations.owns_running``), or None."""
        preparation_id=prep.preparation_of((job or {}).get('request_key'))
        row=self.service.preparations.get(preparation_id) if preparation_id else None
        return row if row and prep.Preparations.owns_running(row,job) else None

    def line_run_day(self, job, now, db):
        """Use the slot's actual start, including for a run continued after midnight."""
        started=db.execute(
            "SELECT e.created FROM jobs j JOIN tool_events e ON e.job_id=j.id "
            "WHERE j.request_key=? AND e.tool='preparation' AND json_type(e.detail,'$.slot') IS NOT NULL "
            "ORDER BY e.id LIMIT 1", (prep.slot_key(job.get('request_key')),)).fetchone()
        return self.service.preparations.budget_day(started['created'] if started else now,db)

    def line_run_row(self, job):
        """#968 (#938 D1): the row of an owner-set-up line whose current run is ``job``, or None.

        A ``prepare`` row of an active line, not the line's periodic account, that the owner accepted
        or that was set up in a Work the owner typed (``LINE_RUN_ACCEPTED``).  Its own run may rewrite
        its goal and the line's open matters, then tell, marking the receipt if the run read outside content (#984).
        """
        row=self.own_running_row(job)
        if not (row and row['kind']==prep.KIND_PREPARE and row.get('line_id')
                and row.get('origin')!=prep.ORIGIN_LINE_ACCOUNT and row.get('accepted_by') in prep.LINE_RUN_ACCEPTED):
            return None
        brief=self.service.lines.current(row['line_id'])
        if brief is None or brief['state']!=el.STATE_ACTIVE:return None
        return row

    def steer_asked(self, job, change, standing=''):
        """#968: does the owner's steer into ``job`` ask for exactly ``change``?  Judged over those words only."""
        service=self.service
        words=service.owner_request_words(job)
        if not words:return False
        judged=service.decision_judge.explicit_line_change_request(words,change,standing or msg('lines.no_rules'),
                                                                   service.preparation_conversation(job),work_id=job['id'])
        return judged.outcome==JUDGMENT_YES

    def may_rewrite_own_goal(self, job, row, before, after):
        """#968: whether ``job``, the current run of ``row``, may rewrite its goal from ``before`` to ``after``.

        A run the owner steered may (``owner_steer_words``); after outside content only when the
        owner's words asked for exactly this. A qualifying owner-set-up line row may independently
        revise its own plan (``line_run_row``), including after outside content (#984).
        """
        service=self.service
        own=self.own_running_row(job)
        if not own or own['id']!=row['id'] or own['kind']!=prep.KIND_PREPARE:return False
        if self.line_run_row(job) is not None:return True
        if service.owner_steer_words(job):
            if not service.store.outside_content_sources(job['id']):return True
            # Every changed place, complete: what is judged is everything that would be saved.
            return self.steer_asked(job,'the scheduled work\'s own instruction, changed at these places:\n'
                                    +prep.hunks_text(prep.changed_hunks(before,after)))
        return False

    def own_line_authority(self, job, action, line_id):
        """#968: why a scheduled run may write its own line now: ``steer``, ``self`` (open matters) or None."""
        row=self.own_running_row(job)
        if not row or not row.get('line_id') or row['line_id']!=line_id:return None
        if self.service.owner_steer_words(job):
            return 'steer' if action in ('revise','stop') else None
        return 'self' if action=='revise' and self.line_run_row(job) else None

    #: #1849: how the judgment reads each cap a continue covers (Still's own words, never the AI's).
    CAP_NAMES={'loss_cap_day':'the day loss limit','loss_cap_cumulative':'the cumulative loss limit',
               'loss_unknown':'the loss limit whose loss cannot be measured now'}

    def continue_past_cap(self, job, line_id=None):
        """#1849 (D11, C17): the owner's own typed words continue past reached loss caps of standing delegations, today only.

        Still writes the whole proposed change (each delegation whose cap refuses now, its account, the cap and its
        limit, today's settlement day) and the existing explicit line-change judgment reads it against the owner's own
        message, as terms are confirmed (#1838).  The AI names at most the line whose ledger measures the caps, which
        only narrows the delegations shown.  A yes records the continue (``PaymentAuthority.continue_caps``): each row
        lifts exactly one delegation's one cap for its settlement day; no or unavailable refuses.  The delegations,
        their caps, every root and line stay as they are, and a later settlement day is capped again.

        With one refusing cap, the owner's generic "continue today" covers it.  With several (two delegations, or two
        caps of one), each ``(delegation, cap)`` pair is judged on its own against the owner's words, its text naming
        that delegation and account and listing the others; only the pairs the words name or clearly cover are lifted.
        """
        from . import owner_roots
        service=self.service
        brief=None
        if line_id:
            brief=service.lines.current(line_id) if isinstance(line_id,str) else None
            if brief is None:raise el.LineRefusal('line_not_found')
        authority=service.payment_authority
        with service.store.db() as db:
            # #1849 review: single or per-pair is decided from every refusing pair, never from the AI's line: a
            # named line only narrows which pairs are candidates, so it cannot turn a generic "continue" into one.
            caps,day=authority.cap_hold(db)
            named=[]
            for delegation,code,limit in caps:
                account,name=authority.cap_names(delegation,db)
                named.append(f"{self.CAP_NAMES[code]}"+(f' of {limit}' if limit is not None else '')
                             +f" of the standing delegation {name!r} on the account {account!r}")
        candidates=[index for index,(delegation,_code,_limit) in enumerate(caps)
                    if not line_id or delegation['line_id']==line_id]
        if not candidates:raise el.LineRefusal('cap_not_reached')
        # #1849: without a measurable settlement day there is no "today" to continue for.
        if day is None or day=='day:unknown':raise el.LineRefusal('cap_unmeasured')
        # #1849: the owner's message must be from the settlement day it continues: a call made later (a slow run, the
        # next day) never continues another day than the one the owner typed in.
        created=job.get('created')
        if not isinstance(created,(int,float)) or created<float(day.split(':',1)[1]):
            raise el.LineRefusal('cap_day_passed')
        words=service.owner_request_words(job)
        if not words:raise el.LineRefusal('cap_owner_only')
        rules=self.line_owner_rules(brief) if brief else msg('lines.no_rules')
        conversation=service.preparation_conversation(job)

        def judged(change):
            verdict=service.decision_judge.explicit_line_change_request(words,change,rules,conversation,work_id=job['id'])
            return verdict is not None and verdict.outcome==JUDGMENT_YES
        tail=('for today\'s settlement day only: new orders and changes through that account may be sent again today. '
              'The limit and the delegation stay unchanged, and the limit applies again from the next settlement day.')
        if len(caps)==1:
            # One refusing cap: the owner's generic "continue today" can only mean it.
            chosen=[(caps[0][0]['id'],caps[0][1])] if judged(f'continue past {named[0]}, {tail}') else []
        else:
            # #1849 review: several delegations' (or caps') limits refuse now.  Each is judged on its own, naming the
            # others, and only a pair the owner's words name or clearly cover is lifted: one generic "continue"
            # never lifts every account at once.
            chosen=[]
            for index in candidates:
                delegation,code,_limit=caps[index]
                others='; '.join(text for other,text in enumerate(named) if other!=index)
                change=(f'continue past {named[index]} only, {tail} Other limits also refuse now ({others}); they are '
                        'separate decisions. Answer yes only if the owner\'s words name this delegation, its account or '
                        'this limit, answer a notice in the conversation about this limit alone, or clearly cover every '
                        'limit listed; generic words that do not say which limit are not enough.')
                if judged(change):chosen.append((delegation['id'],code))
        if not chosen:raise el.LineRefusal('cap_owner_only')
        continued=authority.continue_caps(chosen,via=owner_roots.VIA_TYPED,source=job['id'],notice_at=created)
        if not continued:raise el.LineRefusal('cap_not_reached')
        lines=[]
        with service.store.db() as db:
            for root_id in dict.fromkeys(root for root,_code in continued):
                account,name=authority.cap_names(owner_roots.get(db,root_id),db)
                codes=[code for root,code in continued if root==root_id]
                lines.append(msg('owner_roots.cap_continued',account=account,delegation=name,
                                 caps=', '.join(msg('owner_roots.cap_which_'+code) for code in codes)))
        return {'continued':[{'delegation':root,'cap':code} for root,code in continued],'next_step':' '.join(lines)}

    def line_handler(self, job):
        """The ``entrusted_line`` handler bound to one Work (#798).

        ``list`` and ``read`` answer from the store.  ``open``, ``revise``, ``undo``, ``stop`` and
        ``restart`` are refused unless the owner's own typed message
        started this Work: a scheduled run, a continuation or a replayed turn cannot add a rule,
        widen a limit or resume a stopped line.  A rule change on a line that touched a
        money-marked connection is made only when the owner's message asks for exactly it.
        #968: a scheduled run may write its own line only (``own_line_authority``): revise or stop
        it as the owner's steer into the run asks, or, in a run of a line the owner set up, revise its open matters and send a separate notice.
        """
        service=self.service
        def refused(code,detail=''):
            return not_run(ToolError(msg('lines.refused_'+code,detail=detail) if detail else msg('lines.refused_'+code),code))
        def handle(args):
            if args.get('line'):args={**args,'line':el.line_id_of(args['line'])}
            action=args.get('action')
            try:
                # #1384: ``standing`` is the default, so it changes nothing on another action; ``today`` does.
                if args.get('rule_scope') not in (None,'','standing') and action!='revise':
                    raise el.LineRefusal('line_invalid_rule_scope',fields=('rule_scope','action'))
                if action=='list':return self.lines_listing()
                if action=='read':
                    # The mark is taken before the brief text is built (Codex P1 on #1823).
                    mark=service.lines.day_rule_mark(args['line']) if isinstance(args.get('line'),str) and args['line'] else None
                    result=self.line_read(args.get('line'))
                    self._record_line_read(job['id'],result,held=True,day_rule=mark)
                    return result
                if action in ('decide','settle','learn','read_back'):
                    line=args.get('line')
                    if not service.owner_typed_work(job):
                        own=self.own_running_row(job)
                        if not own or not own.get('line_id') or own['line_id']!=line:raise refused('unattended_run')
                    if not isinstance(line,str) or not line:
                        raise refused('line_not_found')
                    if action=='read_back':return self._line_read_back(job,line,args)
                    if service.lines.current(line) is None:raise refused('line_not_found')
                    decisions=LineDecisions(service.store,service.preparations.clock)
                    # #1370: the result names its line, so the Work's record of it is a Still record
                    # (``record_fact``) that a continuation carries forward instead of stopping on.
                    # #1564: the result names the bookkeeping kind, so a continuation can tell a decision record from a
                    # change to what the line does.
                    if action=='learn':return {**decisions.learn(line,job['id'],args),'line_id':line,'line_record':action}
                    return {**getattr(decisions,action)(line,job['id'],args,service._redact_known_secrets),'line_id':line,
                            'line_record':action}
                if action=='pace':
                    # #1830: only the owner's own typed message sets a line's pace; no run, continuation or replay does.
                    if not service.owner_typed_work(job):raise refused('unattended_run')
                    return self._line_pace(job,args)
                if action=='continue_past_cap':
                    # #1849 (D11, C17): only the owner's own typed message continues past a delegation's reached loss
                    # cap; no run, continuation, replay or the AI on its own does.
                    if not service.owner_typed_work(job):raise el.LineRefusal('cap_owner_only')
                    return self.continue_past_cap(job,args.get('line'))
                # #1838: terms are drafted by the owner's AI or the line's own run, confirmed only by the owner.
                if action in ('draft_terms','confirm_terms','continue_terms'):
                    return self.told_command(job,self.terms_service.handle(job,action,args))
                from .protective_orders import ACTIONS as protective_actions
                if action in protective_actions:
                    return self.protective_orders.handle(job, action, args)
                if action not in ('open','revise','undo','stop','restart'):raise el.LineRefusal('line_invalid_action')
                if service.owner_typed_work(job):
                    result=getattr(self,'_line_'+action)(job,args)
                    if action in ('open','restart','revise'):
                        # #1896: when the owner's own words entrust the line, its work gets one root here.
                        self.entrust_line_root(job,result.get('line_id') or args.get('line'))
                    return self.told_command(job,result)
                # #968: a scheduled run writes only its own line: as the owner's steer asks, or its open matters.
                authority=self.own_line_authority(job,action,args.get('line'))
                if authority is None:raise refused('unattended_run')
                if action=='revise':return self._line_revise(job,args,authority)
                return self._line_stop(job,args,steered=True)
            except el.LineConflict as exc:
                raise refused('line_version_conflict',str(exc.current_version)) from None
            except el.LineRefusal as exc:
                if getattr(exc,'message',None):
                    text=msg(exc.message,**exc.values)
                else:
                    # #1384: say what was sent for the argument(s) the refusal is about.
                    text=msg('lines.refused_'+exc.code)
                    fields=exc.fields or el.REFUSED_ARGUMENTS.get(exc.code)
                    if fields:text+=' '+el.sent_text(args,fields,service._redact_known_secrets)
                error=ToolError(text,exc.code)
                # #1660: only the owner's own words lift it; no other attempt can.
                if exc.code in el.OWNER_WORD_CODES:error.waits_for_owner=True
                raise not_run(error) from None
        return handle

    def _line_read_back(self, job, line, args):
        """#1361: record the owner's AI's report beside a connector send's claim; #1382: or beside a browser step's record."""
        from .agent_runtime import classify_effect_rows, effect_rows
        outcome=args.get('outcome')
        if outcome not in ('applied','not-applied','unknown'):raise el.LineRefusal('read_back_invalid_outcome')
        receipt=args.get('receipt')
        if not isinstance(receipt,str):raise el.LineRefusal('read_back_not_found')
        try:receipt=int(receipt)
        except ValueError:raise el.LineRefusal('read_back_not_found') from None
        service=self.service
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            service.store.require_read_checkpoint_writer(db)
            if service.lines.current(line,db) is None:raise el.LineRefusal('line_not_found')
            works,checks_ids=prep.line_effect_record_ids(db,line)
            rows=effect_rows(db,[*works,*checks_ids])
            try:observed,_=classify_effect_rows(rows)
            except (TypeError,ValueError):raise el.LineRefusal('read_back_not_found') from None
            evidence=dict(observed).get(receipt)
            if evidence is None and not any(row['id']==receipt for row in rows):
                return self._browser_read_back(db,job,works,receipt,outcome)
            if (not evidence or evidence.get('kind')=='api-slot' or evidence.get('resolution')
                    or evidence.get('effect') not in ('mutate','payment')):
                raise el.LineRefusal('read_back_not_found')
            sent=next((row for row in rows if row['id']==receipt and row['tool']=='connector_read'),None)
            if not sent:raise el.LineRefusal('read_back_not_found')
            permission=json.loads(sent['detail'])['permission_event']
            claim=db.execute("SELECT detail FROM tool_events WHERE id=? AND tool='connector_permission' AND status='allowed'",
                             (permission,)).fetchone()
            if not claim:raise el.LineRefusal('read_back_not_found')
            read=db.execute("SELECT id FROM tool_events WHERE job_id=? AND id>? AND tool='connector_read' AND status='succeeded' "
                            "AND json_extract(detail,'$.effect')='none' AND json_extract(detail,'$.evidence.engine')=? "
                            "AND json_extract(detail,'$.evidence.kind')=? AND json_extract(detail,'$.evidence.identity')=? "
                            "ORDER BY id DESC LIMIT 1",(job['id'],receipt,*(evidence.get(key) for key in ('engine','kind','identity')))).fetchone()
            if not read:raise el.LineRefusal('read_back_not_read')
            detail=json.loads(claim['detail'])
            read_back={'outcome':outcome,'at':float(service.preparations.clock()),'read_event':read['id'],'attributed_to':'owner-ai'}
            detail['evidence']['read_back']=read_back
            db.execute('UPDATE tool_events SET detail=? WHERE id=?',(json.dumps(detail,ensure_ascii=False),permission))
        return {'receipt':str(receipt),'read_back':read_back}

    def _browser_read_back(self, db, job, works, receipt, outcome):
        """#1382: the owner's AI's report on a browser change of this line, written on the step's own record.

        Accepted only for a succeeded browser step of one of the line's Works that changed something
        (``record_effect``), after this Work read the same page host in a browser call that changed nothing.
        Still checks the line, the host and the order; the outcome is the AI's claim, never Still's.
        """
        from .agent_runtime import EFFECT_CHANGED, EFFECT_NONE, browser_step_rows
        step=next((item for item in browser_step_rows(db,works) if item[0]==receipt and item[3]==EFFECT_CHANGED),None)
        if step is None:raise el.LineRefusal('read_back_not_found')
        _receipt,_work,_action,_effect,detail,host=step
        read=next((item for item in reversed(browser_step_rows(db,[job['id']],after=receipt))
                   if item[3]==EFFECT_NONE and host and item[5]==host),None)
        if read is None:raise el.LineRefusal('read_back_not_read')
        read_back={'outcome':outcome,'at':float(self.service.preparations.clock()),'read_event':read[0],'attributed_to':'owner-ai'}
        detail['evidence']={**(detail['evidence'] if isinstance(detail.get('evidence'),dict) else {}),'read_back':read_back}
        db.execute('UPDATE tool_events SET detail=? WHERE id=?',(json.dumps(detail,ensure_ascii=False),receipt))
        return {'receipt':str(receipt),'read_back':read_back}

    def _line_open(self, job, args):
        service=self.service
        rules=el.split_rules(args.get('rules'))
        days=el.whole_days(args.get('account_every_days'))
        brief=service.lines.open(job['id'],task=service._redact_known_secrets(args.get('task') or ''),
                                 title=service._redact_known_secrets(el.normalize_title(args.get('title'))),
                                 report_promise=service._redact_known_secrets(args.get('report_promise') or ''),
                                 rules=[chunk for rule in rules for chunk in el.rule_chunks(service._redact_known_secrets(rule))],
                                 open_matters=service._redact_known_secrets(args.get('open_matters') or ''),
                                 account_every_days=el.ACCOUNT_DAYS if days is None else days,
                                 rehearsal=bool(self.rehearsal_arg(args)))
        try:self.ensure_line_account(job,brief)
        except prep.PreparationRefusal as exc:LOG.warning('line account not scheduled id=%s code=%s',brief['line_id'],exc.code)
        untold=self.line_notice(job,el.NOTICE_OPENED,brief['line_id'],brief['version'])
        LOG.info('line opened id=%s work=%s',brief['line_id'],job['id'])
        return {**el.public_brief(brief),'next_step':msg('lines.opened_next',line=brief['line_id'])
                if not untold else msg('lines.opened_next_untold',line=brief['line_id'],text=untold)}

    def _line_revise(self, job, args, authority='owner'):
        """``authority``: ``owner`` (a Work the owner typed), ``steer`` (#968: a scheduled run the owner
        steered, judged against those words when the run read outside content; on a money line, after
        outside content, either is judged only on whether the change follows the owner's direction, #1435) or ``self`` (a line run's own open matters only, recorded with undo, not sent as a notice (#1228))."""
        service=self.service
        line_id=args.get('line')
        expected=self.read_version(job,args,'expected_version','version')
        rule=' '.join(service._redact_known_secrets(args.get('rule') or '').split())
        drop=el.whole_days(args.get('drop_rule'))
        changes={key:service._redact_known_secrets(args[key]) for key in ('task','report_promise','open_matters')
                 if isinstance(args.get(key),str) and args[key].strip()}
        if 'title' in args:
            changes['title']=service._redact_known_secrets(el.normalize_title(args['title']))
        days=el.whole_days(args.get('account_every_days'))
        rehearsal=self.rehearsal_arg(args)
        scope=args.get('rule_scope') or 'standing'
        if scope not in ('today','standing'):raise el.LineRefusal('line_invalid_rule_scope',fields=('rule_scope',))
        # #1249: on standing revise, ``rules`` is the complete replacement. On today revise it is today's additions.
        listed=None
        if args.get('rules') is not None:
            if rule or scope=='standing' and args.get('drop_rule') not in (None,''):
                raise el.LineRefusal('line_invalid_rules',fields=tuple(
                    key for key in ('rules','rule','drop_rule') if args.get(key) not in (None,'')))
            listed=[chunk for text in el.split_rules(args['rules'])
                    for chunk in el.rule_chunks(' '.join(service._redact_known_secrets(text).split()))]
        today_rules=(listed if listed is not None else el.rule_chunks(rule)) if scope=='today' else []
        append_rules=el.rule_chunks(rule) if scope=='standing' else []
        replace=listed if scope=='standing' else None
        if scope=='today' and not today_rules and set(changes)=={'open_matters'}:
            scope='standing'  # #2012: the open matters name no rule, so the rule's scope says nothing.
        if scope=='today' and not today_rules:
            raise el.LineRefusal('line_invalid_rule_scope',fields=('rule_scope','rule'))
        if scope=='today' and args.get('account_every_days') not in (None,'') and days is None:
            raise el.LineRefusal('line_invalid_account',fields=('account_every_days',))
        current=service.lines.current(line_id) if isinstance(line_id,str) and line_id else None
        if current is None:raise el.LineRefusal('line_not_found')
        if current['state']!=el.STATE_ACTIVE:raise el.LineRefusal('line_stopped')
        if drop is None and isinstance(args.get('drop_rule'),str) and args['drop_rule'].strip():
            # #2012: the rule named by its own words instead of its number.
            named=' '.join(service._redact_known_secrets(args['drop_rule']).split())
            numbers=[number for number,item in enumerate(current['rules'],1) if item['text']==named]
            drop=numbers[0] if len(numbers)==1 else None
        if args.get('drop_rule') not in (None,'') and not (drop and 1<=drop<=len(current['rules'])):
            raise el.LineRefusal('line_invalid_rules',fields=('drop_rule',),message='lines.drop_rule_number')
        if replace is not None and replace==[item['text'] for item in current['rules']]:replace=None
        if rehearsal is not None and rehearsal==current.get('rehearsal',False):rehearsal=None
        standing_change=bool(append_rules or drop or changes or days is not None or replace is not None or rehearsal is not None)
        if not (today_rules or standing_change):
            raise el.LineRefusal('line_nothing_to_change')
        ruled=bool(today_rules or append_rules or drop or replace is not None or set(changes)-{'open_matters'} or days is not None
                   or rehearsal is not None)
        # #1274 (owner decision 2026-11-28): only the owner takes a line out of rehearsal, in a Work the owner's
        # own message started and asking for exactly that; the AI or a run may only propose it.
        going_live=rehearsal is False
        if going_live and authority!='owner':raise el.LineRefusal('line_rehearsal_owner_only')
        if authority=='steer' and not ruled and self.line_run_row(job):
            authority='self'  # #984: open matters need no steer authority for a qualifying line run.
        if authority=='self' and ruled:
            raise not_run(ToolError(msg('lines.refused_run_open_matters_only'),'unattended_run'))
        # Owner decision 2026-12-01 (C17): a money line's rules change on the owner's direction like any
        # other line's.  The owner's chosen AI turns "trade more aggressively" into concrete rules itself;
        # the owner is not asked to restate them word for word.  Each payment still follows payment
        # autonomy or per-action approval, and every rule change is told with undo (#1227).
        money=ruled and self.line_touches_money(line_id)
        # C17 case 3: after outside content, a steered change, and an owner-typed Work's change to a money line,
        # must follow the owner's direction rather than that content (Codex review of #1437).  On a money line
        # that is all that is asked: the owner's AI may choose the concrete values.
        marked=(authority=='steer' or (authority=='owner' and money)) and bool(service.store.outside_content_sources(job['id']))
        if marked or going_live:
            change=el.change_text(current,append_rules=append_rules,drop=drop,changes=changes,days=days,
                                  replace=replace,rehearsal=rehearsal,today_rules=today_rules)
            judged=service.decision_judge.explicit_line_change_request(
                service.owner_request_words(job),change,self.line_owner_rules(current),service.preparation_conversation(job),work_id=job['id'],
                directed=money and not going_live)
            if judged.outcome!=JUDGMENT_YES:
                # #2085: which it was - the judgment's no, or no verdict at all - is logged (codes only, no
                # owner text) and decides what the worker is told; a check that could not run is not the
                # owner's words failing to ask, so the worker does not hand the rules back for restating.
                LOG.info('line change refused id=%s work=%s by=%s verdict=%s',line_id,job['id'],authority,judged.outcome)
                code='line_rehearsal_owner_only' if going_live else 'line_change_needs_owner'
                raise el.LineRefusal(code,message=None if judged.outcome==JUDGMENT_NO else 'lines.refused_owner_check_unavailable')
        now=service.preparations.clock()
        day=service.preparations.budget_day(now)
        # Keep the owner turn the rule came from, whether typed or steered.
        source=service.owner_steer_words(job)[-1][0] if authority=='steer' else job['id']
        added={}
        def withdraw(db):
            checks.clear_line_plans(service.store,db,line_id)
            added['mark']=service.lines.day_rule_mark(line_id,db=db)

        def update(brief):
            if replace is not None:
                kept={item['text']:item for item in brief['rules']}
                # An unchanged rule keeps the owner turn it came from; a new one records this turn.
                rules=[kept.get(text) or {'text':text,'from':source,'at':now} for text in replace]
            else:
                rules=[item for number,item in enumerate(brief['rules'],1) if number!=drop]
            rules.extend({'text':text,'from':source,'at':now} for text in append_rules)
            updated={**brief,**changes,'rules':rules,
                     **({'account_every_days':days} if days is not None else {}),
                     **({'rehearsal':rehearsal} if rehearsal is not None else {})}
            # A run that repeats the existing text keeps its original provenance.
            if 'open_matters' in changes and (authority=='owner' or
                    ' '.join(changes['open_matters'].split())!=brief['open_matters']):
                updated['open_matters_run_day']=run_day
            return updated
        # The plan version and before/after receipt commit together, even for withheld reports.
        own_row=self.own_running_row(job) if authority!='owner' and not ruled else None
        if authority!='owner' and not ruled and own_row is None:
            raise not_run(ToolError(msg('lines.refused_unattended_run'),'unattended_run'))
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            service.store.require_read_checkpoint_writer(db)
            run_day=self.line_run_day(job,now,db) if 'open_matters' in changes and authority!='owner' else None
            # The day's additions come first. Both changes roll back if either fails validation or the version fence.
            if today_rules:
                brief,today_rules=service.lines.add_day_rule(
                    line_id,job['id'],expected,day,[{'text':text,'from':source,'at':now} for text in today_rules],
                    on_added=withdraw,db=db)
            if standing_change:
                before,after=service.lines.write(line_id,job['id'],expected,'rule' if append_rules else 'revised',update,db=db)
            else:
                before=after=brief
            if not added and authority!='self' and after['version']!=before['version']:
                checks.clear_line_plans(service.store,db,line_id)
            if own_row and after['version']!=before['version']:
                event={'target':'lines.open_matters','line_id':line_id,'version':after['version'],
                       'before':{'open_matters':before['open_matters']},
                       'after':{'open_matters':after['open_matters']},
                       'outside_content':bool(db.execute('SELECT 1 FROM work_intake_sources WHERE job_id=? LIMIT 1',
                                                         (job['id'],)).fetchone())}
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (job['id'],'line_self_change','succeeded',json.dumps(event),now))
        if days is not None and days!=before['account_every_days']:self.retime_line_account(before,after)
        changed=after['version']!=before['version']
        if authority!='owner' and (changed or added) and (self.line_version_read(job['id']) or (None,))[0]==line_id:
            # A standing-only result shows no day rules, so keep the previous day-rule mark.
            seen=added.get('mark') if added else (self._line_read(job['id']) or {}).get('day_rule')
            self._record_line_read(job['id'],after,day_rule=seen if isinstance(seen,int) else None)
        # #1227: any change to the rules is told (a dropped rule too), once per owner Work.
        restated=changed and [item['text'] for item in before['rules']]!=[item['text'] for item in after['rules']]
        untold=self.line_rule_notice(job,line_id,after['version'],in_reply=True) if restated else ''
        LOG.info('line revised id=%s version=%s work=%s rule=%s by=%s',line_id,after['version'],job['id'],restated,authority)
        result={**el.public_brief(after,day=day),'restated':restated,'money_rules':money,
                'next_step':self.told(msg('lines.revised_quiet_next' if not restated else
                                       'lines.revised_in_reply_next' if untold is None else 'lines.revised_next'),untold)}
        if scope=='today':
            next_step=msg('lines.today_rule_saved',date=day)
            if standing_change:next_step+=' '+result['next_step']
            result.update(today_rules=today_rules,day=day,next_step=next_step)
        if authority=='self' and changed:
            # #1228: the worker receives the receipt and undo version even when the report is withheld.
            result.update(open_matters_before=before['open_matters'], outside_content=event['outside_content'],
                          next_step=msg('lines.self_revised_next',version=after['version']))
        return result

    @staticmethod
    def rehearsal_arg(args):
        """#1274: the ``rehearsal`` argument as True, False or None (not given); anything else is refused."""
        value=args.get('rehearsal')
        if value in (None,''):return None
        if isinstance(value,bool):return value
        if isinstance(value,str) and value.strip().lower() in ('true','false'):return value.strip().lower()=='true'
        raise el.LineRefusal('line_invalid_rehearsal')

    def read_version(self, job, args, name, other):
        """Read either version spelling, or use this Work's last read of the target line."""
        field=name if args.get(name) not in (None,'') or args.get(other) in (None,'') else other
        value=args.get(field)
        if value in (None,'') and args.get('line'):
            read=self._line_read(job['id'],line_id=args['line'])
            value=read.get('version') if read else None
        version=el.whole_days(value)
        if version is None:raise el.LineRefusal('line_version_required',fields=(field,))
        return version

    def _line_undo(self, job, args):
        version=self.read_version(job,args,'version','expected_version')
        after=self.undo_line_version(args.get('line'),version,job['id'])
        day=self.service.preparations.budget_day(self.service.preparations.clock())
        return {**el.public_brief(after,day=day),'next_step':msg('lines.undone_next')}

    def _line_stop(self, job, args, *, steered=False):
        service=self.service
        line_id=args.get('line')
        scope=args.get('scope','work')
        if scope not in ('work','line'):raise el.LineRefusal('line_invalid_scope')
        current=service.lines.current(line_id) if isinstance(line_id,str) else None
        if current is None:raise el.LineRefusal('line_not_found')
        if steered and service.store.outside_content_sources(job['id']):
            change=('end this entrusted mission and stop everything under it' if scope=='line' else
                    'stop the current work and pending runs while keeping this entrusted mission active')
            if not self.steer_asked(job,f"{change} on {el.line_name(current)!r}. Task: {current['task']}",
                                    self.line_owner_rules(current)):
                raise el.LineRefusal('line_change_needs_owner')
        # #1542: what this stop cancels, read before it runs, so the reply can name it and the worker can restore
        # a run the owner did not mean to stop (a later day's run when the owner ended only today).
        with service.store.db() as db:
            pending=[row for row in self.line_rows(line_id,db) if row['state'] in prep.ACTIVE_STATES]
        after,changed=self.stop_line(line_id,job['id'],end_line=scope=='line')
        kind,next_key=(el.NOTICE_STOPPED,'lines.stopped_next') if scope=='line' else (
            el.NOTICE_WORK_STOPPED,'lines.work_stopped_next' if after['state']==el.STATE_ACTIVE else 'lines.refused_line_stopped')
        untold=self.line_notice(job,kind,line_id,after['version']) if changed else ''
        # #1252: stopping cancels what has not started; it neither undoes nor confirms a change already sent.
        # Said after ``told``, which replaces the next step when Still could not send the notice itself.
        effects=self.line_effects(line_id)
        next_step=self.told(msg(next_key),untold)
        # #1838: with confirmed terms, unwinding what is open is asked, never assumed.
        unwind=self.terms_service.stop_note(line_id)
        if unwind:next_step+=' '+unwind
        if effects['unconfirmed']:
            next_step+=' '+msg('lines.stopped_unconfirmed',count=effects['unconfirmed'])
        day=service.preparations.budget_day(service.preparations.clock())
        result={**el.public_brief(after,day=day),'scope':scope,'changed':changed,'effects':effects}
        if changed and pending and scope=='work':
            result['cancelled']=[{'preparation_id':row['id'],'title':prep.owner_title(row),
                                  'next_run':prep.local_text(row['due_at'],row['timezone'])} for row in pending][:12]
            next_step+=' '+msg('lines.stop_cancelled_all')
        if scope=='line' and changed and not steered:
            # #1272: the line promised a report at its end; the owner's AI that ended it gives that report in this
            # reply, from what the periodic account reads (the brief, the line's outcomes, its recorded changes).
            # No new run: a stopped line's rows stay stopped and nothing more is carried out.  A run of the line
            # that stops it on the owner's steer is a run of a stopped line, whose reply is not delivered.
            result['closing_account']=self.line_closing_account(after)
            next_step+=' '+msg('lines.stopped_report')
        return {**result,'next_step':next_step}

    def line_closing_account(self, brief):
        """#1272: the facts of a line's closing report: its brief, its outcomes and its recorded changes."""
        outcomes=self.line_outcomes(brief['line_id'])
        text=self.current_line_text(brief)+'\n'+el.outcomes_text(outcomes,self.service.home_zone())
        effects=self.line_effects_text(self.line_effects(brief['line_id']),account=True)
        versions=self.line_versions_text(self.line_versions(brief['line_id']),self.service.home_zone())
        return text+''.join('\n'+part for part in (effects,versions) if part)

    def _line_restart(self, job, args):
        service=self.service
        line_id=args.get('line')
        current=service.lines.current(line_id) if isinstance(line_id,str) and line_id else None
        if current is None:raise el.LineRefusal('line_not_found')
        after=service.lines.restart(line_id,job['id'])
        if service.lines.provenance(line_id).get('by')=='look-back':
            # The owner's act is an announcement even when the already-active brief did not change.
            with service.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                service.store.require_read_checkpoint_writer(db)
                if not db.execute("SELECT 1 FROM tool_events WHERE job_id=? AND tool='line_restarted' "
                                  "AND json_extract(detail,'$.line_id')=?",(job['id'],line_id)).fetchone():
                    db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                               (job['id'],'line_restarted','succeeded',json.dumps({'line_id':line_id,'version':after['version']}),
                                service.preparations.clock()))
        try:
            if service.lines.provenance(line_id).get('by')=='look-back':
                self.start_announced_lines(service.preparations.clock(),line_id=line_id)
                if any(row.get('origin')!=prep.ORIGIN_LINE_ACCOUNT for row in self.line_rows(line_id)):
                    self.ensure_line_account(job,after,accepted_by=prep.ACCEPTED_DREAM)
            else:self.ensure_line_account(job,after)
        except prep.PreparationRefusal as exc:LOG.warning('line account not scheduled id=%s code=%s',line_id,exc.code)
        day=service.preparations.budget_day(service.preparations.clock())
        return {**el.public_brief(after,day=day),'next_step':msg('lines.restarted_next',line=line_id)}

    def line_run_input(self, job, row):
        """What a run of a line reads with its request: the current brief and the line's earlier outcomes.

        The version read is recorded once per Work (Evidence), so a later change can reach the run's
        next step (``line_note``) and a reply can be checked against the rules it was given.
        """
        service=self.service
        brief=service.lines.current(row['line_id'])
        if brief is None:raise el.LineRefusal('line_unreadable')
        self._record_line_read(job['id'],brief)
        outcomes=self.line_outcomes(row['line_id'],exclude=job['id'])
        if row.get('origin')==prep.ORIGIN_LINE_ACCOUNT:
            lead=msg('lines.account_input')
            with service.store.db() as db:
                live=service.preparations.line_has_live_work(db,row['line_id'])
                closing=not live and not service.preparations.line_period_runs(db,row['line_id'])
            # #1299: with no work left the account ends after this run, so it is the closing one.
            if closing:lead+='\n'+msg('lines.account_closing')
            # #1992: the confirmed period runs on, so the account says that nothing is scheduled instead of ending.
            elif not live:lead+='\n'+msg('lines.account_idle')
            pieces=self.line_pieces_account(row,job)
            if pieces:lead+='\n'+pieces
            check_counts=self.line_checks_account(row,job)
            if check_counts:lead+='\n'+check_counts
            effects=self.line_effects_text(self.line_effects(row['line_id']),account=True)
            if effects:lead+='\n'+effects
            # #1333: and how each strategy version did, so the report can compare them from the records.
            versions=self.line_versions_text(self.line_versions(row['line_id'],exclude=job['id']),row.get('timezone'))
            if versions:lead+='\n'+versions
        else:
            lead=msg('lines.run_input')
            # #938 (D2): a run that may continue its line in pieces is told how, in one general sentence.
            if brief['state']==el.STATE_ACTIVE:
                if self.piece_parent(job) is not None:
                    with service.store.db() as db:
                        left=service.preparations.pieces_left_today(db,row['line_id'],service.preparations.clock())
                    lead+='\n'+msg('lines.piece_guidance',line=row['line_id'],minutes=prep.PIECE_LEAD_SECONDS//60,
                                   left=left,maximum=prep.LINE_PIECES_PER_DAY)
                note=self.line_schedule_note(brief,row)
                if note:lead+='\n'+note
                lead+=self.plan_execute_note(row)
                # #1830: what the line's earlier run loaded and read, as facts; or what changed since (a deep run).
                carried=self.line_carry_note(job,row,brief)
                if carried:lead+='\n'+carried
            # #1252: a run that continues the line reconciles an open change before acting again.
            effects=self.line_effects_text(self.line_effects(row['line_id']))
            if effects:lead+='\n'+effects
            idle=self.row_nothing_sent(row,job)
            if idle:lead+='\n'+msg('lines.row_nothing_sent',runs=idle)
        clock=service.preparations.clock
        recall=LineDecisions(service.store,clock).recall_text(row['line_id'],as_of=clock())
        # #1838: the line's terms as judgment and reporting criteria; an account run is also their review.
        terms=self.terms_service.run_text(job,row)
        if terms:lead+='\n'+terms
        # #1831: the ledger's settled days and cumulative change; an account run also reads progress against the terms.
        ledger=self.ledger_service.run_text(job,row)
        if ledger:lead+='\n'+ledger
        # #1833: the line's workspace (and, once, what Still repaired in it).
        if brief['state']==el.STATE_ACTIVE:
            from .line_workspace import run_text as workspace_text
            workspace=workspace_text(service.store,row['line_id'],job['id'])
            if workspace:lead+='\n'+workspace
        return lead+'\n'+self.current_line_text(brief)+'\n'+el.outcomes_text(outcomes,row.get('timezone'))+'\n'+recall

    def line_carry(self, job, row, brief=None):
        """#1830: what this routine run of a line can carry from the line's earlier finished runs.

        ``{'previous': Work or None, 'loads': [(skill, same|newer|gone)], 'settings': [category], 'changes': [label]}``,
        from Still's own records only: the earlier runs' ``skill_load`` and ``settings_read`` events (ids, versions
        and categories, never a skill's text) and the brief version the previous run read.  ``changes`` lists what
        makes this run a deep one: no earlier finished run with a recorded brief read, a changed task or standing
        rule, a day rule recorded since the previous run read the brief, or a newer installed version of a method
        it loaded.
        """
        service=self.service
        line_id=row.get('line_id')
        first={'previous':None,'loads':[],'settings':[],'changes':[line_pace.CHANGE_FIRST]}
        if not line_id or row.get('origin')==prep.ORIGIN_LINE_ACCOUNT:return first
        brief=brief or service.lines.readable(line_id)
        if brief is None:return first
        finished=tuple(sorted(ws.DELIVERED_RESULT))
        marks=','.join('?'*len(finished))
        with service.store.db() as db:
            candidates=[dict(item) for item in db.execute(
                f"SELECT id,request_key,created FROM jobs WHERE id<>? AND created<=? AND status IN ({marks}) "
                f"AND ({prep.line_works_sql('request_key')}) ORDER BY created DESC,rowid DESC LIMIT 10",
                (job['id'],job.get('created') or float('inf'),*finished,line_id))]
            previous=None
            for item in candidates:
                lineage=prep.preparation_lineage(db,prep.preparation_of(item['request_key']))
                if lineage is not None and dict(lineage).get('origin')!=prep.ORIGIN_LINE_ACCOUNT:
                    previous=item
                    break
            if previous is None:return first
            read=db.execute('SELECT id,detail FROM tool_events WHERE job_id=? AND tool=? ORDER BY id DESC LIMIT 1',
                            (previous['id'],el.READ_EVENT)).fetchone()
            events=db.execute(
                "SELECT e.tool,e.detail FROM tool_events e JOIN jobs j ON j.id=e.job_id "
                "WHERE e.tool IN ('skill_load','settings_read') AND e.status='succeeded' "
                f"AND j.id<>? AND j.status IN ({marks}) AND ({prep.line_works_sql('j.request_key')}) "
                "ORDER BY e.id DESC LIMIT ?",
                (job['id'],*finished,line_id,line_pace.CARRY_EVENTS)).fetchall()
            day_rule=read is not None and db.execute(
                "SELECT 1 FROM tool_events WHERE tool=? AND status='succeeded' "
                "AND json_extract(detail,'$.line_id')=? AND id>? LIMIT 1",
                (el.DAY_RULE_EVENT,line_id,read['id'])).fetchone() is not None
        changes=[]
        version=line_pace.evidence(read['detail']).get('version') if read is not None else None
        earlier=service.lines.version(line_id,version) if isinstance(version,int) and not isinstance(version,bool) else None
        def method(value):
            return value['task'],[rule['text'] for rule in value['rules']]
        if earlier is None:changes.append(line_pace.CHANGE_FIRST)
        elif method(earlier)!=method(brief):changes.append(line_pace.CHANGE_RULES)
        if day_rule:changes.append(line_pace.CHANGE_DAY_RULE)
        loaded,categories={},[]
        for event in events:
            detail=line_pace.evidence(event['detail'])
            if event['tool']=='skill_load':
                skill=detail.get('skill')
                if isinstance(skill,str) and skill and detail.get('part')!='header' and skill not in loaded:
                    loaded[skill]=detail.get('digest')
            else:
                category=detail.get('category')
                if isinstance(category,str) and category and category not in categories:
                    categories.append(category)
        binding=service.skill_binding() if loaded else None
        current={skill:entry.get('digest') for skill,entry in (getattr(binding,'entries',None) or {}).items()}
        loads=[(skill,'gone' if skill not in current else 'same' if current[skill]==digest else 'newer')
               for skill,digest in sorted(loaded.items())]
        if any(state=='newer' for _skill,state in loads):changes.append(line_pace.CHANGE_METHOD_VERSION)
        return {'previous':previous,'loads':loads,'settings':sorted(categories),'changes':changes}

    def line_carry_note(self, job, row, brief=None):
        """#1830: the run's carried-forward facts, or a deep run's note naming what changed; '' when none apply."""
        try:
            carry=self.line_carry(job,row,brief)
        except Exception as exc:  # noqa: BLE001 - a run without the note works as before
            LOG.warning('line carry unavailable job=%s kind=%s',job.get('id'),type(exc).__name__)
            return ''
        if carry['previous'] is None:return ''
        if carry['changes']:
            return line_pace.DEEP_NOTE.format(changes=', '.join(carry['changes']))
        # #2036: while the row keeps sending nothing, the run reads its methods again instead of being told it need not.
        text=line_pace.REVIEW_NOTE if self.row_nothing_sent(row,job) else line_pace.carry_text(
            prep.local_text(carry['previous']['created'],row.get('timezone')),carry['loads'],carry['settings'])
        pace=line_pace.pace_of(self.service.store,row.get('line_id'))
        if pace and pace.get('seconds'):
            text=(text+'\n' if text else '')+line_pace.PACE_NOTE.format(seconds=pace['seconds'])
        return text

    def line_pace_for(self, job):
        """#1830: the owner-stated pace of the routine run ``job``, or None.

        Only a run of a line's work row (not its periodic account), only when the owner set a pace for that
        line, and only when nothing in the line's method changed since its last finished run (``line_carry``):
        a deep run plans as before.  Never authority: it names only a model, an effort and a time budget.
        """
        service=self.service
        preparation_id=prep.preparation_of((job or {}).get('request_key'))
        if not preparation_id:return None
        row=service.preparations.get(preparation_id)
        if not row or not row.get('line_id') or row.get('origin')==prep.ORIGIN_LINE_ACCOUNT:return None
        pace=line_pace.pace_of(service.store,row['line_id'])
        if not pace:return None
        try:
            if self.line_carry(job,row)['changes']:return None
        except Exception:  # noqa: BLE001 - an unreadable record makes a deep run, never a paced one
            return None
        return pace

    def line_rules_for(self, job):
        """#1990: the owner's current rules of the line ``job`` is a work run of, one per line, for its plan; '' otherwise."""
        service=self.service
        preparation_id=prep.preparation_of((job or {}).get('request_key'))
        try:
            row=service.preparations.get(preparation_id) if preparation_id else None
            if not row or not row.get('line_id') or row.get('origin')==prep.ORIGIN_LINE_ACCOUNT:return ''
            brief=service.lines.current(row['line_id'])
            if not brief or brief['state']!=el.STATE_ACTIVE:return ''
            day=service.preparations.budget_day(service.preparations.clock())
            rules=[rule['text'] for rule in (*brief['rules'],*service.lines.day_rules(row['line_id'],day))]
        except Exception:  # noqa: BLE001 - an unreadable brief plans as before
            LOG.info('line rules unavailable for the plan job=%s',(job or {}).get('id'))
            return ''
        return '\n'.join('- '+' '.join(text.split()) for text in rules)

    def _line_pace(self, job, args):
        """#1830: set or clear a line's pace in a Work the owner's own typed message started (the caller checked)."""
        service=self.service
        line=args.get('line')
        if not isinstance(line,str) or not line or service.lines.current(line) is None:
            raise el.LineRefusal('line_not_found')
        try:
            pace=line_pace.validate(args.get('pace_model'),args.get('pace_effort'),args.get('pace_seconds'))
        except line_pace.PaceRefusal as exc:
            raise el.LineRefusal(exc.code,fields=('pace_model','pace_effort','pace_seconds')) from None
        line_pace.write(service.store,line,pace,work_id=job['id'],now=service.preparations.clock())
        return {'line_id':line,'pace':pace,'changed':True}

    def plan_execute_note(self, row):
        """#1253: a line that acts on time between runs is told the plan-then-execute split, whatever the owner's words.

        It applies to a row that can address a check, or one that repeats within ``prep.PLAN_EXECUTE_SECONDS`` on a
        line with no check yet. #2187: only checks ``update_check_state`` accepts from this row are named; a check
        on a row of its own does its work without this row's plan, so nothing is said about it.
        Generic (C16): it names no task; it only points at the host's own check and plan handoff.
        """
        service=self.service
        if not row.get('line_id'):targets=line_checks=[]
        else:
            targets=service.condition_checks.state_targets(row['id'])
            line_checks=targets or [item for item in self.line_rows(row['line_id'])
                                    if item.get('check_spec') and item['state'] in (prep.STATE_SCHEDULED,prep.STATE_RUNNING)]
        frequent=bool(row.get('every_seconds')) and row['every_seconds']<=prep.PLAN_EXECUTE_SECONDS
        if not targets and (line_checks or not frequent):return ''
        text='\n'+msg('lines.plan_execute_guidance',minutes=max(1,(row.get('every_seconds') or 300)//60),edit=json.dumps({'id':row['id'],'check':'...'}))
        if targets:text+='\n'+msg('lines.plan_execute_checks',targets=json.dumps(targets))
        return text

    def current_line_text(self, brief):
        service=self.service
        day=service.preparations.budget_day(service.preparations.clock())
        day_rules=[rule['text'] for rule in service.lines.day_rules(brief['line_id'],day)]
        return el.brief_text(brief,day=day,day_rules=day_rules,
                             past_day_rules=service.lines.past_day_rules(brief['line_id'],day),matters_at=self.matters_at(brief))

    def matters_at(self, brief):
        """#2018: when the line's open matters were written, as the owner's local time; '' when there is none."""
        at=self.service.lines.matters_saved(brief['line_id']) if brief['open_matters'] else None
        return prep.local_text(at,self.service.home_zone()) if at else ''

    def record_line_judgment_reads(self, work_id, text):
        """Record only briefs retained in the bounded block, after its call went out."""
        for brief in json.loads(text or '{}').get('lines',[]):
            # The block was built earlier with no mark: any day rule counts as unread (Codex P1 on #1823).
            self._record_line_read(work_id,brief,once=True,day_rule=None)

    def record_plan_line_reads(self, work_id, rows, request):
        """A prepared history is not a read until a worker receives that exact block."""
        try:
            for row in rows:
                text=row.get('line_judgment_input')
                if text and self.service._redact_known_secrets(text) in request:
                    self.record_line_judgment_reads(work_id,text)
        except Exception as exc:  # noqa: BLE001 - the audit record must not fail or mask the run's own outcome
            LOG.warning('line read record failed work=%s kind=%s',work_id,type(exc).__name__)

    def _record_line_read(self, work_id, brief, *, once=False, held=False, day_rule=CURRENT_MARK):
        """Record that ``work_id`` was given ``brief``.

        ``day_rule`` is the day-rule mark (``EntrustedLines.day_rule_mark``) taken no later than the day rules in
        the text the Work was given; ``line_note`` compares it, since a day rule writes no version.  The default
        takes it now, which is right only when the text is built after this call; a caller whose text was
        built earlier passes the mark it took before building it, or None when it has none (then any day rule
        counts as unread, so the next step is told the current brief: an extra note, never a missed rule).
        """
        evidence={'line_id':brief['line_id'],'version':brief['version']}
        if held:
            terms=brief.get('terms') or {}
            latest=terms.get('pending') or terms.get('running') or {}
            evidence.update(held=True,terms_version=latest.get('version',0))
        with self.service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.service.store.require_read_checkpoint_writer(db)
            if once and db.execute(
                    "SELECT 1 FROM tool_events WHERE job_id=? AND tool=? AND "
                    "COALESCE(json_extract(detail,'$.evidence.line_id'),json_extract(detail,'$.line_id'))=? LIMIT 1",
                    (work_id,el.READ_EVENT,brief['line_id'])).fetchone():return
            mark=self.service.lines.day_rule_mark(brief['line_id'],db=db) if day_rule is CURRENT_MARK else day_rule
            if isinstance(mark,int) and mark:evidence['day_rule']=mark
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       # #802: as Evidence, so the information-use audit lists the line the run was given.
                       (work_id,el.READ_EVENT,'succeeded',json.dumps({'evidence':evidence}),
                        self.service.preparations.clock()))

    def held_line(self, work_id):
        """#1169: the active line this Work itself read through ``entrusted_line``, or None.

        Only the model's own read counts, not a brief a run was handed; the line's subject is never read.
        """
        with self.service.store.db() as db:
            rows=db.execute('SELECT detail FROM tool_events WHERE job_id=? AND tool=? ORDER BY id DESC',(work_id,el.READ_EVENT)).fetchall()
        for row in rows:
            try:read=json.loads(row['detail']).get('evidence') or {}
            except (TypeError,ValueError,AttributeError):continue
            if not isinstance(read,dict):continue
            if read.get('held') and read.get('line_id'):
                brief=self.service.lines.readable(read['line_id'])
                if brief and brief['state']==el.STATE_ACTIVE:return read['line_id']
        return None

    def _line_read(self, work_id, *, line_id=None, db=None, terms=False):
        """The newest recorded read, optionally for one line and including its terms version."""
        if db is None:
            with self.service.store.db() as db:
                return self._line_read(work_id,line_id=line_id,db=db,terms=terms)
        filters,params=[],[work_id,el.READ_EVENT]
        if line_id is not None:
            filters.append("AND COALESCE(json_extract(detail,'$.evidence.line_id'),json_extract(detail,'$.line_id'))=?")
            params.append(line_id)
        if terms:
            filters.append("AND json_type(detail,'$.evidence.terms_version')='integer'")
        row=db.execute('SELECT detail FROM tool_events WHERE job_id=? AND tool=? '+ ' '.join(filters)
                       +' ORDER BY id DESC LIMIT 1',params).fetchone()
        if row is None:return None
        detail=json.loads(row['detail'])
        # A read recorded before #802 kept its fields at the top level.
        return detail.get('evidence') if isinstance(detail.get('evidence'),dict) else detail

    def line_version_read(self, work_id):
        """The newest brief version this Work recorded reading, as ``(line_id, version)``, or None."""
        read=self._line_read(work_id)
        return (read.get('line_id'),read.get('version')) if read is not None else None

    def line_note(self, job):
        """A changed brief for a running line's next step, once per change, or None.

        A change is a new brief version or a day rule recorded after the read: a today-only rule (a limit
        or condition for today) writes no version, and a run in flight must still act under it.
        A stop needs no note: the run's own stop check ends it (``run_refusal``).
        """
        service=self.service
        try:
            read=self._line_read(job['id'])
            if not read or not read.get('line_id'):return None
            brief=service.lines.current(read['line_id'])
            if brief is None or brief['state']!=el.STATE_ACTIVE:return None
            # A read without a mark saw no day rule (none existed, or it was recorded before the mark).
            day_rule=read.get('day_rule') if isinstance(read.get('day_rule'),int) else 0
            if brief['version']==read.get('version') and service.lines.day_rule_mark(brief['line_id'])<=day_rule:
                return None
            self._record_line_read(job['id'],brief)
            return msg('lines.changed_during_run')+'\n'+self.current_line_text(brief)
        except Exception:
            LOG.info('line note unavailable job=%s',job.get('id'))
            return None

    def lines_index(self, job):
        """The one-line index of the owner's active lines for a Work the owner started, or '' (#798, #937).

        Each line's ref, task sentence and whether it has nothing scheduled: relevance is the AI's
        judgment, and it reads the brief and outcomes with ``entrusted_line`` read.  Since #937 it
        rides in the current context, so the plan and the outcome judgment read it too.  Look-back
        lines not yet announced are left out; stored secrets are redacted before any cut.
        """
        service=self.service
        if service.unattended_work(job):return ''
        try:
            active=[{**brief,'nothing_scheduled':not self.line_has_pending_work(brief['line_id'])}
                    for brief in service.lines.lines() if brief['state']==el.STATE_ACTIVE and not self.waiting_line(brief)]
            return el.held_text(active,service._redact_known_secrets)
        except Exception:
            LOG.info('lines index unavailable job=%s',job.get('id'))
            return ''

    def line_notice_text(self, notification):
        """The text of one queued line notice, or None when it no longer applies."""
        service=self.service
        kind=notification['kind']
        fingerprint=str(notification.get('fingerprint') or '')
        if kind.startswith(el.NOTICE_TERMS):return self.terms_service.notice_text(notification)
        if kind.startswith(el.NOTICE_TERMS_APPLIED):return self.terms_service.applied_notice_text(notification)
        if kind.startswith(el.NOTICE_PROTECTIVE):return self.protective_orders.notice_text(notification)
        if kind.startswith(el.NOTICE_ENTRUSTED):
            parts=fingerprint.split(':',2)
            if len(parts)!=3 or not parts[1].isdigit():return None
            line_id,brief_version,end=parts
            brief=service.lines.version(line_id,brief_version)
            if brief is None:return None
            try:deadline=datetime.fromisoformat(end)
            except ValueError:return None
            return self.today_notice_text(brief,deadline.timestamp(),notification.get('job_id'))
        line_id,_sep,version=fingerprint.partition(':')
        rule_notice=kind.startswith(el.NOTICE_RULE)
        versions=el.rule_notice_range(version) if rule_notice else None
        brief=service.lines.readable(line_id)
        if brief is None or not (versions if rule_notice else version.isdecimal()):return None
        name=el.line_name(brief,service._redact_known_secrets)
        if kind.startswith(el.NOTICE_OPENED):
            if brief['state']!=el.STATE_ACTIVE:return None
            provenance=service.lines.provenance(line_id)
            if provenance.get('by')=='look-back':
                return service._redact_known_secrets(msg('lines.stood_announced',task=name,promise=brief['report_promise'],
                                                        days=provenance['evidence']['days']))
            return service._redact_known_secrets(msg('lines.announced',task=name,promise=brief['report_promise']))
        if rule_notice:
            # #1227: what changed, never the whole list; told while each change is still in force
            # (a later change or an undo may have reverted it).  On a money line (C17 case 2) each
            # changed rule carries the owner's own words it came from.
            current={item['text'] for item in brief['rules']}
            # Each side is checked against the rules now in force, and only what still holds is told:
            # a replaced rule another Work put back is not told as removed (Codex review of #1232).
            held=lambda rule:rule if rule and rule['text'] in current else None
            gone=lambda rule:rule if rule and rule['text'] not in current else None
            changes=[(gone(before),held(after)) for before,after in self.rule_changes(line_id,*versions)]
            changes=[change for change in changes if change!=(None,None)]
            if not changes:return None
            money=self.line_touches_money(line_id)
            lang=owner_language(service.store,notification.get('job_id')) or 'ko'
            lines=[msg('lines.rules_changed',lang,title=name)]
            # #1256: a rewrite (new rules in place of two or more removed ones) tells the removed
            # rules by count; Undo still restores them.  A pure removal still names each rule.
            dropped=[before for before,after in changes if after is None]
            rewrite=len(dropped)>=2 and len(dropped)<len(changes)
            words={id(after):self.rule_words(after,lang) for _before,after in changes if money and after is not None}
            # Words shared by every changed rule (one owner message) are quoted once, after the list.
            shared=next(iter(words.values())) if len(words)>=2 and len(set(words.values()))==1 else None
            for before,after in changes:
                if before is None:
                    line=msg('lines.rule_added',lang,rule=self.rule_text(after,lang))
                elif after is None:
                    if rewrite:continue
                    line=msg('lines.rule_dropped',lang,rule=self.rule_text(before,lang))
                else:
                    line=msg('lines.rule_replaced',lang,before=self.rule_text(before,lang),after=self.rule_text(after,lang))
                if id(after) in words and shared is None:
                    line+=' '+msg('lines.your_words',lang,words=words[id(after)])
                lines.append(line)
            if rewrite:
                lines.append(msg('lines.rules_dropped_count',lang,count=len(dropped)))
            if shared is not None:
                lines.append(msg('lines.your_words',lang,words=shared))
            return service._redact_known_secrets('\n'.join(lines))
        if kind.startswith(el.NOTICE_STOPPED):
            return service._redact_known_secrets(msg('lines.stopped',task=name))
        if kind.startswith(el.NOTICE_WORK_STOPPED):
            return service._redact_known_secrets(msg('lines.work_stopped',task=name))
        return None
