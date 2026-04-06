from __future__ import annotations

from dataclasses import dataclass, field
from time import perf_counter


class RunBudgetExceeded(RuntimeError):
    def __init__(self, message: str, *, phase: str | None = None) -> None:
        super().__init__(message)
        self.phase = phase


@dataclass(slots=True)
class RunBudgetTracker:
    total_budget_ms: int
    recovery_reserve_ms: int
    phase_budgets_ms: dict[str, int]
    _started_at: float = field(default_factory=perf_counter)
    _phase_started_at: dict[str, float] = field(default_factory=dict)
    _phase_spent_ms: dict[str, int] = field(default_factory=dict)
    _active_phase: str | None = None

    def begin_phase(self, phase: str) -> int:
        allowed_ms = self.allowed_ms_for_phase(phase)
        if allowed_ms <= 0:
            raise RunBudgetExceeded(self._budget_exhausted_message(phase), phase=phase)
        self._phase_started_at[phase] = perf_counter()
        self._active_phase = phase
        return allowed_ms

    def finish_phase(self, phase: str) -> int:
        started_at = self._phase_started_at.pop(phase, None)
        if started_at is None:
            if self._active_phase == phase:
                self._active_phase = None
            return self.phase_spent_ms(phase)

        elapsed_ms = max(0, int((perf_counter() - started_at) * 1000))
        self._phase_spent_ms[phase] = self._phase_spent_ms.get(phase, 0) + elapsed_ms
        if self._active_phase == phase:
            self._active_phase = None
        return self._phase_spent_ms[phase]

    def allowed_ms_for_phase(self, phase: str) -> int:
        phase_remaining_ms = self.phase_remaining_ms(phase)
        if phase == "recovery":
            return phase_remaining_ms
        return min(phase_remaining_ms, self.remaining_work_ms())

    def remaining_total_ms(self) -> int:
        return max(0, self.total_budget_ms - self.elapsed_total_ms())

    def remaining_work_ms(self) -> int:
        return max(0, self.remaining_total_ms() - self.recovery_reserve_remaining_ms())

    def recovery_reserve_remaining_ms(self) -> int:
        return self.phase_remaining_ms("recovery")

    def elapsed_total_ms(self) -> int:
        return max(0, int((perf_counter() - self._started_at) * 1000))

    def phase_spent_ms(self, phase: str) -> int:
        spent_ms = self._phase_spent_ms.get(phase, 0)
        started_at = self._phase_started_at.get(phase)
        if started_at is None:
            return spent_ms
        return spent_ms + max(0, int((perf_counter() - started_at) * 1000))

    def phase_remaining_ms(self, phase: str) -> int:
        budget_ms = self.phase_budgets_ms.get(phase, 0)
        return max(0, budget_ms - self.phase_spent_ms(phase))

    def snapshot(self) -> dict[str, object]:
        phase_spent_ms = {
            phase: self.phase_spent_ms(phase)
            for phase in self.phase_budgets_ms
        }
        phase_remaining_ms = {
            phase: max(0, self.phase_budgets_ms.get(phase, 0) - phase_spent_ms.get(phase, 0))
            for phase in self.phase_budgets_ms
        }
        return {
            "total_budget_ms": self.total_budget_ms,
            "remaining_budget_ms": self.remaining_total_ms(),
            "recovery_reserve_ms": self.recovery_reserve_ms,
            "remaining_recovery_reserve_ms": self.recovery_reserve_remaining_ms(),
            "phase_budgets_ms": dict(self.phase_budgets_ms),
            "phase_spent_ms": phase_spent_ms,
            "phase_remaining_ms": phase_remaining_ms,
            "active_phase_budget_remaining_ms": (
                phase_remaining_ms.get(self._active_phase, 0) if self._active_phase is not None else None
            ),
        }

    def _budget_exhausted_message(self, phase: str) -> str:
        phase_remaining_ms = self.phase_remaining_ms(phase)
        total_remaining_ms = self.remaining_total_ms()
        reserve_remaining_ms = self.recovery_reserve_remaining_ms()
        if phase_remaining_ms <= 0:
            return f"The {phase} phase exhausted its budget before the mission could finish."
        if phase != "recovery" and self.remaining_work_ms() <= 0:
            return (
                "The run exhausted its active-work budget and is preserving the remaining time for recovery."
            )
        return (
            f"The {phase} phase ran out of time. Remaining total budget: {total_remaining_ms}ms. "
            f"Remaining recovery reserve: {reserve_remaining_ms}ms."
        )


def allocate_phase_budgets(
    *,
    total_budget_ms: int,
    recovery_reserve_ms: int,
    phase_weights: dict[str, int],
) -> dict[str, int]:
    usable_budget_ms = max(0, total_budget_ms - recovery_reserve_ms)
    positive_weights = {phase: max(0, weight) for phase, weight in phase_weights.items() if phase != "recovery"}
    total_weight = sum(positive_weights.values())

    allocations: dict[str, int] = {}
    if total_weight <= 0:
        allocations.update({phase: 0 for phase in positive_weights})
    else:
        remaining_ms = usable_budget_ms
        ordered_phases = list(positive_weights)
        for index, phase in enumerate(ordered_phases):
            if index == len(ordered_phases) - 1:
                allocation_ms = remaining_ms
            else:
                allocation_ms = int(usable_budget_ms * (positive_weights[phase] / total_weight))
                allocation_ms = min(remaining_ms, allocation_ms)
            allocations[phase] = max(0, allocation_ms)
            remaining_ms -= allocations[phase]

    allocations["recovery"] = max(0, recovery_reserve_ms)
    return allocations
