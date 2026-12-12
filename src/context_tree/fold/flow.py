"""The main conversation (docs/fold-design.md, section 5): a user message is recorded, assigned, sent, answered or asked about,
and its rules pinned; a sub conversation's return is recorded and folded, relayed or continued; corrections are new facts.

Sub conversations are run by an object with
    send(sid, text, *, new, cwd, readonly) -> {'session_file': ..., 'cwd': ...} (both optional)
    stop(sid)
the pi runtime in use, a fake in offline tests. Their replies come back through on_return.
"""
import time

from . import judge as J
from . import views as V
from .memory import Memory

CONTINUE = 'Continue.'
MAX_CONTINUES = 3          # automatic continues in a row without the user; then the user is told
ACTIVE = ('new', 'working', 'waiting', 'idle', 'interrupted')


class Fold:
    def __init__(self, mem: Memory, subs, *, model='gemini-4-argon', clock=time.time):
        self.mem, self.subs, self.model, self.clock = mem, subs, model, clock
        self.current = None                          # the branch the conversation was last about

    # ---- a user message -------------------------------------------------------------------------------------------------
    def on_message(self, text, *, selection=None, at=None, pin_rules=True):
        m, at = self.mem, at or self.clock()
        eid = m.add_entry('user', text, at=at, selection=selection)
        bs = m.branches()
        focus = [x for x in [selection, self.current] if x in bs]
        payload = {'works': V.outline(m, focus, now=at), 'recent conversation': V.recent(m, before=eid),
                   'selected work': V.card(m, selection, now=at) if selection in bs else None, 'new message': text}
        out, _ = J.assign(payload, model=self.model)
        parts = [p for p in (out.get('parts') or []) if isinstance(p, dict)] or [{'text': 'all', 'to': 'ctm', 'do': 'answer'}]
        done = []
        for p in parts:
            whole = len(parts) == 1 or (p.get('text') or 'all') == 'all'
            words = text if whole else p['text']
            bid = self._target(p, at)
            m.assign(eid, bid, source='ctm', part=None if whole else words, at=at)
            do = p.get('do') or ('send' if bid else 'answer')
            if do == 'send' and bid:
                done.append(self._dispatch(bid, words, eid, fresh=bool(p.get('fresh')), at=at))
            elif do == 'look':
                about = [b for b in (p.get('about') or []) + [bid] if b in m.branches()]
                done.append(self._dispatch(about[0], words, eid, readonly=True, at=at) if about else self._say('Which work is this about?', at=at, ask=True))
            elif do in ('stop', 'pause') and bid:
                done.append(self._control(bid, do, at))
            elif do == 'ask':
                done.append(self._say(p.get('question') or 'Which work is this about?', at=at, branch=bid, ask=True))
            else:
                done.append(self._answer(words, [b for b in (p.get('about') or []) + ([bid] if bid else []) if b in m.branches()], at))
            if bid: self.current = bid
        m.commit()
        pinned = self.pin_rules(eid, at=at) if pin_rules else None
        m.commit()
        return {'entry': eid, 'parts': done, 'analysis': out.get('analysis'), 'pinned': pinned}

    def _target(self, p, at):
        m = self.mem
        to = p.get('to')
        if to in m.branches(): return to
        if to == 'new':
            n = p.get('new') or {}
            parent = n.get('parent') if n.get('parent') in m.branches() else None
            wd = n.get('working_dir') or ((m.branch(parent) or {}).get('working_dir') if parent else '') or ''
            return m.set_branch(None, source='ctm', at=at, title=n.get('title') or 'New work', purpose=n.get('purpose') or '',
                                parent=parent, working_dir=wd, status='open')
        return None

    def _say(self, text, *, at, branch=None, ask=False, **meta):
        e = self.mem.add_entry('ctm', text, at=at, branch=branch, ask=ask, **meta)
        if branch: self.mem.assign(e, branch, source='ctm', at=at)
        return {'say': text, 'entry': e, 'branch': branch, 'ask': ask}

    def _dispatch(self, bid, words, eid, *, fresh=False, readonly=False, at):
        m = self.mem
        b = m.branch(bid)
        live = [s for s in m.subs(bid) if s.get('state') in ACTIVE and not s.get('readonly')]
        reuse = live and not fresh and not readonly and b.get('status') not in ('done', 'reported done', 'abandoned')
        if reuse:
            sid = live[-1]['id']; text = V.sub_forward(m, sid, words); new = False
        else:
            if fresh:
                for s in live: m.set_sub(s['id'], at=at, state='ended', why='a new sub conversation took over')
            sid = m.set_sub(None, at=at, branch=bid, state='new', readonly=readonly)
            text = V.sub_input_new(m, bid, words, readonly=readonly); new = True
        did = m.add_entry('dispatch', text, at=at, sub=sid, branch=bid, user_entry=eid, words=words)
        m.assign(did, bid, source='ctm', at=at)
        rules_seen = max([r['fact'] for r in m.rules()] or [0])
        info = self.subs.send(sid, text, new=new, cwd=b.get('working_dir') or None, readonly=readonly) or {}
        m.set_sub(sid, at=at, state='working', seen=eid, rules_seen=rules_seen, continues=0,
                  **{k: info[k] for k in ('session_file',) if info.get(k)})
        if info.get('cwd') and not b.get('working_dir'):
            m.set_branch(bid, source='ctm', at=at, working_dir=info['cwd'])
        if not readonly and b.get('status') in ('open', 'waiting', 'reported done', 'paused'):
            m.set_branch(bid, source='ctm', at=at, status='working')
        how = 'a read-only look' if readonly else 'its sub conversation continues' if not new else 'a new sub conversation'
        return dict(self._say(f"→ {bid} \"{b.get('title', '')}\" ({how})", at=at, route=True), sub=sid, new=new, readonly=readonly)

    def _control(self, bid, do, at):
        for s in self.mem.subs(bid):
            if s.get('state') == 'working':
                self.subs.stop(s['id']); self.mem.set_sub(s['id'], at=at, state='idle')
        self.mem.set_branch(bid, source='user', at=at, status='paused' if do == 'pause' else 'stopped')
        return self._say(f"{'Paused' if do == 'pause' else 'Stopped'} {bid} \"{(self.mem.branch(bid) or {}).get('title', '')}\"", at=at, branch=bid)

    def _answer(self, question, about, at):
        m = self.mem
        payload = {'question': question, 'works': V.outline(m, about, now=at),
                   'histories': {b: V.unfolded(m, b) for b in about[:3]},
                   'rules in force': V.pinned(m, about[0] if about else None) or '(none)',
                   'recent conversation': V.recent(m)}
        out, _ = J.answer(payload, model=self.model)
        return self._say(out.get('answer') or '(no answer)', at=at, answer=True, found=bool(out.get('found')), about=about)

    # ---- pinned rules ---------------------------------------------------------------------------------------------------
    def pin_rules(self, eid, *, at=None):
        m, at = self.mem, at or self.clock()
        e = m.entry(eid)
        went = [{'part': a['data'].get('part') or 'all', 'went to': a['data'].get('branch') or 'CTM'} for a in m.assignments(eid)]
        branches = {a['data'].get('branch') for a in m.assignments(eid)} - {None}
        paths = set().union(*[set(m.path(b)) for b in branches]) if branches else set()
        in_force = [{'id': r['id'], 'type': r.get('type'), 'polarity': r.get('polarity'), 'scope': r.get('scope'),
                     'work': r.get('branch'), 'text': r.get('text')}
                    for r in m.rules() if r.get('scope') == 'global' or r.get('branch') in paths or str(r.get('scope', '')).startswith('object:')]
        payload = {'message': e['text'], 'parts': went, 'works': {b: V.path_text(m, b) for b in branches},
                   'rules in force': in_force, 'recent conversation': V.recent(m, before=eid)}
        out, _ = J.rules(payload, model=self.model)
        ids = {r['id'] for r in in_force}
        made = []
        for p in out.get('pins') or []:
            if not isinstance(p, dict) or not p.get('text'): continue
            scope = p.get('scope') or 'global'
            scope = 'branch' if scope == 'work' else scope
            work = p.get('work') if p.get('work') in m.branches() else (next(iter(branches)) if len(branches) == 1 else None)
            if scope == 'branch' and not work: scope = 'global'
            data = {'type': p.get('type') or 'constraint', 'polarity': p.get('polarity') or 'in force', 'text': p['text'],
                    'scope': scope, 'branch': work if scope == 'branch' else None, 'entries': [eid]}
            rid, _ = m.pin(data, source='ctm', at=at, replaces=[r for r in (p.get('replaces') or []) if r in ids])
            made.append(rid)
        return made

    # ---- a sub conversation returns ---------------------------------------------------------------------------------------
    def on_return(self, sid, reply, *, files=(), at=None):
        m, at = self.mem, at or self.clock()
        s = m.sub(sid) or {}
        bid = s.get('branch')
        rid = m.add_entry('return', reply, at=at, sub=sid, branch=bid, files=list(files))
        m.assign(rid, bid, source='sub', at=at)
        last = (m.entries(kinds=('dispatch',), newest=True, limit=50) or [])
        asked = next((d.get('words') for d in last if d.get('sub') == sid), '')
        payload = {'work': V.card(m, bid, now=at), 'rules in force': V.pinned(m, bid) or '(none)',
                   'what the user asked': asked, 'reply': reply, 'files changed': list(files)}
        out, _ = J.fold(payload, model=self.model)
        kind = out.get('kind') or 'progress'
        m.add_fact('fold', rid, {k: out.get(k) for k in ('done', 'changed', 'verified', 'open', 'failed', 'findings', 'kind')}, source='ctm', at=at)
        if kind == 'continue' and not s.get('readonly') and (s.get('continues') or 0) < MAX_CONTINUES:
            did = m.add_entry('dispatch', CONTINUE, at=at, sub=sid, branch=bid, words=CONTINUE, auto=True)
            m.assign(did, bid, source='ctm', at=at)
            self.subs.send(sid, CONTINUE, new=False, cwd=(m.branch(bid) or {}).get('working_dir') or None, readonly=False)
            m.set_sub(sid, at=at, state='working', continues=(s.get('continues') or 0) + 1)
            m.commit()
            return {'return': rid, 'continued': True, 'kind': kind}
        waiting = kind in ('question', 'decision', 'blocked')
        m.set_sub(sid, at=at, state='waiting' if waiting else 'idle', continues=0)
        if not s.get('readonly'):
            m.set_branch(bid, source='ctm', at=at, status='waiting' if waiting else 'reported done' if kind == 'completed' else 'open')
        say = self._say(out.get('relay') or out.get('done') or '(the sub conversation returned)', at=at, branch=bid, relay=True, fold_kind=kind, about_entry=rid)
        m.commit()
        return {'return': rid, 'continued': False, 'kind': kind, 'relay': say}

    # ---- corrections ------------------------------------------------------------------------------------------------------
    def move(self, entry, branch, *, part=None, resend=True, at=None):
        """The user says this message (or part) belongs to another work: the assignment is replaced; the wrong work's sub
        conversation is told; the right work receives the words."""
        m, at = self.mem, at or self.clock()
        old = next((a for a in m.assignments(entry) if (a['data'].get('part') or None) == part), None)
        m.assign(entry, branch, source='user', part=part, at=at, replaces=old['id'] if old else None)
        e = m.entry(entry)
        words = part or e['text']
        was = old['data'].get('branch') if old else None
        if was and was != branch:
            for s in m.subs(was):
                if s.get('state') in ('working', 'waiting', 'idle') and not s.get('readonly'):
                    self.subs.send(s['id'], f'(CTM) The message "{words[:200]}" was not meant for this work; disregard it.',
                                   new=False, cwd=(m.branch(was) or {}).get('working_dir') or None, readonly=False)
        out = {'moved': entry, 'from': was, 'to': branch}
        if resend and branch: out['sent'] = self._dispatch(branch, words, entry, at=at)
        m.commit()
        return out

    def undo(self, fact_id, *, at=None):
        f = self.mem.retract(fact_id, source='user', at=at or self.clock(), why='undone by the user')
        self.mem.commit()
        return f
