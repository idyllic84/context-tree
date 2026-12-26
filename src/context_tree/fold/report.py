"""Usage report of CTM-Fold from real use (read-only): waiting time, model use per role, and the corrections the user made -
the correction burden by kind - plus what CTM asked, answered for the user, looked up, and where the user went around it.

python -m context_tree.fold.report --root <directory> [--since <unix time>]"""
import argparse
import collections
import json
import statistics
from pathlib import Path

CORRECTION = {'move': 'a message placed in the wrong node (place)', 'undo': 'an organization change undone (holds, nodes, groups)',
              'node': 'a node edited or made by the user (title, purpose, status)', 'move_node': 'a node moved under another',
              'merge': 'two nodes merged into one', 'ungroup': 'a group dissolved', 'open': 'a node opened on the page',
              'dream': 'knowledge consolidation triggered manually', 'archive_page': 'a knowledge page archived',
              'retry': 'a message handled again after a failure',
              'resume': 'a cut-off sub conversation continued', 'release': 'a sub conversation taken to pi directly'}


def report(root, since=0.0):
    ev = []
    for line in (Path(root) / 'events.jsonl').read_text(encoding='utf-8').splitlines():
        try: e = json.loads(line)
        except ValueError: continue
        if e.get('t', 0) >= since: ev.append(e)
    msgs = [e for e in ev if e['kind'] == 'message']
    out = [f"messages: {len(msgs)} (failed {sum(1 for e in msgs if e.get('failed'))})"]
    secs = [e['seconds'] for e in msgs if e.get('seconds') is not None]
    if secs: out.append(f"waiting per message: median {statistics.median(secs):.1f} s, max {max(secs):.1f} s")
    parts = [p for e in msgs for p in e.get('parts') or []]
    out.append(f"parts: sent {sum(1 for p in parts if p.get('sub') and not p.get('readonly'))}, new sub conversations "
               f"{sum(1 for p in parts if p.get('new') and not p.get('readonly'))}, read-only looks {sum(1 for p in parts if p.get('readonly'))}, "
               f"answered from the record {sum(1 for p in parts if p.get('answer'))}, asked the user first {sum(1 for p in parts if p.get('ask'))}")
    rets = [e for e in ev if e['kind'] == 'return']
    kinds = collections.Counter(e.get('reply_kind') for e in rets)
    out.append(f"returns: {len(rets)} {dict(kinds)}; continued automatically {sum(1 for e in rets if e.get('continued') and not e.get('proxy'))}; "
               f"questions answered for the user {sum(1 for e in rets if e.get('proxy'))}")
    folds = [e for e in ev if e['kind'] == 'fold']
    if folds:
        out.append(f"folds in the background: {len(folds)} (failed {sum(1 for e in folds if e.get('failed'))}), groups made "
                   f"{sum(len(e.get('groups') or []) for e in folds)}, median {statistics.median([e['seconds'] for e in folds]):.1f} s")
    dreams = [e for e in ev if e['kind'] == 'dream']
    if dreams:
        out.append(f"knowledge consolidation (dream): {len(dreams)} passes (failed {sum(1 for e in dreams if e.get('failed'))}), "
                   f"pages updated {sum(len(e.get('pages') or []) for e in dreams)}, patched {sum(len(e.get('patched') or []) for e in dreams)}")
    tok = collections.defaultdict(lambda: [0, 0, 0])
    for e in ev:
        for u in e.get('usage') or []:
            t = tok[u.get('role')]; t[0] += 1; t[1] += u.get('in') or 0; t[2] += u.get('out') or 0
    out.append('model use: ' + '; '.join(f"{r} {n} calls, {i} in / {o} out tokens" for r, (n, i, o) in sorted(tok.items())))
    ops = collections.Counter(e.get('op') for e in ev if e['kind'] == 'op' and e.get('ok'))
    out.append('corrections and interventions:')
    for op, n in ops.most_common(): out.append(f"  {n} x {CORRECTION.get(op, op)}")
    why = [e['args'].get('reason') for e in ev if e['kind'] == 'op' and e.get('op') == 'release' and (e.get('args') or {}).get('reason')]
    if why: out.append('why the user went around CTM: ' + ' | '.join(why))
    return '\n'.join(out)


def main():
    ap = argparse.ArgumentParser(prog='python -m context_tree.fold.report')
    ap.add_argument('--root', required=True)
    ap.add_argument('--since', type=float, default=0.0)
    a = ap.parse_args()
    print(report(a.root, a.since))


if __name__ == '__main__':
    main()
