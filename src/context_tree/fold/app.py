"""The CTM-Fold application: the main conversation, sub conversations as pi sessions, and what the page shows and does.

Everything that reads or writes memory runs on one worker thread. Pinned rules are judged after the message was sent on.
Not losing work: memory is copied at every start and once a day; a sub conversation cut off by a stop of the application is
listed on restart with Continue and Leave; a message whose handling failed stays recorded and can be handled again; any sub
conversation can be released and continued in pi directly. Undo and Move change the index only, never the record.
"""
import json
import queue
import sqlite3
import threading
import time
from concurrent.futures import Future
from pathlib import Path

from context_tree.ctm2 import model as MD

from . import views as V
from .flow import Fold
from .memory import Memory
from .runtime import PiSubs

RESUME = ('Continue. (Your previous round was cut off before you finished: CTM stopped while you were working. '
          'First check what was already done - files, commands, state - then go on from there.)')
BACKUP_KEEP, BACKUP_EVERY = 14, 24 * 3600


def direct_command(cwd, session_file):
    fwd = lambda x: (x or '').replace(chr(92), '/')
    return f'cd "{fwd(cwd)}"; pi --session "{fwd(session_file)}"'


class FoldApp:
    def __init__(self, root, *, pi_command=None, models=None, subs=None):
        self.root = Path(root); self.root.mkdir(parents=True, exist_ok=True)
        (self.root / 'backups').mkdir(exist_ok=True)
        self.mem = Memory(str(self.root / 'fold.sqlite'))
        self.subscribers, self.jobs, self.closing, self.last_backup = [], queue.Queue(), False, 0.0
        self._events = open(self.root / 'events.jsonl', 'a', encoding='utf-8')   # timing, model use and corrections (report.py)
        self._backup('start')
        self.subs = subs or PiSubs(self.root, session_file=lambda sid: (self.mem.sub(sid) or {}).get('session_file'),
                                   on_return=lambda *a: self.later(lambda: self._returned(*a)),
                                   on_exit=lambda sid, code: self.later(lambda: self._exited(sid, code)), pi_command=pi_command)
        from context_tree.pilot.vectors import VectorCache
        self.vectors = VectorCache(self.root / 'vectors.sqlite')     # embeddings, cached on disk (rules close in meaning)
        self.flow = Fold(self.mem, self.subs, models=models, embed=self.vectors.embed)
        st = self.root / 'state.json'
        if st.exists(): self.flow.current = json.loads(st.read_text(encoding='utf-8')).get('current')
        self._recover()
        threading.Thread(target=self._work, daemon=True).start()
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

    def record(self, kind, **data):
        self._events.write(json.dumps({'t': time.time(), 'kind': kind, **data}, ensure_ascii=False) + '\n'); self._events.flush()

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
        """Sub conversations that were working when the application stopped: their processes ended with it."""
        for s in self.mem.subs():
            if s.get('state') == 'working':
                self.mem.set_sub(s['id'], state='interrupted')
                b = self.mem.branch(s.get('branch')) or {}
                self.mem.add_entry('note', f"The sub conversation of {s.get('branch')} \"{b.get('title', '')}\" was cut off before it finished "
                                           f"(CTM stopped while it was working).", note='interrupted', sub=s['id'], branch=s.get('branch'))
        self.mem.commit()

    def _returned(self, sid, reply, files, aborted, tools=()):
        s = self.mem.sub(sid) or {}
        if aborted:
            self.mem.set_sub(sid, state='idle')
            self.mem.add_entry('note', f"The sub conversation of {s.get('branch')} stopped.", note='stopped', sub=sid, branch=s.get('branch'))
            return
        u0, t0 = len(MD.USAGE), time.time()
        r = self.flow.on_return(sid, reply, files=files, tools=tools)
        self.record('return', sub=sid, branch=s.get('branch'), kind=r.get('kind'), continued=r.get('continued'), proxy=bool(r.get('proxy')),
                    chars=len(reply), seconds=round(time.time() - t0, 1), usage=self._usage(u0))
        self._save()

    def _exited(self, sid, code):
        s = self.mem.sub(sid) or {}
        if code and s.get('state') == 'working':
            self.mem.set_sub(sid, state='interrupted')
            self.mem.add_entry('note', f"The sub conversation of {s.get('branch')} ended unexpectedly ({code}); see logs/{sid}.log.",
                               note='interrupted', sub=sid, branch=s.get('branch'))

    # ---- the user's message -----------------------------------------------------------------------------------------------
    def message(self, text, selection=None):
        return self.call(lambda: self._message(text, selection))

    def _message(self, text, selection):
        u0, t0 = len(MD.USAGE), time.time()
        try:
            r = self.flow.on_message(text, selection=selection, pin_rules=False)
        except Exception as e:
            eid = self.mem.entries(kinds=('user',), newest=True, limit=1)[0]['id']
            self.mem.add_entry('note', f'CTM could not handle this message ({e}); nothing was sent.', note='failed', entry=eid)
            self.record('message', entry=eid, failed=True, error=repr(e), seconds=round(time.time() - t0, 1), usage=self._usage(u0))
            return {'entry': eid, 'failed': True}
        self.record('message', entry=r['entry'], selection=selection, seconds=round(time.time() - t0, 1), usage=self._usage(u0),
                    parts=[{k: p.get(k) for k in ('branch', 'sub', 'new', 'readonly', 'ask', 'answer', 'found')} for p in r['parts']])
        def rules():
            u1 = len(MD.USAGE)
            made = self.flow.pin_rules(r['entry'])
            self.record('rules', entry=r['entry'], pinned=made, usage=self._usage(u1))
        self.later(rules)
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
        if name == 'move':                           # this message (or part) belongs to another work
            return f.move(int(kw['entry']), kw.get('branch') or None, part=kw.get('part') or None, resend=kw.get('resend', True))
        if name == 'undo':
            return {'fact': f.undo(int(kw['fact']))}
        if name == 'restore':                        # undo an undo
            return {'fact': m.restore(int(kw['fact']), source='user')}
        if name == 'branch':                         # the user edits a work: title, purpose, parent, status, working directory
            ch = {k: kw[k] for k in ('title', 'purpose', 'parent', 'status', 'working_dir', 'kind') if k in kw}
            if 'parent' in ch and ch['parent'] and kw['id'] in m.path(ch['parent']): return {'error': 'that would make a cycle'}
            return {'id': m.set_branch(kw.get('id') or None, source='user', **ch)}
        if name == 'stop':
            return f._control(kw['branch'], 'stop', time.time())
        if name == 'retry':                          # handle a recorded message again
            eid = int(kw['entry'])
            if m.assignments(eid): return {'error': 'this message was handled'}
            r = f.handle(eid, pin_rules=False)
            self.later(lambda: f.pin_rules(eid))
            return {'entry': eid, 'parts': r['parts']}
        if name in ('resume', 'leave'):
            s = m.sub(kw['sub']) or {}
            if s.get('state') != 'interrupted': return {'error': 'this sub conversation is not interrupted'}
            if name == 'leave':
                m.set_sub(kw['sub'], state='idle'); return {'ok': True}
            b = m.branch(s.get('branch')) or {}
            info = self.subs.send(kw['sub'], RESUME, new=not s.get('session_file'), cwd=b.get('working_dir') or None, readonly=bool(s.get('readonly')))
            m.add_entry('dispatch', RESUME, sub=kw['sub'], branch=s.get('branch'), words=RESUME, auto=True)
            m.set_sub(kw['sub'], state='working', **({'session_file': info['session_file']} if info.get('session_file') else {}))
            return {'ok': True}
        if name == 'release':                        # continue a sub conversation in pi directly
            s = m.sub(kw['sub']) or {}
            if not s.get('session_file'): return {'error': 'no session file yet'}
            if not self.subs.release(kw['sub']): return {'error': 'it is working now; stop it or wait for the round to end'}
            m.set_sub(kw['sub'], state='released', why=kw.get('reason') or '')
            b = m.branch(s.get('branch')) or {}
            return {'command': direct_command(b.get('working_dir') or str(self.root / 'work' / kw['sub']), s['session_file'])}
        return {'error': f'unknown operation {name}'}

    # ---- what the page shows -------------------------------------------------------------------------------------------------
    def conversation(self, limit=400):
        es = self.mem.entries(kinds=('user', 'ctm', 'note'), newest=True, limit=limit)[::-1]
        bs = self.mem.branches()
        out = []
        for e in es:
            if e['kind'] == 'user':
                e['went'] = [{'fact': a['id'], 'part': a['data'].get('part'), 'branch': a['data'].get('branch'),
                              'title': (bs.get(a['data'].get('branch')) or {}).get('title')} for a in self.mem.assignments(e['id'])]
            if e['kind'] == 'note' and e.get('note') == 'interrupted':
                e['open'] = (self.mem.sub(e['sub']) or {}).get('state') == 'interrupted'
            if e['kind'] == 'note' and e.get('note') == 'failed':
                e['open'] = not self.mem.assignments(e['entry'])
            out.append(e)
        return out

    def tree(self):
        bs = self.mem.branches()
        working = set(self.subs.working()) if hasattr(self.subs, 'working') else set()
        return {'current': self.flow.current, 'branches': [
            dict(b, last=V.last_activity(self.mem, k), working=any(s['id'] in working for s in self.mem.subs(k)),
                 waiting=any(s.get('state') == 'waiting' for s in self.mem.subs(k)))
            for k, b in bs.items() if b.get('status') != 'merged']}

    def branch(self, bid):
        m = self.mem
        b = m.branch(bid)
        if not b: return {'error': 'no such work'}
        hist = []
        for e in m.branch_entries(bid):
            if e['kind'] == 'dispatch': continue
            hist.append({'id': e['id'], 'kind': e['kind'], 'at': e['at'], 'text': e['text'], 'parts': e.get('parts'),
                         'fold': m.fold(e['id']) if e['kind'] == 'return' else None})
        path = set(m.path(bid))
        rules = [r for r in m.rules() if r.get('scope') == 'global' or r.get('branch') in path or str(r.get('scope', '')).startswith('object:')]
        subs = []
        for s in m.subs(bid):
            subs.append(dict(s, command=direct_command(b.get('working_dir') or str(self.root / 'work' / s['id']), s['session_file']) if s.get('session_file') else None))
        changes = []                                 # the organization of this work: what CTM and the user changed, with undo
        for f in m.history('branch', bid):
            changes.append({'fact': f['id'], 'at': f['at'], 'source': f['source'], 'what': 'work ' + ('created' if not f['replaces'] else 'changed')
                            + ': ' + ', '.join(f"{k}={v}" for k, v in f['data'].items() if v), 'undo': f['replaces'] is not None})
        for f in m.db.execute("select id from facts where kind='rule' and data like ?", (f'%"branch": "{bid}"%',)).fetchall():
            x = m.fact(f[0])
            changes.append({'fact': x['id'], 'at': x['at'], 'source': x['source'], 'what': f"rule pinned: {x['data'].get('text')}"
                            + (f" (replaces {', '.join(x['data'].get('replaced') or [])})" if x['data'].get('replaced') else ''), 'undo': True})
        live = m._current_ids()
        for c in changes: c['current'] = c['fact'] in live
        return {'branch': b, 'kept': V.kept(m, bid), 'path': [{'id': x, 'title': (m.branch(x) or {}).get('title')} for x in reversed(m.path(bid))],
                'children': [{'id': c, 'title': (m.branch(c) or {}).get('title')} for c in m.children(bid)],
                'history': hist, 'rules': rules, 'subs': subs, 'changes': sorted(changes, key=lambda c: -c['at'])}

    RANK = {'full': 7, 'own reply': 7, 'words': 7, 'kept': 6, 'shortened': 5, 'folded': 4, 'nearby': 3, 'recent': 3, 'line': 2, 'counted': 1}

    def session(self, bid, before=None, limit=300):
        """A work's record as a session, with the fold structure: how each entry appears in the last input sent to the work's
        sub conversation (`last`), and what that sub conversation has seen in all its inputs and its own replies (`has`, the most
        complete form wins; pi's own compaction of the session is not visible here). The inputs' sections and sizes."""
        m = self.mem
        b = m.branch(bid)
        if not b: return {'error': 'no such work'}
        es = m.branch_entries(bid)
        sent = [e for e in es if e['kind'] == 'dispatch' and e.get('shown')]
        last = sent[-1] if sent else None
        last_lv = {k: v for k, v in ((last or {}).get('shown') or {}).items() if not k.startswith('_')}
        has = {}
        if last:
            mine = [d for d in sent if d.get('sub') == last.get('sub')]
            for d in mine:
                for k, v in (d.get('shown') or {}).items():
                    if not k.startswith('_') and self.RANK.get(v, 0) > self.RANK.get(has.get(k), 0): has[k] = v
            for e in es:
                if e['kind'] == 'return' and e.get('sub') == last.get('sub'): has[str(e['id'])] = 'own reply'
        kept_ids = {line.split(']')[0][3:] for line in V.kept(m, bid).split('\n') if line.startswith('- [#')}
        total = len(es)
        if before: es = [e for e in es if e['id'] < int(before)]
        more, es = len(es) > limit, es[-limit:]
        out = []
        for e in es:
            k = str(e['id'])
            x = {'id': e['id'], 'kind': e['kind'], 'at': e['at'], 'last': last_lv.get(k), 'has': has.get(k), 'kept': k in kept_ids}
            if e['kind'] == 'dispatch':
                sh = e.get('shown') or {}
                x.update(sub=e.get('sub'), new=e.get('new'), readonly=e.get('readonly'), auto=bool(e.get('auto') or e.get('proxy')),
                         words=(e.get('words') or '')[:300], chars=len(e['text']), sections=sh.get('_sections'), rules=sh.get('_rules'))
            else:
                x.update(text=e['text'], parts=e.get('parts'), fold=m.fold(e['id']) if e['kind'] == 'return' else None,
                         relay=e.get('relay'), route=e.get('route'))
            out.append(x)
        info = None
        if last:
            sh = last.get('shown') or {}
            first = next((d for d in sent if d.get('sub') == last.get('sub') and d.get('new')), None)
            levels = {}
            for v_ in last_lv.values(): levels[v_] = levels.get(v_, 0) + 1
            hv = {}
            for v_ in has.values(): hv[v_] = hv.get(v_, 0) + 1
            info = {'entry': last['id'], 'at': last['at'], 'sub': last.get('sub'), 'new': last.get('new'), 'chars': len(last['text']),
                    'sections': sh.get('_sections'), 'rules': sh.get('_rules') or ((first or {}).get('shown') or {}).get('_rules'),
                    'levels': levels, 'has_levels': hv, 'inputs': len([d for d in sent if d.get('sub') == last.get('sub')]),
                    'first': {'entry': first['id'], 'at': first['at'], 'chars': len(first['text']), 'sections': (first.get('shown') or {}).get('_sections')} if first and first is not last else None,
                    'sub_state': (m.sub(last.get('sub')) or {}).get('state')}
        return {'branch': {'id': bid, 'title': b.get('title')}, 'entries': out, 'more': more, 'total': total, 'sent': info}

    def entry_text(self, eid):
        e = self.mem.entry(int(eid))
        return {'id': e['id'], 'kind': e['kind'], 'text': e['text']} if e else {'error': 'no such entry'}

    def status(self):
        return {'working': self.subs.working() if hasattr(self.subs, 'working') else []}

    def shutdown(self):
        self.closing = True
        try: self.subs.close()
        except Exception: pass
        try: self.call(lambda: self.mem.commit(), timeout=30)
        except Exception: pass
        try: self._events.close()
        except Exception: pass
