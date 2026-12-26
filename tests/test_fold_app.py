"""Offline test of the CTM-Fold application with a fake pi (the pilot tests' RPC subset): a message reaches a pi sub
conversation and its reply is folded and relayed; a stop of the application while a sub conversation works is recovered
with Continue; a message whose handling failed is handled again; a sub conversation is released for pi; an undo."""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))
sys.path.insert(0, os.path.dirname(__file__))

from test_pilot import FAKE_PI
from context_tree.fold import judge as J
from context_tree.fold.app import FoldApp


class Script:
    def __init__(self): self.q = {}
    def __call__(self, system, payload, **kw):
        q = self.q.get(kw.get('role')) or []
        out = q.pop(0) if q else {}
        return (out(payload) if callable(out) else out), {}


def wait(cond, timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond(): return True
        time.sleep(0.05)
    raise AssertionError('timeout')


def test_app_with_pi_subs():
    tmp = tempfile.mkdtemp()
    fake = os.path.join(tmp, 'fake_pi.py'); open(fake, 'w', encoding='utf-8').write(FAKE_PI)
    sc = Script(); J.ask = sc
    root = os.path.join(tmp, 'fold')
    app = FoldApp(root, pi_command=[sys.executable, fake], embed=False)
    assert len(list((app.root / 'backups').glob('fold-*-start.sqlite'))) == 1
    # a message to a new work: a pi sub conversation runs it; its reply is folded and relayed
    sc.q['place'] = [{'parts': [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'Notes'}}]}]
    sc.q['fold_node'] = [{'identity': 'the notes', 'cues': ['notes'], 'state': 'finished', 'contents': []}] * 3
    sc.q['fold'] = [{'done': 'wrote the notes', 'kind': 'completed', 'relay': 'The notes are written.'}]
    r = app.message('Write the notes')
    sid = r['parts'][0]['sub']
    wait(lambda: any(e.get('relay') for e in app.call(app.conversation)))
    conv = app.call(app.conversation)
    assert conv[0]['kind'] == 'user' and conv[0]['went'][0]['title'] == 'Notes' and conv[-1]['text'] == 'The notes are written.'
    sub = app.call(lambda: app.mem.sub(sid))
    assert sub['session_file'] and os.path.exists(sub['session_file']) and sub['state'] == 'idle'
    page = app.call(lambda: app.node('N1'))
    assert page['subs'][0]['command'].endswith(f'pi --session "{sub["session_file"].replace(chr(92), "/")}"')
    kids = app.call(lambda: app.children('N1'))['children']
    assert [c for c in kids if c.get('kind') == 'return'][-1]['short'] == 'wrote the notes'
    wait(lambda: app.call(lambda: app.mem.fold('N1')) is not None)          # folded in the background after the return
    ses = app.call(lambda: app.session('N1'))
    assert ses['sent']['sections'] and ses['last'].get('N1') == 'focus'
    # a stop of the application while the sub conversation works: recovered on restart, continued in the same session
    sc.q['place'] = [{'parts': [{'text': 'all', 'to': 'N1', 'do': 'send'}]}]
    app.message('Now add a summary HANG')
    wait(lambda: app.status()['working'])
    app.shutdown()
    sc2 = Script(); J.ask = sc2
    app2 = FoldApp(root, pi_command=[sys.executable, fake], embed=False)
    notes = [e for e in app2.call(app2.conversation) if e.get('note') == 'interrupted' and e['open']]
    assert len(notes) == 1 and notes[0]['sub'] == sid
    sc2.q['fold'] = [{'done': 'added the summary', 'kind': 'completed', 'relay': 'Summary added.'}]
    assert app2.op('resume', sub=sid)['ok']
    wait(lambda: any(e['text'] == 'Summary added.' for e in app2.call(app2.conversation)))
    assert 'cut off before you finished' in open(sub['session_file'], encoding='utf-8').read()
    assert not [e for e in app2.call(app2.conversation) if e.get('note') == 'interrupted' and e['open']]
    # a message whose handling failed stays recorded and is handled again
    def boom(p): raise RuntimeError('model down')
    sc2.q['place'] = [boom]
    r = app2.message('Translate the notes')
    assert r['failed'] and [e for e in app2.call(app2.conversation) if e.get('note') == 'failed' and e['open']]
    sc2.q['place'] = [{'parts': [{'text': 'all', 'to': 'N1', 'do': 'send'}]}]
    sc2.q['fold'] = [{'done': 'translated', 'kind': 'completed', 'relay': 'Translated.'}]
    assert app2.op('retry', entry=r['entry'])['parts']
    wait(lambda: any(e['text'] == 'Translated.' for e in app2.call(app2.conversation)))
    # release for pi directly; a rule pinned and undone
    out = app2.op('release', sub=sid)
    assert 'pi --session' in out['command'] and app2.call(lambda: app2.mem.sub(sid))['state'] == 'released'
    hid, fid = app2.call(lambda: app2.mem.hold({'type': 'constraint', 'text': 'keep it short', 'scope': 'node', 'node': 'N1'}, source='ctm'))
    assert any(c['what'].startswith('holds: keep it short') and c['current'] for c in app2.call(lambda: app2.node('N1'))['changes'])
    app2.op('undo', fact=fid)
    assert not app2.call(lambda: app2.mem.holds())
    # manual offline knowledge consolidation (dream) and archive
    sc2.q['dream_plan'] = [{'pages': [{'slug': 'notes-guide', 'action': 'create', 'title': 'Notes Guide', 'when_to_read': 'for notes', 'nodes': ['N1']}], 'skipped': []}]
    sc2.q['dream_compile'] = [{'title': 'Notes Guide', 'when_to_read': 'for notes', 'summary': 'how notes work', 'cues': ['notes'],
                               'changes': [{'kind': 'add', 'what': 'init'}], 'markdown': '# Notes Guide\n\n- Notes written [verified, N1]\n'}]
    assert app2.op('dream')['queued']
    wait(lambda: not app2.status()['dreaming'] and bool(app2.call(app2.knowledge)['pages']))
    assert (app2.root / 'knowledge' / 'notes-guide.md').exists()
    kp = app2.call(lambda: app2.knowledge_page('notes-guide'))
    assert kp['page']['title'] == 'Notes Guide' and kp['sources'][0]['id'] == 'N1'
    app2.op('archive_page', slug='notes-guide')
    assert not app2.call(app2.knowledge)['pages'] and not (app2.root / 'knowledge' / 'notes-guide.md').exists()
    app2.shutdown()
    from context_tree.fold.report import report
    rep = report(root)                                     # timing, model use and corrections from the events log
    assert 'messages: 3 (failed 1)' in rep and 'a message handled again after a failure' in rep and 'a sub conversation taken to pi directly' in rep and 'knowledge consolidation (dream): 1 passes' in rep, rep
    print('PASS app_with_pi_subs')


if __name__ == '__main__':
    test_app_with_pi_subs()
