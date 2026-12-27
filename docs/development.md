# Development

## Local environment

Use Python 3.10+. The only runtime third-party dependency is `requests`; SQLite, data classes and CLI tooling are from the standard library.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
context-tree-auth --help      # model credentials (see authentication.md)
context-tree --help           # the pilot page
```

To build a wheel:

```sh
python -m pip wheel . --no-deps --wheel-dir dist
```

No release or PyPI availability is implied by the project name or version. The code is under the [MIT License](../LICENSE).

## Layout

The design is the [CTM concept model](ctm-concept-model.md); which concept items are wired into the running flow, and how each was
evaluated, is in [implementation status](implementation-status.md). The history of earlier designs and code is in [evolution](evolution.md).

- `src/context_tree/ctm2/`: CTM itself. `store.py` (SQLite items, edges and events with valid time and replacement), `tree.py`, and one module
  per part of the message flow: `ref.py` (pointing and objects), `candidates.py`, `deliver.py`, `remember.py` (memory writes and replacement checks),
  `context.py` (executor context and forwards), `execution.py`, `control.py`, `progress.py`, `relay.py`, `query.py` and `recall.py`,
  `lifecycle.py`, `maintain_store.py`, `documents.py`, `objectfiles.py` (CTM's own `ctm.md` records and annotation proposals), `root.py`,
  `ui.py`; `pipeline.py` (`CTM`) runs the flow.
- `src/context_tree/pilot/`: the local page (`app.py`, `server.py`, `static/index.html`), pi sessions as executors (`pi_rpc.py`), the on-disk
  vector cache (`vectors.py`), the import of recent history (`bootstrap.py`) and the usage report (`report.py`).
- `src/context_tree/common/`: model transport (`llm.py`), credentials (`auth.py`) and the data directory (`config.py`).
- `src/context_tree/tools/auth.py`: the credential tool behind `context-tree-auth`.

Each prompt exists in its current version only (the module's `PROMPT`, or `REPLACE`, `STRUCTURE`, `GOALS`, `ROUTE`); a candidate under
evaluation is passed in as a parameter. Earlier versions and their evaluations are in [block evaluations](block-evaluation.md) and the git history.

## Running the pilot

```sh
python -m context_tree --root <CTM directory> [--port 8765] [--open]
```

The CTM directory holds the runtime data: `ctm.sqlite` (memory), `vectors.sqlite`, `ctm-state.json`, `conversation.jsonl`, `events.jsonl`,
`sessions/` (executor pi sessions), `logs/`, `records/`, `behavior/`, `work/`, `sends/` (the last input of each executor), `backups/`.
Executors and other subprocesses start without windows.

## Not losing work

The work itself does not live in CTM: each executor is an ordinary pi session (`sessions/`), and changes are in their repositories.
When CTM stops or fails, the pilot keeps the work going:

- **An execution cut off by a stop or crash** (its pi process ends with the pilot) is shown in the conversation after the restart,
  with *Continue it* (the same session resumes and checks what was already done) and *Leave it for now*. A request that was waiting
  for its working directory and never started is sent again as it was. Nothing is sent again by itself.
- **A message CTM could not handle** stays in the conversation with *Send it again*; nothing was sent to an executor. If the failure
  came after the message was delivered, the work goes on and a notice says memory may miss what the message said.
- **Continue outside CTM**: the page of a work offers *Continue outside CTM…*, which lets go of the work's executor process and copies
  `cd "<working directory>"; pi --session "<session file>"`. When CTM is asked about the work again, it reopens the same session file,
  including what was done directly. The optional reason is recorded (`direct_use` in `events.jsonl`) for the usage report.
- **Backups of memory**: `ctm.sqlite` is copied to `backups/` at every start and once a day; the last 14 copies are kept. To restore,
  stop the pilot and copy one over `ctm.sqlite`.
- **Before stopping or restarting**, check `GET /api/status`: it lists the executors working now. Stopping cuts their round off;
  it can be continued after the restart, but the round's work in progress is redone.

## CTM-Fold (active mainline)

[CTM-Fold](fold-design.md) is the active mainline (`ctm2` / `pilot` are frozen as a read-only control): one main conversation
whose append-only record is primary, indexed by an untyped nested fold tree and compiled living knowledge pages.

```sh
python -m context_tree.fold --root <directory> [--port 8766] [--open]
python -m context_tree.fold.importer --viewer <local.db> --root <directory>           # full initial import
python -m context_tree.fold.importer --viewer <local.db> --root <directory> --sync    # incremental sync of new messages
python -m context_tree.fold.knowledge --root <directory>                              # offline knowledge consolidation
python -m context_tree.fold.report --root <directory>                                 # waiting time, model use, corrections
```

## History import

`python -m context_tree.pilot.bootstrap --root <CTM directory> --since <date>` builds the memory from earlier sessions: pi session files,
and optionally an archive in ClaudeViewer's format (`CONTEXT_TREE_HISTORY_DB`, `CONTEXT_TREE_HISTORY_LIB`). Sessions under
`CONTEXT_TREE_EXCLUDE_DIRS`, sessions whose first message starts with one of `CONTEXT_TREE_AUTOMATED_PREFIXES`, and connection tests
(`CONTEXT_TREE_PROBE_PATTERNS`) are left out. The other
settings are listed in the [README](../README.md#configuration).

## Usage report

`python -m context_tree.pilot.report --root <CTM directory> [--since <date>] [--judge]` counts messages, waiting, corrections, executor stops,
CTM's own `ctm.md` records and proposals, and errors; real use is the evaluation data from here on.

## Checks

Offline tests stub the model calls; each file runs on its own:

```sh
for f in tests/test_*.py; do PYTHONPATH=src python "$f" || exit 1; done
```

The browser check drives the page with Playwright and the installed Edge. It changes data, so run it against a copy of a CTM directory:

```sh
python -m context_tree --root <copy> --port 8799
python tests/browser_pilot_ui.py
```

## Private data

Session records, CTM directories, credentials and evaluation data are private and stay outside Git.
