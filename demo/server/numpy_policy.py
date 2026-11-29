"""The trained agent's choice, worked out with numpy alone: no torch, no Stable-Baselines3.

It reads the weights that ../tools/export_model.py writes (model/policy_numpy.npz) and gives the same deterministic choice
as MaskablePPO.predict(obs, action_masks=mask, deterministic=True) on the --network pair policy: the masked action with the
highest score. The layers follow CollabAgentTraining/collab_agent/pair_policy.py (PairExtractor, PairHead) line by line;
only the actor is here. Checked against the torch model: the same action in every one of 535 decisions over 12 fights.
"""
import os

import numpy as np

from collab_agent.config import (OFF_PLAYERS, OFF_ENEMIES, OFF_CARDS, OFF_PILES, N_PLAYERS, N_ENEMIES, PLAYER_SIZE, ENEMY_SIZE,
                     CARD_SIZE, N_CARD_SLOTS, HAND_SIZE, N_CHOICE, N_PILES, PILE_SIZE, N_TARGETS, OBS_SIZE, EFFECT_SIZE,
                     ENEMY_EXTRA_SIZE)

FILE_NAME = "policy_numpy.npz"
PREFIXES = ("features_extractor.", "action_net.")       # the actor's weights; the critic isn't needed to play


def relu(x):
    return np.maximum(x, 0)


class NumpyPairPolicy:
    def __init__(self, path):
        with np.load(path) as f:
            self.w = {k: f[k].astype(np.float32) for k in f.files if k != "obs_size"}
            self.obs_size = int(f["obs_size"])
        extra = self.obs_size - OBS_SIZE
        effects, foes = N_CARD_SLOTS * EFFECT_SIZE, N_ENEMIES * ENEMY_EXTRA_SIZE
        if extra not in (0, effects, foes, effects + foes):
            raise ValueError(f"{path}: an input of {self.obs_size} numbers isn't one the pair network takes")
        self.with_effects = extra in (effects, effects + foes)
        self.with_foes = extra in (foes, effects + foes)
        self.foes_at = OBS_SIZE + (effects if self.with_effects else 0)

    def _lin(self, name, x):
        return x @ self.w[name + ".weight"].T + self.w[name + ".bias"]

    def _reader(self, name, x):
        """pair_policy._reader: Linear, ReLU, Linear, then ReLU."""
        return relu(self._lin(f"{name}.0.2", relu(self._lin(f"{name}.0.0", x))))

    def logits(self, obs):
        """The 106 scores before the mask, for one observation."""
        x = np.asarray(obs, dtype=np.float32).reshape(-1)
        if x.shape[0] != self.obs_size:
            raise ValueError(f"the policy takes {self.obs_size} numbers, the env gave {x.shape[0]}")
        fe = "features_extractor."
        players = x[OFF_PLAYERS:OFF_ENEMIES].reshape(N_PLAYERS, PLAYER_SIZE)
        enemies = x[OFF_ENEMIES:OFF_CARDS].reshape(N_ENEMIES, ENEMY_SIZE)
        if self.with_foes:
            at = self.foes_at
            enemies = np.concatenate([enemies, x[at:at + N_ENEMIES * ENEMY_EXTRA_SIZE].reshape(N_ENEMIES, ENEMY_EXTRA_SIZE)], -1)
        cards = x[OFF_CARDS:OFF_PILES].reshape(N_CARD_SLOTS, CARD_SIZE)
        if self.with_effects:
            cards = np.concatenate([cards, x[OBS_SIZE:OBS_SIZE + N_CARD_SLOTS * EFFECT_SIZE].reshape(N_CARD_SLOTS, EFFECT_SIZE)], -1)
        piles = x[OFF_PILES:OBS_SIZE].reshape(N_PLAYERS, N_PILES * PILE_SIZE)
        here = (np.abs(cards).sum(-1, keepdims=True) > 0).astype(np.float32)
        read = self._reader(fe + "card_reader", cards) * here
        hands = read[:N_PLAYERS * HAND_SIZE].reshape(N_PLAYERS, HAND_SIZE, -1)
        held = here[:N_PLAYERS * HAND_SIZE].reshape(N_PLAYERS, HAND_SIZE, 1)
        hand_mean = hands.sum(1) / np.maximum(held.sum(1), 1)
        team = self._reader(fe + "player_reader", np.concatenate([players, piles, hand_mean], -1)) * players[:, :1]
        foes = self._reader(fe + "enemy_reader", enemies) * enemies[:, :1]
        me, mates = team[0], team[1:]

        def mean(units, used):
            return units.sum(0) / np.maximum(used.sum(0), 1)

        situation = self._reader(fe + "trunk", np.concatenate([x[:OFF_PLAYERS], me, mean(mates, players[1:, :1]), mates.max(0),
                                                                mean(foes, enemies[:, :1]), foes.max(0), hand_mean[0]]))
        targets = np.concatenate([me[None], mates, foes], 0)                      # (10, 64)

        an = "action_net."
        short = relu(self._lin(an + "situation.0", situation))
        summary = short.shape[0]
        pairs = np.concatenate([np.broadcast_to(hands[0][:, None], (HAND_SIZE, N_TARGETS, summary)),
                                np.broadcast_to(targets[None], (HAND_SIZE, N_TARGETS, summary)),
                                np.broadcast_to(self.w[an + "kind"][None], (HAND_SIZE, N_TARGETS, 3)),
                                np.broadcast_to(short, (HAND_SIZE, N_TARGETS, summary))], -1)
        play = self._lin(an + "scorer.2", relu(self._lin(an + "scorer.0", pairs)))[..., 0]
        choice = read[N_PLAYERS * HAND_SIZE:]
        choose = self._lin(an + "chooser.2", relu(self._lin(an + "chooser.0", np.concatenate(
            [choice, np.broadcast_to(short, (N_CHOICE, summary))], -1))))[..., 0]
        rest = self._lin(an + "rest", situation)
        return np.concatenate([rest[:1], play.reshape(-1), choose, rest[1:]])

    def predict(self, obs, action_masks=None, deterministic=True):
        """As MaskablePPO.predict with deterministic=True: (the action, None)."""
        if not deterministic:
            raise NotImplementedError("the numpy policy only plays deterministically")
        scores = self.logits(obs)
        if action_masks is not None:
            scores = np.where(np.asarray(action_masks, dtype=bool), scores, -np.inf)
        return np.array(int(np.argmax(scores))), None


def load(model_dir):
    """The policy in a model folder (its policy_numpy.npz)."""
    return NumpyPairPolicy(os.path.join(model_dir, FILE_NAME))
