"""The server's side of the AI partner, which is a separate client: agent_client.py, in its own process, joins over the network
like a player's browser does, and nothing of the agent runs in the server.

The server never holds the agent's model or the Characteristic Analyzer. It sends the agent client three kinds of job and waits
for each answer:
    team     a new team sits down: the seats to profile (the client starts each one at zero)
    turn     a teammate's turn has ended: that turn's record (energy, cards in hand, cards played, damage aimed at them, their
             Block), which is what anyone at the table saw. The client's Characteristic Analyzer updates that teammate's profile
    decide   it is the agent's move: its input as numbers (everything a player can see, with the profile slots left at zero) and
             which of the 106 actions are allowed. The client puts its own profiles in, asks its model, and answers the action
Every answer also carries the client's current profiles, which the server only shows on the pages and writes to the log.

Over HTTP, as the pages are: the client long-polls GET /agent/next for the job and POSTs /agent/reply. If it drops, the job
waits; a client that joins again (the same one restarted, or another computer) first gets `catch_up`, every team and turn job
since the team sat down, so its analyzer rebuilds the same profiles, and then the job, and the game carries on.
"""
import secrets
import threading
import time

from collab_agent.analyzer import OUTPUT_KEYS


class AgentLink:
    def __init__(self, say=print):
        self.cv = threading.Condition()
        self.pid = None
        self.joined_at = None
        self.seq = 0
        self.job = None                    # the job waiting for an answer
        self.answer = None
        self.profiles = {}                 # seat -> {A, S, T, c_A, c_S, c_T}, as the client last reported them
        self.say = say
        self.version = None
        self.past = []                     # the team and turn jobs since the team sat down, for a client that joins again
        self.caught_up = True

    # ------------------------------------------------------------ the client's side (web threads)
    def join(self, version=None):
        with self.cv:
            again = self.pid is not None
            self.pid = secrets.token_urlsafe(12)
            self.joined_at = time.time()
            self.version = version
            self.caught_up = not self.past
            self.cv.notify_all()
        print(f"  AI Partner {'joined again' if again else 'joined'}" + (f" ({version})" if version else "") + ".", flush=True)
        return dict(ok=True, pid=self.pid)

    @property
    def connected(self):
        return self.pid is not None

    def next_job(self, pid, since, timeout=15):
        """The job waiting for an answer, once there is one newer than `since`; None if none came in time."""
        with self.cv:
            if pid != self.pid:
                return dict(error="pid")
            self.cv.wait_for(lambda: pid != self.pid or (self.job is not None and self.job["seq"] > since), timeout=timeout)
            if pid != self.pid:
                return dict(error="pid")
            job = self.job if self.job is not None and self.job["seq"] > since else dict(kind="none")
            if not self.caught_up:
                job = dict(job, catch_up=list(self.past))
                self.caught_up = True
            return job

    def reply(self, pid, seq, answer):
        with self.cv:
            if pid != self.pid or self.job is None or seq != self.job["seq"]:
                return False
            self.answer, self.job = answer, None
            self.cv.notify_all()
            return True

    # ------------------------------------------------------------ the game's side (the game thread)
    def wait_joined(self):
        with self.cv:
            self.cv.wait_for(lambda: self.pid is not None)

    def ask(self, kind, **body):
        """Send one job and wait for its answer, however long the client takes (a dropped client can join again)."""
        with self.cv:
            self.seq += 1
            self.job, self.answer = dict(kind=kind, seq=self.seq, **body), None
            self.cv.notify_all()
            warned = False
            while self.answer is None:
                if not self.cv.wait(timeout=10) and not warned and self.answer is None:
                    self.say("Waiting for the AI Partner's client to answer...")
                    warned = True
            answer = self.answer
            done = dict(kind=kind, **body)
            if kind == "team":
                self.past = [done]
            elif kind == "turn":
                self.past.append(done)
        self._take_profiles(answer.get("profiles"))
        return answer

    def _take_profiles(self, reported):
        if not isinstance(reported, dict):
            return
        out = {}
        for seat, p in reported.items():
            try:
                out[int(seat)] = {k: float(p[k]) for k in OUTPUT_KEYS}
            except (KeyError, TypeError, ValueError):
                continue
        self.profiles = out


class RemoteProfiles:
    """Stands where the training env keeps its TeamProfiles (CollabEnv.team_profiles): the env calls new_team and update as it
    always does, and they go to the agent client's Characteristic Analyzer instead. `values` is what the client reported, for
    the pages and the log; the agent's input never takes it from here (the server sends the input with the profiles at zero)."""

    def __init__(self, link):
        self.link = link

    @property
    def values(self):
        return self.link.profiles

    def new_team(self, seats):
        self.link.ask("team", seats=[int(s) for s in seats])

    def update(self, seat, turn):
        record = {k: v for k, v in turn.items()}
        for key in ("used", "leftover", "opp"):
            if key in record:
                record[key] = [[c, d, b, sorted(g)] for c, d, b, g in record[key]]
        self.link.ask("turn", seat=int(seat), record=record)

    def get(self, seat):
        return self.values.get(seat)
