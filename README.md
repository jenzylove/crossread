# Crossread

**Two builders, two model families, one spec. Every place they disagree is a misreading caught before it ships.**

Crossread is a four-seat factory in Band Desktop. On every stage, Builder A (Claude, Python) and Builder B (DeepSeek, Go) build the service separately from the same spec. The Verifier sends identical request sequences to both builds and to its own oracle, built from the spec. The Lead rules on every difference by quoting the deciding spec sentence. The builder that misread the spec then fixes its code. A stage ships only when the two builds and the oracle agree.

Starfield Labs x BAND Dark Factory buildathon, **Exposure** track. Team **jdollar**.

---

## Result

All four stages were built by the band in one room, in one run, from one dispatch. The official harness in isolated mode, the way the judges run it, gives:

| Folder | Claims | Shipped checks passed | Final commit |
|---|---|---|---|
| [`stage-1/`](stage-1) | stage 1 | 100% | `521cc53` |
| [`stage-2/`](stage-2) | stage 2 | 100% | `b1a8d29` |
| [`stage-3/`](stage-3) | stage 3 | 100% | `1d66f9f` |
| [`stage-4/`](stage-4) | stage 4 | 100% | `ac97e01` |

No folder also passes the next stage's suite, so each one holds the answer to its own stage only. This was checked again on a fresh clone of this repository before submitting.

| | |
|---|---|
| Seat time, first to last message in the room | 44 h 16 min (Sat 19 Dec 23:11 UTC to Mon 21 Dec 19:27 UTC), about 5 h of it a host network outage |
| Spec misreadings caught and ruled | 12 across the four stages, 6 of them in the build that ships |
| Final gate on stage 4 | 0 differences between A, B and the oracle over 1,503 request sequences (about 250k requests) |
| Human messages in the room | 2: the dispatch, and one note after the network outage ([`FACTORY.md`](FACTORY.md#what-failed-and-what-we-would-change)) |
| Model spend | Claude Sonnet 5.5 for three seats ([`usage.json`](usage.json)); Builder B on Fortytwo cost $5.65 |

## Start here

| Want to | Go to |
|---|---|
| See how the factory works and how to stand it up | [`FACTORY.md`](FACTORY.md) |
| Read what each seat was told | [`mandates/`](mandates): four generic mandates, exactly as the seats ran them |
| Read the whole collaboration | [`room.json`](room.json): the full room session downloaded from Band, unedited apart from one redacted test token |
| See what the agents used | [`usage.json`](usage.json) from `harness usage`; Builder B's tokens and spend are in [`FACTORY.md`](FACTORY.md#measured-time-and-spend) |
| Run a stage | `stage-N/RUN.md`: one command builds and starts that stage's service |

## Judge fast path

1. **Check the entry the way you grade it.** From the event kit:
   ```sh
   python -m harness check <this repo> --track exposure
   python -m harness run --track exposure --repo <this repo> --all --mode isolated
   ```
   The first command passes gates 1, 2 and the mandate half of gate 4. The second claims stages 1, 2, 3 and 4.
2. **Watch a misreading get caught.** In `room.json`, go to `2026-12-19T23:44Z`. The Verifier's first batch reports that A answers 405 for a wrong method and 404 for a malformed id, where B answers differently (D1 and D2). The Lead rules on each by quoting the spec. A's fix arrives as commit `6d205b9`, whose message cites ruling L1.8.
3. **Watch a late one.** At `2026-12-21T05:55Z`, the Verifier reports D7: Builder B's paging cursor compared a joined string instead of the id pair. A and the oracle agreed with each other. The Lead rules against B within the same minute, and B fixes it.
4. **Match the commits to the room.** `git log` shows 9 commits under `stage-N/`, all made by the Lead seat during the run. Each fix commit names the ruling or difference it closes (`D3`, `D4`, `L3.6`, `P1`, …), and that id appears in the room where it was found.

## How it works

```mermaid
flowchart LR
    H[One dispatch] --> L[Lead<br/>numbers every testable<br/>sentence into a ledger]
    L -->|spec + ledger| A[Builder A<br/>Claude Code, Python<br/>ships in stage-N/]
    L -->|spec + ledger| B[Builder B<br/>OpenCode, DeepSeek, Go<br/>never submitted]
    L -->|spec + ledger| V[Verifier<br/>probes, oracle,<br/>differential driver]
    A --> V
    B --> V
    V -->|each difference, with<br/>the request sequence| L
    L -->|ruling that quotes the spec| A
    L -->|ruling that quotes the spec| B
    V -->|0 differences, probes pass,<br/>limits hold, official check passes| F[Stage final<br/>Lead commits]

    style F fill:#1f6f3f,color:#fff
```

- **Why two builders.** Only part of each stage's tests ships, and the rest come from the spec text. One builder can't see its own misreading. Two builders on different model families, in different languages, rarely misread the same sentence the same way.
- **Why an oracle too.** When A and B both match the Verifier's spec-built oracle, the difference is settled by evidence, not by a vote.
- **Why a ledger.** Every rejection and ruling names a ledger line (`R<stage>.<n>`) or a ruling (`L<stage>.<n>`), so a fix can be traced from the room to the commit.

## What it caught

| Stage | Differences ruled | In the build that ships |
|---|---|---|
| 1 | D1 malformed id, D2 unknown route or method, R1.14 latency under 50 concurrent readers | D2, R1.14 |
| 2 | none | — |
| 3 | D3 check order, D4 plan search (both builds), L3.6 re-import floor, P1 plan speed, D5 pruning | D3, D4, L3.6, P1 |
| 4 | D6 check order, D7 paging cursor, D8 speed and memory at 2 vCPU and 3 GiB, D9 import regression | none |

The full table, with each ruling, is in [`FACTORY.md`](FACTORY.md#what-it-caught).

## Limits

- Plans on fleets far above the spec's stated volumes (about 140k open exposures with dense requirements) can take over 1 s. Every stated volume passes with room to spare.
- The patch policy is the spec's starting policy. The mandates allow optimizing it only in a later stage's copy, and stage 4 is the last stage, so no policy pass was made.
- The official checks here are the shipped portion. The judges' full suites decide which stages count.

## Built during the event

The factory design and the four mandates were written before the run. Every line under `stage-N/` was written by the seats in the room during the run, from Sun 20 Dec 00:05 WAT to Mon 21 Dec 20:27 WAT. Nobody rewrote the history. The commits after `ac97e01` add only these documents, `mandates/`, `room.json` and `usage.json`.

**AI use:** the four seats are AI coding agents: three Claude Code seats on `claude-sonnet-5-5`, and one OpenCode seat on DeepSeek V4.1 Flash through Fortytwo. Claude Code also helped write these documents. The factory design is ours.

Built by JDollar ([jenzylove](https://github.com/jenzylove)).
