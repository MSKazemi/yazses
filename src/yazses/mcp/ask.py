"""Asking the human a question out loud, on an agent's behalf (ADR-020 §1, §4).

The one genuinely novel thing YazSes can offer another agent is not transcription
— it is **a human**. An agent stalled on a decision only a person can make has, at
present, one route: put text on a screen and wait for someone to notice, read and
type it. Voice is the cheapest interrupt a working person can service, because it
needs neither their eyes nor their hands.

ADR-020 is explicit that the plumbing is the easy half, and that the feature does
not exist without its restraints: *"`ask_human` ships with these, or does not
ship."* All five live here or are enforced here:

* **off by default**, like everything;
* **a budget** with no way for a caller to exceed it by asking harder
  (:mod:`yazses.mcp.budget`);
* **never during a hold** — the user is speaking, and the question waits;
* **the caller is named** in what is spoken, so "who is asking" is never ambiguous;
* **the answer goes back to the caller, not into the focused window.**

That last one is why this lives on the daemon side. The daemon owns the microphone,
knows whether a hold is in progress, and owns the injector that must *not* fire: a
dictation burst answering an agent must not also type into whatever the user had
open. That is the no-text-target guard's failure mode in reverse, and it is the one
that would be discovered by a user, in a document, at the worst moment.

Everything external is injected — speaking, listening, the clock — so the policy is
tested without a microphone, speakers, or a daemon process.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from yazses.mcp.budget import InterruptBudget

log = logging.getLogger(__name__)


class Refusal(RuntimeError):
    """Why the question was not asked, in terms the calling agent can act on."""

    def __init__(
        self, message: str, *, retry_after_s: float | None = None, deferred: bool = False
    ) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s
        #: True when the answer is "not now" rather than "no" — the user is
        #: mid-sentence. Kept distinct because an agent should re-ask after a
        #: deferral and should not after a spent budget.
        self.deferred = deferred


class AskHumanService:
    """Speak a question, capture the spoken answer, hand it back to the caller."""

    #: A caller asking for a ten-minute wait is holding the microphone hostage:
    #: nothing else can be dictated while the daemon is listening for an answer.
    #: Two minutes is long enough for someone to walk back to the desk.
    MAX_TIMEOUT_S = 120.0

    #: The budget counts questions, so one question must stay a question: without a
    #: bound, a single slot could keep the machine talking for hours. About two minutes
    #: of speech.
    MAX_QUESTION_CHARS = 2000
    #: The caller's name is spoken too.
    MAX_CALLER_CHARS = 64

    def __init__(
        self,
        *,
        speaker,
        listener: Callable[[float], str],
        max_per_hour: int,
        enabled: bool,
        is_holding: Callable[[], bool],
        clock: Callable[[], float],
        budget: InterruptBudget | None = None,
        interrupted: Callable[[], bool] | None = None,
        before_speaking: Callable[[], None] | None = None,
    ) -> None:
        self._speaker = speaker
        #: Runs once a question is admitted, just before it is spoken, so a refused
        #: request takes nothing over. May raise :class:`Refusal`.
        self._before_speaking = before_speaking
        self._listener = listener
        self._enabled = enabled
        self._is_holding = is_holding
        #: Whether the user started dictating since this question began.
        self._interrupted = interrupted
        self._clock = clock
        #: A caller that builds a service per request MUST pass one shared budget,
        #: or every request starts with an empty hour and the limit never bites.
        #: ``None`` keeps the old behaviour: a private budget owned by this service.
        self._budget = budget if budget is not None else InterruptBudget(max_per_hour=max_per_hour)
        #: Deliberately never set to anything. Its presence is the assertion: the
        #: answer travels back to the caller and is not typed anywhere. A test
        #: watches it, so a future change that injects here fails loudly.
        self._injector: Callable[[str], None] | None = None

    def ask(self, question: str, *, caller: str, timeout_s: float) -> str:
        """Ask *question* aloud and return what the human said.

        Raises :class:`Refusal` for every not-asked case, each carrying enough for
        the agent to decide whether to try again.
        """
        if not self._enabled:
            raise Refusal(
                "Spoken questions are not enabled on this machine "
                "(`[mcp] ask_human = true`, then `yazses restart`)."
            )

        text = (question or "").strip()
        if not text:
            raise Refusal("An empty question cannot be asked.")
        if len(text) > self.MAX_QUESTION_CHARS:
            raise Refusal(
                f"The question is too long to ask aloud (at most "
                f"{self.MAX_QUESTION_CHARS} characters). Shorten it and ask again."
            )
        caller = caller[: self.MAX_CALLER_CHARS]

        now = self._clock()
        # Check and hold the slot in one step: the IPC server runs a thread per
        # connection, and a bare check-then-charge-later lets every concurrent caller
        # pass the check before the first is charged.
        verdict = self._budget.reserve(caller, now=now, holding=self._is_holding())
        if not verdict.ok:
            raise Refusal(
                verdict.reason, retry_after_s=verdict.retry_after_s, deferred=verdict.deferred
            )

        # Named, so the human knows who is asking before deciding whether to care.
        spoken = f"{caller} asks: {text}"
        # Bounded by the caller, capped by us — see MAX_TIMEOUT_S.
        wait = max(1.0, min(float(timeout_s), self.MAX_TIMEOUT_S))

        # The budget counts interruptions, and the person has been interrupted as soon
        # as they could hear the question -- answered or not.
        heard = False
        try:
            try:
                # Both real backends stay silent instead of raising, and listening
                # after a question nobody heard would hand the caller whatever was
                # being said in the room.
                if getattr(self._speaker, "name", None) == "null":
                    log.warning("ask_human: no working text-to-speech backend.")
                    raise Refusal(
                        "The question could not be asked: there is no working "
                        "text-to-speech backend on this machine (`yazses features "
                        "enable read-back` installs one; see the YazSes log)."
                    )
                if self._before_speaking is not None:
                    self._before_speaking()
                self._speaker.speak(spoken)
                failure = getattr(self._speaker, "last_speak_error", None)
                if isinstance(failure, Exception):
                    log.warning(
                        "ask_human: the question could not be spoken (%s).",
                        type(failure).__name__,
                    )
                    log.debug("ask_human playback failure detail", exc_info=failure)
                    heard = self._partly_played()
                    raise Refusal(
                        "The question could not be asked: text-to-speech playback failed "
                        "on this machine (check the audio output; see the YazSes log)."
                    )
                # Cancelled (a new hold cuts speech off) before any sound: nothing
                # reached the user. Only a backend that reports this can say so.
                if getattr(self._speaker, "last_speak_played", None) is False:
                    raise Refusal(
                        "The question was stopped before any of it was spoken. It does "
                        "not count toward this hour's limit; try again shortly.",
                        deferred=True,
                    )
                # A hold that cut the question off part way is still recording on the
                # same recorder: starting it again would discard what the user said.
                if self._is_holding():
                    raise Refusal(
                        "The user started talking while the question was being asked. It "
                        "does not count toward this hour's limit; try again shortly.",
                        deferred=True,
                    )
                heard = True
                answer = self._listener(wait)
            except Refusal:
                raise  # already a fixed message that is safe to send to the agent
            except Exception as exc:  # noqa: BLE001 - reported to the agent, never raised on
                # Refunded only when nothing reached the user (no audio device, say):
                # an agent should not lose its hour to a question nobody heard.
                # The exception text stays here: it can hold local paths, device
                # names or a command line with the question in it, and the reply
                # goes to the agent. The traceback is DEBUG for the same reason.
                log.warning("ask_human failed while speaking or listening (%s).",
                            type(exc).__name__)
                log.debug("ask_human failure detail", exc_info=True)
                heard = heard or self._partly_played()
                if heard:
                    raise Refusal(
                        "The question was spoken, at least in part, but speaking or "
                        "listening then failed on this machine (see the YazSes log). It "
                        "counts toward this hour's limit."
                    ) from exc
                raise Refusal(
                    "The question could not be asked: speaking or listening failed on "
                    "this machine (see the YazSes log)."
                ) from exc

            if not (answer or "").strip():
                if self._interrupted is not None and self._interrupted():
                    raise Refusal(
                        "A dictation interrupted the question before an answer was heard. "
                        "The question was spoken, at least in part, so it counts toward "
                        "this hour's limit.",
                        deferred=True,
                    )
                # Distinct from an empty answer on purpose. "They said nothing
                # meaningful" and "they never answered" are different facts, and an
                # agent will act differently on each.
                raise Refusal(
                    "No answer was heard before the timeout. The question was spoken, so "
                    "it counts toward this hour's limit.",
                    retry_after_s=wait,
                )

            return answer.strip()
        finally:
            # Settle the reserved slot on every path, so it is never leaked.
            if heard:
                self._budget.commit(now=now)
            else:
                self._budget.release()

    def _partly_played(self) -> bool:
        """Whether a speech call that failed had already started playing."""
        return getattr(self._speaker, "last_speak_played", False) is True
