"""Import into CTM-Fold the work CTM (ctm2) recorded, then group and fold it (docs/fold-design.md, 8b: a long history is
grouped once, in parallel, before use).

From a ctm2 directory (read only): its tree of works becomes nodes (types dropped, ids kept, merged works left out); every user
message is placed where ctm2 placed its parts; the reply of each turn becomes a return (its short form is its start and end,
marked as imported: writing one per reply would take a model call each); ctm2's constraints, guidance and decisions in force
become holds with their scope. Then every node with more than SPAN parts is grouped, its parts cut into batches whose grouping
calls run in parallel, round after round, until every node shows SPAN or fewer; then the imported nodes are folded bottom up,
a level at a time in parallel (the groups are folded later, when first read folded).

python -m context_tree.fold.importer --ctm <ctm2 directory> --root <fold directory> [--threads 8] [--no-group] [--no-fold]
python -m context_tree.fold.importer --root <fold directory> --resume     (group and fold what an interrupted import left)
"""
import argparse
import json
import shutil
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from context_tree.ctm2 import model as MD

from . import judge as J
from . import recall as R
from .flow import Fold, GROUP_BATCH
from .memory import Memory


def _short(reply):
    r = reply or ''
    return r if len(r) <= 700 else r[:350] + ' ... ' + r[-350:]


def import_ctm2(ctm_db, mem, log=print):
    src = sqlite3.connect(f'file:{Path(ctm_db).as_posix()}?mode=ro', uri=True)
    live = lambda: 'valid_to is null'
    merged = dict(src.execute(f"select src, dst from edges where rel='merged_into' and {live()}").fetchall())

    def resolve(x):
        seen = set()
        while x in merged and x not in seen: seen.add(x); x = merged[x]
        return x
    nodes = {}
    for iid, d_, at in src.execute("select id, data, at from items where type in ('goal','task') order by at").fetchall():
        d = json.loads(d_)
        if d.get('status') == 'merged': continue
        nodes[iid] = (d, at)
    parent = {dst: s for s, dst in src.execute(f"select src, dst from edges where rel='child' and {live()} order by at").fetchall()}
    for iid, (d, at) in nodes.items():
        p = resolve(parent.get(iid)) if parent.get(iid) else None
        mem.add_fact('node', iid, {'title': d.get('title') or iid, 'purpose': d.get('purpose') or '', 'parent': p if p in nodes and p != iid else None,
                                   'status': {'done': 'finished'}.get(d.get('status'), d.get('status') or 'open'),
                                   'working_dir': d.get('working_dir') or '', 'builds_on': [], 'imported': 'ctm2'}, source='ctm', at=at)
    about = {}
    for s, dst in src.execute(f"select src, dst from edges where rel='about' and {live()}").fetchall():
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
        places = []                                  # (node, part): parts go where ctm2 put them
        for sid, text in segs.get(turn, []):
            for x in about.get(sid, []):
                if x in nodes and (x, text) not in places: places.append((x, text))
        dests = list(dict.fromkeys(x for x, _ in places))
        if len(dests) <= 1:
            mem.place(eid, dests[0] if dests else None, source='ctm', at=t)
        else:
            for x, text in places: mem.place(eid, x, source='ctm', at=t, part=text)
        if dests and turn in replies:
            reply, rat = replies[turn]
            rid = mem.add_entry('return', reply, at=max(rat, t), node=dests[0], imported='ctm2', turn=turn)
            mem.place(rid, dests[0], source='sub', at=max(rat, t))
            mem.add_fact('fold', f'#{rid}', {'done': _short(reply), 'kind': 'progress', 'imported': True}, source='ctm', at=max(rat, t))
            n_returns += 1
    n_holds = 0
    hid = int(mem.new_id('hold')[1:])
    for iid, typ, d_, at in src.execute("select id, type, data, at from items where type in ('constraint','guidance','decision') "
                                         "and replaced_at is null order by at").fetchall():
        d = json.loads(d_)
        ab = about.get(iid) or ['ROOT']
        a = ab[0]
        scope = 'root' if a == 'ROOT' else ('object:' + a.split('::')[-1]) if a.startswith('OBJ:') else 'node' if a in nodes else None
        if not scope: continue
        mem.add_fact('hold', f'H{hid}', {'type': typ, 'polarity': {'rejected': 'rejected', 'questioned': 'questioned'}.get(d.get('type'), 'in force'),
                                         'text': d.get('statement') or d.get('text') or '', 'scope': scope, 'node': a if scope == 'node' else None,
                                         'entries': [], 'replaced': [], 'imported': 'ctm2'}, source='ctm', at=at)
        hid += 1; n_holds += 1
    mem.commit()
    log(f'imported: {len(nodes)} nodes, {n_users} user messages, {n_returns} replies, {n_holds} holds')
    return list(nodes)


def group_all(flow, *, threads=8, log=print):
    """Group every node with more than SPAN parts: each round cuts each such node's parts into batches (the latest SPAN // 2
    left out: still going on), runs their grouping calls in parallel, and applies the groups one by one."""
    m = flow.mem
    made, rounds, calls = [], 0, 0
    with ThreadPoolExecutor(threads) as ex:
        while True:
            jobs = []
            for nid in list(m.nodes()):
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
            outs = list(ex.map(lambda j: J.group(j[1], model=flow.models['group'])[0], jobs))
            calls += len(jobs)
            got = 0
            for (nid, p), out in zip(jobs, outs):
                g = flow.apply_group(nid, p, out)
                made += g; got += len(g)
            m.commit()
            log(f'grouping round {rounds}: {len(jobs)} calls, {got} groups')
            if not got: break
    return made, calls


def fold_imported(flow, nodes, *, threads=8, log=print):
    """Fold the given nodes bottom up: the deepest first, each level in parallel."""
    m = flow.mem
    by_depth = {}
    for nid in nodes:
        if m.node(nid): by_depth.setdefault(len(m.path(nid)), []).append(nid)
    calls = 0
    with ThreadPoolExecutor(threads) as ex:
        for depth in sorted(by_depth, reverse=True):
            todo = [(nid, flow.fold_payload(nid)) for nid in by_depth[depth]]
            todo = [(nid, p) for nid, p in todo if p]
            outs = list(ex.map(lambda j: J.fold_node(Fold._call_payload(j[1]), model=flow.models['fold_node'])[0], todo))
            for (nid, p), out in zip(todo, outs): flow.apply_fold(nid, p, out)
            m.commit(); calls += len(todo)
            log(f'folded depth {depth}: {len(todo)} nodes')
    return calls


class _NoSubs:
    def send(self, *a, **k): raise RuntimeError('no executors during an import')
    def stop(self, sid): pass


def main():
    ap = argparse.ArgumentParser(prog='python -m context_tree.fold.importer')
    ap.add_argument('--ctm', help='a ctm2 directory (its ctm.sqlite is read only)')
    ap.add_argument('--resume', action='store_true', help='group and fold an earlier import that was interrupted')
    ap.add_argument('--root', required=True, help='the CTM-Fold directory to create (must not hold a memory yet)')
    ap.add_argument('--threads', type=int, default=8)
    ap.add_argument('--no-group', action='store_true')
    ap.add_argument('--no-fold', action='store_true')
    a = ap.parse_args()
    root = Path(a.root); root.mkdir(parents=True, exist_ok=True)
    db = root / 'fold.sqlite'
    if a.resume and not db.exists(): raise SystemExit(f'{db} does not exist: nothing to resume')
    if not a.resume and db.exists(): raise SystemExit(f'{db} exists: import into an empty directory, or --resume')
    if not a.resume and not a.ctm: raise SystemExit('--ctm is needed for an import')
    logf = open(root / 'import.log', 'a', encoding='utf-8')
    t0 = time.time()

    def log(s):
        line = f'[{time.strftime("%H:%M:%S")}] {s}'
        print(line, flush=True); logf.write(line + '\n'); logf.flush()
    mem = Memory(str(db))
    flow = Fold(mem, _NoSubs())
    u0 = len(MD.USAGE)
    if a.resume:
        nodes = [k for k, n in mem.nodes().items() if n.get('imported') == 'ctm2' and not mem.fold(k)]
        log(f'resuming: {len(nodes)} imported nodes not folded yet')
    else:
        ctm = Path(a.ctm)
        if (ctm / 'vectors.sqlite').exists() and not (root / 'vectors.sqlite').exists():
            shutil.copy(ctm / 'vectors.sqlite', root / 'vectors.sqlite')     # embeddings already computed (a cache)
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


if __name__ == '__main__':
    main()
