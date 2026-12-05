"""Telling our own doing apart from somebody else's hand on the dimmer.

Backing off when a person takes over is the whole reason this can be left
running. Get it wrong in one direction and it keeps overriding somebody who
clearly wanted something else; wrong in the other and it sulks for two hours
because it saw its own command come back.

The second is the one that actually happens, and it happens constantly. A
command carries a transition, so the lamp spends the next few minutes
walking to the new value and the bridge reports every step of the way. Each
step arrives as a state change that does not match what was asked for — and
the obvious check, "did this change carry our context id", does not save you:
once a Hue bridge pushes state back over its own event stream, the context
belongs to the bridge.

So attribution is a question of evidence rather than a flag, and the answer
is yes to all three of these:

* have we asked for nothing at all yet, or
* did it carry a context we issued, or
* is the lamp still inside the fade we asked for, or
* has it arrived at what we asked for?

Only a change that is none of those was somebody else.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum


class Origin(Enum):
    OURS = "ours"
    #: The lamp is at a level Calm asked for earlier: it missed a command.
    LAGGING = "lagging"
    HAND = "hand"


@dataclass
class Expectation:
    """What we asked for, and how long the lamps have to get there."""

    brightness: dict[str, int]
    mired: float
    until: datetime
    issued_at: datetime | None = None


@dataclass
class ChangeAttributor:
    """Decides whether a reported change was ours."""

    #: How far off the mark still counts as having arrived. Eight-bit
    #: brightness plus a bridge rounding its own arithmetic means the value
    #: that comes back is rarely the exact one that went out.
    brightness_tolerance: int = 12
    mired_tolerance: float = 30.0
    #: Slack after a fade should have finished, for the lamp to report it.
    settle_margin_s: float = 30.0
    #: How many of our own context ids to keep. A ring, not a set: trimming
    #: a set keeps whichever ids it feels like, which quietly throws away
    #: the newest — exactly the ones still in flight.
    remembered_contexts: int = 64
    #: How long an earlier command still explains a report. A lamp that
    #: missed a command keeps reporting the level of an earlier one, for as
    #: long as nothing new is sent; that is a lamp lagging behind, not a hand.
    recent_s: float = 1800.0

    _contexts: deque[str] = field(default_factory=lambda: deque(maxlen=64))
    _expectation: Expectation | None = None
    _recent: deque[Expectation] = field(default_factory=lambda: deque(maxlen=128))

    def issued(self, context_id: str) -> None:
        """Note a context id we are about to send a command under."""
        self._contexts.append(context_id)

    def expect(
        self,
        when: datetime,
        brightness: dict[str, int],
        mired: float,
        transition_s: float,
    ) -> None:
        """Record what was asked for and when the lamps should have got there."""
        self._expectation = Expectation(
            brightness=dict(brightness),
            mired=mired,
            until=when + timedelta(seconds=transition_s + self.settle_margin_s),
            issued_at=when,
        )
        self._recent.append(self._expectation)

    def forget(self) -> None:
        self._expectation = None
        self._recent.clear()

    # -- the judgement -------------------------------------------------

    def judge(
        self,
        when: datetime,
        entity_id: str,
        brightness: int | None,
        mired: float | None,
        context_id: str | None = None,
    ) -> Origin:
        """Whether a reported change was ours, a lamp lagging behind, or a hand."""
        if context_id is not None and context_id in self._contexts:
            return Origin.OURS
        expectation = self._expectation
        if expectation is None:
            # Every reload starts here, while lamps may still be walking towards
            # what the previous room asked. No evidence is not a hand.
            return Origin.OURS
        if when <= expectation.until:
            # Mid-fade: values on the way to the one asked for match nothing.
            return Origin.OURS
        if brightness is None:
            return Origin.HAND
        if self._matches(expectation, entity_id, brightness, mired):
            return Origin.OURS
        # A value Calm itself asked for earlier: the lamp missed a later
        # command and is still where Calm left it.
        horizon = when - timedelta(seconds=self.recent_s)
        for past in reversed(self._recent):
            if past is expectation:
                continue
            if past.issued_at is not None and past.issued_at < horizon:
                break
            if self._matches(past, entity_id, brightness, mired):
                return Origin.LAGGING
        return Origin.HAND

    def _matches(self, past: Expectation, entity_id: str, brightness: int, mired: float | None) -> bool:
        wanted = past.brightness.get(entity_id)
        if wanted is None or abs(brightness - wanted) > self.brightness_tolerance:
            return False
        return mired is None or past.mired is None or abs(mired - past.mired) <= self.mired_tolerance

    def is_ours(
        self,
        when: datetime,
        entity_id: str,
        brightness: int | None,
        mired: float | None,
        context_id: str | None = None,
    ) -> bool:
        """Whether a change was Calm's own doing, counting a lagging lamp as Calm's."""
        return self.judge(when, entity_id, brightness, mired, context_id) is not Origin.HAND
