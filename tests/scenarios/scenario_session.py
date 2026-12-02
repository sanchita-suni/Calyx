"""Builds a fresh, isolated agent state for one scenario run."""

from models import CalyxState, LocationStore, UserProfile


def new_state(user_name, contacts, coords):
    # UserProfile and LocationStore are still class-level here, so reset them.
    UserProfile.set_name(user_name)
    UserProfile.set_contacts(list(contacts))
    LocationStore.update(coords)
    return CalyxState()
