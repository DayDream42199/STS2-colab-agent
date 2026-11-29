"""Puts a trained run into the demo: its config and its policy as plain numpy arrays, in demo/server/model.

    python demo/tools/export_model.py                                        the 4m model
    python demo/tools/export_model.py CollabAgentTraining/runs/<run>/final_model.zip

Needs torch and sb3-contrib (the training requirements), once, on the computer that exports. The demo itself then plays the
policy with numpy alone (demo/server/numpy_policy.py). Only the --network pair policy has a numpy version.
"""
import os
import shutil
import sys

import numpy as np

DEMO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(DEMO)
OUT = os.path.join(DEMO, "server", "model")
DEFAULT = os.path.join(ROOT, "CollabAgentTraining", "runs", "allcards_4m_s1", "final_model.zip")
PREFIXES = ("features_extractor.", "action_net.")       # the actor's weights; the critic isn't needed to play


def main():
    path = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT
    sys.path.insert(0, os.path.join(ROOT, "CollabAgentTraining"))       # the policy's classes, for unpickling
    from sb3_contrib import MaskablePPO
    model = MaskablePPO.load(path, device="cpu")
    if type(model.policy).__name__ != "PairPolicy":
        raise SystemExit(f"{path}: only the --network pair policy has a numpy version")
    weights = {k: v.detach().cpu().numpy() for k, v in model.policy.state_dict().items() if k.startswith(PREFIXES)}
    os.makedirs(OUT, exist_ok=True)
    np.savez_compressed(os.path.join(OUT, "policy_numpy.npz"), obs_size=np.array(model.observation_space.shape[0]), **weights)
    shutil.copy2(os.path.join(os.path.dirname(path), "config.json"), os.path.join(OUT, "config.json"))
    with open(os.path.join(OUT, "SOURCE.txt"), "w", encoding="utf-8") as f:
        f.write(f"Exported from {os.path.relpath(path, ROOT).replace(os.sep, '/')} by demo/tools/export_model.py\n")
    print(f"demo/server/model: config.json, policy_numpy.npz ({len(weights)} arrays) from {os.path.relpath(path, ROOT)}")


if __name__ == "__main__":
    main()
