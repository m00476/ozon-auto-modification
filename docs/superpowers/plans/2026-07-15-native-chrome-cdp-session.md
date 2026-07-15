# Native Chrome CDP Session Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace Playwright-launched Chrome with a native Windows Chrome process that Playwright connects to over loopback CDP, then complete one supervised read-only Ozon scan of at most 100 products.

**Architecture:** A focused `NativeChromeLauncher` owns only native process startup, `DevToolsActivePort` discovery, and process cleanup. `BrowserSessionManager` keeps its existing public account-session API, but internally connects Playwright to the launcher endpoint with `connect_over_cdp` and reuses Chrome's default context. Existing login, company verification, scanner, repositories, scheduler, and write-operation gates remain unchanged.

**Tech Stack:** Python 3.12, asyncio subprocesses, Playwright async API/CDP, pytest/pytest-asyncio, FastAPI, Windows Google Chrome.

---

## File structure

- Create `src/ozon_repair/browser/native_chrome.py`: native Chrome lifecycle and `DevToolsActivePort` parsing.
- Create `tests/unit/test_native_chrome.py`: launcher argument, endpoint discovery, timeout, and cleanup tests.
- Modify `src/ozon_repair/browser/sessions.py`: connect launcher output through Playwright CDP while preserving the existing public API.
- Rewrite `tests/integration/test_sessions.py`: verify CDP connection, default-context reuse, duplicate protection, and cleanup.
- Modify `src/ozon_repair/main.py`: inject the production native launcher into the shared browser session manager.
- Modify `tests/unit/test_app.py`: prove production lifespan wiring starts and closes the CDP-backed manager without invoking a real browser.
- Update `docs/model-collaboration/conversations/2026-07-14-live-scan-verification-runbook.md`: document the native Chrome/CDP gate and reversible profile migration.

### Task 1: Native Chrome launcher

**Files:**
- Create: `src/ozon_repair/browser/native_chrome.py`
- Create: `tests/unit/test_native_chrome.py`

- [ ] **Step 1: Write failing tests for minimal arguments and endpoint discovery**

Create a fake async process factory that captures its positional arguments and returns a process with `returncode=None`, `terminate()`, `kill()`, and `wait()`. During the injected sleep callback, write:

```text
43127
/devtools/browser/test-id
```

to `profile_dir / "DevToolsActivePort"`. Assert:

```python
launched = await launcher.launch(profile_dir=profile, start_url="https://seller.ozon.ru/")

assert launched.endpoint_url == "http://127.0.0.1:43127"
assert captured_args == (
    str(chrome_path),
    f"--user-data-dir={profile}",
    "--remote-debugging-address=127.0.0.1",
    "--remote-debugging-port=0",
    "https://seller.ozon.ru/",
)
```

Also assert a stale `DevToolsActivePort` is removed before process startup.

- [ ] **Step 2: Run the focused test and verify RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_native_chrome.py -q -p no:cacheprovider
```

Expected: collection fails because `ozon_repair.browser.native_chrome` does not exist.

- [ ] **Step 3: Implement the launcher**

Create the file with this implementation:

```python
import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class LaunchedChrome:
    process: Any
    endpoint_url: str

    async def close(self, timeout_seconds: float = 5.0) -> None:
        if self.process.returncode is not None:
            return
        self.process.terminate()
        try:
            await asyncio.wait_for(self.process.wait(), timeout_seconds)
        except TimeoutError:
            self.process.kill()
            await self.process.wait()


class NativeChromeLaunchError(RuntimeError):
    pass


class NativeChromeLauncher:
    def __init__(
        self,
        *,
        chrome_path: Path = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        timeout_seconds: float = 30.0,
        poll_seconds: float = 0.1,
        process_factory: Any = asyncio.create_subprocess_exec,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._chrome_path = chrome_path
        self._timeout_seconds = timeout_seconds
        self._poll_seconds = poll_seconds
        self._process_factory = process_factory
        self._sleep = sleep

    async def launch(self, *, profile_dir: Path, start_url: str) -> LaunchedChrome:
        if not self._chrome_path.is_file():
            raise NativeChromeLaunchError("Chrome executable was not found")
        profile_dir.mkdir(parents=True, exist_ok=True)
        port_file = profile_dir / "DevToolsActivePort"
        port_file.unlink(missing_ok=True)
        process = await self._process_factory(
            str(self._chrome_path),
            f"--user-data-dir={profile_dir}",
            "--remote-debugging-address=127.0.0.1",
            "--remote-debugging-port=0",
            start_url,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        launched = LaunchedChrome(process=process, endpoint_url="")
        deadline = time.monotonic() + self._timeout_seconds
        while time.monotonic() < deadline:
            if process.returncode is not None:
                await launched.close()
                raise NativeChromeLaunchError("Chrome exited before debugging was ready")
            if port_file.is_file():
                try:
                    port = int(port_file.read_text(encoding="utf-8").splitlines()[0])
                    if not 1 <= port <= 65535:
                        raise ValueError
                except (IndexError, ValueError):
                    await launched.close()
                    raise NativeChromeLaunchError("Chrome debugging endpoint was invalid")
                launched.endpoint_url = f"http://127.0.0.1:{port}"
                return launched
            await self._sleep(self._poll_seconds)
        await launched.close()
        raise NativeChromeLaunchError("Chrome debugging endpoint was not ready")
```

`launch()` must validate `chrome_path.is_file()`, create the profile directory, remove only the stale `DevToolsActivePort` file, start Chrome with the exact five arguments asserted above and stdio set to `asyncio.subprocess.DEVNULL`, then poll with `time.monotonic()` until the first line is an integer in `1..65535`. On process exit, malformed file, or timeout, call the launched process cleanup and raise `NativeChromeLaunchError` without including the full profile path or endpoint in the message.

`LaunchedChrome.close()` must return immediately if the process already exited; otherwise call `terminate()`, await `wait()` with `asyncio.wait_for`, and use `kill()` plus `wait()` only after timeout.

- [ ] **Step 4: Add failing-path tests and make them pass**

Add tests for:

```python
with pytest.raises(NativeChromeLaunchError, match="Chrome executable was not found"):
    await missing_launcher.launch(profile_dir=profile, start_url=SELLER_URL)

with pytest.raises(NativeChromeLaunchError, match="Chrome debugging endpoint was not ready"):
    await timeout_launcher.launch(profile_dir=profile, start_url=SELLER_URL)

assert fake_process.terminated is True
```

Run the focused test again. Expected: all tests in `test_native_chrome.py` pass.

- [ ] **Step 5: Commit Task 1**

```powershell
git add src/ozon_repair/browser/native_chrome.py tests/unit/test_native_chrome.py
git commit -m "feat: launch native Chrome for local CDP"
```

### Task 2: CDP-backed account sessions

**Files:**
- Modify: `src/ozon_repair/browser/sessions.py`
- Rewrite: `tests/integration/test_sessions.py`

- [ ] **Step 1: Rewrite the session test for the desired API**

Use a fake launcher whose `launch()` records `profile_dir` and returns a fake `LaunchedChrome`. Use a fake Chromium exposing only:

```python
async def connect_over_cdp(self, endpoint_url: str, **kwargs: object) -> FakeBrowser:
    self.calls.append((endpoint_url, kwargs))
    return self.browser
```

The fake browser must expose `contexts=[fake_context]` and `close()`. Assert:

```python
manager = BrowserSessionManager(
    chromium=chromium,
    profiles_dir=tmp_path / "profiles",
    launcher=launcher,
)
context = await manager.activate(account_id=42)

assert context is fake_context
assert launcher.profile_dirs == [tmp_path / "profiles" / "account-42"]
assert chromium.calls == [("http://127.0.0.1:43127", {"timeout": 30_000})]
assert not hasattr(chromium, "launch_persistent_context")
```

Keep the duplicate activation assertion. After `close(account_id=42)`, assert both the fake browser connection and fake native process are closed, then verify reactivation succeeds.

- [ ] **Step 2: Run the focused test and verify RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\integration\test_sessions.py -q -p no:cacheprovider
```

Expected: failure because `BrowserSessionManager` does not accept `launcher` and still calls `launch_persistent_context`.

- [ ] **Step 3: Implement CDP session activation and cleanup**

Change the constructor to require a `NativeChromeLauncher`, and maintain three per-account maps:

```python
self._contexts: dict[int, Any] = {}
self._browsers: dict[int, Any] = {}
self._launched: dict[int, LaunchedChrome] = {}
```

In `activate()`:

```python
launched = await self._launcher.launch(
    profile_dir=profile_dir,
    start_url="https://seller.ozon.ru/",
)
try:
    browser = await self._chromium.connect_over_cdp(
        launched.endpoint_url,
        timeout=self._timeout_ms,
    )
    if not browser.contexts:
        raise BrowserSessionError("Chrome did not expose a default browser context")
except Exception:
    await launched.close()
    raise
```

Cache `browser.contexts[0]`, the browser, and launched process only after all validation succeeds. `close()` must pop the three objects in a `finally`-safe order, call `await browser.close()` first, then `await launched.close()` even if browser closure fails. Preserve `_activating`, `_closing`, `DuplicateSessionError`, `get_context()`, `get_or_activate()`, and `close_all()` behavior.

- [ ] **Step 4: Test connection and cleanup failures**

Add tests proving a CDP exception and an empty `browser.contexts` list both close the native process and leave `get_context(account_id=42) is None`.

Run the focused session tests. Expected: all pass.

- [ ] **Step 5: Commit Task 2**

```powershell
git add src/ozon_repair/browser/sessions.py tests/integration/test_sessions.py
git commit -m "feat: connect account sessions over local CDP"
```

### Task 3: Production wiring and regression safety

**Files:**
- Modify: `src/ozon_repair/main.py`
- Modify: `tests/unit/test_app.py`

- [ ] **Step 1: Add a failing production-lifespan wiring test**

Patch `ozon_repair.main.NativeChromeLauncher`, `ozon_repair.main.async_playwright`, and `ozon_repair.main.BrowserSessionManager`. Start the FastAPI lifespan and assert the session manager receives the production Chromium object, `settings.data_dir / "profiles"`, and the launcher instance. Assert the same manager is injected into both `LocalLoginService.sessions` and `LocalScanControlService.sessions`, and `close_all()` runs during shutdown.

- [ ] **Step 2: Run the test and verify RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_app.py -q -p no:cacheprovider
```

Expected: failure because production wiring does not create or inject `NativeChromeLauncher`.

- [ ] **Step 3: Add the production launcher wiring**

Import `NativeChromeLauncher` in `main.py` and construct the manager as:

```python
sessions = BrowserSessionManager(
    chromium=playwright.chromium,
    profiles_dir=settings.data_dir / "profiles",
    launcher=NativeChromeLauncher(),
)
```

Do not change login navigation, scan services, scheduler behavior, HTTP routes, CSRF protection, or formal-operation gates.

- [ ] **Step 4: Run focused and full local verification**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_native_chrome.py tests\integration\test_sessions.py tests\unit\test_app.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
```

Expected: focused tests pass; full suite passes with only the existing opt-in real-profile skip and known warning; Ruff, compileall, and diff check pass.

- [ ] **Step 5: Commit Task 3**

```powershell
git add src/ozon_repair/main.py tests/unit/test_app.py
git commit -m "feat: wire native Chrome sessions into production"
```

### Task 4: Runbook and reversible profile migration

**Files:**
- Modify: `docs/model-collaboration/conversations/2026-07-14-live-scan-verification-runbook.md`
- Runtime directories under: `data/live-pilot-2026-07-15-03/profiles/`

- [ ] **Step 1: Document the new compatibility gate**

Add these mandatory runbook checks before a real scan:

```text
1. Native Chrome starts with only user-data-dir, loopback debugging address, dynamic debugging port, and initial URL.
2. Ozon Seller renders normally after CDP connects; any fab_chlg page aborts the run.
3. DevTools endpoint and browser profile contents are never copied to logs or reports.
4. Profile migration is rename-only and retains the blocked Playwright profile as a timestamped backup.
```

- [ ] **Step 2: Commit the runbook update**

```powershell
git add docs/model-collaboration/conversations/2026-07-14-live-scan-verification-runbook.md
git commit -m "docs: add native Chrome live-scan gate"
```

- [ ] **Step 3: Stop local services and close only the pilot Chrome**

Identify processes by the exact pilot data/profile path. Request normal window closure first and wait for exit. If the window does not close, stop only those exact matching processes. Verify no process still has either pilot profile path in its command line.

- [ ] **Step 4: Perform a reversible profile migration**

Resolve and verify all paths remain inside:

```text
D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03\profiles
```

Then rename, never delete or overwrite:

```text
account-1 -> account-1-playwright-blocked-20260715
manual-probe-account-1 -> account-1
```

Abort if either destination already exists or the logged-in source directory is missing.

### Task 5: Supervised CDP compatibility and one-page live scan

**Files:**
- Runtime data only: `data/live-pilot-2026-07-15-03/`

- [ ] **Step 1: Start the updated localhost app**

Start `ozon_repair.main` with the existing pilot data directory, hidden server window, stdout/stderr redirected to new pilot log files, and confirm `GET http://127.0.0.1:8765/` returns 200.

- [ ] **Step 2: Initialize account 1 and stop at the compatibility gate**

Call `POST /api/accounts/1/login/initialize` with the current CSRF token. Verify from the native Chrome command line that the profile is `account-1`, debugging address is loopback, and the process does not contain Playwright's bulk default flags such as `--disable-extensions`, `--enable-automation`, or `--no-sandbox`.

Ask the employee to confirm the visible page is normal. Do not continue if Ozon shows `fab_chlg`.

- [ ] **Step 3: Reverify login**

After visual confirmation, call `POST /api/accounts/1/login/reverify`. Require:

```json
{"account_id":"1","status":"authenticated"}
```

Any other state stops the run before scanning.

- [ ] **Step 4: Execute exactly one live read-only scan**

Call exactly once:

```http
POST /api/control/scan
Content-Type: application/json

{"mode":"scan","account_id":1,"shop_id":1}
```

Do not repeat automatically on any error. Existing service limits the automation scan to `max_pages=1`; require returned `products_seen <= 100`.

- [ ] **Step 5: Collect and verify the bounded evidence**

Read `/api/history`, `/api/tasks/history`, and local SQLite counts without printing secrets. Record only status, account code, shop display name, product/error/task counts, and redacted error summaries. Confirm no request or history entry represents item update, draft completion, repair, formal mode, or submission.

- [ ] **Step 6: Shut down the pilot cleanly**

Close only the managed pilot Chrome and local server, then verify port 8765 is no longer listening. Do not remove either the active profile or the diagnostic backup.

## Plan self-review

- Spec coverage: native startup, loopback CDP, default-context reuse, lifecycle, profile migration, compatibility gate, one-page scan, write-operation prohibition, and bounded evidence are each covered by Tasks 1-5.
- Placeholder scan: clean; every implementation and failure-path step is explicit.
- Type consistency: `NativeChromeLauncher.launch()` returns `LaunchedChrome`; `BrowserSessionManager` consumes `endpoint_url`, stores the browser/context/launch objects, and preserves its current public methods.
- Scope: the plan changes only browser startup/session wiring and the supervised pilot procedure; scanning, classification, submission, translation, and scheduling semantics are unchanged.
