"""OWNER-ACT-01 (#172): one judgment reads each owner act against everything pending.

Owner decision 2026-10-21, revising #22 option A: approval is no longer a
literal word list, a fixed precedence chain or a first-message-only rule.  An
owner act - a typed message, a reaction, and the message it replies to or
reacts on - is read by one judgment (``ConversationJudgments.owner_act_answer``)
together with every item still waiting for the owner in this conversation.
Buttons stay exact acts and are not read here (``answer_exact`` settles a
button's one item without a judgment, #214).

This module is the thin glue around that judgment:

* ``open_items`` collects the open items for one conversation and identity,
  each ``{kind, id, shown_text, shown_at, message_id, expires_at}`` plus the
  reference its own settle path needs.  Every source and every check is the
  existing one: the pending settings drafts (``SettingsOrchestrator.pending_or_renewable``),
  every open step-approval prompt, open memory
  proposals and preparation proposals (their sent Telegram messages, bound as
  their buttons are), and opening-value notices bound to this typed act.
* ``read`` narrows the candidates to the item(s) shown on the message a reply
  or reaction names (a hard binding, in code), asks the one judgment, and
  returns an answer only when it is a judged approval, decline or typed value for one
  item that is still open.  Unclear, unavailable, low-confidence, ``change``
  and ``unrelated`` settle nothing and the act is an ordinary turn.
* ``settle`` runs the chosen item's existing path, unchanged in authority:
  settings ``settle_pending``; ``_decide_browser_step`` with the
  offer digest; the memory-proposal and preparation
  button paths.  Nothing pending is deleted on a miss.

What stays code (enforcement): which conversation and identity an item
belongs to, the paired private chat and current bot generation, that an act
cannot answer an item shown after it, expiry, digests, compare-and-set,
``owner_typed``, and that replayed and photo turns never answer (the caller).
No owner wording is matched here.  Evidence class of the tests: model-free,
with a scripted judgment; no live model was asked.
"""

from . import work_status as ws
import logging
import time
from types import SimpleNamespace

from . import entrusted_lines as el
from .messages import msg
from . import preparations as prep

LOG = logging.getLogger('personal_agent.service')

#: The most items one judgment is asked about (newest first).
ITEM_LIMIT = 6
#: How much of each item's shown text the judgment reads.
SHOWN_CHARS = 700

KIND_SETTINGS = 'settings-drafts'
KIND_STEP = 'action-approval'
KIND_BUDGET = 'budget-continue'
KIND_MEMORY_PROPOSAL = 'memory-proposal'
KIND_BASELINE = 'opening-value'
KIND_FLOW = 'money-moved'
KIND_FLOW_SAVED = 'money-moved-saved'
#: #2120: how long the plan is still told that an approval asked in this conversation lapsed.
LAPSED_SHOWN_SECONDS = 86400
KIND_PREPARATION = 'preparation-proposal'
KIND_RESERVATIONS = 'reply-reservations'
KIND_TERMS = 'reply-terms'
KIND_RULES = 'reply-rules'
KIND_STOP = 'which-to-stop'

#: The local web chat has no surface; a question asked there is kept under this name (#2233).
WEB = SimpleNamespace(name='web')

#: Items that stay open for many turns (days, or until answered); see ``OwnerActs._within_cost_bound``.
LONG_LIVED = frozenset({KIND_MEMORY_PROPOSAL, KIND_PREPARATION})

#: What an answer does to an item of each kind, told to the judgment in generic words.
ANSWERS = {
    KIND_BASELINE: 'provide records an explicitly stated positive opening value for this notice',
    KIND_FLOW: ('approve records that the owner themselves put in or took out exactly this money, so it no longer counts as '
                'a gain or loss; decline records that they did not. The owner may say it unasked, in a message that says they '
                'took out, moved out or put in money: that is approve. A plan to move money later or a question is unrelated'),
    KIND_FLOW_SAVED: ('this was recorded as the owner said and already applies; decline takes it back (they say it was wrong or '
                      'ask to undo it). Anything else, a thank-you included, is unrelated'),
    KIND_STOP: ('the numbered tasks are running; the owner asked to stop something and was asked which. approve stops the tasks the act '
                'picks, by number, by order or by what they are about, with exactly their numbers in parts; for both, all or '
                'everything it is approve with an empty parts. decline stops none of them: neither, never mind, keep going. An act '
                'that asks to stop without saying which, a bare yes, or words that fit no task or more than one is unrelated'),
    KIND_BUDGET: 'approve continues the same Work with its recorded progress and a fresh budget; decline leaves it stopped',
    KIND_SETTINGS: 'approve applies the settings change as shown; decline keeps the current setting',
    KIND_STEP: 'approve lets the waiting action run once, exactly as shown; decline stops it',
    KIND_MEMORY_PROPOSAL: 'approve remembers the facts shown; decline does not remember them',
    KIND_PREPARATION: 'approve schedules what was proposed; decline does not',
    KIND_RESERVATIONS: 'approve keeps all of these reservations as scheduled; decline cancels all of these reservations',
    KIND_RULES: 'approve keeps these changes; decline undoes them, so what applied before them applies again',
    KIND_TERMS: ('approve confirms exactly these terms, which then apply; decline leaves them unconfirmed, '
                 'and what applied before keeps applying'),
}

#: #2223: what an answer to a card that asks for several numbered changes does.
TOGETHER_ANSWERS = ('approve lets the numbered actions run, each once and exactly as shown. An empty parts approves every '
                    'one of them, so leave it empty only when the act says yes without singling any out. An act that says '
                    'yes to some of them, by number or by name, to all but some, or to some first or for now, is approve '
                    'with exactly the numbers it says yes to in parts; it is not change. change is only for an act that '
                    'wants what an entry says to be different. decline stops all of them')


def _bounded(text):
    text = str(text or '')
    return text if len(text) <= SHOWN_CHARS else text[:SHOWN_CHARS - 1] + '…'


def _ago(now, moment):
    if not moment:
        return 'unknown'
    minutes = max(0, int((now - float(moment)) // 60))
    return 'just now' if minutes < 1 else f'{minutes} minutes ago'


def _until(now, moment):
    if not moment:
        return 'no expiry'
    minutes = int((float(moment) - now) // 60)
    return 'expired' if minutes < 0 else f'in {minutes} minutes'


class OwnerActs:
    """The open owner-decision items of one conversation, the one judgment over an act, and its settlement."""

    def __init__(self, service):
        self.service = service

    # -- collect -------------------------------------------------------------------
    def _conversation(self, job):
        """``(surface, owner, generation)`` when ``job`` is a surface's current paired conversation, else None (#213)."""
        surface = self.service.surface_of(job)
        if surface is None:
            return None
        return surface, job.get('chat_id'), surface.owner_generation()

    def open_items(self, job, before=None, target=None, act=None):
        """Every item still waiting for the owner in ``job``'s conversation and identity, newest first.

        ``before``: an act made at that time cannot answer an item shown at or after it.
        ``target``: only the item(s) shown on that message, chosen before the
        ``ITEM_LIMIT`` cost cap, so a reply or reaction on an older message
        still reaches what it names (#188).
        ``act``: the typed message that can supply a value to a bound notice.
        """
        service = self.service
        now = time.time()
        conversation_of = self._conversation(job)
        items = []
        settings = service.settings_orchestrator
        owner, channel = service.settings_owner(job), job.get('channel')
        groups = {}
        for draft in settings.pending_or_renewable(owner, channel):
            groups.setdefault(draft.get('work_id') or draft['id'], []).append(draft)
        for work_id, rows in groups.items():
            notice = service.store.notification_of(work_id, 'settings_change_proposed') if conversation_of else None
            bound = (notice and notice.get('surface', 'telegram') == conversation_of[0].name
                     and notice['chat_id'] == conversation_of[1] and notice['generation'] == conversation_of[2])
            digest = settings.drafts_digest(rows)
            if bound and notice['state'] == 'sent' and notice.get('fingerprint') != digest:
                # A fresh notice shows pending drafts only. Keep its exact set when other drafts can be renewed.
                rows = service.offered_settings_drafts(notice)
                if not rows or any(row.get('owner') != owner or row.get('channel') != channel for row in rows):
                    continue
                digest = notice['fingerprint']
            # #619: a draft with no expiry (a non-payment change waits until settled) has no deadline.
            if any(draft.get('expires_at') is None and draft.get('state') == 'awaiting-confirmation' for draft in rows):
                deadline = None
            else:
                deadline = max(float(draft.get('expires_at') or 0) for draft in rows)
                if deadline <= now:
                    deadline += settings.RENEW_GRACE_SECONDS
            shown_at = max(float(draft.get('created_at') or 0) for draft in rows)
            # #719: a conversation's settings confirmation is shown when its send completes.
            if bound:
                if notice.get('sent_at') is not None:
                    shown_at = max(shown_at, float(notice['sent_at']))
                elif notice['state'] in ('queued', 'sending'):
                    shown_at = None
            items.append({'kind': KIND_SETTINGS, 'shown_text': settings.confirmation_text(rows),
                          'shown_at': shown_at,
                          'expires_at': deadline, 'message_id': notice.get('message_id') if bound else None,
                          'ref': {'owner': owner, 'channel': channel, 'rows': rows, 'digest': digest,
                                  'work_id': work_id if any(draft.get('work_id') for draft in rows) else None}})
        if conversation_of:
            items.extend(self._notification_items(*conversation_of, now, target=target))
            if target is not None and conversation_of[0].name == 'telegram':
                turn = self._reply_turn(job, target)
                # Terms still waiting for an answer come first: keeping the reservations changes nothing.
                for found in (self._reply_terms(target, turn), *self._reply_rules(target, turn),
                              self._reply_reservations(job, target, turn)):
                    if found:
                        items.append(found)
            if not conversation_of[0].capabilities.action_approvals:
                # #213: an exact action approval is never settled on this surface (approve at the Mac).
                items = [item for item in items if item['kind'] != KIND_STEP]
        elif channel == prep.CHANNEL_WEB:
            items.extend(self._notification_items(WEB, 0, '', now, target=target))
        if act is not None:
            ledger = service.preparations_service.ledger_service
            items.extend({**item, 'kind': KIND_BASELINE} for item in ledger.baseline_items(job, act, target))
            items.extend(self._flow_items(job, target, items))
        if before is not None:
            # Telegram dates an owner message in whole seconds, so an item shown later within that same
            # second is not treated as unseen; one shown in a later second is.
            items = [item for item in items if item['shown_at'] and int(item['shown_at']) <= int(float(before))
                     and (item['kind'] != KIND_BASELINE or float(before) < item['expires_at'])]
        if target is not None:
            items = [item for item in items if item['message_id'] == target]
        # #2196: a step in a balance was never put to the owner as a question, so it takes only the room others leave.
        items.sort(key=lambda item: (item['kind'] != KIND_FLOW, item['shown_at'] or 0), reverse=True)
        items = items[:ITEM_LIMIT]
        for index, item in enumerate(items, 1):
            item['id'] = f'item-{index}'
        return items

    def _flow_items(self, job, target, items):
        """#2196: an unexplained step in a balance, or one the owner just recorded, for a typed message.

        No message of Still's own shows a step, so a reply-to is judged with the text it replies to, and only when
        that message showed nothing else that waits.
        """
        ledger = self.service.preparations_service.ledger_service
        quoted, saved = None, None
        if target is not None:
            if any(item['message_id'] == target for item in items):
                return []
            turn = self._reply_turn(job, target)
            reply = self.service.store.last_reply(turn['job_id']) if turn else None
            if not reply:
                return []
            quoted, saved = reply['content'], turn['job_id']
        else:
            with self.service.store.db() as db:
                row = db.execute('SELECT id FROM jobs WHERE channel=? AND chat_id IS ? AND owner_typed=1 AND id IS NOT ? AND created<? '
                                 'ORDER BY created DESC LIMIT 1', (job.get('channel'), job.get('chat_id'), job.get('id'),
                                                                   float(job.get('created') or time.time()))).fetchone()
            saved = row['id'] if row else None
        from .telegram_locale import owner_language
        extra = {'message_id': target, 'quoted': quoted}
        found = [{**item, **extra, 'kind': KIND_FLOW}
                 for item in ledger.flow_items(job, owner_language(self.service.store, job.get('id')))]
        flows = ledger.saved_flows(saved)
        if flows:
            reply = self.service.store.last_reply(saved)
            found.append({**extra, 'kind': KIND_FLOW_SAVED, 'shown_text': reply['content'] if reply else '',
                          'shown_at': flows[0]['created'], 'expires_at': None, 'ref': {'work_id': saved}})
        return found

    def _reply_turn(self, job, target):
        """The Work whose reply is message ``target`` in this conversation and pairing, or None."""
        with self.service.store.db() as db:
            turn = db.execute(
                'SELECT t.job_id, t.created FROM telegram_turns t JOIN jobs j ON j.id=t.job_id '
                'WHERE t.chat_id=? AND t.reply_message_id=? AND j.channel=? AND j.chat_id=t.chat_id '
                'ORDER BY t.created DESC LIMIT 1', (job['chat_id'], target, job['channel'])).fetchone()
        return dict(turn) if turn else None

    def _shown_at(self, turn):
        reply = self.service.store.last_reply(turn['job_id'], with_created=True)
        return max(turn['created'], reply['created']) if reply else turn['created']

    def _reply_terms(self, target, turn):
        """Terms this reply offered that are still the latest, unconfirmed version (#1913)."""
        if turn is None:
            return None
        service = self.service
        terms_service = service.preparations_service.terms_service
        with service.store.db() as db:
            offers = terms_service.reply_offers(turn['job_id'], db)
        if not offers:
            return None
        return {'kind': KIND_TERMS, 'message_id': target, 'shown_text': '\n\n'.join(text for _f, text in offers),
                'shown_at': self._shown_at(turn), 'expires_at': None,
                'ref': {'work_id': turn['job_id'], 'fingerprints': [fingerprint for fingerprint, _t in offers]}}

    def _reply_rules(self, target, turn):
        """Each rule-change set this reply told that is still in force, one item each (#1920).

        A set is what one undo reverts exactly (#1227), so the owner's answer can undo one set and keep another.
        """
        if turn is None:
            return []
        terms_service = self.service.preparations_service.terms_service
        with self.service.store.db() as db:
            changes = terms_service.reply_rule_changes(turn['job_id'], db)
            applied = terms_service.reply_applied_terms(turn['job_id'], db)
        shown_at = self._shown_at(turn) if changes or applied else None
        # #2182: terms the owner ordered changed and the rules changed with them are one order, undone together.
        sets = [(applied, changes)] if applied else [([], [change]) for change in changes]
        return [{'kind': KIND_RULES, 'message_id': target, 'shown_text': '\n\n'.join(text for _f, text in terms + rules),
                 'shown_at': shown_at, 'expires_at': None,
                 'ref': {'work_id': turn['job_id'], 'ranges': [found for found, _t in rules],
                         'terms': [found for found, _t in terms]}} for terms, rules in sets]

    def _reply_reservations(self, job, target, turn):
        """Reservations set up by the Work that sent this reply in the current pairing (#1907)."""
        service = self.service
        if turn is None:
            return None
        with service.store.db() as db:
            rows = [dict(row) for row in db.execute(
                'SELECT * FROM preparations WHERE created_from=? AND state IN (?,?,?,?) '
                'AND accepted_by IN (?,?,?,?) ORDER BY created_at, id',
                (turn['job_id'], *prep.ACTIVE_STATES, prep.ACCEPTED_OWNER_REQUEST, prep.ACCEPTED_OWNER_WORK,
                 prep.ACCEPTED_OWNER_STEER, prep.ACCEPTED_LINE_INHERIT))]
        if not rows:
            return None
        zone = service.home_zone()
        shown = '\n'.join(f'{index}. {prep.proposal_summary(row, zone, brief=False, compact=True)}'
                          for index, row in enumerate(rows, 1))
        return {'kind': KIND_RESERVATIONS, 'message_id': target, 'shown_text': service._redact_known_secrets(shown),
                'shown_at': self._shown_at(turn), 'expires_at': None, 'ref': {'reservation_ids': [row['id'] for row in rows]}}

    def _notification_items(self, surface, chat, generation, now, target=None):
        """The open prompts and notices sent to this chat in this bot generation (#1472, #996, #818, #659).

        With ``target``, only those sent as that message, however many newer ones were sent since (#188).
        """
        from .quickstart_service import MEMORY_CANDIDATES_TTL_SECONDS, MEMORY_PROMPT_KINDS, PAYMENT_APPROVAL_SECONDS
        service = self.service
        kinds = ('budget_continue', 'browser_approval_needed', 'preparation_proposed', 'stop_choice', *MEMORY_PROMPT_KINDS)
        items = []
        for notification in service.store.telegram.sent_of_kinds(chat, kinds, limit=ITEM_LIMIT * 3, message_id=target,
                                                                surface=surface.name):
            if notification['generation'] != generation:
                continue
            kind, base = notification['kind'], {'message_id': notification.get('message_id'),
                                                'ref': {'notification_id': notification['id'],
                                                        'work_id': notification['job_id']}}
            # #188: an item is shown when its send completed, not when it was requested, bound or
            # queued; a slow send or a prompt queued across a restart reaches the owner later.  A
            # prompt sent before ``sent_at`` existed keeps its earlier time.
            sent_at = notification.get('sent_at')
            if kind == 'budget_continue':
                row = service.budget_continue_offer(notification['job_id'])
                if not service.budget_continue_current(service.store.job(notification['job_id']), row) or row.get('nonce') != notification['fingerprint']:
                    continue
                items.append({**base, 'kind': KIND_BUDGET, 'shown_text': row['text'],
                              'shown_at': float(sent_at or notification['created']), 'expires_at': row['deadline']})
            elif kind == 'stop_choice':
                items.extend(filter(None, [service.stop_choices.item(notification, base)]))
            elif kind == 'browser_approval_needed':
                current = service.open_step_notification(notification)
                if not current:
                    continue
                requested = float(current[1].get('requested_at') or 0)
                from .browser_signin import step_items
                # #2223: a card that asks for several changes is judged on all their descriptions, uncut.
                together = service.browser_signin.together_text(notification['job_id'])
                items.append({**base, 'kind': KIND_STEP,
                              'shown_text': together or service.browser_step_prompt(notification['job_id']),
                              **({'entries': len(step_items(current[1], 'requested'))} if together else {}),
                              'shown_at': max(requested, float(sent_at or 0)), 'expires_at': requested + PAYMENT_APPROVAL_SECONDS})
            elif kind in MEMORY_PROMPT_KINDS:
                binding = service.memory_binding(notification)
                if not binding or 'sent' not in binding or not service.memory_open(binding):
                    continue
                sent = float(binding['sent'])
                if now - sent > MEMORY_CANDIDATES_TTL_SECONDS:
                    continue
                items.append({**base, 'kind': KIND_MEMORY_PROPOSAL,
                              'shown_text': service.memory_prompt_text(notification['job_id'], binding),
                              'shown_at': max(sent, float(sent_at or 0)), 'expires_at': sent + MEMORY_CANDIDATES_TTL_SECONDS})
            else:
                proposals, remaining = service.offered_proposals(notification)
                if not proposals:
                    continue
                items.append({**base, 'kind': KIND_PREPARATION, 'shown_text': prep.proposal_text(proposals, remaining, service.home_zone()),
                              'shown_at': max(float(notification['created']), float(sent_at or 0)), 'expires_at': None})
        return items

    def lapsed_approvals(self, job):
        """#2120: when each step approval asked in ``job``'s conversation was shown, if it lapsed unanswered; newest first.

        A fact for the plan only: a lapsed approval is no open item, and nothing here can settle or run it.
        """
        conversation_of = self._conversation(job)
        if not conversation_of:
            return []
        surface, chat, generation = conversation_of
        service, now, lapsed = self.service, time.time(), []
        for notification in service.store.telegram.sent_of_kinds(chat, ('browser_approval_needed',), limit=ITEM_LIMIT,
                                                                surface=surface.name):
            shown_at = float(notification.get('sent_at') or notification['created'])
            if (notification['generation'] != generation or now - shown_at > LAPSED_SHOWN_SECONDS
                    or service.open_step_notification(notification)):
                continue
            with service.store.db() as db:
                ended = db.execute("SELECT 1 FROM tool_events WHERE job_id=? AND tool='action_continuation' AND status='withheld' "
                                   "AND created>=? AND json_extract(detail,'$.reason')='expired'",
                                   (notification['job_id'], shown_at)).fetchone()
            if ended:
                lapsed.append(shown_at)
        return lapsed

    def _within_cost_bound(self, job, items):
        """The items an unbound typed act is judged against: what the owner's previous turn left open.

        A memory or preparation proposal stays open for a day or more, so one is almost always open; judging every typed message against
        it would add a Judgment AI call to nearly every turn.  An unbound typed
        act (no reply-to) therefore includes such a long-lived item only when it
        was shown after the owner's previous typed message in this conversation
        - the owner has not spoken since.  Short-lived items (step approvals,
        budget offers) are always included while open.

        #1240: a settings draft with no expiry (#619) waits until settled, so a
        yes typed days later must not reach it.  An unbound typed act answers
        only the drafts of the owner's previous Work in this conversation - the
        Work whose question it answers, or the Work whose wait that turn itself
        answered (recorded on that turn, so a retry it offered stays answerable
        whatever ran in between) - or drafts shown since that Work began;
        a draft another, earlier Work left open is not offered, and the act runs
        as an ordinary turn when nothing else is open.  Anything left out stays
        open and answerable by a reaction, a reply-to its message or its button.
        """
        bounded = LONG_LIVED | {KIND_SETTINGS}
        if not any(item['kind'] in bounded for item in items):
            return items
        with self.service.store.db() as db:
            row = db.execute('SELECT id, COALESCE(source_at, created) AS spoke FROM jobs WHERE channel=? AND chat_id IS ? AND owner_typed=1 '
                             'AND id IS NOT ? AND created<? ORDER BY created DESC LIMIT 1',
                             (job.get('channel'), job.get('chat_id'), job.get('id'),
                              float(job.get('created') or time.time()))).fetchone()
        if row is None:
            return items
        # When the owner spoke: the message's own time where the surface gave one (as ``before``).
        spoke, answered = float(row['spoke']), {row['id']}
        try:
            settled = (self.service.store.turn_provenance(row['id']) or {}).get('answered_work')
        except Exception:
            settled = None
        if isinstance(settled, str):
            answered.add(settled)
        def since(item):
            return float(item['shown_at'] or 0) > spoke
        return [item for item in items
                if (item['kind'] == KIND_SETTINGS and (item['ref'].get('work_id') in answered or since(item)))
                or (item['kind'] in LONG_LIVED and since(item))
                or item['kind'] not in bounded]

    # -- judge ---------------------------------------------------------------------
    def read(self, job, act, *, target=None, before=None, reaction=False):
        """The owner's judged answer that settles one open item, or None.

        ``act`` is the typed text or ``reaction: <emoji>``; ``target`` the
        message it replies to or reacts on (``reaction``).  A target binds the
        act to the item(s) shown on that message before anything is judged; a
        target that showed nothing open settles nothing.  Returns
        ``{item, approve, rest, parts}``; a reaction has no rest.  ``parts``
        (#424) are numbered entries the act alone answers; an act that answers
        part of an item settles nothing, except a yes to numbers on a card that
        asks for several changes, each approved on its own (#2223).
        """
        service = self.service
        items = self.open_items(job, before=before, target=target, act=None if reaction else act)
        if target is None and not reaction:
            items = self._within_cost_bound(job, items)
        if reaction:
            items = [item for item in items if item['kind'] != KIND_STOP]    # a reaction cannot say which
        if not items:
            return None
        now = time.time()
        shown = [{'id': item['id'], 'kind': item['kind'],
                  'shown_text': item['shown_text'] if item.get('entries') else _bounded(item['shown_text']),
                  'shown_at': _ago(now, item['shown_at']), 'expires_at': _until(now, item['expires_at']),
                  'answers': TOGETHER_ANSWERS if item.get('entries') and item['kind'] == KIND_STEP else ANSWERS[item['kind']]} for item in items]
        how = 'a reaction on' if reaction else 'a reply to'
        described = f'{how} the message that showed {", ".join(item["id"] for item in items)}' if target is not None else ''
        quoted = next((item['quoted'] for item in items if item.get('quoted')), None)
        if quoted is not None:
            # #2196: the message replied to showed no item; its words say whether the act is about one.
            described = 'a reply to this earlier message, which is not itself an item: ' + _bounded(quoted)
        # #2120: what the words answer.  An approval that lapsed is no longer an item, so an old open one looked
        # like the only thing a yes could mean.  A reply-to or a reaction already names its message.
        exchange = service.preparation_conversation(job, own_channel=True) if target is None and not reaction else ''
        try:
            answer = service.decision_judge.owner_act_answer(act, shown, described, work_id=job.get('id'),
                                                             exchange=exchange)
        except Exception as exc:  # an outage settles nothing
            LOG.warning('owner act judgment failed (%s)', type(exc).__name__)
            return None
        if not answer:
            LOG.info('owner act judged work=%s items=%s answer=none', job.get('id'), len(items))
            return None
        item = next((item for item in items if item['id'] == answer['item']), None)
        LOG.info('owner act judged work=%s items=%s answer=%s kind=%s', job.get('id'), len(items),
                         answer['answer'], item['kind'] if item else None)
        if item is None:
            return None
        if item['kind'] == KIND_FLOW and answer['answer'] == 'approve' and not self._same_money(item, answer):
            return None
        typed_value = item['kind'] == KIND_BASELINE
        allowed = ('provide',) if typed_value else ('approve', 'decline')
        if answer['answer'] not in allowed:
            return None
        parts = answer.get('parts') or []
        if parts and not (item.get('entries') and answer['answer'] == 'approve' and max(parts) <= item['entries']):
            # #424: part of an item is not what was shown, so nothing executes (as a change).
            return None
        result = {'item': item, 'approve': answer['answer'] == 'approve', 'rest': '' if reaction else answer['rest'],
                  'parts': parts}
        if typed_value:
            result['value'] = answer['value']
        return result

    @staticmethod
    def _same_money(item, answer):
        """#2196: whether the direction and amount the owner stated, if any, are the step's own.

        An amount that does not read as one plain number agrees with nothing.
        """
        from decimal import Decimal, InvalidOperation
        amount = item['ref']['amount']
        if answer.get('moved') not in ('unstated', 'out' if amount < 0 else 'in'):
            return False
        stated = answer.get('moved_amount')
        if stated == '':
            return True
        try:
            return Decimal(stated) == abs(amount)
        except (InvalidOperation, TypeError):
            return False

    # -- settle --------------------------------------------------------------------
    def settle(self, answer, job, *, by='answer'):
        """Settle the one item a judged answer named, through its own path.

        Returns ``{'text', 'note', 'source', 'focus'}``: what the owner is told
        (None for deliberate silence), what the worker reads first when the turn goes on (None), the
        Work source it read, and the Work a settings answer keeps in focus.
        """
        service = self.service
        item, approve, ref = answer['item'], answer['approve'], answer['item']['ref']
        kind = item['kind']
        result = {'text': '', 'note': None, 'source': None, 'focus': None}
        if kind == KIND_BASELINE:
            ledger = service.preparations_service.ledger_service
            result['text'] = ledger.record_owner_baseline(job, ref, answer['value'])
        elif kind in (KIND_FLOW, KIND_FLOW_SAVED):
            from .telegram_locale import owner_language
            ledger, language = service.preparations_service.ledger_service, owner_language(service.store, job.get('id'))
            if kind == KIND_FLOW:
                result['text'] = ledger.record_owner_flow(job, ref, approve, language)
            elif not approve:
                result['text'] = ledger.undo_owner_flow(job, ref['work_id'], language)
        elif kind == KIND_SETTINGS:
            notify_job = job if job.get('id') else (service.store.job(ref['work_id']) if ref['work_id'] else None)
            outcome = service.settings_orchestrator.settle_pending(
                ref['owner'], ref['channel'], ref['rows'], approve,
                notify=(lambda text, notify_job=notify_job: service.settings_followup(notify_job, text)) if notify_job else None)
            LOG.info('settings drafts %s by owner answer work=%s', 'confirm' if approve else 'cancel', job.get('id'))
            result.update(text=service.settings_response(outcome), source='owner-settings', focus=ref['work_id'])
        elif kind == KIND_BUDGET:
            notification = service.store.notification(ref['notification_id'])
            if notification and notification['state'] == 'sent':
                if approve:
                    result['text'] = service.budget_continue_decision({'work_id': notification['job_id'], 'nonce': notification['fingerprint']})['response']
                else:
                    with service.lock, service.store.db() as db:
                        db.execute('BEGIN IMMEDIATE')
                        row = service.budget_continue_offer(notification['job_id'], db=db)
                        if row.get('nonce') == notification['fingerprint'] and row.get('state') == 'offered':
                            service.store.put('budget_continue:' + notification['job_id'], {**row, 'state': 'declined'}, db=db)
                    if (ws.is_resumable_continuation((service.store.job(notification['job_id']) or {}).get('status'))
                            and not service.photo_work_has_pending_resume(notification['job_id'])):
                        service.store.remove_telegram_photo(notification['job_id'])
                service.store.update_notification(notification['id'], 'budget_continue_answered')
        elif kind == KIND_STEP:
            current = service.open_step_notification(service.store.notification(ref['notification_id']))
            result['text'] = (service.answer_step_approval(current[0], approve, answer.get('parts') or ()) if current
                              else msg('notice.step_approval_stale'))
        elif kind == KIND_STOP:
            result['text'] = service.stop_choices.settle(ref['notification_id'], (answer.get('parts') or ()) if approve else None)
        elif kind == KIND_MEMORY_PROPOSAL:
            with service.lock:
                notification = service.store.notification(ref['notification_id'])
                binding = service.memory_binding(notification) if notification and notification['state'] == 'sent' else None
                open_ = service.memory_open(binding) if binding and 'sent' in binding else []
                if open_:
                    result['text'] = service.answer_memory_prompt(notification, binding, open_, approve, by='answer')['text']
        elif kind == KIND_PREPARATION:
            with service.lock:
                notification = service.store.notification(ref['notification_id'])
                proposals = (service.offered_proposals(notification)[0]
                             if notification and notification['state'] == 'sent' else [])
                if proposals:
                    result['text'] = service.answer_preparation_proposal(notification, proposals, approve, by=by,
                                                                         owner_work_id=job.get('id'))
        elif kind == KIND_RESERVATIONS:
            if approve:
                result['text'] = None
            else:
                with service.lock:
                    if not self._conversation(job):
                        return result
                    cancelled = False
                    for row_id in ref['reservation_ids']:
                        row = service.preparations.get(row_id)
                        if row and row['state'] in prep.ACTIVE_STATES:
                            outcome = service.cancel_preparation(row_id, include_lineage=False)
                            cancelled |= outcome['changed']
                    if cancelled:
                        from .telegram_locale import owner_language
                        result['text'] = msg('notice.reply_reservations_cancelled', owner_language(service.store, job.get('id')))
        elif kind == KIND_TERMS:
            result['text'] = self._settle_terms(ref, approve, job, by)
        elif kind == KIND_RULES:
            result['text'] = None if approve else self._undo_rules(ref, job)
        return result

    def _undo_rules(self, ref, job):
        """Undo each rule-change set the reply told, newest first, exactly as its notice's Undo would (#1920)."""
        from .telegram_locale import owner_language
        service = self.service
        if not self._conversation(job):
            return ''
        undone = False
        with service.lock:
            # #2182: terms and the rules changed with them go back together, whatever moved the brief on in between.
            terms_service, terms_undone, left = service.preparations_service.terms_service, False, list(ref['ranges'])
            for found in ref['terms']:
                line = found.partition(':')[0] + ':'
                own = [told for told in left if told.startswith(line)]
                if terms_service.undo_applied(found, job, [el.rule_notice_range(told[len(line):]) for told in own]):
                    terms_undone = True
                    undone = undone or bool(own)
                    left = [told for told in left if told not in own]
            for found in reversed(left):
                line_id, _sep, versions = found.partition(':')
                first, last = el.rule_notice_range(versions)
                try:
                    service.preparations_service.undo_line_version(line_id, first, through=last)
                    undone = True
                    LOG.info('line rule undone by owner answer id=%s version=%s', line_id, versions)
                except el.LineRefusal:
                    LOG.info('line rule undo stale id=%s version=%s', line_id, versions)
        language = owner_language(service.store, ref['work_id'])
        told = [msg('lines.terms_undone', language)] * terms_undone + [msg('lines.undone', language)] * undone
        return '\n'.join(told) or msg('lines.undo_stale', language)

    def _settle_terms(self, ref, approve, job, by):
        """Confirm the exact versions the reply showed, or leave them unconfirmed (#1913); what the owner is told."""
        from .telegram_locale import owner_language
        from . import line_terms as lt
        service = self.service
        language = owner_language(service.store, ref['work_id'])
        if not self._conversation(job):
            return ''
        if not approve:
            return msg('notice.reply_terms_left', language)
        terms_service = service.preparations_service.terms_service
        told = []
        with service.lock:
            for fingerprint in ref['fingerprints']:
                confirmed = terms_service.confirm_offered(
                    fingerprint, ref['work_id'], by=lt.BY_REACTION if by == 'reaction' else lt.BY_WORDS)
                if confirmed:
                    told.append(msg('notice.reply_terms_confirmed', language,
                                    days=confirmed['review_every_days']) + terms_service.rule_change_text(confirmed, language))
        return '\n'.join(told) or msg('notice.reply_terms_stale', language)

    # -- a reaction ----------------------------------------------------------------
    @staticmethod
    def _act_job(surface, chat, generation):
        """The conversation a reaction was made in, as a Work-shaped row (no Work of its own)."""
        return {'id': None, 'channel': f'{surface.channel_prefix}{generation}', 'chat_id': chat}

    def bound_to(self, surface, chat, generation, message_id):
        """Whether a message in this conversation of ``surface`` showed an item still waiting for the owner."""
        return bool(self.open_items(self._act_job(surface, chat, generation), target=message_id))

    def answer_exact(self, surface, chat, generation, message_id, ref, approve):
        """A button's exact act (#214): the one open item ``ref`` names on that message, settled with no judgment.

        ``ref`` is the item's own reference (``{'notification_id': ...}``, or ``{'work_id': ...}`` for a
        settings notice).  The item must still be open and shown on ``message_id`` in this conversation and
        pairing; its settle path enforces the rest (digests, compare-and-set).  Returns the settled kind,
        or None when nothing open matched.  ``approve`` may be a listed Work's number, ``all`` or ``none`` (#2233).
        """
        job = self._act_job(surface, chat, generation)
        item = next((item for item in self.open_items(job, target=message_id)
                     if (item['kind'] != KIND_SETTINGS or ref.get('digest') == item['ref']['digest'])
                     and all(item['ref'].get(key) == value for key, value in ref.items())), None)
        if item is None:
            return None
        self._settle_and_tell(surface, chat, generation, job, {'item': item, 'approve': approve not in (False, 'none'), 'rest': '',
                                                               'parts': [int(approve)] if str(approve).isdigit() else []}, by='button')
        return item['kind']

    def _settle_and_tell(self, surface, chat, generation, job, answer, *, by='answer'):
        """Settle a reaction's or a button's answer and tell the owner on ``surface``."""
        settled = self.settle(answer, job, by=by)
        # #299 review: told only to the owner who answered, in the pairing they answered in; a re-pairing
        # during the settlement drops the reply instead of retargeting it.
        if settled.get('text') and not surface.send_owner(settled['text'], owner=chat, generation=generation):
            LOG.warning('owner act reply not delivered')
        return settled

    def answer_reaction(self, surface, chat, generation, message_id, emoji):
        """The owner's reaction on a message that showed an open item: judged, and settled when it answers it.

        Runs off the poll thread.  What the owner is told is sent to the paired owner on ``surface``.
        """
        job = self._act_job(surface, chat, generation)
        answer = self.read(job, 'reaction: ' + ' '.join(emoji), target=message_id, reaction=True)
        if not answer:
            return None
        kind = answer['item']['kind']
        settled = self._settle_and_tell(surface, chat, generation, job, answer,
                                        by='reaction' if kind == KIND_TERMS else 'answer')
        # #1907: keeping the reservations changes nothing, so the reaction still feeds the answer's self-review.
        return None if kind == KIND_RESERVATIONS and not settled.get('text') else kind
