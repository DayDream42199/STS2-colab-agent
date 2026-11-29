"""The AI partner: a client of the demo server, in its own process, holding the Characteristic Analyzer and the trained agent.

    python agent_client.py --room KXQP                              the server on this computer (server.py starts this by itself)
    python agent_client.py --host 192.168.1.23 --port 8765 --room KXQP        a server on another computer

It joins over the network as the players' pages do, and then answers the server's jobs (agent_link.py has the protocol):
    team     a new team: a fresh all-zero profile for each teammate seat
    turn     a teammate's finished turn: the Characteristic Analyzer (lib/CharacteristicAnalyzer) updates their profile from it
    decide   the agent's move: the server's input with the profile slots at zero; this client writes its own profiles in, the
             model (numpy_policy, model/) picks the best allowed action, and the client sends it back
It runs no game: it imports neither the game engine nor the training environment, only the analyzer, the input layout and the
model. If the server goes away it keeps trying to reach it. If the client stops, starting it again (here or on another
computer) carries the game on: the server sends it the turns so far first, so its profiles come out the same.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "lib")
sys.path[:0] = [HERE, LIB]

import numpy as np                                                          # noqa: E402

import numpy_policy                                                         # noqa: E402
from collab_agent.analyzer import TeamProfiles, profile_vector             # noqa: E402
from collab_agent.config import OFF_PLAYERS, PLAYER_SIZE, N_PLAYERS         # noqa: E402
from collab_agent.observation import S as N_STATUSES                        # noqa: E402

PROFILE_AT = 9 + N_STATUSES                    # where a player's 6 profile numbers start (observation.encode)


class Partner:
    """The agent's own state: the teammates' profiles and the model. No network here."""

    def __init__(self, model_dir):
        self.policy = numpy_policy.load(model_dir)
        self.profiles = TeamProfiles()
        self.profiles.new_team([])

    def handle(self, job):
        kind = job["kind"]
        if kind == "team":
            self.profiles.new_team(job["seats"])
            return {}
        if kind == "turn":
            record = dict(job["record"])
            for key in ("used", "leftover", "opp"):
                if key in record:
                    record[key] = [[c, d, b, set(g)] for c, d, b, g in record[key]]
            self.profiles.update(int(job["seat"]), record)
            return {}
        if kind == "decide":
            obs = np.asarray(job["obs"], dtype=np.float32)
            for seat, p in self.profiles.values.items():
                off = OFF_PLAYERS + seat * PLAYER_SIZE
                if 0 < seat < N_PLAYERS and obs[off] == 1.0:          # a teammate sitting in that seat
                    obs[off + PROFILE_AT: off + PROFILE_AT + 6] = profile_vector(p)
            action = int(self.policy.predict(obs, action_masks=np.asarray(job["mask"], dtype=bool), deterministic=True)[0])
            return dict(action=action)
        raise ValueError(f"unknown job {kind!r}")

    def report(self):
        return {str(seat): p for seat, p in self.profiles.values.items()}


class Connection:
    def __init__(self, host, port, room):
        self.base = f"http://{host}:{port}"
        self.room = room.upper()

    def post(self, path, row, timeout=30):
        req = urllib.request.Request(self.base + path, data=json.dumps(dict(row, room=self.room)).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())

    def get(self, path, timeout=30):
        with urllib.request.urlopen(self.base + path, timeout=timeout) as r:
            return json.loads(r.read())


def run(args):
    partner = Partner(args.model)
    version = os.path.basename(os.path.normpath(args.model))
    try:
        with open(os.path.join(args.model, "SOURCE.txt"), encoding="utf-8") as f:
            version = f.read().split()[2]
    except (OSError, IndexError):
        pass
    link = Connection(args.host, args.port, args.room)
    pid, since, told, lost_at = None, -1, False, None
    while True:
        try:
            if pid is None:
                pid = link.post("/agent/join", dict(version=version))["pid"]
                since = -1
                print(f"AI Partner client: joined the game at {link.base}, room {link.room}.", flush=True)
                told = False
            job = link.get(f"/agent/next?room={link.room}&pid={pid}&since={since}")
            lost_at = None
            for old in job.get("catch_up", ()):        # joined again: rebuild the profiles from the turns so far
                partner.handle(old)
            if job.get("kind") in (None, "none"):
                continue
            answer = partner.handle(job)
            answer["profiles"] = partner.report()
            link.post("/agent/reply", dict(pid=pid, seq=job["seq"], answer=answer))
            since = job["seq"]
        except urllib.error.HTTPError as e:
            if e.code == 403:                  # another AI Partner client took the seat, or the room code is wrong
                body = {}
                try:
                    body = json.loads(e.read())
                except ValueError:
                    pass
                if body.get("error") == "room":
                    raise SystemExit(f"Room {link.room} isn't the game at {link.base}.")
                if body.get("error") == "pid":
                    raise SystemExit("Another AI Partner client has joined this game; this one stops.")
            time.sleep(1)
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
            if not told:
                print(f"AI Partner client: can't reach the server at {link.base}; trying again...", flush=True)
                told = True
            lost_at = lost_at or time.time()
            if args.exit_with_server and pid is not None and time.time() - lost_at > 10:
                return                              # started by server.py, which has gone: stop with it
            time.sleep(1)


def main():
    ap = argparse.ArgumentParser(description="The AI partner: joins a demo server over the network and plays seat 0.")
    ap.add_argument("--host", default="127.0.0.1", help="the server's address (server.py prints it)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--room", required=True, help="the room code the server printed")
    ap.add_argument("--model", default=os.path.join(HERE, "model"), help="a folder with config.json and policy_numpy.npz")
    ap.add_argument("--exit-with-server", action="store_true", help="stop once the server has been gone for 10 s (server.py starts it so)")
    args = ap.parse_args()
    try:
        run(args)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
