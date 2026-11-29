"""The game side of the demo server: seats, turns, the agent's moves, what each page shows, and the session log.

The AI partner is a client of this server, as the people are: agent_client.py, in a process of its own (server.py starts one
on this computer unless told not to, or it runs on another one). The server keeps the game and sends it, through agent_link,
what it sees and each teammate's finished turn; the client's Characteristic Analyzer keeps the profiles and its model picks
the move. Nothing of the agent runs in here.

Seats: the agent is seat 0 ("AI Partner"), the people seats 1 up, any scripted teammates (--bots) after them. Every seat is
dealt a deck preset (Helper by default: 4 Block, 5 attacks, 3 skills, 2 powers and 3 cards aimed at a teammate), drawn from
the deck the agent was trained with. Nothing in the agent's input or the engine is changed: each person is a teammate in a
seat, exactly as a scripted bot is in training, and the Characteristic Analyzer builds a profile of each of them from their
turns, which is what the agent sees of them.

Turns, as in the real game, are simultaneous:
  - everyone still in the turn can play cards, in any order;
  - Pass lets the others move. When every person still in the turn has passed, the agent moves, as it does after a Wait in
    the one-player playtest. A card played by anyone (a person, the agent or a bot) takes back everyone else's pass, so
    they get to move again;
  - the agent's own Wait hands back to the people; End turn is final for the round, and the enemies act once every
    player has ended. After the agent has ended, a person can only pass while another person is still deciding.

The deck presets, starting HP levels, fight ladder and danger count are the one-player playtest's
(CollabAgentTraining/playtest.py), copied here so this folder runs on its own.
"""
import dataclasses
import json
import os
import queue
import random
import secrets
import string
import threading
import time
from collections import Counter, defaultdict

import numpy as np

import collab_agent.env as E
from collab_agent import real_engine as R
from agent_link import AgentLink, RemoteProfiles
from collab_agent.bots import Bot
from collab_agent.config import EnvConfig, RewardWeights
from collab_agent.final_reward import FinalRewardConfig, PenaltyWeights, CollabSettings
from GameEngine.Combat.combat import CombatPhase

KEEP_LINES = 400
AGENT = 0

# ---------------------------------------------------------------------------------------------------------------- from playtest.py
# Deck presets: how many cards of each kind every player gets, drawn from the deck the agent was trained with (its config's
# real_deck), as many copies as that deck holds, so a Strike is likelier than an Uppercut and the agent never meets a card it
# hasn't seen. helper: a card aimed at a teammate or every player.
DECK_PRESETS = {"Default": dict(block=4, attack=5, skill=3, power=2),
                "Small": dict(block=2, attack=3, skill=1, power=1),
                "Bloated": dict(block=7, attack=10, skill=5, power=4),
                "Helper": dict(block=4, attack=5, skill=3, power=2, helper=3)}
# Cards the whole team holds at most one copy of, and how often it keeps that one when the deal gave it any (Beacon of Hope
# doesn't stack). Extra copies become another card of the same kind.
TEAM_LIMIT = {"beacon_of_hope": 0.5}
LEVELS = (1.0, 1.0, .75, .5, .25)               # starting HP as a share of max, drawn per player, as in the tests
LADDER = ("easy", "elite", "boss")              # fight n is LADDER[(n - 1) % 3]
LADDER_POOLS = {"easy": "HALLWAY", "elite": "ELITES", "boss": "BOSSES"}


def real_danger(rc, seat):
    """HP a player would lose in the coming enemy turn, through their Block, following Intercept (Combat._intercept)."""
    ally = rc.allies[seat]
    if not ally.is_alive():
        return 0

    def cover_of(victim):
        for other in rc.allies:
            st = other.get_status("intercepting") if other is not victim and other.is_alive() else None
            if st is not None and st.amount > 0 and victim in st.covered:
                return other
        return None

    taken = sum(rc.incoming(s) for s, v in enumerate(rc.allies) if v.is_alive() and cover_of(v) is ally)
    if cover_of(ally) is None:
        taken += rc.incoming(seat)
    return max(0, taken - ally.block)


def card_kinds(cards):
    """A deck's cards by kind, every copy kept: block (a skill that gives Block), skill (one that doesn't), attack, power, and
    helper (aimed at a teammate or every player). A helper card is also a block or skill card."""
    kinds = defaultdict(list)
    for card in cards:
        s = R._static(card)
        if s.type in ("attack", "power"):
            kinds[s.type].append(card)
        elif s.type == "skill":
            kinds["block" if s.blocks else "skill"].append(card)
        if s.target in ("single_ally", "all_ally"):
            kinds["helper"].append(card)
    return kinds


def deal_decks(dice, cards, preset, players):
    """One deck per player from a preset, each card drawn at random from that kind of card in `cards`, then TEAM_LIMIT applied:
    at most one copy of each such card in the team (kept with its chance), every other copy becomes another card of its kind."""
    kinds = card_kinds(cards)
    decks = [[str(c) for kind, n in DECK_PRESETS[preset].items() for c in dice.choice(kinds[kind], size=n)] for _ in range(players)]
    for card, keep in TEAM_LIMIT.items():
        spots = [(p, i) for p, deck in enumerate(decks) for i, c in enumerate(deck) if c == card]
        if not spots:
            continue
        kind = next(k for k in ("attack", "power", "block", "skill") if any(str(c) == card for c in kinds[k]))
        others = [c for c in kinds[kind] if str(c) != card and str(c) not in TEAM_LIMIT]
        if not others:
            continue
        kept = int(dice.integers(len(spots))) if dice.random() < keep else None
        for n, (p, i) in enumerate(spots):
            if n != kept:
                decks[p][i] = str(dice.choice(others))
    return decks


def load_config(model_dir):
    """The run's EnvConfig from its config.json (evaluate.config_from_dict)."""
    with open(os.path.join(model_dir, "config.json")) as f:
        d = json.load(f)
    d = {k: v for k, v in d.items() if k in EnvConfig.__dataclass_fields__}
    d["reward"] = RewardWeights(**d["reward"])
    d["teammate_types"] = tuple(d["teammate_types"])
    if "final" in d:
        f = d["final"]
        d["final"] = FinalRewardConfig(PenaltyWeights(**f["penalty"]), CollabSettings(**f["collab"]), f["total_timesteps"])
    return EnvConfig(**d)


# ---------------------------------------------------------------------------------------------------------------- the table
class LanTable:
    """One fight's hooks into the engine: the people's moves come from their pages, everyone's moves go to the feed."""

    def __init__(self, game, rc):
        self.game, self.rc, self.R = game, rc, game.R
        self.events = []
        self.ko_round = {}
        self.t = Counter()
        self._orig = {k: getattr(rc, k) for k in ("play", "bot_step", "bot_finish_turn", "_bot_answer", "_end_round", "end_turn", "_note")}
        rc.play, rc.bot_step, rc.bot_finish_turn, rc._bot_answer = self._play, self._step, self._finish, self._answer
        rc._end_round, rc.end_turn, rc._note = self._end_round, self._end_turn, self._note

    # ------------------------------------------------------------ the people's turns
    def _step(self, seat):
        """In the agent's Wait (env.step calls this once per teammate): the people get one phase together, bots their one move."""
        if seat not in self.game.humans:
            return self._orig["bot_step"](seat)
        if self.game.step_key is self.game.ran_key:
            return False
        self.game.ran_key = self.game.step_key
        return self.game.human_phase(final=False)

    def _finish(self, seat):
        """The agent has ended its turn (or is knocked out): the people play the turn out."""
        if seat not in self.game.humans:
            return self._orig["bot_finish_turn"](seat)
        self.game.human_phase(final=True)

    def _answer(self, seat):
        if seat not in self.game.humans:
            return self._orig["_bot_answer"](seat)
        self.game.ask_pick(seat)

    # ------------------------------------------------------------ everyone's moves, to the feed and the record
    def _play(self, seat, h, t):
        rc, g = self.rc, self.game
        ally = rc.allies[seat]
        s = self.R._static(ally.hand[h])
        target = g.target_name(t, s.target)
        enemies = {e.unit_id: e.current_hp + e.block for e in rc.combat.enemies}
        blocks, turn = [a.block for a in rc.allies], rc.turn
        out = self._orig["play"](seat, h, t)
        self.events.append((turn, seat, s.name, target))
        self.t[f"cards_{seat}"] += 1
        parts = []
        if rc.turn == turn:
            dealt = sum(max(0, before - e.current_hp - e.block) for e in rc.combat.enemies for u, before in enemies.items() if u == e.unit_id)
            if dealt:
                parts.append(f"{dealt} damage")
            for i, (a, b) in enumerate(zip(rc.allies, blocks)):
                if a.block > b:
                    parts.append(f"{g.names[i]} +{a.block - b} Block")
        g.say(f"{g.names[seat]} plays {s.name}" + (f" on {target}" if target else "") + (": " + ", ".join(parts) if parts else "") + ".")
        g.unpass(except_seat=seat)
        g.publish()
        return out

    def _note(self, results, before):
        rc = self.rc
        ids = {e.unit_id for e in rc.combat.enemies}
        for r in self.R._flat(results):
            seat = rc.seat_of.get(r.get("source_id"))
            if seat is not None and r.get("effect_id") == "instant_damage" and r.get("target_id") in ids:
                self.t[f"damage_{seat}"] += r.get("amount") or 0
        return self._orig["_note"](results, before)

    def _end_turn(self, seat):
        self.game.say(f"{self.game.names[seat]} ends their turn.")
        out = self._orig["end_turn"](seat)
        self.game.publish()
        return out

    def _end_round(self):
        rc, g = self.rc, self.game
        hp = [a.current_hp for a in rc.allies]
        g.say("The enemies act.", kind="enemy")
        out = self._orig["_end_round"]()
        for seat, a in enumerate(rc.allies):
            if hp[seat] > 0 and not a.is_alive():
                g.say(f"{g.names[seat]} is knocked out.")
                self.ko_round.setdefault(seat, rc.turn)
            elif a.current_hp < hp[seat]:
                g.say(f"{g.names[seat]} loses {hp[seat] - a.current_hp} HP, now {a.current_hp}.")
        if rc.result is None:
            g.say(f"Round {rc.turn}", kind="round")
        g.publish()
        return out


# ---------------------------------------------------------------------------------------------------------------- the game
class LanGame:
    def __init__(self, args):
        self.args = args
        self.room = (args.room or "".join(random.choice(string.ascii_uppercase.replace("O", "").replace("I", "")) for _ in range(4))).upper()
        self.cv = threading.Condition()
        self.moves = queue.Queue()
        self.tick = 0
        self.players = {}                         # seat -> dict(name, pid, seen)
        self.humans = list(range(1, args.humans + 1))
        self.bots = list(range(args.humans + 1, args.humans + 1 + args.bots))
        self.names = {AGENT: "AI Partner", **{s: f"Bot {i}" if len(self.bots) > 1 else "Bot" for i, s in enumerate(self.bots, start=1)}}
        self.phase = "lobby"
        self.heading = ""
        self.lines, self.total = [], 0
        self.prompts = {}                          # seat -> what they can answer now
        self.passed = set()
        self.picking = None                        # the seat answering a question, while the others wait
        self.agent_moving = False
        self.views = {}
        self.common = {}
        self.result = None
        self.ready = set()
        self.history = {}                          # seat -> [[A, S, T, c_A, c_S, c_T], ...] over the whole session
        self.table = None
        self.env = None
        self.step_key = self.ran_key = None
        self.seq = 0
        self.agent = AgentLink(say=self.say)      # the AI partner: a separate client (agent_client.py), never run in here

    # ------------------------------------------------------------ talking to the pages
    def say(self, line, kind=""):
        line = line.strip()
        if not line:
            return
        with self.cv:
            self.total += 1
            self.lines = (self.lines + [[line, kind]])[-KEEP_LINES:]
        if not self.args.quiet:
            print(("  " if kind not in ("round", "fight") else "") + line, flush=True)

    def unpass(self, except_seat=None):
        """A card was played: everyone else who had passed gets to move again."""
        self.passed = {s for s in self.passed if s == except_seat}

    def _bump(self):
        with self.cv:
            self.tick += 1
            self.cv.notify_all()

    def publish(self):
        """Every page's view, worked out here in the game's thread so the web threads never touch the engine."""
        common = dict(phase=self.phase, heading=self.heading, room=self.room, lines=list(self.lines), total=self.total,
                      need=len(self.humans), joined=[self.players[s]["name"] for s in sorted(self.players)],
                      result=self.result, ready=[self.names[s] for s in sorted(self.ready)],
                      show_profiles=not self.args.hide_profiles, agent_here=self.agent.connected)
        views = {}
        if self.table is not None and self.env is not None:
            self._note_profiles()
            for seat in self.humans:
                views[seat] = self.table_view(seat)
            common["profiles"] = self.profile_view() if not self.args.hide_profiles else []
        with self.cv:
            self.common, self.views = common, views
        self._bump()

    def state_for(self, pid):
        with self.cv:
            seat = next((s for s, p in self.players.items() if p["pid"] == pid), None)
            out = dict(self.common, tick=self.tick, me=None)
            if seat is not None:
                out["me"] = dict(seat=seat, name=self.players[seat]["name"])
                out.update(self.views.get(seat, {}))
                out["prompt"] = self.prompts.get(seat)
            return out

    def join(self, name, pid=None):
        name = " ".join(str(name).split())[:20]
        with self.cv:
            for s, p in self.players.items():
                if pid and p["pid"] == pid:
                    return dict(ok=True, pid=pid, seat=s)
            if not name:
                return dict(ok=False, error="Please type a name.")
            for s, p in self.players.items():
                if p["name"].lower() == name.lower():
                    if len(self.players) == len(self.humans):        # the game is full: the same name takes its seat back
                        return dict(ok=True, pid=p["pid"], seat=s)
                    return dict(ok=False, error="Someone has that name already. Please pick another.")
            free = [s for s in self.humans if s not in self.players]
            if not free:
                return dict(ok=False, error="The game is full. If you were playing, type the same name as before.")
            seat, pid = free[0], secrets.token_urlsafe(12)
            self.players[seat] = dict(name=name, pid=pid)
            self.names[seat] = name
        print(f"  {name} joined ({len(self.players)} of {len(self.humans)}).", flush=True)
        self.publish()
        return dict(ok=True, pid=pid, seat=seat)

    def post(self, pid, move):
        with self.cv:
            seat = next((s for s, p in self.players.items() if p["pid"] == pid), None)
        if seat is None:
            return False
        self.moves.put((seat, move))
        return True

    def next_move(self, seats):
        """The next move from one of these seats; anything else that came in is dropped."""
        while True:
            try:
                seat, move = self.moves.get(timeout=.25)
            except queue.Empty:
                continue
            if seat in seats:
                return seat, move

    # ------------------------------------------------------------ the people's moves
    def _alive(self, seat):
        return self.table.rc.allies[seat].is_alive()

    def _ended(self, seat):
        rc = self.table.rc
        return rc.allies[seat].unit_id in rc.combat.ended_turn

    def _agent_can_move(self):
        return self._alive(AGENT) and not self._ended(AGENT)

    def _owed_picks(self):
        rc = self.table.rc
        for s in self.humans:
            while rc.result is None and self._alive(s) and rc.combat.choice_for(rc.allies[s]) is not None:
                self.ask_pick(s)

    def human_phase(self, final):
        """The people move, in any order, until every one still in the turn has passed or ended. final: the agent can't
        move any more this turn, so a pass only waits on another person, and the phase runs until the people have ended."""
        rc = self.table.rc
        turn, changed = rc.turn, False
        self.passed = set()
        while rc.result is None and rc.turn == turn and rc.combat.phase == self.R.CombatPhase.PLAYER_TURN:
            self._owed_picks()
            if rc.result is not None or rc.turn != turn:
                break
            active = [s for s in self.humans if self._alive(s) and not self._ended(s)]
            if not active:
                break
            if all(s in self.passed for s in active):
                if not final:
                    break
                self.passed = set()                 # nobody left to hand over to: everyone moves again
            can_pass = {s: (not final and self._agent_can_move()) or any(o != s and o not in self.passed for o in active) for s in active}
            self.prompts = {s: dict(kind="move", can_pass=can_pass[s], passed=s in self.passed, final=final) for s in active}
            self.publish()
            seat, move = self.next_move(active)
            kind = move.get("type")
            if kind == "pass":
                if can_pass[seat] and seat not in self.passed:
                    self.passed.add(seat)
                    self.say(f"{self.names[seat]} passes.")
            elif kind == "unpass":
                self.passed.discard(seat)
            elif kind == "end":
                self.passed.discard(seat)
                rc.end_turn(seat)
                changed = True
            elif kind == "play":
                h, t = move.get("h"), move.get("t")
                ally = rc.allies[seat]
                if (h, t) in rc.legal_plays(seat) and self.R._static(ally.hand[h]).name == move.get("card"):
                    self.prompts = {}
                    rc.play(seat, h, t)
                    self.passed.discard(seat)
                    while rc.result is None and rc.combat.choice_for(ally) is not None:
                        self.ask_pick(seat)
                    changed = True
        self.prompts = {}
        self.passed = set()
        self.publish()
        return changed

    def ask_pick(self, seat):
        """A question for one person (pick a card); the others wait for them."""
        rc = self.table.rc
        q = rc.pending_question(seat)
        if q is None:
            return
        options = []
        for i, c in enumerate(q.options):
            try:
                text = self.card_text(self.R.create_card(c.ref), None, None)
            except KeyError:
                text = ""
            options.append(dict(k=i, name=c.defn.name, text=text))
        self.seq += 1
        prompts, self.prompts = self.prompts, {seat: dict(kind="pick", seq=self.seq, text="Choose a card", options=options, can_stop=q.min_picks == 0)}
        self.picking = seat
        self.publish()
        while True:
            got, move = self.next_move([seat])
            if move.get("type") == "pick" and move.get("seq") == self.seq:
                k = move.get("k")
                if k is None and q.min_picks == 0:
                    rc.answer_question([], seat)
                    break
                if isinstance(k, int) and 0 <= k < len(q.options):
                    rc.answer_question([q.options[k]], seat)
                    break
        self.picking = None
        self.prompts = {s: p for s, p in prompts.items() if p.get("kind") == "move"}
        self.publish()

    # ------------------------------------------------------------ what each page shows
    @staticmethod
    def card_text(card, holder, block):
        from GameEngine.Cards._text import card_text
        return card_text(card, holder, block)

    def target_name(self, t, card_target):
        rc = self.table.rc
        if card_target == "single_enemy":
            e = rc.enemies[t - 4]
            return e.unit.name if e is not None else "an enemy"
        if card_target == "single_ally":
            return self.names[t]
        return ""

    def intent_text(self, enemy, viewer):
        rc = self.table.rc
        intent = rc.combat._enemy_dict(enemy).get("intent") or {}
        kind, name = intent.get("type"), intent.get("name", "")
        if kind == "attack":
            hit = intent.get("damage", {}).get(rc.allies[viewer].unit_id, intent.get("amount", 0))
            hits = intent.get("hits", 1) or 1
            more = " and gains Block" if intent.get("block") else ""
            return f"{name}: attacks every player for {hit} x {hits}{more}" if hits > 1 else f"{name}: attacks every player for {hit}{more}"
        if kind == "block":
            return f"{name}: gains Block"
        if kind == "stun":
            return "Stunned"
        return f"{name}: {str(kind).replace('_', ' ')}" if kind else "nothing"

    def status_parts(self, unit):
        return [f"{sid.replace('_', ' ').title()} {amount}" for sid, amount in self.R._statuses(unit).items() if amount]

    def hand_view(self, seat):
        rc = self.table.rc
        ally = rc.allies[seat]
        costs, blocks = rc.combat.hand_costs(ally), rc.combat.hand_blocks(ally)
        out = []
        for i, ref in enumerate(ally.hand):
            s = self.R._static(ref)
            try:
                text = self.card_text(self.R.create_card(ref), ally, blocks[i])
            except KeyError:
                text = ""
            out.append(dict(name=s.name, cost="-" if costs[i] is None else costs[i], text=text, type=s.type))
        return out

    def table_view(self, viewer):
        rc = self.table.rc
        enemies = []
        for e in rc.enemies:
            if e is None:
                continue
            nxt = self.intent_text(e.unit, viewer)
            enemies.append(dict(t=4 + e.slot, letter="abcdef"[e.slot], name=e.unit.name, hp=e.hp, max_hp=e.max_hp, block=e.block,
                                alive=bool(e.alive), statuses=self.status_parts(e.unit), next=nxt, attacks="attacks every player" in nxt,
                                intangible=self.R._statuses(e.unit).get("intangible", 0) > 0))
        players = []
        for seat in sorted(range(len(rc.allies)), key=lambda x: (x != viewer, x)):
            a = rc.allies[seat]
            alive = a.is_alive()
            role = "ai" if seat == AGENT else "human" if seat in self.humans else "bot"
            players.append(dict(t=seat, name=self.names[seat], role=role, you=seat == viewer, hp=a.current_hp, max_hp=a.max_hp, block=a.block,
                                energy=a.energy, max_energy=a.max_energy, danger=real_danger(rc, seat), statuses=self.status_parts(a), alive=alive,
                                ended=a.unit_id in rc.combat.ended_turn, passed=seat in self.passed,
                                hand=self.hand_view(seat) if alive and seat != viewer else []))
        me = rc.allies[viewer]
        hand = self.hand_view(viewer) if me.is_alive() else []
        moves = {}
        for h, t in rc.legal_plays(viewer):
            moves.setdefault(h, []).append(t)
        for h, card in enumerate(hand):
            target = self.R._static(me.hand[h]).target
            card["moves"] = [dict(t=t, to=self.target_name(t, target) or "") for t in moves.get(h, [])]
            card["aim"] = target in ("single_enemy", "single_ally")
        waiting_on = [self.names[s] for s in self.humans if s in self.prompts and s not in self.passed]
        status = ("" if self.prompts.get(viewer, {}).get("kind") == "move" and viewer not in self.passed else
                  f"{self.names[self.picking]} is choosing a card." if self.picking not in (None, viewer) else
                  "AI Partner is moving." if self.agent_moving else
                  ("Waiting for " + " and ".join(waiting_on) + ".") if waiting_on else "")
        return dict(table=dict(round=rc.turn, enemies=enemies, players=players, hand=hand), status=status,
                    others_passed=[self.names[s] for s in self.passed if s != viewer])

    def _note_profiles(self):
        values = self.env.team_profiles.values
        for seat, p in values.items():
            row = [round(float(p.get(k, 0.0)), 4) for k in ("A", "S", "T", "c_A", "c_S", "c_T")]
            hist = self.history.setdefault(seat, [])
            if not hist or hist[-1] != row:
                hist.append(row)

    def profile_view(self):
        out = []
        for seat in sorted(self.env.team_profiles.values):
            if seat >= len(self.table.rc.allies):
                continue
            hist = self.history.get(seat, [[0.0] * 6])
            out.append(dict(seat=seat, name=self.names[seat], role="human" if seat in self.humans else "bot",
                            now=hist[-1], hist=[h[:3] for h in hist[-40:]]))
        return out

    # ------------------------------------------------------------ the session
    def run(self):
        R.CombatPhase = CombatPhase
        self.R = R

        class HumanBot(Bot):
            name = "human"

            def act(self, combat, seat):
                raise RuntimeError("a person's moves go through LanGame.human_phase")

        seed = self.args.seed if self.args.seed is not None else int(time.time())
        rng = np.random.default_rng(seed)
        make_bot = E.make_bot
        E.make_bot = lambda kind, r: HumanBot() if kind == "human" else make_bot(kind, r)
        # zero_profiles: the input the server sends leaves the teammates' profiles at 0; the agent client puts in its own
        cfg = dataclasses.replace(load_config(self.args.model), team_fights=10 ** 6, start_hp=None, profile_dir=None,
                                  min_teammates=1, max_teammates=3, zero_profiles=True)
        kinds = ["human"] * len(self.humans) + [self.args.bot_kind] * len(self.bots)
        players = 1 + len(kinds)
        plan = {}

        def new_fight(_rng, seats, _cfg):
            for seat, deck in zip(seats, plan["decks"]):
                seat.deck = list(deck)
            rc = R.start_fight(plan["lineup"], seats, cfg.real_ally, plan["seed"])
            rc.set_start_hp(plan["shares"])
            self.table = LanTable(self, rc)
            return rc

        def lead():
            """The start of a round: the people first, then each bot's usual chance of acting before the agent looks."""
            if self.table.rc.turn == 1:
                self.say("Round 1", kind="round")
            self.human_phase(final=False)
            c = env.combat
            for s in self.bots:
                p = c.players[s]
                if p is not None and p.alive and env.rng.random() < env.cfg.teammate_lead_prob:
                    for _ in range(int(env.rng.integers(1, 3))):
                        c.bot_step(s)

        R.new_fight = new_fight
        env = E.CollabEnv(cfg, seed=seed, fixed_team=kinds)
        env.team_profiles = RemoteProfiles(self.agent)       # profiles: the agent client's Characteristic Analyzer
        env.set_ctime(cfg.final.total_timesteps)
        env._teammate_lead = lead
        self.env = env

        os.makedirs(self.args.out, exist_ok=True)
        path = os.path.join(self.args.out, time.strftime("%Y%m%d_%H%M%S") + f"_{self.room}.jsonl")
        log = open(path, "a", encoding="utf-8")
        write = lambda row: (log.write(json.dumps(row) + "\n"), log.flush())

        self.publish()
        while len(self.players) < len(self.humans) or not self.agent.connected:         # the lobby: the people and the AI Partner
            time.sleep(.2)
        write(dict(kind="session", time=time.strftime("%Y%m%d_%H%M%S"), seed=seed, model=self.agent.version or self.args.model_name, humans=[self.names[s] for s in self.humans],
                   bots=len(self.bots), bot_kind=self.args.bot_kind, deck_preset=self.args.deck_preset, fights=self.args.fights))
        print(f"\nEveryone is here: {', '.join(self.names[s] for s in self.humans)}. Starting.", flush=True)
        dice = np.random.default_rng(seed + 1)
        wins = 0
        for n in range(1, self.args.fights + 1):
            level = LADDER[(n - 1) % len(LADDER)]
            pool = getattr(R, LADDER_POOLS[level])
            plan.clear()
            plan.update(lineup=tuple(pool[int(rng.integers(len(pool)))]), level=level, seed=int(rng.integers(2 ** 31)),
                        shares=[1.0] * players if self.args.full_hp else [float(rng.choice(LEVELS)) for _ in range(players)])
            plan["decks"] = deal_decks(dice, cfg.real_deck, self.args.deck_preset, players)
            self.phase, self.result, self.ready = "fight", None, set()
            self.heading = f"Fight {n} of {self.args.fights} · {level.capitalize()} · {self.args.deck_preset} deck"
            self.say(f"=== {self.heading} ===", kind="fight")
            obs, _ = env.reset()
            done, info = False, {}
            while not done:
                mask = env.action_masks()
                a = int(self.agent.ask("decide", obs=[float(x) for x in obs], mask=[bool(m) for m in mask])["action"])
                if not 0 <= a < len(mask) or not mask[a]:
                    self.say("The AI Partner's client sent a move that isn't allowed now; it ends its turn.")
                    a = 0
                self.step_key = object()
                if a not in (0, 105) or env.dc is not None:        # a card or an answer: a moment so the people can follow
                    self.agent_moving = True
                    self.publish()
                    time.sleep(self.args.agent_delay)
                    self.agent_moving = False
                elif a == 105:
                    self.say("AI Partner waits to see what you do.")
                obs, _, done, _, info = env.step(a)
            summary = info["episode_summary"]
            rc = env.combat
            win = bool(summary["win"])
            wins += win
            self.say("The team won!" if win else "The team lost.", kind="fight")
            self.result = dict(n=n, of=self.args.fights, win=win, rounds=int(summary["rounds"]), last=n == self.args.fights,
                               players=[dict(name=self.names[s], hp=a.current_hp, max_hp=a.max_hp, alive=bool(a.is_alive()),
                                             damage=self.table.t.get(f"damage_{s}", 0), cards=self.table.t.get(f"cards_{s}", 0))
                                        for s, a in enumerate(rc.allies)])
            write(dict(kind="fight", n=n, level=level, lineup=list(plan["lineup"]), seed=plan["seed"], start_shares=plan["shares"],
                       decks=plan["decks"], names={s: self.names[s] for s in range(players)}, humans=self.humans, bots=self.bots,
                       win=win, rounds=int(summary["rounds"]), score=float(summary["score_std"]),
                       end_hp=[a.current_hp for a in rc.allies], max_hp=[a.max_hp for a in rc.allies], alive=[bool(a.is_alive()) for a in rc.allies],
                       damage=[self.table.t.get(f"damage_{s}", 0) for s in range(players)], events=[list(e) for e in self.table.events],
                       profiles={s: h for s, h in self.history.items()}))
            self._print_profiles()
            self.phase = "between"
            self.publish()
            if n < self.args.fights:
                while len(self.ready) < len(self.humans):         # every person clicks "Next fight"
                    seat, move = self.next_move(self.humans)
                    if move.get("type") == "ready":
                        self.ready.add(seat)
                        self.publish()
        self.phase = "done"
        self.publish()
        log.close()
        print(f"\nAll {self.args.fights} fights played, {wins} won. Saved to {path}\nYou can close this window.", flush=True)

    def _print_profiles(self):
        if not self.history:
            return
        print("  What the agent's Characteristic Analyzer makes of each teammate now (A aggression, S scaling, T teamwork, -1 to 1; c confidence):")
        for seat, hist in sorted(self.history.items()):
            if seat in self.names:
                A, S, T, cA, cS, cT = hist[-1]
                print(f"    {self.names[seat]:<14} A {A:+.2f} (c {cA:.2f})   S {S:+.2f} (c {cS:.2f})   T {T:+.2f} (c {cT:.2f})", flush=True)
