"""The record and the index over it (docs/fold-design.md, sections 3 and 6).

Both tables are append-only. Entries are what was said and returned, never changed. Facts are the index - branches, assignments
of entries to branches, pinned rules, folds of returns, sub conversations - each with time and source, and optionally the fact it
replaces. A newer version replaces an older one for good; a `retract` undoes a fact. A fact is current when every fact that
replaces it (up to the time asked) has been undone: undoing a replacement makes the replaced fact current again, and undoing an
undo restores what it undid. Any earlier state of the index can be read.
"""
import json
import sqlite3
import time

SCHEMA = """
create table if not exists entries (id integer primary key, at real not null, kind text not null, text text not null, meta text not null);
create table if not exists facts (id integer primary key, at real not null, source text not null, kind text not null,
                                  subject text not null, data text not null, replaces integer);
create index if not exists facts_kind on facts(kind, subject);
create index if not exists facts_replaces on facts(replaces);
"""
ENTRY_KINDS = ('user', 'ctm', 'dispatch', 'return', 'note')
PREFIX = {'branch': 'B', 'rule': 'R', 'sub': 'S'}


class Memory:
    def __init__(self, path=':memory:'):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript(SCHEMA)
        self._live = None                            # the set of current fact ids for the present time
        self._cache = {}                             # present-time reads (current facts per kind, the branch index); cleared by any new fact

    def commit(self):
        self.db.commit()

    # ---- the record ---------------------------------------------------------------------------------------------------
    def add_entry(self, kind, text, *, at=None, **meta):
        assert kind in ENTRY_KINDS, kind
        cur = self.db.execute('insert into entries(at, kind, text, meta) values (?,?,?,?)',
                              (at if at is not None else time.time(), kind, text or '', json.dumps(meta, ensure_ascii=False)))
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
            q += f" and id in ({','.join('?' * len(ids))})"; a += ids
        q += ' order by id desc' if newest else ' order by id'
        if limit: q += f' limit {int(limit)}'
        return [self._entry(r) for r in self.db.execute(q, a).fetchall()]

    # ---- the index ----------------------------------------------------------------------------------------------------
    def new_id(self, kind):
        n = self.db.execute('select count(distinct subject) from facts where kind=?', (kind,)).fetchone()[0]
        return f'{PREFIX[kind]}{n + 1}'

    def add_fact(self, kind, subject, data, *, source, at=None, replaces=None):
        cur = self.db.execute('insert into facts(at, source, kind, subject, data, replaces) values (?,?,?,?,?,?)',
                              (at if at is not None else time.time(), source, kind, str(subject), json.dumps(data, ensure_ascii=False), replaces))
        self._live = None; self._cache = {}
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

    # ---- branches -----------------------------------------------------------------------------------------------------
    def branch(self, bid, *, at=None):
        f = self.one('branch', bid, at=at)
        return dict(f['data'], id=bid, fact=f['id'], source=f['source'], at=f['at']) if f else None

    def branches(self, *, at=None):
        return {f['subject']: dict(f['data'], id=f['subject'], fact=f['id'], source=f['source'], at=f['at']) for f in self.current('branch', at=at)}

    def set_branch(self, bid, *, source, at=None, **changes):
        """A new branch (bid None) or a change of some of its fields; the full state is kept in each fact."""
        old = self.one('branch', bid) if bid else None
        bid = bid or self.new_id('branch')
        data = dict(old['data'] if old else {'title': '', 'purpose': '', 'parent': None, 'kind': 'task', 'status': 'open', 'working_dir': ''})
        data.update(changes)
        self.add_fact('branch', bid, data, source=source, at=at, replaces=old['id'] if old else None)
        return bid

    def path(self, bid, *, at=None):
        out, seen = [], set()
        while bid and bid not in seen:
            seen.add(bid); b = self.branch(bid, at=at)
            if not b: break
            out.append(bid); bid = b.get('parent')
        return out                                   # the branch first, the top last

    def children(self, bid, *, at=None):
        return [k for k, b in self.branches(at=at).items() if b.get('parent') == bid]

    # ---- assignments ----------------------------------------------------------------------------------------------------
    def assign(self, entry, branch, *, source, at=None, part=None, replaces=None):
        """An entry (or a part of it: the quoted text) belongs to a branch; branch None means CTM itself."""
        return self.add_fact('assign', entry, {'branch': branch, 'part': part}, source=source, at=at, replaces=replaces)

    def assignments(self, entry=None, *, at=None):
        return self.current('assign', subject=entry, at=at)

    def _branch_index(self):
        """Present time: branch -> {entry id: [parts]}, and branch -> time of its latest entry (one pass, cached)."""
        if 'branch_index' not in self._cache:
            idx = {}
            for f in self.current('assign'):
                idx.setdefault(f['data'].get('branch'), {}).setdefault(int(f['subject']), []).append(f['data'].get('part'))
            ats = dict(self.db.execute('select id, at from entries').fetchall())
            last = {b: max(ats.get(e, 0) for e in es) for b, es in idx.items() if es}
            self._cache['branch_index'] = (idx, last)
        return self._cache['branch_index']

    def last_entry_at(self, bid):
        return self._branch_index()[1].get(bid)

    def branch_entries(self, bid, *, at=None, kinds=None):
        """Entries assigned to a branch, oldest first, with the part of each that belongs to it."""
        if at is None:
            parts = self._branch_index()[0].get(bid, {})
        else:
            parts = {}
            for f in self.current('assign', at=at):
                if f['data'].get('branch') == bid: parts.setdefault(int(f['subject']), []).append(f['data'].get('part'))
        es = self.entries(ids=list(parts), kinds=kinds)
        return [dict(e, parts=[p for p in parts[e['id']] if p]) for e in es]

    # ---- rules, folds, sub conversations ---------------------------------------------------------------------------------
    def rules(self, *, at=None):
        return [dict(f['data'], id=f['subject'], fact=f['id'], source=f['source'], at=f['at']) for f in self.current('rule', at=at)]

    def pin(self, data, *, source, at=None, replaces=()):
        """A pinned rule; the rules it replaces are no longer current (the first one through `replaces`, the others retracted)."""
        rid = self.new_id('rule')
        olds = [self.one('rule', r) for r in replaces]
        olds = [o for o in olds if o]
        fid = self.add_fact('rule', rid, dict(data, replaced=[o['subject'] for o in olds]), source=source, at=at,
                            replaces=olds[0]['id'] if olds else None)
        for o in olds[1:]: self.add_fact('retract', o['subject'], {'kind': 'rule', 'why': f'replaced by {rid}'}, source=source, at=at, replaces=o['id'])
        return rid, fid

    def fold(self, return_entry, *, at=None):
        f = self.one('fold', return_entry, at=at)
        return f['data'] if f else None

    def sub(self, sid):
        f = self.one('sub', sid)
        return dict(f['data'], id=sid) if f else None

    def subs(self, branch=None):
        out = [dict(f['data'], id=f['subject']) for f in self.current('sub')]
        return [s for s in out if branch is None or s.get('branch') == branch]

    def set_sub(self, sid, *, source='ctm', at=None, **changes):
        old = self.one('sub', sid) if sid else None
        sid = sid or self.new_id('sub')
        data = dict(old['data'] if old else {'branch': None, 'state': 'new', 'session_file': '', 'seen': 0, 'readonly': False})
        data.update(changes)
        self.add_fact('sub', sid, data, source=source, at=at, replaces=old['id'] if old else None)
        return sid
