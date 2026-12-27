"""Offline tests of CTM-Fold (docs/fold-design.md): the record is never changed; the index is replaceable facts over one tree of
untyped nodes of any depth; messages are placed, sent and answered; returns get short forms; nodes are folded and their parts
grouped when they exceed SPAN; recall cuts the tree by activation; holds reach executors at any distance; corrections are facts."""
import hashlib
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from context_tree.fold import judge as J
from context_tree.fold import recall as R
from context_tree.fold import views as V
from context_tree.fold.flow import Fold, CONTINUE, GROUP_BATCH, MATERIAL_HEAD
from context_tree.fold.memory import Memory


class Script:
    """Model answers queued per role; a callable gets the payload."""
    def __init__(self): self.q, self.seen = {}, {}
    def __call__(self, system, payload, **kw):
        role = kw.get('role'); self.seen.setdefault(role, []).append(payload)
        q = self.q.get(role) or []
        out = q.pop(0) if q else {}
        return (out(payload) if callable(out) else out), {}


class Subs:
    def __init__(self): self.sent, self.stopped = [], []
    def send(self, sid, text, *, new, cwd, readonly):
        self.sent.append({'sid': sid, 'text': text, 'new': new, 'cwd': cwd, 'readonly': readonly})
        return {'session_file': f'/sessions/{sid}.jsonl', 'cwd': cwd or f'/work/{sid}'}
    def stop(self, sid): self.stopped.append(sid)


def embed(texts):
    """A deterministic stand-in for embeddings: hashed bags of words."""
    out = []
    for t in texts:
        v = [0.0] * 64
        for w in (t or '').lower().split():
            v[int(hashlib.md5(w.strip('.,:;()[]"').encode()).hexdigest(), 16) % 64] += 1.0
        out.append(v if any(v) else [1.0] + [0.0] * 63)
    return out


def setup(**kw):
    sc = Script(); J.ask = sc
    subs = Subs(); t = [1000.0]
    def clock():
        t[0] += 60; return t[0]
    return Fold(Memory(), subs, model='stub', clock=clock, **kw), sc, subs


def say(f, sc, text, parts, holds=(), selection=None, **extra):
    sc.q['place'] = [dict({'analysis': '', 'parts': parts}, **extra)]
    sc.q['holds'] = [{'analysis': '', 'holds': list(holds)}]
    return f.on_message(text, selection=selection)


def ret(f, sc, sid, reply, kind='completed', **fold):
    sc.q['fold'] = [dict({'done': reply[:60], 'kind': kind, 'relay': 'relay: ' + reply[:40], 'open': []}, **fold)]
    return f.on_return(sid, reply, files=['a.py'])


def test_record_index_and_batches():
    m = Memory()
    e = m.add_entry('user', 'hello', at=1)
    n = m.set_node(None, source='ctm', at=2, title='A')
    m.place(e, n, source='ctm', at=3)
    m.set_node(n, source='user', at=4, title='A renamed')
    assert m.node(n)['title'] == 'A renamed' and m.node(n, at=3)['title'] == 'A' and 'kind' not in m.node(n)   # untyped
    u = m.retract(m.node(n)['fact'], source='user', at=5)
    assert m.node(n)['title'] == 'A'
    m.restore(u, source='user', at=6)
    assert m.node(n)['title'] == 'A renamed'
    k = m.set_node(None, source='ctm', at=7, title='B', parent=n)
    assert m.path(k) == [k, n] and m.child_nodes(n) == [k] and m.children(n)[0]['id'] == e
    b = m.new_batch()
    g = m.set_node(None, source='ctm', at=8, title='G', parent=n, batch=b)
    m.set_node(k, source='ctm', at=8, parent=g, batch=b)
    old = m.places(e)[0]
    m.place(e, g, source='ctm', at=8, replaces=old['id'], batch=b)
    assert m.path(k) == [k, g, n] and m.node_entries(g)[0]['id'] == e and not m.node_entries(n)
    m.undo_batch(b, source='user', at=9)                     # a grouping is undone as a whole
    assert m.path(k) == [k, n] and m.node_entries(n)[0]['id'] == e and not m.node(g)
    assert m.entry(e)['text'] == 'hello'                     # the record never changes


def test_caches_kept_in_place_match_a_fresh_read():
    import random, tempfile
    rnd = random.Random(7)
    path = os.path.join(tempfile.mkdtemp(), 'm.sqlite')
    m = Memory(path)
    nodes, entries, holds = [], [], []
    def snapshot(x):
        x.nodes(); x._index()
        return ({k: (v['parent'], v['title'], v['status']) for k, v in x.nodes().items()},
                {k: sorted(x.child_nodes(k)) for k in [None] + list(x.nodes())},
                {e: sorted((f['data'].get('node') or '', str(f['data'].get('part'))) for f in x.places(e)) for e in entries},
                sorted((h['id'], h['text']) for h in x.holds()),
                {k: (x.node(k) or {}).get('title') for k in nodes})
    for step in range(400):
        op = rnd.random()
        if op < 0.15 or not nodes:
            nodes.append(m.set_node(None, source='ctm', title=f't{step}', parent=rnd.choice(nodes) if nodes and rnd.random() < 0.6 else None))
        elif op < 0.3:
            k = rnd.choice(nodes); par = rnd.choice(nodes + [None])
            if par is None or k not in m.path(par): m.set_node(k, source='user', parent=par, title=f'r{step}')
        elif op < 0.5:
            e = m.add_entry('user', f'm{step}'); entries.append(e)
            m.place(e, rnd.choice(nodes), source='ctm')
        elif op < 0.62 and entries:
            e = rnd.choice(entries); old = m.places(e)
            if old: m.place(e, rnd.choice(nodes), source='user', replaces=rnd.choice(old)['id'])
        elif op < 0.72:
            hid, _ = m.hold({'type': 'constraint', 'text': f'h{step}', 'scope': 'node', 'node': rnd.choice(nodes)}, source='ctm',
                            replaces=[rnd.choice(holds)] if holds and rnd.random() < 0.4 else [])
            holds.append(hid)
        elif op < 0.84:
            fs = m.db.execute("select id from facts where kind != 'retract' order by id desc limit 20").fetchall()
            m.retract(rnd.choice(fs)[0], source='user')
        elif op < 0.9:
            rs = m.db.execute("select id from facts where kind = 'retract' order by id desc limit 5").fetchall()
            if rs: m.restore(rnd.choice(rs)[0], source='user')
        else:
            b = m.new_batch(); k = rnd.choice(nodes)
            g = m.set_node(None, source='ctm', title='g', parent=m.node(k)['parent'] if m.node(k) else None, batch=b); nodes.append(g)
            if m.node(k) and k not in m.path(g): m.set_node(k, source='ctm', parent=g, batch=b)
            if rnd.random() < 0.3: m.undo_batch(b, source='user')
        m.commit()
        assert snapshot(m) == snapshot(Memory(path)), f'caches differ after step {step}'


def test_flow_send_return_continue_needs_proxy():
    f, sc, subs = setup()
    r = say(f, sc, 'build the uploader', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'Uploader', 'purpose': 'upload files'}}])
    nid = r['parts'][0]['node']
    assert subs.sent[-1]['new'] and 'build the uploader' in subs.sent[-1]['text'] and '## Memory' in subs.sent[-1]['text']
    sid = r['parts'][0]['sub']
    out = ret(f, sc, sid, 'Shall I go on with the tests?', kind='continue')
    assert out['continued'] and subs.sent[-1]['text'] == CONTINUE
    out = ret(f, sc, sid, 'I need the earlier decision about retries. NEED: #1', kind='needs', needs={'ids': ['#1'], 'what': 'retry decision'})
    assert out['continued'] and subs.sent[-1]['text'].startswith(MATERIAL_HEAD) and 'build the uploader' in subs.sent[-1]['text']
    assert any(how.startswith('opened') for _, how, _ in f.mem.uses()['#1'])          # an unfolding on request is a use
    sc.q['proxy'] = [{'settled': True, 'answer': 'yes, you said so', 'uses': ['#1']}]
    out = ret(f, sc, sid, 'Should I use S3?', kind='question', open=['use S3?'])
    assert out.get('proxy') and 'yes, you said so' in subs.sent[-1]['text']
    out = ret(f, sc, sid, 'done: uploader works')
    assert not out['continued'] and f.mem.node(nid)['status'] == 'reported done'
    assert f.mem.fold(out['return'])['done'].startswith('done: uploader')
    assert sc.seen['place'][0]['new message'] == 'build the uploader'


def test_holds_scope_reach_and_replace():
    f, sc, subs = setup()
    r = say(f, sc, 'work on the API', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'API'}}])
    api, sid = r['parts'][0]['node'], r['parts'][0]['sub']
    ret(f, sc, sid, 'started')
    r = say(f, sc, 'from now on never use global state', [{'text': 'all', 'to': api, 'do': 'send', 'holds': True}],
            holds=[{'type': 'constraint', 'text': 'never use global state', 'scope': 'node', 'node': api}])
    h = r['held'][0]
    assert f.mem.holds()[0]['node'] == api and h
    ret(f, sc, sid, 'ok')
    r = say(f, sc, 'also: everything in English', [{'text': 'all', 'to': api, 'do': 'send', 'holds': True}],
            holds=[{'type': 'guidance', 'text': 'everything in English', 'scope': 'root'}])
    ret(f, sc, sid, 'ok')
    r = say(f, sc, 'forget the global state rule', [{'text': 'all', 'to': api, 'do': 'send', 'holds': True}],
            holds=[{'type': 'constraint', 'polarity': 'withdrawn', 'text': 'forget the global state rule', 'scope': 'node', 'node': api, 'replaces': [h]}])
    assert h not in {x['id'] for x in f.mem.holds()}
    ret(f, sc, sid, 'ok')
    say(f, sc, 'next', [{'text': 'all', 'to': api, 'do': 'send'}])                  # no signal: no holds call
    assert len(sc.seen['holds']) == 3
    assert 'What holds has changed' in subs.sent[-1]['text'] and 'forget the global state rule' in subs.sent[-1]['text']
    other = say(f, sc, 'unrelated work', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'Other'}}])
    text = subs.sent[-1]['text']
    assert 'everything in English' in text and 'never use global state' not in text.split('## What holds')[1].split('## Memory')[0]


def test_child_node_continues_the_ancestors_idle_executor():
    f, sc, subs = setup()
    r = say(f, sc, 'project X', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'X', 'working_dir': '/repo/x'}}])
    x, sid = r['parts'][0]['node'], r['parts'][0]['sub']
    ret(f, sc, sid, 'set up X')
    r = say(f, sc, 'now the login part of X', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'Login', 'under': x}}])
    login = r['parts'][0]['node']
    assert r['parts'][0]['sub'] == sid and not r['parts'][0]['new'] and subs.sent[-1]['cwd'] == '/repo/x'
    out = ret(f, sc, sid, 'login done')
    assert out['node'] == login and f.mem.node_entries(login, kinds=('return',))
    r = say(f, sc, 'start the login over', [{'text': 'all', 'to': login, 'do': 'send', 'fresh': True}])
    assert r['parts'][0]['new'] and r['parts'][0]['sub'] != sid


def test_grouping_nests_and_bounds_every_call():
    f, sc, subs = setup()
    m = f.mem
    n = m.set_node(None, source='ctm', title='Long work')
    for k in range(40):
        e = m.add_entry('user', f'step {k} about topic{k // 10}')
        m.place(e, n, source='ctm')
    def grouping(p):                                          # groups of four, by position
        ids = [x['id'] for x in p['parts (oldest first)']]
        assert len(ids) <= GROUP_BATCH                       # every grouping call reads a bounded number of parts
        return {'groups': [{'title': f'unit {k}', 'identity': 'steps', 'parts': ids[k:k + 4]} for k in range(0, len(ids) - 4, 4)]}
    sc.q['group'] = [grouping] * 20
    sc.q['fold_node'] = [{'identity': 'a long work', 'cues': ['topic0'], 'holds_now': [{'text': 'step 39 is the latest', 'from': ['#40']}],
                          'state': 'open', 'contents': [], 'parent_changed': False}]
    out = f.refold(n)
    kids = R.visible_children(m, n)
    assert len(kids) <= R.SPAN and out['groups']
    assert max(len(m.path(x)) for x in m.subtree(n)) >= 3                            # depth grew where the material grew
    assert m.fold(n)['identity'] == 'a long work' and not f.stale(n)
    assert all(len(p['parts']) <= 3 * R.SPAN for p in sc.seen['fold_node'])
    g = out['groups'][0]
    above = m.node(g)['parent']
    f.undo(m.node(g)['fact'])                                 # its latest change: the grouping that put it under a higher group
    assert m.node(g) and m.node(g)['parent'] == n and not m.node(above)
    f.undo(m.history('node', g)[0]['id'])                     # its creation: that grouping as a whole, with what came after
    assert not m.node(g) and not any(c['id'] == g for c in m.children(n))
    # a judgment that groups nothing: the size limit groups the oldest SPAN parts
    sc.q['group'] = [{'groups': []}] * 40
    sc.q['fold_node'] = [{'identity': 'x'}]
    f.refold(n)
    assert len(R.visible_children(m, n)) <= R.SPAN and any('Earlier' in (m.node(x) or {}).get('title', '') for x in m.subtree(n))


def test_activation_recall_and_the_cut():
    f, sc, subs = setup(embed=embed)
    m = f.mem
    r = say(f, sc, 'database migration for billing', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'Billing migration', 'purpose': 'database migration for billing'}}])
    bill, s1 = r['parts'][0]['node'], r['parts'][0]['sub']
    ret(f, sc, s1, 'migration script written in db/migrate.sql')
    r = say(f, sc, 'write the docs site', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'Docs site'}}])
    docs, s2 = r['parts'][0]['node'], r['parts'][0]['sub']
    for k in range(12):
        say(f, sc, f'docs page {k}', [{'text': 'all', 'to': docs, 'do': 'send'}])
        ret(f, sc, s2, f'page {k} written')
    base = R.base_levels(m)
    assert base[docs] > base[bill]                                            # used more and more lately
    before = R.base_levels(m)[bill]
    shown = {}
    R.cut(m, docs, R.Recall(m, focus=docs, cue='docs', embed=embed), shown=shown)
    assert R.base_levels(m)[bill] == before                                   # being shown is not a use
    assert shown[docs] == 'focus'
    full = [k for k, v in shown.items() if v == 'full']
    assert len(full) >= R.PARAMS['working']                                   # the working memory in full
    shown = {}
    text = R.cut(m, docs, R.Recall(m, focus=docs, cue='billing database migration', embed=embed), shown=shown)
    assert shown.get(bill) == 'folded' and 'Billing migration' in text         # recalled by meaning from elsewhere
    R.unfold_on_request(m, [bill], why='where is the migration script')
    assert R.base_levels(m)[bill] > before                                     # asked for: a use
    assert m.uses()[bill][-1][2] == 'where is the migration script'           # what was looked for, for the next fold


def test_holds_reach_at_any_distance():
    f, sc, subs = setup()
    r = say(f, sc, 'service S; responses must stay under 200 ms', [{'text': 'all', 'to': 'new', 'do': 'send', 'holds': True, 'new': {'title': 'S'}}],
            holds=[{'text': 'responses must stay under 200 ms', 'scope': 'node'}])
    s, sid = r['parts'][0]['node'], r['parts'][0]['sub']
    ret(f, sc, sid, 'ok')
    for k in range(60):
        say(f, sc, f'change {k}', [{'text': 'all', 'to': s, 'do': 'send'}])
        ret(f, sc, sid, f'change {k} made')
    r = say(f, sc, 'start over cleanly', [{'text': 'all', 'to': s, 'do': 'send', 'fresh': True}])
    text = subs.sent[-1]['text']
    assert 'responses must stay under 200 ms' in text.split('## What holds')[1].split('## Memory')[0]


def test_many_holds_on_a_path_are_chosen_and_counted():
    f, sc, subs = setup()
    m = f.mem
    n = m.set_node(None, source='ctm', title='Old long work')
    for k in range(45):
        m.hold({'type': 'constraint', 'text': f'old requirement {k}', 'scope': 'node', 'node': n}, source='ctm')
    info = {}
    hs = V.holds_for(m, n, info=info)
    assert info['on the path'] == [V.PATH_HOLDS, 45] and info['left out'] == 15
    assert 'old requirement 44' in V.holds_text(m, hs)                       # the latest are always given
    text = V.input_new(m, n, 'go on')
    assert '15 more recorded' in text and 'NEED: holds about' in text


def test_import_grouping_runs_in_parallel_rounds_until_every_node_fits():
    from context_tree.fold.importer import group_all
    f, sc, subs = setup()
    m = f.mem
    sizes = {'A': 150, 'B': 40, 'C': 8}
    for name, k in sizes.items():
        n = m.set_node(None, source='ctm', title=name)
        for i in range(k):
            m.place(m.add_entry('user', f'{name} message {i}'), n, source='ctm')
    def grouping(system, payload, **kw):                       # thread-safe stand-in: groups of five, by position
        ids = [x['id'] for x in payload['parts (oldest first)']]
        assert len(ids) <= GROUP_BATCH
        return {'groups': [{'title': 'unit', 'parts': ids[k:k + 5]} for k in range(0, len(ids) - 1, 5)]}, {}
    J.ask = grouping
    made, calls = group_all(f, threads=4, log=lambda s: None)
    assert made and calls >= 5
    assert all(len(R.visible_children(m, x)) <= R.SPAN for x in m.nodes())      # every node fits
    big = [x for x in m.nodes() if m.node(x)['title'] == 'A'][0]
    assert max(len(m.path(x)) for x in m.subtree(big)) >= 3                       # the largest grew the deepest
    assert sum(len(m.node_entries(x, kinds=('user',))) for x in m.subtree(big)) == 150   # nothing lost
    kept = m._index()[0]
    m._cache.pop('index'); m._live = None
    fresh = m._index()[0]                                      # the index kept up to date in place equals a rebuilt one
    norm = lambda ix: {n: {e: sorted(map(str, ps)) for e, ps in es.items() if ps} for n, es in ix.items() if any(es.values())}
    assert norm(kept) == norm(fresh)


def test_corrections_move_merge_ungroup_undo():
    f, sc, subs = setup()
    m = f.mem
    a = say(f, sc, 'work A', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'A'}}])['parts'][0]
    ret(f, sc, a['sub'], 'A started')
    b = say(f, sc, 'work B', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'B'}}])['parts'][0]
    ret(f, sc, b['sub'], 'B started')
    r = say(f, sc, 'this is for A really', [{'text': 'all', 'to': b['node'], 'do': 'send'}])
    out = f.move(r['entry'], a['node'])
    assert out['from'] == b['node'] and any('not meant for this work' in x for x in (m.sub(b['sub']) or {}).get('notices') or []) \
        or any('not meant for this work' in s_['text'] for s_ in subs.sent)
    assert f.move_node(a['node'], a['node']).get('error')                       # not under itself
    assert f.move_node(b['node'], a['node'])['parent'] == a['node'] and m.path(b['node'])[-1] == a['node']
    assert f.move_node(a['node'], b['node']).get('error')                       # no cycles
    c = say(f, sc, 'work C, same as B', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'C'}}])['parts'][0]
    ret(f, sc, c['sub'], 'C started')
    res = f.merge(b['node'], c['node'])
    assert m.node(c['node'])['status'] == 'merged' and m.node_entries(b['node'])
    f.undo(m.node(c['node'])['fact'])                                          # the merge is undone as a whole
    assert m.node(c['node'])['status'] != 'merged' and m.node_entries(c['node'])
    u = f.ungroup(b['node'])
    assert m.node(b['node'])['status'] == 'merged' and m.node_entries(a['node'])
    f.undo(m.node(b['node'])['fact'])
    assert m.node(b['node'])['status'] != 'merged'


def test_answer_unfolds_cites_and_looks():
    f, sc, subs = setup()
    m = f.mem
    r = say(f, sc, 'investigate the cache', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'Cache'}}])
    n, sid = r['parts'][0]['node'], r['parts'][0]['sub']
    ret(f, sc, sid, 'the cache uses LRU with 1000 entries')
    sc.q['answer'] = [{'unfold': [n]}, {'answer': 'LRU, 1000 entries', 'uses': ['#4'], 'found': True}]
    r = say(f, sc, 'what does the cache use?', [{'text': 'all', 'to': 'ctm', 'do': 'answer', 'about': [n]}])
    assert r['parts'][0]['say'] == 'LRU, 1000 entries' and 'unfolded as asked' in sc.seen['answer'][1]
    assert any(how == 'cited by an answer' for _, how, _ in m.uses().get('#4', []))
    sc.q['answer'] = [{'answer': 'not recorded', 'found': False}]
    r = say(f, sc, 'is the cache enabled in prod right now?', [{'text': 'all', 'to': 'ctm', 'do': 'answer', 'about': [n]}])
    assert r['parts'][0]['look']['readonly'] and subs.sent[-1]['readonly']


def test_place_can_look_inside_before_deciding():
    f, sc, subs = setup()
    r = say(f, sc, 'project P', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'P'}}])
    p = r['parts'][0]['node']
    ret(f, sc, r['parts'][0]['sub'], 'P set up')
    sc.q['place'] = [{'unfold': [p], 'parts': []}, {'parts': [{'text': 'all', 'to': p, 'do': 'send'}]}]
    sc.q['holds'] = []
    out = f.on_message('the second part of P')
    assert len(sc.seen['place']) == 3 and f'(inside {p}, as asked)' in sc.seen['place'][2]['nodes']
    assert out['parts'][0]['node'] == p


def test_same_as_is_a_proposal():
    f, sc, subs = setup()
    a = say(f, sc, 'A', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'A'}}])['parts'][0]['node']
    b = say(f, sc, 'B', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'B'}}])['parts'][0]['node']
    r = say(f, sc, 'about A', [{'text': 'all', 'to': a, 'do': 'send'}], same_as=[[a, b]])
    assert any(p.get('proposal') == {'merge': [a, b]} for p in r['parts']) and f.mem.node(b)['status'] != 'merged'


def test_knowledge_consolidation_recall_patch_and_undo():
    import tempfile
    from pathlib import Path
    from context_tree.fold import knowledge as K
    f, sc, subs = setup(embed=embed)
    m = f.mem
    tmp = Path(tempfile.mkdtemp())
    n1 = m.set_node(None, source='ctm', at=100, title='Billing setup')
    m.place(m.add_entry('user', 'configure billing meters', at=100), n1, source='ctm', at=100)
    m.set_fold(n1, {'identity': 'billing meters setup', 'cues': ['billing', 'meters'], 'holds_now': [{'text': 'unit is seconds'}]}, at=101)
    n2 = m.set_node(None, source='ctm', at=200, title='Monitoring query')
    m.place(m.add_entry('user', 'kusto monitoring query', at=200), n2, source='ctm', at=200)
    m.set_fold(n2, {'identity': 'monitoring kusto query', 'cues': ['kusto', 'monitoring'], 'holds_now': [{'text': 'table BillingUsage'}]}, at=201)
    assert len(K.unconsolidated(m)) == 2
    sc.q['dream_plan'] = [{'pages': [
        {'slug': 'billing-guide', 'action': 'create', 'title': 'Billing Guide', 'when_to_read': 'when working on billing meters', 'nodes': [n1]},
        {'slug': 'ops-monitoring', 'action': 'create', 'title': 'Ops Monitoring', 'when_to_read': 'when querying kusto monitoring', 'nodes': [n2]},
    ], 'skipped': []}]
    # ThreadPoolExecutor runs compile in parallel: use a callable so order does not matter
    def compile_fn(p):
        slug = p['page']['slug']
        if slug == 'billing-guide':
            return {'title': 'Billing Guide', 'when_to_read': 'when working on billing meters', 'summary': 'billing meters unit seconds',
                    'cues': ['billing', 'meters'], 'changes': [{'kind': 'add', 'what': 'init'}],
                    'markdown': '# Billing Guide\n\n## Current\n- Billing meters use seconds [verified, N1]\n'}
        return {'title': 'Ops Monitoring', 'when_to_read': 'when querying kusto monitoring', 'summary': 'kusto monitoring table',
                'cues': ['kusto', 'monitoring'], 'changes': [{'kind': 'add', 'what': 'init'}],
                'markdown': '# Ops Monitoring\n\n## Current\n- Old billing unit is ms [reported, N2]\n'}
    sc.q['dream_compile'] = [compile_fn, compile_fn]
    sc.q['dream_lint'] = [{'issues': [{'severity': 'medium', 'kind': 'contradiction', 'pages': ['ops-monitoring', 'billing-guide'],
                                       'fix_slug': 'ops-monitoring', 'detail': 'billing unit is seconds per billing-guide'}],
                           'healthy_summary': 'one contradiction'}]
    sc.q['dream_patch'] = [{'summary': 'kusto monitoring table (unit aligned)',
                            'markdown': '# Ops Monitoring\n\n## Current\n- Billing unit is seconds (see [[billing-guide]]) [verified, N1, N2]\n'}]
    res = K.run_pass(m, K.unconsolidated(m), root=tmp, threads=2)
    assert res['pages'] == ['billing-guide', 'ops-monitoring'] and res['patched'] == ['ops-monitoring']
    assert not K.unconsolidated(m)                                           # cursor advanced
    assert 'see [[billing-guide]]' in m.page('ops-monitoring')['markdown']
    assert (tmp / 'knowledge' / 'billing-guide.md').exists() and (tmp / 'knowledge' / 'index.md').exists()
    # Recall into a new executor's input (and shown records K:<slug>)
    r = say(f, sc, 'update billing meters logic', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'New billing work'}}])
    sent = subs.sent[-1]['text']
    assert '## Relevant knowledge pages' in sent and '[[billing-guide]]' in sent and 'Billing meters use seconds' in sent
    did = m.entries(kinds=('dispatch',), newest=True, limit=1)[0]
    assert did['shown'].get('K:billing-guide') == 'knowledge'
    # Executor asking NEED: [[ops-monitoring]] receives the full page and records a use
    sid = r['parts'][0]['sub']
    out = ret(f, sc, sid, 'Need monitoring page. NEED: [[ops-monitoring]]', kind='needs', needs={'ids': ['[[ops-monitoring]]'], 'what': 'monitoring'})
    assert out['continued'] and 'see [[billing-guide]]' in subs.sent[-1]['text'] and 'K:ops-monitoring' in m.uses()
    # Answer judgment gets knowledge pages and can ask to unfold [[slug]]
    sc.q['answer'] = [{'unfold': ['[[ops-monitoring]]']}, {'answer': 'Billing uses seconds', 'uses': ['[[billing-guide]]'], 'found': True}]
    ans = say(f, sc, 'what unit does billing use?', [{'text': 'all', 'to': 'ctm', 'do': 'answer', 'about': [n1]}])
    assert ans['parts'][0]['say'] == 'Billing uses seconds' and 'knowledge pages' in sc.seen['answer'][0]
    assert 'see [[billing-guide]]' in sc.seen['answer'][1]['unfolded as asked']
    # Undoing the dream batch removes its pages and restores unconsolidated status
    f.undo(m.page('billing-guide')['fact'])
    K.sync_files(m, tmp)
    assert not m.pages() and len(K.unconsolidated(m)) == 2 and not (tmp / 'knowledge' / 'billing-guide.md').exists()


def test_viewer_full_import_and_incremental_sync():
    import json, sqlite3, tempfile
    from pathlib import Path
    from context_tree.fold import importer as IMP
    tmp = Path(tempfile.mkdtemp())
    # Create a minimal ClaudeViewer-compatible local.db and codec.py
    vdir = tmp / 'cv'; (vdir / 'state').mkdir(parents=True)
    (vdir / 'codec.py').write_text('import json\ndef unpack_json(b): return json.loads(b.decode("utf-8"))\n', encoding='utf-8')
    vdb = vdir / 'state' / 'local.db'
    con = sqlite3.connect(str(vdb))
    con.executescript('''
        create table sessions(id text primary key, source text, project text, name text, last_modified real, available integer);
        create table messages(message_pk integer primary key, id text, session_id text, order_id integer, normalized_json blob);
    ''')
    def add_turn(sid, o1, ts_ms, user_text, reply_text):
        u = json.dumps({'type': 'user', 'role': 'user', 'timestamp': ts_ms, 'message': {'content': [{'type': 'text', 'text': user_text}]}}).encode()
        a = json.dumps({'type': 'assistant', 'role': 'assistant', 'timestamp': ts_ms + 5000,
                        'message': {'content': [{'type': 'text', 'text': reply_text}, {'type': 'tool_use', 'name': 'edit', 'input': {'path': 'a.py'}}]}}).encode()
        con.execute('insert into messages(id, session_id, order_id, normalized_json) values (?,?,?,?)', (f'{sid}:{o1}', sid, o1, u))
        con.execute('insert into messages(id, session_id, order_id, normalized_json) values (?,?,?,?)', (f'{sid}:{o1+1}', sid, o1 + 1, a))
    t_base = 1797000000000.0
    con.execute('insert into sessions values (?,?,?,?,?,1)', ('pi:s1', 'pi', 'D:/Repos/proj', 's1', t_base + 10000))
    add_turn('pi:s1', 0, t_base, 'build parser for billing', 'parser drafted in a.py')
    add_turn('pi:s1', 2, t_base + 6000, 'never use regex for semantic matching', 'switched to embeddings')
    con.commit()

    f, sc, subs = setup()
    m = f.mem
    cache = tmp / 'cache'; cache.mkdir()
    # Full initial import
    sess1 = IMP.collect_viewer(vdb, m, since='2020-01-01', sync=False, viewer_lib=str(vdir), log=lambda s: None)
    assert len(sess1) == 1 and len(sess1[0]['msgs']) == 2
    sc.q['import_seg'] = [{'works': [{'id': 'W1', 'parent': None, 'title': 'Billing parser', 'purpose': 'parse billing', 'messages': [0, 1],
                                      'status': 'open', 'holds': [{'type': 'constraint', 'polarity': 'in force', 'text': 'never use regex for semantic matching', 'k': 1}]}]}]
    segs1 = IMP.segment_all(cache, m, sess1, threads=1, log=lambda s: None)
    merged1 = IMP.merge_all(cache, m, sess1, segs1, threads=1, log=lambda s: None)
    touched1 = IMP.write_viewer(m, sess1, segs1, merged1, log=lambda s: None)
    assert len(touched1) == 1 and len(m.holds()) == 1 and m.import_cursor()['pi:s1']['last_order'] == 3
    nid = touched1[0]

    # Incremental sync with no changes -> 0 sessions
    assert IMP.collect_viewer(vdb, m, since='2020-01-01', sync=True, viewer_lib=str(vdir), log=lambda s: None) == []

    # Now s1 gets a new turn AND a brand new session s2 continues the same project work
    add_turn('pi:s1', 4, t_base + 20000, 'add unit tests for parser', 'tests pass')
    con.execute('update sessions set last_modified=? where id=?', (t_base + 26000, 'pi:s1'))
    con.execute('insert into sessions values (?,?,?,?,?,1)', ('pi:s2', 'pi', 'D:/Repos/proj', 's2', t_base + 40000))
    add_turn('pi:s2', 0, t_base + 35000, 'deploy the billing parser', 'deployed')
    con.commit(); con.close()

    sess2 = IMP.collect_viewer(vdb, m, since='2020-01-01', sync=True, viewer_lib=str(vdir), log=lambda s: None)
    assert len(sess2) == 2 and [len(x['msgs']) for x in sess2] == [1, 1]     # ONLY the new message from s1, plus s2
    assert sess2[0]['existing_nodes'] == [nid]
    def seg_sync(p):
        if p['prior_works']:                                                  # s1 continues existing node nid directly
            return {'works': [{'id': nid, 'parent': None, 'title': 'Billing parser', 'purpose': 'parse billing', 'messages': [0], 'status': 'open', 'holds': []}]}
        return {'works': [{'id': 'W1', 'parent': None, 'title': 'Deploy billing parser', 'purpose': 'deploy parser', 'messages': [0], 'status': 'finished', 'holds': []}]}
    sc.q['import_seg'] = [seg_sync, seg_sync]
    sc.q['import_merge'] = [{'same': [[nid, 'S1:W1']], 'parents': []}]        # s2's work merges into existing nid
    segs2 = IMP.segment_all(cache, m, sess2, threads=1, log=lambda s: None)
    merged2 = IMP.merge_all(cache, m, sess2, segs2, threads=1, log=lambda s: None)
    touched2 = IMP.write_viewer(m, sess2, segs2, merged2, log=lambda s: None)
    assert touched2 == [nid] and len(m.nodes()) == 1                          # no duplicate node created!
    assert len(m.node_entries(nid, kinds=('user',))) == 4                     # 2 original + 1 from s1 + 1 from s2, zero duplicates
    assert m.import_cursor()['pi:s1']['last_order'] == 5 and m.import_cursor()['pi:s2']['last_order'] == 1
    # Top-level untyped grouping when > SPAN top-level nodes exist
    for i in range(15):
        m.set_node(None, source='ctm', title=f'Top {i}', working_dir='D:/Repos/proj')
    sc.q['group'] = [lambda p: {'groups': [{'title': 'Project group', 'identity': 'proj works', 'parts': [x['id'] for x in p['parts (oldest first)'][:8]]}]}]
    made, calls = IMP.group_top_level(f, threads=1, log=lambda s: None)
    assert made and len([c for c in R.visible_children(m, None) if c['type'] == 'node']) <= R.SPAN


if __name__ == '__main__':
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith('test_') and callable(fn):
            try:
                fn(); print('PASS', name[5:])
            except Exception:
                import traceback; traceback.print_exc(); print('FAIL', name[5:]); fails += 1
    sys.exit(1 if fails else 0)
