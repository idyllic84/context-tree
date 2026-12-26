"""The main conversation (docs/fold-design.md, section 5): a user message is recorded, placed in the tree, sent, answered or asked
about, and what holds is updated; an executor's return is recorded, its short form written, relayed or continued; nodes are
folded (and their parts grouped) in the background; corrections are new facts.

Executors are run by an object with
    send(sid, text, *, new, cwd, readonly) -> {'session_file': ..., 'cwd': ...} (both optional)
    stop(sid)
the pi runtime in use, a fake in offline tests. Their replies come back through on_return.
"""
import time

from . import judge as J
from . import recall as R
from . import views as V
from .memory import Memory

NL = '\n'
CONTINUE = 'Continue.'
PROXY_HEAD = "(CTM's answer, from what the user said before) "
MATERIAL_HEAD = '(CTM) The earlier material you asked for:'
MAX_CONTINUES = 3          # automatic continues in a row without the user; then the user is told
UNFOLD_ROUNDS = 2          # extra calls a judgment may ask for to see inside nodes
ACTIVE = ('new', 'working', 'waiting', 'idle', 'interrupted')
CLOSED = ('finished', 'abandoned', 'merged')
GROUP_BATCH = 3 * R.SPAN   # parts read by one grouping call at most (oldest first)
HOLDS_SHOWN = 30           # holds in force shown to the holds judgment: the closest in meaning when there are more
MODELS = {'place': 'gemini-4-carbon', 'fold': 'gemini-4-carbon', 'fold_node': 'gemini-4-carbon', 'group': 'gemini-4-carbon',
          'holds': 'gemini-4-hydrogen', 'answer': 'gemini-4-hydrogen'}   # gemini-4-argon and gemini-3.8-flash were withdrawn (2026-12)


class Fold:
    def __init__(self, mem: Memory, subs, *, model=None, models=None, clock=time.time, place_prompt=None, embed=None, params=None):
        """place_prompt: a candidate prompt under evaluation (None: the current one). embed(texts) -> vectors: recall by meaning.
        params: recall parameters (recall.PARAMS) under evaluation."""
        self.mem, self.subs, self.clock, self.place_prompt, self.embed, self.params = mem, subs, clock, place_prompt, embed, params
        self.models = dict(MODELS, **({r: model for r in MODELS} if model else {}), **(models or {}))
        self.current = None                          # the node the conversation was last about (the focus)

    # ---- a user message -------------------------------------------------------------------------------------------------
    def on_message(self, text, *, selection=None, at=None, holds=True):
        """Record the message, then handle it. If handling fails the message stays recorded and can be handled again."""
        at = at or self.clock()
        eid = self.mem.add_entry('user', text, at=at, selection=selection)
        self.mem.commit()
        return self.handle(eid, at=at, holds=holds)

    def handle(self, eid, *, at=None, holds=True):
        m, at = self.mem, at or self.clock()
        e = m.entry(eid); text, selection = e['text'], e.get('selection')
        focus = selection if m.node(selection) else self.current if m.node(self.current) else None
        payload = {'nodes': V.overview(m, text, focus=focus, embed=self.embed, now=at, params=self.params),
                   'recent conversation': V.recent(m, before=eid), 'waiting for the user to answer': V.waiting(m),
                   'selected node': R.folded(m, selection) if m.node(selection) else None, 'new message': text}
        for _ in range(UNFOLD_ROUNDS + 1):
            out, _ = J.place(payload, model=self.models['place'], prompt=self.place_prompt)
            ask_in = [x for x in out.get('unfold') or [] if m.node(x)]
            if ask_in and not out.get('parts'):
                payload['nodes'] = V.overview(m, text, focus=focus, embed=self.embed, now=at, unfold=ask_in, params=self.params)
                continue
            break
        parts = [p for p in (out.get('parts') or []) if isinstance(p, dict)] or [{'text': 'all', 'to': 'ctm', 'do': 'answer'}]
        done, want_holds = [], False
        for p in parts:
            whole = len(parts) == 1 or (p.get('text') or 'all') == 'all'
            words = text if whole else p['text']
            nid = self._target(p, at)
            do = p.get('do') or ('send' if nid else 'answer')
            about = [x for x in (p.get('about') or []) if m.node(x)]
            if nid is None and do in ('answer', 'look') and about:
                nid = about[0]                       # a question about a work is part of that work's memory
            m.place(eid, nid, source='ctm', part=None if whole else words, at=at)
            want_holds = want_holds or bool(p.get('holds'))
            if do == 'send' and nid:
                done.append(self._dispatch(nid, words, eid, fresh=bool(p.get('fresh')), at=at))
            elif do == 'look':
                about = [x for x in about + [nid] if x and m.node(x)]
                done.append(self._dispatch(about[0], words, eid, readonly=True, at=at) if about else self._say('Which work is this about?', at=at, ask=True))
            elif do in ('stop', 'pause') and nid:
                done.append(self._control(nid, do, at))
            elif do == 'ask':
                done.append(self._say(p.get('question') or 'Which work is this about?', at=at, node=nid, ask=True))
            else:
                done.append(self._answer(words, about + ([nid] if nid and nid not in about else []), at))
            if nid: self.current = nid
        for pair in out.get('same_as') or []:        # a proposal; the user merges on the page
            if isinstance(pair, list) and len(pair) == 2 and all(m.node(x) for x in pair) and pair[0] != pair[1]:
                a, b = pair
                done.append(self._say(f"{a} \"{m.node(a).get('title', '')}\" and {b} \"{m.node(b).get('title', '')}\" look like one work; "
                                      f"you can merge them on the page.", at=at, proposal={'merge': [a, b]}))
        m.commit()
        made = self.pin_holds(eid, at=at) if holds and want_holds else None
        m.commit()
        return {'entry': eid, 'parts': done, 'analysis': out.get('analysis'), 'holds': want_holds, 'held': made}

    def _target(self, p, at):
        m = self.mem
        to = p.get('to')
        if m.node(to): return to
        if to == 'new':
            n = p.get('new') or {}
            under = n.get('under') or n.get('parent')
            under = under if m.node(under) else None
            uses = [x for x in (n.get('builds_on') or []) if m.node(x)]
            nid = m.set_node(None, source='ctm', at=at, title=n.get('title') or 'New work', purpose=n.get('purpose') or '',
                             parent=under, working_dir=n.get('working_dir') or '', status='open', builds_on=uses)
            m.use(nid, 'created')
            return nid
        return None

    def working_dir(self, nid):
        """The nearest working directory on the path, else of a node it builds on."""
        m = self.mem
        for x in m.path(nid):
            if (m.node(x) or {}).get('working_dir'): return m.node(x)['working_dir']
        for u in (m.node(nid) or {}).get('builds_on') or []:
            if (m.node(u) or {}).get('working_dir'): return m.node(u)['working_dir']
        return ''

    def _say(self, text, *, at, node=None, ask=False, **meta):
        e = self.mem.add_entry('ctm', text, at=at, node=node, ask=ask, **meta)
        if node: self.mem.place(e, node, source='ctm', at=at)
        return dict(meta, say=text, entry=e, node=node, ask=ask)

    def _executor(self, nid, fresh, readonly):
        """The executor that continues: the node's own live one; else an idle one of the nearest ancestor (its session holds that
        subtree's work); None when a new one starts."""
        m = self.mem
        if fresh or readonly or (m.node(nid) or {}).get('status') in CLOSED: return None
        own = [s for s in m.subs(nid) if s.get('state') in ACTIVE and not s.get('readonly')]
        if own: return own[-1]
        for a in m.path(nid)[1:]:
            if (m.node(a) or {}).get('status') in CLOSED: continue
            idle = [s for s in m.subs(a) if s.get('state') in ('idle', 'waiting') and not s.get('readonly')]
            if idle: return idle[-1]
        return None

    def _dispatch(self, nid, words, eid, *, fresh=False, readonly=False, at):
        m = self.mem
        n = m.node(nid)
        reuse = self._executor(nid, fresh, readonly)
        shown = {f'#{eid}': 'words'}               # how every node and entry appears in this input (the page shows it)
        if reuse:
            sid = reuse['id']; text = V.input_forward(m, sid, words, embed=self.embed, shown=shown); new = False
        else:
            if fresh:
                for s in m.subs(nid):
                    if s.get('state') in ACTIVE and not s.get('readonly'): m.set_sub(s['id'], at=at, state='ended', why='a new sub conversation took over')
            sid = m.set_sub(None, at=at, node=nid, state='new', readonly=readonly)
            text = V.input_new(m, nid, words, readonly=readonly, embed=self.embed, shown=shown, params=self.params); new = True
        did = m.add_entry('dispatch', text, at=at, sub=sid, node=nid, user_entry=eid, words=words, new=new, readonly=readonly, shown=shown)
        m.place(did, nid, source='ctm', at=at)
        holds_seen = m.db.execute('select max(id) from facts').fetchone()[0] or 0
        wd = self.working_dir(nid)
        info = self.subs.send(sid, text, new=new, cwd=wd or None, readonly=readonly) or {}
        m.set_sub(sid, at=at, state='working', seen=eid, holds_seen=holds_seen, continues=0, notices=[], last_node=nid,
                  **{k: info[k] for k in ('session_file',) if info.get(k)})
        if info.get('cwd') and not wd:
            m.set_node(nid, source='ctm', at=at, working_dir=info['cwd'])
        if not readonly and n.get('status') in ('open', 'waiting', 'reported done', 'paused'):
            m.set_node(nid, source='ctm', at=at, status='working')
        how = 'a read-only look' if readonly else f'{sid} continues' if not new else 'a new sub conversation'
        return dict(self._say(f"→ {nid} \"{n.get('title', '')}\" ({how})", at=at, route=True), node=nid, sub=sid, new=new, readonly=readonly)

    def _control(self, nid, do, at):
        m = self.mem
        for x in m.subtree(nid):
            for s in m.subs(x):
                if s.get('state') == 'working':
                    self.subs.stop(s['id']); m.set_sub(s['id'], at=at, state='idle')
        m.set_node(nid, source='user', at=at, status='paused' if do == 'pause' else 'stopped')
        return self._say(f"{'Paused' if do == 'pause' else 'Stopped'} {nid} \"{(m.node(nid) or {}).get('title', '')}\"", at=at, node=nid)

    def _page_slug(self, x):
        s = str(x).strip()
        if s.startswith('[[') and s.endswith(']]'): s = s[2:-2].strip()
        elif s.startswith('K:'): s = s[2:].strip()
        return s if self.mem.page(s) else None

    def _unfold_mixed(self, items, *, why=None, source='answer'):
        m = self.mem
        out, other = [], []
        for x in items:
            slug = self._page_slug(x)
            if slug:
                p = m.page(slug)
                m.use(f'K:{slug}', f'opened for {source}', why=why)
                out.append(f"### [[{slug}]] {p.get('title') or slug}" + NL + (p.get('markdown') or ''))
            else:
                other.append(x)
        if other:
            got = R.unfold_on_request(m, other, why=why, source=source)
            if got: out.append(got)
        return NL.join(out)

    def _answer(self, question, about, at):
        m = self.mem
        focus = about[0] if about else None
        r = R.Recall(m, focus=focus, cue=question, embed=self.embed, params=self.params)
        all_pages = m.pages()
        kpages = V.knowledge_for(m, question, embed=self.embed, k=3) if all_pages else []
        payload = {'question': question, 'memory': R.cut(m, focus, r),
                   'what holds': V.holds_text(m, V.holds_for(m, focus, about=question, embed=self.embed)) or '(nothing recorded)',
                   'recent conversation': V.recent(m)}
        if all_pages:
            payload['knowledge pages'] = V.knowledge_text(kpages, all_pages=all_pages, full_limit=None)
        for _ in range(UNFOLD_ROUNDS + 1):
            out, _ = J.answer(payload, model=self.models['answer'])
            ask_in = [x for x in out.get('unfold') or [] if m.node(x) or self._page_slug(x)]
            if ask_in and not out.get('answer'):
                payload['unfolded as asked'] = self._unfold_mixed(ask_in, why=question, source='answer')
                continue
            break
        for u in out.get('uses') or []: self._cite(u, 'cited by an answer', question)
        said = self._say(out.get('answer') or '(no answer)', at=at, node=focus, answer=True, found=bool(out.get('found')), about=about)
        if not out.get('found') and about:          # not in the record: a read-only look at the project
            e = m.entries(kinds=('user',), newest=True, limit=1)[0]['id']
            said['look'] = self._dispatch(about[0], question, e, readonly=True, at=at)
        return said

    def _cite(self, x, how, why=None):
        x = str(x).strip()
        slug = self._page_slug(x)
        if slug: self.mem.use(f'K:{slug}', how, why=why)
        elif x.startswith('N') and self.mem.node(x): self.mem.use(x, how, why=why)
        elif x.lstrip('#').isdigit() and self.mem.entry(int(x.lstrip('#'))): self.mem.use(f"#{int(x.lstrip('#'))}", how, why=why)

    # ---- what holds -----------------------------------------------------------------------------------------------------
    def pin_holds(self, eid, *, at=None):
        m, at = self.mem, at or self.clock()
        e = m.entry(eid)
        went = [{'part': p['data'].get('part') or 'all', 'went to': p['data'].get('node') or 'CTM'} for p in m.places(eid)]
        nodes = {p['data'].get('node') for p in m.places(eid)} - {None}
        on_path = set().union(*[set(m.path(x)) for x in nodes]) if nodes else set()
        in_force = []
        for x in list(nodes) or [None]:
            for h in V.holds_for(m, x, about=e['text'], embed=self.embed, k=HOLDS_SHOWN):
                if h['id'] not in {y['id'] for y in in_force}: in_force.append(h)
        if len(in_force) > HOLDS_SHOWN and self.embed:
            import numpy as np
            v = np.array(self.embed([e['text'][:2000]] + [(h.get('text') or '')[:500] for h in in_force]), dtype=float)
            v /= np.linalg.norm(v, axis=1, keepdims=True) + 1e-9
            keep = set(np.argsort(-(v[1:] @ v[0]))[:HOLDS_SHOWN].tolist())
            in_force = [h for n, h in enumerate(in_force) if n in keep]
        payload = {'message': e['text'], 'parts': went, 'paths': {x: R.path_text(m, x) for x in nodes},
                   'holds in force': [{'id': h['id'], 'type': h.get('type'), 'polarity': h.get('polarity'), 'scope': h.get('scope'),
                                       'node': h.get('node'), 'text': h.get('text')} for h in in_force],
                   'recent conversation': V.recent(m, before=eid)}
        out, _ = J.holds(payload, model=self.models['holds'])
        ids = {h['id'] for h in in_force}
        made = []
        for h in out.get('holds') or []:
            if not isinstance(h, dict) or not h.get('text'): continue
            scope = h.get('scope') or 'node'
            node = h.get('node') if h.get('node') in on_path else (next(iter(nodes)) if len(nodes) == 1 else None)
            if scope == 'node' and not node: scope = 'root'
            data = {'type': h.get('type') or 'constraint', 'polarity': h.get('polarity') or 'in force', 'text': h['text'],
                    'scope': scope, 'node': node if scope == 'node' else None, 'entries': [eid]}
            hid, _ = m.hold(data, source='ctm', at=at, replaces=[x for x in (h.get('replaces') or []) if x in ids])
            made.append(hid)
        return made

    # ---- an executor returns ----------------------------------------------------------------------------------------------
    def on_return(self, sid, reply, *, files=(), tools=(), at=None):
        m, at = self.mem, at or self.clock()
        s = m.sub(sid) or {}
        nid = s.get('last_node') or s.get('node')
        rid = m.add_entry('return', reply, at=at, sub=sid, node=nid, files=list(files))
        m.place(rid, nid, source='sub', at=at)
        prev = [x['id'] for x in m.node_entries(nid, kinds=('return',)) if x['id'] != rid]
        words = [{'entry': x['id'], 'words': NL.join(x.get('parts') or []) or x['text']}
                 for x in m.node_entries(nid, kinds=('user',)) if x['id'] > (prev[-1] if prev else 0)]
        payload = {'work': R.path_text(m, nid) + NL + R.folded(m, nid),
                   'what holds': V.holds_text(m, V.holds_for(m, nid, about=reply[:2000], embed=self.embed)) or '(nothing recorded)',
                   "the user's words in this episode": words, 'reply': reply, 'files changed': list(files),
                   'tool calls (the record of what the agent actually ran)': list(tools)[:60]}
        out, _ = J.fold_return(payload, model=self.models['fold'])
        kind = out.get('kind') or 'progress'
        m.set_fold(rid, {k: out.get(k) for k in ('done', 'changed', 'verified', 'open', 'failed', 'findings', 'kind', 'needs')}, at=at)
        cwd = self.working_dir(nid) or None
        need = out.get('needs') or {}
        if (kind == 'needs' or need.get('ids') or need.get('what')) and not s.get('readonly') and (s.get('continues') or 0) < MAX_CONTINUES:
            material = self._material(nid, need)
            if material:
                text = MATERIAL_HEAD + NL + material + NL + NL + CONTINUE
                did = m.add_entry('dispatch', text, at=at, sub=sid, node=nid, words=text, auto=True, material=True)
                m.place(did, nid, source='ctm', at=at)
                self.subs.send(sid, text, new=False, cwd=cwd, readonly=False)
                m.set_sub(sid, at=at, state='working', continues=(s.get('continues') or 0) + 1)
                m.commit()
                return {'return': rid, 'node': nid, 'continued': True, 'kind': 'needs'}
        if kind == 'continue' and not s.get('readonly') and (s.get('continues') or 0) < MAX_CONTINUES:
            did = m.add_entry('dispatch', CONTINUE, at=at, sub=sid, node=nid, words=CONTINUE, auto=True)
            m.place(did, nid, source='ctm', at=at)
            self.subs.send(sid, CONTINUE, new=False, cwd=cwd, readonly=False)
            m.set_sub(sid, at=at, state='working', continues=(s.get('continues') or 0) + 1)
            m.commit()
            return {'return': rid, 'node': nid, 'continued': True, 'kind': kind}
        if kind in ('question', 'decision') and not s.get('readonly'):
            proxy = self._proxy(nid, out, at)
            if proxy:
                did = m.add_entry('dispatch', proxy, at=at, sub=sid, node=nid, words=proxy, proxy=True)
                m.place(did, nid, source='ctm', at=at)
                self.subs.send(sid, proxy, new=False, cwd=cwd, readonly=False)
                m.set_sub(sid, at=at, state='working', continues=0)
                say = self._say(f"The agent of {nid} asked; I answered from what you said before: {proxy[len(PROXY_HEAD):]}", at=at,
                                node=nid, relay=True, fold_kind='answered for you', about_entry=rid)
                m.commit()
                return {'return': rid, 'node': nid, 'continued': True, 'kind': kind, 'proxy': say}
        waiting = kind in ('question', 'decision', 'blocked')
        m.set_sub(sid, at=at, state='waiting' if waiting else 'idle', continues=0)
        if not s.get('readonly'):
            m.set_node(nid, source='ctm', at=at, status='waiting' if waiting else 'reported done' if kind == 'completed' else 'open')
        say = self._say(out.get('relay') or out.get('done') or '(the sub conversation returned)', at=at, node=nid, relay=True, fold_kind=kind, about_entry=rid)
        m.commit()
        return {'return': rid, 'node': nid, 'continued': False, 'kind': kind, 'relay': say}

    def _material(self, nid, need):
        """What an executor asked for: the ids or [[slug]] knowledge pages it named, unfolded; for what it described, the entries
        closest in meaning in its node, the nodes around it and those above, plus matching knowledge pages (a use each)."""
        m = self.mem
        ids = [x for x in need.get('ids') or [] if isinstance(x, str)]
        out = self._unfold_mixed(ids, why=need.get('what'), source='agent') if ids else ''
        if need.get('what') and self.embed:
            r = R.Recall(m, focus=nid, cue=need['what'], embed=self.embed, params=self.params)
            scope = set(m.subtree(m.path(nid)[-1])) if m.path(nid) else {nid}
            ents = [e for x in scope for e in m.node_entries(x, kinds=('user', 'return'))]
            sims = r.similarity({f"#{e['id']}": R.entry_text(m, e) for e in ents})
            best = [k for s, k in sorted(((s, k) for k, s in sims.items()), reverse=True)[:5] if s - r.p['sim0'] > 0.1]
            if best: out = (out + NL if out else '') + R.unfold_on_request(m, best, why=need['what'], source='agent')
            kpages = V.knowledge_for(m, need['what'], embed=self.embed, k=1)
            if kpages:
                p = kpages[0]
                m.use(f"K:{p['slug']}", 'opened for agent', why=need['what'])
                out = (out + NL if out else '') + f"### [[{p['slug']}]] {p.get('title') or p['slug']}" + NL + (p.get('markdown') or '')
            path = set(m.path(nid))                    # holds on the path not given (there were too many): the closest ones
            hs = [h for h in m.holds() if h.get('node') in path or h.get('scope') == 'root']
            if len(hs) > V.PATH_HOLDS:
                near = V._closest_holds(hs, need['what'], self.embed, 8)
                out = (out + NL if out else '') + 'What the user said that holds, about this:' + NL + V.holds_text(m, near)
        return out

    def _proxy(self, nid, fold, at):
        """The agent asks something the user's own words already settle: answer it for them; otherwise None (the user is asked)."""
        m = self.mem
        asks = fold.get('relay') or '; '.join(fold.get('open') or [])
        r = R.Recall(m, focus=nid, cue=asks, embed=self.embed, params=self.params)
        payload = {'the agent asks': asks, 'the work': R.path_text(m, nid), 'its memory': R.cut(m, nid, r),
                   'what holds': V.holds_text(m, V.holds_for(m, nid, about=asks, embed=self.embed)) or '(nothing recorded)'}
        out, _ = J.proxy(payload, model=self.models['answer'])
        if out.get('settled') and out.get('answer'):
            for u in out.get('uses') or []: self._cite(u, 'cited by the proxy', asks)
            return PROXY_HEAD + out['answer']
        return None

    # ---- folding and grouping (in the background) ----------------------------------------------------------------------------
    def _part(self, c):
        """A child as a fold or a grouping reads it: a node by its folded form, an entry by its words or its short form."""
        m = self.mem
        if c['type'] == 'node':
            n = m.node(c['id']) or {}
            f = m.fold(c['id']) or {}
            return {'id': c['id'], 'title': n.get('title'), 'is': f.get('identity') or n.get('purpose') or '',
                    'holds now': [h.get('text') if isinstance(h, dict) else h for h in f.get('holds_now') or []],
                    'state': f.get('state') or n.get('status'), 'open': f.get('open') or [], 'parts': len(m.children(c['id']))}
        e = c.get('entry') or dict(m.entry(c['id']), parts=c.get('parts'))
        text = R.entry_text(m, e)
        return {'id': f"#{e['id']}", 'who': R.WHO.get(e['kind'], e['kind']), 'text': text[:1500] + (' ...' if len(text) > 1500 else '')}

    def _visible(self, nid):
        return R.visible_children(self.mem, nid)

    # Folding and grouping are split into: prepare (reads memory), the model call, apply (writes, checking that what was read
    # still stands) - so an application can make the call off its worker thread. refold() runs the three in a row.
    def group_payload(self, nid):
        """The next grouping call for a node whose parts exceed SPAN (None when it shows SPAN or fewer): its oldest parts."""
        m = self.mem
        kids = self._visible(nid)
        if len(kids) <= R.SPAN: return None
        batch = kids[:GROUP_BATCH]
        n = m.node(nid) or {}
        return {'node': {'id': nid, 'title': n.get('title'), 'path': R.path_text(m, nid), 'is': (m.fold(nid) or {}).get('identity') or n.get('purpose')},
                'parts (oldest first)': [self._part(c) for c in batch], 'parts after these': len(kids) - len(batch)}

    def apply_group(self, nid, payload, out, *, at=None):
        """Make the groups the judgment found among the parts it read (those still parts of the node); when it grouped nothing,
        the oldest SPAN parts become one group (a size limit). Returns the new nodes."""
        m, at = self.mem, at or self.clock()
        kids = {(c['id'] if c['type'] == 'node' else f"#{c['id']}"): c for c in self._visible(nid)}
        read = [p['id'] for p in payload['parts (oldest first)'] if p['id'] in kids]
        made, used, b = [], set(), m.new_batch()
        for g in (out or {}).get('groups') or []:
            ps = [x if str(x).startswith('N') else f"#{str(x).lstrip('#')}" for x in g.get('parts') or []]
            ps = [x for x in ps if x in read and x not in used]
            if len(ps) < 2: continue
            made.append(self._make_group(nid, [kids[x] for x in ps], g.get('title') or 'Part', g.get('identity') or '', b, at))
            used.update(ps)
        if not used and len(kids) > R.SPAN and len(read) >= 2:
            old = read[:R.SPAN]
            made.append(self._make_group(nid, [kids[x] for x in old], f'Earlier ({old[0]} - {old[-1]})', '', b, at, why='size limit'))
        return made                                 # the caller commits (an application after each job, an import after each round)

    def fold_payload(self, nid):
        m = self.mem
        n = m.node(nid)
        if not n: return None
        kids = self._visible(nid)
        looked = [why for t, how, why in m.uses().get(nid, []) if why and how.startswith('unfolded')][-8:]
        return {'node': {'id': nid, 'title': n.get('title'), 'purpose': n.get('purpose'), 'path': R.path_text(m, nid)},
                'what holds here': V.holds_text(m, [h for h in m.holds() if h.get('node') == nid]) or '(nothing)',
                'parts': [self._part(c) for c in kids[-3 * R.SPAN:]],
                'what readers looked for when they opened it before': looked,
                '_upto': max([e for x in m.subtree(nid) for e in m.entry_ids(x)] + [0]), '_children': [c['id'] for c in kids]}

    def apply_fold(self, nid, payload, out, *, at=None):
        """Record the folded form; returns the parent when the change matters above."""
        m, at = self.mem, at or self.clock()
        n = m.node(nid)
        if not n or not out: return None
        m.set_fold(nid, {k: out.get(k) for k in ('identity', 'cues', 'holds_now', 'state', 'open', 'contents')}
                   | {'upto': payload['_upto'], 'children': payload['_children']}, at=at)
        if out.get('title') and not n.get('title'): m.set_node(nid, source='ctm', at=at, title=out['title'])
        return n.get('parent') if out.get('parent_changed') and n.get('parent') else None

    @staticmethod
    def _call_payload(p):
        return {k: v for k, v in p.items() if not k.startswith('_')}

    def refold(self, nid, *, at=None):
        """Group the node's parts while they exceed SPAN, then fold it. Returns the new group nodes and the parent to fold next."""
        made = []
        for _ in range(500):                         # each round groups some parts away
            p = self.group_payload(nid)
            if not p: break
            out, _ = J.group(p, model=self.models['group'])
            got = self.apply_group(nid, p, out, at=at)
            if not got: break
            made += got
        p = self.fold_payload(nid)
        if not p: return {'groups': made, 'parent': None}
        out, _ = J.fold_node(self._call_payload(p), model=self.models['fold_node'])
        parent = self.apply_fold(nid, p, out, at=at)
        self.mem.commit()
        return {'groups': made, 'parent': parent}

    def stale(self, nid):
        """A node's fold is stale when entries were added beneath it, or its children changed, since it was made."""
        m = self.mem
        f = m.fold(nid)
        if not f: return True
        upto = max([e for x in m.subtree(nid) for e in m.entry_ids(x)] + [0])
        return upto > (f.get('upto') or 0) or [c['id'] for c in self._visible(nid)] != f.get('children')

    def _make_group(self, nid, parts, title, identity, batch, at, why=None):
        m = self.mem
        moves = [(c['id'], f) for c in parts if c['type'] == 'entry' for f in m.places(c['id']) if f['data'].get('node') == nid]
        g = m.set_node(None, source='ctm', at=at, batch=batch, title=title, purpose=identity, parent=nid, status='open',
                       grouped=why or 'by meaning')
        for c in parts:
            if c['type'] == 'node': m.set_node(c['id'], source='ctm', at=at, batch=batch, parent=g)
        for e, f in moves:
            m.place(e, g, source='ctm', at=at, part=f['data'].get('part'), replaces=f['id'], batch=batch)
        return g

    # ---- corrections ------------------------------------------------------------------------------------------------------
    def _tell(self, nid, note, at):
        """Executors in a node's subtree are told: at once when working, else with their next input."""
        m = self.mem
        for x in m.subtree(nid):
            for s in m.subs(x):
                if s.get('readonly') or s.get('state') not in ('working', 'waiting', 'idle', 'interrupted'): continue
                if s.get('state') == 'working':
                    self.subs.send(s['id'], '(CTM) ' + note, new=False, cwd=self.working_dir(x) or None, readonly=False)
                else:
                    m.set_sub(s['id'], at=at, notices=(s.get('notices') or []) + [note])

    def move(self, entry, node, *, part=None, resend=True, at=None):
        """The user says this message (or part) belongs to another node: the placement is replaced; the wrong node's executors are
        told; the right node receives the words."""
        m, at = self.mem, at or self.clock()
        old = next((p for p in m.places(entry) if (p['data'].get('part') or None) == part), None)
        m.place(entry, node, source='user', part=part, at=at, replaces=old['id'] if old else None)
        words = part or m.entry(entry)['text']
        was = old['data'].get('node') if old else None
        if was and was != node and m.node(was):
            self._tell(was, f'The message "{words[:200]}" was not meant for this work; disregard it.', at)
        out = {'moved': entry, 'from': was, 'to': node}
        if resend and node: out['sent'] = self._dispatch(node, words, entry, at=at)
        if node: self.current = node
        m.commit()
        return out

    def move_node(self, nid, parent, *, at=None):
        """The user puts a node under another (or at the top): its executors are told the new place of their work."""
        m, at = self.mem, at or self.clock()
        if parent and nid in m.path(parent): return {'error': 'that would make a cycle'}
        m.set_node(nid, source='user', at=at, parent=parent or None)
        m.use(nid, 'moved by the user')
        self._tell(nid, f"This work now belongs under: {R.path_text(m, parent) if parent else 'the top'}.", at)
        m.commit()
        return {'node': nid, 'parent': parent}

    def merge(self, keep, gone, *, at=None):
        """Two nodes are one work: the parts of `gone` go to `keep`; `gone` is marked merged. One batch, undone together."""
        m, at = self.mem, at or self.clock()
        if keep == gone or keep in m.subtree(gone): return {'error': 'cannot merge a node into itself or into its own part'}
        b = m.new_batch()
        for c in m.children(gone):
            if c['type'] == 'node': m.set_node(c['id'], source='user', at=at, batch=b, parent=keep)
            else:
                for f in m.places(c['id']):
                    if f['data'].get('node') == gone:
                        m.place(c['id'], keep, source='user', at=at, part=f['data'].get('part'), replaces=f['id'], batch=b)
        for s in m.subs(gone): m.set_sub(s['id'], at=at, node=keep)
        m.set_node(gone, source='user', at=at, batch=b, status='merged', merged_into=keep)
        m.commit()
        return {'kept': keep, 'merged': gone, 'batch': b}

    def ungroup(self, nid, *, at=None):
        """A node's parts go to its parent and the node is marked merged (one batch)."""
        m, at = self.mem, at or self.clock()
        parent = (m.node(nid) or {}).get('parent')
        b = m.new_batch()
        for c in m.children(nid):
            if c['type'] == 'node': m.set_node(c['id'], source='user', at=at, batch=b, parent=parent)
            else:
                for f in m.places(c['id']):
                    if f['data'].get('node') == nid:
                        m.place(c['id'], parent, source='user', at=at, part=f['data'].get('part'), replaces=f['id'], batch=b)
        m.set_node(nid, source='user', at=at, batch=b, status='merged', merged_into=parent)
        m.commit()
        return {'ungrouped': nid, 'batch': b}

    def undo(self, fact_id, *, at=None):
        """Undo a fact; a fact made in a batch (a grouping, a merge) is undone with its whole batch."""
        m, at = self.mem, at or self.clock()
        f = m.fact(fact_id)
        if f and f['data'].get('batch'):
            out = m.undo_batch(f['data']['batch'], source='user', at=at, why='undone by the user')
        else:
            out = m.retract(fact_id, source='user', at=at, why='undone by the user')
        m.commit()
        return out
