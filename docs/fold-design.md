# CTM-Fold: One Main Conversation, Folded

Status: implemented, tested offline and run once with real pi sub conversations and models (2026-11-26); not yet used for real work; see sections 8 and 9. The mainline `ctm2` stays as it is.

## 1. Why

CTM (`ctm2`) extracts each message into typed items (constraints, decisions, facts...) stored as the primary memory, and assembles
each executor's context from them. When its organization goes wrong - a message given to the wrong work, two works merged, a
status set to done, a valid decision replaced, a one-time instruction recorded as a rule - the next contexts are built on the error,
and the work cannot go on correctly. The original words are only sources of the items, so repairing the organization means
repairing many derived items by hand.

The user's decision (2026-11-26):

1. **The record is primary.** Everything said in the main conversation, everything sent to a sub conversation and everything
   it returned is kept unchanged. The work tree, the assignment of messages to works, the pinned rules and the summaries are an
   index over the record: views that can be wrong and are then rebuilt, never a replacement of the words.
2. **The main conversation only talks; sub conversations work.** Unlike Grok Bot and the usual super agents, where long-lived sub
   agents hold local knowledge and the main conversation only dispatches, the knowledge stays in the main conversation: what a sub
   conversation returns is folded back into it, and a sub conversation can be reused or replaced by a new one at any time.
3. **Judgments are separate calls outside the conversation** (option B), each with its own prompt that explains its use and the
   cost of its errors, so that weaker models do them well. The model that answers the user does not organize its own context.

## 2. What stays from the concept model

The concept model ([ctm-concept-model.md](ctm-concept-model.md)) still holds for: one continuous conversation with the user; work
(Goals and Tasks) rather than topics as the unit; the root layer (persona, the user's preferences and global rules); the scopes of
constraints (a work's rules reach its subtree, object rules follow the object, global rules everything); authority (the user's
words and edits over CTM's inference; executor reports never replace what the user said); replacement with time; resolution by
distance (3.2: L0 handle, L1 card, L2 details, L3 original text); asking or acting by reversibility; executors get the user's
own words and the context, never a paraphrase.

What changes is the representation of memory and the carrier of context, below.

## 3. Data

All tables are append-only. Nothing is updated in place or deleted; "current" is computed.

- **Entries** (the record): `user` (a message, with the UI selection), `ctm` (what CTM says in the main conversation), `dispatch`
  (the exact input given to a sub conversation), `return` (a sub conversation's reply, with the files it changed), `note`.
- **Facts** (the index), each with time, source (`user`, `ctm`, `sub`) and optionally the fact it replaces:
  - `branch`: a work - title, purpose, parent, kind (goal or task), status, working directory. A later fact on the same branch
    changes one field.
  - `assign`: which branch an entry (or a part of it, a quoted span) belongs to. A reassignment replaces the earlier fact.
  - `rule`: a pinned statement - constraint, decision (in force, rejected or questioned), guidance or fact - with its scope
    (global, a branch, an object) and the entries that ground it; the user's words quoted, not paraphrased.
  - `fold`: the summary of one return (what was done, changed, verified, open, failed): the folded form of that episode.
  - `sub`: a sub conversation - its branch, session file, state, the last entry it has seen.
  - `retract`: undoes the fact it replaces (an undo is a new fact; undoing it again restates the old one).

A fact is current when no later fact replaces it. "As of time T" is the same computation over facts before T, so any state of the
index can be shown and restored.

## 4. Views (folding)

A view is assembled by code for one call; nothing in it is stored as memory.

- **Outline**: the tree of branches. Every branch at L0 (title, status, last activity); the branches near the focus (the current
  branch, its path, its recently active siblings, the branches with a working sub conversation or waiting for the user) at L1
  (purpose, latest state, open items).
- **A branch unfolded**: its entries in original text, oldest first. The branch's history is a series of episodes (a dispatch
  and its return); earlier episodes appear as their `fold` summaries and the latest ones in full (resolution by distance inside the
  branch). A folded episode can always be unfolded again: its text is in the record.
- **Pinned**: the current rules that apply to the branch - global, on its path, on the objects it touches - in the user's words,
  with rejected approaches marked. They are never hidden inside a folded summary.
- **Recent conversation**: the last turns of the main conversation in original text, whatever branch they belong to (they are what
  a short message refers to).

## 5. Flow

**A user message**
1. *Assign* (a call): which branch each part of the message belongs to - an existing branch, a new branch (title, purpose, parent),
   or CTM itself (a question about memory, a remark to CTM) - and what to do with it: send it to the branch's sub conversation,
   answer from memory, look without changing anything (a question about the current state of a project: a read-only sub
   conversation), ask the user first, or stop or pause a branch. A new branch gets its working directory from the message, else
   from its parent.
2. Code records the assignment facts and dispatches: the branch's sub conversation if it has one and the branch continues
   (otherwise a new one); the input is the user's words of this part plus the unfolded branch for a new sub conversation, or the
   entries it has not seen yet for a reused one. Code says in the main conversation where it went.
3. *Answer* (a call, only when a part is for CTM): from the outline and the unfolded branches the question concerns.
4. *Rules* (a call, after dispatch, off the waiting path): what in the message is to be pinned, at which scope, and what it
   replaces.

**A sub conversation returns**
1. The reply is recorded as a `return` entry assigned to the branch.
2. *Fold* (a call): the summary of this episode, whether it is finished, blocked, asks the user something or needs a decision, what
   the user should be told, and the findings to keep (locations, environment, decisions the user took). Findings reported by a sub
   conversation are kept as reported, never as the user's words.
3. Code records the `fold` fact, updates the branch's state, relays to the user; a sub conversation that stopped within its
   task without needing the user is told to continue.

**Structure** (a call, from time to time and when a level gets new branches): grouping under Goals, parents, renames. A merge,
marking a branch done or abandoned, and a move across Goals are proposals the user confirms; the other changes are applied and
listed with an undo.

## 6. Recovery

Because the index is a set of replaceable facts over an unchanged record:
- every change CTM makes to the organization is listed in the main conversation with an undo;
- an entry can be reassigned to another branch; the branch views and the next inputs follow at once;
- a replaced rule can be restored (a `retract` of the replacement);
- a branch can be returned to its state before a given message (the facts after it, for that branch, are retracted);
- after a correction, the branch's sub conversation receives what changed (rules no longer in force, a decision restored, an entry
  that was not for it); or a new sub conversation starts from the corrected branch;
- every sub conversation a branch has used stays listed and can be opened in pi directly.

## 7. Scenarios

- **S1 Go on with the current work**: assign → the current branch; its sub conversation gets the words; nothing else changes.
- **S2 Back to a work from last week, in passing**: the recent conversation does not contain it; assign finds it in the outline
  (L0 titles of all branches, L1 cards near the focus); a new sub conversation starts from the unfolded branch, whose earlier
  episodes appear as folds and whose pinned rules are in front.
- **S3 Wrong assignment**: the user moves the message; the reassignment replaces the fact; the wrong branch's sub conversation is
  told the message was not for it; the right branch's sub conversation receives it.
- **S4 A return while the user talks about something else**: it is folded into its branch; the main conversation shows a short
  relay; the outline changes for the next call only.
- **S5 A global rule changed inside a branch**: rules pins it at global scope, replacing the old one; every sub conversation
  receives the new rule with its next input.
- **S6 A finished branch reopened**: its old sub conversation's scene may have changed; assign says to start a new one; the new
  one gets the unfolded branch, so nothing learned is lost.

## 8. Evaluation

Before runtime use: replay a window of real, interleaved history (user messages and the replies that were given) through the main
conversation, and at sampled messages compare what the next reply actually used (two judges, from hindsight) against the folded
view, the full history and a flat summary - coverage and size. Assignment is checked against two judges' agreed labels. Data not
used before; each run under 30 minutes.

### Results (2026-11-26, assign)

Replays of real interleaved history (40 user messages per window; the reply actually given is the return; ctm2's work tree at
the window's start as the warm start). Two annotators (opus, terra) labelled each message from hindsight; only agreed labels count.

- Cold start (one window, no tree): the mechanism works - assign median 8 s, fold 15 s after a return, outline about 1,000
  characters, new sub conversation input median 4,500 characters - but about a third of the messages went to the wrong work: new
  works squeezed into the one existing branch, and short messages to the branch most recently talked about.
- Warm start, first prompt (diagnosis windows W2, W3): existing works 37/40 in W2; in W3 no new work was opened (0/35). The
  analyses chose to continue a work because "continuing keeps the context": opening a new work did lose the context of the work
  it builds on. Added: a new work records the works it builds on (`builds_on`), and its first input carries their latest.
- Candidate B (the costs restated, builds_on asked for; windows not used before): no gain (new works 0/21, 22→24/24, 6/6). Not
  adopted. The new failure seen: new pieces of a work that already has parts were attached to the whole.
- Candidate C (B plus what the arrangement of works means: a work with parts stands for the whole, a new piece is a new part;
  three more unused windows): new works opened 2→24/27 in one window, unchanged in the others (30/31, 3/7); agreed existing
  works unchanged (33/33, 3/4, 4/4); pairs of different works kept apart 435→471/477. **Adopted** as the assign prompt.
- Still open: after a new work is opened, later different new works tend to be added to it (one window, both versions); short
  messages between two working works are asked about or guessed (asking is counted apart; it is the intended behaviour).

Data, labels and scripts stay outside Git (`research/fold-replay`).

Run with real pi sub conversations and models (a scratch directory, five messages: a new work, a follow-up that also set a rule,
a question about the rule, an unrelated new work, back to the first): all five handled as intended; handling a message took
5.6-9.0 s, the work 12-24 s; the rule was pinned (object scope) and reached the reused sub conversation with its next input,
together with what was said about the other work in between; the question was answered from the record without an agent.

### Head to head with ctm2 (2026-11-26)

Four windows used by neither design before (30 messages each, 118 messages; two dropped: one harness error, one ctm2 memory call
that failed on malformed model output), the same start (ctm2's memory cut at the window's start; CTM-Fold's index built from it,
with the whole earlier record), both systems as they are, the reply actually given as the agent's reply. Two annotators.

| | ctm2 | CTM-Fold |
|---|---|---|
| Agreed existing work chosen right | 49/54 (91%) | 48/54 (89%; 2 more asked first) |
| Agreed new work opened | 9/43 (21%) | 20/43 (47%) |
| Agreed same-work pairs kept together | 403/457 (88%) | 408/457 (89%) |
| Agreed different-work pairs kept apart | 789/1135 (70%) | 1013/1135 (89%) |
| What the actual reply needed from earlier work, in a new executor's context (block 4 method; 432 of 504 ratings agreed) | complete 71%, absent 33 items | complete 72%, absent 27 items |
| Context of a new executor, median | 13,900 characters | 19,800 characters |
| Model calls per message with its reply | 6 (ref, deliver, remember, replace, control, progress) | 3 (assign, rules, fold) |
| Input tokens per message with its reply, median | 18,500 | about 12,000 (7,400 measured here without rules, plus rules about 4,700 measured earlier) |
| Waiting until the message is sent on, median | 17.5 s | 7.6 s |

Per window the two win in different places: ctm2 kept every existing work right where all but four messages were existing work
(23/23); CTM-Fold opened new works where ctm2 put 25 new-work messages into one existing work, and kept two works apart
where ctm2 mixed them. Contexts: CTM-Fold held items ctm2 lacked in two windows, ctm2 items CTM-Fold lacked in the window where
CTM-Fold had misassigned messages (a context is built for the work each system chose).

Found and fixed during this run: building the outline over a long record re-read every assignment per branch (29 s for 14,000
entries; now one cached pass, 0.3 s); a new sub conversation's input grew with the branch's whole history (2.5 million
characters for a work of several months; now resolution falls with distance - the latest episodes in full, the twelve before
as words and folds, earlier entries one line each, the earliest as one line naming their range - median 11,800, largest 26,000).
A question about a work is now part of that work's history (as ctm2's side questions).

### Rules: recorded, or reached? (2026-11-26)

On the head-to-head windows, CTM-Fold pinned 3 of 9 rules two annotators agreed on (ctm2 8; ctm2 also recorded 12 one-time
statements as rules, CTM-Fold 3). Its rules prompt left "the thing to be done this time" to the record. The user's view: not
recording is fine as long as the context carries it when needed. Measured that way, the record did carry all of them to the same
work at the window's end, but the user's words fade with distance (about 40 episodes later one of two was gone) and never reach
another work touching the same object. Changed accordingly, without another call: the fold marks the user's words in its episode
that keep holding (`lasting`; a later fold can mark them `no_longer`), and a new sub conversation gets them in full at any distance;
the rules judgment pins only what must reach other works (global, an object, a larger work); a work's rules are all given, the
others the 20 closest in meaning; object rules are chosen by meaning, not by the name appearing.

Then, on five more windows (21 agreed lasting rules; both systems replayed in full from the same start), whether each rule is in
a new executor's context (terra; "in the recent conversation of other works" lines and other works' cards excluded as rules):

| | ctm2 | CTM-Fold |
|---|---|---|
| The same work, at the window's end | 21/21 (3 partial) | 18/18 of those assigned to a work (3 messages were asked about instead) |
| The same work, 40 episodes later (ctm2: its recorded items; its exchanges go after 6 turns) | 12 complete, 9 partial | 17 complete |
| Another work touching the object, or anywhere for a global rule | 2 complete, 2 partial of 4 | 4/4 |
| A rule of one work given as a rule to an unrelated work | 1 (made into general behaviour guidance) | 1 (pinned global; the annotators: one work) |

## 8a. Decisions carried over from ctm2

Applied (each was evaluated or settled in ctm2; the wording of the borrowed prompts is ctm2's, adapted, and still to be measured
in this design):

| From ctm2 | Basis there | Here |
|---|---|---|
| New executors get the recent conversation in original text and the nearest sibling's latest exchanges | Block 4: what new executors lacked came from siblings and other works, none from the same work; block D: a request often builds on what was just done elsewhere | A new sub conversation's input has the latest turns of the main conversation and the latest entries of the most recently active sibling |
| Numbered items waiting for the user; a short reply answers one of them | Pending items and displays (11-20) | Assign sees what each work is waiting for the user to answer |
| A question memory cannot answer goes to a read-only execution | Queries (5.3) | An answer not found in the record starts a read-only look |
| An agent's question that the user's words already settle is answered for them; irreversible actions need the user's explicit words | Control layer (block E) | A `proxy` judgment before the user is asked |
| Progress summary V4 (uses, costs of wrong and missing entries, traced or self-reported) and the control layer's stop kinds | Progress V4 adopted after the English check; control V2 | The fold prompt; the tool calls of the round reach it |
| Constraint or guidance ("would the user call it a mistake?"); the thing to be done this time and one-message limits are not rules | Memory V6; the pilot trial where "this time" became a lasting object rule | The rules prompt |
| Working directory: from the message, the parent, then the work it builds on | 11-11 | A new branch's working directory |
| Timing, model use and every correction recorded; a usage report | Goal 6 (measurable cost), the pilot's report | `events.jsonl` and `python -m context_tree.fold.report --root <directory>` |
| Documents keep verified and unverified apart | Working agreement | The working agreement |

Already the same: dispatch before memory writes; one modifier per working directory; no overall length budget (resolution by
distance); models chosen per role; replies give what later work needs; rules quoted in the user's words, withdrawal as a negation
that replaces; executor reports never replace the user's words; recovery, backups and release for pi.

Not carried over yet: `ctm.md` and annotation proposals (here object rules reach agents in their input); documents and behaviour
guidance; structure maintenance (Goals, parents, merge proposals); milestones of long rounds; external changes; the planner.

## 9. Implementation and status

| Module | What it does |
|---|---|
| `memory.py` | The record (entries) and the index (facts) in SQLite, both append-only; current and as-of reads; undo (`retract`) and undoing an undo; branches, assignments, rules, folds, sub conversations |
| `views.py` | Outline (L0 for all, L1 near the focus), a branch unfolded (latest returns in full, earlier ones as folds), pinned rules (object rules only where the work mentions the object), recent conversation; the input of a new sub conversation and what a reused one receives (the words, the whole rule set when it changed, corrections, what was said elsewhere since) |
| `judge.py` | The judgments: assign, answer, rules, fold, proxy (answer an agent's question from the user's words) |
| `flow.py` | A user message (recorded first, then handled, so a failed handling can be repeated), a return (folded, relayed or continued), corrections (move, undo) |
| `runtime.py` | Sub conversations as pi RPC sessions; one modifying sub conversation per working directory |
| `report.py` | The usage report from `events.jsonl`: waiting time, model use per role, corrections by kind, questions answered for the user, where the user went around CTM |
| `app.py`, `server.py`, `static/index.html`, `__main__.py` | The application and its page: conversation; works; the selected work's session with its fold structure (each input records how every entry appeared in it - in full, folded, one line, counted, still holding; the panel shows the last input's sections and sizes and how its rules were chosen, groups the episodes by how they were folded, and switches between what the work's agent has seen in all its inputs and the last input only; any input can be read as sent); a work's page with rules, the words that still hold, sub conversations (continue in pi directly) and how the work was organized (undo) |

Run: `python -m context_tree.fold --root <directory> [--port 8766] [--open]` (the directory is private: keep it outside Git).
Not losing work, as in the pilot: memory copied at every start and daily (14 kept); sub conversations cut off by a stop are listed
with Continue and Leave; a message whose handling failed can be handled again; any sub conversation can be released for pi.

Models per role (as measured for ctm2): assign and fold `gemini-4-argon`, rules and answer `gemini-3.8-flash`.

Tests: `tests/test_fold.py` (record and index, flow, interleaving, move and undo, folded history for a fresh sub conversation),
`tests/test_fold_app.py` (the application with a fake pi: return, recovery after a stop, retry, release, undo).

Not done yet: the structure judgment (grouping under Goals, parents, merge proposals); returning a branch to its state before a
given message; documents and behaviour guidance; research items. The evaluation of section 8 is next.

