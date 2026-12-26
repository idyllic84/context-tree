"""The CTM-Fold application: the main conversation, executors as pi sessions, and what the page shows and does.

Everything that reads or writes memory runs on one worker thread. Holds are judged after the message was sent on. Folding and
grouping run on a folder thread: it prepares on the worker, makes the model call itself, and applies on the worker, so the user's
messages are handled between its steps. Not losing work: memory is copied at every start and once a day; an executor cut off by a
stop of the application is listed on restart with Continue and Leave; a message whose handling failed stays recorded and can be
handled again; any executor can be released and continued in pi directly. Undo, Move, Merge and Ungroup change the index only.
"""
import json
import queue
import sqlite3
import threading
import time
from concurrent.futures import Future
from pathlib import Path

from context_tree.ctm2 import model as MD

from . import judge as J
from . import knowledge as K
from . import recall as R
from . import views as V
from .flow import Fold
from .memory import Memory
from .runtime import PiSubs

RESUME = ('Continue. (Your previous round was cut off before you finished: CTM stopped while you were working. '
          'First check what was already done - files, commands, state - then go on from there.)')
BACKUP_KEEP, BACKUP_EVERY = 14, 24 * 3600
RANK = {'words': 9, 'full': 8, 'own reply': 8, 'hold': 8, 'focus': 7, 'unfolded': 7, 'knowledge': 7, 'short': 5, 'folded': 5,
        'recent': 4, 'path': 3, 'line': 2, 'counted': 1}


def direct_command(cwd, session_file):
    fwd = lambda x: (x or '').replace(chr(92), '/')
    return f'cd "{fwd(cwd)}"; pi --session "{fwd(session_file)}"'


class FoldApp:
    def __init__(self, root, *, pi_command=None, models=None, subs=None, embed=True, auto_dream=True):
        self.root = Path(root); self.root.mkdir(parents=True, exist_ok=True)
        (self.root / 'backups').mkdir(exist_ok=True)
        self.mem = Memory(str(self.root / 'fold.sqlite'))
        self.subscribers, self.jobs, self.closing, self.last_backup = [], queue.Queue(), False, 0.0
        self.folds, self.fold_pending = queue.Queue(), set()
        self.dream_q, self.dreaming, self.auto_dream = queue.Queue(), False, auto_dream
        self.dream_model = (models or {}).get('dream') or K.DREAM_MODEL
        self._events = open(self.root / 'events.jsonl', 'a', encoding='utf-8')   # timing, model use and corrections (report.py)
        self._backup('start')
        self.subs = subs or PiSubs(self.root, session_file=lambda sid: (self.mem.sub(sid) or {}).get('session_file'),
                                   on_return=lambda *a: self.later(lambda: self._returned(*a)),
                                   on_exit=lambda sid, code: self.later(lambda: self._exited(sid, code)), pi_command=pi_command)
        vec = None
        if embed:
            from .vectors import Vectors
            vec = Vectors(self.root / 'vectors.sqlite').embed           # embeddings, cached on disk (recall by meaning)
        self.flow = Fold(self.mem, self.subs, models=models, embed=vec)
        st = self.root / 'state.json'
        if st.exists(): self.flow.current = json.loads(st.read_text(encoding='utf-8')).get('current')
        self._recover()
        if self.mem.pages(): K.sync_files(self.mem, self.root)          # keep <root>/knowledge/ mirror in sync
        threading.Thread(target=self._work, daemon=True).start()
        threading.Thread(target=self._folder, daemon=True).start()
        threading.Thread(target=self._dreamer, daemon=True).start()
        threading.Thread(target=self._timer, daemon=True).start()

    # ---- the worker -------------------------------------------------------------------------------------------------------
    def _work(self):
        while True:
            fn, fut = self.jobs.get()
            try:
                r = fn(); self.mem.commit()
                if fut: fut.set_result(r)
            except Exception as e:
                try: self.mem.commit()
                except Exception: pass
                self.publish({'type': 'error', 'text': f'internal error: {e}'})
                if fut: fut.set_exception(e)
            self.publish({'type': 'changed'})

    def call(self, fn, timeout=600):
        fut = Future(); self.jobs.put((fn, fut)); return fut.result(timeout)

    def later(self, fn):
        self.jobs.put((fn, None))

    def record(self, what, **data):
        assert 'kind' not in data, 'the event kind is the first argument'
        self._events.write(json.dumps({'t': time.time(), 'kind': what, **data}, ensure_ascii=False) + '\n'); self._events.flush()

    @staticmethod
    def _usage(u0):
        return [{'role': x['role'], 'model': x.get('model'), 'in': (x['usage'] or {}).get('prompt_tokens'),
                 'out': (x['usage'] or {}).get('completion_tokens'), 's': x.get('seconds')} for x in MD.USAGE[u0:]]

    def publish(self, ev):
        for q in list(self.subscribers):
            try: q.put_nowait(ev)
            except queue.Full: pass

    def _save(self):
        (self.root / 'state.json').write_text(json.dumps({'current': self.flow.current}), encoding='utf-8')

    # ---- folding in the background ------------------------------------------------------------------------------------------
    def schedule_fold(self, nid):
        if nid and nid not in self.fold_pending:
            self.fold_pending.add(nid); self.folds.put(nid)

    def _folder(self):
        f = self.flow
        while not self.closing:
            nid = self.folds.get()
            if nid is None: break
            u0, t0, groups = len(MD.USAGE), time.time(), []
            try:
                for _ in range(500):
                    p = self.call(lambda: f.group_payload(nid))
                    if not p: break
                    out, _ = J.group(p, model=f.models['group'])
                    made = self.call(lambda: f.apply_group(nid, p, out))
                    if not made: break
                    groups += made
                p = self.call(lambda: f.fold_payload(nid))
                parent = None
                if p:
                    out, _ = J.fold_node(f._call_payload(p), model=f.models['fold_node'])
                    parent = self.call(lambda: f.apply_fold(nid, p, out))
                self.record('fold', node=nid, groups=groups, parent=parent, seconds=round(time.time() - t0, 1), usage=self._usage(u0))
                if parent: self.schedule_fold(parent)
                if self.auto_dream: self.schedule_dream(force=False)
            except Exception as e:
                self.record('fold', node=nid, failed=repr(e), seconds=round(time.time() - t0, 1), usage=self._usage(u0))
            finally:
                self.fold_pending.discard(nid)
                self.publish({'type': 'changed'})

    # ---- offline knowledge consolidation ("dreaming") in the background ------------------------------------------------------
    def schedule_dream(self, *, force=False):
        if self.dreaming or self.closing: return False
        if not force:
            n = self.call(lambda: len(K.unconsolidated(self.mem)))
            if n < K.DREAM_AFTER or n > K.DREAM_BATCH: return False  # large initial backlogs are consolidated on demand / CLI
        self.dreaming = True
        self.dream_q.put(True)
        self.publish({'type': 'changed'})
        return True

    def _dreamer(self):
        while not self.closing:
            go = self.dream_q.get()
            if go is None: break
            u0, t0 = len(MD.USAGE), time.time()
            try:
                todo = self.call(lambda: K.unconsolidated(self.mem))
                chunk = todo[:K.DREAM_BATCH]
                res = K.run_pass(self.mem, chunk, root=self.root, model=self.dream_model, call=self.call)
                self.record('dream', works=res['works'], pages=res['pages'], patched=res['patched'],
                            lint_issues=res['lint_issues'], errors=res['errors'],
                            seconds=round(time.time() - t0, 1), usage=self._usage(u0))
            except Exception as e:
                self.record('dream', failed=repr(e), seconds=round(time.time() - t0, 1), usage=self._usage(u0))
            finally:
                self.dreaming = False
                self.publish({'type': 'changed'})

    def _fold_what_was_read(self, eid):
        """Nodes shown folded in the inputs a message caused, whose fold is missing or stale, are folded now (a fold is worth
        making once it is read)."""
        for d in self.mem.entries(kinds=('dispatch',), after=eid):
            if d.get('user_entry') != eid: continue
            for k, v in (d.get('shown') or {}).items():
                if k.startswith('N') and v in ('folded', 'path', 'focus') and self.mem.node(k) and self.flow.stale(k): self.schedule_fold(k)

    # ---- not losing work ------------------------------------------------------------------------------------------------
    def _backup(self, why):
        d = self.root / 'backups'
        con = sqlite3.connect(str(d / f"fold-{time.strftime('%Y%m%d-%H%M%S')}-{why}.sqlite"))
        try: self.mem.db.backup(con)
        finally: con.close()
        for old in sorted(d.glob('fold-*.sqlite'))[:-BACKUP_KEEP]:
            try: old.unlink()
            except OSError: pass
        self.last_backup = time.time()

    def _timer(self):
        while not self.closing:
            time.sleep(60)
            if not self.closing and time.time() - self.last_backup >= BACKUP_EVERY:
                self.last_backup = time.time(); self.later(lambda: self._backup('daily'))

    def _recover(self):
        """Executors that were working when the application stopped: their processes ended with it."""
        for s in self.mem.subs():
            if s.get('state') == 'working':
                self.mem.set_sub(s['id'], state='interrupted')
                n = self.mem.node(s.get('node')) or {}
                self.mem.add_entry('note', f"The sub conversation of {s.get('node')} \"{n.get('title', '')}\" was cut off before it finished "
                                           f"(CTM stopped while it was working).", note='interrupted', sub=s['id'], node=s.get('node'))
        self.mem.commit()

    def _returned(self, sid, reply, files, aborted, tools=()):
        s = self.mem.sub(sid) or {}
        if aborted:
            self.mem.set_sub(sid, state='idle')
            self.mem.add_entry('note', f"The sub conversation of {s.get('node')} stopped.", note='stopped', sub=sid, node=s.get('node'))
            return
        u0, t0 = len(MD.USAGE), time.time()
        r = self.flow.on_return(sid, reply, files=files, tools=tools)
        self.record('return', sub=sid, node=r.get('node'), reply_kind=r.get('kind'), continued=r.get('continued'), proxy=bool(r.get('proxy')),
                    chars=len(reply), seconds=round(time.time() - t0, 1), usage=self._usage(u0))
        if not r.get('continued'): self.schedule_fold(r.get('node'))
        self._save()

    def _exited(self, sid, code):
        s = self.mem.sub(sid) or {}
        if code and s.get('state') == 'working':
            self.mem.set_sub(sid, state='interrupted')
            self.mem.add_entry('note', f"The sub conversation of {s.get('node')} ended unexpectedly ({code}); see logs/{sid}.log.",
                               note='interrupted', sub=sid, node=s.get('node'))

    # ---- the user's message -----------------------------------------------------------------------------------------------
    def message(self, text, selection=None):
        return self.call(lambda: self._message(text, selection))

    def _message(self, text, selection):
        u0, t0 = len(MD.USAGE), time.time()
        try:
            r = self.flow.on_message(text, selection=selection, holds=False)
        except Exception as e:
            eid = self.mem.entries(kinds=('user',), newest=True, limit=1)[0]['id']
            self.mem.add_entry('note', f'CTM could not handle this message ({e}); nothing was sent.', note='failed', entry=eid)
            self.record('message', entry=eid, failed=True, error=repr(e), seconds=round(time.time() - t0, 1), usage=self._usage(u0))
            return {'entry': eid, 'failed': True}
        self.record('message', entry=r['entry'], selection=selection, seconds=round(time.time() - t0, 1), usage=self._usage(u0),
                    parts=[{k: p.get(k) for k in ('node', 'sub', 'new', 'readonly', 'ask', 'answer', 'found', 'proposal')} for p in r['parts']])
        if r.get('holds'):
            def holds():
                u1 = len(MD.USAGE)
                made = self.flow.pin_holds(r['entry'])
                self.record('holds', entry=r['entry'], made=made, usage=self._usage(u1))
            self.later(holds)
        self._fold_what_was_read(r['entry'])
        self._save()
        return {'entry': r['entry'], 'parts': r['parts']}

    # ---- operations from the page ------------------------------------------------------------------------------------------
    def op(self, name, **kw):
        return self.call(lambda: self._op(name, **kw))

    def _op(self, name, **kw):
        out = self._op1(name, **kw)
        self.record('op', op=name, args={k: v for k, v in kw.items() if k != 'title'}, ok=not (isinstance(out, dict) and out.get('error')))
        return out

    def _op1(self, name, **kw):
        m, f = self.mem, self.flow
        if name == 'move':                           # this message (or part) belongs to another node
            return f.move(int(kw['entry']), kw.get('node') or None, part=kw.get('part') or None, resend=kw.get('resend', True))
        if name == 'move_node':
            return f.move_node(kw['id'], kw.get('parent') or None)
        if name == 'merge':
            return f.merge(kw['keep'], kw['gone'])
        if name == 'ungroup':
            return f.ungroup(kw['id'])
        if name == 'undo':
            out = {'undone': f.undo(int(kw['fact']))}
            if m.pages(include_archived=True): K.sync_files(m, self.root)
            return out
        if name == 'restore':                        # undo an undo
            out = {'fact': m.restore(int(kw['fact']), source='user')}
            if m.pages(include_archived=True): K.sync_files(m, self.root)
            return out
        if name == 'dream':                          # manually trigger one offline consolidation batch
            if self.dreaming: return {'queued': False, 'reason': 'already consolidating'}
            if not K.unconsolidated(m): return {'queued': False, 'reason': 'nothing new to consolidate'}
            self.dreaming = True
            self.dream_q.put(True)
            return {'queued': True}
        if name == 'archive_page':
            slug = kw.get('slug') or ''
            if not m.page(slug): return {'error': 'no such page'}
            fid = m.set_page(slug, {'status': 'archived'}, source='user')
            K.sync_files(m, self.root)
            return {'archived': slug, 'fact': fid}
        if name == 'node':                           # the user edits a node: title, purpose, status, working directory; or a new one
            ch = {k: kw[k] for k in ('title', 'purpose', 'status', 'working_dir') if k in kw}
            if not kw.get('id'): ch['parent'] = kw.get('parent') or None
            nid = m.set_node(kw.get('id') or None, source='user', **ch)
            m.use(nid, 'edited by the user')
            return {'id': nid}
        if name == 'open':                           # the user opened a node on the page: a use
            if m.node(kw.get('id')): m.use(kw['id'], 'opened by the user')
            return {'ok': True}
        if name == 'stop':
            return f._control(kw['node'], 'stop', time.time())
        if name == 'retry':                          # handle a recorded message again
            eid = int(kw['entry'])
            if m.places(eid): return {'error': 'this message was handled'}
            r = f.handle(eid, holds=False)
            if r.get('holds'): self.later(lambda: f.pin_holds(eid))
            return {'entry': eid, 'parts': r['parts']}
        if name in ('resume', 'leave'):
            s = m.sub(kw['sub']) or {}
            if s.get('state') != 'interrupted': return {'error': 'this sub conversation is not interrupted'}
            if name == 'leave':
                m.set_sub(kw['sub'], state='idle'); return {'ok': True}
            info = self.subs.send(kw['sub'], RESUME, new=not s.get('session_file'), cwd=f.working_dir(s.get('node')) or None, readonly=bool(s.get('readonly')))
            did = m.add_entry('dispatch', RESUME, sub=kw['sub'], node=s.get('last_node') or s.get('node'), words=RESUME, auto=True)
            m.place(did, s.get('last_node') or s.get('node'), source='ctm')
            m.set_sub(kw['sub'], state='working', **({'session_file': info['session_file']} if info.get('session_file') else {}))
            return {'ok': True}
        if name == 'release':                        # continue an executor in pi directly
            s = m.sub(kw['sub']) or {}
            if not s.get('session_file'): return {'error': 'no session file yet'}
            if not self.subs.release(kw['sub']): return {'error': 'it is working now; stop it or wait for the round to end'}
            m.set_sub(kw['sub'], state='released', why=kw.get('reason') or '')
            return {'command': direct_command(f.working_dir(s.get('node')) or str(self.root / 'work' / kw['sub']), s['session_file'])}
        return {'error': f'unknown operation {name}'}

    # ---- what the page shows -------------------------------------------------------------------------------------------------
    def conversation(self, limit=400):
        es = self.mem.entries(kinds=('user', 'ctm', 'note'), newest=True, limit=limit)[::-1]
        out = []
        for e in es:
            if e['kind'] == 'user':
                e['went'] = [{'fact': p['id'], 'part': p['data'].get('part'), 'node': p['data'].get('node'),
                              'title': (self.mem.node(p['data'].get('node')) or {}).get('title')} for p in self.mem.places(e['id'])]
            if e['kind'] == 'note' and e.get('note') == 'interrupted':
                e['open'] = (self.mem.sub(e['sub']) or {}).get('state') == 'interrupted'
            if e['kind'] == 'note' and e.get('note') == 'failed':
                e['open'] = not self.mem.places(e['entry'])
            out.append(e)
        return out

    def tree(self):
        m = self.mem
        base = R.base_levels(m)
        working = set(self.subs.working()) if hasattr(self.subs, 'working') else set()
        out = []
        parts = R.visible_counts(m)
        for k, n in m.nodes().items():
            if n.get('status') == 'merged': continue
            f = m.fold(k) or {}
            out.append({'id': k, 'parent': n.get('parent'), 'title': n.get('title'), 'status': n.get('status'),
                        'heat': round(base.get(k, -10), 2), 'last': m.last_entry_at(k), 'parts': parts.get(k, 0),
                        'folded': bool(f), 'state': f.get('state'), 'folding': k in self.fold_pending,
                        'working': any(s['id'] in working for s in m.subs(k)), 'waiting': any(s.get('state') == 'waiting' for s in m.subs(k))})
        return {'current': self.flow.current, 'nodes': out}

    def node(self, nid):
        m = self.mem
        n = m.node(nid)
        if not n: return {'error': 'no such node'}
        f = m.fold(nid)
        subs = [dict(s, command=direct_command(self.flow.working_dir(nid) or str(self.root / 'work' / s['id']), s['session_file']) if s.get('session_file') else None)
                for s in m.subs(nid)]
        changes = []                                 # how this node was organized: what CTM and the user changed, with undo
        for x in m.history('node', nid):
            changes.append({'fact': x['id'], 'at': x['at'], 'source': x['source'], 'batch': x['data'].get('batch'),
                            'what': ('created' if not x['replaces'] else 'changed') + ': ' + ', '.join(f"{k}={v}" for k, v in x['data'].items() if v and k != 'batch')})
        for h in m.holds():
            if h.get('node') == nid:
                changes.append({'fact': h['fact'], 'at': h['at'], 'source': h['source'], 'what': f"holds: {h.get('text')}"
                                + (f" (replaces {', '.join(h.get('replaced') or [])})" if h.get('replaced') else '')})
        live = m._current_ids()
        for c in changes: c['current'] = c['fact'] in live
        stale = self.flow.stale(nid)
        return {'node': n, 'fold': f, 'stale': stale, 'folding': nid in self.fold_pending,
                'path': [{'id': x, 'title': (m.node(x) or {}).get('title')} for x in reversed(m.path(nid))],
                'holds': V.holds_for(m, nid), 'subs': subs, 'changes': sorted(changes, key=lambda c: -c['at'])}

    def _inputs(self, nid):
        """The inputs sent for work in this node or under it, oldest first."""
        ds = [d for x in self.mem.subtree(nid) for d in self.mem.node_entries(x, kinds=('dispatch',)) if d.get('shown')]
        return sorted(ds, key=lambda d: d['id'])

    def session(self, nid):
        """How the memory was cut for the last input of work in this node: its sections and sizes, how its holds were chosen,
        the levels, and what that executor has in all its inputs (`has`: the most complete form of each node or entry)."""
        m = self.mem
        n = m.node(nid)
        if not n: return {'error': 'no such node'}
        sent = self._inputs(nid)
        last = sent[-1] if sent else None
        if not last: return {'node': {'id': nid, 'title': n.get('title')}, 'sent': None}
        mine = [d for d in sent if d.get('sub') == last.get('sub')]
        has = {}
        for d in mine:
            for k, v in (d.get('shown') or {}).items():
                if not k.startswith('_') and RANK.get(v, 0) > RANK.get(has.get(k), 0): has[k] = v
        for x in m.subtree(nid):
            for e in m.node_entries(x, kinds=('return',)):
                if e.get('sub') == last.get('sub'): has[f"#{e['id']}"] = 'own reply'
        lv = {k: v for k, v in (last.get('shown') or {}).items() if not k.startswith('_')}
        count = lambda d: {v: sum(1 for x in d.values() if x == v) for v in set(d.values())}
        first = next((d for d in mine if d.get('new')), None)
        here = set(m.subtree(nid))
        elsewhere = []
        for k, v in has.items():                     # what the executor got from outside this node
            if k.startswith('N') and k not in here and m.node(k):
                elsewhere.append({'id': k, 'title': m.node(k).get('title'), 'has': v, 'last': lv.get(k)})
            elif k.startswith('#'):
                ps = m.places(int(k[1:]))
                if ps and not any(p['data'].get('node') in here for p in ps):
                    e = m.entry(int(k[1:]))
                    elsewhere.append({'id': k, 'title': R.entry_line(m, e, 80) if e else k, 'has': v, 'last': lv.get(k)})
            elif k.startswith('H'):
                h = m.one('hold', k)
                if h: elsewhere.append({'id': k, 'title': h['data'].get('text'), 'has': v, 'last': lv.get(k), 'hold': True})
            elif k.startswith('K:'):
                p = m.page(k[2:])
                if p: elsewhere.append({'id': k, 'slug': k[2:], 'title': p.get('title') or k[2:], 'has': v, 'last': lv.get(k), 'knowledge': True})
        return {'node': {'id': nid, 'title': n.get('title')},
                'sent': {'entry': last['id'], 'at': last['at'], 'sub': last.get('sub'), 'new': last.get('new'), 'chars': len(last['text']),
                         'sections': (last.get('shown') or {}).get('_sections'), 'holds': (last.get('shown') or {}).get('_holds')
                         or ((first or {}).get('shown') or {}).get('_holds'),
                         'levels': count(lv), 'has_levels': count(has), 'inputs': len(mine), 'sub_state': (m.sub(last.get('sub')) or {}).get('state'),
                         'first': {'entry': first['id'], 'chars': len(first['text'])} if first and first is not last else None},
                'last': lv, 'has': has, 'elsewhere': elsewhere}

    def children(self, nid):
        """A node's visible children for the page (lazily, one level at a time)."""
        m = self.mem
        out = []
        for c in R.visible_children(m, nid):
            if c['type'] == 'node':
                k = c['id']; f = m.fold(k) or {}
                out.append({'type': 'node', 'id': k, 'title': (m.node(k) or {}).get('title'), 'identity': f.get('identity') or (m.node(k) or {}).get('purpose'),
                            'holds_now': f.get('holds_now'), 'open': f.get('open'), 'parts': len(R.visible_children(m, k)), 'at': c['at']})
            else:
                e = c['entry']
                out.append({'type': 'entry', 'id': f"#{e['id']}", 'kind': e['kind'], 'at': e['at'], 'text': R.NL.join(e.get('parts') or []) or e['text'],
                            'short': (m.fold(e['id']) or {}).get('done') if e['kind'] == 'return' else None})
        return {'node': nid, 'children': out}

    def knowledge(self):
        m = self.mem
        pages = []
        for slug, p in sorted(m.pages().items(), key=lambda kv: -(kv[1].get('at') or 0)):
            pages.append({'slug': slug, 'title': p.get('title') or slug, 'when_to_read': p.get('when_to_read') or '',
                          'summary': p.get('summary') or '', 'sources': len(p.get('sources') or []),
                          'chars': len(p.get('markdown') or ''), 'at': p.get('at')})
        return {'dreaming': self.dreaming, 'unconsolidated': len(K.unconsolidated(m)), 'pages': pages}

    def knowledge_page(self, slug):
        m = self.mem
        p = m.page(slug)
        if not p: return {'error': 'no such knowledge page'}
        sources = [{'id': x, 'title': (m.node(x) or {}).get('title') or x} for x in p.get('sources') or [] if m.node(x)]
        live = m._current_ids()
        hist = []
        for f in reversed(m.history('page', slug)):
            d = f['data']
            hist.append({'fact': f['id'], 'at': f['at'], 'source': f['source'], 'batch': d.get('batch'),
                         'current': f['id'] in live, 'status': d.get('status', 'active'),
                         'chars': len(d.get('markdown') or ''), 'changes': d.get('changes') or []})
        return {'page': p, 'sources': sources, 'history': hist}

    def entry_text(self, eid):
        e = self.mem.entry(int(str(eid).lstrip('#')))
        return {'id': e['id'], 'kind': e['kind'], 'text': e['text']} if e else {'error': 'no such entry'}

    def status(self):
        return {'working': self.subs.working() if hasattr(self.subs, 'working') else [],
                'folding': sorted(self.fold_pending), 'dreaming': self.dreaming}

    def shutdown(self):
        self.closing = True
        self.folds.put(None)
        self.dream_q.put(None)
        try: self.subs.close()
        except Exception: pass
        try: self.call(lambda: self.mem.commit(), timeout=30)
        except Exception: pass
        try: self._events.close()
        except Exception: pass
