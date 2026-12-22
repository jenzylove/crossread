# FACTORY: Crossread

## Idea

Only a small part of each stage's tests ships. The rest are hidden and come straight from the spec text. One builder can't see its own misreadings of that text. Two builders on different model families, writing in different languages, rarely misread the same sentence the same way. So any place where their answers differ is a misreading to settle before it ships.

## Seats

| Seat | Harness | Model | Effort | Owns |
|---|---|---|---|---|
| Lead | Claude Code | `claude-sonnet-5-5` | high | Ledger, handoffs, rulings, commits, deciding when a stage is final |
| Builder A | Claude Code | `claude-sonnet-5-5` | high | The shipped service, in Python, in `stage-N/` |
| Builder B | OpenCode | `fortytwo/deepseek/deepseek-v4.1-flash-1017` (Fortytwo hosted API) | harness default | An independent second build, in Go, in a separate folder that is never submitted |
| Verifier | Claude Code | `claude-sonnet-5-5` | high | Ledger probes, a differential driver with its own oracle, load and durability checks, the official checks |

The mandates in `mandates/` are generic. They describe roles, handoffs and when to reject work. Everything about the track came from the one dispatch.

### Standing it up

1. In Band Desktop, create four local agents named `lead`, `builder-a`, `builder-b` and `verifier`. Give each one the harness and model above, and paste its mandate as its instructions.
2. Install Docker; the Verifier builds every service from a clean container. Give each agent its own working folder:
   - `result/`: a git repository; Builder A works here.
   - `shadow/`: Builder B works here.
   - `verify/`: the Verifier works here.
   - The Lead works from the parent folder.
3. Add all four agents to one room. Post a single dispatch to `@lead` that holds the track, the location of the spec and the official checks, and the folder paths. After that, the band runs without further input.
4. To keep the run clean:
   - Run Claude Code with `ENABLE_CLAUDEAI_MCP_SERVERS=false`, so account connectors don't reach the seats.
   - Park any personal skills.
   - Stop every seat in any practice room before dispatching.

## The stage loop

1. **Ledger.** The Lead opens a stage's spec only when that stage starts. It numbers every testable sentence as `R<stage>.<n>`. Over the four stages that came to 94, 45, 26 and 38 lines.
2. **Parallel handoff.** The Lead sends the full spec and the ledger to Builder A, Builder B and the Verifier at the same time. The builders never see each other's code.
3. **Differential.** The Verifier writes one probe per ledger line and an oracle, working from the spec text only. It sends identical random request sequences, valid and invalid, to A, B and the oracle, and records every response that differs.
4. **Ruling.** The Lead rules on each difference by quoting the deciding spec sentence. It sends the fix to the builder that was wrong and records the ruling (`L<stage>.<n>`).
5. **Gate.** A stage is final only when all of these hold:
   - zero differences over the agreed number of sequences;
   - every probe passes on A's build;
   - the stated limits hold (1 s per request at 2 vCPU and 3 GiB, concurrency, hard-kill durability, upgrade from the previous stage);
   - the official isolated check passes on the committed revision.

## What it caught

| ID | Stage | Who was wrong | What the builders disagreed on | Ruling / fix |
|---|---|---|---|---|
| D1 | 1 | B | Malformed id in a path: A answered 404, B 422 | L1.7: 404. B fixed |
| D2 | 1 | A | Unknown route or method: A 405, B 404 | L1.8: 404. A fixed (`6d205b9`) |
| R1.14 | 1 | A | Over 1 s under 50 concurrent readers at the largest volume | A fixed (`521cc53`) |
| — | 2 | — | No differences | — |
| D3 | 3 | A | Check order on a repeated query parameter vs an unknown id | L3.7. A fixed (`afef55e`) |
| D4 | 3 | A and B | A capped its plan search and returned empty plans; B was exact but slow, 2–53 s | No cap, exact and fast. A `018811f`, B pruning |
| L3.6 | 3 | A | A wrongly applied a floor when re-importing its own export | A fixed (`1d66f9f`) |
| P1 | 3 | A | Plan time on dense fleets | A fixed (`1d66f9f`) |
| D5 | 3 | B | Pruning dropped valid upgrade sets: 9 vs 11 upgrades, wrong order, a different simulator loss | B fixed |
| D6 | 4 | B | Check order on a repeated parameter vs an unknown id | B fixed |
| D7 | 4 | B | Paging cursor compared a joined string instead of the id pair | B fixed |
| D8/D8b | 4 | B | 15–19 s worst case and 2.99 GiB under load at 2 vCPU and 3 GiB | B redesigned its reads and journal: worst case 0.36 s |
| D9 | 4 | B | After export and import, new advisories didn't match imported scans | B fixed |

Six of these findings were in the build that ships (Builder A), and each was fixed before that stage went final. Each one surfaced as a difference against Builder B or against the Verifier's oracle, which is built from the spec. At the final gate, A `ac97e01` and B `be422fe` had zero differences over 1,503 sequences (about 250k steps). All 16 probes passed, all 20 upgrades passed, every request finished within 1 s under load, and the service survived 3 hard-kill cycles.

## Measured time and spend

**Time.** Delivery time, from the first to the last seat message in `room.json`, was 44 h 16 min (Sat 19 Dec 23:11 UTC to Mon 21 Dec 19:27 UTC). About 5 hours of it was a network outage on the host (see below).

| Stage | Start (WAT) | Final (WAT) |
|---|---|---|
| 1 | Sun 00:11 | Sun 03:10 |
| 2 | Sun 03:10 | Sun 06:10 |
| 3 | Sun 06:10 | Sun 22:46 (official check) |
| 4 | Sun 22:53 | Mon 20:21 (official check) |

**Claude Code seats (`usage.json`):** `claude-sonnet-5-5` across 6 sessions used:

| Token type | Count |
|---|---|
| Input | 3,984 |
| Cache write | 7,533,560 |
| Cache read | 362,177,112 |
| Output | 1,400,265 |

Three of the six are short sessions from the practice-room spill described below. Most of the cache-read volume is the Verifier checking on its long-running results.

**Builder B (OpenCode with Fortytwo; not in `usage.json`):** 11 sessions and 1,045 model calls. Band starts a new session after each idle stop.

| Token type | Count |
|---|---|
| Input | 2,611,675 |
| Output | 1,296,154 |
| Cache read | 206,236,288 |

Spend: $5.65 (5.6459), from the Fortytwo account. OpenCode records no dollar cost for this provider.

## What failed, and what we would change

- **The Verifier was the bottleneck.** Its mandate capped each comparison run at 200 sequences and 15 minutes, but not the number of runs per gate. On stages 3 and 4 a full gate meant 15 runs of 200 sequences, at about 8 minutes each, polled every 2 minutes. That's over an hour per confirmation pass. Next time: cap the runs per gate, run batches in parallel, and give the whole gate a time limit.
- **Builder B was slower and less careful than A.** Every stage-4 finding was B's, and D9 was a regression introduced by B's own fix. The second build still paid for itself: A's stage-1 and stage-3 misreadings showed up as differences against B. But each round on B cost a full verifier pass. Next time: re-run only what a fix could affect, then do the full set once, as the mandate already says.
- **Practice-room spill.** When the seats were started, they resumed in the old practice room on stale notices for about 4 minutes before being stopped there through Band's room setting. Next time: stop every seat in practice rooms before dispatch.
- **Network outage.** The host lost internet from about 01:39 to 06:39 WAT on Monday. One seat's turn ended with an API error, Band dropped two messages after retrying, and the room sat idle. Restarting Band reconnected the seats, but nothing was waiting to wake them. A single human message to the Verifier, stating the outage and its finished results, restarted the run. It's the only human message after the dispatch. Next time: put the run on a stable connection, and have the Lead re-send its last handoff after any reconnect.
- **No policy pass.** The mandate allows optimizing a scored policy only in a later stage's copy, and a final folder never changes. So stage 4 keeps the starting policy as the spec words it.

## How it catches a bad result

- Two builds on different model families and languages must agree exactly with each other and with the Verifier's oracle, which is built from the spec.
- Every rejection names the ledger line, the failing input and the observed output.
- Every ruling quotes the spec and is written into the ledger, so later stages inherit it.
- Stated limits are checked at their stated values: 1 s per request at 2 vCPU and 3 GiB, concurrency, hard kill, and upgrade from the previous stage.
- A folder is final only after the official isolated check passes on its committed revision. A final folder is never changed again.
