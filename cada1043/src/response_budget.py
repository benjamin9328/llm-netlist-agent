"""Per-response wall-clock budgets for contest operations.

The official 60-second basic-operation limit includes routing, optional LLM
planning, deterministic execution, logging, and stdout publication.  Basic
tools therefore stop starting new phases after 52 seconds and are interrupted
at 55 seconds, leaving main.py time to persist the response and flush #END.

Advanced optimization requests use the same request-receipt timestamp.  They
stop launching work at 290 seconds and have a 294-second execution backstop,
leaving six seconds for main.py to persist the response and flush #END.
"""

from __future__ import annotations

import signal
import threading
import time
from typing import Callable, Optional, Tuple


BASIC_TOOLS = frozenset({
    "begin_testcase",
    "load_design",
    "write_design",
})
BASIC_SOFT_STOP_S = 52.0
BASIC_HARD_STOP_S = 55.0
ADVANCED_SOFT_STOP_S = 290.0
ADVANCED_HARD_STOP_S = 294.0


class BasicDeadlineExceeded(TimeoutError):
    """A basic operation could not safely finish inside its response budget."""


class AdvancedDeadlineExceeded(BaseException):
    """An advanced operation reached its absolute execution backstop.

    This is a cancellation signal, not an ordinary candidate failure.  It
    intentionally bypasses broad ``except Exception`` blocks in optional ABC,
    SAT, and parser fallbacks so the 294-second backstop cannot be swallowed.
    Agent catches it explicitly and restores the request pre-state.
    """


class BasicResponseBudget:
    """Absolute basic-operation deadlines measured from request receipt."""

    def __init__(self, started_at: float,
                 soft_stop_s: float = BASIC_SOFT_STOP_S,
                 hard_stop_s: float = BASIC_HARD_STOP_S,
                 clock: Callable[[], float] = time.monotonic):
        self.started_at = float(started_at)
        self.soft_deadline = self.started_at + float(soft_stop_s)
        self.hard_deadline = self.started_at + float(hard_stop_s)
        self._clock = clock

    def elapsed(self) -> float:
        return max(0.0, self._clock() - self.started_at)

    def soft_expired(self) -> bool:
        return self._clock() >= self.soft_deadline

    def hard_remaining(self) -> float:
        return max(0.0, self.hard_deadline - self._clock())

    def ensure_can_start_phase(self, phase: str) -> None:
        """Do not begin a new parser/writer/retry phase after the soft stop."""
        if self.soft_expired():
            raise BasicDeadlineExceeded(
                "basic-operation soft stop reached before starting {}".format(
                    phase))

    def check_hard(self) -> None:
        if self._clock() >= self.hard_deadline:
            raise BasicDeadlineExceeded(
                "basic operation exceeded the 55-second execution deadline")


class BasicHardWatchdog:
    """SIGALRM backstop for one basic-tool dispatch.

    Cooperative checks prevent new work after the soft stop.  On Linux, this
    watchdog interrupts Python or a waiting subprocess at the absolute hard
    deadline.  Non-main-thread/non-POSIX callers still receive before/after
    deadline checks, which keeps unit tests and unsupported hosts functional.
    """

    def __init__(self, budget: BasicResponseBudget):
        self.budget = budget
        self._armed = False
        self._old_handler = None
        self._old_timer: Optional[Tuple[float, float]] = None
        self._entered_at = 0.0

    @staticmethod
    def _can_arm() -> bool:
        return (hasattr(signal, "SIGALRM")
                and hasattr(signal, "setitimer")
                and threading.current_thread() is threading.main_thread())

    def _handle_alarm(self, signum, frame) -> None:
        raise BasicDeadlineExceeded(
            "basic operation exceeded the 55-second execution deadline")

    def __enter__(self):
        self.budget.ensure_can_start_phase("basic tool execution")
        remaining = self.budget.hard_remaining()
        if remaining <= 0:
            self.budget.check_hard()
        if self._can_arm():
            self._entered_at = time.monotonic()
            self._old_handler = signal.getsignal(signal.SIGALRM)
            self._old_timer = signal.getitimer(signal.ITIMER_REAL)
            signal.signal(signal.SIGALRM, self._handle_alarm)
            signal.setitimer(signal.ITIMER_REAL, remaining)
            self._armed = True
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._armed:
            signal.setitimer(signal.ITIMER_REAL, 0.0)
            signal.signal(signal.SIGALRM, self._old_handler)
            if self._old_timer and self._old_timer[0] > 0:
                elapsed = max(0.0, time.monotonic() - self._entered_at)
                restored = max(0.000001, self._old_timer[0] - elapsed)
                signal.setitimer(
                    signal.ITIMER_REAL, restored, self._old_timer[1])
            self._armed = False
        if exc_type is None:
            self.budget.check_hard()
        return False


class AdvancedResponseBudget:
    """Absolute advanced-operation deadlines measured from request receipt.

    The optimizer uses the soft deadline cooperatively.  ``candidate_timeout``
    reserves enough time to validate a useful result before allowing another
    black-box rewrite to start.  The hard deadline is only a last-resort
    interruption; normal operation returns a verified checkpoint earlier.
    """

    def __init__(self, started_at: float,
                 soft_stop_s: float = ADVANCED_SOFT_STOP_S,
                 hard_stop_s: float = ADVANCED_HARD_STOP_S,
                 clock: Callable[[], float] = time.monotonic):
        self.started_at = float(started_at)
        self.soft_deadline = self.started_at + float(soft_stop_s)
        self.hard_deadline = self.started_at + float(hard_stop_s)
        self._clock = clock
        self._verification_samples = []
        self.verified_checkpoint = None
        self.verified_checkpoint_state = {}

    def elapsed(self) -> float:
        return max(0.0, self._clock() - self.started_at)

    def soft_remaining(self) -> float:
        return max(0.0, self.soft_deadline - self._clock())

    def hard_remaining(self) -> float:
        return max(0.0, self.hard_deadline - self._clock())

    def soft_expired(self) -> bool:
        return self._clock() >= self.soft_deadline

    def ensure_can_start_phase(self, phase: str) -> None:
        if self.soft_expired():
            raise AdvancedDeadlineExceeded(
                "advanced-operation soft stop reached before starting "
                "{}".format(phase))

    def check_hard(self) -> None:
        if self._clock() >= self.hard_deadline:
            raise AdvancedDeadlineExceeded(
                "advanced operation exceeded the 294-second execution "
                "deadline")

    def verification_reserve(self, gate_count: int = 0) -> float:
        """Return the time that must remain after launching a candidate."""
        size_reserve = 50.0 if int(gate_count or 0) > 20_000 else 25.0
        if not self._verification_samples:
            return size_reserve
        observed = self._verification_samples[-1] * 1.5 + 5.0
        return min(75.0, max(size_reserve, observed))

    def record_verification(self, elapsed_s: float) -> None:
        if elapsed_s >= 0:
            self._verification_samples.append(float(elapsed_s))
            del self._verification_samples[:-4]

    def set_verified_checkpoint(self, design, state_updates=None) -> None:
        """Publish an isolated proven design for the hard-watchdog fallback."""
        self.verified_checkpoint = design
        self.verified_checkpoint_state = dict(state_updates or {})

    def candidate_timeout(self, requested_s: float, expected_s: float,
                          gate_count: int = 0,
                          cleanup_reserve_s: float = 8.0
                          ) -> Optional[float]:
        """Bound one candidate while retaining cleanup and proof time.

        Returning ``None`` means the candidate must not be launched.  A
        candidate is admitted only when its expected run fits before the soft
        stop in addition to the adaptive verification reserve.
        """
        available = (self.soft_remaining()
                     - self.verification_reserve(gate_count)
                     - float(cleanup_reserve_s))
        if available < max(1.0, float(expected_s)):
            return None
        return max(1.0, min(float(requested_s), available))

    def verification_timeout(self, gate_count: int = 0) -> Optional[float]:
        """Time available for a proof, retaining one second before hard stop."""
        available = self.hard_remaining() - 1.0
        if available < 1.0:
            return None
        return min(120.0, available)


class AdvancedHardWatchdog:
    """SIGALRM backstop for an advanced deterministic tool dispatch."""

    def __init__(self, budget: AdvancedResponseBudget):
        self.budget = budget
        self._armed = False
        self._old_handler = None
        self._old_timer: Optional[Tuple[float, float]] = None
        self._entered_at = 0.0

    @staticmethod
    def _can_arm() -> bool:
        return (hasattr(signal, "SIGALRM")
                and hasattr(signal, "setitimer")
                and threading.current_thread() is threading.main_thread())

    def _handle_alarm(self, signum, frame) -> None:
        raise AdvancedDeadlineExceeded(
            "advanced operation exceeded the 294-second execution deadline")

    def __enter__(self):
        remaining = self.budget.hard_remaining()
        if remaining <= 0:
            self.budget.check_hard()
        if self._can_arm():
            self._entered_at = time.monotonic()
            self._old_handler = signal.getsignal(signal.SIGALRM)
            self._old_timer = signal.getitimer(signal.ITIMER_REAL)
            signal.signal(signal.SIGALRM, self._handle_alarm)
            signal.setitimer(signal.ITIMER_REAL, remaining)
            self._armed = True
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._armed:
            signal.setitimer(signal.ITIMER_REAL, 0.0)
            signal.signal(signal.SIGALRM, self._old_handler)
            if self._old_timer and self._old_timer[0] > 0:
                elapsed = max(0.0, time.monotonic() - self._entered_at)
                restored = max(0.000001, self._old_timer[0] - elapsed)
                signal.setitimer(
                    signal.ITIMER_REAL, restored, self._old_timer[1])
            self._armed = False
        if exc_type is None:
            self.budget.check_hard()
        return False
