"""Brief versions of a standing commitment (#1616, under #1704's owner root and reconcile model).

A commitment is the work one owner root carries out through a chain of preparation rows: when a later
Work revises it (#1710 reconcile, or an explicit ``replaces``), the revision takes the live row's place and
the earlier version is cancelled with the revision as its successor.  Since #1753 the revision keeps the
live row's id and the earlier version moves to a new id (``Preparations.take_place``), with its versions; a
running row is still replaced by a new one.  This module keeps the *brief* of each row in
that chain as versions in the existing ``procedure_versions`` store, under the reserved slot prefix
``commitment:`` (``procedures.COMMITMENT_PREFIX``), so the earlier brief is kept and the owner's undo
(``Preparations.restore`` of the revised-away row) puts it back exactly.

The brief is the method text the owner's AI wrote: kind, goal, title and offer.  It grants nothing: no
authorizing path reads it, and a version never changes a row's root, standing end or acceptance (those
stay with #1704's root chain).  Code never reads what a commitment is about (C16).

Rows revised before #1616 have no versions; the first revision of such a row saves the row as it stands
as version 1 (``opened``) before the revision's version 2, in the same transaction.
"""
import json

from .procedures import COMMITMENT_PREFIX, CURRENT, KEPT, ProcedureLibrary, commit_version

#: The row fields a brief version keeps: the method, never schedule, authority or delivery.
FIELDS = ('kind', 'goal_text', 'title_text', 'offer_text')
#: Change labels recorded with a version (its ``stats``), never owner text.
CHANGES = ('opened', 'revised', 'undo')


def slot(preparation_id):
    return COMMITMENT_PREFIX + str(preparation_id)


def source(row):
    """The brief of one preparation row as stored text (stable, so an undo's digest equals the earlier one)."""
    return json.dumps({field: row.get(field) for field in FIELDS}, sort_keys=True, ensure_ascii=False)


def brief(version):
    """The brief fields of one stored version."""
    return json.loads(version['source'])


def version_of(db, preparation_id):
    """The newest kept or current brief version saved for ``preparation_id``, or None."""
    row = db.execute("SELECT * FROM procedure_versions WHERE slot LIKE ? AND state IN (?,?) "
                     "AND json_extract(stats_json,'$.preparation_id')=? ORDER BY version DESC LIMIT 1",
                     (COMMITMENT_PREFIX + '%', CURRENT, KEPT, preparation_id)).fetchone()
    return ProcedureLibrary._row(row)


def versions(db, commitment_slot):
    """Every kept or current version of one commitment, oldest first."""
    return [ProcedureLibrary._row(row) for row in db.execute(
        'SELECT * FROM procedure_versions WHERE slot=? AND state IN (?,?) ORDER BY version',
        (commitment_slot, CURRENT, KEPT))]


def record(db, previous, following, *, change, work_id, now):
    """Save ``following``'s brief as the next version of the commitment ``previous`` belongs to.

    Inside the revision's transaction ``db``.  ``previous`` without a version yet (a row from before #1616)
    is saved first as version 1.  Returns ``{'slot', 'version', 'previous_version'}``.
    """
    if change not in CHANGES[1:]:
        raise ValueError('unknown commitment change')
    earlier = version_of(db, previous['id'])
    if earlier is None:
        earlier = commit_version(db, slot(previous['id']), source(previous), now=now, work_id=previous.get('created_from'),
                                 stats={'preparation_id': previous['id'], 'change': 'opened'})
    saved = commit_version(db, earlier['slot'], source(following), now=now, work_id=work_id,
                           stats={'preparation_id': following['id'], 'change': change})
    return {'slot': saved['slot'], 'version': saved['version'], 'previous_version': earlier['version']}
