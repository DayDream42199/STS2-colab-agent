"""Copies the code the demo runs on from the training side of the repo into demo/server/lib.

    python demo/tools/refresh_lib.py

demo/server must run on its own once it is dragged out of the repo, so it carries its own copy of:
    lib/collab_agent            CollabAgentTraining/collab_agent, minus model.py and pair_policy.py (torch; the demo uses numpy_policy.py)
    lib/CharacteristicAnalyzer  CollabAgentTraining/CharacteristicAnalyzer (the package; not its tests or the bot histories)
    lib/engine                  2nd_model/Server's GameEngine and Plugins (not the networking or the terminal client)
Run this after changing any of those, then commit demo/server/lib. Nothing outside demo/ is written.
"""
import os
import shutil

DEMO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(DEMO)
LIB = os.path.join(DEMO, "server", "lib")
TRAINING = os.path.join(ROOT, "CollabAgentTraining")
SERVER = os.path.join(ROOT, "2nd_model", "Server")

COPIES = (   # (source folder, destination in lib, files or folders left out)
    (os.path.join(TRAINING, "collab_agent"), "collab_agent", {"model.py", "pair_policy.py", "numpy_policy.py"}),
    (os.path.join(TRAINING, "CharacteristicAnalyzer"), "CharacteristicAnalyzer", {"IGNORE.py", "History", "Profiles"}),
    (os.path.join(SERVER, "GameEngine"), os.path.join("engine", "GameEngine"), set()),
    (os.path.join(SERVER, "Plugins"), os.path.join("engine", "Plugins"), set()),
)


def copy(src, dst, skip):
    n = 0
    for base, dirs, files in os.walk(src):
        rel = os.path.relpath(base, src)
        dirs[:] = sorted(d for d in dirs if d != "__pycache__" and not (rel == "." and d in skip))
        for f in sorted(files):
            if f.endswith(".py") and not (rel == "." and f in skip):
                os.makedirs(os.path.join(dst, rel), exist_ok=True)
                shutil.copy2(os.path.join(base, f), os.path.join(dst, rel, f))
                n += 1
    return n


def main():
    shutil.rmtree(LIB, ignore_errors=True)
    for src, name, skip in COPIES:
        n = copy(src, os.path.join(LIB, name), skip)
        print(f"lib/{name.replace(os.sep, '/')}: {n} files from {os.path.relpath(src, ROOT)}")


if __name__ == "__main__":
    main()
