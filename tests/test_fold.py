"""Offline tests of CTM-Fold (docs/fold-design.md): the record is never changed; the index is replaceable facts; messages are
assigned, sent and answered; returns are folded; rules are pinned and reach the sub conversations; corrections are new facts."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from context_tree.fold import judge as J
from context_tree.fold import views as V
from context_tree.fold.flow import Fold, CONTINUE
from context_tree.fold.memory import Memory


class Script:
    """Model answers queued per role; a callable gets the payload."""
    def __init__(self): self.q, self.seen = {}, {}
    def __call__(self, system, payload, **kw):
        role = kw.get('role'); self.seen.setdefault(role, []).append(payload)
        q = self.q.get(role) or []
        out = q.pop(0) if q else {}
        return (out(payload) if callable(out) else out), {}


class Subs:
    def __init__(self): self.sent, self.stopped = [], []
    def send(self, sid, text, *, new, cwd, readonly):
        self.sent.append({'sid': sid, 'text': text, 'new': new, 'cwd': cwd, 'readonly': readonly})
        return {'session_file': f'/sessions/{sid}.jsonl', 'cwd': cwd or f'/work/{sid}'}
    def stop(self, sid): self.stopped.append(sid)


def setup():
    sc = Script(); J.ask = sc
    subs = Subs(); t = [1000.0]
    def clock():
        t[0] += 60; return t[0]
    return Fold(Memory(), subs, model='stub', clock=clock), sc, subs


def say(f, sc, text, parts, pins=(), selection=None):
    sc.q['assign'] = [{'analysis': '', 'parts': parts}]
    sc.q['rules'] = [{'analysis': '', 'pins': list(pins)}]
    return f.on_message(text, selection=selection)


def ret(f, sc, sid, reply, kind='completed', **fold):
    sc.q['fold'] = [dict({'done': reply[:60], 'kind': kind, 'relay': 'relay: ' + reply[:40], 'open': []}, **fold)]
    return f.on_return(sid, reply, files=['a.py'])


def test_record_and_index():
    m = Memory()
    e = m.add_entry('user', 'hello', at=1)
    b = m.set_branch(None, source='ctm', at=2, title='A')
    a = m.assign(e, b, source='ctm', at=3)
    m.set_branch(b, source='user', at=4, title='A renamed')
    assert m.branch(b)['title'] == 'A renamed' and m.branch(b, at=3)['title'] == 'A'          # as of an earlier time
    m.set_branch(b, source='ctm', at=4.5, status='working')                                   # a third version: only the newest is current
    assert len(m.current('branch', subject=b)) == 1 and m.branch(b)['status'] == 'working' and m.branch(b)['title'] == 'A renamed'
    u = m.retract(m.branch(b)['fact'], source='user', at=4.6)                                 # undoing the newest brings back the one before
    assert m.branch(b)['status'] == 'open' and m.branch(b)['title'] == 'A renamed'
    m.restore(u, source='user', at=4.7)
    assert m.branch(b)['status'] == 'working' and len(m.current('branch', subject=b)) == 1
    b2 = m.set_branch(None, source='user', at=5, title='B')
    m.assign(e, b2, source='user', at=6, replaces=a)                                          # reassigned
    assert [x['id'] for x in m.branch_entries(b2)] == [e] and not m.branch_entries(b)
    assert [x['id'] for x in m.branch_entries(b, at=5)] == [e]
    r1, f1 = m.pin({'type': 'constraint', 'text': 'never push', 'scope': 'global'}, source='ctm', at=7)
    r2, f2 = m.pin({'type': 'constraint', 'text': 'push only to dev', 'scope': 'global'}, source='ctm', at=8, replaces=[r1])
    assert [r['id'] for r in m.rules()] == [r2]
    x = m.retract(f2, source='user', at=9)                                                    # undo the replacement: the old rule is back
    assert [r['text'] for r in m.rules()] == ['never push']
    m.restore(x, source='user', at=10)                                                         # ...undo the undo
    assert [r['text'] for r in m.rules()] == ['push only to dev']                            # undoing the undo: the replacement again
    assert [r['text'] for r in m.rules(at=8.5)] == ['push only to dev'] and [r['text'] for r in m.rules(at=7.5)] == ['never push']
    assert m.entry(e)['text'] == 'hello' and m.db.execute('select count(*) from entries').fetchone()[0] == 1
    print('PASS record_and_index')


def test_flow_send_fold_continue_and_rules():
    f, sc, subs = setup(); m = f.mem
    # 1. new work: a new sub conversation gets the agreement, the work and the words
    r = say(f, sc, 'Add retries to the uploader', [{'text': 'all', 'to': 'new', 'do': 'send',
                                                     'new': {'title': 'Uploader retries', 'purpose': 'retries in the uploader', 'working_dir': 'D:/proj'}}])
    b = r['parts'][0]['entry'] and next(iter(m.branches()))
    first = subs.sent[-1]
    assert first['new'] and first['cwd'] == 'D:/proj' and 'Working agreement' in first['text'] and first['text'].rstrip().endswith('Add retries to the uploader')
    sid = first['sid']
    assert m.sub(sid)['session_file'] == f'/sessions/{sid}.jsonl' and m.branch(b)['status'] == 'working'
    # 2. a return that only reports progress mid-way: continued automatically, nothing relayed
    out = ret(f, sc, sid, 'I read the code and will now change it', kind='continue')
    assert out['continued'] and subs.sent[-1]['text'] == CONTINUE
    # 3. the return: folded, relayed, the work is reported done
    out = ret(f, sc, sid, 'Added retries with backoff in uploader.py; tests pass', changed='uploader.py', verified='tests')
    assert not out['continued'] and out['relay']['say'].startswith('relay:') and m.branch(b)['status'] == 'reported done'
    assert m.fold(out['return'])['changed'] == 'uploader.py'
    # 4. a rule set while continuing: pinned at the work, given to the reused sub conversation
    r = say(f, sc, 'Also log each retry, and never retry more than 3 times', [{'text': 'all', 'to': b, 'do': 'send'}],
            pins=[{'type': 'constraint', 'polarity': 'in force', 'text': 'never retry more than 3 times', 'scope': 'work', 'work': b}])
    assert r['pinned'] == ['R1'] and m.rules()[0]['branch'] == b
    # reported done, but going on right away: the same sub conversation continues (only `fresh` or a closed work starts anew)
    assert subs.sent[-1]['sid'] == sid and not subs.sent[-1]['new']
    sid2 = sid
    ret(f, sc, sid2, 'Logged retries', kind='progress')
    r = say(f, sc, 'Make the log level debug', [{'text': 'all', 'to': b, 'do': 'send'}])
    assert subs.sent[-1]['sid'] == sid2 and not subs.sent[-1]['new']
    assert 'Make the log level debug' in subs.sent[-1]['text']
    # a global rule set elsewhere reaches this sub conversation with its next input
    say(f, sc, 'From now on never push without asking me', [{'text': 'all', 'to': 'ctm', 'do': 'answer'}],
        pins=[{'type': 'constraint', 'polarity': 'in force', 'text': 'never push without asking me', 'scope': 'global'}])
    say(f, sc, 'And add a test for it', [{'text': 'all', 'to': b, 'do': 'send'}])
    assert 'never push without asking me' in subs.sent[-1]['text'] and 'rules have changed' in subs.sent[-1]['text']
    assert 'never retry more than 3 times' in subs.sent[-1]['text']                         # the whole current set
    say(f, sc, 'Run it once more', [{'text': 'all', 'to': b, 'do': 'send'}])
    assert 'rules have changed' not in subs.sent[-1]['text']                                # nothing changed since
    print('PASS flow_send_fold_continue_and_rules')


def test_interleaving_move_undo_answer_look():
    f, sc, subs = setup(); m = f.mem
    say(f, sc, 'Write the release notes', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'Release notes'}}])
    a = 'B1'; sa = subs.sent[-1]['sid']
    say(f, sc, 'Fix the login bug', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'Login bug'}}])
    b = 'B2'; sb = subs.sent[-1]['sid']
    # interleaving: back to the first work, its sub conversation continues and sees what was said elsewhere
    say(f, sc, 'Mention the new uploader too', [{'text': 'all', 'to': a, 'do': 'send'}])
    assert subs.sent[-1]['sid'] == sa and 'Fix the login bug' in subs.sent[-1]['text'] and '→ B2' not in subs.sent[-1]['text']   # no routing lines
    # a message given to the wrong work is moved: the wrong sub conversation is told, the right one receives it
    r = say(f, sc, 'Use the staging database for it', [{'text': 'all', 'to': a, 'do': 'send'}])
    out = f.move(r['entry'], b)                                     # its sub conversation is working on it: told at once
    assert out['from'] == a and any(s['sid'] == sa and s['text'].startswith('(CTM) The message') for s in subs.sent)
    f.move(r['entry'], a, resend=False); ret(f, sc, sa, 'used staging', kind='progress')
    n = len(subs.sent)
    out = f.move(r['entry'], b)                                     # idle now: the correction waits for its next input
    assert not any(s['sid'] == sa and 'not meant for this work' in s['text'] for s in subs.sent[n:])
    assert subs.sent[-1]['sid'] == sb and 'Use the staging database for it' in subs.sent[-1]['text']
    assert [e['id'] for e in m.branch_entries(b, kinds=('user',))][-1] == r['entry']
    # a replacement of a rule can be undone; the old rule is in force again (the first input also carries the correction)
    say(f, sc, 'Notes stay under one page', [{'text': 'all', 'to': a, 'do': 'send'}],
        pins=[{'type': 'constraint', 'text': 'notes stay under one page', 'scope': 'work', 'work': a}])
    assert subs.sent[-1]['sid'] == sa and 'Corrections since your last input' in subs.sent[-1]['text'] and 'Use the staging database' in subs.sent[-1]['text']
    say(f, sc, 'Actually two pages are fine', [{'text': 'all', 'to': a, 'do': 'send'}],
        pins=[{'type': 'constraint', 'text': 'two pages are fine', 'scope': 'work', 'work': a, 'replaces': ['R1']}])
    assert [r['text'] for r in m.rules()] == ['two pages are fine']
    f.undo(m.rules()[0]['fact'])
    assert [r['text'] for r in m.rules()] == ['notes stay under one page']
    say(f, sc, 'Go on with the notes', [{'text': 'all', 'to': a, 'do': 'send'}])               # the restored rule reaches the agent
    assert 'rules have changed' in subs.sent[-1]['text'] and 'notes stay under one page' in subs.sent[-1]['text']
    assert 'two pages are fine' not in subs.sent[-1]['text'].split('rules in force now')[1]
    # a question about what was done is answered from the record
    sc.q['answer'] = [lambda p: {'answer': 'B2 is the login bug' if 'Login bug' in p['works'] else '?', 'found': True}]
    r = say(f, sc, 'What was the second thing I asked?', [{'text': 'all', 'to': 'ctm', 'do': 'answer', 'about': [b]}])
    assert r['parts'][0]['say'] == 'B2 is the login bug'
    assert [x['data']['branch'] for x in m.assignments(r['entry'])] == [b] and r['parts'][0]['entry'] in [e['id'] for e in m.branch_entries(b)]   # in that work's history
    # a question about the current state: a read-only sub conversation of the work
    say(f, sc, 'Is the login test still failing?', [{'text': 'all', 'to': b, 'do': 'look', 'about': [b]}])
    assert subs.sent[-1]['readonly'] and subs.sent[-1]['new'] and 'read-only' in subs.sent[-1]['text']
    # several parts of one message go to different works
    r = say(f, sc, 'Ship the notes. And pause the login fix.', [{'text': 'Ship the notes.', 'to': a, 'do': 'send'},
                                                                {'text': 'And pause the login fix.', 'to': b, 'do': 'pause'}])
    assert subs.sent[-1]['sid'] == sa and 'Ship the notes.' in subs.sent[-1]['text'] and m.branch(b)['status'] == 'paused'
    assert m.entry(r['entry'])['text'] == 'Ship the notes. And pause the login fix.'                          # the record is whole
    # a failed judgment leaves the message recorded; handling it again works on the same entry
    def boom(p): raise RuntimeError('model down')
    sc.q['assign'] = [boom]
    try: f.on_message('Tag the release')
    except RuntimeError: pass
    eid = m.entries(kinds=('user',), newest=True, limit=1)[0]['id']
    assert m.entry(eid)['text'] == 'Tag the release' and not m.assignments(eid)
    sc.q['assign'] = [{'parts': [{'text': 'all', 'to': a, 'do': 'send'}]}]; sc.q['rules'] = [{'pins': []}]
    f.handle(eid)
    assert [x['data']['branch'] for x in m.assignments(eid)] == [a] and 'Tag the release' in subs.sent[-1]['text']
    print('PASS interleaving_move_undo_answer_look')


def test_fresh_sub_gets_folded_history_and_pinned_rules():
    f, sc, subs = setup(); m = f.mem
    say(f, sc, 'Build the exporter', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'Exporter'}}],
        pins=[{'type': 'decision', 'polarity': 'rejected', 'text': 'no CSV, JSON only', 'scope': 'work', 'work': 'B1'}])
    sid = subs.sent[-1]['sid']
    for i in range(5):
        ret(f, sc, sid, f'episode {i}: did step {i} ' + 'x' * 400, kind='progress', done=f'step {i} done')
        say(f, sc, f'next step {i}', [{'text': 'all', 'to': 'B1', 'do': 'send'}])
    say(f, sc, 'Start over with a clean session', [{'text': 'all', 'to': 'B1', 'do': 'send', 'fresh': True}])
    new = subs.sent[-1]
    assert new['new'] and new['sid'] != sid and m.sub(sid)['state'] == 'ended'
    t = new['text']
    assert 'folded] step 0 done' in t and 'folded] step 1 done' in t and 'episode 4: did step 4' in t           # earlier episodes folded
    assert '(rejected - do not use)' in t and 'no CSV, JSON only' in t
    full = V.unfolded(m, 'B1', full_episodes=99)
    assert 'episode 0: did step 0' in full                                                                     # unfolded again on demand
    far = V.unfolded(m, 'B1', full_episodes=1, mid_episodes=1, handles=2)                                      # resolution falls with distance
    assert far.startswith('(earlier:') and '[#' in far and 'episode 4: did step 4' in far and 'folded] step 3 done' in far
    assert 'folded] step 1 done' not in far and len(far) < len(t)
    # a new work that builds on this one starts with its latest results
    say(f, sc, 'Now write the importer that reads what the exporter writes', [{'text': 'all', 'to': 'new', 'do': 'send',
        'new': {'title': 'Importer', 'builds_on': ['B1', 'B9']}}])
    t2 = subs.sent[-1]['text']
    assert m.branch('B2')['builds_on'] == ['B1'] and 'Works this one builds on' in t2 and 'episode 4: did step 4' in t2 and 'B1 Exporter' in t2
    print('PASS fresh_sub_gets_folded_history_and_pinned_rules')


def test_lessons_from_ctm2():
    """Applied from ctm2: new sub conversations get the recent conversation and the nearest sibling; assign sees what waits
    for the user; an answer not in the record becomes a read-only look; an agent's question the user's words settle is answered
    for them; a new work inherits the working directory of the work it builds on; tool calls reach the fold."""
    f, sc, subs = setup(); m = f.mem
    say(f, sc, 'Set up the CI pipeline', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'CI', 'working_dir': 'D:/ci'}}])
    s1 = subs.sent[-1]['sid']
    sc.q['proxy'] = [{'settled': False}]
    ret(f, sc, s1, 'Which runner image should I use?', kind='question', relay='1. Which runner image?')
    say(f, sc, 'Write the deploy docs', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'Deploy docs', 'builds_on': ['B1']}}])
    t = subs.sent[-1]['text']
    assert m.branch('B2')['working_dir'] == 'D:/ci'                                           # inherited from the work it builds on
    assert 'The latest turns of the conversation' in t and 'Set up the CI pipeline' in t
    # assign sees what is waiting for the user
    sc.q['assign'] = [lambda p: {'parts': [{'text': 'all', 'to': 'B1', 'do': 'send'}]} if 'Which runner image' in p['waiting for the user to answer'] else {}]
    sc.q['rules'] = [{'pins': []}]
    f.on_message('1: ubuntu-24.04')
    assert subs.sent[-1]['sid'] == s1 and 'ubuntu-24.04' in subs.sent[-1]['text']
    # a new work next to the CI work gets the CI work's latest entries (the nearest sibling)
    say(f, sc, 'Add a lint job config', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'Lint'}}])
    assert 'The work done just before' in subs.sent[-1]['text'] and 'ubuntu-24.04' in subs.sent[-1]['text']
    # the agent asks what the user already said: answered for them, the agent goes on
    sc.q['proxy'] = [lambda p: {'settled': True, 'answer': 'ubuntu-24.04, as you said in #8'} if 'ubuntu' in p['its history'] else {'settled': False}]
    out = ret(f, sc, s1, 'Use ubuntu-24.04 for the deploy runner too?', kind='question', relay='1. Same image for deploy?')
    assert out['continued'] and out['proxy'] and subs.sent[-1]['sid'] == s1 and subs.sent[-1]['text'].startswith("(CTM's answer")
    # not settled by the user's words: the user is asked
    sc.q['proxy'] = [{'settled': False, 'answer': 'probably yes'}]
    out = ret(f, sc, s1, 'Shall I push to main?', kind='decision', relay='1. Push to main?')
    assert not out['continued'] and m.branch('B1')['status'] == 'waiting'
    # an answer not in the record: a read-only look at the project
    sc.q['answer'] = [{'answer': 'Not recorded; I will look.', 'found': False}]
    r = say(f, sc, 'Which Python version does CI use now?', [{'text': 'all', 'to': 'ctm', 'do': 'answer', 'about': ['B1']}])
    assert r['parts'][0]['look']['readonly'] and subs.sent[-1]['readonly'] and subs.sent[-1]['new']
    # the tool calls reach the fold
    sc.q['fold'] = [lambda p: {'done': 'ok', 'kind': 'completed', 'verified': 'traced' if any('pytest' in c for c in p['tool calls (the record of what the agent actually ran)']) else 'self-reported'}]
    out = f.on_return(subs.sent[-3]['sid'], 'Lint job added; tests pass', tools=['bash pytest -q (ok)'])
    assert m.fold(out['return'])['verified'] == 'traced'
    print('PASS lessons_from_ctm2')


def test_rules_judgment_sees_the_closest_rules_when_there_are_many():
    f, sc, subs = setup(); m = f.mem
    for i in range(50): m.pin({'type': 'constraint', 'text': f'rule {i} about topic {i % 5}', 'scope': 'global'}, source='ctm')
    f.embed = lambda texts: [[1.0, 0.0] if 'topic 3' in t or 'deploy' in t else [0.0, 1.0] for t in texts]
    say(f, sc, 'From now on deploy only on Fridays', [{'text': 'all', 'to': 'ctm', 'do': 'answer'}])
    shown = sc.seen['rules'][-1]['rules in force']
    assert len(shown) == 30 and sum('topic 3' in r['text'] for r in shown) == 10                   # every close one is shown
    print('PASS rules_judgment_sees_the_closest_rules_when_there_are_many')


def test_what_still_holds_is_kept_at_any_distance():
    """The fold marks the user's words that keep holding; they reach new sub conversations of the work however far back they
    are, until a later fold marks them as replaced. Only the episode's own words can be marked."""
    f, sc, subs = setup(); m = f.mem
    say(f, sc, 'Build the uploader; padding must be computed from the dequeued bytes', [{'text': 'all', 'to': 'new', 'do': 'send', 'new': {'title': 'Uploader'}}])
    sid, first = subs.sent[-1]['sid'], m.entries(kinds=('user',))[-1]['id']
    sc.q['fold'] = [lambda p: {'done': 'built', 'kind': 'progress', 'lasting': [{'entry': p["the user's words in this episode"][0]['entry'], 'text': 'padding must be computed from the dequeued bytes'},
                                                                              {'entry': 999, 'text': 'not this episode'}]}]
    f.on_return(sid, 'Built the uploader.')
    for k in range(40):
        say(f, sc, f'step {k}', [{'text': 'all', 'to': 'B1', 'do': 'send'}]); ret(f, sc, sid, f'did step {k}', kind='progress')
    t = V.sub_input_new(m, 'B1', 'next')
    assert 'What you asked earlier in this work that still holds' in t and 'padding must be computed from the dequeued bytes' in t.split('This work so far')[0]
    assert 'not this episode' not in t
    say(f, sc, 'Actually compute padding from the written bytes', [{'text': 'all', 'to': 'B1', 'do': 'send'}])
    sc.q['fold'] = [lambda p: {'done': 'changed', 'kind': 'progress', 'no_longer': [f'#{first}'],
                               'lasting': [{'entry': p["the user's words in this episode"][-1]['entry'], 'text': 'compute padding from the written bytes'}]}]
    f.on_return(sid, 'Changed the padding.')
    t = V.sub_input_new(m, 'B1', 'next').split('This work so far')[0]
    assert 'compute padding from the written bytes' in t and 'dequeued' not in t
    # many rules: the work's own all, the others the closest
    for i in range(40): m.pin({'type': 'constraint', 'text': f'global rule {i}', 'scope': 'global'}, source='ctm')
    m.pin({'type': 'constraint', 'text': 'own rule', 'scope': 'branch', 'branch': 'B1'}, source='ctm')
    p = V.pinned(m, 'B1', about='uploader', embed=lambda ts: [[1.0, float('7' in x)] for x in ts], k=5)
    assert 'own rule' in p and p.count('global rule') == 5
    print('PASS what_still_holds_is_kept_at_any_distance')


if __name__ == '__main__':
    test_record_and_index()
    test_flow_send_fold_continue_and_rules()
    test_interleaving_move_undo_answer_look()
    test_fresh_sub_gets_folded_history_and_pinned_rules()
    test_lessons_from_ctm2()
    test_rules_judgment_sees_the_closest_rules_when_there_are_many()
    test_what_still_holds_is_kept_at_any_distance()
