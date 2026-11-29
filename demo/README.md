# Demo: co-op playtest with the trained agent

A standalone, playable version of the project for people who don't need the training code: up to three people play
Slay the Spire 2 fights in their browsers, next to the trained collaborative agent (the 4m all-cards run), over a local
network. The rest of the repository is how the agent was built and trained; nothing here changes it.

| Folder | Who uses it | Needs |
|---|---|---|
| `server/` | the host (one computer) | Python 3.10+; the Start file sets up a private `.venv` inside the folder |
| `client/` | the players | a browser only |
| `tools/` | us, to update the demo from the training code | the training requirements (torch, sb3-contrib) |

**To play:** download the repository (Code > Download ZIP), unzip it, and drag `demo/server` (host) and `demo/client`
(players) wherever you like. Nothing else from the repository is needed. Then see `server/README.txt`.

## What it shows

- **Simultaneous co-op turns.** Everyone plays in any order. *Pass* lets the others move; when every person still in the turn
  has passed, the agent moves. A card played by anyone gives the people who passed another move. *End turn* is final for the
  round; enemies act once every player has ended.
- **The agent reads its teammates.** Each person is a teammate seat, exactly as a scripted bot is in training. The
  Characteristic Analyzer builds each one's profile (A aggression, S scaling, T teamwork, with confidence) from their turns,
  and that profile is what the agent sees of them. The page shows the profiles live, round by round.
- **Co-op cards.** Every seat gets the Helper deck preset: 3 of its 17 cards are aimed at a teammate.
- **A record for the report.** Every fight is written to `server/results/*.jsonl`: lineup, decks, every card played,
  result, and every teammate's profile after every round.

## How it is put together

The server and every player are separate programs that talk over the network, the AI partner included:

- `server/server.py` + `lan_game.py`: the **server**. It runs the game engine, keeps the seats and the turns, serves the game
  page and writes the session log. No part of the agent runs in it.
- the players' **browsers** (`web/index.html`): each person's client.
- `server/agent_client.py`: the **AI partner's client**, with the Characteristic Analyzer and the trained agent. It joins over
  HTTP like a page does (`agent_link.py` is the server's side). The server sends it each teammate's finished turn, which its
  Characteristic Analyzer turns into that teammate's profile, and at each of its moves the input a player could see, with
  the profile slots left at zero. The client writes its own profiles in, asks the model, and sends the move back. It reports
  its profiles with every answer, which the server only shows on the pages and logs. `server.py` starts the client by
  itself on the same computer; with `--no-agent-client` it can run in another window or on another computer. If it drops,
  starting it again replays the turns so far, so its profiles and its moves come out the same.

Run with the same seed and the same moves from the people, this gives exactly the fights, moves and profiles of the earlier
in-process version (checked over three fights, also with the client stopped and started again in the middle of one).

## How it stays standalone

- `server/lib/` is a copy of `CollabAgentTraining/collab_agent` (without the torch-only `model.py` and `pair_policy.py`),
  `CollabAgentTraining/CharacteristicAnalyzer` (the package only) and `2nd_model/Server`'s `GameEngine` and `Plugins`.
  `server.py` points `collab_agent.real_engine` at it through the `STS2_SERVER` variable, so the copies are unchanged.
- `server/model/` holds the policy as plain numpy arrays and `server/numpy_policy.py` runs it in the agent client, so the
  folder needs only numpy and gymnasium (about 20 MB to download), not torch. It picks the same action as the torch model: 535 of 535 decisions over
  12 fights.

## Updating the demo after changing the training code

    python demo/tools/refresh_lib.py              # re-copy collab_agent, CharacteristicAnalyzer and the engine into server/lib
    python demo/tools/export_model.py             # re-export the 4m model into server/model (needs torch, once)
    python demo/tools/export_model.py CollabAgentTraining/runs/<run>/final_model.zip      # or another --network pair run

Then commit `demo/`. `.gitignore` here keeps `server/model/policy_numpy.npz` in git even though the root one skips `*.npz`.
