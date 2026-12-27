# CTM-Fold: One Main Conversation, Folded

Status: **active mainline** (promoted 2026-12-26; `ctm2` / `pilot` frozen as a read-only control). Sections 3-7 describe the dual-index design (one tree of untyped, nested folds + compiled living knowledge pages maintained by offline consolidation); implemented and tested offline, with evaluations in section 8b.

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

What changes is the representation of memory and the carrier of context, below. Not taken from the concept model: the Goal and
Task types (any node can be a work; larger works emerge by grouping, 3.1) and resolution by distance with fixed levels L0-L3
(replaced by a cut by activation with a spread from the focus, 4).

## 3. One tree of folds

### 3.1 Why the nodes have no types and the tree no fixed depth

The user's requirement (2026-11-26): folding builds the tree; the levels of folding are not typed, and their number is not fixed.

- **What level a thing is has no fixed answer.** The same work is a project seen from one side and a step of a larger one seen from
  another, and it changes: a small repair grows into a project, a plan shrinks into one change. With types (Goal, Task, phase,
  episode) every node first needs a classification that does not help the work and can be wrong (ctm2 had a Goals prompt, a
  structure prompt and reclassification). Without types this whole kind of error does not exist.
- **Every type brings its own rules**: its own prompt, its own assembly, its own special cases. Untyped, there are two
  operations - fold these into one node, unfold a node - the same at every level: one judgment, one prompt, testable once and
  within reach of weaker models.
- **Work and folding are the same act.** The main conversation is the root; nodes appear by folding what belongs together; "a
  work" is the name for some nodes. An executor, a working directory or rules can be attached to any node: attributes, not types.
- **The depth follows the material.** A thing of a few messages needs one level; a work of 3,800 messages needs several. A fixed
  depth pads the short and flattens the long; the first version had one level of folds below the works, and a long work's earlier
  history was left as a count of entries (section 8).
- **Like chunks in memory**: chunks of chunks with no prescribed levels; what is familiar is merged into larger chunks; how often
  and how recently a chunk is used decides how readily it comes back (3.4).
- **One kind of reorganization**: splitting, merging, moving, inserting or removing a level are all changes of parents, followed by
  refolding what they touch; all are undone the same way, and all can be rebuilt from the record.

### 3.2 The record (unchanged)

Entries, append-only: `user` (a message, with the UI selection), `ctm` (what CTM says in the main conversation), `dispatch` (the
exact input given to an executor, with how every node and entry appeared in it), `return` (an executor's reply, with the files it
changed), `note`. Entries are never changed; everything below is an index over them, can be wrong, and is then rebuilt.

### 3.3 Nodes

A node has an id, a parent, a title (a short handle the user recognizes) and its **folded form**. Its children are entries and
nodes, in time order; a child node's time is its first entry's. Optional attributes: a purpose (in the user's words), a state (open,
working, waiting, finished, abandoned), a working directory (inherited down the tree), the nodes it builds on, executors (sub
conversations) attached to it, the holds scoped to it. The root is the main conversation.

**What a fold is for.** Folding reduces the burden of memory; the details stay in the record and are unfolded when needed. A folded
form is therefore not a store of content: it lets whoever reads it, without reading the details, (1) decide rightly whether to open
it, and (2) know what must be known when it is not opened. Its readers: *place* (which node a new message belongs to: it needs what
tells this node apart from its neighbours), an executor (to go on: it needs what holds now, and to know what it can ask for),
*answer* (where the answer is), the user on the page (to recognize it), the parent's fold (to fold it further). So a folded form has
three parts and nothing else:
- **Identity and cues**: what it is, the objects, files, names and terms involved - what makes it recognizable, tells it apart from
  its neighbours and lets it be found by meaning.
- **What holds now**: the state, the decisions in force and the approaches rejected, findings (where things are, how they work), what
  is open - each citing the children it comes from; what was replaced is left out.
- **Contents**: one line per child saying what is in it, so a reader knows which one to open.

Not the story of the process ("first A, then B was found, then C was tried"). The costs: a missing cue hides something relevant and
nobody opens it - a silent miss, the worst error; a missing conclusion makes an executor redo work or contradict a decision; a long
fold does not reduce the burden. So cues are kept generously (names and objects are cheap), details are not.

**When to fold.** Groups follow event boundaries - where a purpose changes or a unit of work closes - as people segment experience;
`SPAN` is the size limit, not the reason. A node is folded when it is read in folded form (it left the working memory of a view):
a fold nobody reads is not worth its cost, so folds are made after a node is first shown folded or when a change reaches a node
whose fold is in use, in the background.

A long entry (a return, a long message) also has a **short form**: the summary of a return written when it comes back, or the first
lines of a message.

**Span.** A node shows at most `SPAN` children one by one. When its children exceed `SPAN`, a grouping judgment groups them, by meaning and not by adjacency in time (the user's messages interleave), into new child nodes. Depth therefore grows
where the material grows, about logarithmically in its size, and every judgment over a node reads at most `SPAN` children's short or
folded forms: **the input of every judgment is bounded whatever the length of the history**. A node left with a single child is
shown as that child (the chain is skipped in views, the node stays).

### 3.4 Uses and activation

How readily a node or entry comes back follows its use, as in memory (ACT-R's base-level activation):
`base = ln Σ_j (now − t_j)^(−0.5)` over its uses `t_j`, the time counted in the user's messages (activity), so idle days do not erode
memory. Uses:
- it was created, or a child was added to it (the work went on in it);
- the user's message was placed in it, or the user opened it on the page;
- an executor, the answer or the proxy asked for it or cited it (judgments output the ids they rest on);
- a use of an entry or node is a use of each of its ancestors (they contained it).

**Being shown in a context is not a use**: otherwise what is shown is used, what is used is shown, and the same nodes stay forever.

For one view, activation adds a spread from the current focus (ACT-R's context term): closeness in the tree to the focus node and
closeness in meaning to the words at hand (embeddings). `priority = base + spread`.

**Reconsolidation.** When a node is unfolded on request, its folded form did not let the reader decide without opening it, or did
not hold what was needed: what was looked for is recorded with the use, and the next fold of that node adds it to its cues. Folds
become better cues the more they are used.

**Holds are not subject to activation** (3.5): a requirement that is rarely mentioned ("never touch production") still holds.
Activation decides how much of the episodes is shown, never whether a requirement applies.

### 3.5 Holds

What keeps holding - a requirement, a constraint, a decision in force or rejected, guidance - in the user's words, quoted, with its
scope: a node (its subtree: the node where it was said, a larger one on its path, or the root for everything) or an object (it
follows the object wherever it is touched). A later hold can replace or withdraw it; a replaced hold can be restored. One mechanism
replaces the first version's two (rules pinned by a judgment per message, and the user's words a fold marked as still holding):
with untyped nodes "this work's requirement" and "a larger work's rule" differ only in the scope node. Executor reports never
become holds; the user's words and edits do.

### 3.6 Facts (the index)

Append-only, each with time, source (`user`, `ctm`, `sub`) and optionally the fact it replaces; "current" and "as of T" are computed.

| Fact | What it says |
|---|---|
| `node` | a node: parent, title, working directory; a later fact changes fields (a move is a change of parent) |
| `place` | which node an entry (or a part of it, a quoted span) belongs to; a later one replaces it |
| `group` | these children of a node now form a new node (its id and title); undone by a `retract` (ungrouping) |
| `merge` | two nodes are one: the children of one go to the other |
| `fold` | the folded form of a node, or the short form of an entry, as of its children at the time; marks its ancestors stale |
| `hold` | a hold with its scope and the entries that ground it |
| `use` | a use of a node or entry (kind and time), for activation |
| `sub` | an executor: its node, session file, state, the last entry it has seen, notices to give it |
| `page` | a compiled knowledge page (slug, title, when to read, summary, cues, Markdown body, source nodes, status): a second, subject-oriented index over the same record (3.7) |
| `dream` | the consolidation cursor: which node folds have been consolidated into knowledge pages |
| `retract` | undoes the fact it names; a retract of a retract restores |

### 3.7 Knowledge pages (a second, subject-oriented index)

The fold tree is work-oriented (episodic): good for continuing one piece of work, weak when durable knowledge about the same
system, service, protocol, billing/ops mechanism or recurring practice is scattered across dozens of finished works. Over the
exact same append-only record, CTM-Fold maintains a second, derived index: **compiled knowledge pages** (the LLM Wiki / living
knowledge-page pattern), stored as `page` facts (so every revision is versioned and undoable) and mirrored onto disk as plain
Markdown files under `<root>/knowledge/` (`<slug>.md`, `index.md`, `log.md`).

- **Derived and rebuildable.** Every concrete claim carries its source IDs (`[N..]` / `[H..]`) and its authority/verification
  tag (`[user]`, `[verified]`, `[reported]`). Deleting any file or retracting any `page` fact loses no record; pages can always
  be rebuilt from the record and the fold tree.
- **Evolution, not overwrite.** Consolidation explicitly distinguishes `extends` (new details coexisting with earlier ones) from
  `updates` (newer work changes, corrects or overturns an earlier design, config or decision): the current section states only
  what holds now, and the replaced claim is moved to `## Superseded / History` with its absolute date (`YYYY-MM-DD`) and what
  replaced it. Pure one-off chores (cloning a repo, checking one commit, deleting temporary files) are skipped.

## 4. Views: a cut through the tree

A view is computed by code for one call; nothing in it is stored as memory. Every view is a **cut**: some nodes unfolded (their
children shown), the others folded (their folded form) or as one line (title and state); entries in full, as their short form or as
one line.

- **Recall: entry points.** As in remembering, a view starts from several entry points, not from one place in the tree:
  1. *working memory*: the focus node (where the executor works, what the question is about) with its latest children, and the
     recent conversation;
  2. *cues*: what the words at hand name or mean - nodes whose identity is close in meaning to the words, then, inside them, entries
     close in meaning (any depth: a detail can be recalled directly); an identifier the user writes that occurs verbatim proposes a
     candidate, the decision stays with the model;
  3. *familiarity*: the nodes with the highest base activation (used often and lately);
  4. *association*: from these, the nodes linked to them - the nodes they build on, the siblings next to them in time.
  Each candidate's priority is `base + spread`; those above the threshold `τ` are taken.
- **The cut.** Every entry point brings its path from the root, each ancestor as its title and identity (recalling a detail brings
  back the context it happened in); the focus is unfolded, its latest children in full whatever their activation; an entry point is
  shown as its folded form, unfolded further while its parts are above `τ`; everything else is one line or absent. The first view
  is lean on purpose: the folded forms say what is inside, so what is missing can be asked for. Size follows from the structure (at
  most `SPAN` children per unfolded node) and from what is active, not from a budget; if an input would exceed the model's real
  limit, `τ` is raised for that input and the event is logged (a safety limit, checked against how often it fires).
- **Holds for a focus**: every hold scoped to a node on its path and to the root, and the object holds closest in meaning to the
  focus when there are many; always in the user's words, at any distance.
- **Relevant knowledge pages**: pages closest in meaning to the work or question (by embeddings over title, `when_to_read`, cues
  and summary; without embeddings, the latest pages - never keyword fallbacks). A new executor gets the top relevant pages (in
  full when compact, else their summary and section headings, plus the page index; it can ask `NEED: [[slug]]` for the full page).
  *Answer* gets the top relevant pages in full and the index, and can ask to unfold any `[[slug]]`.
- **The overview for placing a message**: the same recall, with the message and the recent conversation as cues and the last
  focus as working memory: the candidate nodes with their paths, states and folded forms; what each node waits for the user to answer.
- **Recent conversation**: the last turns of the main conversation in original text, whatever node they belong to.
- Any node or entry can be unfolded by its id: by the user on the page, by a judgment (a signal in its output), by an executor (it
  asks; the return's fold passes it on, 5.2). Every unfolding on request is a use.

The dispatch entry records the cut it was built from (each node and entry: unfolded, folded, one line, in full, short form; the
holds given); the page shows it.

## 5. Flow

### 5.1 A user message

1. Recorded first (a failed handling can be repeated).
2. *Place* (a call, on the waiting path): for each part of the message - into which node (any depth), or a new node under which
   node (title, purpose); what to do (send to an executor, answer from memory, look without changing anything, ask the user first,
   stop or pause); whether to start a fresh executor; whether the words set, change or withdraw something that keeps holding (a
   signal); whether two nodes it sees are one work (a merge proposal); and, when it cannot decide without seeing inside a node,
   which nodes to unfold (one more call with them unfolded; at most two).
3. Code records `place` (and `node` for a new one) and dispatches: the executor attached to the nearest node on the path that has a
   live one continues (its session holds that subtree's work), unless *place* said fresh or that node is finished or abandoned;
   otherwise a new executor is attached to the node where the words were placed. A new executor gets the cut around its node, the
   holds, the recent conversation and the words; a continuing one gets the words, the holds when they changed since its last input,
   corrections, and what was said elsewhere since. One modifying executor per working directory.
4. *Holds* (a call, after dispatch, only when *place* signalled it): which words keep holding, for which scope (a node on the path,
   the root, an object), replacing or withdrawing which holds in force.
5. *Answer* (a call, only for parts meant for CTM): from the cut around the nodes the question concerns; it may ask to unfold nodes
   (one more call); it cites the ids it rests on. Not found in the record: a read-only look by an executor.

### 5.2 An executor returns

1. Recorded as a `return` placed in the executor's node.
2. *Fold the return* (a call, on the path of what the user sees): the return's short form; whether it is finished, blocked, asks the
   user something, needs a decision, or asks for earlier material (ids, or what it needs described - code passes it the unfolded
   nodes and continues it, no other call); what the user is told. Findings reported by an executor are kept as reported, never as
   the user's words. An executor's question the user's words already settle is answered for the user (*proxy*, which cites what it
   rests on); irreversible actions need the user's explicit words.
3. Code records the fold, relays, continues an executor that stopped within its task (at most `MAX_CONTINUES`).
4. *Fold the node* (a call, in the background, after the relay; returns arriving meanwhile are folded together): the node's
   identity and cues, what holds now, its contents, from its children's forms and the cues recorded by earlier unfoldings; whether
   the change matters to the parent (then the parent is refolded the same way, up the path while it matters).
5. *Group* (a call, only when a node's children exceed `SPAN`): which children form units - by meaning and event boundaries, the
   ongoing latest ones left as they are - each with a title and an identity line; the new nodes' full folds follow when they are
   first read folded. Long histories are grouped in bounded batches, oldest first, so a node of thousands of entries becomes a few
   levels without any call reading more than a few `SPAN`s of children.

Refolding is from the children, never by editing the node's previous folded form, so summaries are not summaries of summaries
of themselves; holds, which do not pass through folds, carry the requirements at any depth.

### 5.3 Structure

No periodic structure step. Nodes appear when *place* opens them and when a node's fold groups its children. Automatic changes
only add structure (a new node, a new group of ungrouped children); they never regroup existing groups, move nodes or merge them -
those are the user's operations on the page or proposals (*place* signals that two nodes are one; the user confirms). Every change
is a fact with an undo, listed where it happened.

### 5.4 Offline knowledge consolidation (dreaming)

Never on the user's waiting path. Runs in the background after enough new or updated node folds accumulate, on demand from the
page, or as a batch CLI (`python -m context_tree.fold.knowledge --root <directory>`).

1. *Plan*: reads the current `index` (slugs, titles, scopes, summaries, lengths) and the batch of unconsolidated node folds;
   decides which pages to create, update or split (when a page grows too large), assigns each node to 1-2 pages, and skips
   one-off operational chores.
2. *Compile* (one call per target page, in parallel): compares the existing page against the assigned node folds and user holds;
   identifies `extends` and `updates`; keeps process noise (review thread IDs, temporary worktrees, intermediate commits) out;
   records absolute dates, authority/verification tags and real source IDs; moves replaced claims into `## Superseded / History`.
3. *Lint* (when ≥2 pages exist): checks across all pages for contradictions (where page A was updated by a newer work that was
   not routed to page B), overlapping pages, residual relative dates and uncited claims.
4. *Patch* (only when *Lint* flags high/medium contradictions or temporal issues): targeted update of the named pages only, so
   cross-page staleness is closed without rewriting the whole wiki.

All facts written in one dream pass share a `batch` id (undoable together), and `<root>/knowledge/` is synced from the current
`page` facts after each pass.

## 6. Recovery

- Every change CTM makes to the tree is shown with an undo; the user can move an entry or a node, group, ungroup, merge, retitle.
- After a correction the executors affected are told (a message that was not for them, a new path, holds no longer in force), at
  once when working, else with their next input; or a fresh executor starts from the corrected tree.
- A node can be returned to its state before a given message: the facts after it within its subtree are retracted.
- Folds and groups are rebuilt from the record when the prompts or models improve: the index of the past improves with them.
- Every executor a node has used stays listed and can be opened in pi directly; backups, retry and release as before.

## 7. Scenarios

- **S1 Go on with the current work**: *place* → the focus node; its executor continues with the words. After the return: the fold
  of the return, the relay, then the node's fold in the background.
- **S2 Back to a work from last week, in passing**: not in the recent conversation; *place* finds it among the candidates closest in
  meaning (deep in the tree, shown with its path); a new executor gets the cut around it: the path, the node unfolded, its active
  parts unfolded further, its holds in full.
- **S3 Wrong placement**: the user moves the message; the wrong node's executor is told; the right node receives the words.
- **S4 A return while the user talks about something else**: folded and relayed; the node's fold follows in the background.
- **S5 "From now on, for the whole project, ..." said deep inside it**: *place* signals a hold; *holds* scopes it to the project's
  node on the path, replacing an older one; every executor in that subtree gets it with its next input.
- **S6 A finished node reopened**: a fresh executor starts (its old session's scene may have changed) from the cut around it.
- **S7 A work of thousands of messages**: its children were grouped level by level as they grew; a new executor sees the path, the
  latest episodes in full, the parts above the threshold unfolded and the rest as folded forms and titles; the decision taken two
  months ago is in the folded form of the part where it was taken (folded forms keep what holds now, with sources), and the
  executor can ask for that part.
- **S8 A group is wrong** (it mixes two things): the user ungroups or moves children on the page; the next fold groups only what is
  ungrouped; nothing regroups the user's arrangement.
- **S9 The user alternates between two parts of one work**: grouping is by meaning, so the alternating messages end in two nodes.
- **S10 An executor needs something from long ago**: it says so in its reply; the fold of the return names it; code unfolds the nodes
  and continues the executor; the unfolding is a use, so the material stays at hand while it is used.
- **S11 Hundreds of top-level works**: the root is a node like any other; its children are grouped when they exceed `SPAN`, so
  larger works emerge without a Goal type.
- **S12 A question about something old**: *answer* starts from the candidates closest in meaning and the active nodes, unfolds what
  it needs, cites what it used.

## 7a. Parameters

Set by measurement on data not used before, not by reasoning alone: `SPAN` (start at 12: a node's children must be readable at once
and bound every fold's input), `τ` (the activation threshold), the decay 0.5 (ACT-R's usual value), the weights of spread. The
models per judgment as measured (the first version's: place and fold `gemini-4-argon`, holds and answer `gemini-3.8-flash`).

## 7b. Evaluation plan

Blocks of this design, each on windows not used before, with labels agreed by two annotators and from hindsight (what the user and
the executors needed later):

1. *Place*: the agreed existing and new works and pairs kept apart or together, against the first version (assign candidate C).
2. *Fold the node*: whether a reader given only the folded form decides rightly to open it - for what later replies actually
   needed from inside (from hindsight), opened or missed, and for unrelated needs, opened needlessly; whether every claim of a folded
   form is supported by its children; whether the groups match the units the annotators see (pairs in the same group).
3. *Delivery over long works*: the works of more than 75 messages; what later replies needed from far back (decisions, rejected
   approaches, state, requirements), in the cut given to a new executor - against the first version and ctm2.
4. *Activation*: offline, without model calls: whether `base + spread` predicts which earlier nodes and entries are needed next
   better than distance alone. Activation drives the cut only if it does.
5. *Holds*: the reach test (the same node soon and long after, another node touching the object, an unrelated node) against the
   first version; how often *place* fails to signal a hold the annotators agree on.
6. Cost: calls, tokens and waiting per message with its reply, background calls per return.

## 8. Results of the first version (one level of folds below typed works)

The first version kept a tree of works (goal or task) and, inside each, a flat series of episodes folded once and shown at a resolution falling with distance. Its evaluations follow; they are the baseline of 7b.

### Method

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

## 8b. Results of the tree design (2026-12-13)

**Activation (block 4).** Offline, no model calls: 18 labelled windows (the tree at each window's start from the whole earlier
record; each message then placed where the annotators put it, so activation evolves). For the 222 messages both annotators placed
in the same existing node, every node (median 58) was ranked by several rules; the rule was chosen on the windows used before to
tune prompts (102 messages) and tested on the others (120).

| Ranking (test) | MRR | first | top 5 | top 12 |
|---|---|---|---|---|
| recency alone (the latest entry in the subtree) | 0.662 | 45% | 97% | 100% |
| recency + spread (tree, meaning) | 0.718 | 55% | 96% | 100% |
| base activation, decay 0.5 (ACT-R's usual value), + spread | 0.462 | 17% | 82% | 96% |
| base activation, decay 2.0, no spread | 0.656 | 43% | 97% | 100% |
| **base activation, decay 2.0, + spread (chosen on the tuning windows)** | **0.755** | **62%** | 98% | 100% |

Paired on the test messages, the chosen rule ranks the node better than recency alone on 33 and worse on 1, better than recency
with the same spread on 19 and worse on 6. Frequency of use on its own adds nothing to recency; with a slow decay it crowds out
what was just used (a node that had hundreds of messages long ago outranks the one worked on a minute ago); with a fast decay it
breaks ties among recent nodes, and the spread does most of the rest. Adopted: decay 2.0. Not shown here: whether activation picks
the right old material inside a long work (block 3).

**Place (block 1).** Three labelled windows never used before (c2410, c725, c7705; 40 messages each, the third stopped at 27 to
keep the run under 30 minutes), the tree design and the first version (assign candidate C) from the same start, the reply actually
given as the executor's return, node folds off in both (the first version had none):

| | first version | tree |
|---|---|---|
| Agreed existing node chosen right | 19/20 | 20/20 |
| Agreed new work opened | 32/46 | 32/46 (2 more asked first) |
| Agreed same-work pairs kept together | 460/514 | 451/514 |
| Agreed different-work pairs kept apart | 1059/1093 | 1093/1093 |
| Input tokens of the placing call, median | 4,900-6,200 | 9,500-10,800 |
| Calls per message with its reply | 3.0 | 2.0-2.1 (holds judged after 2 of 40 messages; the first version's rules after every one) |
| Waiting until the message is sent on, median | - | 5.8-6.7 s |

The two windows that were also run in full gave identical results; in the third the tree kept every different work apart and
split a few messages of one work. The placing call's input doubled: nodes without a fold list their latest twelve parts; it is to
be shortened. Holds recorded looked right (a read-only limit on cluster access, a fact about the environment, decisions) but one
restated the user's words ("2 and 3" spelled out) instead of quoting them.

**Found.** A node of thousands of entries is grouped the first time it is folded: about 260 grouping calls for the largest work
(3,800 messages), an hour in a row or minutes in parallel (batches of one level are independent). A replay that folds after
every return therefore stalls on such a node; real use needs the import to group long histories once, in parallel, before use.
New node ids could collide with imported ones (ids were counted, not taken after the largest); fixed.

**Importing a long history (2026-12-13).** The first import took over 15 minutes without finishing: every new fact cleared every
cache and the next read rescanned all facts. The set of current facts is now kept up to date in place (a fact that is not a
retraction is current and makes the one it replaces not current; only a retraction recomputes), and caches are dropped per kind:
the same import (188 nodes, 10,126 messages, 9,626 replies) takes 2 seconds. It left 97 nodes over `SPAN` holding 19,335 parts
(the largest 7,697): about 580 grouping calls in the first round. ctm2's rules in force came in as 2,109 holds, 670 on one work;
given in full they were 91,000 characters on every input under it. **Holds on a path are now cut when there are more than 30**:
the 10 latest and the 20 closest in meaning to the work at hand, and the reader is told how many more there are and asks for
them by topic (the material it asks for includes the closest holds). This departs from "holds are never folded away" for imported
histories, where most were one-step instructions recorded as lasting; holds recorded in use stay far below the limit.

Grouping an imported history then spent most of its time outside the model: each new group committed to disk (0.2 s on Windows)
and made the placement index and the tree's children be rebuilt from every fact. Now the caches are updated in place by each
new fact (checked against a fresh read after each of 400 random operations, retractions and batches included), and grouping
commits once per round: grouping the same 19,335 parts with a stand-in judgment took 404 s before and 30 s after.

**First real use (2026-12-14).** The first message after the import took 129 s, 17 s of it model calls: recall compared the
latest 400 entries of every entry point by meaning (1,500 new embeddings), the vectors were held as lists of Python floats and
converted on every comparison, and each refresh of the page counted the parts of 4,267 nodes one query at a time, holding the
worker. Now vectors are unit float32 arrays in a bounded cache, only the first three entry points are searched inside (their
latest 80 entries), and the page's counts come from one pass: the same message takes 5.7 s of code the first time, 2.9 s after.

**Models replaced (2026-12-17).** `gemini-4-argon` and `gemini-3.8-flash` were withdrawn; every call failed. Placement was
replayed on the first 15 and 14 messages of c2410 and c725 with six candidates (no sol models; terra is a judge). Only
`gemini-4-carbon` placed all agreed continuations of existing work as argon did (6/6); hydrogen, neon, mai-code-2-flash and
grok-4.7 put four of them into an unrelated work (2/6), gpt-6-luna all six elsewhere. On new work carbon opened 10/12 (hydrogen
and mai-code-2-flash 12/12, argon 3/12 on this prefix) but split some of one work into several nodes. Adopted, pending block
evaluations: carbon for place, the folds and grouping (waiting about 15 s, argon 8.5 s), hydrogen for holds and answers.

**Knowledge consolidation pilot (2026-12-26).** Over a read-only snapshot of 62 real leaf-folded work nodes spanning three
overlapping top-level projects (`N235`, `N236`, `N237`; three months of history), split chronologically into Batch 1 (Sept-Oct,
36 nodes, initial compile) and Batch 2 (Nov-Dec, 26 nodes, incremental dream + lint), three candidates were compared:
`gemini-4-carbon`, `gemini-4-neon`, and `gpt-6.1-sol`.

- `gemini-4-carbon` failed to finish Batch 2: its architecture page grew past 16,000 output tokens (`finish_reason=length` after
  157 s, stalling across retries) and its other pages bloated to 13-16.5k characters.
- `gemini-4-neon` (460 s, 14 calls, 0 errors, 165k in / 143k out tokens) and `gpt-6.1-sol` (551 s, 15 calls, 0 errors, 181k in /
  83k out tokens) both produced 7 cross-work pages with 0 fabricated IDs, 0 relative-time leaks, and 4/4 one-off chores skipped.
- Citation and authority-tag coverage: `gpt-6.1-sol` 100.0% / 100.0%, `gemini-4-neon` 83.6% / 82.3%.
- Blind evaluation by two independent judges (`mai-code-2` and `gpt-6.1-terra`, tested in both S1/S2 orders) across 6 real
  cross-work evolutionary questions agreed 4/4 that **`gpt-6.1-sol` > `gemini-4-neon`**: `gpt-6.1-sol` scored 5.00/5.00
  completeness, 4.75 evolution, 4.75 faithfulness (strictly keeping CI-pass / unmerged PR / undeployed config apart and moving
  overturned designs into `Superseded / History`), while `gemini-4-neon` scored 4.83 completeness, 4.25 evolution, 4.33
  faithfulness (once stating an unmerged PR as merged to main and leaving a removed config in a current warning), though
  `gemini-4-neon` had cleaner page splits (structure 4 vs 3; `sol` kept too many minor PR/worktree details).
- In both systems, `Lint` caught real cross-page staleness contradictions left by per-page compilation; a targeted `Patch` step,
  explicit process-noise removal, and page splitting in `Plan` were added accordingly.
- User decision (2026-12-26): adopt `gpt-6.1-sol` for offline knowledge consolidation (with `allow_sol=True` limited to this
  role; `ctm2` and the online message path stay without sol).
- Batch history import (2026-12-26): `gemini-4-carbon` also stalled on three 33-36k character segmentation chunks (hitting the
  600 s stream deadline repeatedly even at `low` effort), while `gemini-4-neon` (`low` effort) finished all three in 33-42 s.
  `importer.py` therefore defaults to `gemini-4-neon` for offline segmentation, merging, batch grouping and initial folding;
  online `place` keeps `gemini-4-carbon`.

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

The tree of untyped, nested folds (sections 3-7) is implemented and tested offline; its evaluation (7b) is next. The first version
is in the Git history (until commit `3cf6dad`).

| Module | What it does |
|---|---|
| `memory.py` | The record (entries) and the index (facts) in SQLite, both append-only; current and as-of reads; undo (`retract`), undoing an undo, and batches undone together (a grouping, a merge - with what was later done to the nodes they made); nodes, placements, holds, folds, executors; uses in their own table on the activity clock |
| `recall.py` | Activation (ACT-R base level over uses, a node used whenever the user's words land in its subtree; spread from the focus in the tree, in meaning and through builds-on); entry points; the cut (paths, the focus unfolded with its working memory in full, children by priority as unfolded, folded, short or one line; other entry points folded with what inside them is closest in meaning); unfolding on request (a use, with what was looked for) |
| `views.py` | Holds for a node (the path's and the root's, object holds closest in meaning), recent conversation, what waits for the user, the overview for placing a message, the input of a new executor and what a continuing one receives |
| `judge.py` | The judgments: place, holds, fold the return, fold the node, group, answer, proxy |
| `flow.py` | A user message (recorded first, then placed - with up to two looks inside nodes - sent, answered or asked about; holds only when place signals them); an executor's return (short form, relay, continue, the earlier material it asks for, proxy); folding and grouping in three steps (prepare, call, apply) so the call can run off the worker; corrections (move an entry or a node, merge, dissolve, undo) |
| `runtime.py` | Executors as pi RPC sessions; one modifying executor per working directory |
| `report.py` | The usage report from `events.jsonl`: waiting time, model use per role, background folds, corrections by kind |
| `vectors.py` | Embeddings for recall by meaning: unit float32 vectors in a bounded memory cache, float32 blobs on disk (the pilot's cache format, so it is reused); a matrix per call |
| `knowledge.py` | Offline knowledge consolidation (dreaming): `Plan` (create/update/split/skip), parallel `Compile` (with `extends`/`updates`, provenance, authority tags and `Superseded / History`), `Lint`, and targeted `Patch`; mirrors active `page` facts to `<root>/knowledge/` (`*.md`, `index.md`, `log.md`); CLI `python -m context_tree.fold.knowledge --root <directory>` |
| `importer.py` | Native history import & incremental sync directly from a ClaudeViewer archive (`--viewer <local.db>` + `--sync`, with per-session cursors so only new messages are segmented, merged into existing nodes, grouped, folded and consolidated) or legacy `--ctm <ctm2 directory>` |
| `app.py`, `server.py`, `static/index.html`, `__main__.py` | The application and its page: the tree (with each node's activation) and the Knowledge pages list (with manual Consolidate trigger); the conversation; a node's page (folded form, holds, executors, history with batch undo) or a knowledge page (body, sources, revision history with undo); the memory as an agent got it (sections, holds, knowledge pages given, the cut level by level) |

Run: `python -m context_tree.fold --root <directory> [--port 8766] [--open]` (the directory is private: keep it outside Git).
Offline knowledge consolidation: `python -m context_tree.fold.knowledge --root <directory> [--threads 6] [--max-batches N]`.
Not losing work, as in the pilot: memory copied at every start and daily (14 kept); executors cut off by a stop are listed with
Continue and Leave; a message whose handling failed can be handled again; any executor can be released for pi.

Models per role: place, the folds and grouping `gemini-4-carbon`, holds and answers `gemini-4-hydrogen`, offline knowledge consolidation `gpt-6.1-sol` (8b).

Tests: `tests/test_fold.py` (record, index and batches; flow; holds; an ancestor's executor continuing in a part; grouping that
nests and bounds every call; activation and the cut; holds at any distance; corrections; answers that unfold and cite; place
looking inside; merge proposals), `tests/test_fold_app.py` (the application with a fake pi: return, background fold, recovery
after a stop, retry, release, undo). Found while rewriting: events of returns were never written (an argument clash in the event
log), so the first version's usage reports counted no returns.

Not done yet: blocks 2, 3, 5 and 6 of 7b (1 and 4 in 8b); importing earlier history (the first version's research replays and ctm2's memory) into
the tree; documents and behaviour guidance; returning a node to its state before a given message.
