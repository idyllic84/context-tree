"""Views assembled by code for one call (docs/fold-design.md, section 4); nothing here is stored as memory.

Resolution by distance: every branch appears as a handle (L0); the branches near the focus as cards (L1); the branch a message
or a sub conversation works on is unfolded - its entries in original text, earlier episodes as the folds of their returns.
Pinned rules are never folded away.
"""
import time

NL = '\n'
FULL_EPISODES = 3        # the latest episodes of a branch in original text
MID_EPISODES = 12        # the episodes before them: the user's words and the folds of returns
HANDLES = 60             # earlier entries one line each; the earliest as one line naming their range (all can be asked for by number)
PINNED_CLOSE = 20        # rules of the works above, and global and object rules: the closest in meaning when there are more
RECENT_TURNS = 6         # turns of the main conversation given in original text, whatever branch they belong to
CARD_SIBLINGS = 6        # recently active siblings of the focus shown as cards


def ago(t, now=None):
    s = max(0, (now or time.time()) - (t or 0))
    return f'{int(s // 60)} min ago' if s < 3600 else f'{s / 3600:.1f} h ago' if s < 86400 else f'{s / 86400:.1f} days ago'


def last_activity(mem, bid):
    return mem.last_entry_at(bid) or (mem.branch(bid) or {}).get('at')


def latest_fold(mem, bid):
    for e in reversed(mem.branch_entries(bid, kinds=('return',))):
        f = mem.fold(e['id'])
        if f: return f
    return None


def card(mem, bid, now=None):
    """L1: purpose, state, the latest result and what is open; the sub conversation working on it."""
    b = mem.branch(bid) or {}
    f = latest_fold(mem, bid) or {}
    subs = [s for s in mem.subs(bid) if s.get('state') in ('working', 'waiting', 'interrupted')]
    out = [f"{bid} {b.get('title', '')} [{b.get('kind', 'task')}, {b.get('status', 'open')}; last active {ago(last_activity(mem, bid), now)}]"]
    if b.get('purpose'): out.append(f"  purpose: {b['purpose']}")
    if b.get('working_dir'): out.append(f"  working directory: {b['working_dir']}")
    if f.get('done'): out.append(f"  latest result: {f['done']}")
    if f.get('open'): out.append(f"  open: {'; '.join(f['open'])}")
    if subs: out.append(f"  sub conversation: {subs[-1]['state']}")
    return NL.join(out)


def outline(mem, focus=None, now=None):
    """The whole tree: every branch as a handle, the ones near the focus (and the ones with live sub conversations) as cards."""
    bs = mem.branches()
    near = set()
    for f in [x for x in (focus or []) if x in bs]:
        near.update(mem.path(f))
        sibs = sorted(mem.children(bs[f].get('parent')), key=lambda s: -(last_activity(mem, s) or 0))
        near.update(sibs[:CARD_SIBLINGS])
    near.update(s['branch'] for s in mem.subs() if s.get('state') in ('working', 'waiting', 'interrupted') and s.get('branch'))
    lines = []

    def walk(parent, depth):
        kids = sorted((k for k, b in bs.items() if b.get('parent') == parent and b.get('status') != 'merged'),
                      key=lambda k: -(last_activity(mem, k) or 0))
        for k in kids:
            if k in near:
                lines.append(NL.join('  ' * depth + l for l in card(mem, k, now).split(NL)))
            else:
                b = bs[k]
                lines.append('  ' * depth + f"{k} {b.get('title', '')} [{b.get('status', 'open')}; {ago(last_activity(mem, k), now)}]")
            walk(k, depth + 1)
    walk(None, 0)
    return NL.join(lines) or '(no works yet)'


def _entry_text(e, parts=None):
    who = {'user': 'user', 'ctm': 'CTM', 'return': 'sub conversation', 'note': 'note'}.get(e['kind'], e['kind'])
    body = NL.join(f'(part) {p}' for p in parts) if parts else e['text']
    return f"[#{e['id']} {who}] {body}"


def mark(shown, eid, level):
    """Record how an entry appears in the context being built (the page highlights the last one sent)."""
    if shown is not None and str(eid) not in shown: shown[str(eid)] = level


def unfolded(mem, bid, *, full_episodes=FULL_EPISODES, mid_episodes=MID_EPISODES, handles=HANDLES, since=None, shown=None):
    """The branch's own entries, oldest first, at a resolution that falls with distance (counted in returns after the entry):
    the latest episodes in original text; the ones before as the user's words and the folds of returns; earlier ones one line
    each (a handle: the entry number and its start); the earliest as one line naming the range. Everything can be asked for by
    its #number. Dispatch inputs are not repeated (they are built from these)."""
    es = [e for e in mem.branch_entries(bid) if e['kind'] != 'dispatch' and not e.get('relay')   # relays repeat their returns
          and (since is None or e['id'] > since)]
    rets = [e['id'] for e in es if e['kind'] == 'return']
    after = lambda eid: sum(1 for r in rets if r > eid)            # returns after this entry: its distance
    out, hs = [], []
    for e in es:
        n = after(e['id'])                         # an entry and the return that closes its episode are at the same distance
        d = n if e['kind'] == 'return' else max(n - 1, 0)
        if d < full_episodes:
            out.append(_entry_text(e, e.get('parts'))); mark(shown, e['id'], 'full')
        elif d < full_episodes + mid_episodes:
            mark(shown, e['id'], 'folded' if e['kind'] == 'return' else 'full' if len(NL.join(e.get('parts') or []) or e['text']) <= 600 else 'shortened')
            if e['kind'] == 'return':
                f = mem.fold(e['id']) or {}
                summary = '; '.join(x for x in [f.get('done'), ('changed: ' + (f['changed'] if isinstance(f['changed'], str) else ', '.join(f['changed']))) if f.get('changed') else '',
                                                  ('open: ' + '; '.join(f['open'])) if f.get('open') else ''] if x)
                out.append(f"[#{e['id']} sub conversation, folded] {summary or e['text'][:300]}")
            else:
                body = NL.join(e.get('parts') or []) or e['text']
                out.append(_entry_text(dict(e, text=body if len(body) <= 600 else body[:600] + ' ...'), None))
        else:
            f = mem.fold(e['id']) if e['kind'] == 'return' else None
            head = ((f or {}).get('done') or e['text']) if e['kind'] == 'return' else (NL.join(e.get('parts') or []) or e['text'])
            who = {'user': 'user', 'ctm': 'CTM', 'return': 'result', 'note': 'note'}.get(e['kind'], e['kind'])
            hs.append((e['id'], f"[#{e['id']} {who}] {' '.join(head.split())[:90]}"))
            out.append(None)                         # placeholder: handles are placed together, in order, before the rest
    if hs:
        lead = []
        if len(hs) > handles:
            lead.append(f"(earlier: {len(hs) - handles} entries, #{hs[0][0]} to #{hs[-handles - 1][0]}; ask for any by its number)")
            for i, _ in hs[:-handles]: mark(shown, i, 'counted')
            hs = hs[-handles:]
        for i, _ in hs: mark(shown, i, 'line')
        out = lead + [h for _, h in hs] + [x for x in out if x is not None]
    return NL.join(out) or '(nothing yet)'


def _closest(items, about, embed, k):
    """The k items closest in meaning to `about` (all of them when there are no more than k; the latest k without embed)."""
    if len(items) <= k: return items
    if not embed or not about: return items[-k:]
    import numpy as np
    v = np.array(embed([about[:2000]] + [(r.get('text') or '')[:500] for r in items]), dtype=float)
    v /= np.linalg.norm(v, axis=1, keepdims=True) + 1e-9
    keep = set(np.argsort(-(v[1:] @ v[0]))[:k].tolist())
    return [r for n, r in enumerate(items) if n in keep]


def pinned(mem, bid=None, *, about='', embed=None, k=PINNED_CLOSE, info=None):
    """Rules in force for a branch, in the user's words, rejected and withdrawn ones marked: all of the branch's own; of the works
    above it, the global ones and the objects the work touches, the k closest in meaning to the work when there are more."""
    path = mem.path(bid) if bid else []
    scene = None                                     # an object rule applies where the work mentions the object
    own, above, wide = [], [], []
    for r in mem.rules():
        sc = r.get('scope') or 'global'
        if sc.startswith('object:'):
            if embed and about: wide.append(r); continue  # chosen below by closeness in meaning to the work
            if scene is None:                        # without embeddings: where the work names the object
                scene = ' '.join([(mem.branch(b) or {}).get('working_dir', '') for b in path]
                                 + [e['text'] for b in path for e in mem.branch_entries(b, kinds=('user', 'return'))]).lower()
            if sc[7:].strip().lower() in scene: wide.append(r)
        elif sc == 'global': wide.append(r)
        elif sc == 'branch' and r.get('branch') == bid: own.append(r)
        elif sc == 'branch' and r.get('branch') in path: above.append(r)
    out = []
    ab, wd = _closest(above, about, embed, k), _closest(wide, about, embed, k)
    if info is not None:
        info.update({'own': len(own), 'above': [len(ab), len(above)], 'global and object': [len(wd), len(wide)],
                     'chosen by': 'closeness in meaning' if embed and about else 'latest', 'ids': [r['id'] for r in own + ab + wd]})
    for r in own + ab + wd:
        sc = r.get('scope') or 'global'
        mark = {'rejected': '(rejected - do not use) ', 'questioned': '(questioned by the user - verify before use) ',
                'withdrawn': '(withdrawn by the user - no longer applies) '}.get(r.get('polarity'), '')
        where = 'global' if sc == 'global' else sc if sc.startswith('object:') else f"for {r.get('branch')}"
        out.append(f"- {mark}[{r.get('type', 'constraint')}, {where}] {r.get('text', '')}")
    return NL.join(out)


def kept(mem, bid, shown=None):
    """The user's words in this work that the folds marked as still holding (requirements on the result, the object or the way
    of working) and that no later fold marked as replaced: shown in full at any distance."""
    keep, dropped = {}, set()
    for e in mem.branch_entries(bid, kinds=('return',)):
        f = mem.fold(e['id']) or {}
        for x in f.get('lasting') or []:
            if isinstance(x, dict) and x.get('text'): keep[(x.get('entry'), x['text'])] = e['at']
        for x in f.get('no_longer') or []: dropped.add(str(x).lstrip('#'))
    rows = [(ent, txt) for (ent, txt), _ in sorted(keep.items(), key=lambda kv: kv[1]) if str(ent).lstrip('#') not in dropped]
    if shown is not None:
        for ent, _ in rows: shown[str(ent).lstrip('#')] = 'kept'   # always in full, whatever its distance
    return NL.join(f"- [#{ent}] {txt}" for ent, txt in rows)


def recent(mem, n=RECENT_TURNS, before=None, shown=None):
    """The last turns of the main conversation in original text, with the branch each part went to."""
    users = mem.entries(kinds=('user',), before=before, limit=n, newest=True)
    if not users: return '(none)'
    start = users[-1]['id']
    es = [e for e in mem.entries(kinds=('user', 'ctm'), after=start - 1, before=before) if not e.get('route')]   # where it went is shown on the message
    out = []
    for e in es:
        to = sorted({a['data'].get('branch') or 'CTM' for a in mem.assignments(e['id'])}) if e['kind'] == 'user' else []
        out.append(_entry_text(e) + (f"  (went to: {', '.join(to)})" if to else '')); mark(shown, e['id'], 'recent')
    return NL.join(out)


BUILDS_ON_ENTRIES = 12   # the latest entries of a work a new one builds on (earlier returns folded)
NEAREST_ENTRIES = 4      # the latest entries of the most recently active sibling (ctm2 block 4: what new executors missed came from siblings)


def recent_of(mem, bid, n=BUILDS_ON_ENTRIES, shown=None):
    """The latest entries of another work, for a work that builds on it: the user's words in full, returns folded except the last."""
    lines = unfolded(mem, bid, full_episodes=1, shown={}).split(NL)
    out, cur = [], []
    for l in lines:                                   # entries start with "[#"; keep whole entries
        if l.startswith('[#') and cur: out.append(NL.join(cur)); cur = []
        cur.append(l)
    if cur: out.append(NL.join(cur))
    for x in out[-n:]:
        if x.startswith('[#'): mark(shown, x[2:].split()[0].rstrip(']'), 'nearby')
    return NL.join(out[-n:])


def waiting(mem):
    """What the user has been asked and not yet answered, per work: a short reply ("1 yes", "go ahead") answers one of these."""
    out = []
    relays = [e for e in mem.entries(kinds=('ctm',), newest=True, limit=400) if e.get('relay')]
    for bid, b in mem.branches().items():
        if b.get('status') != 'waiting' and not any(e.get('branch') == bid for e in relays[:60]): continue
        f = latest_fold(mem, bid) or {}
        if f.get('kind') not in ('question', 'decision', 'blocked') and b.get('status') != 'waiting': continue
        asked = next((e for e in relays if e.get('branch') == bid), None)
        out.append(f"{bid} {b.get('title', '')}: {(asked or {}).get('text') or '; '.join(f.get('open') or []) or f.get('done', '')}")
    return NL.join(out) or '(nothing)'


def path_text(mem, bid):
    return ' / '.join((mem.branch(x) or {}).get('title', x) for x in reversed(mem.path(bid)))


WORKING_AGREEMENT = '''## Working agreement
- The user's own words decide the goal and the authorization; where they say nothing, keep this work's earlier authorization and the rules still in force, without tightening or loosening them yourself. Irreversible actions (deleting data, pushing, deploying, sending messages to others) need the user's explicit authorization.
- The rules below are authoritative; earlier statements in this work's history may have been replaced. When the user's words this time differ from an earlier rule, the words this time win: follow them and say so in your reply.
- Do only what the user's words ask: no deliverables, steps or obligations of your own; what you think is needed goes into the open items of your reply.
- When information is missing, look in this context and in the files first; the scene may have changed since, so trust what you actually read.
- Keep the reply brief and complete, because it is all that is kept of your work: what you did; which files changed; how it was verified (with traces, or inferred); what you found that later work will need (locations, environment, how things work); open questions; what the user needs to decide. Put long content into documents and give their paths; in documents keep verified and unverified statements apart, with the grounds of the verified ones.'''


def sub_input_new(mem, bid, words, *, readonly=False, embed=None, shown=None):
    """The first input of a new sub conversation: the agreement, the work, its rules and what still holds of the user's words in
    it, its history unfolded, the scene, the words."""
    b = mem.branch(bid) or {}
    about = ' '.join(x for x in [b.get('title'), b.get('purpose'), words] if x)
    sibs = [s for s in mem.children(b.get('parent')) if s != bid]
    sibs = sorted(sibs, key=lambda s: -(last_activity(mem, s) or 0))[:CARD_SIBLINGS]
    rules_info = {}
    secs = [('Working agreement', WORKING_AGREEMENT + (NL + '- This is a read-only question: only answer it; change no file, configuration or external state.' if readonly else '')),
            ('The work', NL.join(['## The work', f"Work: {path_text(mem, bid)}", f"Purpose: {b.get('purpose', '')}", f"Working directory: {b.get('working_dir', '')}"])),
            ('Rules in force', '## Rules in force (the user\'s words; newer ones replaced older ones)' + NL + (pinned(mem, bid, about=about, embed=embed, info=rules_info) or '- (none)'))]
    k = kept(mem, bid, shown)
    if k: secs.append(('Still holds', "## What you asked earlier in this work that still holds (your words)" + NL + k))
    secs.append(('This work so far', "## This work so far (oldest first; folded parts can be asked for by their #number)" + NL + unfolded(mem, bid, shown=shown)))
    if b.get('builds_on'):
        secs.append(('Builds on', "## Works this one builds on (their latest; their rules do not apply here unless listed above)" + NL
                     + NL.join(card(mem, u) + NL + recent_of(mem, u, shown=shown) for u in b.get('builds_on') or [] if mem.branch(u))))
    secs.append(('Works around', '## Works around it (their rules do not apply here)' + NL + (NL.join(card(mem, s) for s in sibs) or '- (none)')))
    if sibs and sibs[0] not in (b.get('builds_on') or []):
        secs.append(('Nearest work', '## The work done just before, next to this one (its latest; the user often goes on from it)' + NL
                     + recent_of(mem, sibs[0], NEAREST_ENTRIES, shown=shown)))
    secs.append(('Recent conversation', '## The latest turns of the conversation (original text; they may belong to other works - only to understand the words below)'
                 + NL + recent(mem, shown=shown)))
    secs.append(("The user's words", "## The user's words this time" + NL + words))
    if shown is not None:
        shown['_sections'] = [{'name': n, 'chars': len(x)} for n, x in secs]
        shown['_rules'] = {k_: v_ for k_, v_ in rules_info.items() if k_ != 'ids'}
        if sibs: shown['_around'] = {'cards': len(sibs), 'nearest': sibs[0]}
    return NL.join(x for _, x in secs)


def sub_forward(mem, sid, words, *, embed=None, shown=None):
    """What a reused sub conversation receives: the words, the rules pinned since its last input, and what was said in the
    main conversation since then (for understanding the words only)."""
    s = mem.sub(sid) or {}
    parts = ["## The user's new words for this work", words]
    if s.get('notices'): parts += ['## Corrections since your last input', NL.join(f'- {n}' for n in s['notices'])]
    changed = mem.db.execute("select 1 from facts where id > ? and (kind='rule' or (kind='retract' and data like '%\"kind\": \"rule\"%')) limit 1",
                             (s.get('rules_seen', 0),)).fetchone()
    if changed:                                   # set, replaced, withdrawn or restored since: the whole current set, which wins
        parts += ['## The rules have changed since your last input; these are the rules in force now (they win over earlier ones)',
                  pinned(mem, s.get('branch'), about=words, embed=embed) or '- (none: earlier rules no longer apply)']
    other = [e for e in mem.entries(kinds=('user', 'ctm'), after=s.get('seen', 0)) if not e.get('route')
             and not any(a['data'].get('branch') == s.get('branch') for a in mem.assignments(e['id']))][-RECENT_TURNS:]
    if other:
        parts += ['## Said in the conversation since your last input (other works; only to understand the words above)',
                  NL.join(_entry_text(e) for e in other)]
        for e in other: mark(shown, e['id'], 'recent')
    if shown is not None:
        names = {"## The user's new words for this work": "The user's words", '## Corrections since your last input': 'Corrections',
                 '## The rules have changed since your last input; these are the rules in force now (they win over earlier ones)': 'Rules in force (changed)',
                 '## Said in the conversation since your last input (other works; only to understand the words above)': 'Said elsewhere since'}
        shown['_sections'] = [{'name': names.get(parts[n], parts[n]), 'chars': len(parts[n]) + len(parts[n + 1])} for n in range(0, len(parts) - 1, 2)]
        shown['_continues'] = sid
    return NL.join(parts)
