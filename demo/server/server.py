"""STS2 co-op demo server: up to three people play next to the trained AI partner, each in a browser on the same network.

    python server.py --humans 2                 two people and the AI
    python server.py --humans 1 --bots 1        one person, the AI and a scripted teammate
    python server.py --humans 3 --fights 6      three people, six fights (easy, elite, boss, twice)

Most people start it with the Start file for their computer instead, which first makes a Python environment inside this
folder (.venv: numpy and gymnasium) and then runs this. Nothing is installed anywhere else.

This window is the server and only a terminal: it prints the address to open, the players join from any browser on the same
network (the host too), and the fights start once every seat is taken. The players need nothing but a browser, or the
../client folder's "Join Game.html".

The AI partner is not inside the server: it is a client of it, agent_client.py, which joins over the network as the players'
pages do. This server starts one on this computer by itself; with --no-agent-client it doesn't, and agent_client.py can be
run in another window or on another computer (it needs this folder's lib/, model/ and numpy_policy.py, and numpy).

This folder runs on its own: lib/ holds a copy of the agent's code, the Characteristic Analyzer and the game engine, and
model/ the trained agent (the 4m all-cards run) as plain numpy weights. Every fight is written to results/ as it ends.
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "lib")
PAGE = os.path.join(HERE, "web", "index.html")
MODEL = os.path.join(HERE, "model")
OUT_DIR = os.path.join(HERE, "results")

sys.path[:0] = [HERE, LIB]
os.environ["STS2_SERVER"] = os.path.join(LIB, "engine")       # collab_agent.real_engine finds the game engine here

def lan_addresses():
    """This computer's addresses that others on the network can reach, best guess first."""
    found = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))          # no packet is sent: this only picks the outgoing interface
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    out = []
    for a in found:
        if a not in out and not a.startswith("127."):
            out.append(a)
    return out or ["127.0.0.1"]




def _plain(o):
    """json.dumps for numpy numbers and sets in a turn record."""
    if hasattr(o, "item"):
        return o.item()
    if isinstance(o, (set, frozenset, tuple)):
        return sorted(o) if isinstance(o, (set, frozenset)) else list(o)
    raise TypeError(type(o).__name__)


def start_agent_client(args, room):
    """The AI partner, as its own process on this computer: agent_client.py joins this server over the network like a player."""
    cmd = [sys.executable, os.path.join(HERE, "agent_client.py"), "--host", "127.0.0.1", "--port", str(args.port), "--room", room,
           "--model", args.model, "--exit-with-server"]
    return subprocess.Popen(cmd, cwd=HERE)


# ---------------------------------------------------------------------------------------------------------------- the web side
def make_handler(game):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _send(self, code, body=b"", kind="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            return self._send(code, json.dumps(obj, default=_plain).encode())

        def do_GET(self):
            url = urlparse(self.path)
            q = parse_qs(url.query)
            if url.path == "/":
                with open(PAGE, "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if url.path == "/favicon.ico":
                return self._send(204)
            if url.path == "/agent/next":                     # the AI partner's client waits here for its next job
                if q.get("room", [""])[0].upper() != game.room:
                    return self._json(dict(error="room"), 403)
                job = game.agent.next_job(q.get("pid", [""])[0], int(q.get("since", ["-1"])[0]))
                return self._json(job, 403 if job.get("error") else 200)
            if url.path == "/state":
                if q.get("room", [""])[0].upper() != game.room:
                    return self._json(dict(error="room"), 403)
                since = int(q.get("since", ["-1"])[0])
                with game.cv:
                    game.cv.wait_for(lambda: game.tick != since, timeout=15)
                return self._json(game.state_for(q.get("pid", [""])[0]))
            return self._send(404)

        def do_POST(self):
            url = urlparse(self.path)
            try:
                row = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 20000)) or b"{}")
            except ValueError:
                return self._json(dict(ok=False), 400)
            if str(row.get("room", "")).upper() != game.room:
                return self._json(dict(ok=False, error="That room code isn't this game's."), 403)
            if url.path == "/agent/join":
                return self._json(game.agent.join(str(row.get("version", ""))[:60] or None))
            if url.path == "/agent/reply":
                return self._json(dict(ok=game.agent.reply(row.get("pid"), row.get("seq"), row.get("answer") or {})))
            if url.path == "/join":
                return self._json(game.join(row.get("name", ""), row.get("pid")))
            if url.path == "/act":
                return self._json(dict(ok=game.post(row.get("pid", ""), row.get("move") or {})))
            return self._send(404)

    return Handler


def main():
    sys.stdout.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(description="Up to three people play next to the trained agent, each in a browser on the same network.")
    ap.add_argument("--humans", type=int, default=1, choices=(1, 2, 3), help="people playing (seats 1 up)")
    ap.add_argument("--bots", type=int, default=0, help="scripted teammates in the seats left (people + bots: at most 3)")
    ap.add_argument("--bot-kind", default="continuous", help="the scripted teammates' kind (collab_agent/bots.py)")
    ap.add_argument("--fights", type=int, default=3, help="fights in the session; they climb easy, elite, boss and start again")
    ap.add_argument("--deck-preset", default="Helper", help="every seat's deck preset: Default, Small, Bloated or Helper")
    ap.add_argument("--model", default=MODEL, help="the agent: a folder with config.json and policy_numpy.npz (tools/export_model.py)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--room", default=None, help="the room code (default: 4 random letters)")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--full-hp", action="store_true", help="everyone starts every fight at full HP (default: drawn as in the tests)")
    ap.add_argument("--agent-delay", type=float, default=0.8, help="seconds the agent waits before each card, so people can follow")
    ap.add_argument("--hide-profiles", action="store_true", help="don't show the agent's profiles of the players on their pages")
    ap.add_argument("--out", default=OUT_DIR)
    ap.add_argument("--quiet", action="store_true", help="don't print the fights' moves here")
    ap.add_argument("--no-agent-client", action="store_true",
                    help="don't start the AI partner's client here: run agent_client.py yourself, in another window or on another computer")
    args = ap.parse_args()
    if args.humans + args.bots > 3:
        ap.error("people + bots can be at most 3: the agent takes the fourth seat")
    from lan_game import DECK_PRESETS, LanGame
    if args.deck_preset not in DECK_PRESETS:
        ap.error(f"--deck-preset: one of {', '.join(DECK_PRESETS)}")

    args.model_name = os.path.basename(os.path.normpath(args.model))
    try:
        with open(os.path.join(args.model, "SOURCE.txt"), encoding="utf-8") as f:
            args.model_name = f.read().split()[2]
    except (OSError, IndexError):
        pass
    game = LanGame(args)
    try:
        server = ThreadingHTTPServer(("0.0.0.0", args.port), make_handler(game))
    except OSError:
        raise SystemExit(f"Port {args.port} is in use. Close the other game window, or start this one with --port {args.port + 1}.")
    server.daemon_threads = True
    server.handle_error = lambda *_: None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    addresses = lan_addresses()
    agent_proc = None if args.no_agent_client else start_agent_client(args, game.room)
    agent_note = ("  The AI Partner is a client of this server too. Its client has started by itself\n"
                  "  in the background on this computer and joins like a player."
                  if agent_proc else
                  "  The AI Partner is a client of this server too. Start it in another window\n"
                  "  (here or on another computer with this folder):\n"
                  f"      python agent_client.py --host {addresses[0]} --port {args.port} --room {game.room}")
    seats = f"{args.humans} {'person' if args.humans == 1 else 'people'}" + (f" + {args.bots} scripted teammate{'s' * (args.bots > 1)}" if args.bots else "")
    print(f"""
==================================================================
  STS2 co-op playtest: {seats} + the AI partner
  Room code: {game.room}

  Everyone opens this in a browser (same Wi-Fi / network):""")
    for a in addresses:
        print(f"      http://{a}:{args.port}/?room={game.room}")
    print(f"""  On this computer you can also use:
      http://localhost:{args.port}/?room={game.room}
  Or open the client folder's "Join Game.html" and type
      address {addresses[0]}:{args.port}   room {game.room}

{agent_note}
  Keep this window open while you play. Ctrl+C stops the game.
  If Windows asks whether Python may use the network, allow it
  on private networks, or the others can't connect.
==================================================================
Waiting for {args.humans} {'player' if args.humans == 1 else 'players'} and the AI Partner to join...""", flush=True)
    try:
        game.run()
        while True:                         # the pages can still read the final screen
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.shutdown()
        if agent_proc is not None and agent_proc.poll() is None:
            agent_proc.terminate()


if __name__ == "__main__":
    main()
