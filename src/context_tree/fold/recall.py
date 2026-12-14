"""Recall: activation and the cut through the tree (docs/fold-design.md, sections 3.4 and 4).

Activation follows ACT-R: a node's or entry's base level is ln of the sum of (now - t + 1)^-DECAY over its uses, time counted in
the user's messages. A node is used whenever the user's words land anywhere in its subtree (once per message) or when it is asked
for or cited; an entry when it is made and when it is asked for or cited. Being shown is not a use. For one view, a spread from
the focus is added: closeness in the tree, closeness in meaning to the words at hand, the nodes it builds on.

A view starts from several entry points - the focus (working memory), the nodes the words call up by meaning, the most active
nodes, their associations - and shows each with its path from the root; the focus unfolded, its latest children in full; the rest
folded, as one line, or absent. Every judgment's input is bounded by SPAN children per unfolded node, whatever the history's size.
"""
import math

NL = '\n'
SPAN = 12                 # children shown one by one per node; beyond it a node's children are grouped
DECAY = 2.0               # measured: on where the next message goes, 0.5 (ACT-R's usual value) lets old, much-used work crowd out
                          # what was just used (test MRR 0.46); 2.0 with the spread beats recency alone (0.755 vs 0.662)
PARAMS = {                # set by measurement (docs/fold-design.md 7a, 8b); the thresholds are provisional until block 3
    'w_tree': 1.0,        # spread from the focus: w_tree / (1 + steps in the tree)
    'w_meaning': 4.0,     # spread from the words: w_meaning * max(0, similarity - sim0)
    'sim0': 0.25,
    'w_builds': 1.0,      # a node the focus builds on, or that builds on it
    'tau_point': -2.0,    # a node outside the focus becomes an entry point (one use about 2 messages ago, before spread)
    'tau_unfold': 2.0,    # a child node is unfolded
    'tau_fold': -6.0,     # a child node is shown as its folded form (else one line): one use about 20 messages ago
    'tau_full': -4.0,     # an entry is shown in full: about 6 messages ago
    'tau_short': -10.0,   # an entry is shown as its short form (else one line): about 150 messages ago
    'working': 6,         # the focus's latest entries always in full (working memory)
    'points': 6,          # entry points outside the focus at most
    'inside': 2,          # entries recalled by meaning inside an entry point
}


# ---- activation ------------------------------------------------------------------------------------------------------------
def _act(ts, now):
    s = sum((now - t + 1) ** -DECAY for t in ts if t <= now)
    return math.log(s) if s > 0 else -50.0


def base_levels(mem):
    """subject -> base activation, for every node ('N3') and every placed entry ('#12'); cached until something changes."""
    if 'base' in mem._cache: return mem._cache['base']
    now, uses = mem.now_t(), mem.uses()
    idx = mem._index()[0]
    nodes = mem.nodes()
    own = {}
    for nid in nodes:
        ts = {t for t, _, _ in uses.get(nid, [])}
        ts |= {mem.t_of(e) for e in idx.get(nid, {})}
        own[nid] = ts
    out, agg = {}, {}

    def times(nid, seen=()):
        if nid in agg: return agg[nid]
        ts = set(own.get(nid, ()))
        for k in mem.child_nodes(nid):
            if k not in seen: ts |= times(k, seen + (nid,))
        agg[nid] = ts
        return ts
    for nid in nodes: out[nid] = _act(times(nid), now)
    for es in idx.values():
        for e in es:
            k = f'#{e}'
            if k not in out: out[k] = _act([mem.t_of(e)] + [t for t, _, _ in uses.get(k, [])], now)
    mem._cache['base'] = out
    return out


def tree_steps(mem, a, b):
    pa, pb = mem.path(a)[::-1], mem.path(b)[::-1]           # top first
    n = 0
    while n < min(len(pa), len(pb)) and pa[n] == pb[n]: n += 1
    return (len(pa) - n) + (len(pb) - n)


def identity_text(mem, nid):
    n = mem.node(nid) or {}
    f = mem.fold(nid) or {}
    return ' '.join(x for x in [n.get('title'), n.get('purpose'), f.get('identity'), ' '.join(f.get('cues') or [])] if x)


def entry_text(mem, e):
    if e['kind'] == 'return':
        f = mem.fold(e['id']) or {}
        return f.get('done') or e['text'][:600]
    return NL.join(e.get('parts') or []) or e['text']


class Recall:
    """Priorities for one view: base activation plus the spread from a focus node and from the words at hand."""

    def __init__(self, mem, *, focus=None, cue='', embed=None, params=None):
        self.mem, self.focus, self.cue, self.embed = mem, focus, cue or '', embed
        self.p = dict(PARAMS, **(params or {}))
        self.base = base_levels(mem)
        self._cue_vec, self._sims = None, {}
        f = mem.node(focus) or {}
        self.builds = set(f.get('builds_on') or []) | {k for k, n in mem.nodes().items() if focus and focus in (n.get('builds_on') or [])}

    def _vec(self):
        if self._cue_vec is None and self.embed and self.cue.strip():
            import numpy as np
            v = np.array(self.embed([self.cue[:2000]])[0], dtype=float)
            self._cue_vec = v / (np.linalg.norm(v) + 1e-9)
        return self._cue_vec

    def similarity(self, items):
        """items: {key: text} -> {key: cosine similarity to the cue} (0 without embeddings)."""
        q = self._vec()
        todo = {k: t for k, t in items.items() if k not in self._sims}
        if q is not None and todo:
            import numpy as np
            ks = list(todo)
            v = np.array(self.embed([(todo[k] or ' ')[:1500] for k in ks]), dtype=float)
            v /= np.linalg.norm(v, axis=1, keepdims=True) + 1e-9
            for k, s in zip(ks, (v @ q).tolist()): self._sims[k] = s
        return {k: self._sims.get(k, 0.0) for k in items}

    def meaning(self, key):
        s = self._sims.get(key, 0.0)
        return self.p['w_meaning'] * max(0.0, s - self.p['sim0'])

    def node(self, nid):
        b = self.base.get(nid, -50.0)
        if self.focus: b += self.p['w_tree'] / (1 + tree_steps(self.mem, nid, self.focus))
        if nid in self.builds: b += self.p['w_builds']
        return b + self.meaning(nid)

    def entry(self, eid):
        k = f'#{eid}'
        return self.base.get(k, -50.0) + self.meaning(k)

    def points(self, exclude=(), k=None):
        """Entry points outside `exclude`: the nodes whose priority is above tau_point, best first."""
        nodes = [n for n in self.mem.nodes() if n not in exclude and (self.mem.node(n) or {}).get('status') != 'merged']
        self.similarity({n: identity_text(self.mem, n) for n in nodes})
        scored = sorted(((self.node(n), n) for n in nodes), reverse=True)
        return [(n, s) for s, n in scored if s >= self.p['tau_point']][:k or self.p['points']]


# ---- rendering ---------------------------------------------------------------------------------------------------------------
WHO = {'user': 'user', 'ctm': 'CTM', 'return': 'agent', 'note': 'note', 'dispatch': 'input'}
INSIDE_RECENT = 80        # entries compared by meaning inside an entry point: its latest ones


def mark(shown, key, level):
    if shown is not None and key not in shown: shown[key] = level


def node_line(mem, nid):
    n = mem.node(nid) or {}
    kids = mem.children(nid)
    return f"[{nid}] {n.get('title') or '(untitled)'} ({n.get('status', 'open')}; {len(kids)} part{'s' if len(kids) != 1 else ''})"


def entry_line(mem, e, width=110):
    body = ' '.join(entry_text(mem, e).split())
    return f"[#{e['id']} {WHO.get(e['kind'], e['kind'])}] {body[:width]}{'...' if len(body) > width else ''}"


def entry_short(mem, e):
    if e['kind'] == 'return':
        f = mem.fold(e['id']) or {}
        bits = [f.get('done') or e['text'][:400]]
        if f.get('changed'): bits.append('changed: ' + (f['changed'] if isinstance(f['changed'], str) else ', '.join(f['changed'])))
        if f.get('open'): bits.append('open: ' + '; '.join(f['open']))
        return f"[#{e['id']} agent, short form] " + ' | '.join(b for b in bits if b)
    body = entry_text(mem, e)
    return f"[#{e['id']} {WHO.get(e['kind'], e['kind'])}] {body[:400]}{' ...' if len(body) > 400 else ''}"


def entry_full(mem, e):
    body = NL.join(f'(part) {p}' for p in e.get('parts') or []) or e['text']
    return f"[#{e['id']} {WHO.get(e['kind'], e['kind'])}] {body}"


def folded(mem, nid, indent=''):
    """A node's folded form: identity and cues, what holds now, what is open, and what is inside (one line per child)."""
    f = mem.fold(nid)
    out = [indent + node_line(mem, nid)]
    if f:
        if f.get('identity'): out.append(indent + '  is: ' + f['identity'] + (f" (cues: {', '.join(f['cues'])})" if f.get('cues') else ''))
        for h in f.get('holds_now') or []:
            out.append(indent + '  holds now: ' + (h.get('text') if isinstance(h, dict) else str(h))
                       + (f" [{', '.join(h.get('from') or [])}]" if isinstance(h, dict) and h.get('from') else ''))
        if f.get('open'): out.append(indent + '  open: ' + '; '.join(f['open']))
        for c in f.get('contents') or []:
            if isinstance(c, dict): out.append(indent + f"  - [{c.get('child')}] {c.get('line', '')}")
    else:                                           # not folded yet: what is known without a fold
        n = mem.node(nid) or {}
        if n.get('purpose'): out.append(indent + '  purpose: ' + n['purpose'])
        kids = visible_children(mem, nid)
        for c in kids[-SPAN:]:
            if c['type'] == 'node': out.append(indent + '  - ' + node_line(mem, c['id']))
            else: out.append(indent + '  - ' + entry_line(mem, c['entry'], 90))
        if len(kids) > SPAN: out.append(indent + f'  (and {len(kids) - SPAN} earlier parts)')
    return NL.join(out)


def shows(e):
    """Entries a reader sees: not inputs (built from the rest), not relays (they repeat their returns), not routing lines."""
    return bool(e) and e['kind'] != 'dispatch' and not e.get('relay') and not e.get('route')


def visible_counts(mem):
    """node -> how many children a reader sees, for every node in one pass (the page's tree)."""
    idx = mem._index()[0]
    hidden = {i for i, k, meta in mem.db.execute('select id, kind, meta from entries').fetchall()
              if k == 'dispatch' or '"relay": true' in meta or '"route": true' in meta}
    out = {}
    for nid, n in mem.nodes().items():
        p = n.get('parent')
        if n.get('status') != 'merged': out[p] = out.get(p, 0) + 1
    for nid, es in idx.items():
        out[nid] = out.get(nid, 0) + sum(1 for e in es if e not in hidden)
    return out


def visible_children(mem, nid):
    """A node's children a reader sees, each entry child with its entry fetched once (`entry`)."""
    kids = mem.children(nid)
    ents = {e['id']: e for e in mem.entries(ids=[c['id'] for c in kids if c['type'] == 'entry'])}
    out = []
    for c in kids:
        if c['type'] == 'node':
            if (mem.node(c['id']) or {}).get('status') != 'merged': out.append(c)
        elif shows(ents.get(c['id'])):
            out.append(dict(c, entry=dict(ents[c['id']], parts=c.get('parts'))))
    return out


def unfold(mem, nid, r, *, shown, depth=0, max_depth=2, working=True):
    """A node unfolded: its children in time order, each at the resolution its priority earns."""
    pad = '  ' * depth
    kids = visible_children(mem, nid)
    ents = [c for c in kids if c['type'] == 'entry']
    wm = {c['id'] for c in ents[-r.p['working']:]} if working else set()
    r.similarity({f"#{c['id']}": entry_text(mem, c['entry']) for c in ents})
    r.similarity({c['id']: identity_text(mem, c['id']) for c in kids if c['type'] == 'node'})
    out = []
    if len(kids) > 3 * SPAN:                          # not grouped yet (a safety limit): the earliest as one line
        early, kids = kids[:-3 * SPAN], kids[-3 * SPAN:]
        out.append(pad + f"(earlier: {len(early)} parts not grouped yet; ask for them by id)")
        for c in early: mark(shown, c['id'] if c['type'] == 'node' else f"#{c['id']}", 'counted')
    for c in kids:
        if c['type'] == 'node':
            pr = r.node(c['id'])
            if pr >= r.p['tau_unfold'] and depth < max_depth:
                mark(shown, c['id'], 'unfolded')
                out.append(folded(mem, c['id'], pad).split(NL)[0])
                out.append(unfold(mem, c['id'], r, shown=shown, depth=depth + 1, max_depth=max_depth, working=False))
            elif pr >= r.p['tau_fold']:
                mark(shown, c['id'], 'folded'); out.append(folded(mem, c['id'], pad))
            else:
                mark(shown, c['id'], 'line'); out.append(pad + node_line(mem, c['id']))
        else:
            e = c['entry']
            pr = r.entry(c['id'])
            if c['id'] in wm or pr >= r.p['tau_full']:
                mark(shown, f"#{c['id']}", 'full'); out.append(pad + entry_full(mem, e))
            elif pr >= r.p['tau_short']:
                mark(shown, f"#{c['id']}", 'short'); out.append(pad + entry_short(mem, e))
            else:
                mark(shown, f"#{c['id']}", 'line'); out.append(pad + entry_line(mem, e))
    return NL.join(x for x in out if x) or pad + '(nothing yet)'


def path_text(mem, nid):
    return ' / '.join(f"{(mem.node(x) or {}).get('title') or x} [{x}]" for x in reversed(mem.path(nid))) or '(the main conversation)'


def cut(mem, focus, r, *, shown=None):
    """The memory a reader gets around a focus: the path (each ancestor's identity), the focus unfolded, the siblings near it,
    and the other entry points with their paths, folded. Returns text; `shown` records how each node and entry appears."""
    out = []
    path = mem.path(focus)
    for depth, a in enumerate(reversed(path[1:])):
        f = mem.fold(a) or {}
        n = mem.node(a) or {}
        mark(shown, a, 'path')
        out.append('  ' * depth + node_line(mem, a) + (f" - {f.get('identity') or n.get('purpose') or ''}" if (f.get('identity') or n.get('purpose')) else ''))
    pad = '  ' * max(len(path) - 1, 0)
    if focus:
        mark(shown, focus, 'focus')
        n = mem.node(focus) or {}
        out.append(pad + node_line(mem, focus) + ' <- this work')
        f = mem.fold(focus) or {}
        if f.get('identity') or n.get('purpose'): out.append(pad + '  is: ' + (f.get('identity') or n.get('purpose')))
        for h in f.get('holds_now') or []:
            out.append(pad + '  holds now: ' + (h.get('text') if isinstance(h, dict) else str(h)))
        out.append(unfold(mem, focus, r, shown=shown, depth=len(path)))
        sibs = [s for s in mem.child_nodes(n.get('parent')) if s != focus and (mem.node(s) or {}).get('status') != 'merged']
        r.similarity({s: identity_text(mem, s) for s in sibs})
        near = sorted(((r.node(s), s) for s in sibs), reverse=True)
        lines = []
        for k, (pr, s) in enumerate(near[:SPAN]):
            if k == 0 and pr >= r.p['tau_fold']:          # the nearest sibling folded (what new executors most often lacked)
                mark(shown, s, 'folded'); lines.append(folded(mem, s, pad))
            elif pr >= r.p['tau_fold']:
                mark(shown, s, 'line'); lines.append(pad + node_line(mem, s))
        if lines: out += [pad + '(next to it)'] + lines
    near_ids = set(mem.subtree(focus)) | set(path) if focus else set()
    pts = r.points(exclude=near_ids)
    if pts:
        out.append('')
        out.append('(also recalled: other work this may relate to)')
        for k_, (nid, _) in enumerate(pts):
            mark(shown, nid, 'folded')
            above = mem.path(nid)[1:]
            if above: out.append(f"under {path_text(mem, above[0])}:")
            out.append(folded(mem, nid))
            if r.embed and r.p['inside'] and k_ < 3:        # inside the first entry points: the latest parts closest in meaning
                ids = sorted(e for x in mem.subtree(nid) for e in mem.entry_ids(x))[-INSIDE_RECENT:]
                ents = [e for e in mem.entries(ids=ids, kinds=('user', 'return'))]
                sims = r.similarity({f"#{e['id']}": entry_text(mem, e) for e in ents})
                best = sorted(((s, k) for k, s in sims.items() if s - r.p['sim0'] > 0.15), reverse=True)[:r.p['inside']]
                for _, k in best:
                    e = mem.entry(int(k[1:]))
                    mark(shown, k, 'short'); out.append('  ' + entry_short(mem, e))
    return NL.join(out)


def unfold_on_request(mem, ids, *, why=None, source='agent'):
    """What a reader asked for by id: a node unfolded (its children, each as its short form) or an entry in full. A use."""
    out = []
    for x in ids:
        x = str(x).strip().lstrip('[').rstrip(']')
        if x.startswith('N') and mem.node(x):
            mem.use(x, f'unfolded for {source}', why=why)
            out.append(folded(mem, x))
            for c in visible_children(mem, x):
                if c['type'] == 'node': out.append('  - ' + node_line(mem, c['id']))
                else: out.append('  ' + entry_short(mem, c['entry']))
        elif x.lstrip('#').isdigit() and mem.entry(int(x.lstrip('#'))):
            e = mem.entry(int(x.lstrip('#')))
            mem.use(f"#{e['id']}", f'opened for {source}', why=why)
            out.append(entry_full(mem, e))
    return NL.join(out)
