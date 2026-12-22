# Crossread

Entry for the Starfield Labs x BAND Dark Factory buildathon, **Exposure** track.

Team: jdollar

Crossread is a Band Desktop factory with four seats. Two builders write each stage separately from the spec, on two model families and in two languages. A verifier sends the same requests to both builds and to its own oracle. Every difference becomes a ruling from the lead that quotes the spec. Then the builder that was wrong fixes its code.

## Result

All four stages are complete. The final isolated check (`harness run --all --mode isolated`) gives:

| Folder | Claims | Final commit |
|---|---|---|
| `stage-1/` | stage 1 | `521cc53` |
| `stage-2/` | stage 2 | `b1a8d29` |
| `stage-3/` | stage 3 | `1d66f9f` |
| `stage-4/` | stage 4 | `ac97e01` |

## How to read this repository

| Path | What it is |
|---|---|
| `FACTORY.md` | The factory: seats, design choices, what failed, measured time and spend, how it catches bad work |
| `mandates/` | One mandate per seat, exactly as the seats ran them |
| `room.json` | The full room session, downloaded from Band and left unchanged |
| `usage.json` | Token use by the Claude Code seats (`harness usage`); Builder B's use is in `FACTORY.md` |
| `stage-N/` | Each stage's complete service; its `RUN.md` builds and starts it |

Every commit under `stage-N/` was made by the Lead seat in the room. Nobody rewrote the history. The last commit adds only these documents, `mandates/`, `room.json` and `usage.json`.

## Running a stage

Each `stage-N/RUN.md` gives the single command that builds and starts that stage's service. To check every folder the way the judges do, run this from the event kit:

```sh
python -m harness run --track exposure --repo <this repo> --all --mode isolated
```
