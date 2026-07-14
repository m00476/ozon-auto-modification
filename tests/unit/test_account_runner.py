import pytest

from ozon_repair.orchestration.runner import AccountRunner, AccountRunState
from ozon_repair.orchestration.safety import SafetyPolicy


class FakeWorkflow:
    def __init__(
        self, *, authenticated: bool = True, failures: dict[str, Exception] | None = None
    ) -> None:
        self.authenticated = authenticated
        self.failures = failures or {}
        self.calls: list[str] = []
        self.repair_budgets: list[int] = []

    async def check_login(self, account_id: int) -> bool:
        self.calls.append("login")
        return self.authenticated

    async def verify_shop_context(self, account_id: int) -> None:
        self.calls.append("context")
        self._raise_if_needed("context")

    async def scan(self, account_id: int) -> None:
        self.calls.append("scan")
        self._raise_if_needed("scan")

    async def classify(self, account_id: int) -> None:
        self.calls.append("classify")
        self._raise_if_needed("classify")

    async def translate(self, account_id: int) -> None:
        self.calls.append("translate")
        self._raise_if_needed("translate")

    async def repair(self, account_id: int, max_submissions: int) -> int:
        self.calls.append("repair")
        self.repair_budgets.append(max_submissions)
        self._raise_if_needed("repair")
        return 1

    async def schedule_verification(self, account_id: int) -> None:
        self.calls.append("verify")
        self._raise_if_needed("verify")

    def _raise_if_needed(self, stage: str) -> None:
        error = self.failures.get(stage)
        if error is not None:
            raise error


@pytest.mark.asyncio
async def test_waiting_account_does_not_block_other_accounts() -> None:
    waiting = FakeWorkflow(authenticated=False)
    healthy = FakeWorkflow()
    runner = AccountRunner(
        workflow_for_account={1: waiting, 2: healthy}.__getitem__,
        safety_policy=SafetyPolicy(),
        per_account_submission_limit=2,
        daily_submission_limit=2,
    )

    results = await runner.run_accounts([1, 2])

    assert results[1].state is AccountRunState.WAITING_FOR_LOGIN
    assert results[2].state is AccountRunState.COMPLETED
    assert waiting.calls == ["login"]
    assert healthy.calls == [
        "login",
        "context",
        "scan",
        "classify",
        "translate",
        "repair",
        "verify",
    ]


@pytest.mark.asyncio
async def test_limits_are_checked_before_browser_repair() -> None:
    workflow = FakeWorkflow()
    runner = AccountRunner(
        workflow_for_account={1: workflow}.__getitem__,
        safety_policy=SafetyPolicy(),
        per_account_submission_limit=0,
        daily_submission_limit=10,
    )

    result = await runner.run_account(1)

    assert result.state is AccountRunState.LIMIT_REACHED
    assert workflow.calls == ["login", "context", "scan", "classify", "translate"]


@pytest.mark.asyncio
async def test_repair_receives_remaining_account_and_daily_submission_budget() -> None:
    workflow = FakeWorkflow()
    runner = AccountRunner(
        workflow_for_account={1: workflow}.__getitem__,
        safety_policy=SafetyPolicy(),
        per_account_submission_limit=2,
        daily_submission_limit=1,
    )

    result = await runner.run_account(1)

    assert result.state is AccountRunState.COMPLETED
    assert workflow.repair_budgets == [1]


@pytest.mark.asyncio
async def test_repeated_same_failure_opens_circuit_and_persists_run_reason() -> None:
    reasons: list[str] = []
    policy = SafetyPolicy(max_consecutive_same_failures=2, persist_circuit_reason=reasons.append)
    broken = FakeWorkflow(failures={"repair": RuntimeError("selector_missing")})
    runner = AccountRunner(
        workflow_for_account={1: broken}.__getitem__,
        safety_policy=policy,
        per_account_submission_limit=2,
        daily_submission_limit=10,
    )

    first = await runner.run_account(1)
    second = await runner.run_account(1)

    assert first.state is AccountRunState.FAILED
    assert second.state is AccountRunState.CIRCUIT_OPEN
    assert reasons == ["selector_missing"]
