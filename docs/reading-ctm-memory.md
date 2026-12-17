# Reading CTM's memory from another program

CTM (`ctm2`, the pilot) keeps its memory in one SQLite file. Another program can read it; it must never write it.

## Where

The CTM directory is the `--root` the pilot was started with (here `D:\ctm`):

| Path | What it is |
|---|---|
| `ctm.sqlite` | **The memory**: the work tree, every user message and reply, constraints, decisions, guidance, progress, executions, files |
| `conversation.jsonl` | What the page shows in the conversation (messages, replies, notices), one JSON object per line |
| `events.jsonl` | The log: messages handled, sends to executors, failures, user operations, with timing and model use |
| `behavior/DO*.md` | Behaviour guidance documents (how the user wants a kind of operation done), plain Markdown |
| `sessions/`, `sends/`, `work/` | Executors' pi session files, the last input sent to each, and working directories of works without one |
| `backups/` | Copies of `ctm.sqlite` taken at start and daily |

CTM-Fold keeps a different memory in `D:\fold\fold.sqlite` (see [fold-design.md](fold-design.md)); this guide is about `ctm.sqlite`.

## Rules for readers

- Open read-only: `sqlite3.connect('file:D:/ctm/ctm.sqlite?mode=ro', uri=True)`. Never write; never hold a transaction open.
- The pilot writes while it runs (rollback journal): a read can meet `database is locked` for a moment. Set a timeout
  (`timeout=10`) and retry; or read a copy (`backups/` or a copy you make).
- Everything is append-mostly with time fields: read the **current** state as below, not every row.

## Tables

- `items(id, type, data, at, source, turn, occurred_at, valid_from, replaced_at, replaced_by, observed_at)`: one row per thing.
  `data` is JSON. `at` is when CTM recorded it (Unix seconds), `turn` the user message it came from, `source` who said it
  (`user`, `ctm`, `executor`, `maintenance`). An item is current when `replaced_at is null` (`replaced_by` names the newer one).
- `edges(src, rel, dst, at, source, valid_to, data)`: relations between items. Current when `valid_to is null`.
- `events(item, kind, at, source, data)`: the history of an item (status changes, moves, edits).

## Item types (in `data`)

| Type (id prefix) | Fields |
|---|---|
| `goal` (N…), `task` (N…) | `title`, `purpose`, `status` (`running`, `paused`, `reported_done`, `verified`, `abandoned`), `working_dir`, `last_time` |
| `turn` (TU…) | a user message: `role`, `text`, `session` (where it was typed: `pi:<id>`, `claude:<id>`, …); `turn` is its number |
| `exchange` (EX…) | the reply to that turn: `reply` |
| `segment` (SE…) | a part of a user message, attached to the work it belongs to: `text` |
| `constraint` (CO…), `decision` (DE…), `guidance` (GU…) | the user's requirement / choice (`type`: decision, rejected, questioned) / advice: `statement` |
| `progress` (PR…), `result` (RE…) | what an execution did: `done`, `changed`, `verified`, `open`, `failed`; a finished part: `statement` |
| `run` (RU…), `query` (QU…) | an execution and its plan / a question to CTM with its `answer` |
| `document` (DO…), `doc_version` | behaviour guidance documents (`title`, `use_when`) and their versions (`sections`) |
| `file` (FILE:…), `file_version`, `mention` | files the executors changed, their versions, objects named |
| `persona` (PE1), `root` (ROOT) | CTM's own role; the root of the tree |

## Relations (`edges.rel`)

| rel | from → to |
|---|---|
| `child` | goal/task → its sub-task (the tree; moved works end the old edge with `valid_to`) |
| `about` | segment, constraint, decision, guidance, progress, mention → the work it belongs to (`ROOT` for all work) |
| `part_of` | segment → the turn it was cut from |
| `serves`, `answered_by`, `in_run` | run → the task or query it serves; query → its run; exchange → run |
| `folded_from` | result → the task it summarizes |
| `involves`, `produced`, `version_of`, `prev` | task → file; run → file_version; file_version → file; version → previous version |

## Recipes

```sql
-- the work tree: every current work with its parent (NULL at the top)
select w.id, w.type, json_extract(w.data,'$.title') as title, json_extract(w.data,'$.status') as status,
       (select e.src from edges e where e.dst = w.id and e.rel = 'child' and e.valid_to is null) as parent
from items w where w.type in ('goal','task') and w.replaced_at is null;

-- the user's words in one work, oldest first, with the reply to each message
select t.turn, datetime(t.at,'unixepoch','localtime') as at, json_extract(s.data,'$.text') as words,
       (select json_extract(x.data,'$.reply') from items x where x.type='exchange' and x.turn = t.turn limit 1) as reply
from edges a join items s on s.id = a.src and s.type = 'segment'
join edges p on p.src = s.id and p.rel = 'part_of' join items t on t.id = p.dst
where a.rel = 'about' and a.dst = :work and a.valid_to is null order by t.turn;

-- what the user requires in a work (and of all work): constraints, decisions, guidance in force
select i.type, json_extract(i.data,'$.statement') as statement, json_extract(i.data,'$.type') as decision_kind, a.dst as scope
from items i join edges a on a.src = i.id and a.rel = 'about' and a.valid_to is null
where i.type in ('constraint','decision','guidance') and i.replaced_at is null and a.dst in (:work, 'ROOT');

-- the latest progress of a work
select json_extract(i.data,'$.done') as done, json_extract(i.data,'$.open') as open, datetime(i.at,'unixepoch','localtime')
from items i join edges a on a.src = i.id and a.rel = 'about' and a.dst = :work
where i.type = 'progress' order by i.at desc limit 1;

-- every user message in a period (Unix seconds), with the works it went to
select t.turn, datetime(t.at,'unixepoch','localtime'), json_extract(t.data,'$.text'),
       (select group_concat(distinct a.dst) from edges p join edges a on a.src = p.src and a.rel = 'about'
        where p.dst = t.id and p.rel = 'part_of') as works
from items t where t.type = 'turn' and t.at between :since and :until order by t.turn;
```

Messages, requirements and progress are attached to the task where they happened; a goal (and a task with parts) holds them in
its subtree. To read a whole branch, collect it first and use `a.dst in (select id from branch)`:

```sql
with recursive branch(id) as (
  select :work union
  select e.dst from edges e join branch b on e.src = b.id where e.rel = 'child' and e.valid_to is null)
select i.type, json_extract(i.data,'$.statement') from items i join edges a on a.src = i.id and a.rel = 'about' and a.valid_to is null
where a.dst in (select id from branch) and i.type in ('constraint','decision','guidance') and i.replaced_at is null;
```

## While the pilot runs: HTTP (read-only)

`http://127.0.0.1:8765` (local only):

- `GET /api/tree`: every work with `id`, `title`, `purpose`, `parent`, `status`, `kind`, `working_dir`, `last`.
- `GET /api/view/page/<work id>`: one work as the page shows it: purpose, status history, constraints (own and inherited),
  decisions, progress, pending questions, relations, executions, documents, files, its messages.
- `GET /api/items`: the conversation as shown.

Use only these GETs; the POST endpoints act on CTM (send messages, move works).
