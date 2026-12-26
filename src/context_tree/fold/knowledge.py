"""Offline knowledge consolidation ("dreaming") and living knowledge pages (docs/fold-design.md, 3.7 and 5.4).

The fold tree is work-oriented (episodic); knowledge pages are a second, subject-oriented index over the exact same append-only
record. Pages live as `page` facts in SQLite (versioned, as-of readable, undoable as a batch) and are mirrored to plain Markdown
files under `<root>/knowledge/` (`<slug>.md`, `index.md`, `log.md`). Deleting any file or retracting any page fact loses no
record: everything can be rebuilt from the record and the fold tree.

Four offline steps, never on the user's waiting path:
  1. Plan   - route unconsolidated leaf-folded work nodes to pages (create, update, or split an oversized page; skip chores)
  2. Compile - rewrite each target page in parallel (extends vs updates, provenance [N..]/[H..], authority [user]/[verified]/
               [reported], absolute dates, Superseded / History for overturned designs, no process noise)
  3. Lint   - check across pages for contradictions, overlap, residual relative times, and uncited claims
  4. Patch  - targeted repair only for pages flagged by Lint with high/medium contradictions or temporal issues

Model: `gpt-6.1-sol` (authorized for this offline role on 2026-12-26 after blind comparison against `gemini-4-neon` and
`gemini-4-carbon`; docs/fold-design.md 8b).

CLI (resumable: commits after each batch):
  python -m context_tree.fold.knowledge --root <directory> [--threads 6] [--batch-size 32] [--max-batches N] [--model <name>]
"""
import argparse
import datetime
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from context_tree.ctm2 import model as MD

from . import judge as J
from .memory import Memory

NL = '\n'
DREAM_MODEL = 'gpt-6.1-sol'
DREAM_EFFORT = 'medium'
DREAM_BATCH = 32         # unconsolidated leaf-folded nodes processed per dream pass
DREAM_AFTER = 6          # background trigger threshold in FoldApp (unconsolidated node folds)
SPLIT_HINT_CHARS = 9000  # hint to Plan that a growing page may be split into two focused pages

PLAN_PROMPT = '''You are the offline knowledge consolidator ("dreaming" pass) of a personal assistant (CTM-Fold).
CTM-Fold already keeps a work tree organized by tasks and time. That tree is good for continuing one work,
but durable knowledge about the same system, service, protocol, module, data source, or recurring practice gets
scattered across many finished works over months. Your job is to maintain a small, clean set of living
knowledge pages (a compiled wiki) organized by durable subjects — systems, architectures, protocols, billing/ops
mechanisms, environments, or cross-work practices — so future agents and answers get the current, settled picture
in one place without stitching together dozens of old works.

You receive:
- `existing_pages`: the current knowledge index (slug, title, scope/when_to_read, summary, chars). Empty on the first pass.
- `new_works`: a batch of folded work nodes with their time span, path in the work tree, identity, cues, and user-hold counts.

How your plan is used: for each page you create, update or split, a separate compile step will read the current page (or
parent page when splitting) plus ONLY the work nodes you assign to it, and write that page.

What each error costs:
- Creating too many narrow pages (one page per task) reproduces the work tree instead of synthesizing across works:
  knowledge stays fragmented and future readers have to open many pages.
- Creating overly broad catch-all pages makes pages bloat past ~9,000 characters and mix distinct sub-systems, slowing
  lookup and causing compilation truncation. When an existing page is already large (above ~9,000 chars) and the new works
  introduce a distinct durable sub-subject, split that sub-subject out into its own page (`action: "split"`, naming
  `split_from`) rather than piling everything into one giant page.
- Assigning a work node to the wrong page pollutes that page; missing an assignment leaves that page stale when a later
  work changed or overturned an earlier design.
- Keeping pure one-off operational chores (cloning a repo, switching a login, checking a single commit status, triggering
  a one-time deploy, deleting temporary files) as knowledge clutters the wiki with transient logs. Skip those.

Guidelines for page boundaries:
- Prefer updating an existing page over creating a near-duplicate page.
- A work node may contribute to 1 or 2 pages when it genuinely updates two distinct durable subjects; do not spray one node
  across many pages.
- Choose concise, stable ASCII slugs (lowercase kebab-case, e.g. `service-architecture`, `billing-and-meters`).
- Write titles, scopes, and analysis in the user's language.

Analyze first: what durable subjects appear across these works, how they map to existing pages, whether any oversized page
should split out a distinct sub-subject, which works overturn earlier designs, and which works are one-off chores to skip.

Return JSON:
{"analysis": "your reasoning first",
 "pages": [{"slug": "ascii-kebab-slug",
            "action": "create | update | split",
            "split_from": "existing slug when action is split, else empty",
            "title": "clear page title in the user's language",
            "when_to_read": "one sentence: when a future agent or query should open this page",
            "nodes": ["N12", "N34"],
            "focus": "what specifically this batch adds, extends, updates or splits onto this page"}],
 "skipped": [{"node": "N99", "why": "brief reason why it has no durable cross-work knowledge"}]}'''

COMPILE_PROMPT = '''You compile or incrementally update ONE living knowledge page for a personal assistant (CTM-Fold).
The original conversation record and work tree are primary and stay unchanged; this page is a derived, rebuildable
knowledge view over them.

How this page is used: future coding agents starting work on this subject, and CTM answering the user's questions,
will read this page to know what currently holds, how the system works, what the user requires or rejected, and
what pitfalls were already discovered.

What each error costs:
1. Fabricating facts or citing IDs not present in the input misleads future agents silently — the worst error.
   ONLY cite node IDs (`[N..]`) and hold IDs (`[H..]`) that actually appear in the input or in `existing_markdown`.
2. Blurring authority, verification, and merge/deploy state:
   - `[user]` marks the user's own decisions, requirements, constraints or rejections (highest authority; never overridden by
     an agent's report).
   - `[verified]` marks findings backed by actual tests, commands, Kusto/live queries or tool runs.
   - `[reported]` marks an agent's self-reported statements or unverified claims.
   - Never equate "CI passed", "main merged into PR branch", or "PR submitted" with "merged to main"; never equate "code
     merged" with "deployed to production". State the exact verified boundary.
3. Confusing `extends` with `updates`:
   - `extends`: new work adds details, options, or new facts that coexist with existing ones — keep both.
   - `updates`: new work changes, corrects, or overturns an earlier design, config, query, or decision — update the current
     section to state ONLY the newest settled truth, and move the replaced statement into `## Superseded / History` with the
     absolute date (`YYYY-MM-DD`) and what replaced it. Never leave an overturned design or deleted config inside current sections.
4. Temporal rot: never leave relative dates ("yesterday", "last week", "past 24 hours", "近90天") unanchored; always use
   absolute dates (`YYYY-MM-DD`) from the work spans provided.
5. Bloating the page with process diary noise: future agents do NOT need PR review thread IDs, temporary local worktree
   folder names, intermediate commit hashes, or step-by-step debugging chronicles. Keep the page crisp and scannable
   (aim for roughly 3,000–8,000 characters): retain durable architecture, contracts, configs, user decisions/rejections,
   verified pitfalls, current open items, and concise superseded history.

You receive:
- `page`: target slug, title, when_to_read, action (`create | update | split`), and the focus for this pass.
- `existing_markdown`: the current page text (or source page text if `action` is `split`; empty when creating fresh).
- `all_pages_index`: the slugs and titles of all pages in this wiki, so you can link related pages as `[[slug]]`.
- `work_nodes`: the assigned work nodes (with exact dates `YYYY-MM-DD`, path, folded identity, cues, holds_now, open,
  and the user's holds `[H..]` attached to that node).

Format of `markdown` (write in the user's language, keeping technical identifiers/paths/code in original English):
- Start with `# <Title>` and a 1–2 sentence overview (what this subject covers and when to consult it).
- Organize by clear sub-topics (NOT chronological work-by-work logs): current architecture/design/contracts/configs,
  user decisions & rejected approaches, verified findings & pitfalls, still-open items, related pages (`[[slug]]`),
  and `## Superseded / History` (when any earlier design/config/decision was replaced).
- Every concrete bullet/claim MUST end with its authority/verification tag and real source IDs, e.g.
  `... [user, H123, N10]` or `... [verified, N41]` or `... [reported, N140]`.

Analyze first: compare the new work nodes (in date order) against `existing_markdown`; list every `extends` and
every `updates` (what old claim is overturned and by which newer node/hold), which old open items are now closed,
and what transient process noise to omit.

Return JSON:
{"analysis": "your comparison of existing page vs new nodes, noting extends, updates and trimmed noise first",
 "title": "page title",
 "when_to_read": "one sentence on when to consult this page",
 "summary": "2-3 sentences summarizing the current settled knowledge on this page (for index.md)",
 "cues": ["key entities, services, files, APIs, terms for recall"],
 "changes": [{"kind": "add | extends | updates", "what": "concise description of change", "sources": ["N..", "H.."]}],
 "markdown": "the complete updated Markdown page"}'''

LINT_PROMPT = '''You lint a compiled personal knowledge wiki for consistency and health.
You receive `index` (the page directory) and `pages` (each page's full Markdown).

Because pages are compiled independently, the most common real defect is cross-page staleness: a newer work updated page A
(e.g. a feature landed, a CLI flag was renamed, an earlier limitation was lifted) while page B still states the old fact as
current. Check for four classes of real defects (do not nitpick style):
1. Cross-page contradictions: page A states something as current that page B shows was overturned, lifted or replaced.
2. Duplicate / overlapping pages or duplicated long subsections that should stay on one canonical page and link via `[[slug]]`.
3. Temporal rot: unanchored relative time expressions ("昨天", "上周", "最近24小时", "近90天", "yesterday", "last week").
4. Provenance / authority issues: substantive claims lacking `[N..]`/`[H..]` citations, or unmerged/unverified items stated as live.

Analyze first, then list concrete issues with exact page slugs, which page holds the newer/authoritative state, and exact fix.

Return JSON:
{"analysis": "...",
 "issues": [{"severity": "high | medium | low",
             "kind": "contradiction | overlap | relative_time | provenance",
             "pages": ["slug_to_fix", "authoritative_slug"],
             "fix_slug": "the single page slug that should be patched",
             "detail": "specific contradiction/issue, quoting both sides, and the exact correction needed"}],
 "healthy_summary": "one sentence overall assessment"}'''

PATCH_PROMPT = '''You apply a targeted consistency patch to ONE knowledge page after a cross-page lint found stale or
contradictory statements.

Do NOT rewrite the whole page from scratch and do NOT drop unrelated facts or citations. Fix ONLY the reported issues
(narrowing an outdated blanket claim, updating a stale current statement to match the newer authoritative page and moving
the replaced statement to `## Superseded / History`, anchoring a relative date, or deduplicating by linking `[[slug]]`).
Preserve all existing valid `[N..]` / `[H..]` citations and `[user]` / `[verified]` / `[reported]` tags; cite only IDs
present in `current_markdown` or `reference_pages`.

Return JSON:
{"analysis": "what exact lines are stale/contradictory and how to patch them minimally",
 "summary": "updated 2-3 sentence summary (or unchanged)",
 "markdown": "the patched complete Markdown page"}'''


def _slug(s):
    return re.sub(r'[^a-z0-9-]+', '-', (s or '').lower()).strip('-') or 'page'


def _fmt_date(ts):
    return datetime.datetime.fromtimestamp(ts).strftime('%Y-%m-%d') if ts else 'unknown'


def _ask(system, payload, *, model, effort, max_out, role):
    """Call through judge.ask (so offline tests stubbing judge.ask cover knowledge consolidation too)."""
    if J.ask is MD.ask:
        return MD.ask(system, payload, model=model, effort=effort, max_out=max_out, role=role, allow_sol=True)
    return J.ask(system, payload, model=model, effort=effort, max_out=max_out, role=role)


# ---- Selecting unconsolidated work nodes ------------------------------------------------------------------------------------

def unconsolidated(mem):
    """Leaf-most folded work nodes whose current fold fact has not been consolidated yet, oldest first."""
    cursor = mem.dream_cursor()
    ns = mem.nodes()
    folded = {k: mem.fold(k) for k, n in ns.items() if n.get('status') != 'merged' and mem.fold(k)}
    if not folded: return []
    # Prefer leaf-most folded nodes so parent roll-up folds do not duplicate their already-folded children
    has_folded_child = set()
    for k in folded:
        for anc in mem.path(k)[1:]:
            if anc in folded: has_folded_child.add(anc)
    holds_by_node = {}
    for h in mem.holds():
        if h.get('node'): holds_by_node.setdefault(h['node'], []).append(h)

    out = []
    for k, f in folded.items():
        if k in has_folded_child: continue
        if cursor.get(k) == f.get('fact'): continue
        t1 = mem.first_at(k) or f.get('at') or 0
        t2 = mem.last_entry_at(k) or t1
        path = ' / '.join((ns.get(a) or {}).get('title') or a for a in reversed(mem.path(k)))
        out.append({
            'id': k,
            'fold_fact': f.get('fact'),
            'path': path,
            'title': ns[k].get('title') or k,
            'working_dir': ns[k].get('working_dir') or '',
            'start_ts': t1,
            'end_ts': t2,
            'span': f'{_fmt_date(t1)}..{_fmt_date(t2)}',
            'fold': {
                'identity': f.get('identity') or ns[k].get('purpose') or '',
                'cues': (f.get('cues') or [])[:25],
                'holds_now': f.get('holds_now') or [],
                'state': f.get('state') or ns[k].get('status') or '',
                'open': f.get('open') or [],
            },
            'user_holds': [
                {'id': h['id'], 'type': h.get('type'), 'polarity': h.get('polarity'),
                 'date': _fmt_date(h.get('at')), 'text': h.get('text') or ''}
                for h in holds_by_node.get(k, [])
            ],
        })
    out.sort(key=lambda w: (w['end_ts'], w['start_ts'], w['id']))
    return out


def _plan_works(works):
    return [{
        'id': w['id'], 'span': w['span'], 'path': w['path'], 'title': w['title'],
        'identity': w['fold']['identity'][:350], 'cues': w['fold']['cues'][:12],
        'holds_now_count': len(w['fold']['holds_now']), 'user_holds_count': len(w['user_holds']),
    } for w in works]


def _compile_works(works, max_holds=20):
    out = []
    for w in sorted(works, key=lambda x: (x['end_ts'], x['id'])):
        hs = w['user_holds']
        if len(hs) > max_holds:
            pri = [h for h in hs if h['type'] in ('decision', 'constraint')]
            rest = [h for h in hs if h['type'] not in ('decision', 'constraint')]
            hs = pri[-max_holds:] if len(pri) >= max_holds else pri + rest[-(max_holds - len(pri)):]
        out.append({
            'id': w['id'], 'span': w['span'], 'path': w['path'], 'title': w['title'],
            'working_dir': w['working_dir'], 'identity': w['fold']['identity'], 'cues': w['fold']['cues'],
            'holds_now': w['fold']['holds_now'], 'state': w['fold']['state'], 'open': w['fold']['open'],
            'user_holds': hs,
        })
    return out


# ---- Disk mirror (derived view under <root>/knowledge/) ---------------------------------------------------------------------

def render_index(pages):
    lines = ['# Knowledge Base Index', '']
    for slug in sorted(pages):
        p = pages[slug]
        dt = _fmt_date(p.get('at'))
        lines.append(f"- [[{slug}]] **{p.get('title') or slug}** (updated {dt}; {len(p.get('sources') or [])} sources) — {p.get('when_to_read') or ''}")
        if p.get('summary'): lines.append(f"  {p['summary']}")
        if p.get('cues'): lines.append(f"  cues: {', '.join((p['cues'] or [])[:15])}")
    return NL.join(lines) + NL


def sync_files(mem, root, *, log_entry=None):
    """Mirror all current active `page` facts to `<root>/knowledge/*.md` and `index.md` (pure derived view)."""
    if not root: return
    kdir = Path(root) / 'knowledge'
    kdir.mkdir(parents=True, exist_ok=True)
    pages = mem.pages()
    keep = {'index.md', 'log.md'}
    for slug, p in pages.items():
        fn = f'{slug}.md'
        keep.add(fn)
        (kdir / fn).write_text(p.get('markdown') or '', encoding='utf-8')
    (kdir / 'index.md').write_text(render_index(pages), encoding='utf-8')
    for old in kdir.glob('*.md'):
        if old.name not in keep:
            try: old.unlink()
            except OSError: pass
    if log_entry:
        logf = kdir / 'log.md'
        if not logf.exists(): logf.write_text('# Knowledge Consolidation Log\n\n', encoding='utf-8')
        with open(logf, 'a', encoding='utf-8') as fh:
            fh.write(log_entry.rstrip() + '\n')


# ---- Consolidation pass (Plan -> Compile -> Lint -> Patch) ------------------------------------------------------------------

def run_pass(mem, works, *, root=None, model=DREAM_MODEL, effort=DREAM_EFFORT, threads=4,
             run_lint=True, call=None, log=lambda s: None, at=None):
    """Run one offline consolidation pass over `works`.
    `call(fn)` runs memory reads/writes (the app passes its worker `app.call` so model calls never block the worker).
    Returns a summary dict."""
    call = call or (lambda fn: fn())
    if not works: return {'works': 0, 'pages': [], 'skipped': [], 'lint_issues': 0, 'patched': [], 'errors': []}
    by_id = {w['id']: w for w in works}
    t0 = time.time()

    existing = call(lambda: mem.pages())
    plan_payload = {
        'existing_pages': [
            {'slug': s, 'title': p.get('title') or s, 'when_to_read': p.get('when_to_read') or '',
             'summary': p.get('summary') or '', 'chars': len(p.get('markdown') or ''),
             'oversized_hint': len(p.get('markdown') or '') >= SPLIT_HINT_CHARS}
            for s, p in sorted(existing.items())
        ],
        'new_works': _plan_works(works),
    }
    plan_out, _ = _ask(PLAN_PROMPT, plan_payload, model=model, effort=effort, max_out=12000, role='dream_plan')
    plan_pages = [p for p in (plan_out.get('pages') or []) if isinstance(p, dict) and p.get('slug') and p.get('nodes')]
    skipped = [s for s in (plan_out.get('skipped') or []) if isinstance(s, dict)]
    log(f'plan: {len(plan_pages)} pages, {len(skipped)} skipped (from {len(works)} works)')

    preview = {s: {'title': p.get('title') or s, 'when_to_read': p.get('when_to_read') or ''} for s, p in existing.items()}
    for p in plan_pages:
        p['slug'] = _slug(p['slug'])
        if p['slug'] not in preview:
            preview[p['slug']] = {'title': p.get('title') or p['slug'], 'when_to_read': p.get('when_to_read') or ''}
    idx_list = [{'slug': s, 'title': v['title'], 'when_to_read': v['when_to_read']} for s, v in sorted(preview.items())]

    def compile_one(p):
        slug = p['slug']
        nids = [x for x in p.get('nodes') or [] if x in by_id]
        if not nids: return slug, p, None, 'no valid node ids'
        base_slug = _slug(p.get('split_from')) if p.get('action') == 'split' and p.get('split_from') else slug
        cur_md = (existing.get(base_slug) or {}).get('markdown') or ''
        cpayload = {
            'page': {'slug': slug, 'title': p.get('title') or preview[slug]['title'],
                     'when_to_read': p.get('when_to_read') or preview[slug]['when_to_read'],
                     'action': p.get('action') or ('update' if slug in existing else 'create'),
                     'split_from': base_slug if p.get('action') == 'split' else '',
                     'focus': p.get('focus') or ''},
            'existing_markdown': cur_md,
            'all_pages_index': idx_list,
            'work_nodes': _compile_works([by_id[x] for x in nids]),
        }
        out, _ = _ask(COMPILE_PROMPT, cpayload, model=model, effort=effort, max_out=20000, role='dream_compile')
        return slug, p, out, None

    results, errors = [], []
    with ThreadPoolExecutor(max_workers=max(1, min(threads, len(plan_pages) or 1))) as ex:
        futs = {ex.submit(compile_one, p): p for p in plan_pages}
        for fut in as_completed(futs):
            p = futs[fut]
            try:
                slug, p, out, err = fut.result()
                if err or not out or not out.get('markdown'):
                    errors.append({'slug': p['slug'], 'error': err or 'empty markdown'})
                    log(f'  warn {p["slug"]}: {err or "empty markdown"}')
                else:
                    results.append((slug, p, out))
                    log(f'  compiled {slug} ({len(out["markdown"])} chars, {len(out.get("changes") or [])} changes)')
            except Exception as e:
                errors.append({'slug': p['slug'], 'error': repr(e)})
                log(f'  error {p["slug"]}: {repr(e)[:180]}')

    # Write compiled pages & advance cursor atomically in one batch (only advance nodes whose target pages succeeded)
    failed_nodes = {n for err in errors for p in plan_pages if p['slug'] == err['slug'] for n in (p.get('nodes') or [])}
    batch = Memory.new_batch()
    written = []

    def apply_compiled():
        ts = at or time.time()
        for slug, p, out in results:
            prev = mem.page(slug) or {}
            srcs = sorted(set(prev.get('sources') or []) | {x for x in (p.get('nodes') or []) if x in by_id})
            mem.set_page(slug, {
                'title': out.get('title') or p.get('title') or slug,
                'when_to_read': out.get('when_to_read') or p.get('when_to_read') or '',
                'summary': out.get('summary') or '',
                'cues': out.get('cues') or [],
                'markdown': out['markdown'],
                'sources': srcs,
                'changes': out.get('changes') or [],
                'status': 'active',
            }, source='ctm', at=ts, batch=batch)
            written.append(slug)
        cur = mem.dream_cursor()
        for w in works:
            if w['id'] not in failed_nodes and w.get('fold_fact') is not None:
                cur[w['id']] = w['fold_fact']
        mem.set_dream_cursor(cur, source='ctm', at=ts, batch=batch)
        mem.commit()
    call(apply_compiled)

    # Optional cross-page Lint + targeted Patch for high/medium contradictions or temporal rot
    lint_issues, patched = [], []
    if run_lint and written:
        all_pages = call(lambda: mem.pages())
        if len(all_pages) >= 2:
            try:
                # Safety limit: send at most 30 full pages to Lint (the written ones first, then the most recently updated)
                lint_slugs = list(dict.fromkeys(written + sorted(all_pages, key=lambda s: -(all_pages[s].get('at') or 0))))[:30]
                lint_out, _ = _ask(LINT_PROMPT, {
                    'index': render_index(all_pages),
                    'pages': {s: all_pages[s].get('markdown') or '' for s in sorted(lint_slugs)},
                }, model=model, effort=effort, max_out=8000, role='dream_lint')
                lint_issues = [x for x in (lint_out.get('issues') or []) if isinstance(x, dict)]
                log(f'lint: {len(lint_issues)} issues ({lint_out.get("healthy_summary", "")[:120]})')
            except Exception as e:
                errors.append({'slug': '_lint', 'error': repr(e)})
                log(f'lint error: {repr(e)[:180]}')

            # Group actionable high/medium issues by fix_slug
            by_fix = {}
            for iss in lint_issues:
                if iss.get('severity') in ('high', 'medium') and iss.get('kind') in ('contradiction', 'relative_time', 'provenance'):
                    slug = _slug(iss.get('fix_slug') or ((iss.get('pages') or [''])[0]))
                    if slug in all_pages:
                        by_fix.setdefault(slug, []).append(iss)
            if by_fix:
                def patch_one(slug, issues):
                    refs = {}
                    for iss in issues:
                        for other in iss.get('pages') or []:
                            os_ = _slug(other)
                            if os_ != slug and os_ in all_pages: refs[os_] = all_pages[os_].get('markdown') or ''
                    out, _ = _ask(PATCH_PROMPT, {
                        'slug': slug, 'current_markdown': all_pages[slug].get('markdown') or '',
                        'issues_to_fix': issues, 'reference_pages': refs,
                    }, model=model, effort=effort, max_out=20000, role='dream_patch')
                    return slug, out

                patch_results = []
                with ThreadPoolExecutor(max_workers=max(1, min(threads, len(by_fix)))) as ex:
                    futs = {ex.submit(patch_one, s, iss): s for s, iss in by_fix.items()}
                    for fut in as_completed(futs):
                        s = futs[fut]
                        try:
                            slug, out = fut.result()
                            if out and out.get('markdown'):
                                patch_results.append((slug, out))
                                log(f'  patched {slug} ({len(out["markdown"])} chars)')
                        except Exception as e:
                            errors.append({'slug': f'patch:{s}', 'error': repr(e)})
                            log(f'  patch error {s}: {repr(e)[:180]}')

                if patch_results:
                    def apply_patches():
                        ts = at or time.time()
                        for slug, out in patch_results:
                            upd = {'markdown': out['markdown']}
                            if out.get('summary'): upd['summary'] = out['summary']
                            mem.set_page(slug, upd, source='ctm', at=ts, batch=batch)
                            patched.append(slug)
                        mem.commit()
                    call(apply_patches)

    stamp = datetime.datetime.now().strftime('%Y-%m-%d %H:%M')
    entry = (f"- **{stamp}** (batch `{batch}`): {len(works)} works -> {len(written)} pages updated "
             f"({', '.join(sorted(written)) or 'none'}), {len(skipped)} skipped, {len(lint_issues)} lint issues, "
             f"{len(patched)} patched ({time.time() - t0:.0f} s)")
    if root:
        call(lambda: sync_files(mem, root, log_entry=entry))
    return {'batch': batch, 'works': len(works), 'pages': sorted(written), 'skipped': skipped,
            'lint_issues': len(lint_issues), 'patched': sorted(patched), 'errors': errors,
            'seconds': round(time.time() - t0, 1)}


def dream_all(mem, *, root=None, model=DREAM_MODEL, effort=DREAM_EFFORT, threads=6,
              batch_size=DREAM_BATCH, max_batches=None, call=None, log=print):
    """Consolidate all unconsolidated work nodes in chronological batches (resumable; commits each batch)."""
    call = call or (lambda fn: fn())
    batches = []
    n = 0
    while max_batches is None or n < max_batches:
        todo = call(lambda: unconsolidated(mem))
        if not todo: break
        n += 1
        chunk = todo[:batch_size]
        last = len(todo) <= batch_size or (max_batches is not None and n == max_batches)
        log(f'=== dream batch {n}: {len(chunk)} works ({len(todo)} remaining), span {chunk[0]["span"].split("..")[0]}..{chunk[-1]["span"].split("..")[-1]} ===')
        r = run_pass(mem, chunk, root=root, model=model, effort=effort, threads=threads,
                     run_lint=last, call=call, log=log)
        batches.append(r)
        if not r['pages'] and not r['skipped'] and r['errors']: break   # guard against looping on a hard error
    return batches


def main():
    ap = argparse.ArgumentParser(prog='python -m context_tree.fold.knowledge')
    ap.add_argument('--root', required=True, help='the CTM-Fold directory containing fold.sqlite')
    ap.add_argument('--model', default=DREAM_MODEL)
    ap.add_argument('--effort', default=DREAM_EFFORT)
    ap.add_argument('--threads', type=int, default=6)
    ap.add_argument('--batch-size', type=int, default=DREAM_BATCH)
    ap.add_argument('--max-batches', type=int, default=None)
    a = ap.parse_args()
    root = Path(a.root)
    db = root / 'fold.sqlite'
    if not db.exists(): raise SystemExit(f'{db} does not exist')
    logf = open(root / 'dream.log', 'a', encoding='utf-8')
    t0, u0 = time.time(), len(MD.USAGE)

    def log(s):
        line = f'[{time.strftime("%H:%M:%S")}] {s}'
        print(line, flush=True); logf.write(line + '\n'); logf.flush()

    mem = Memory(str(db))
    todo = unconsolidated(mem)
    log(f'starting knowledge consolidation on {root} ({len(todo)} unconsolidated leaf-folded nodes; model {a.model})')
    batches = dream_all(mem, root=root, model=a.model, effort=a.effort, threads=a.threads,
                        batch_size=a.batch_size, max_batches=a.max_batches, log=log)
    in_tok = sum((x['usage'] or {}).get('prompt_tokens') or 0 for x in MD.USAGE[u0:])
    out_tok = sum((x['usage'] or {}).get('completion_tokens') or 0 for x in MD.USAGE[u0:])
    log(f'finished {len(batches)} batches in {time.time() - t0:.0f} s; active pages={len(mem.pages())}; '
        f'calls={len(MD.USAGE) - u0}, tokens={in_tok} in / {out_tok} out')


if __name__ == '__main__':
    main()
