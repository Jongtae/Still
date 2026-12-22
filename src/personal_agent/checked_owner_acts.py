"""Owner acts whose yes is checked against the owner's later words first (#2123).

``OwnerActs`` settles a judged reply, a reaction or a button through each item's own path, and that path
applies a yes only with a recorded verdict (``LaterInstructions.state``).  This asks for the verdict before
the settle takes ``service.lock``.
"""
from .later_instructions import UNCHECKED
from .messages import msg
from .owner_acts import KIND_MEMORY_PROPOSAL, KIND_TERMS, OwnerActs


class CheckedOwnerActs(OwnerActs):
    def settle(self, answer, job, *, by='answer'):
        later = self.service.later_instructions
        with later.answering(job.get('id')):
            unchecked = answer['approve'] and self._judge(answer['item'], later)
            result = super().settle(answer, job, by=by)
        if unchecked and answer['item']['kind'] == KIND_TERMS:
            from .telegram_locale import owner_language
            language = owner_language(self.service.store, answer['item']['ref']['work_id'])
            if result['text'] == msg('notice.reply_terms_stale', language):
                result['text'] = msg('notice.later_words_unchecked', language)
        return result

    def _judge(self, item, later):
        """Judge what this yes would store or confirm; whether something stayed without a verdict."""
        store, ref = self.service.store, item['ref']
        if item['kind'] == KIND_MEMORY_PROPOSAL:
            notification = store.notification(ref['notification_id'])
            origin = store.job(notification['job_id']) if notification else None
            return bool(origin and later.check_memory(origin))
        if item['kind'] == KIND_TERMS:
            origin = store.job(ref['work_id'])
            found = [later.terms_item(fingerprint) for fingerprint in ref['fingerprints']] if origin else []
            return UNCHECKED in [later.judge(origin, entry) for entry in found if entry]
        return False
