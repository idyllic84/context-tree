"""Sub conversations as pi sessions (windowless RPC child processes). One modifying sub conversation per working directory
at a time; the others wait for it. A settled run is handed back with its reply and the files it touched."""
import os
import threading
from pathlib import Path

from context_tree.pilot.pi_rpc import PiSession


class PiSubs:
    def __init__(self, root, *, session_file, on_return, on_exit=None, pi_command=None):
        """session_file(sid) -> the sub conversation's session file or None; on_return(sid, reply, files, aborted, tool_calls) and
        on_exit(sid, code) are called from pi's reader threads."""
        self.root = Path(root)
        for d in ('sessions', 'logs', 'work'): (self.root / d).mkdir(parents=True, exist_ok=True)
        self.session_file, self.on_return, self.on_exit, self.pi_command = session_file, on_return, on_exit, pi_command
        self.live = {}                    # sid -> PiSession
        self.queued = []                  # requests waiting for a working directory another sub conversation is changing
        self.lock = threading.Lock()

    @staticmethod
    def _key(cwd):
        return os.path.normcase(os.path.abspath(cwd or '')).rstrip('\\/')

    def busy_in(self, cwd, exclude=None):
        k = self._key(cwd)
        for sid, s in list(self.live.items()):
            if sid != exclude and s.alive and s.busy and not s.readonly and self._key(s.cwd) == k: return sid
        return None

    def send(self, sid, text, *, new, cwd, readonly):
        cwd = cwd or str(self.root / 'work' / sid)
        Path(cwd).mkdir(parents=True, exist_ok=True)
        with self.lock:
            other = None if readonly else self.busy_in(cwd, exclude=sid)
            if other:
                self.queued.append((sid, text, new, cwd, readonly))
                return {'cwd': cwd, 'queued_behind': other}
        sess = self.live.get(sid)
        if not (sess and sess.alive):
            sess = PiSession(cwd=cwd, session_dir=str(self.root / 'sessions'), name=sid,
                             session_file=None if new else self.session_file(sid), readonly=readonly,
                             log_path=str(self.root / 'logs' / f'{sid}.log'), command=self.pi_command,
                             on_settled=self._settled, on_exit=self._exited)
            sess.sid = sid
            self.live[sid] = sess
        sess.prompt(text, 0)
        st = {}
        try: st = sess.state()
        except Exception: pass
        return {'cwd': cwd, 'session_file': st.get('sessionFile') or sess.session_file}

    def _settled(self, sess, r):
        tools = r.get('tools') or []
        files = sorted({t['path'] for t in tools if t.get('path') and t.get('name') in ('edit', 'write', 'Edit', 'Write')})
        calls = [f"{t.get('name')} {t.get('path') or str((t.get('args') or {}).get('command') or '')[:160]}"
                 f"{'' if t.get('success') is None else ' (ok)' if t.get('success') else ' (failed)'}" for t in tools]
        self.on_return(sess.sid, r.get('reply') or '', files, bool(r.get('aborted')), calls)
        self._drain(sess.cwd)

    def _exited(self, sess, code):
        if self.live.get(sess.sid) is sess: self.live.pop(sess.sid, None)
        if self.on_exit: self.on_exit(sess.sid, code)
        self._drain(sess.cwd)

    def _drain(self, cwd):
        with self.lock:
            nxt = next((q for q in self.queued if self._key(q[3]) == self._key(cwd) and not self.busy_in(q[3], exclude=q[0])), None)
            if nxt: self.queued.remove(nxt)
        if nxt: self.send(nxt[0], nxt[1], new=nxt[2], cwd=nxt[3], readonly=nxt[4])

    def stop(self, sid):
        s = self.live.get(sid)
        if s and s.alive and s.busy:
            try: s.abort()
            except Exception: pass

    def release(self, sid):
        """Let go of the process so the session can be continued in pi directly; the next send reopens the file."""
        s = self.live.pop(sid, None)
        if s and s.alive and s.busy:
            self.live[sid] = s
            return False
        if s:
            try: s.close()
            except Exception: pass
        return True

    def working(self):
        return [sid for sid, s in list(self.live.items()) if s.alive and s.busy]

    def close(self):
        for s in list(self.live.values()):
            try: s.close()
            except Exception: pass
