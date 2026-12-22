"""The ``capability_registry`` row an install from before #506 may still hold.

#2141 removed the retired ``CapabilityRegistry`` that wrote it.  Tests that prove nothing reads or
changes this stored history now put the row as such an install stored it.
"""
import copy

ENABLED_DRIVE_READ = {'google-drive-read': {
    'state': 'enabled', 'changed_at': 1797972002.902278, 'grant': ['read'],
    'audit': [{'state': 'enabled', 'changed_at': 1797972002.902278, 'approved_scopes': ['read']}]}}


def store_legacy_registry(store):
    store.put('capability_registry', copy.deepcopy(ENABLED_DRIVE_READ))
