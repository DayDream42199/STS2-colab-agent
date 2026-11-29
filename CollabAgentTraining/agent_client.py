"""The trained agent as a player on 2nd_model's server, over the network.

    (2nd_model/Server)        python main.py                                   the server, with its plugin on (Plugins.agent_plugin)
    (CollabAgentTraining)     python agent_client.py                           the agent joins as one of the players
                              python agent_client.py --version best --host 192.168.1.20 --port 5000 --delay 1

The client identifies as the agent, so the server's plugin sends it the agent's format: every card described, the
teammates' profiles, the turn, whom each Intercept covers, and a 113-slot menu of legal moves. From each state it
rebuilds the fight as the agent saw it in training (collab_agent/net_combat.py), encodes the same input, asks the model,
applies the version's play-time rules (playtest.agent_move, the same code the playtest runs) and sends the move.

What it adds for play with people, as the playtest's best-liked versions do:
  - the others go first: at the start of each turn it waits once, when it may, so a person can open
  - paced versions play one card at a time and wait after each, when they may
  - a question with more options than the agent's 3 choice slots is answered by the same divide-and-conquer rounds as
    in training, inside the client, and only the final pick is sent
  - every move carries a `decision` ({version, action, held}), which the server's combat log keeps
It reads only what the server sends and the cards' printed facts: nothing of the game that a player couldn't see."""
import argparse
import os
import queue
import sys
import time
from collections import Counter
from types import SimpleNamespace

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from collab_agent.config import (N_ACTIONS, N_TARGETS, A_END, A_PLAY0, A_CHOOSE0, A_STOP, A_WAIT)   # noqa: E402
from collab_agent.env import DivideAndConquer                                                        # noqa: E402
from collab_agent.net_combat import NetCombat                                                        # noqa: E402
from collab_agent.observation import encode                                                          # noqa: E402

STOP = -1                                     # GameEngine.Context.context.PendingChoice.STOP
MENU_WAIT = 101                               # Plugins/action_space.py: the menu's wait slot


def profiles_by_seat(net, profiles):
    """The plugin's {unit_id: {A, S, T, cA, cS, cT}} as the agent's {seat: {A, S, T, c_A, c_S, c_T}} (analyzer.OUTPUT_KEYS)."""
    out = {}
    for unit_id, p in (profiles or {}).items():
        seat = net.seat_of.get(unit_id)
        if seat:
            out[seat] = {"A": p["A"], "S": p["S"], "T": p["T"], "c_A": p["cA"], "c_S": p["cS"], "c_T": p["cT"]}
    return out


def action_mask(net, dc, waited, cfg, wait_open):
    """collab_agent.env.CollabEnv.action_masks, on a NetCombat, with the server's word on whether waiting is open now."""
    m = np.zeros(N_ACTIONS, dtype=bool)
    agent = net.players[0]
    if net.result is not None or not agent.alive:
        m[A_END] = True
        return m
    if dc is not None:
        for k in range(len(dc.group)):
            m[A_CHOOSE0 + k] = True
        if dc.can_stop():
            m[A_STOP] = True
        return m
    m[A_END] = True
    for h, t in net.legal_plays(0):
        m[A_PLAY0 + N_TARGETS * h + t] = True
    teammates_acting = any(p is not None and p.alive and not p.ended for p in net.players[1:])
    if teammates_acting and not waited and not (cfg.no_wait or cfg.blind_teammates) and wait_open:
        m[A_WAIT] = True
    return m


class Brain:
    """The agent's side of the conversation: each message from the server in, the messages to send back out. No network
    here, so a test can drive it from a Session in-process (test_agent_client.py)."""

    def __init__(self, model, cfg, rules=(), version="custom", person_first=True, on_decide=None):
        if getattr(cfg, "sort_teammates", False):
            raise ValueError("an agent trained with --sort-teammates isn't supported by the client")
        import playtest
        self.agent_move = playtest.agent_move
        self.model, self.cfg, self.rules, self.version = model, cfg, tuple(rules), version
        self.person_first = person_first
        self.on_decide = on_decide            # test hook: (net, obs, mask, action, held, dc)
        self.unit_id = None
        self.state = None                     # the last state in the agent's format
        self.ready = self.waiting = None      # from a ready_changed after that state
        self.wait_open = False                # the server's menu: may the agent wait now
        self.choice = None                    # a question waiting on the agent (choice_required)
        self.dc = None
        self.entered = {}
        self.waited = False
        self.awaiting = None                  # what confirms the move just sent
        self.opened = None                    # the turn the others were given the first move in
        self.table = SimpleNamespace(partner_played=False, t=Counter())
        self.result = None
        self.refused = []
        self.banned, self.last_action = set(), None    # moves refused in the current state
        self.moves = Counter()

    # ------------------------------------------------------------ messages in
    def receive(self, message):
        """A message in, the messages to send out: observe it, then decide."""
        out = self.observe(message)
        return out + self.decide()

    def decide(self):
        """The move to make now, if it is the agent's to make (as a list of messages, empty when it isn't)."""
        return self._decide()

    def observe(self, message):
        """Take in a message without deciding. Returns only what must answer it at once (identify, to a welcome)."""
        kind, p = message.get("type"), message.get("payload") or {}
        if kind == "welcome":
            self.unit_id = p["unit_id"]
            return [{"type": "identify", "payload": {"role": "agent"}}]
        if kind == "state" and p.get("combat"):
            if "action_mask" not in p:        # the player format, before the identify went through
                return []
            self.state, self.ready, self.waiting = p, None, None
            self.wait_open = bool(p["action_mask"][MENU_WAIT])
            self.banned = set()
            if self.unit_id not in (p["combat"].get("choices") or {}):
                self.choice, self.dc = None, None
            if self.awaiting and self.awaiting[0] == "state":
                self.awaiting = None
        elif kind == "ready_changed":
            self.ready, self.waiting = set(p.get("ready", ())), set(p.get("waiting", ()))
            if "action_mask" in p:
                self.wait_open = bool(p["action_mask"][MENU_WAIT])
            if self.awaiting == ("ready", "ended") and self.unit_id in self.ready:
                self.awaiting = None
            elif self.awaiting == ("ready", "waiting") and self.unit_id in self.waiting:
                self.awaiting = None
        elif kind == "choice_required" and p.get("unit_id") == self.unit_id:
            self.choice, self.dc = p, None
        elif kind == "effects" and p.get("source") == self.unit_id and self.awaiting == ("effects", p.get("action")):
            self.awaiting = ("state",)          # its state comes next
        elif kind == "error":
            self.refused.append(p.get("message"))
            if self.awaiting is not None and self.last_action is not None:
                self.banned.add(self.last_action)
            self.awaiting = None
        elif kind == "combat_ended":
            self.result = p.get("result")
        return []

    # ------------------------------------------------------------ deciding
    def _decide(self):
        if self.state is None or self.awaiting is not None or self.result is not None or self.unit_id is None:
            return []
        combat = self.state["combat"]
        if combat.get("phase") != "PLAYER_TURN" or combat.get("result"):
            return []
        net = NetCombat(self.state, self.unit_id, self.entered, self.ready, self.waiting)
        me = net.players[0]
        if not me.alive:
            return []
        if self.unit_id in (combat.get("choices") or {}):
            return self._answer(net) if self.choice is not None else []      # its options come in choice_required
        if me.ended or self.unit_id in net.waiting:
            return []
        if self.person_first and self.opened != net.turn:                   # the others open the turn
            self.opened = net.turn
            if self._mask(net, None)[A_WAIT]:
                self.table.partner_played = False
                return [self._send(A_WAIT, {"type": "wait", "payload": {}}, opening=True)]
        obs = self._obs(net, ())
        mask = self._mask(net, None)
        env = SimpleNamespace(combat=net, dc=None, action_masks=lambda: mask, target_seat=lambda t: t)
        held = self.table.t["partner_held_back"]
        a = int(self.agent_move(env, obs, self.model, self.rules, self.table))
        held = self.table.t["partner_held_back"] > held
        if not mask[a]:
            raise RuntimeError(f"the agent chose action {a}, which its mask doesn't allow")
        if self.on_decide:
            self.on_decide(net, obs, mask, a, held, None)
        self.table.partner_played = A_PLAY0 <= a < A_CHOOSE0        # as playtest.play_fight: a Wait clears it too
        if a == A_END:
            self.waited = False
            return [self._send(a, {"type": "end_turn", "payload": {}}, held)]
        if a == A_WAIT:
            return [self._send(a, {"type": "wait", "payload": {}}, held)]
        h, t = divmod(a - A_PLAY0, N_TARGETS)
        self.waited = False
        return [self._send(a, {"type": "play_card", "payload": {"hand_index": h, "target_id": net.target_unit_id(0, h, t)}}, held)]

    def _answer(self, net):
        """The open question, by divide and conquer (env.DivideAndConquer) inside the client; then the one pick goes out."""
        if self.dc is None:
            self.dc = DivideAndConquer(net.question(self.choice))
        while not self.dc.done:
            obs = self._obs(net, self.dc.group)
            mask = self._mask(net, self.dc)
            env = SimpleNamespace(combat=net, dc=self.dc, action_masks=lambda: mask, target_seat=lambda t: t)
            a = int(self.agent_move(env, obs, self.model, self.rules, self.table))
            if not mask[a]:
                raise RuntimeError(f"the agent chose action {a}, which its mask doesn't allow")
            if self.on_decide:
                self.on_decide(net, obs, mask, a, False, self.dc)
            if a == A_STOP:
                self.dc.stop()
            else:
                self.dc.choose(a - A_CHOOSE0)
        picks, can_stop = self.dc.picks, bool(self.choice.get("can_stop"))
        index = picks[0].index if picks else (STOP if can_stop else 0)
        self.dc, self.choice = None, None
        return [self._send(A_STOP if index == STOP else A_CHOOSE0, {"type": "choose", "payload": {"option_index": index}})]

    def _mask(self, net, dc):
        """The training mask, less any move the server refused in this same state (so a refusal can't repeat forever)."""
        m = action_mask(net, dc, self.waited, self.cfg, self.wait_open)
        for a in self.banned:
            m[a] = False
        if not m.any():
            m[A_END] = True
        return m

    def _obs(self, net, choice):
        return encode(net, profiles_by_seat(net, self.state.get("profiles")), choice, self.waited, self.cfg.zero_profiles,
                      self.cfg.blind_teammates, self.cfg.card_effects, getattr(self.cfg, "enemy_statuses", False))

    def _send(self, a, message, held=False, opening=False):
        kind = message["type"]
        self.last_action = a
        self.awaiting = {"play_card": ("effects", "play"), "choose": ("effects", "choose"),
                         "end_turn": ("ready", "ended"), "wait": ("ready", "waiting")}[kind]
        self.moves["opening wait" if opening else kind] += 1
        message["payload"]["decision"] = {"agent": self.version, "action": int(a), "held": bool(held), "opening": opening}
        return message


def load_agent(version=None, model_path=None, rules=None):
    """(model, config, rules, name) for a playtest version (playtest.VERSIONS) or a model .zip with the rules given."""
    import playtest
    import evaluate as EV
    from sb3_contrib import MaskablePPO
    if model_path is None:
        model_path, version_rules = playtest.VERSIONS[version]
        rules = version_rules if rules is None else rules
        model_path = os.path.join(HERE, model_path)
    return MaskablePPO.load(model_path, device="cpu"), EV.load_config(model_path), tuple(rules or ()), version or os.path.basename(os.path.dirname(model_path))


def run(host, port, brain, delay=0.6, verbose=True):
    """Join the server as the agent and play until the fight ends or the connection goes."""
    import socketio
    inbox = queue.Queue()
    sio = socketio.Client(reconnection=False)
    sio.on("message", lambda data: inbox.put(data))
    sio.on("disconnect", lambda *_: inbox.put(None))
    sio.connect(f"http://{host}:{port}")
    if verbose:
        print(f"connected to {host}:{port} as the agent ({brain.version})", flush=True)
    def take(data):
        """One message in; True when the connection has gone."""
        if data is None:
            print("the server closed the connection", flush=True)
            return True
        if verbose and data.get("type") == "welcome":
            print(f"playing as {data['payload']['unit_id']}", flush=True)
        if verbose and data.get("type") == "error":
            print(f"refused: {data['payload'].get('message')}", flush=True)
        for out in brain.observe(data):          # an identify answers at once
            sio.emit("message", out)
        return False

    try:
        closed = False
        while brain.result is None and not closed:
            closed = take(inbox.get())
            # The others may be moving at the same moment: take in all that comes in the next `delay` seconds (people
            # can follow the agent's last move meanwhile), then decide once, on the newest state.
            until = time.time() + delay
            while not closed:
                try:
                    closed = take(inbox.get(timeout=max(0.0, until - time.time())) if delay else inbox.get_nowait())
                except queue.Empty:
                    break
            if closed:
                break
            for out in brain.decide():
                if verbose:
                    print(f"  {out['type']} {({k: v for k, v in out['payload'].items() if k != 'decision'})}", flush=True)
                sio.emit("message", out)
    finally:
        if sio.connected:
            sio.disconnect()
    if verbose:
        print(f"fight over: {brain.result}; moves {dict(brain.moves)}; refused {len(brain.refused)}", flush=True)
    return brain.result


def main():
    ap = argparse.ArgumentParser(description="The trained agent as a networked player on 2nd_model's server.")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5000)
    ap.add_argument("--version", default="best_paced_rules", help="a playtest version (playtest.VERSIONS): model and rules")
    ap.add_argument("--model", default=None, help="instead of --version: a model .zip (its config.json beside it)")
    ap.add_argument("--rules", default=None, help="with --model: comma-separated play-time rules, e.g. paced,timing,defend")
    ap.add_argument("--delay", type=float, default=0.6, help="seconds before each move, so people can follow (0: none)")
    ap.add_argument("--no-person-first", action="store_true", help="don't wait at the start of each turn for the others")
    args = ap.parse_args()
    rules = args.rules.split(",") if args.rules else None
    model, cfg, rules, name = load_agent(None if args.model else args.version, args.model, rules)
    brain = Brain(model, cfg, rules, name, person_first=not args.no_person_first)
    run(args.host, args.port, brain, args.delay)


if __name__ == "__main__":
    main()
