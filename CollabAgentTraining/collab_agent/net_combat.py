"""The agent's view of a fight it plays over the network, built from what the server's plugin (2nd_model's
Plugins/agent_plugin.py) sends a client that identified as the agent, in the shape real_engine.RealCombat gives the encoder,
the action mask and the play-time rules. Nothing here reads the server's game: only the messages, and the cards' own
printed facts (real_engine._static, card_effects), which any player knows.

Seats: 0 is the agent, then the other players in the order the state lists them (the plugin's target slots 7-9 use the
same order). The views mirror real_engine's line by line (_hand_view, _pile_view, _option_view, PlayerView, EnemyView,
_incoming); test_agent_client.py checks that the agent's input, mask and rule decisions come out identical."""
from types import SimpleNamespace

from . import real_engine as R
from .config import N_PLAYERS, N_ENEMIES
from .engine import Question
from GameEngine.Cards._card_ref import CardRef

X_COST = R._Card.X_COST


def card_ref(card_id, upgraded):
    return CardRef(card_id, upgraded=bool(upgraded))


class NetUnit:
    """A player or an enemy as the state shows it, with the names the rules read off the engine's units."""

    def __init__(self, d):
        self.unit_id, self.name = d["unit_id"], d.get("name")
        self.current_hp, self.max_hp, self.block = d["current_hp"], d["max_hp"], d.get("block", 0) or 0
        self.statuses = {sid: SimpleNamespace(amount=amount, covered=[]) for sid, amount in (d.get("statuses") or {}).items()}
        self.energy, self.max_energy = d.get("energy", 0) or 0, d.get("max_energy", 0) or 0
        self.hand = [card_ref(c, up) for c, up in zip(d.get("hand", ()), d.get("hand_upgraded", ()))]
        self.blowing = d.get("blowing")

    def is_alive(self):
        return self.current_hp > 0

    def get_status(self, sid):
        return self.statuses.get(sid)


class NetPlayer:
    """real_engine.PlayerView, from a player's state."""

    def __init__(self, seat, unit, d):
        self.seat, self.unit, self.bot = seat, unit, None
        self.hp, self.max_hp, self.block = unit.current_hp, unit.max_hp, unit.block
        self.energy, self.max_energy = unit.energy, unit.max_energy
        self.alive = unit.is_alive()
        self.statuses = R._statuses(unit)
        self.ended = bool(d.get("ended_turn")) or not self.alive
        self.hand = _hand_view(unit, d) if self.alive else []
        piles = d.get("piles") or {}
        self.draw, self.discard, self.exhaust = (_pile_view(piles.get(k, ())) for k in ("draw", "discard", "exhaust"))
        self.history = None


def _hand_view(unit, d):
    """real_engine._hand_view: costs and damage from hand_cost / hand_damage, Block from the plugin's hand_cards
    (Plugins/card_groups.describe_hand, Combat.hand_blocks)."""
    out = []
    for i, ref in enumerate(unit.hand):
        s = R._static(ref)
        cost = d["hand_cost"][i]
        cost = unit.energy if cost == X_COST else (cost or 0)
        hits = s.hits * (unit.energy if s.x_cost else 1)
        hit, blk = d["hand_damage"][i] or 0, d["hand_cards"][i]["block"] or s.teammate_block
        out.append(R.CardView(ref, R.Defn(s, cost, hit, hits, blk), hit, blk))
    return out


def _pile_view(entries):
    """real_engine._pile_view: a pile's cards from their printed facts (the order doesn't reach the input)."""
    out = []
    for e in entries:
        ref = card_ref(e["id"], e.get("upgraded"))
        s = R._static(ref)
        out.append(R.CardView(ref, R.Defn(s, s.printed_cost, int(s.damages), s.hits, int(s.blocks)), int(s.damages), int(s.blocks)))
    return out


def option_view(d, holder, index):
    """real_engine._option_view, from the plugin's option_cards descriptor (Plugins/card_groups.describe_card)."""
    ref = card_ref(d["id"], d.get("upgraded"))
    s = R._static(ref)
    cost = d["cost"]
    cost = holder.energy if cost == X_COST else (cost or 0)
    hit, blk = d["damage"] or 0, d["block"] or s.teammate_block
    return R.CardView(ref, R.Defn(s, cost, hit, d["hits"], blk), hit, blk, index)


class NetEnemy:
    """real_engine.EnemyView, from an enemy's state."""

    def __init__(self, slot, unit, d, agent_id, entered_max_hp):
        self.slot, self.unit = slot, unit
        self.hp, self.max_hp, self.block = unit.current_hp, unit.max_hp, unit.block
        if unit.blowing is not None:
            self.hp, self.max_hp = 0, entered_max_hp
        self.alive = unit.is_alive()
        self.statuses = R._statuses(unit)
        self.intent = R.IntentView(d.get("intent"), agent_id)


class NetCombat:
    """One state message (agent format) as real_engine.RealCombat shows a fight. `entered`: every enemy's max HP when
    first seen, kept by the caller across states (a brought-down Waterfall Giant's max HP is out of reach after).
    `ready` / `waiting`: from a later ready_changed, which says who has ended without a new state."""

    def __init__(self, state, agent_id, entered, ready=None, waiting=None):
        combat = state["combat"]
        self.agent_id = agent_id
        allies = combat["allies"]
        order = [d for d in allies if d["unit_id"] == agent_id] + [d for d in allies if d["unit_id"] != agent_id]
        if not order or order[0]["unit_id"] != agent_id:
            raise ValueError(f"{agent_id} is not in this fight")
        order = order[:N_PLAYERS]
        if ready is not None:                     # a ready_changed since: who has ended now
            order = [dict(d, ended_turn=d["unit_id"] in ready) for d in order]
        self.allies = [NetUnit(d) for d in order]
        self.seat_of = {u.unit_id: i for i, u in enumerate(self.allies)}
        by_id = {u.unit_id: u for u in self.allies}
        for d, u in zip(order, self.allies):      # Intercept: whom it covers (Combat._intercept reads st.covered)
            st = u.get_status("intercepting")
            if st is not None:
                st.covered = [by_id[v] for v in d.get("covering", ()) if v in by_id]
        players = [NetPlayer(i, u, d) for i, (u, d) in enumerate(zip(self.allies, order))]
        self.players = players + [None] * (N_PLAYERS - len(players))
        for e in combat["enemies"]:
            entered.setdefault(e["unit_id"], e["max_hp"])
        self.entered = entered
        self.enemy_units = [NetUnit(e) for e in combat["enemies"]]
        self._intents = {e["unit_id"]: e.get("intent") for e in combat["enemies"]}
        living = [(u, e) for u, e in zip(self.enemy_units, combat["enemies"]) if u.is_alive()][:N_ENEMIES]
        enemies = [NetEnemy(slot, u, e, agent_id, entered.get(u.unit_id, u.max_hp)) for slot, (u, e) in enumerate(living)]
        self.enemies = enemies + [None] * (N_ENEMIES - len(enemies))
        self.turn = state.get("turn")
        self.result = {"VICTORY": "win", "DEFEAT": "lose"}.get(combat.get("result"))
        self.phase = combat.get("phase")
        self.version = 0
        self._legal = {d["unit_id"]: d.get("legal_actions") or [] for d in order}
        self._costs = {d["unit_id"]: d.get("hand_cost") or [] for d in order}
        self.waiting = set(waiting if waiting is not None else (d["unit_id"] for d in order if d.get("waiting")))
        ended = {d["unit_id"] for d in order if d.get("ended_turn")}
        # what the rules read off the engine's Combat (playtest.gift_unusable)
        self.combat = SimpleNamespace(ended_turn=ended, waiting=self.waiting,
                                      hand_costs=lambda unit: self._costs.get(unit.unit_id, []),
                                      legal_actions=lambda unit: self._legal.get(unit.unit_id, []))

    # ------------------------------------------------------------ as RealCombat
    def living_players(self):
        return [p for p in self.players if p is not None and p.alive]

    def living_enemies(self):
        return [e for e in self.enemies if e is not None and e.alive]

    def ally_hp_scale(self):
        return max(a.max_hp for a in self.allies)

    def enemy_hp_scale(self):
        return max([e.max_hp for e in self.living_enemies()] or [1])

    def incoming(self, seat):
        """Plugins.agent_plugin._incoming: every living enemy's attack on this player, all hits."""
        ally = self.allies[seat]
        if not ally.is_alive():
            return 0
        total = 0
        for u in self.enemy_units:
            if not u.is_alive():
                continue
            intent = self._intents.get(u.unit_id) or {}
            if intent.get("type") == "attack":
                total += intent.get("damage", {}).get(ally.unit_id, 0) * intent.get("hits", 1)
        return total

    def enemy_hit(self, enemy, player, ignore_weak=False):
        return enemy.intent.damage_to.get(player.unit.unit_id, 0)

    def card_hit(self, player, card, enemy=None):
        return card.hit

    def card_block(self, player, card):
        return card.blk

    def shown_damage(self, player, card):
        n = len(self.living_enemies()) if card.defn.target == "all_enemy" else 1
        return card.hit * card.defn.hits * n

    def legal_plays(self, seat):
        """real_engine.RealCombat.legal_plays: targets 0 none (or the agent), 1-3 teammates, 4-9 the living enemies."""
        ally = self.allies[seat]
        slots = {e.unit.unit_id: 4 + e.slot for e in self.living_enemies()}
        out = []
        for a in self._legal.get(ally.unit_id, []):
            if a["type"] != "play_card":
                continue
            target = a["target_id"]
            if target is None:
                out.append((a["hand_index"], 0))
            elif target in self.seat_of:
                out.append((a["hand_index"], self.seat_of[target]))
            elif target in slots:
                out.append((a["hand_index"], slots[target]))
        return out

    def may(self, kind, seat=0):
        """Whether the server lists this kind of message ("wait", "end_turn") among the seat's legal actions."""
        return any(a["type"] == kind for a in self._legal.get(self.allies[seat].unit_id, []))

    def target_unit_id(self, seat, h, t):
        """real_engine.RealCombat._target_unit, as the unit id a play_card message names."""
        target = R.create_card(self.allies[seat].hand[h]).target_type.name
        if target == "ENEMY":
            e = self.enemies[t - 4] if 4 <= t < 4 + N_ENEMIES else None
            if e is None:
                raise ValueError(f"no enemy in target slot {t}")
            return e.unit.unit_id
        if target == "ALLY":
            return self.allies[t].unit_id
        return None

    def question(self, choice):
        """real_engine.RealCombat.pending_question, from a choice_required message (with the plugin's option_cards)."""
        holder = self.allies[0]
        options = [option_view(d, holder, i) for i, d in enumerate(choice["option_cards"])]
        return Question(0, None, options, 0 if choice.get("can_stop") else 1, 1, 0)
