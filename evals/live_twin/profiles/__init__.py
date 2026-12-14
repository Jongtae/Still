"""Broker profiles for recorded replay."""


class MissingStartingBalance(ValueError):
    """The capture provides no complete balance by the replay cutoff."""


def load_profile(name):
    if name == 'kis':
        from . import kis
        return kis
    raise ValueError('unknown live twin broker profile')
