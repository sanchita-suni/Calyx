"""Builds a fresh, isolated agent state for one scenario run."""

from session import Session


def new_state(user_name, contacts, coords):
    session = Session()
    session.profile.set_name(user_name)
    session.profile.set_contacts(list(contacts))
    session.location.update(coords)
    return session.state
