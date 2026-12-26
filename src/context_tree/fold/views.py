"""Views assembled by code for one call (docs/fold-design.md, section 4); nothing here is stored as memory.

The memory part of every view is a cut by recall (recall.py). Holds are never folded away: every hold scoped to a node on the
focus's path or to the root, and the object holds closest in meaning when there are many, always in the user's words.
"""
import time

from . import recall as R

NL = '\n'
RECENT_TURNS = 6          # turns of the main conversation given in original text, whatever node they belong to
OBJECT_HOLDS = 20         # object holds: the closest in meaning to the focus when there are more
PATH_HOLDS = 30           # holds on the path: all of them up to this many; beyond it (imported histories hold hundreds), the
                          # closest in meaning to the work at hand and the latest, and the reader is told how many more there are
LATEST_HOLDS = 10
PLACE_CANDIDATES = 12     # nodes shown to place a message (with their paths), beyond the focus and its path
KNOWLEDGE_TOP = 2         # compiled knowledge pages included in a new executor's input (closest in meaning)
KNOWLEDGE_SIM = 0.28      # minimum cosine similarity for a knowledge page to be recalled into a context
KNOWLEDGE_FULL = 4500     # pages up to this length are given in full; longer ones as summary + headings (ask [[slug]] for full)


def ago(t, now=None):
    s = max(0, (now or time.time()) - (t or 0))
    return f'{int(s // 60)} min ago' if s < 3600 else f'{s / 3600:.1f} h ago' if s < 86400 else f'{s / 86400:.1f} days ago'


# ---- holds ----------------------------------------------------------------------------------------------------------------
def _closest_holds(hs, about, embed, k):
    if len(hs) <= k: return hs
    if not (embed and about): return hs[-k:]
    import numpy as np
    v = np.array(embed([about[:2000]] + [(h.get('text') or '')[:500] for h in hs]), dtype=float)
    v /= np.linalg.norm(v, axis=1, keepdims=True) + 1e-9
    keep = set(np.argsort(-(v[1:] @ v[0]))[:k].tolist())
    return [h for n, h in enumerate(hs) if n in keep]


def holds_for(mem, nid=None, *, about='', embed=None, k=OBJECT_HOLDS, info=None, limit=PATH_HOLDS):
    """The holds that apply at a node: the root's and those of every node on its path - all of them up to `limit`, beyond it the
    latest and those closest in meaning to `about` - and object holds (the k closest in meaning when there are more)."""
    path = set(mem.path(nid)) if nid else set()
    on_path, objects = [], []
    for h in mem.holds():
        sc = h.get('scope') or 'root'
        if sc.startswith('object:'): objects.append(h)
        elif sc == 'root' or h.get('node') in path: on_path.append(h)
    chosen = _closest_holds(objects, about, embed, k)
    given = on_path
    if len(on_path) > limit:
        latest = on_path[-LATEST_HOLDS:]
        near = _closest_holds(on_path[:-LATEST_HOLDS], about, embed, limit - LATEST_HOLDS)
        keep = {h['id'] for h in latest + near}
        given = [h for h in on_path if h['id'] in keep]
    if info is not None:
        info.update({'on the path': [len(given), len(on_path)], 'objects': [len(chosen), len(objects)],
                     'chosen by': 'all' if len(on_path) <= limit and len(objects) <= k else 'closeness in meaning and the latest' if embed and about else 'the latest',
                     'ids': [h['id'] for h in given + chosen], 'left out': len(on_path) - len(given)})
        if len(on_path) > limit: mem.use('holds-cut', 'holds on the path cut', why=f'{nid}: {len(given)} of {len(on_path)} given')
    return given + chosen


def holds_text(mem, hs, left_out=0):
    out = []
    for h in hs:
        sc = h.get('scope') or 'root'
        flag = {'rejected': '(rejected - do not use) ', 'questioned': '(questioned by the user - verify before use) ',
                'withdrawn': '(withdrawn by the user - no longer applies) '}.get(h.get('polarity'), '')
        where = 'everywhere' if sc == 'root' else sc if sc.startswith('object:') else f"for {h.get('node')} {(mem.node(h.get('node')) or {}).get('title', '')}"
        out.append(f"- [{h['id']}] {flag}({h.get('type', 'constraint')}, {where}) {h.get('text', '')}")
    if left_out:
        out.append(f"- ({left_out} more recorded on this work's path, less close to what you are doing now; if you need what the user "
                   f"said about a topic, ask: NEED: holds about <topic>)")
    return NL.join(out)


# ---- the conversation -------------------------------------------------------------------------------------------------------
def recent(mem, n=RECENT_TURNS, before=None, shown=None):
    """The last turns of the main conversation in original text, with the node each part went to."""
    users = mem.entries(kinds=('user',), before=before, limit=n, newest=True)
    if not users: return '(none)'
    start = users[-1]['id']
    es = [e for e in mem.entries(kinds=('user', 'ctm'), after=start - 1, before=before) if not e.get('route')]
    out = []
    for e in es:
        to = sorted({p['data'].get('node') or 'CTM' for p in mem.places(e['id'])}) if e['kind'] == 'user' else []
        out.append(R.entry_full(mem, e) + (f"  (went to: {', '.join(to)})" if to else '')); R.mark(shown, f"#{e['id']}", 'recent')
    return NL.join(out)


def waiting(mem):
    """What the user has been asked and not yet answered, per node: a short reply ("1 yes", "go ahead") answers one of these."""
    out = []
    relays = [e for e in mem.entries(kinds=('ctm',), newest=True, limit=400) if e.get('relay')]
    for nid, n in mem.nodes().items():
        if n.get('status') != 'waiting': continue
        asked = next((e for e in relays if e.get('node') == nid), None)
        out.append(f"{nid} {n.get('title', '')}: {(asked or {}).get('text') or ''}")
    return NL.join(out) or '(nothing)'


# ---- placing a message ---------------------------------------------------------------------------------------------------------
def overview(mem, text, *, focus=None, embed=None, unfold=(), now=None, params=None):
    """What *place* sees: the nodes the message and the recent conversation call up, with their paths and folded forms; the
    focus and its path; the nodes it asked to see inside."""
    cue = text + NL + NL.join(e['text'] for e in mem.entries(kinds=('user',), newest=True, limit=3))
    r = R.Recall(mem, focus=focus, cue=cue, embed=embed, params=params)
    shown = set()
    out = []
    if focus and mem.node(focus):
        out.append(f"(the last focus) {R.path_text(mem, focus)}")
        out.append(R.folded(mem, focus)); shown.update(mem.path(focus))
    for nid, _ in r.points(exclude=shown, k=PLACE_CANDIDATES):
        n = mem.node(nid) or {}
        last = mem.last_entry_at(nid)
        out.append(f"(under {R.path_text(mem, n.get('parent')) if n.get('parent') else 'the top'}; last active {ago(last, now) if last else 'never'})")
        out.append(R.folded(mem, nid)); shown.add(nid)
    tops = [k for k in mem.child_nodes(None) if k not in shown and (mem.node(k) or {}).get('status') != 'merged']
    if tops:
        out.append('(other top-level nodes, one line each)')
        out += [R.node_line(mem, k) for k in sorted(tops, key=lambda k: -(mem.last_entry_at(k) or 0))[:3 * R.SPAN]]
    for x in unfold:
        if mem.node(x):
            out.append(f'(inside {x}, as asked)')
            out.append(R.unfold_on_request(mem, [x], source='place'))
    return NL.join(out) or '(nothing yet: no work recorded)'


# ---- compiled knowledge pages -----------------------------------------------------------------------------------------------
def _page_card_text(p):
    return ' '.join(x for x in [p.get('title'), p.get('when_to_read'), ' '.join(p.get('cues') or []), p.get('summary')] if x)


def knowledge_for(mem, cue, *, embed=None, k=KNOWLEDGE_TOP, min_sim=KNOWLEDGE_SIM, info=None):
    """Compiled knowledge pages closest in meaning to `cue` (embeddings; without embeddings, the k most recently updated —
    no keyword fallbacks)."""
    pages = mem.pages()
    if not pages: return []
    items = sorted(pages.values(), key=lambda p: -(p.get('at') or 0))
    if embed and cue and cue.strip():
        import numpy as np
        v = np.array(embed([cue[:2000]] + [_page_card_text(p)[:1200] for p in items]), dtype=float)
        v /= np.linalg.norm(v, axis=1, keepdims=True) + 1e-9
        sims = (v[1:] @ v[0]).tolist()
        ranked = sorted(zip(sims, items), key=lambda x: -x[0])
        chosen = [p for s, p in ranked if s >= min_sim][:k]
    else:
        chosen = items[:k]
    if info is not None:
        info.update({'given': len(chosen), 'total': len(items),
                     'chosen by': 'closeness in meaning' if embed and cue and cue.strip() else 'latest',
                     'slugs': [p['slug'] for p in chosen]})
    return chosen


def knowledge_text(chosen, *, all_pages=None, full_limit=KNOWLEDGE_FULL):
    """Render selected knowledge pages (full when compact, else summary + headings) plus a one-line directory of other pages."""
    out = []
    chosen_slugs = {p['slug'] for p in chosen}
    for p in chosen:
        md = p.get('markdown') or ''
        if full_limit is None or len(md) <= full_limit:
            out.append(f"### [[{p['slug']}]] {p.get('title') or p['slug']}" + NL + md)
        else:
            heads = [l.strip() for l in md.splitlines() if l.startswith('## ')]
            out.append(NL.join([
                f"### [[{p['slug']}]] {p.get('title') or p['slug']} (summary; {len(md):,} chars — ask NEED: [[{p['slug']}]] for full text)",
                f"When to read: {p.get('when_to_read') or ''}",
                p.get('summary') or '',
                *(["Sections: " + ' | '.join(h[3:] for h in heads)] if heads else []),
            ]))
    others = [p for s, p in sorted((all_pages or {}).items()) if s not in chosen_slugs]
    if others:
        out.append('Other available knowledge pages (ask NEED: [[slug]] if relevant): ' +
                   '; '.join(f"[[{p['slug']}]] {p.get('title') or p['slug']}" for p in others[:30]))
    return NL.join(out)


# ---- what an executor receives ---------------------------------------------------------------------------------------------------
WORKING_AGREEMENT = '''## Working agreement
- The user's own words decide the goal and the authorization; where they say nothing, keep this work's earlier authorization and what still holds, without tightening or loosening it yourself. Irreversible actions (deleting data, pushing, deploying, sending messages to others) need the user's explicit authorization.
- What holds (below) is authoritative; earlier statements in the memory may have been replaced. When the user's words this time differ from something that holds, the words this time win: follow them and say so in your reply.
- Do only what the user's words ask: no deliverables, steps or obligations of your own; what you think is needed goes into the open items of your reply.
- The memory below is folded: parts appear as their folded form or one line, with ids like [N12], [#345], or knowledge pages [[slug]]. When you need what is inside one, first look in the files; if it is only in the memory, end your reply with a line "NEED: N12, #345, [[slug]] - what you are looking for" and CTM gives it to you.
- When information is missing, look in this context and in the files first; the scene may have changed since, so trust what you actually read.
- Keep the reply brief and complete, because it is all that is kept of your work: what you did; which files changed; how it was verified (with traces, or inferred); what you found that later work will need (locations, environment, how things work); open questions; what the user needs to decide. Put long content into documents and give their paths; in documents keep verified and unverified statements apart, with the grounds of the verified ones.'''

READONLY = '- This is a read-only question: only answer it; change no file, configuration or external state.'


def input_new(mem, nid, words, *, readonly=False, embed=None, shown=None, params=None):
    """The first input of a new executor: the agreement, the work and its path, what holds, relevant knowledge pages, the memory
    (a cut around the node), the recent conversation, the words."""
    n = mem.node(nid) or {}
    cue = ' '.join(x for x in [n.get('title'), n.get('purpose'), words] if x)
    r = R.Recall(mem, focus=nid, cue=cue, embed=embed, params=params)
    info, kinfo = {}, {}
    hs = holds_for(mem, nid, about=cue, embed=embed, info=info)
    all_pages = mem.pages()
    kpages = knowledge_for(mem, cue, embed=embed, info=kinfo) if all_pages else []
    wd = next(((mem.node(x) or {}).get('working_dir') for x in mem.path(nid) if (mem.node(x) or {}).get('working_dir')), '')
    secs = [('Working agreement', WORKING_AGREEMENT + (NL + READONLY if readonly else '')),
            ('The work', NL.join(['## The work', f"Work: {R.path_text(mem, nid)}", f"Purpose: {n.get('purpose', '')}", f"Working directory: {wd}"])),
            ('What holds', "## What holds (the user's words; newer ones replaced older ones)" + NL + (holds_text(mem, hs, info.get('left out', 0)) or '- (nothing recorded)'))]
    if all_pages:
        secs.append(('Knowledge', '## Relevant knowledge pages (compiled from past work; ask NEED: [[slug]] for full text)' + NL +
                     knowledge_text(kpages, all_pages=all_pages)))
    secs += [('Memory', '## Memory (folded; ask for any [N..] or [#..] you need)' + NL + R.cut(mem, nid, r, shown=shown)),
             ('Recent conversation', '## The latest turns of the conversation (original text; they may belong to other works - only to understand the words below)'
              + NL + recent(mem, shown=shown)),
             ("The user's words", "## The user's words this time" + NL + words)]
    if shown is not None:
        for h in info.get('ids') or []: shown[h] = 'hold'
        for p in kpages: shown[f"K:{p['slug']}"] = 'knowledge' if len(p.get('markdown') or '') <= KNOWLEDGE_FULL else 'short'
        shown['_sections'] = [{'name': nm, 'chars': len(x)} for nm, x in secs]
        shown['_holds'] = {k: v for k, v in info.items() if k != 'ids'}
        if kinfo: shown['_knowledge'] = {k: v for k, v in kinfo.items() if k != 'slugs'}
    return NL.join(x for _, x in secs)


def input_forward(mem, sid, words, *, embed=None, shown=None):
    """What a continuing executor receives: the words, what holds when it changed since its last input, corrections, and what was
    said in the main conversation since then (for understanding the words only)."""
    s = mem.sub(sid) or {}
    nid = s.get('node')
    parts = ["## The user's new words for this work", words]
    if s.get('notices'): parts += ['## Corrections since your last input', NL.join(f'- {x}' for x in s['notices'])]
    changed = mem.db.execute("select 1 from facts where id > ? and (kind='hold' or (kind='retract' and data like '%\"kind\": \"hold\"%')) limit 1",
                             (s.get('holds_seen', 0),)).fetchone()
    if changed:                                   # set, replaced, withdrawn or restored since: the whole current set, which wins
        info = {}
        hs = holds_for(mem, nid, about=words, embed=embed, info=info)
        parts += ['## What holds has changed since your last input; this is what holds now (it wins over earlier statements)',
                  holds_text(mem, hs, info.get('left out', 0)) or '- (nothing: earlier statements no longer apply)']
        if shown is not None:
            for h in hs: shown[h['id']] = 'hold'
    here = set(mem.subtree(nid)) if nid else set()
    other = [e for e in mem.entries(kinds=('user', 'ctm'), after=s.get('seen', 0)) if not e.get('route')
             and not any(p['data'].get('node') in here for p in mem.places(e['id']))][-RECENT_TURNS:]
    if other:
        parts += ['## Said in the conversation since your last input (other works; only to understand the words above)',
                  NL.join(R.entry_full(mem, e) for e in other)]
        for e in other: R.mark(shown, f"#{e['id']}", 'recent')
    if shown is not None:
        shown['_sections'] = [{'name': parts[i].lstrip('# ').split(' (')[0].split(';')[0], 'chars': len(parts[i]) + len(parts[i + 1])}
                              for i in range(0, len(parts) - 1, 2)]
        shown['_continues'] = sid
    return NL.join(parts)
