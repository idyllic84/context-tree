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

NL = '\n'
CONTINUE = 'Continue.'
PROXY_HEAD = "(CTM's answer, from what the user said before) "
MAX_CONTINUES = 3          # automatic continues in a row without the user; then the user is told
ACTIVE = ('new', 'working', 'waiting', 'idle', 'interrupted')
RULES_SHOWN = 30          # rules in force shown to the rules judgment: the ones closest in meaning to the message when there are more
MODELS = {'assign': 'gemini-4-argon', 'fold': 'gemini-4-argon', 'rules': 'gemini-3.8-flash', 'answer': 'gemini-3.8-flash'}   # as measured for ctm2's delivery, progress, memory and query roles


class Fold:
    def __init__(self, mem: Memory, subs, *, model=None, models=None, clock=time.time, assign_prompt=None, embed=None):
        """assign_prompt: a candidate assign prompt under evaluation (None: the current one). embed(texts) -> vectors: used to
        show the rules judgment the rules in force closest in meaning to the message when there are many."""
        self.mem, self.subs, self.clock, self.assign_prompt, self.embed = mem, subs, clock, assign_prompt, embed
        self.models = dict(MODELS, **({r: model for r in MODELS} if model else {}), **(models or {}))
        self.current = None                          # the branch the conversation was last about

    # ---- a user message -------------------------------------------------------------------------------------------------
    def on_message(self, text, *, selection=None, at=None, pin_rules=True):
        """Record the message, then handle it. If handling fails the message stays recorded and can be handled again."""
        at = at or self.clock()
        eid = self.mem.add_entry('user', text, at=at, selection=selection)
        self.mem.commit()
        return self.handle(eid, at=at, pin_rules=pin_rules)

    def handle(self, eid, *, at=None, pin_rules=True):
        m, at = self.mem, at or self.clock()
        e = m.entry(eid); text, selection = e['text'], e.get('selection')
        bs = m.branches()
        focus = [x for x in [selection, self.current] if x in bs]
        payload = {'works': V.outline(m, focus, now=at), 'recent conversation': V.recent(m, before=eid),
                   'waiting for the user to answer': V.waiting(m),
                   'selected work': V.card(m, selection, now=at) if selection in bs else None, 'new message': text}
        out, _ = J.assign(payload, model=self.models['assign'], prompt=self.assign_prompt)
        parts = [p for p in (out.get('parts') or []) if isinstance(p, dict)] or [{'text': 'all', 'to': 'ctm', 'do': 'answer'}]
        done = []
        for p in parts:
            whole = len(parts) == 1 or (p.get('text') or 'all') == 'all'
            words = text if whole else p['text']
            bid = self._target(p, at)
            do = p.get('do') or ('send' if bid else 'answer')
            about = [b for b in (p.get('about') or []) if b in m.branches()]
            if bid is None and do in ('answer', 'look') and about:
                bid = about[0]                       # a question about a work is part of that work's history (ctm2: side questions)
            m.assign(eid, bid, source='ctm', part=None if whole else words, at=at)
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
            uses = [b for b in (n.get('builds_on') or []) if b in m.branches()]    # works whose results it starts from
            wd = wd or next(((m.branch(u) or {}).get('working_dir') for u in uses if (m.branch(u) or {}).get('working_dir')), '')
            return m.set_branch(None, source='ctm', at=at, title=n.get('title') or 'New work', purpose=n.get('purpose') or '',
                                parent=parent, working_dir=wd, status='open', builds_on=uses)
        return None

    def _say(self, text, *, at, branch=None, ask=False, **meta):
        e = self.mem.add_entry('ctm', text, at=at, branch=branch, ask=ask, **meta)
        if branch: self.mem.assign(e, branch, source='ctm', at=at)
        return dict(meta, say=text, entry=e, branch=branch, ask=ask)

    def _dispatch(self, bid, words, eid, *, fresh=False, readonly=False, at):
        m = self.mem
        b = m.branch(bid)
        live = [s for s in m.subs(bid) if s.get('state') in ACTIVE and not s.get('readonly')]
        reuse = live and not fresh and not readonly and b.get('status') not in ('done', 'abandoned')   # closed by the user
        shown = {str(eid): 'words'}                 # how each entry appears in this input (the page shows the last one sent)
        if reuse:
            sid = live[-1]['id']; text = V.sub_forward(m, sid, words, embed=self.embed, shown=shown); new = False
        else:
            if fresh:
                for s in live: m.set_sub(s['id'], at=at, state='ended', why='a new sub conversation took over')
            sid = m.set_sub(None, at=at, branch=bid, state='new', readonly=readonly)
            text = V.sub_input_new(m, bid, words, readonly=readonly, embed=self.embed, shown=shown); new = True
        did = m.add_entry('dispatch', text, at=at, sub=sid, branch=bid, user_entry=eid, words=words, new=new, readonly=readonly, shown=shown)
        m.assign(did, bid, source='ctm', at=at)
        rules_seen = m.db.execute('select max(id) from facts').fetchone()[0] or 0
        info = self.subs.send(sid, text, new=new, cwd=b.get('working_dir') or None, readonly=readonly) or {}
        m.set_sub(sid, at=at, state='working', seen=eid, rules_seen=rules_seen, continues=0, notices=[],
                  **{k: info[k] for k in ('session_file',) if info.get(k)})
        if info.get('cwd') and not b.get('working_dir'):
            m.set_branch(bid, source='ctm', at=at, working_dir=info['cwd'])
        if not readonly and b.get('status') in ('open', 'waiting', 'reported done', 'paused'):
            m.set_branch(bid, source='ctm', at=at, status='working')
        how = 'a read-only look' if readonly else 'its sub conversation continues' if not new else 'a new sub conversation'
        return dict(self._say(f"→ {bid} \"{b.get('title', '')}\" ({how})", at=at, route=True), branch=bid, sub=sid, new=new, readonly=readonly)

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
        out, _ = J.answer(payload, model=self.models['answer'])
        said = self._say(out.get('answer') or '(no answer)', at=at, branch=about[0] if about else None, answer=True, found=bool(out.get('found')), about=about)
        if not out.get('found') and about:          # not in the record: a read-only look at the project (ctm2 queries)
            e = m.entries(kinds=('user',), newest=True, limit=1)[0]['id']
            said['look'] = self._dispatch(about[0], question, e, readonly=True, at=at)
        return said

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
        if len(in_force) > RULES_SHOWN:              # many rules: the ones a new statement could change are those close in meaning
            if self.embed:
                import numpy as np
                v = np.array(self.embed([e['text'][:2000]] + [(r['text'] or '')[:500] for r in in_force]), dtype=float)
                v /= np.linalg.norm(v, axis=1, keepdims=True) + 1e-9
                order = np.argsort(-(v[1:] @ v[0]))[:RULES_SHOWN]
                in_force = [in_force[i] for i in sorted(order)]
            else:
                in_force = in_force[-RULES_SHOWN:]
        payload = {'message': e['text'], 'parts': went, 'works': {b: V.path_text(m, b) for b in branches},
                   'rules in force': in_force, 'recent conversation': V.recent(m, before=eid)}
        out, _ = J.rules(payload, model=self.models['rules'])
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
    def on_return(self, sid, reply, *, files=(), tools=(), at=None):
        m, at = self.mem, at or self.clock()
        s = m.sub(sid) or {}
        bid = s.get('branch')
        rid = m.add_entry('return', reply, at=at, sub=sid, branch=bid, files=list(files))
        m.assign(rid, bid, source='sub', at=at)
        prev = [e['id'] for e in m.branch_entries(bid, kinds=('return',)) if e['id'] != rid]
        words = [{'entry': e['id'], 'words': NL.join(e.get('parts') or []) or e['text']}
                 for e in m.branch_entries(bid, kinds=('user',)) if e['id'] > (prev[-1] if prev else 0)]
        payload = {'work': V.card(m, bid, now=at), 'rules in force': V.pinned(m, bid, embed=self.embed) or '(none)',
                   "the user's words in this episode": words, 'kept from earlier episodes': V.kept(m, bid) or '(none)',
                   'reply': reply, 'files changed': list(files),
                   'tool calls (the record of what the agent actually ran)': list(tools)[:60]}
        out, _ = J.fold(payload, model=self.models['fold'])
        kind = out.get('kind') or 'progress'
        ids = {w['entry'] for w in words}
        lasting = [{'entry': x.get('entry'), 'text': x.get('text')} for x in out.get('lasting') or []
                   if isinstance(x, dict) and x.get('text') and x.get('entry') in ids]       # only this episode's own words
        m.add_fact('fold', rid, dict({k: out.get(k) for k in ('done', 'changed', 'verified', 'open', 'failed', 'findings', 'kind', 'no_longer')},
                                     lasting=lasting), source='ctm', at=at)
        if kind == 'continue' and not s.get('readonly') and (s.get('continues') or 0) < MAX_CONTINUES:
            did = m.add_entry('dispatch', CONTINUE, at=at, sub=sid, branch=bid, words=CONTINUE, auto=True)
            m.assign(did, bid, source='ctm', at=at)
            self.subs.send(sid, CONTINUE, new=False, cwd=(m.branch(bid) or {}).get('working_dir') or None, readonly=False)
            m.set_sub(sid, at=at, state='working', continues=(s.get('continues') or 0) + 1)
            m.commit()
            return {'return': rid, 'continued': True, 'kind': kind}
        if kind in ('question', 'decision') and not s.get('readonly'):
            proxy = self._proxy(bid, out, at)
            if proxy:
                did = m.add_entry('dispatch', proxy, at=at, sub=sid, branch=bid, words=proxy, proxy=True)
                m.assign(did, bid, source='ctm', at=at)
                self.subs.send(sid, proxy, new=False, cwd=(m.branch(bid) or {}).get('working_dir') or None, readonly=False)
                m.set_sub(sid, at=at, state='working', continues=0)
                say = self._say(f"The agent of {bid} asked; I answered from what you said before: {proxy[len(PROXY_HEAD):]}", at=at,
                                branch=bid, relay=True, fold_kind='answered for you', about_entry=rid)
                m.commit()
                return {'return': rid, 'continued': True, 'kind': kind, 'proxy': say}
        waiting = kind in ('question', 'decision', 'blocked')
        m.set_sub(sid, at=at, state='waiting' if waiting else 'idle', continues=0)
        if not s.get('readonly'):
            m.set_branch(bid, source='ctm', at=at, status='waiting' if waiting else 'reported done' if kind == 'completed' else 'open')
        say = self._say(out.get('relay') or out.get('done') or '(the sub conversation returned)', at=at, branch=bid, relay=True, fold_kind=kind, about_entry=rid)
        m.commit()
        return {'return': rid, 'continued': False, 'kind': kind, 'relay': say}

    def _proxy(self, bid, fold, at):
        """The agent asks something the user's own words already settle: answer it for them; otherwise None (the user is asked)."""
        m = self.mem
        payload = {'the agent asks': fold.get('relay') or '; '.join(fold.get('open') or []),
                   'the work': V.card(m, bid, now=at), 'its history': V.unfolded(m, bid),
                   'rules in force': V.pinned(m, bid) or '(none)'}
        out, _ = J.proxy(payload, model=self.models['answer'])
        return PROXY_HEAD + out['answer'] if out.get('settled') and out.get('answer') else None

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
        if was and was != branch:                    # a working sub conversation is told at once; the others with their next input
            note = f'The message "{words[:200]}" was not meant for this work; disregard it.'
            for s in m.subs(was):
                if s.get('readonly') or s.get('state') not in ('working', 'waiting', 'idle', 'interrupted'): continue
                if s.get('state') == 'working':
                    self.subs.send(s['id'], '(CTM) ' + note, new=False, cwd=(m.branch(was) or {}).get('working_dir') or None, readonly=False)
                else:
                    m.set_sub(s['id'], at=at, notices=(s.get('notices') or []) + [note])
        out = {'moved': entry, 'from': was, 'to': branch}
        if resend and branch: out['sent'] = self._dispatch(branch, words, entry, at=at)
        m.commit()
        return out

    def undo(self, fact_id, *, at=None):
        f = self.mem.retract(fact_id, source='user', at=at or self.clock(), why='undone by the user')
        self.mem.commit()
        return f
