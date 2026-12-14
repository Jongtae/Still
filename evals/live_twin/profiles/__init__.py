"""Broker profiles for recorded replay."""


def load_profile(name):
    if name == 'kis':
        from . import kis
        return kis
    raise ValueError('unknown live twin broker profile')
