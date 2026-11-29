"""agent_client.py against 2nd_model's Session, in-process (no network): the agent joins first and identifies, scripted
players fill the other seats, and the plugin's messages are all the agent's Brain gets. At every decision the same moment
is read a second time the training's way, real_engine.RealCombat on the session's own fight, and the two must agree on
the agent's input (every number), its action mask, each player's real danger and the move the rules leave it.
Also: the server refuses none of the agent's moves, every fight ends.
    python test_agent_client.py [fights per version, default 12]"""
import copy
import random
import sys
import time
from collections import Counter, deque
from types import SimpleNamespace

import numpy as np

import agent_client as AC
from collab_agent import real_engine as R
from collab_agent.config import N_TARGETS, A_PLAY0, A_CHOOSE0, A_WAIT, A_END, OBS_SIZE, OFF_PLAYERS, OFF_ENEMIES, OFF_CARDS, OFF_PILES
from collab_agent.observation import encode
import playtest
import session as SM                                       # 2nd_model/Server, on the path through real_engine
from GameEngine.Combat.combat import Combat
from Plugins.agent_plugin import create_plugin as _create_agent_plugin
from plugin_host import PluginGuard


class StrictGuard(PluginGuard):
    """The server's plugin wrapper, but a plugin error fails the test instead of being reported and skipped."""

    def _report(self, where):
        raise


def create_plugin():
    return StrictGuard(_create_agent_plugin(), "agent_plugin")

LINEUPS = [("waterfallgiant",), ("phantasmalgardener",) * 4, ("kinfollower", "kinfollower", "kinpriest"), ("vantom",),
           ("terroreel",), ("byrdonis",), ("soulfysh",), ("lagavulinmatriarch",), ("ceremonialbeast",), ("bygoneeffigy",),
           ("skulkingcolony",), ("phrogparasite",), ("inklet", "inklet", "inklet"), ("nibbit", "nibbit"), ("sludgespinner",)]
LEVELS = (1.0, 1.0, 0.75, 0.5, 0.25)


def where(a, b):
    """Which block of the input two vectors first differ in, for the failure message."""
    i = int(np.flatnonzero(a != b)[0])
    block = ("global" if i < OFF_PLAYERS else "players" if i < OFF_ENEMIES else "enemies" if i < OFF_CARDS else
             "cards" if i < OFF_PILES else "piles" if i < OBS_SIZE else "extra blocks")
    return f"first difference at {i} ({block}): client {a[i]} vs training {b[i]}"


class Bot:
    """A scripted player for the other seats: plays legal cards at random, sometimes ends its turn; answers at random."""

    def __init__(self, sid, rng):
        self.sid, self.rng, self.moves = sid, rng, 0

    def act(self, s):
        ally, c = s.players[self.sid], s.combat
        if not ally.is_alive():
            return None
        ask = c.choice_for(ally)
        if ask is not None:
            stop = ask.can_stop and self.rng.random() < 0.2
            return {"type": "choose", "payload": {"option_index": -1 if stop else self.rng.randrange(len(ask.options))}}
        if ally.unit_id in c.ended_turn:
            return None
        plays = [a for a in c.legal_actions(ally) if a["type"] == "play_card"]
        if plays and self.rng.random() < 0.8 and self.moves < 12:
            self.moves += 1
            a = self.rng.choice(plays)
            return {"type": "play_card", "payload": {"hand_index": a["hand_index"], "target_id": a["target_id"]}}
        self.moves = 0
        return {"type": "end_turn", "payload": {}}


def fight(model, cfg, rules, name, seed, checks):
    rng = random.Random(seed)
    lineup = rng.choice(LINEUPS)
    mates = rng.randint(1, 3)
    pool, trained = R.card_pool(), list(R.FIXED_DECKS["teamwork"])
    decks = [rng.choice([trained, list(R.STARTER) + rng.sample(pool, 8), list(R.STARTER)]) for _ in range(1 + mates)]
    s = SM.Session(combat_factory=Combat, required_players=1 + mates, plugin=create_plugin(), seed=seed)
    s.ENEMY_TYPE_IDS = lineup
    dealt = iter(decks)
    make = SM.create_ally

    def create_ally(type_id, unit_id, rng=None):
        ally = make(type_id, unit_id, rng=rng)
        ally.deck = list(next(dealt))
        return ally

    ref = {}

    def on_decide(net, obs, mask, a, held, dc):
        rc = ref["rc"]
        rc._sync()
        me = rc.allies[0]
        profiles = AC.profiles_by_seat(net, brain.state.get("profiles"))
        if dc is None:
            choice = ()
        else:
            ask = s.combat.choice_for(me)
            choice = [R._option_view(ask.options[c.index], me, c.index) for c in dc.group]
        want = encode(rc, profiles, choice, brain.waited, cfg.zero_profiles, cfg.blind_teammates, cfg.card_effects,
                      getattr(cfg, "enemy_statuses", False))
        assert obs.shape == want.shape and np.array_equal(obs, want), f"{name} seed {seed}: input differs, {where(obs, want)}"
        m = AC.action_mask(rc, dc, brain.waited, cfg, s.combat.may_wait(me))
        for x in brain.banned:
            m[x] = False
        assert np.array_equal(mask, m), f"{name} seed {seed}: mask differs at {np.flatnonzero(mask != m)}"
        n = len(rc.allies)
        assert [playtest.real_danger(net, i) for i in range(n)] == [playtest.real_danger(rc, i) for i in range(n)], "real danger differs"
        assert [net.incoming(i) for i in range(n)] == [rc.incoming(i) for i in range(n)], "incoming damage differs"
        if dc is None:
            env = SimpleNamespace(combat=rc, dc=None, action_masks=lambda: m, target_seat=lambda t: t)
            table = SimpleNamespace(partner_played=ref["played"], t=Counter())
            b = int(playtest.agent_move(env, want, model, rules, table))
            assert a == b, f"{name} seed {seed}: the client chose {a}, the training's view {b}"
            if A_PLAY0 <= a < A_CHOOSE0:                        # and the target it names is the training's
                h, t = divmod(a - A_PLAY0, N_TARGETS)
                unit = rc._target_unit(me, me.hand[h], t)
                assert net.target_unit_id(0, h, t) == (unit.unit_id if unit is not None else None), "target differs"
            ref["played"] = A_PLAY0 <= a < A_CHOOSE0
        checks["decisions"] += 1
        checks["questions answered"] += dc is not None
        checks["held by a rule"] += held
        checks["plays"] += A_PLAY0 <= a < A_CHOOSE0
        checks["waits"] += a == A_WAIT and dc is None

    brain = AC.Brain(model, cfg, rules, name, on_decide=on_decide)
    ref["played"] = False
    bots = {f"m{i}": Bot(f"m{i}", random.Random(seed * 7 + i)) for i in range(mates)}
    inbox = deque()
    SM.create_ally = create_ally
    try:
        for out in s.add_player("agent"):
            for reply in brain.receive(out[1]):
                inbox.extend(s.handle("agent", reply))
        for sid in bots:
            inbox.extend(s.add_player(sid))
    finally:
        SM.create_ally = make
    ref["rc"] = R.RealCombat(s.combat, [R.Seat(i, [], None) for i in range(len(s.combat.allies))])
    shares = [rng.choice(LEVELS) for _ in s.combat.allies]          # start hurt, as the tests and the playtest do
    for ally, share in zip(s.combat.allies, shares):
        ally.current_hp = max(1, int(round(ally.max_hp * share)))
    inbox.clear()
    for sid in ["agent"] + list(bots):
        inbox.extend(s.handle(sid, {"type": "request_state", "payload": {}}))
    calls = 0
    while s.is_running():
        calls += 1
        assert calls < 50000, f"{name} seed {seed}: the fight never ended"
        if inbox:
            sid, msg = inbox.popleft()
            if sid == "agent":
                for reply in brain.receive(msg):
                    inbox.extend(s.handle("agent", reply))
            continue
        for sid, bot in bots.items():
            move = bot.act(s)
            if move is not None:
                inbox.extend(s.handle(sid, move))
                break
        else:
            raise AssertionError(f"{name} seed {seed}: nobody can move (agent awaiting {brain.awaiting}, "
                                 f"waiting {s.combat.waiting}, ended {s.combat.ended_turn})")
    while inbox:                                                     # the end of fight messages
        sid, msg = inbox.popleft()
        if sid == "agent":
            brain.receive(msg)
    assert not brain.refused, f"{name} seed {seed}: the server refused {brain.refused}"
    assert brain.result in ("VICTORY", "DEFEAT"), brain.result
    checks["fights"] += 1
    checks["won"] += brain.result == "VICTORY"
    checks["lineups:" + "+".join(sorted(set(lineup)))] += 1
    return brain


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 12
    t0 = time.time()
    for version, model_path in (("best_paced_rules", None), ("best", None), ("allcards", "runs/allcards_4m_s1/final_model.zip")):
        rules = playtest.VERSIONS["best_paced_rules"][1] if version == "allcards" else None
        model, cfg, rules, name = AC.load_agent(None if model_path else version, model_path, rules)
        checks = Counter()
        for seed in range(1, n + 1):
            fight(model, cfg, rules, name, 7000 + seed, checks)
        lineups = sorted(k.split(":", 1)[1] for k in checks if k.startswith("lineups:"))
        print(f"ok  {name} ({', '.join(rules) or 'no rules'}): {checks['fights']} fights, {checks['won']} won, "
              f"{checks['decisions']} decisions all identical to the training's view (input, mask, danger, move), "
              f"{checks['plays']} plays, {checks['waits']} waits, {checks['questions answered']} question rounds, "
              f"{checks['held by a rule']} held by a rule; 0 refused; {len(lineups)} lineups")
    print(f"all agent-client checks passed in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
