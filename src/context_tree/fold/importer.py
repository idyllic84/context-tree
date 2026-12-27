"""Native history importer and incremental sync for CTM-Fold (docs/fold-design.md, 9).

Reads directly from a ClaudeViewer SQLite archive (`local.db`, read-only — covering pi, Claude Code, Copilot CLI, Codex and
VS Code Chat in one normalized table), without going through `ctm2` / `pilot.bootstrap`. Also keeps legacy `--ctm` import.

Per-session incremental sync (`--sync`):
  - Every imported session is tracked in an append-only `import` cursor fact (`sid -> {last_order, last_modified, last_t, nodes}`).
  - On `--sync`, unchanged sessions are skipped in milliseconds (`last_modified` unchanged); modified or new sessions read ONLY
    rows with `messages.order_id > last_order`.
  - Segmentation receives the session's already-imported nodes as `prior_works`; cross-session merging receives existing active
    nodes in the same working directory, so continued work attaches directly to existing nodes instead of duplicating them.
  - Only nodes touched by the new messages are grouped, refolded and picked up by incremental knowledge consolidation (`dream`).

Steps (all resumable via `<root>/import_cache/` and SQLite commits):
  collect -> segment -> merge -> write -> top_group -> group -> fold -> dream

Usage:
  python -m context_tree.fold.importer --viewer <path/to/local.db> --root <fold dir> [--since YYYY-MM-DD] [--step all|...]
  python -m context_tree.fold.importer --viewer <path/to/local.db> --root <fold dir> --sync [--step all|...]
  python -m context_tree.fold.importer --ctm <ctm2 dir> --root <fold dir>     (legacy migration)
  python -m context_tree.fold.importer --root <fold dir> --resume             (finish grouping/folding an earlier import)
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from context_tree.ctm2 import model as MD

from . import judge as J
from . import knowledge as K
from . import recall as R
from .flow import Fold, GROUP_BATCH
from .memory import Memory

IMPORT_MODEL = 'gemini-4-neon'    # carbon stalls on long 30k+ batch chunks (600s stream timeouts); neon finishes in ~35s
CHUNK = 60
WRITE_TOOLS = {'write', 'edit', 'Write', 'Edit', 'MultiEdit', 'NotebookEdit', 'create', 'str_replace_editor',
               'copilot_insertEdit', 'copilot_editFile', 'apply_patch'}
EXCLUDE_DIRS = tuple(d.strip().replace(chr(92), '/').lower().rstrip('/')
                     for d in os.environ.get('CONTEXT_TREE_EXCLUDE_DIRS', '').split(';') if d.strip())
AUTOMATED_PREFIXES = tuple(p for p in os.environ.get('CONTEXT_TREE_AUTOMATED_PREFIXES', '').split(';') if p)
PROBE = re.compile(r'^(reply (with )?exact|use the bash tool|prompt_|hi$|what model'
                   + ''.join('|' + p for p in os.environ.get('CONTEXT_TREE_PROBE_PATTERNS', '').split(';') if p) + ')', re.I)

SEG_PROMPT = '''You are importing conversation history into CTM-Fold, a personal assistant whose memory is one tree of untyped
work nodes over an immutable conversation record.

You get a chronological span of user messages from one session (`k` is the message number, with the end of the agent's reply and
any files written), plus `prior_works` (works already identified earlier in this session — some may be real existing node IDs like
`N42` from an earlier import).

Analyze first what the user is doing in this span: which messages continue an existing work, which start a new work with a distinct
purpose or deliverable, which wrap-up messages complete an earlier work, and which side questions ask about one of those works
(questions about no work belong nowhere).

Then group the messages into work units. Nodes have NO types (no Goal vs Task distinction) — a work unit is simply a piece of
work with its own purpose or outcome, and may sit under a larger work (`parent`).
For each work:
- `id`: reuse the ID from `prior_works` (e.g. `N42` or `W1`) when continuing it; otherwise `W1`, `W2`, ... (unique in this span)
- `parent`: the ID of a larger work (in `prior_works` or this span) that this work is a part of, else null
- `title`: short (about 6 words) in the user's language, named by its deliverable or state change
- `purpose`: one sentence in the user's language
- `messages`: list of `k` integers belonging to it
- `status`: `finished` (result obtained and accepted / moved on), `open` (still in progress or unfinished), or `abandoned`
- `holds`: ONLY lasting requirements, hard limits, chosen or rejected approaches, or durable environment facts stated by the user
  that later work must still follow — quoted in the user's own words (`{"type": "constraint|decision|guidance|fact",
  "polarity": "in force|rejected|questioned", "text": "the user's words", "k": 3}`). Do NOT include one-time requests ("do X now"),
  single-step limits, or agent proposals. Keep this list strict and small.

Return JSON only:
{"analysis": "...",
 "works": [{"id": "W1", "parent": null, "title": "...", "purpose": "...", "messages": [1, 2], "status": "finished",
            "holds": [{"type": "constraint", "polarity": "in force", "text": "...", "k": 1}]}]}'''

MERGE_PROMPT = '''You are consolidating works imported from multiple sessions in the same project/directory into CTM-Fold's
untyped work tree.

You receive:
- `existing_works`: works ALREADY in CTM-Fold's memory (real node IDs like `N42`, with title, purpose, identity). Empty on a full
  initial build; populated on incremental syncs.
- `new_works`: works segmented from newly imported sessions (temporary IDs like `S0:W1`, with title, purpose, dates, sample messages).

Decide:
1. `same`: groups of works that are genuinely the SAME ongoing work continued across sessions (same deliverable or purpose — merely
   touching the same repository or topic is NOT the same work). If an existing node ID (e.g. `N42`) is in a group, put it FIRST so
   the new works merge into the existing node.
2. `parents`: where one work is clearly a sub-part of another larger work (`{"child": "...", "parent": "..."}`, parent may be an
   existing node ID or a new work ID).

Analyze first, then return JSON only:
{"analysis": "...",
 "same": [["N42", "S1:W2"], ["S0:W1", "S2:W3"]],
 "parents": [{"child": "S0:W4", "parent": "N42"}]}'''


# ---- Helpers ---------------------------------------------------------------------------------------------------------------

def _ask(system, payload, *, model, effort='medium', max_out=16000, role='import'):
    return J.ask(system, payload, model=model, effort=effort, max_out=max_out, role=role)


def _short(reply):
    r = reply or ''
    return r if len(r) <= 700 else r[:350] + ' ... ' + r[-350:]


def _clip(s, n):
    s = s or ''
    return s if len(s) <= n else s[:int(n * 0.72)] + ' ... ' + s[-int(n * 0.28):]


def norm_cwd(p):
    p = (p or '').strip()
    m = re.match(r'vscode-remote://wsl%2[Bb]ubuntu/mnt/([a-z])/(.*)', p)
    if m: p = f'{m.group(1).upper()}:/{m.group(2)}'
    p = p.replace('\\', '/')
    if re.match(r'^[a-z]:/', p): p = p[0].upper() + p[1:]
    return p.rstrip('/')


def _text(content):
    if isinstance(content, str): return content
    return ''.join(x.get('text', '') for x in (content or []) if isinstance(x, dict) and x.get('type') == 'text')


def _path_of(args):
    if not isinstance(args, dict): return None
    return args.get('file_path') or args.get('path') or args.get('filePath')


def _to_sec(ts):
    if not ts: return 0.0
    ts = float(ts)
    return ts / 1000.0 if ts > 1e11 else ts


def _automated(s):
    users = [m['user'] for m in s['msgs']]
    if not users: return 'empty'
    cwd = (s['cwd'] or '').lower().rstrip('/') + '/'
    if any(cwd.startswith(d.rstrip('/') + '/') for d in EXCLUDE_DIRS): return 'excluded directory'
    if AUTOMATED_PREFIXES and users[0].lstrip().startswith(AUTOMATED_PREFIXES): return 'automated session'
    if 'appdata' in cwd: return 'tool run from AppData'
    if len(users) <= 2 and all(PROBE.match(u.strip()) for u in users): return 'connection probe'
    return None


def _load_unpack(viewer_db, viewer_lib=None):
    lib = viewer_lib or os.environ.get('CONTEXT_TREE_HISTORY_LIB') or str(Path(viewer_db).resolve().parent.parent)
    if lib not in sys.path: sys.path.insert(0, lib)
    from codec import unpack_json
    return unpack_json


# ---- Step 1: Collect from ClaudeViewer (full or incremental) ---------------------------------------------------------------

def collect_viewer(viewer_db, mem, *, since=None, sync=False, viewer_lib=None, log=print):
    """Read sessions from ClaudeViewer's local.db (read-only).
    In full mode (`sync=False`), reads all available sessions with `last_modified >= since`.
    In incremental mode (`sync=True`), reads only sessions modified after their cursor and ONLY rows with `order_id > last_order`."""
    unpack_json = _load_unpack(viewer_db, viewer_lib)
    cursor = mem.import_cursor() if sync else {}
    since_ts = datetime.datetime.fromisoformat(since).timestamp() if since else 0.0
    since_ms = since_ts * 1000.0

    db = sqlite3.connect(f'file:{Path(viewer_db).as_posix()}?mode=ro', uri=True, timeout=15)
    try:
        rows = db.execute("select id, source, project, name, last_modified from sessions where available=1 and last_modified >= ? order by last_modified",
                          (since_ms,)).fetchall()
        kept, dropped = [], defaultdict(int)
        for sid, src, proj, name, lm in rows:
            prev = cursor.get(sid) or {}
            if sync and prev and (lm or 0) <= (prev.get('last_modified') or 0):
                dropped['unchanged'] += 1
                continue
            after_order = int(prev.get('last_order', -1)) if sync and prev else -1
            msgs, cur, max_ord = [], None, after_order
            q = "select order_id, normalized_json from messages where session_id=? and order_id > ? order by order_id"
            for oid, blob in db.execute(q, (sid, after_order)):
                m = unpack_json(blob)
                role = m.get('role') or (m.get('message') or {}).get('role')
                c = (m.get('message') or {}).get('content')
                t = _to_sec(m.get('timestamp'))
                if m.get('type') == 'user' and role == 'user':
                    txt = _text(c).strip()
                    if not txt: continue
                    if (not sync or not prev) and t and t < since_ts: continue
                    cur = {'order_id': oid, 'end_order': oid, 't': t, 'reply_t': t, 'user': txt, 'reply': '', 'files': []}
                    msgs.append(cur)
                    max_ord = oid
                elif cur and role == 'assistant':
                    cur['end_order'] = oid
                    if t: cur['reply_t'] = max(cur['reply_t'], t)
                    max_ord = oid
                    if isinstance(c, str) and c.strip():
                        cur['reply'] = c
                    elif isinstance(c, list):
                        for x in c:
                            if not isinstance(x, dict): continue
                            if x.get('type') == 'text' and (x.get('text') or '').strip():
                                cur['reply'] = x['text']
                            if x.get('type') in ('tool_use', 'toolCall') and x.get('name') in WRITE_TOOLS:
                                p = _path_of(x.get('input') or x.get('arguments'))
                                if p and p not in cur['files']: cur['files'].append(p)
            s = {'sid': sid, 'source': src, 'cwd': norm_cwd(proj), 'name': name or '',
                 'last_modified': lm or 0, 'last_order': max_ord, 'msgs': msgs,
                 'existing_nodes': list(prev.get('nodes') or [])}
            why = _automated(s)
            if why:
                dropped[why] += 1
                continue
            kept.append(s)
    finally:
        db.close()

    kept.sort(key=lambda s: (s['msgs'][0]['t'] if s['msgs'] else 0, s['sid']))
    n_msgs = sum(len(s['msgs']) for s in kept)
    log(f'collect ({("sync" if sync else "full")}): {len(kept)} sessions, {n_msgs} user messages; left out {dict(dropped)}')
    return kept


# ---- Step 2: Segment each session into untyped work units + strict holds ---------------------------------------------------

def _prior_from_mem(mem, node_ids):
    out = []
    for nid in node_ids:
        n = mem.node(nid)
        if not n or n.get('status') == 'merged': continue
        f = mem.fold(nid) or {}
        out.append({'id': nid, 'title': n.get('title') or nid, 'purpose': f.get('identity') or n.get('purpose') or '',
                    'status': n.get('status') or 'open'})
    return out


def _seg_session(cache_dir, mem, s, *, model=IMPORT_MODEL, effort='medium'):
    seg_dir = cache_dir / 'seg'; seg_dir.mkdir(parents=True, exist_ok=True)
    tag = hashlib.sha1(f"{s['sid']}:{s['last_order']}:{len(s['msgs'])}".encode()).hexdigest()[:16]
    out_f = seg_dir / f'{tag}.json'
    if out_f.exists():
        return json.loads(out_f.read_text(encoding='utf-8'))

    part_f = seg_dir / f'{tag}.part.json'
    if part_f.exists():
        st = json.loads(part_f.read_text(encoding='utf-8'))
        start_off, prior_map, works = int(st.get('next_off', 0)), st.get('prior_map') or {}, st.get('works') or {}
    else:
        prior = _prior_from_mem(mem, s.get('existing_nodes') or [])
        start_off, prior_map, works = 0, {w['id']: w for w in prior}, {}

    msgs = s['msgs']
    for off in range(start_off, len(msgs), CHUNK):
        part = msgs[off:off + CHUNK]
        span = [{'k': off + i, 'date': datetime.datetime.fromtimestamp(m['t']).strftime('%Y-%m-%d %H:%M') if m['t'] else '',
                 'user': _clip(m['user'], 500), 'reply_end': _clip(m['reply'], 380), 'files': m['files'][:8]}
                for i, m in enumerate(part)]
        payload = {'cwd': s['cwd'], 'source': s['source'], 'prior_works': list(prior_map.values())[-25:], 'messages': span}
        out, _ = _ask(SEG_PROMPT, payload, model=model, effort=effort, max_out=16000, role='import_seg')
        for w in (out.get('works') or []):
            if not isinstance(w, dict) or not w.get('id'): continue
            wid = str(w['id'])
            ks = [int(k) for k in (w.get('messages') or []) if isinstance(k, int) and 0 <= k < len(msgs)]
            if not ks: continue
            if wid in works:
                cur = works[wid]
                cur['messages'] = sorted(set(cur['messages']) | set(ks))
                if w.get('status'): cur['status'] = w['status']
                cur['holds'] += [h for h in (w.get('holds') or []) if isinstance(h, dict) and h.get('text')]
            else:
                works[wid] = {
                    'id': wid, 'parent': w.get('parent'), 'title': w.get('title') or wid,
                    'purpose': w.get('purpose') or '', 'messages': sorted(set(ks)),
                    'status': w.get('status') or 'open',
                    'holds': [h for h in (w.get('holds') or []) if isinstance(h, dict) and h.get('text')],
                }
            prior_map[wid] = {'id': wid, 'title': works[wid]['title'], 'purpose': works[wid]['purpose'], 'status': works[wid]['status']}
        if off + CHUNK < len(msgs):                  # checkpoint long sessions chunk by chunk
            part_f.write_text(json.dumps({'next_off': off + CHUNK, 'prior_map': prior_map, 'works': works}, ensure_ascii=False), encoding='utf-8')

    res = {'sid': s['sid'], 'cwd': s['cwd'], 'last_modified': s['last_modified'], 'last_order': s['last_order'],
           'works': list(works.values())}
    out_f.write_text(json.dumps(res, ensure_ascii=False), encoding='utf-8')
    if part_f.exists():
        try: part_f.unlink()
        except OSError: pass
    return res


def segment_all(cache_dir, mem, sessions, *, threads=8, model=IMPORT_MODEL, effort='medium', log=print):
    t0 = time.time()
    # Pre-fetch existing node summaries on main thread so worker threads never touch SQLite concurrently
    prior_cache = {}
    for s in sessions:
        for nid in s.get('existing_nodes') or []:
            if nid not in prior_cache:
                n = mem.node(nid)
                if n and n.get('status') != 'merged':
                    f = mem.fold(nid) or {}
                    prior_cache[nid] = {'id': nid, 'title': n.get('title') or nid,
                                        'purpose': f.get('identity') or n.get('purpose') or '', 'status': n.get('status') or 'open'}

    class _ReadOnlyPrior:
        def node(self, nid): return prior_cache.get(nid)
        def fold(self, nid): return {'identity': (prior_cache.get(nid) or {}).get('purpose', '')}
    ro = _ReadOnlyPrior()

    done = [0]
    def one(s):
        r = _seg_session(cache_dir, ro, s, model=model, effort=effort)
        done[0] += 1
        if done[0] % 5 == 0 or done[0] == len(sessions):
            log(f'segment progress: {done[0]}/{len(sessions)} sessions ({time.time() - t0:.0f} s)')
        return r

    # Schedule longest sessions first to avoid tail latency; restore original chronological order afterwards
    ordered = sorted(sessions, key=lambda s: -len(s['msgs']))
    with ThreadPoolExecutor(max_workers=max(1, min(threads, len(sessions) or 1))) as ex:
        by_sid = {r['sid']: r for r in ex.map(one, ordered)}
    segs = [by_sid[s['sid']] for s in sessions]
    total_w = sum(len(x['works']) for x in segs)
    log(f'segment: {len(segs)} sessions -> {total_w} work units in {time.time() - t0:.0f} s')
    return segs


# ---- Step 3: Cross-session merge (including into existing nodes on --sync) -------------------------------------------------

def merge_all(cache_dir, mem, sessions, segs, *, threads=8, model=IMPORT_MODEL, log=print):
    t0 = time.time()
    mdir = cache_dir / 'merge'; mdir.mkdir(parents=True, exist_ok=True)
    by_sid = {s['sid']: s for s in sessions}
    existing_nodes = mem.nodes()

    # Group newly segmented works (excluding those already reusing a real existing node ID) by normalized cwd
    by_cwd = defaultdict(list)
    for si, seg in enumerate(segs):
        s = by_sid[seg['sid']]
        cwd_key = (seg['cwd'] or '').lower()
        for w in seg['works']:
            if w['id'] in existing_nodes:
                continue  # already attached to an existing node directly during segmentation
            gid = f'S{si}:{w["id"]}'
            ms = [s['msgs'][k] for k in w['messages'] if 0 <= k < len(s['msgs'])]
            if not ms: continue
            by_cwd[cwd_key].append({
                'id': gid, 'sid': seg['sid'], 'wid': w['id'], 'cwd': seg['cwd'],
                'title': w['title'], 'purpose': w['purpose'], 'status': w['status'],
                'span': f"{datetime.datetime.fromtimestamp(ms[0]['t']).strftime('%Y-%m-%d')}..{datetime.datetime.fromtimestamp(ms[-1]['t']).strftime('%Y-%m-%d')}" if ms[0]['t'] else '',
                'first_msg': _clip(ms[0]['user'], 200), 'last_msg': _clip(ms[-1]['user'], 200),
                'count': len(ms),
            })

    # Existing active nodes per cwd (so incremental sync can merge new session works into existing nodes)
    ex_by_cwd = defaultdict(list)
    for nid, n in existing_nodes.items():
        if n.get('status') == 'merged' or n.get('grouped'): continue
        f = mem.fold(nid) or {}
        ex_by_cwd[(n.get('working_dir') or '').lower()].append({
            'id': nid, 'title': n.get('title') or nid, 'purpose': f.get('identity') or n.get('purpose') or '',
            'status': n.get('status') or 'open',
        })

    jobs = []
    for cwd_key, items in sorted(by_cwd.items()):
        ex_items = ex_by_cwd.get(cwd_key, [])
        if len(items) + len(ex_items) < 2: continue
        # Chunk large projects so each merge call stays bounded (<= 40 new works per call)
        for off in range(0, len(items), 40):
            part = items[off:off + 40]
            if len(part) + len(ex_items) < 2: continue
            jobs.append((cwd_key, off, ex_items[-40:], part))

    def one(job):
        cwd_key, off, ex_items, part = job
        tag = hashlib.sha1(json.dumps([cwd_key, off, [x['id'] for x in ex_items], [x['id'] for x in part]]).encode()).hexdigest()[:16]
        fp = mdir / f'{tag}.json'
        if fp.exists(): return json.loads(fp.read_text(encoding='utf-8'))
        payload = {'working_dir': cwd_key or '(none)', 'existing_works': ex_items,
                   'new_works': [{k: x[k] for k in ('id', 'title', 'purpose', 'span', 'count', 'first_msg', 'last_msg')} for x in part]}
        out, _ = _ask(MERGE_PROMPT, payload, model=model, effort='medium', max_out=12000, role='import_merge')
        fp.write_text(json.dumps(out, ensure_ascii=False), encoding='utf-8')
        return out

    outs = []
    if jobs:
        with ThreadPoolExecutor(max_workers=max(1, min(threads, len(jobs)))) as ex:
            outs = list(ex.map(one, jobs))
    same, parents = [], []
    for o in outs:
        same += [g for g in (o.get('same') or []) if isinstance(g, list) and len(g) >= 2]
        parents += [p for p in (o.get('parents') or []) if isinstance(p, dict) and p.get('child') and p.get('parent')]
    log(f'merge: {len(jobs)} calls in {time.time() - t0:.0f} s -> {len(same)} same-work groups, {len(parents)} parent links')
    return {'same': same, 'parents': parents}


# ---- Step 4: Write into fold.sqlite and advance per-session cursor ---------------------------------------------------------

def write_viewer(mem, sessions, segs, merged, *, log=print):
    """Write collected sessions/works into Memory (works for both initial build and incremental --sync).
    Returns the list of touched node IDs (created or receiving new entries)."""
    by_sid = {s['sid']: s for s in sessions}
    existing = set(mem.nodes())

    # Union-find over work keys (real node IDs like 'N42' always win as canonical root)
    uf = {}
    def find(x):
        while uf.get(x, x) != x:
            uf[x] = uf.get(uf[x], uf[x]); x = uf[x]
        return x
    def union(a, b):
        ra, rb = find(a), find(b)
        if ra == rb: return
        if rb in existing and ra not in existing: ra, rb = rb, ra
        uf[rb] = ra

    for grp in merged.get('same') or []:
        # Put any real existing node ID first
        ordered = sorted(grp, key=lambda x: (0 if x in existing else 1))
        for other in ordered[1:]: union(ordered[0], other)

    # Collect metadata per canonical work key
    work_meta = {}
    parent_rel = {}
    for si, seg in enumerate(segs):
        s = by_sid[seg['sid']]
        for w in seg['works']:
            key = w['id'] if w['id'] in existing else f'S{si}:{w["id"]}'
            root = find(key)
            ms = [s['msgs'][k] for k in w['messages'] if 0 <= k < len(s['msgs'])]
            if not ms: continue
            t0 = min((m['t'] for m in ms if m['t']), default=time.time())
            t1 = max((m['t'] for m in ms if m['t']), default=t0)
            cur = work_meta.get(root)
            if not cur:
                work_meta[root] = {'title': w['title'], 'purpose': w['purpose'], 'status': w['status'],
                                   'cwd': seg['cwd'], 'first_t': t0, 'last_t': t1}
            else:
                cur['first_t'] = min(cur['first_t'], t0)
                if t1 >= cur['last_t']:
                    cur['last_t'] = t1; cur['status'] = w['status']
                if not cur['cwd'] and seg['cwd']: cur['cwd'] = seg['cwd']
            if w.get('parent'):
                pkey = w['parent'] if w['parent'] in existing else f'S{si}:{w["parent"]}'
                if find(pkey) != root: parent_rel[root] = find(pkey)

    for p in merged.get('parents') or []:
        ck, pk = find(p['child']), find(p['parent'])
        if ck != pk: parent_rel[ck] = pk

    # Allocate real node IDs for new canonical works
    key_to_nid = {}
    created_nodes = []
    for root, meta in sorted(work_meta.items(), key=lambda kv: kv[1]['first_t']):
        if root in existing:
            key_to_nid[root] = root
        else:
            nid = mem.set_node(None, source='ctm', at=meta['first_t'], title=meta['title'], purpose=meta['purpose'],
                               parent=None, status=meta['status'], working_dir=meta['cwd'], builds_on=[], imported='viewer')
            key_to_nid[root] = nid
            created_nodes.append(nid)

    # Apply parent links (guard against cycles)
    for child_root, par_root in parent_rel.items():
        cid = key_to_nid.get(child_root) or (child_root if child_root in existing else None)
        pid = key_to_nid.get(par_root) or (par_root if par_root in existing else None)
        if cid and pid and cid != pid and cid not in mem.path(pid):
            if (mem.node(cid) or {}).get('parent') is None:
                mem.set_node(cid, source='ctm', parent=pid)

    # Write entries, placements, returns, and holds; track touched nodes and per-session nodes
    touched = set(created_nodes)
    cursor = mem.import_cursor()
    n_users = n_returns = n_holds = 0
    hid = int(mem.new_id('hold')[1:])

    # Deduplication guard for safety: existing (sid, order_id) pairs
    seen_orders = set()
    for (meta_s,) in mem.db.execute("select meta from entries where kind='user' and meta like '%\"sid\"%'").fetchall():
        try:
            md = json.loads(meta_s)
            if md.get('sid') is not None and md.get('order_id') is not None:
                seen_orders.add((md['sid'], int(md['order_id'])))
        except ValueError:
            pass

    for si, seg in enumerate(segs):
        s = by_sid[seg['sid']]
        # Map each message index k -> list of target node IDs
        msg_nodes = defaultdict(list)
        msg_holds = defaultdict(list)
        sess_nodes = set((cursor.get(s['sid']) or {}).get('nodes') or [])
        for w in seg['works']:
            key = w['id'] if w['id'] in existing else f'S{si}:{w["id"]}'
            nid = key_to_nid.get(find(key))
            if not nid: continue
            sess_nodes.add(nid)
            for k in w['messages']:
                if nid not in msg_nodes[k]: msg_nodes[k].append(nid)
            for h in w.get('holds') or []:
                k_ = h.get('k')
                k_ = int(k_) if isinstance(k_, int) and 0 <= k_ < len(s['msgs']) else (w['messages'][0] if w['messages'] else 0)
                msg_holds[k_].append((nid, h))

        last_t = (cursor.get(s['sid']) or {}).get('last_t') or 0.0
        for k, m in enumerate(s['msgs']):
            if (s['sid'], m['order_id']) in seen_orders: continue
            t = m['t'] or time.time()
            last_t = max(last_t, t)
            eid = mem.add_entry('user', m['user'], at=t, sid=s['sid'], source_app=s['source'],
                                order_id=m['order_id'], imported='viewer')
            n_users += 1
            dests = msg_nodes.get(k) or [None]
            for d in dests:
                mem.place(eid, d, source='ctm', at=t)
                if d: touched.add(d)
            if dests[0] and m.get('reply'):
                rt = max(m.get('reply_t') or t, t)
                rid = mem.add_entry('return', m['reply'], at=rt, node=dests[0], sid=s['sid'],
                                    files=m.get('files') or [], imported='viewer')
                mem.place(rid, dests[0], source='sub', at=rt)
                mem.add_fact('fold', f'#{rid}', {'done': _short(m['reply']), 'kind': 'progress', 'imported': True},
                             source='ctm', at=rt)
                n_returns += 1
            for nid, h in msg_holds.get(k, []):
                mem.add_fact('hold', f'H{hid}', {
                    'type': h.get('type') or 'constraint', 'polarity': h.get('polarity') or 'in force',
                    'text': h['text'], 'scope': 'node', 'node': nid, 'entries': [eid], 'replaced': [], 'imported': 'viewer',
                }, source='ctm', at=t)
                hid += 1; n_holds += 1

        cursor[s['sid']] = {
            'last_order': max(int((cursor.get(s['sid']) or {}).get('last_order', -1)), int(s['last_order'])),
            'last_modified': max((cursor.get(s['sid']) or {}).get('last_modified', 0), s['last_modified']),
            'last_t': last_t,
            'nodes': sorted(sess_nodes),
        }

    mem.set_import_cursor(cursor, source='ctm')
    mem.commit()
    log(f'write: {len(created_nodes)} new nodes ({len(touched)} touched), {n_users} user messages, {n_returns} replies, {n_holds} holds')
    return sorted(touched)


# ---- Step 5: Group top-level works when they exceed SPAN (untyped — no Goal type) ------------------------------------------

def group_top_level(flow, *, threads=8, log=print):
    """When top-level nodes (parent=None) exceed SPAN, group them by meaning using the same GROUP judgment — no Goal type."""
    m = flow.mem
    made, calls = [], 0
    with ThreadPoolExecutor(max_workers=threads) as ex:
        for rnd in range(1, 20):
            tops = [c for c in R.visible_children(m, None) if c['type'] == 'node']
            if len(tops) <= R.SPAN: break
            # Sort by working_dir then time so same-project works land in the same grouping batch
            tops.sort(key=lambda c: ((m.node(c['id']) or {}).get('working_dir') or 'zzz', c['at']))
            jobs = []
            for k in range(0, len(tops), GROUP_BATCH):
                batch = tops[k:k + GROUP_BATCH]
                if len(batch) < 2: continue
                jobs.append({'node': {'id': 'ROOT', 'title': 'All works', 'path': '(top)', 'is': 'top-level works of the user'},
                             'parts (oldest first)': [flow._part(c) for c in batch], 'parts after these': len(tops) - k - len(batch)})
            if not jobs: break
            outs = list(ex.map(lambda p: J.group(p, model=flow.models['group'])[0], jobs))
            calls += len(jobs)
            got = 0
            for p, out in zip(jobs, outs):
                g = flow.apply_group(None, p, out)
                made += g; got += len(g)
            m.commit()
            log(f'top_group round {rnd}: {len(jobs)} calls, {got} groups (top-level now {len([c for c in R.visible_children(m, None) if c["type"] == "node"])})')
            if not got: break
    return made, calls


# ---- Step 6 & 7: Parallel grouping and bottom-up folding -------------------------------------------------------------------

def group_all(flow, *, nodes=None, threads=8, log=print, chunk_jobs=120):
    """Group every node (or those in `nodes` + new groups under them) with more than SPAN parts in parallel rounds.
    Commits every `chunk_jobs` calls so progress is visible and resumable."""
    m = flow.mem
    scope = set(nodes) if nodes is not None else None
    made, rounds, calls = [], 0, 0
    with ThreadPoolExecutor(max_workers=threads) as ex:
        while True:
            jobs = []
            cand = list(scope) if scope is not None else list(m.nodes())
            for nid in cand:
                if not m.node(nid) or (m.node(nid) or {}).get('status') == 'merged': continue
                kids = R.visible_children(m, nid)
                if len(kids) <= R.SPAN: continue
                older = kids[:-(R.SPAN // 2)]
                n = m.node(nid) or {}
                head = {'id': nid, 'title': n.get('title'), 'path': R.path_text(m, nid), 'is': (m.fold(nid) or {}).get('identity') or n.get('purpose')}
                for k in range(0, len(older), GROUP_BATCH):
                    batch = older[k:k + GROUP_BATCH]
                    if len(batch) < 2: continue
                    jobs.append((nid, {'node': head, 'parts (oldest first)': [flow._part(c) for c in batch],
                                       'parts after these': len(kids) - k - len(batch)}))
            if not jobs: break
            rounds += 1
            got = 0
            for off in range(0, len(jobs), chunk_jobs):
                sub = jobs[off:off + chunk_jobs]
                outs = list(ex.map(lambda j: J.group(j[1], model=flow.models['group'])[0], sub))
                calls += len(sub)
                for (nid, p), out in zip(sub, outs):
                    g = flow.apply_group(nid, p, out)
                    made += g; got += len(g)
                    if scope is not None: scope.update(g)
                m.commit()
                if len(jobs) > chunk_jobs:
                    log(f'grouping round {rounds}: {min(off + chunk_jobs, len(jobs))}/{len(jobs)} calls, {got} groups so far')
            log(f'grouping round {rounds}: {len(jobs)} calls, {got} groups')
            if not got: break
    return made, calls


def fold_imported(flow, nodes, *, threads=8, log=print, chunk_jobs=120):
    """Fold the given nodes bottom up: the deepest first, each level in parallel (committing in chunks)."""
    m = flow.mem
    by_depth = {}
    for nid in nodes:
        if m.node(nid) and (m.node(nid) or {}).get('status') != 'merged':
            by_depth.setdefault(len(m.path(nid)), []).append(nid)
    calls = 0
    with ThreadPoolExecutor(max_workers=threads) as ex:
        for depth in sorted(by_depth, reverse=True):
            todo = [(nid, flow.fold_payload(nid)) for nid in by_depth[depth]]
            todo = [(nid, p) for nid, p in todo if p]
            if not todo: continue
            for off in range(0, len(todo), chunk_jobs):
                sub = todo[off:off + chunk_jobs]
                outs = list(ex.map(lambda j: J.fold_node(Fold._call_payload(j[1]), model=flow.models['fold_node'])[0], sub))
                for (nid, p), out in zip(sub, outs): flow.apply_fold(nid, p, out)
                m.commit(); calls += len(sub)
                if len(todo) > chunk_jobs:
                    log(f'folding depth {depth}: {min(off + chunk_jobs, len(todo))}/{len(todo)} nodes')
            log(f'folded depth {depth}: {len(todo)} nodes')
    return calls


# ---- Legacy ctm2 migration (kept so existing ctm2 stores can still be migrated) ---------------------------------------------

def import_ctm2(ctm_db, mem, log=print):
    src = sqlite3.connect(f'file:{Path(ctm_db).as_posix()}?mode=ro', uri=True)
    merged = dict(src.execute("select src, dst from edges where rel='merged_into' and valid_to is null").fetchall())
    def resolve(x):
        seen = set()
        while x in merged and x not in seen: seen.add(x); x = merged[x]
        return x
    nodes = {}
    for iid, d_, at in src.execute("select id, data, at from items where type in ('goal','task') order by at").fetchall():
        d = json.loads(d_)
        if d.get('status') == 'merged': continue
        nodes[iid] = (d, at)
    parent = {dst: s for s, dst in src.execute("select src, dst from edges where rel='child' and valid_to is null order by at").fetchall()}
    for iid, (d, at) in nodes.items():
        p = resolve(parent.get(iid)) if parent.get(iid) else None
        mem.add_fact('node', iid, {'title': d.get('title') or iid, 'purpose': d.get('purpose') or '', 'parent': p if p in nodes and p != iid else None,
                                   'status': {'done': 'finished'}.get(d.get('status'), d.get('status') or 'open'),
                                   'working_dir': d.get('working_dir') or '', 'builds_on': [], 'imported': 'ctm2'}, source='ctm', at=at)
    about = {}
    for s, dst in src.execute("select src, dst from edges where rel='about' and valid_to is null").fetchall():
        about.setdefault(s, []).append(resolve(dst))
    segs = {}
    for iid, turn, d_ in src.execute("select id, turn, data from items where type='segment'").fetchall():
        segs.setdefault(turn, []).append((iid, json.loads(d_).get('text') or ''))
    replies = {}
    for turn, d_, at in src.execute("select turn, data, at from items where type='exchange' order by at").fetchall():
        replies.setdefault(turn, (json.loads(d_).get('reply') or '', at))
    n_users = n_returns = 0
    for iid, turn, d_, at, occ in src.execute("select id, turn, data, at, occurred_at from items where type='turn' order by turn, at").fetchall():
        d = json.loads(d_)
        if d.get('role', 'user') != 'user': continue
        t = occ or at
        eid = mem.add_entry('user', d.get('text') or '', at=t, session=d.get('session'), imported='ctm2', turn=turn)
        n_users += 1
        places = []
        for sid, text in segs.get(turn, []):
            for x in about.get(sid, []):
                if x in nodes and (x, text) not in places: places.append((x, text))
        dests = list(dict.fromkeys(x for x, _ in places))
        if len(dests) <= 1: mem.place(eid, dests[0] if dests else None, source='ctm', at=t)
        else:
            for x, text in places: mem.place(eid, x, source='ctm', at=t, part=text)
        if dests and turn in replies:
            reply, rat = replies[turn]
            rid = mem.add_entry('return', reply, at=max(rat, t), node=dests[0], imported='ctm2', turn=turn)
            mem.place(rid, dests[0], source='sub', at=max(rat, t))
            mem.add_fact('fold', f'#{rid}', {'done': _short(reply), 'kind': 'progress', 'imported': True}, source='ctm', at=max(rat, t))
            n_returns += 1
    n_holds, hid = 0, int(mem.new_id('hold')[1:])
    for iid, typ, d_, at in src.execute("select id, type, data, at from items where type in ('constraint','guidance','decision') and replaced_at is null order by at").fetchall():
        d = json.loads(d_); a = (about.get(iid) or ['ROOT'])[0]
        scope = 'root' if a == 'ROOT' else ('object:' + a.split('::')[-1]) if a.startswith('OBJ:') else 'node' if a in nodes else None
        if not scope: continue
        mem.add_fact('hold', f'H{hid}', {'type': typ, 'polarity': {'rejected': 'rejected', 'questioned': 'questioned'}.get(d.get('type'), 'in force'),
                                         'text': d.get('statement') or d.get('text') or '', 'scope': scope, 'node': a if scope == 'node' else None,
                                         'entries': [], 'replaced': [], 'imported': 'ctm2'}, source='ctm', at=at)
        hid += 1; n_holds += 1
    mem.commit()
    log(f'imported from ctm2: {len(nodes)} nodes, {n_users} user messages, {n_returns} replies, {n_holds} holds')
    return list(nodes)


class _NoSubs:
    def send(self, *a, **k): raise RuntimeError('no executors during an import')
    def stop(self, sid): pass


def main():
    ap = argparse.ArgumentParser(prog='python -m context_tree.fold.importer')
    ap.add_argument('--viewer', help='ClaudeViewer local.db path (read-only)')
    ap.add_argument('--lib', help='directory holding ClaudeViewer codec.py (defaults to parent of parent of --viewer)')
    ap.add_argument('--ctm', help='legacy: a ctm2 directory (its ctm.sqlite is read-only)')
    ap.add_argument('--root', required=True, help='the CTM-Fold directory')
    ap.add_argument('--since', default=(datetime.date.today() - datetime.timedelta(days=92)).isoformat())
    ap.add_argument('--sync', action='store_true', help='incremental sync: import only messages newer than the per-session cursor')
    ap.add_argument('--resume', action='store_true', help='finish grouping/folding an earlier interrupted import')
    ap.add_argument('--step', default='all', choices=['all', 'collect', 'segment', 'merge', 'write', 'top_group', 'group', 'fold', 'dream'])
    ap.add_argument('--threads', type=int, default=8)
    ap.add_argument('--model', default=IMPORT_MODEL)
    ap.add_argument('--no-group', action='store_true')
    ap.add_argument('--no-fold', action='store_true')
    ap.add_argument('--no-dream', action='store_true')
    a = ap.parse_args()

    root = Path(a.root); root.mkdir(parents=True, exist_ok=True)
    db = root / 'fold.sqlite'
    logf = open(root / 'import.log', 'a', encoding='utf-8')
    t0, u0 = time.time(), len(MD.USAGE)

    def log(s):
        line = f'[{time.strftime("%H:%M:%S")}] {s}'
        print(line, flush=True); logf.write(line + '\n'); logf.flush()

    # Legacy --ctm or --resume mode
    if a.ctm or a.resume:
        if a.resume and not db.exists(): raise SystemExit(f'{db} does not exist: nothing to resume')
        if a.ctm and db.exists(): raise SystemExit(f'{db} exists: import into an empty directory, or --resume')
        mem = Memory(str(db))
        flow = Fold(mem, _NoSubs())
        if a.resume:
            nodes = [k for k, n in mem.nodes().items() if n.get('imported') and not mem.fold(k)]
            log(f'resuming: {len(nodes)} imported nodes not folded yet')
        else:
            ctm = Path(a.ctm)
            if (ctm / 'vectors.sqlite').exists() and not (root / 'vectors.sqlite').exists():
                shutil.copy(ctm / 'vectors.sqlite', root / 'vectors.sqlite')
            nodes = import_ctm2(ctm / 'ctm.sqlite', mem, log)
        if not a.no_group:
            made, calls = group_all(flow, threads=a.threads, log=log)
            log(f'grouping: {len(made)} groups from {calls} calls')
        if not a.no_fold:
            calls = fold_imported(flow, nodes, threads=a.threads, log=log)
            log(f'folding: {calls} calls')
        tok = sum((x['usage'] or {}).get('prompt_tokens') or 0 for x in MD.USAGE[u0:])
        log(f'done in {time.time() - t0:.0f} s; model calls {len(MD.USAGE) - u0}, input tokens {tok}')
        mem.commit()
        return

    # Native ClaudeViewer mode (full or --sync)
    viewer = a.viewer or os.environ.get('CONTEXT_TREE_HISTORY_DB')
    if not viewer and a.step in ('all', 'collect'):
        raise SystemExit('--viewer <path/to/local.db> (or CONTEXT_TREE_HISTORY_DB) is required')
    if not a.sync and a.step in ('all', 'collect') and db.exists() and not (root / 'import_cache' / 'sessions.json').exists():
        # Guard against accidentally overwriting an existing store on a fresh full import
        mem_chk = Memory(str(db))
        if mem_chk.nodes(): raise SystemExit(f'{db} already has data: use --sync for incremental update or import into an empty directory')

    cache = root / 'import_cache'; cache.mkdir(exist_ok=True)
    mem = Memory(str(db))
    flow = Fold(mem, _NoSubs(), models={'group': a.model, 'fold_node': a.model})

    sessions_f = cache / 'sessions.json'
    segs_f = cache / 'segs.json'
    merge_f = cache / 'merge.json'
    touched_f = cache / 'touched.json'

    if a.step in ('all', 'collect'):
        sessions = collect_viewer(viewer, mem, since=a.since, sync=a.sync, viewer_lib=a.lib, log=log)
        sessions_f.write_text(json.dumps(sessions, ensure_ascii=False), encoding='utf-8')
        if a.step == 'collect': return
        if not sessions:
            log('nothing new to import')
            return
    else:
        sessions = json.loads(sessions_f.read_text(encoding='utf-8')) if sessions_f.exists() else []

    if a.step in ('all', 'segment'):
        segs = segment_all(cache, mem, sessions, threads=a.threads, model=a.model, log=log)
        segs_f.write_text(json.dumps(segs, ensure_ascii=False), encoding='utf-8')
        if a.step == 'segment': return
    else:
        segs = json.loads(segs_f.read_text(encoding='utf-8')) if segs_f.exists() else []

    if a.step in ('all', 'merge'):
        merged = merge_all(cache, mem, sessions, segs, threads=a.threads, model=a.model, log=log)
        merge_f.write_text(json.dumps(merged, ensure_ascii=False), encoding='utf-8')
        if a.step == 'merge': return
    else:
        merged = json.loads(merge_f.read_text(encoding='utf-8')) if merge_f.exists() else {'same': [], 'parents': []}

    if a.step in ('all', 'write'):
        touched = write_viewer(mem, sessions, segs, merged, log=log)
        touched_f.write_text(json.dumps(touched, ensure_ascii=False), encoding='utf-8')
        if a.step == 'write': return
    else:
        touched = json.loads(touched_f.read_text(encoding='utf-8')) if touched_f.exists() else []

    if a.step in ('all', 'top_group') and not a.no_group:
        made, calls = group_top_level(flow, threads=a.threads, log=log)
        log(f'top_group: {len(made)} groups from {calls} calls')
        if a.step == 'top_group': return

    if a.step in ('all', 'group') and not a.no_group:
        scope = touched if a.sync and touched else None
        made, calls = group_all(flow, nodes=scope, threads=a.threads, log=log)
        log(f'grouping: {len(made)} groups from {calls} calls')
        if a.step == 'group': return

    if a.step in ('all', 'fold') and not a.no_fold:
        if a.sync and touched:
            # Refold touched nodes plus any ancestor whose fold is now stale
            to_fold = set()
            for nid in touched:
                for anc in mem.path(nid):
                    if flow.stale(anc): to_fold.add(anc)
        else:
            # Full build: fold all imported work nodes and top-level groups that do not have a fold yet
            to_fold = {k for k, n in mem.nodes().items() if (n.get('imported') or n.get('parent') is None) and not mem.fold(k)}
        calls = fold_imported(flow, sorted(to_fold), threads=a.threads, log=log)
        log(f'folding: {calls} calls')
        if a.step == 'fold': return

    if a.step in ('all', 'dream') and not a.no_dream:
        batches = K.dream_all(mem, root=root, threads=min(a.threads, 6), log=log)
        log(f'dream: {len(batches)} consolidation batches, {len(mem.pages())} active knowledge pages')

    in_tok = sum((x['usage'] or {}).get('prompt_tokens') or 0 for x in MD.USAGE[u0:])
    out_tok = sum((x['usage'] or {}).get('completion_tokens') or 0 for x in MD.USAGE[u0:])
    log(f'done in {time.time() - t0:.0f} s; model calls {len(MD.USAGE) - u0}, tokens {in_tok} in / {out_tok} out')
    mem.commit()


if __name__ == '__main__':
    main()
