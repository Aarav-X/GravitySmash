# Windows performance report

For whoever judges whether Tiller is fast and stable enough. Date: 16 December 2026.

**There are no Windows measurements yet.** Every row is `BLOCKED — REQUIRES WINDOWS`. Mac numbers are left out, because they say nothing about Windows.

| Case | What is measured | Limit | Result |
| --- | --- | --- | --- |
| WIN-PERF-001 | Ten starts, until the engine runs | All ten start | BLOCKED — REQUIRES WINDOWS |
| WIN-PERF-002 | Idle load, 5 minutes (3 in the workflow) | Average CPU under 3 %, memory grows by less than 50 MB | BLOCKED — REQUIRES WINDOWS |
| WIN-PERF-003 | 15 minutes of use | No crash, memory settles | BLOCKED — REQUIRES WINDOWS |
| WIN-PERF-004 | 30 minutes, different apps | The same | BLOCKED — REQUIRES WINDOWS |
| WIN-PERF-005 | 60 minutes, with voice | The same | BLOCKED — REQUIRES WINDOWS |
| WIN-PERF-006 | Stop on a busy computer | Within a second | BLOCKED — REQUIRES WINDOWS |
| WIN-PERF-007 | The engine is ended by force | Starts again, does not continue the task | BLOCKED — REQUIRES WINDOWS |
| WIN-PERF-008 | Sleep and wake | The request stopped, the next one works | BLOCKED — REQUIRES WINDOWS |

## How it is measured

`validate.ps1` adds up all processes in Tiller's folder every 5 seconds: CPU as a share of the whole computer, and working memory. Shared memory is counted once per process, so the total is a little too high. The first two cases run by themselves. During the others the script measures while you use the app. The rows go to `artifacts/windows-validation/performance`.

The limits are our own starting values. Adjust them after the first real measurements.
