"""The record and the index over it (docs/fold-design.md, section 3).

Entries are what was said, sent and returned, never changed. Facts are the index - nodes of the tree (untyped, any depth), where
each entry is placed, folds, holds, sub conversations - each with time and source, optionally the fact it replaces, and optionally
a batch (facts made together, undone together). A newer version replaces an older one for good; a `retract` undoes a fact. A fact
is current when every fact that replaces it (up to the time asked) has been undone: undoing a replacement makes the replaced fact
current again, and undoing an undo restores what it undid. Any earlier state of the index can be read.

Uses (what was used, when, counted in the user's messages) are kept in their own append-only table: they are frequent, are never
undone, and only feed activation (3.4).
"""
import json
import sqlite3
import time
import uuid

SCHEMA = """
create table if not exists entries (id integer primary key, at real not null, kind text not null, text text not null, meta text not null);
create table if not exists facts (id integer primary key, at real not null, source text not null, kind text not null,
                                  subject text not null, data text not null, replaces integer);
create index if not exists facts_kind on facts(kind, subject);
create index if not exists facts_replaces on facts(replaces);
create table if not exists uses (id integer primary key, t integer not null, at real not null, subject text not null, how text not null, why text);
create index if not exists uses_subject on uses(subject);
"""
ENTRY_KINDS = ('user', 'ctm', 'dispatch', 'return', 'note')
PREFIX = {'node': 'N', 'hold': 'H', 'sub': 'S'}
NODE_FIELDS = {'title': '', 'purpose': '', 'parent': None, 'status': 'open', 'working_dir': '', 'builds_on': []}


def esub(eid):
    """The subject an entry has in folds and uses."""
    return f'#{int(eid)}'


class Memory:
    def __init__(self, path=':memory:'):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript(SCHEMA)
        self._live = None                            # the set of current fact ids for the present time
        self._cache = {}                             # present-time reads, kept up to date by new facts (a retraction clears them)
        self._maxid = {}                             # the largest numeric id per kind, once read

    def commit(self):
        self.db.commit()

    def _changed(self, kind=None, f=None):
        """Keep the present-time caches right after a new fact. A fact that is not a retraction is current and makes the fact it
        replaces not current, so the cached current facts, the newest fact per subject and the tree's children are updated in
        place; a retraction can restore earlier facts, so then everything is recomputed."""
        if kind is None or kind == 'retract' or self._live is None:
            self._live = None; self._cache = {}
            return
        rep = f['replaces']
        self._live.add(f['id'])
        if rep is not None: self._live.discard(rep)
        self._cache.pop('base', None)
        cur, one = self._cache.get(('current', kind)), self._cache.get(('one', kind))
        old = None
        if cur is not None:
            if rep is not None:
                old = next((x for x in cur if x['id'] == rep), None)
                if old is not None: cur.remove(old)
            cur.append(f)
        elif rep is not None:                       # what it replaces is unknown here: drop what depends on it
            self._cache.pop(('one', kind), None); one = None
            if kind == 'node': self._cache.pop('kids', None)
        if one is not None:
            if old is not None and (one.get(old['subject']) or {}).get('id') == old['id']: del one[old['subject']]
            one[f['subject']] = f
        kids = self._cache.get('kids')
        if kind == 'node' and kids is not None:
            if old is not None and old['subject'] == f['subject']:
                ps = kids.get(old['data'].get('parent'))
                if ps and f['subject'] in ps: ps.remove(f['subject'])
            elif old is not None or rep is not None:
                self._cache.pop('kids', None); kids = None
            if kids is not None:
                ps = kids.setdefault(f['data'].get('parent'), [])
                if f['subject'] not in ps: ps.append(f['subject'])

    def _placed(self, f):
        """Keep the placement index up to date in place after a new placement (rebuilding it scans every placement)."""
        if 'index' not in self._cache: return
        idx, last, by_entry, ats = self._cache['index']
        e = int(f['subject'])
        if f['replaces'] is not None:
            old = next((x for x in by_entry.get(e, []) if x['id'] == f['replaces']), None)
            if old:
                by_entry[e].remove(old)
                n0 = old['data'].get('node')
                ps = idx.get(n0, {}).get(e)
                if ps is not None:
                    if old['data'].get('part') in ps: ps.remove(old['data'].get('part'))
                    if not ps: del idx[n0][e]
                    rest = idx.get(n0, {})
                    if rest: last[n0] = max(ats.get(x, 0) for x in rest)
                    else: last.pop(n0, None)
        if e not in ats:
            r = self.db.execute('select at from entries where id=?', (e,)).fetchone()
            ats[e] = r[0] if r else 0
        n = f['data'].get('node')
        idx.setdefault(n, {}).setdefault(e, []).append(f['data'].get('part'))
        by_entry.setdefault(e, []).append(f)
        last[n] = max(last.get(n, 0), ats.get(e, 0))

    # ---- the record ---------------------------------------------------------------------------------------------------
    def add_entry(self, kind, text, *, at=None, **meta):
        assert kind in ENTRY_KINDS, kind
        cur = self.db.execute('insert into entries(at, kind, text, meta) values (?,?,?,?)',
                              (at if at is not None else time.time(), kind, text or '', json.dumps(meta, ensure_ascii=False)))
        for k in ('index', 't_of', 'base'): self._cache.pop(k, None)
        if kind == 'user': self._cache.pop('now_t', None)
        return cur.lastrowid

    @staticmethod
    def _entry(r):
        return {'id': r[0], 'at': r[1], 'kind': r[2], 'text': r[3], **json.loads(r[4])}

    def entry(self, eid):
        r = self.db.execute('select id, at, kind, text, meta from entries where id=?', (int(eid),)).fetchone()
        return self._entry(r) if r else None

    def entries(self, *, kinds=None, after=None, before=None, ids=None, limit=None, newest=False):
        q, a = 'select id, at, kind, text, meta from entries where 1=1', []
        if kinds: q += f" and kind in ({','.join('?' * len(kinds))})"; a += list(kinds)
        if after is not None: q += ' and id > ?'; a.append(after)
        if before is not None: q += ' and id < ?'; a.append(before)
        if ids is not None:
            ids = [int(i) for i in ids]
            if not ids: return []
            out = []
            for k in range(0, len(ids), 900):         # SQLite's limit on parameters
                out += [self._entry(r) for r in self.db.execute(q + f" and id in ({','.join('?' * len(ids[k:k + 900]))})", a + ids[k:k + 900]).fetchall()]
            out.sort(key=lambda e: e['id'], reverse=newest)
            return out[:limit] if limit else out
        q += ' order by id desc' if newest else ' order by id'
        if limit: q += f' limit {int(limit)}'
        return [self._entry(r) for r in self.db.execute(q, a).fetchall()]

    # ---- the index ----------------------------------------------------------------------------------------------------
    def new_id(self, kind):
        """The next id after the largest in use (imported ids need not be consecutive)."""
        p = PREFIX[kind]
        if kind not in self._maxid:
            self._maxid[kind] = max([int(s[len(p):]) for (s,) in self.db.execute('select distinct subject from facts where kind=?', (kind,)).fetchall()
                                     if s.startswith(p) and s[len(p):].isdigit()] + [0])
        return f'{p}{self._maxid[kind] + 1}'

    @staticmethod
    def new_batch():
        return 'b' + uuid.uuid4().hex[:10]

    def add_fact(self, kind, subject, data, *, source, at=None, replaces=None, batch=None):
        if batch: data = dict(data, batch=batch)
        cur = self.db.execute('insert into facts(at, source, kind, subject, data, replaces) values (?,?,?,?,?,?)',
                              (at if at is not None else time.time(), source, kind, str(subject), json.dumps(data, ensure_ascii=False), replaces))
        f = {'id': cur.lastrowid, 'at': at if at is not None else time.time(), 'source': source, 'kind': kind, 'subject': str(subject),
             'data': json.loads(json.dumps(data, ensure_ascii=False)), 'replaces': replaces}
        incremental = self._live is not None and kind != 'retract'
        self._changed(kind, f)
        if kind == 'place':
            if incremental: self._placed(f)
            else: self._cache.pop('index', None)
        p = PREFIX.get(kind)
        if p and kind in self._maxid and str(subject).startswith(p) and str(subject)[len(p):].isdigit():
            self._maxid[kind] = max(self._maxid[kind], int(str(subject)[len(p):]))
        return cur.lastrowid

    def _current_ids(self, at=None):
        """Ids of the facts no current fact replaces, as of `at` (cached for the present)."""
        if at is None and self._live is not None: return self._live
        rows = self.db.execute('select id, replaces, kind from facts' + (' where at<=?' if at is not None else ''), (at,) if at is not None else ()).fetchall()
        by, kind = {}, {}
        for fid, rep, k in rows:
            kind[fid] = k
            if rep is not None: by.setdefault(rep, []).append(fid)
        undone = {}
        for fid, _, _ in sorted(rows, reverse=True):    # a replacing fact is newer than the one it replaces
            undone[fid] = any(kind[r] == 'retract' and not undone[r] for r in by.get(fid, ()))
        ids = {fid for fid, _, _ in rows if all(undone[r] for r in by.get(fid, ()))}
        if at is None: self._live = ids
        return ids

    @staticmethod
    def _fact(r):
        return {'id': r[0], 'at': r[1], 'source': r[2], 'kind': r[3], 'subject': r[4], 'data': json.loads(r[5]), 'replaces': r[6]}

    def fact(self, fid):
        r = self.db.execute('select id, at, source, kind, subject, data, replaces from facts where id=?', (fid,)).fetchone()
        return self._fact(r) if r else None

    def current(self, kind, *, subject=None, at=None, where=None):
        """Facts of a kind that no current fact replaces (as of `at`); retracted ones are not current."""
        if at is None and subject is None:
            if ('current', kind) not in self._cache: self._cache[('current', kind)] = self._current(kind, None, None)
            out = self._cache[('current', kind)]
            return [f for f in out if where(f)] if where else list(out)
        return self._current(kind, subject, at, where)

    def _current(self, kind, subject, at, where=None):
        live = self._current_ids(at)
        q = ('select id, at, source, kind, subject, data, replaces from facts where kind=?'
             + (' and subject=?' if subject is not None else '') + (' and at<=?' if at is not None else '') + ' order by id')
        a = [kind] + ([str(subject)] if subject is not None else []) + ([at] if at is not None else [])
        out = [self._fact(r) for r in self.db.execute(q, a).fetchall() if r[0] in live]
        return [f for f in out if where(f)] if where else out

    def one(self, kind, subject, *, at=None):
        if at is None:
            idx = self._cache.get(('one', kind))
            if idx is None:
                idx = {}
                for f in self.current(kind): idx[f['subject']] = f
                self._cache[('one', kind)] = idx
            return idx.get(str(subject))
        fs = self.current(kind, subject=subject, at=at)
        return fs[-1] if fs else None

    def history(self, kind, subject):
        return [self._fact(r) for r in self.db.execute(
            'select id, at, source, kind, subject, data, replaces from facts where kind=? and subject=? order by id', (kind, str(subject))).fetchall()]

    def retract(self, fid, *, source, at=None, why=''):
        """Undo a fact (it is no longer current); the retraction is a fact itself."""
        f = self.fact(fid)
        return self.add_fact('retract', f['subject'] if f else '', {'kind': f['kind'] if f else '', 'why': why}, source=source, at=at, replaces=fid)

    def restore(self, retract_id, *, source, at=None):
        """Undo an undo: the retraction is retracted, so what it undid is current again."""
        return self.retract(retract_id, source=source, at=at, why='undo restored')

    def batch_facts(self, batch):
        return [self._fact(r) for r in self.db.execute(
            "select id, at, source, kind, subject, data, replaces from facts where data like ? order by id", (f'%"batch": "{batch}"%',)).fetchall()]

    def undo_batch(self, batch, *, source, at=None, why=''):
        """Undo every current fact made together (a grouping, a merge), newest first. Nodes the batch created go with it, with
        what was done to them later (moved under a later group) and what was placed in them later."""
        why = why or f'batch {batch} undone'
        facts = self.batch_facts(batch)
        created = {f['subject'] for f in facts if f['kind'] == 'node' and f['replaces'] is None}
        later = [f for f in self.current('node') if f['subject'] in created] + \
                [f for f in self.current('place') if f['data'].get('node') in created]
        todo = {f['id']: f for f in facts if f['kind'] != 'retract'}
        todo.update({f['id']: f for f in later})
        done = []
        for fid in sorted(todo, reverse=True):
            if fid in self._current_ids():
                done.append(self.retract(fid, source=source, at=at, why=why))
        return done

    # ---- nodes ----------------------------------------------------------------------------------------------------------
    def node(self, nid, *, at=None):
        if not nid: return None
        f = self.one('node', nid, at=at)
        return dict(f['data'], id=f['subject'], fact=f['id'], source=f['source'], at=f['at']) if f else None

    def nodes(self, *, at=None):
        return {f['subject']: dict(f['data'], id=f['subject'], fact=f['id'], source=f['source'], at=f['at']) for f in self.current('node', at=at)}

    def set_node(self, nid, *, source, at=None, batch=None, **changes):
        """A new node (nid None) or a change of some of its fields; the full state is kept in each fact."""
        old = self.one('node', nid) if nid else None
        nid = nid or self.new_id('node')
        data = dict(NODE_FIELDS, **({k: v for k, v in old['data'].items() if k != 'batch'} if old else {}))
        data.update(changes)
        self.add_fact('node', nid, data, source=source, at=at, replaces=old['id'] if old else None, batch=batch)
        return nid

    def path(self, nid, *, at=None):
        """The node first, the topmost last (the root, the main conversation, is not a node)."""
        out, seen = [], set()
        while nid and nid not in seen:
            seen.add(nid); n = self.node(nid, at=at)
            if not n: break
            out.append(nid); nid = n.get('parent')
        return out

    def child_nodes(self, nid, *, at=None):
        if at is None:
            by = self._cache.get('kids')
            if by is None:
                by = {}
                for k, n in self.nodes().items(): by.setdefault(n.get('parent'), []).append(k)
                self._cache['kids'] = by
            return list(by.get(nid, []))
        return [k for k, n in self.nodes(at=at).items() if n.get('parent') == nid]

    def subtree(self, nid):
        """The node and every node under it."""
        out, todo = [], [nid]
        while todo:
            x = todo.pop(); out.append(x); todo += self.child_nodes(x)
        return out

    # ---- where entries are placed ----------------------------------------------------------------------------------------
    def place(self, entry, node, *, source, at=None, part=None, replaces=None, batch=None):
        """An entry (or a part of it: the quoted text) belongs to a node; node None means CTM itself (the root)."""
        return self.add_fact('place', entry, {'node': node, 'part': part}, source=source, at=at, replaces=replaces, batch=batch)

    def places(self, entry=None, *, at=None):
        if at is None:
            return self.current('place') if entry is None else list(self._index()[2].get(int(entry), []))
        return self.current('place', subject=entry, at=at)

    def _index(self):
        """Present time: node -> {entry id: [parts]}, node -> time of its latest direct entry, entry -> its place facts."""
        if 'index' not in self._cache:
            idx, by_entry = {}, {}
            for f in self.current('place'):
                e = int(f['subject'])
                idx.setdefault(f['data'].get('node'), {}).setdefault(e, []).append(f['data'].get('part'))
                by_entry.setdefault(e, []).append(f)
            ats = dict(self.db.execute('select id, at from entries').fetchall())
            last = {n: max(ats.get(e, 0) for e in es) for n, es in idx.items() if es}
            self._cache['index'] = (idx, last, by_entry, ats)
        return self._cache['index']

    def node_entries(self, nid, *, at=None, kinds=None):
        """Entries placed directly in a node, oldest first, with the part of each that belongs to it."""
        if at is None:
            parts = self._index()[0].get(nid, {})
        else:
            parts = {}
            for f in self.current('place', at=at):
                if f['data'].get('node') == nid: parts.setdefault(int(f['subject']), []).append(f['data'].get('part'))
        es = self.entries(ids=list(parts), kinds=kinds)
        return [dict(e, parts=[p for p in parts[e['id']] if p]) for e in es]

    def entry_ids(self, nid):
        return sorted(self._index()[0].get(nid, {}))

    def last_entry_at(self, nid):
        """The time of the latest entry in the node's subtree."""
        last = self._index()[1]
        return max([last.get(x, 0) for x in self.subtree(nid)] + [0]) or None

    def first_at(self, nid):
        """When a node began: its earliest entry in its subtree, else its creation."""
        idx, _, _, ats = self._index()
        ts = [ats.get(e) for x in self.subtree(nid) for e in idx.get(x, {})]
        ts = [t for t in ts if t]
        if ts: return min(ts)
        h = self.history('node', nid)
        return h[0]['at'] if h else 0

    def children(self, nid):
        """A node's children in time order: its child nodes and the entries placed directly in it."""
        idx, _, _, ats = self._index()
        out = [{'type': 'node', 'id': k, 'at': self.first_at(k)} for k in self.child_nodes(nid)]
        out += [{'type': 'entry', 'id': e, 'at': ats.get(e, 0), 'parts': [p for p in parts if p]} for e, parts in idx.get(nid, {}).items()]
        return sorted(out, key=lambda c: (c['at'], 0 if c['type'] == 'node' else 1, str(c['id'])))

    # ---- holds ---------------------------------------------------------------------------------------------------------
    def holds(self, *, at=None):
        return [dict(f['data'], id=f['subject'], fact=f['id'], source=f['source'], at=f['at']) for f in self.current('hold', at=at)]

    def hold(self, data, *, source, at=None, replaces=()):
        """A hold; the holds it replaces are no longer current (the first one through `replaces`, the others retracted)."""
        hid = self.new_id('hold')
        olds = [o for o in (self.one('hold', r) for r in replaces) if o]
        fid = self.add_fact('hold', hid, dict(data, replaced=[o['subject'] for o in olds]), source=source, at=at,
                            replaces=olds[0]['id'] if olds else None)
        for o in olds[1:]: self.add_fact('retract', o['subject'], {'kind': 'hold', 'why': f'replaced by {hid}'}, source=source, at=at, replaces=o['id'])
        return hid, fid

    # ---- folds ---------------------------------------------------------------------------------------------------------
    def fold(self, subject, *, at=None):
        """The folded form of a node (subject 'N3') or the short form of an entry (an entry id, or '#12')."""
        if isinstance(subject, int) or (isinstance(subject, str) and subject.isdigit()): subject = esub(subject)
        f = self.one('fold', subject, at=at)
        return dict(f['data'], fact=f['id'], at=f['at']) if f else None

    def set_fold(self, subject, data, *, source='ctm', at=None):
        if isinstance(subject, int): subject = esub(subject)
        old = self.one('fold', subject)
        return self.add_fact('fold', subject, data, source=source, at=at, replaces=old['id'] if old else None)

    # ---- uses (activation) -------------------------------------------------------------------------------------------------
    def now_t(self):
        """The present on the activity clock: the number of the user's messages so far."""
        if 'now_t' not in self._cache:
            self._cache['now_t'] = self.db.execute("select count(*) from entries where kind='user'").fetchone()[0]
        return self._cache['now_t']

    def t_of(self, eid):
        """An entry's time on the activity clock."""
        if 't_of' not in self._cache:
            t, out = 0, {}
            for i, k in self.db.execute('select id, kind from entries order by id').fetchall():
                if k == 'user': t += 1
                out[i] = t
            self._cache['t_of'] = out
        return self._cache['t_of'].get(int(eid), self.now_t())

    def use(self, subject, how, *, at=None, why=None, t=None):
        """Something was used: a node ('N3') or an entry ('#12'). Being shown in a context is not a use."""
        self.db.execute('insert into uses(t, at, subject, how, why) values (?,?,?,?,?)',
                        (self.now_t() if t is None else t, at if at is not None else time.time(), str(subject), how, why))
        self._cache.pop('uses', None); self._cache.pop('base', None)

    def uses(self):
        """subject -> [(t, how, why)]"""
        if 'uses' not in self._cache:
            out = {}
            for t, s, how, why in self.db.execute('select t, subject, how, why from uses order by id').fetchall():
                out.setdefault(s, []).append((t, how, why))
            self._cache['uses'] = out
        return self._cache['uses']

    # ---- sub conversations (executors) ---------------------------------------------------------------------------------------
    def sub(self, sid):
        f = self.one('sub', sid)
        return dict(f['data'], id=sid) if f else None

    def subs(self, node=None):
        out = [dict(f['data'], id=f['subject']) for f in self.current('sub')]
        return [s for s in out if node is None or s.get('node') == node]

    def set_sub(self, sid, *, source='ctm', at=None, **changes):
        old = self.one('sub', sid) if sid else None
        sid = sid or self.new_id('sub')
        data = dict(old['data'] if old else {'node': None, 'state': 'new', 'session_file': '', 'seen': 0, 'readonly': False})
        data.update(changes)
        self.add_fact('sub', sid, data, source=source, at=at, replaces=old['id'] if old else None)
        return sid

    # ---- knowledge pages (second, subject-oriented index) ------------------------------------------------------------------
    def page(self, slug, *, at=None):
        if not slug: return None
        f = self.one('page', slug, at=at)
        return dict(f['data'], slug=f['subject'], fact=f['id'], source=f['source'], at=f['at']) if f else None

    def pages(self, *, at=None, include_archived=False):
        out = {}
        for f in self.current('page', at=at):
            if not include_archived and f['data'].get('status') == 'archived': continue
            out[f['subject']] = dict(f['data'], slug=f['subject'], fact=f['id'], source=f['source'], at=f['at'])
        return out

    def set_page(self, slug, data, *, source='ctm', at=None, batch=None):
        old = self.one('page', slug)
        merged = dict({k: v for k, v in old['data'].items() if k != 'batch'} if old else {'status': 'active', 'sources': [], 'cues': []})
        merged.update(data)
        return self.add_fact('page', slug, merged, source=source, at=at, replaces=old['id'] if old else None, batch=batch)

    def dream_cursor(self):
        """node id -> latest fold fact id already consolidated into knowledge pages."""
        f = self.one('dream', 'cursor')
        return dict(f['data'].get('folded_facts') or {}) if f else {}

    def set_dream_cursor(self, folded_facts, *, source='ctm', at=None, batch=None):
        old = self.one('dream', 'cursor')
        return self.add_fact('dream', 'cursor', {'folded_facts': dict(folded_facts)}, source=source, at=at,
                             replaces=old['id'] if old else None, batch=batch)

    def import_cursor(self):
        """session id -> {'last_order': int, 'last_modified': float, 'last_t': float, 'nodes': [nid, ...]}."""
        f = self.one('import', 'cursor')
        return dict(f['data'].get('sessions') or {}) if f else {}

    def set_import_cursor(self, sessions, *, source='ctm', at=None, batch=None):
        old = self.one('import', 'cursor')
        return self.add_fact('import', 'cursor', {'sessions': dict(sessions)}, source=source, at=at,
                             replaces=old['id'] if old else None, batch=batch)
